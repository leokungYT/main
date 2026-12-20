use image::GenericImageView;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

pub struct ScreenFrame {
    pub orig_width: usize,
    pub orig_height: usize,
    pub width: usize,
    pub height: usize,
    pub gray: Vec<u8>,
    pub rgb: Vec<u8>, // 3 bytes per pixel (R, G, B)
    // Integral images of `gray` (stride = width + 1) for O(1) patch variance in exact step=1 search
    pub ii: Vec<u64>,
    pub ii2: Vec<u64>,
    // 2x and 4x downsampled grayscale pyramids for fast coarse-to-fine matching
    pub w2: usize,
    pub h2: usize,
    pub gray2: Vec<u8>,
    pub w4: usize,
    pub h4: usize,
    pub gray4: Vec<u8>,
}

fn box_downsample_2x(src: &[u8], w: usize, h: usize) -> (usize, usize, Vec<u8>) {
    let nw = (w / 2).max(1);
    let nh = (h / 2).max(1);
    let mut dst = vec![0u8; nw * nh];
    for y in 0..nh {
        let sy = y * 2;
        let sy1 = (sy + 1).min(h - 1);
        for x in 0..nw {
            let sx = x * 2;
            let sx1 = (sx + 1).min(w - 1);
            let sum = src[sy * w + sx] as u32
                + src[sy * w + sx1] as u32
                + src[sy1 * w + sx] as u32
                + src[sy1 * w + sx1] as u32;
            dst[y * nw + x] = (sum >> 2) as u8;
        }
    }
    (nw, nh, dst)
}

impl ScreenFrame {
    pub fn from_rgba(w: usize, h: usize, rgba: &[u8]) -> Option<Self> {
        if w == 0 || h == 0 || rgba.len() < w * h * 4 {
            return None;
        }
        let mut rgb = Vec::with_capacity(w * h * 3);
        let mut gray = Vec::with_capacity(w * h);
        for px in rgba[..w * h * 4].chunks_exact(4) {
            let r = px[0];
            let g = px[1];
            let b = px[2];
            rgb.push(r);
            rgb.push(g);
            rgb.push(b);
            let y = ((77u32 * r as u32 + 150u32 * g as u32 + 29u32 * b as u32) >> 8) as u8;
            gray.push(y);
        }
        let (fw, fh, fgray, frgb) = if w != 960 || h != 540 {
            let (rg, rr) = resize_bilinear_raw(&gray, &rgb, w, h, 960, 540);
            (960, 540, rg, rr)
        } else {
            (w, h, gray, rgb)
        };
        let (ii, ii2) = build_integral(&fgray, fw, fh);
        let (w2, h2, gray2) = box_downsample_2x(&fgray, fw, fh);
        let (w4, h4, gray4) = box_downsample_2x(&gray2, w2, h2);
        Some(Self {
            orig_width: w,
            orig_height: h,
            width: fw,
            height: fh,
            gray: fgray,
            rgb: frgb,
            ii,
            ii2,
            w2,
            h2,
            gray2,
            w4,
            h4,
            gray4,
        })
    }

    pub fn from_encoded_bytes(bytes: &[u8]) -> Option<Self> {
        let img = image::load_from_memory(bytes).ok()?;
        let (w, h) = img.dimensions();
        let rgba = img.to_rgba8();
        Self::from_rgba(w as usize, h as usize, rgba.as_raw())
    }

    pub fn black_ratio(&self) -> f64 {
        if self.gray.is_empty() {
            return 1.0;
        }
        let dark = self.gray.iter().filter(|&&v| v <= 70).count();
        dark as f64 / self.gray.len() as f64
    }

