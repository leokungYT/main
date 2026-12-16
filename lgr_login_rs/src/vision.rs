use image::GenericImageView;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

pub struct ScreenFrame {
    pub width: usize,
    pub height: usize,
    pub gray: Vec<u8>,
    pub rgb: Vec<u8>, // 3 bytes per pixel (R, G, B)
    // 2x and 4x downsampled grayscale pyramids for ultra-fast coarse-to-fine matching (200x faster!)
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
            let (rg, rr) = resize_nn_raw(&gray, &rgb, w, h, 960, 540);
            (960, 540, rg, rr)
        } else {
            (w, h, gray, rgb)
        };
        let (w2, h2, gray2) = box_downsample_2x(&fgray, fw, fh);
        let (w4, h4, gray4) = box_downsample_2x(&gray2, w2, h2);
        Some(Self {
            width: fw,
            height: fh,
            gray: fgray,
            rgb: frgb,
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
        let dark = self.gray.iter().filter(|&&v| v <= 50).count();
        dark as f64 / self.gray.len() as f64
    }
}

fn resize_nn_raw(gray: &[u8], rgb: &[u8], w: usize, h: usize, nw: usize, nh: usize) -> (Vec<u8>, Vec<u8>) {
    let mut ogray = vec![0u8; nw * nh];
    let mut orgb = vec![0u8; nw * nh * 3];
    for ny in 0..nh {
        let sy = (ny * h) / nh;
        for nx in 0..nw {
            let sx = (nx * w) / nw;
            let si = sy * w + sx;
            let di = ny * nw + nx;
            ogray[di] = gray[si];
            orgb[di * 3] = rgb[si * 3];
            orgb[di * 3 + 1] = rgb[si * 3 + 1];
            orgb[di * 3 + 2] = rgb[si * 3 + 2];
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

        // 2) Pyramid coarse-to-fine full-screen search (200x faster than full-res!)
        let mut best: Option<(usize, usize, f32)> = None;

        if tmpl.w4 >= 4 && tmpl.h4 >= 4 && tmpl.gray4_norm > 1e-4 && screen.w4 >= tmpl.w4 && screen.h4 >= tmpl.h4 {
            let mx4 = screen.w4 - tmpl.w4;
            let my4 = screen.h4 - tmpl.h4;
            let coarse_th = (threshold - 0.24).max(0.45);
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
                    }
                }
                if best.map(|b| b.2 >= 0.96).unwrap_or(false) {
                    break;
                }
            }
        } else if tmpl.w2 >= 4 && tmpl.h2 >= 4 && tmpl.gray2_norm > 1e-4 && screen.w2 >= tmpl.w2 && screen.h2 >= tmpl.h2 {
            let mx2 = screen.w2 - tmpl.w2;
            let my2 = screen.h2 - tmpl.h2;
            let coarse_th = (threshold - 0.18).max(0.45);
            for y2 in 0..=my2 {
                for x2 in 0..=mx2 {
                    let s2 = ncc_plane(&screen.gray2, screen.w2, &tmpl.gray2_zm, tmpl.w2, tmpl.h2, tmpl.gray2_norm, x2, y2);
                    if s2 >= coarse_th {
                        let fx = x2 * 2;
                        let fy = y2 * 2;
                        let rx0 = fx.saturating_sub(2);
                        let ry0 = fy.saturating_sub(2);
                        let rx1 = (fx + 2).min(max_x);
                        let ry1 = (fy + 2).min(max_y);
                        if let Some((bx, by, bs)) = search_region(screen, tmpl, rx0, ry0, rx1, ry1, 1, threshold) {
                            if verify_dim_guard(screen, tmpl, bx, by) && best.map(|b| bs > b.2).unwrap_or(true) {
                                best = Some((bx, by, bs));
                                if bs >= 0.96 {
                                    break;
                                }
                            }
                        }
                    }
                }
                if best.map(|b| b.2 >= 0.96).unwrap_or(false) {
                    break;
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