    /// True if the screen is black, MuMu solid dark-gray (~50..65), or completely uniform/frozen.
    pub fn is_dark_or_blank(&self) -> bool {
        if self.gray.is_empty() {
            return true;
        }
        if self.black_ratio() >= 0.85 {
            return true;
        }
        // Sample every 16th pixel to detect a flat solid-color frozen splash (e.g. uniform gray/white)
        let mut sum = 0.0f64;
        let mut sum2 = 0.0f64;
        let mut cnt = 0.0f64;
        let mut i = 0usize;
        while i < self.gray.len() {
            let v = self.gray[i] as f64;
            sum += v;
            sum2 += v * v;
            cnt += 1.0;
            i += 16;
        }
        if cnt <= 0.0 {
            return true;
        }
        let mean = sum / cnt;
        let var = (sum2 / cnt - mean * mean).max(0.0);
        var.sqrt() < 6.0 && mean < 100.0
    }
}

fn resize_bilinear_raw(
    gray: &[u8],
    rgb: &[u8],
    w: usize,
    h: usize,
    nw: usize,
    nh: usize,
) -> (Vec<u8>, Vec<u8>) {
    let mut ogray = vec![0u8; nw * nh];
    let mut orgb = vec![0u8; nw * nh * 3];
    let scale_x = w as f32 / nw as f32;
    let scale_y = h as f32 / nh as f32;
    for ny in 0..nh {
        let fy = ((ny as f32 + 0.5) * scale_y - 0.5).clamp(0.0, (h - 1) as f32);
        let y0 = fy.floor() as usize;
        let y1 = (y0 + 1).min(h - 1);
        let wy = fy - y0 as f32;
        let wy0 = 1.0 - wy;
        for nx in 0..nw {
            let fx = ((nx as f32 + 0.5) * scale_x - 0.5).clamp(0.0, (w - 1) as f32);
            let x0 = fx.floor() as usize;
            let x1 = (x0 + 1).min(w - 1);
            let wx = fx - x0 as f32;
            let wx0 = 1.0 - wx;

            let i00 = y0 * w + x0;
            let i01 = y0 * w + x1;
            let i10 = y1 * w + x0;
            let i11 = y1 * w + x1;

            let w00 = wy0 * wx0;
            let w01 = wy0 * wx;
            let w10 = wy * wx0;
            let w11 = wy * wx;

            let di = ny * nw + nx;
            ogray[di] = (gray[i00] as f32 * w00
                + gray[i01] as f32 * w01
                + gray[i10] as f32 * w10
                + gray[i11] as f32 * w11)
                .round()
                .clamp(0.0, 255.0) as u8;

            for c in 0..3 {
                orgb[di * 3 + c] = (rgb[i00 * 3 + c] as f32 * w00
                    + rgb[i01 * 3 + c] as f32 * w01
                    + rgb[i10 * 3 + c] as f32 * w10
                    + rgb[i11 * 3 + c] as f32 * w11)
                    .round()
                    .clamp(0.0, 255.0) as u8;
            }
        }
    }
    (ogray, orgb)
}

fn build_zm(vals: &[u8]) -> (Vec<f32>, f32) {
    let n = vals.len();
    if n == 0 {
        return (Vec::new(), 0.0);
    }
    let sum: u64 = vals.iter().map(|&v| v as u64).sum();
    let mean = (sum as f64 / n as f64) as f32;
    let mut zm = Vec::with_capacity(n);
    let mut sq = 0.0f64;
    for &v in vals {
        let d = v as f32 - mean;
        zm.push(d);
        sq += (d as f64) * (d as f64);
    }
    (zm, sq.sqrt() as f32)
}

pub struct Template {
    pub w: usize,
    pub h: usize,
    pub gray_zm: Vec<f32>,
    pub gray_norm: f32,
    pub rgb_zm: Vec<f32>,
    pub rgb_norm: f32,
    pub mean_rgb: f32,
    pub wants_color: bool,
    // Pyramid levels
    pub w2: usize,
    pub h2: usize,
    pub gray2_zm: Vec<f32>,
    pub gray2_norm: f32,
    pub w4: usize,
    pub h4: usize,
    pub gray4_zm: Vec<f32>,
    pub gray4_norm: f32,
}

impl Template {
    pub fn load(path: &Path) -> Option<Self> {
        let bytes = std::fs::read(path).ok()?;
        let img = image::load_from_memory(&bytes).ok()?;
        let (w_u, h_u) = img.dimensions();
        let w = w_u as usize;
        let h = h_u as usize;
        if w == 0 || h == 0 {
            return None;
        }
        let rgb_img = img.to_rgb8();
        let raw = rgb_img.as_raw();
        let n = w * h;
        let mut gray_u8 = Vec::with_capacity(n);
        let mut r_sum = 0u64;
        for px in raw.chunks_exact(3) {
            let r = px[0];
            let g = px[1];
            let b = px[2];
            let y = ((77u32 * r as u32 + 150u32 * g as u32 + 29u32 * b as u32) >> 8) as u8;
            gray_u8.push(y);
            r_sum += r as u64 + g as u64 + b as u64;
        }
        let (gray_zm, gray_norm) = build_zm(&gray_u8);
        let (rgb_zm, rgb_norm) = build_zm(raw);
        let mean_rgb = (r_sum as f64 / (n * 3) as f64) as f32;

        let (w2, h2, g2) = box_downsample_2x(&gray_u8, w, h);
        let (gray2_zm, gray2_norm) = build_zm(&g2);
        let (w4, h4, g4) = box_downsample_2x(&g2, w2, h2);
        let (gray4_zm, gray4_norm) = build_zm(&g4);

        let name = path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let path_low = path.to_string_lossy().replace('\\', "/").to_ascii_lowercase();
        let wants_color = name.starts_with("fixkaibynew")
            || name.starts_with("kaibyslowlv")
            || name.starts_with("gachaslot")
            || path_low.contains("/raid-boss/")
            || path_low.contains("/ranger-gacha/")
            || path_low.contains("/hero-event/")
            || path_low.contains("/ranger/")
            || path_low.contains("/gear/");

        Some(Self {
            w,
            h,
            gray_zm,
            gray_norm,
            rgb_zm,
            rgb_norm,
            mean_rgb,
            wants_color,
            w2,
            h2,
            gray2_zm,
            gray2_norm,
            w4,
            h4,
            gray4_zm,
            gray4_norm,
        })
    }
}

pub struct TemplateBank {
    base_dir: PathBuf,
    cache: Mutex<HashMap<String, Option<Arc<Template>>>>,
}

impl TemplateBank {
    pub fn new(base_dir: PathBuf) -> Self {
        Self {
            base_dir,
            cache: Mutex::new(HashMap::new()),
        }
    }

    pub fn get(&self, rel_path: &str) -> Option<Arc<Template>> {
        let mut guard = self.cache.lock().unwrap();
        if let Some(cached) = guard.get(rel_path) {
            return cached.clone();
        }
        let mut full = self.base_dir.join(rel_path);
        if !full.is_file() {
            let ext = full.extension().and_then(|e| e.to_str()).unwrap_or("");
            let alt = if ext.eq_ignore_ascii_case("png") {
                full.with_extension("bmp")
            } else {
                full.with_extension("png")
            };
            if alt.is_file() {
                full = alt;
            }
        }
        let loaded = if full.is_file() {
            Template::load(&full).map(Arc::new)
        } else {
            None
        };
        guard.insert(rel_path.to_string(), loaded.clone());
        loaded
    }
}

pub struct PositionCache {
    enabled: bool,
    margin: i32,
    mem: HashMap<String, (usize, usize)>,
}

impl PositionCache {
    pub fn new(enabled: bool, margin: i32) -> Self {
        Self {
            enabled,
            margin,
            mem: HashMap::new(),
        }
    }

    pub fn find(
        &mut self,
        screen: &ScreenFrame,
        tmpl: &Template,
        key: &str,
        threshold: f32,
    ) -> Option<(i32, i32, f32)> {
        if screen.width < tmpl.w || screen.height < tmpl.h {
            return None;
        }
        let max_x = screen.width - tmpl.w;
        let max_y = screen.height - tmpl.h;

        // 1) Fast ROI re-check around remembered position (<0.05ms)
        if self.enabled {
            if let Some(&(rx, ry)) = self.mem.get(key) {
                let x0 = (rx as i32 - self.margin).max(0) as usize;
                let y0 = (ry as i32 - self.margin).max(0) as usize;
                let x1 = (rx as i32 + self.margin).min(max_x as i32) as usize;
                let y1 = (ry as i32 + self.margin).min(max_y as i32) as usize;
                if let Some((bx, by, score)) = search_region(screen, tmpl, x0, y0, x1, y1, 1, threshold) {
                    if verify_dim_guard(screen, tmpl, bx, by) {
                        self.mem.insert(key.to_string(), (bx, by));
                        return Some(((bx + tmpl.w / 2) as i32, (by + tmpl.h / 2) as i32, score));
                    }
                }
            }
        }

        // 2) Exact or coarse-to-fine full-screen search:
        //    - Small templates (<=36x36 like check-l1 24x24, event 30x27): 100% EXACT step=1 using O(1) integral images
        //      (zero misses even on 1px crisp borders where a 1px shift drops NCC from 1.0 to -0.13!)
        //    - Medium/thin templates: 2x pyramid + top-16 peak refinement
        //    - Large templates (>=48x36): 4x pyramid + top-16 peak refinement
        let mut best: Option<(usize, usize, f32)> = None;

        if tmpl.w <= 36 && tmpl.h <= 36 {
            best = search_exact_integral(screen, tmpl, threshold);
        } else if tmpl.w >= 48
            && tmpl.h >= 36
            && tmpl.w4 >= 8
            && tmpl.h4 >= 8
            && tmpl.gray4_norm > 1e-4
            && screen.w4 >= tmpl.w4
            && screen.h4 >= tmpl.h4
        {
            let mx4 = screen.w4 - tmpl.w4;
            let my4 = screen.h4 - tmpl.h4;
            let coarse_th = (threshold - 0.30).max(0.35);
            let mut top_peaks: Vec<(f32, usize, usize)> = Vec::with_capacity(16);
            for y4 in 0..=my4 {
                for x4 in 0..=mx4 {
                    let s4 = ncc_plane(&screen.gray4, screen.w4, &tmpl.gray4_zm, tmpl.w4, tmpl.h4, tmpl.gray4_norm, x4, y4);
                    if s4 >= coarse_th {
                        let fx = x4 * 4;
                        let fy = y4 * 4;
                        let rx0 = fx.saturating_sub(4);
                        let ry0 = fy.saturating_sub(4);
                        let rx1 = (fx + 4).min(max_x);
                        let ry1 = (fy + 4).min(max_y);
                        if let Some((bx, by, bs)) = search_region(screen, tmpl, rx0, ry0, rx1, ry1, 1, threshold) {
                            if verify_dim_guard(screen, tmpl, bx, by) && best.map(|b| bs > b.2).unwrap_or(true) {
                                best = Some((bx, by, bs));
                                if bs >= 0.96 {
                                    break;
                                }
                            }
                        }
                    } else if s4 > 0.10 {
                        push_top_k(&mut top_peaks, 16, (s4, x4 * 4, y4 * 4));
                    }
                }
                if best.map(|b| b.2 >= 0.96).unwrap_or(false) {
                    break;
                }
            }
            if best.is_none() {
                for (_, fx, fy) in top_peaks {
                    let rx0 = fx.saturating_sub(4);
                    let ry0 = fy.saturating_sub(4);
                    let rx1 = (fx + 4).min(max_x);
                    let ry1 = (fy + 4).min(max_y);
                    if let Some((bx, by, bs)) = search_region(screen, tmpl, rx0, ry0, rx1, ry1, 1, threshold) {
                        if verify_dim_guard(screen, tmpl, bx, by) && best.map(|b| bs > b.2).unwrap_or(true) {
                            best = Some((bx, by, bs));
                        }
                    }
                }
            }
        } else if tmpl.w2 >= 4 && tmpl.h2 >= 4 && tmpl.gray2_norm > 1e-4 && screen.w2 >= tmpl.w2 && screen.h2 >= tmpl.h2 {
            let mx2 = screen.w2 - tmpl.w2;
            let my2 = screen.h2 - tmpl.h2;
            let coarse_th = (threshold - 0.28).max(0.38);
            let mut top_peaks: Vec<(f32, usize, usize)> = Vec::with_capacity(16);
            for y2 in 0..=my2 {
                for x2 in 0..=mx2 {
                    let s2 = ncc_plane(&screen.gray2, screen.w2, &tmpl.gray2_zm, tmpl.w2, tmpl.h2, tmpl.gray2_norm, x2, y2);
                    if s2 >= coarse_th {
                        let fx = x2 * 2;
                        let fy = y2 * 2;
                        let rx0 = fx.saturating_sub(3);
                        let ry0 = fy.saturating_sub(3);
                        let rx1 = (fx + 3).min(max_x);
                        let ry1 = (fy + 3).min(max_y);
                        if let Some((bx, by, bs)) = search_region(screen, tmpl, rx0, ry0, rx1, ry1, 1, threshold) {
                            if verify_dim_guard(screen, tmpl, bx, by) && best.map(|b| bs > b.2).unwrap_or(true) {
                                best = Some((bx, by, bs));
                                if bs >= 0.96 {
                                    break;
                                }
                            }
                        }
                    } else if s2 > 0.15 {
                        push_top_k(&mut top_peaks, 16, (s2, x2 * 2, y2 * 2));
                    }
                }
                if best.map(|b| b.2 >= 0.96).unwrap_or(false) {
                    break;
                }
            }
            if best.is_none() {
                for (_, fx, fy) in top_peaks {
                    let rx0 = fx.saturating_sub(3);
                    let ry0 = fy.saturating_sub(3);
                    let rx1 = (fx + 3).min(max_x);
                    let ry1 = (fy + 3).min(max_y);
                    if let Some((bx, by, bs)) = search_region(screen, tmpl, rx0, ry0, rx1, ry1, 1, threshold) {
                        if verify_dim_guard(screen, tmpl, bx, by) && best.map(|b| bs > b.2).unwrap_or(true) {
                            best = Some((bx, by, bs));
                        }
                    }
                }
            }
        } else {
            best = search_region(screen, tmpl, 0, 0, max_x, max_y, 1, threshold)
                .filter(|&(bx, by, _)| verify_dim_guard(screen, tmpl, bx, by));
        }

        if let Some((bx, by, bs)) = best {
            if self.enabled {
                self.mem.insert(key.to_string(), (bx, by));
            }
            Some(((bx + tmpl.w / 2) as i32, (by + tmpl.h / 2) as i32, bs))
        } else {
            None
        }
    }

    pub fn find_bright(
        &mut self,
        screen: &ScreenFrame,
        tmpl: &Template,
        key: &str,
        threshold: f32,
        min_brightness_ratio: f32,
    ) -> Option<(i32, i32, f32)> {
        let (cx, cy, score) = self.find(screen, tmpl, key, threshold)?;
        let x0 = (cx - (tmpl.w as i32) / 2).max(0) as usize;
        let y0 = (cy - (tmpl.h as i32) / 2).max(0) as usize;
        let x1 = (x0 + tmpl.w).min(screen.width);
        let y1 = (y0 + tmpl.h).min(screen.height);
        if x1 <= x0 || y1 <= y0 {
            return None;
        }
        let mut sum = 0u64;
        let mut cnt = 0u64;
        for y in y0..y1 {
            let row = (y * screen.width + x0) * 3;
            let len = (x1 - x0) * 3;
            for &b in &screen.rgb[row..row + len] {
                sum += b as u64;
                cnt += 1;
            }
        }
        let roi_mean = if cnt > 0 { sum as f32 / cnt as f32 } else { 0.0 };
        let t_mean = tmpl.mean_rgb.max(1.0);
        if (roi_mean / t_mean) >= min_brightness_ratio {
            Some((cx, cy, score))
        } else {
            None
        }
    }
}

fn build_integral(gray: &[u8], w: usize, h: usize) -> (Vec<u64>, Vec<u64>) {
    let stride = w + 1;
    let mut ii = vec![0u64; stride * (h + 1)];
    let mut ii2 = vec![0u64; stride * (h + 1)];
    for y in 0..h {
        let mut rsum = 0u64;
        let mut rsum2 = 0u64;
        let src_row = y * w;
        let dst_row = (y + 1) * stride;
        let prev_row = y * stride;
        for x in 0..w {
            let v = gray[src_row + x] as u64;
            rsum += v;
            rsum2 += v * v;
            ii[dst_row + x + 1] = ii[prev_row + x + 1] + rsum;
            ii2[dst_row + x + 1] = ii2[prev_row + x + 1] + rsum2;
        }
    }
    (ii, ii2)
}

fn search_exact_integral(screen: &ScreenFrame, tmpl: &Template, threshold: f32) -> Option<(usize, usize, f32)> {
    let sw = screen.width;
    let tw = tmpl.w;
    let th = tmpl.h;
    if sw < tw || screen.height < th || tmpl.gray_norm < 1e-5 {
        return None;
    }
    let max_x = sw - tw;
    let max_y = screen.height - th;
    let stride = sw + 1;
    let n = (tw * th) as f64;
    let t_norm = tmpl.gray_norm;
    let mut best: Option<(usize, usize, f32)> = None;

    for y in 0..=max_y {
        let r0 = y * stride;
        let r1 = (y + th) * stride;
        for x in 0..=max_x {
            let sum_i = (screen.ii[r1 + x + tw] + screen.ii[r0 + x] - screen.ii[r0 + x + tw] - screen.ii[r1 + x]) as f64;
            let sum_i2 = (screen.ii2[r1 + x + tw] + screen.ii2[r0 + x] - screen.ii2[r0 + x + tw] - screen.ii2[r1 + x]) as f64;
            let var_i = sum_i2 - (sum_i * sum_i) / n;
            if var_i <= 1e-3 {
                continue;
            }
            let mut dot = 0.0f32;
            let mut ti = 0usize;
            for ty in 0..th {
                let srow = &screen.gray[(y + ty) * sw + x..(y + ty) * sw + x + tw];
                let trow = &tmpl.gray_zm[ti..ti + tw];
                for k in 0..tw {
                    dot += (srow[k] as f32) * trow[k];
                }
                ti += tw;
            }
            let s = dot / ((var_i.sqrt() as f32) * t_norm);
            if s >= threshold {
                let final_s = if tmpl.wants_color { ncc_rgb(screen, tmpl, x, y) } else { s };
                if final_s >= threshold
                    && verify_dim_guard(screen, tmpl, x, y)
                    && best.map(|b| final_s > b.2).unwrap_or(true)
                {
                    best = Some((x, y, final_s));
                    if final_s >= 0.96 {
                        return best;
                    }
                }
            }
        }
    }
    best
}

#[inline]
fn push_top_k(peaks: &mut Vec<(f32, usize, usize)>, k: usize, item: (f32, usize, usize)) {
    if peaks.len() < k {
        peaks.push(item);
        return;
    }
    let mut min_i = 0usize;
    let mut min_v = peaks[0].0;
    for (i, p) in peaks.iter().enumerate().skip(1) {
        if p.0 < min_v {
            min_v = p.0;
            min_i = i;
        }
    }
    if item.0 > min_v {
        peaks[min_i] = item;
    }
}

fn verify_dim_guard(screen: &ScreenFrame, tmpl: &Template, x: usize, y: usize) -> bool {
    if !tmpl.wants_color || tmpl.mean_rgb >= 25.0 {
        return true;
    }
    let mut sum = 0u64;
    let sw = screen.width;
    for ty in 0..tmpl.h {
        let row = ((y + ty) * sw + x) * 3;
        let slice = &screen.rgb[row..row + tmpl.w * 3];
        for &b in slice {
            sum += b as u64;
        }
    }
    let mean = sum as f64 / (tmpl.w * tmpl.h * 3) as f64;
    mean <= 40.0
}

fn search_region(
    screen: &ScreenFrame,
    tmpl: &Template,
    x0: usize,
    y0: usize,
    x1: usize,
    y1: usize,
    step: usize,
    threshold: f32,
) -> Option<(usize, usize, f32)> {
    let mut best: Option<(usize, usize, f32)> = None;
    let mut y = y0;
    while y <= y1 {
        let mut x = x0;
        while x <= x1 {
            let s = ncc_at(screen, tmpl, x, y);
            if s >= threshold && best.map(|b| s > b.2).unwrap_or(true) {
                best = Some((x, y, s));
            }
            x += step;
        }
        y += step;
    }
    best
}

#[inline]
fn ncc_plane(
    plane: &[u8],
    sw: usize,
    tmpl_zm: &[f32],
    tw: usize,
    th: usize,
    t_norm: f32,
    x: usize,
    y: usize,
) -> f32 {
    let n = (tw * th) as f32;
    let mut sum_i = 0.0f32;
    let mut sum_i2 = 0.0f32;
    let mut dot = 0.0f32;
    let mut ti = 0usize;
    for ty in 0..th {
        let row = (y + ty) * sw + x;
        let srow = &plane[row..row + tw];
        let trow = &tmpl_zm[ti..ti + tw];
        for k in 0..tw {
            let v = srow[k] as f32;
            sum_i += v;
            sum_i2 += v * v;
            dot += v * trow[k];
        }
        ti += tw;
    }
    let var_i = sum_i2 - (sum_i * sum_i) / n;
    if var_i <= 1e-5 {
        return 0.0;
    }
    dot / (var_i.sqrt() * t_norm)
}

#[inline]
fn ncc_at(screen: &ScreenFrame, tmpl: &Template, x: usize, y: usize) -> f32 {
    if tmpl.wants_color {
        ncc_rgb(screen, tmpl, x, y)
    } else {
        ncc_plane(&screen.gray, screen.width, &tmpl.gray_zm, tmpl.w, tmpl.h, tmpl.gray_norm, x, y)
    }
}

#[inline]
fn ncc_rgb(screen: &ScreenFrame, tmpl: &Template, x: usize, y: usize) -> f32 {
    if tmpl.rgb_norm < 1e-5 {
        return 0.0;
    }
    let sw = screen.width;
    let tw3 = tmpl.w * 3;
    let th = tmpl.h;
    let n = (tw3 * th) as f32;
    let mut sum_i = 0.0f32;
    let mut sum_i2 = 0.0f32;
    let mut dot = 0.0f32;
    let mut ti = 0usize;
    for ty in 0..th {
        let row = ((y + ty) * sw + x) * 3;
        let srow = &screen.rgb[row..row + tw3];
        let trow = &tmpl.rgb_zm[ti..ti + tw3];
        for k in 0..tw3 {
            let v = srow[k] as f32;
            sum_i += v;
            sum_i2 += v * v;
            dot += v * trow[k];
        }
        ti += tw3;
    }
    let var_i = sum_i2 - (sum_i * sum_i) / n;
    if var_i <= 1e-5 {
        return 0.0;
    }
    dot / (var_i.sqrt() * tmpl.rgb_norm)
}

/// Fast coarse-to-fine best score (0.0..1.0) for [WATCH] diagnostics.
pub fn best_score(screen: &ScreenFrame, tmpl: &Template) -> f32 {
    if screen.width < tmpl.w || screen.height < tmpl.h {
        return 0.0;
    }
    let max_x = screen.width - tmpl.w;
    let max_y = screen.height - tmpl.h;
    if tmpl.w2 >= 4 && tmpl.h2 >= 4 && tmpl.gray2_norm > 1e-4 && screen.w2 >= tmpl.w2 && screen.h2 >= tmpl.h2 {
        let mx2 = screen.w2 - tmpl.w2;
        let my2 = screen.h2 - tmpl.h2;
        let mut top_s = -1.0f32;
        let mut top_x = 0usize;
        let mut top_y = 0usize;
        for y2 in 0..=my2 {
            for x2 in 0..=mx2 {
                let s2 = ncc_plane(&screen.gray2, screen.w2, &tmpl.gray2_zm, tmpl.w2, tmpl.h2, tmpl.gray2_norm, x2, y2);
                if s2 > top_s {
                    top_s = s2;
                    top_x = x2;
                    top_y = y2;
                }
            }
        }
        let fx = top_x * 2;
        let fy = top_y * 2;
        let rx0 = fx.saturating_sub(3);
        let ry0 = fy.saturating_sub(3);
        let rx1 = (fx + 3).min(max_x);
        let ry1 = (fy + 3).min(max_y);
        let mut best = 0.0f32;
        for y in ry0..=ry1 {
            for x in rx0..=rx1 {
                let s = ncc_at(screen, tmpl, x, y);
                if s > best {
                    best = s;
                }
            }
        }
        best
    } else {
        let mut best = 0.0f32;
        for y in 0..=max_y {
            for x in 0..=max_x {
                let s = ncc_at(screen, tmpl, x, y);
                if s > best {
                    best = s;
                }
            }
        }
        best
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_real_templates_odd_offsets() {
        let img_dir = PathBuf::from("../img");
        if !img_dir.is_dir() {
            return;
        }
        let bank = TemplateBank::new(img_dir.clone());
        let names = [
            "checkline.png",
            "check-l1.png",
            "check-l4.png",
            "check-ok1.png",
            "fixnet1.png",
            "fixnetv3.png",
            "stoplogin.png",
            "fixkaibynew.bmp",
            "fixaccep.png",
            "refresh.png",
            "check.png",
        ];
        // Test at odd pixel offset (137, 213) — worst case for 2x/4x pyramid phase alignment
        let px = 137usize;
        let py = 213usize;
        for name in names {
            let full = img_dir.join(name);
            if !full.is_file() {
                continue;
            }
            let raw_bytes = std::fs::read(&full).expect("read tmpl");
            let img = image::load_from_memory(&raw_bytes).expect("decode tmpl").to_rgba8();
            let (tw, th) = img.dimensions();
            // Textured background (not flat)
            let mut bg = vec![0u8; 960 * 540 * 4];
            for y in 0..540usize {
                for x in 0..960usize {
                    let i = (y * 960 + x) * 4;
                    bg[i] = ((x * 7 + y * 13) % 180) as u8;
                    bg[i + 1] = ((x * 11 + y * 5) % 180) as u8;
                    bg[i + 2] = ((x * 3 + y * 17) % 180) as u8;
                    bg[i + 3] = 255;
                }
            }
            for ty in 0..th as usize {
                for tx in 0..tw as usize {
                    let p = img.get_pixel(tx as u32, ty as u32);
                    let di = ((py + ty) * 960 + (px + tx)) * 4;
                    bg[di] = p[0];
                    bg[di + 1] = p[1];
                    bg[di + 2] = p[2];
                    bg[di + 3] = 255;
                }
            }
            let frame = ScreenFrame::from_rgba(960, 540, &bg).expect("frame");
            let tmpl = bank.get(name).expect("tmpl");
            let mut cache = PositionCache::new(false, 20);
            let t0 = std::time::Instant::now();
            let found = cache.find(&frame, &tmpl, name, 0.80);
            let ms = t0.elapsed().as_secs_f64() * 1000.0;
            println!("  {:20} ({:3}x{:2}) -> {:?} in {:.2}ms", name, tw, th, found, ms);
            assert!(
                found.is_some(),
                "FAILED to match real template {} ({}x{}) at odd offset ({},{})",
                name,
                tw,
                th,
                px,
                py
            );
            let (cx, cy, score) = found.unwrap();
            let exp_cx = (px + tw as usize / 2) as i32;
            let exp_cy = (py + th as usize / 2) as i32;
            assert!(
                (cx - exp_cx).abs() <= 1 && (cy - exp_cy).abs() <= 1 && score >= 0.95,
                "Bad match for {}: got ({},{}) score={:.3}, expected ({},{})",
                name,
                cx,
                cy,
                score,
                exp_cx,
                exp_cy
            );
        }
    }
}
