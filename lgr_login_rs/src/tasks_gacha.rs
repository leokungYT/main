use crate::adb::AdbClient;
use crate::tasks_core::{back_to_lobby, clear_floating_net_and_gems, TaskResult};
use crate::vision::{PositionCache, ScreenFrame, TemplateBank};
use crate::worker::{detect_kaiby, find_tmpl, sleep_interruptible, SharedAppState};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};

pub fn process_shopgacha(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> TaskResult {
    let cfg = state.cfg.lock().unwrap().clone();
    if !cfg.shopgacha {
        return TaskResult::Complete;
    }
    state.update_device(dev, "Shop Gacha", "working", None, None);
    state.log(format!("[{}] [SHOPGACHA] Starting...", dev));

    // Step 1: Enter gacha -> shopgacha1
    let mut entered = false;
    let dl_enter = Instant::now() + Duration::from_secs(20);
    while Instant::now() < dl_enter && state.running.load(Ordering::Relaxed) {
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "shopgacha1.png", 0.80) {
            adb.tap(dev, x, y);
            entered = true;
            sleep_interruptible(state, 1200);
            break;
        }
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "gacha.png", 0.80) {
            adb.tap(dev, x, y);
            sleep_interruptible(state, 1500);
            continue;
        }
        sleep_interruptible(state, 500);
    }

    if !entered {
        state.log(format!("[{}] [SHOPGACHA] shopgacha1 not found - skipping", dev));
        back_to_lobby(dev, adb, templates, pos_mem, state, 12);
        return TaskResult::Complete;
    }

    // Step 2: Wait for waitgacha / waitgacha1, clear fixgems, then click shopgacha2.. until stop
    let dl_shop = Instant::now() + Duration::from_secs(180);
    let mut miss = 0u32;
    while Instant::now() < dl_shop && state.running.load(Ordering::Relaxed) {
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };
        if cfg.kaibyskip {
            if let Some(hit) = detect_kaiby(&f, templates, pos_mem) {
                return TaskResult::Kaiby(hit);
            }
        }
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            miss = 0;
            continue;
        }
        if find_tmpl(&f, templates, pos_mem, "shopgachastop1.png", 0.92).is_some()
            || find_tmpl(&f, templates, pos_mem, "shopgachastop.png", 0.92).is_some()
        {
            state.log(format!("[{}] [SHOPGACHA] Done (stop marker)", dev));
            break;
        }
        let mut clicked = false;
        for btn in ["distskip.png", "step3skip.png", "shopgacha2.png", "shopgacha3.png", "shopgacha4.png", "fixok.png"] {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, btn, 0.80) {
                adb.tap(dev, x, y);
                sleep_interruptible(state, 800);
                clicked = true;
                miss = 0;
                break;
            }
        }
        if !clicked {
            miss += 1;
            if miss >= 25 {
                state.log(format!("[{}] [SHOPGACHA] Idle limit -> finishing", dev));
                break;
            }
            sleep_interruptible(state, 500);
        }
    }

    if cfg.swap_shop || cfg.swap_shopevent {
        back_to_lobby(dev, adb, templates, pos_mem, state, 25);
    }
    TaskResult::Complete
}

fn scan_main_heroes(
    frame: &ScreenFrame,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> Option<String> {
    let cfg = state.cfg.lock().unwrap().clone();
    for entry in &cfg.hero_mapping {
        if !entry.enabled {
            continue;
        }
        for ext in [".png", ".bmp"] {
            let rel = format!("ranger-gacha/{}{}", entry.stem, ext);
            if let Some(tmpl) = templates.get(&rel) {
                let key = format!("main_hero:{}", rel);
                if pos_mem.find_bright(frame, &tmpl, &key, 0.90, 0.65).is_some() {
                    return Some(entry.name.clone());
                }
                break;
            }
        }
    }
    None
}

fn scan_low_heroes(
    frame: &ScreenFrame,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    already: &[String],
) -> Vec<String> {
    let cfg = state.cfg.lock().unwrap().clone();
    if !cfg.hero_low_search {
        return Vec::new();
    }
    let mut newly = Vec::new();
    for entry in &cfg.hero_low {
        if !entry.enabled || already.contains(&entry.name) {
            continue;
        }
        let candidates = [
            format!("ranger-gacha/{}", entry.img),
            entry.img.clone(),
        ];
        for rel in candidates {
            if let Some(tmpl) = templates.get(&rel) {
                let key = format!("low_hero:{}", rel);
                if pos_mem.find_bright(frame, &tmpl, &key, 0.90, 0.65).is_some() {
                    newly.push(entry.name.clone());
                    break;
                }
            }
        }
    }
    newly
}

pub fn process_swap_shop(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    skip_event: bool,
    event_heroes: &mut HashMap<String, u32>,
) -> TaskResult {
    let cfg = state.cfg.lock().unwrap().clone();
    let do_event = !skip_event && cfg.swap_shopevent;
    state.update_device(dev, if do_event { "Swap Event" } else { "Swap Shop" }, "working", None, None);
    state.log(format!("[{}] [SWAP] Starting (all_in={}, max={}, event={})", dev, cfg.all_in, cfg.max_gacha, do_event));

    let mut entered_gacha = false;
    let mut gacha_count: u32 = 0;
    let mut found_low: Vec<String> = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(900);

    let build_prefix = |ev_map: &HashMap<String, u32>, lows: &[String], main_name: Option<&str>| -> Option<String> {
        let mut s = String::new();
        let mut ev_keys: Vec<&String> = ev_map.keys().collect();
        ev_keys.sort();
        for k in ev_keys {
            let v = ev_map[k];
            if v > 0 {
                s.push_str(&format!("{}x{}+", k.trim_end_matches('+'), v));
            }
        }
        for l in lows {
            s.push_str(l);
        }
        if let Some(m) = main_name {
            s.push_str(m);
        }
        if s.is_empty() { None } else { Some(s) }
    };

    while Instant::now() < deadline && state.running.load(Ordering::Relaxed) {
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };

        // Kaiby check
        if cfg.kaibyskip {
            if let Some(hit) = detect_kaiby(&f, templates, pos_mem) {
                return TaskResult::Kaiby(hit);
            }
        }
        if find_tmpl(&f, templates, pos_mem, "kaibyswap_shop.png", 0.92).is_some() {
            return TaskResult::Kaiby("kaibyswap_shop.png".to_string());
        }

        // Always check Hero_low
        let new_lows = scan_low_heroes(&f, templates, pos_mem, state, &found_low);
        if !new_lows.is_empty() {
            for nl in new_lows {
                state.log(format!("[{}] [HERO-LOW] Found {}", dev, nl));
                found_low.push(nl);
            }
            if !cfg.hero_low_enabled {
                let main_h = scan_main_heroes(&f, templates, pos_mem, state);
                if let Some(prefix) = build_prefix(event_heroes, &found_low, main_h.as_deref()) {
                    return TaskResult::BackupComplete(prefix);
                }
            }
        }

        // Always check main heroes
        if let Some(main_name) = scan_main_heroes(&f, templates, pos_mem, state) {
            state.log(format!("[{}] 🏆 [HERO] Found {}", dev, main_name));
            if let Some(prefix) = build_prefix(event_heroes, &found_low, Some(&main_name)) {
                return TaskResult::BackupComplete(prefix);
            }
        }

        // Clear floating net & gems
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }

        // fixrandom1 -> fixrandom2
        if find_tmpl(&f, templates, pos_mem, "fixrandom1.bmp", 0.85).is_some() {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "fixrandom2.bmp", 0.85) {
                adb.tap(dev, x, y);
                sleep_interruptible(state, 800);
                continue;
            }
        }

        // fixbuggacha
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "fixbuggacha.png", 0.85) {
            adb.tap(dev, x, y);
            sleep_interruptible(state, 1000);
            continue;
        }

        // Exit conditions: clear-ruby / gachaout / gachaout1
        if find_tmpl(&f, templates, pos_mem, "clear-ruby.bmp", 0.93).is_some() {
            if let Some(prefix) = build_prefix(event_heroes, &found_low, None) {
                return TaskResult::BackupComplete(prefix);
            }
            return TaskResult::RandomFail;
        }
        let gachaout_hit = if cfg.all_in {
            find_tmpl(&f, templates, pos_mem, "gachaout1.png", 0.93).is_some()
        } else {
            find_tmpl(&f, templates, pos_mem, "gachaout.png", 0.93).is_some()
                || find_tmpl(&f, templates, pos_mem, "gachaout1.png", 0.93).is_some()
        };
        if gachaout_hit {
            if let Some(prefix) = build_prefix(event_heroes, &found_low, None) {
                return TaskResult::BackupComplete(prefix);
            }
            return TaskResult::RandomFail;
        }

        // stopgacha7
        if find_tmpl(&f, templates, pos_mem, "stopgacha7.png", 0.93).is_some() {
            if cfg.all_in {
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "stopgacha6.png", 0.82) {
                    adb.tap(dev, x, y);
                    sleep_interruptible(state, 900);
                    continue;
                }
            }
            if let Some(prefix) = build_prefix(event_heroes, &found_low, None) {
                return TaskResult::BackupComplete(prefix);
            }
            return TaskResult::RandomFail;
        }

        // Entry: gacha.png -> clear fixgems -> gachaslot / gachaslot-event
        if !entered_gacha {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "gacha.png", 0.82) {
                adb.tap(dev, x, y);
                sleep_interruptible(state, 1200);
                // Clear fixgems immediately if present
                if let Some(fg) = adb.capture_screen(dev) {
                    let _ = clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &fg);
                }
                if do_event {
                    // Wait for gachaslot-event.bmp with NO timeout until found
                    state.log(format!("[{}] [SWAP-EVENT] Waiting for gachaslot-event.bmp...", dev));
                    while state.running.load(Ordering::Relaxed) {
                        if let Some(ef) = adb.capture_screen(dev) {
                            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &ef) {
                                continue;
                            }
                            if let Some((ex, ey, _)) = find_tmpl(&ef, templates, pos_mem, "gachaslot-event.bmp", 0.82) {
                                adb.tap(dev, ex, ey);
                                sleep_interruptible(state, 1000);
                                let ev_res = run_swap_shopevent(dev, adb, templates, pos_mem, state, event_heroes);
                                if !cfg.swap_shop {
                                    if let Some(prefix) = build_prefix(event_heroes, &found_low, None) {
                                        return TaskResult::BackupComplete(prefix);
                                    }
                                    return ev_res;
                                }
                                entered_gacha = false;
                                break;
                            }
                        }
                        sleep_interruptible(state, 400);
                    }
                    continue;
                } else if cfg.channels_img {
                    if let Some(sf) = adb.capture_screen(dev) {
                        if let Some((sx, sy, _)) = find_tmpl(&sf, templates, pos_mem, "gachaslot.png", 0.82) {
                            adb.tap(dev, sx, sy);
                            entered_gacha = true;
                            sleep_interruptible(state, 1000);
                            continue;
                        }
                    }
                } else if let Some(&(cx, cy)) = cfg.channels.get(&cfg.channel) {
                    if cfg.channel == "ch4" || cfg.channel == "ch5" {
                        adb.swipe(dev, 852, 316, 855, 116, 1500);
                        sleep_interruptible(state, 400);
                    }
                    adb.tap(dev, cx, cy);
                    entered_gacha = true;
                    sleep_interruptible(state, 1000);
                    continue;
                }
            }
        }

        // Gacha roll sequence buttons
        let mut tapped = false;
        for btn in [
            "gachaslot.png",
            "gacha1.png",
            "gacha2.png",
            "gacha3.png",
            "stopgacha1.png",
            "stopgacha2.png",
            "stopgacha3.png",
            "stopgacha4.png",
            "stopgacha5.png",
            "stopgacha6.png",
        ] {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, btn, 0.84) {
                if btn == "gacha1.png" || btn == "stopgacha4.png" {
                    gacha_count += 1;
                    if cfg.max_gacha > 0 && gacha_count > cfg.max_gacha {
                        if let Some(prefix) = build_prefix(event_heroes, &found_low, None) {
                            return TaskResult::BackupComplete(prefix);
                        }
                        return TaskResult::RandomFail;
                    }
                }
                adb.tap(dev, x, y);
                entered_gacha = true;
                sleep_interruptible(state, 700);
                tapped = true;
                break;
            }
        }
        if !tapped {
            sleep_interruptible(state, 450);
        }
    }

    if let Some(prefix) = build_prefix(event_heroes, &found_low, None) {
        return TaskResult::BackupComplete(prefix);
    }
    TaskResult::RandomFail
}

fn run_swap_shopevent(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    event_heroes: &mut HashMap<String, u32>,
) -> TaskResult {
    state.log(format!("[{}] [SWAP-EVENT] Running event gacha sequence (no timeout)...", dev));
    // Collect event hero templates from img/hero-event/
    let mut ev_imgs: Vec<(String, String)> = Vec::new();
    if let Ok(rd) = fs::read_dir(Path::new("img").join("hero-event")) {
        for e in rd.flatten() {
            if e.path().is_file() {
                let n = e.file_name().to_string_lossy().to_string();
                let low = n.to_ascii_lowercase();
                if low.ends_with(".png") || low.ends_with(".bmp") {
                    let stem = Path::new(&n).file_stem().and_then(|s| s.to_str()).unwrap_or(&n).to_string();
                    ev_imgs.push((stem, format!("hero-event/{}", n)));
                }
            }
        }
    }

    while state.running.load(Ordering::Relaxed) {
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }
        for (disp, rel) in &ev_imgs {
            if let Some(tmpl) = templates.get(rel) {
                if pos_mem.find_bright(&f, &tmpl, rel, 0.85, 0.65).is_some() {
                    let c = event_heroes.entry(disp.clone()).or_insert(0);
                    if *c == 0 {
                        *c = 1;
                        state.log(format!("[{}] [EVENT-HERO] Found {}", dev, disp));
                    }
                }
            }
        }
        if find_tmpl(&f, templates, pos_mem, "stopstep2.png", 0.85).is_some() {
            state.log(format!("[{}] [SWAP-EVENT] stopstep2.png -> done", dev));
            return TaskResult::Complete;
        }
        for btn in ["gachaevent1.png", "gachaevent2.png", "gachaevent3.png", "gachaevent4.png", "fixok.png"] {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, btn, 0.84) {
                adb.tap(dev, x, y);
                sleep_interruptible(state, 700);
                break;
            }
        }
        sleep_interruptible(state, 400);
    }
    TaskResult::Stopped
}

pub fn process_auto_trade(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) {
    state.update_device(dev, "Auto Trade", "working", None, None);
    for btn in ["swap_shop.png", "swap_shop1.png", "swap_shop2.png", "swap_shop3.png", "swap_shop4.png", "fixok.png"] {
        let dl = Instant::now() + Duration::from_secs(8);
        while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
            if let Some(f) = adb.capture_screen(dev) {
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, btn, 0.82) {
                    adb.tap(dev, x, y);
                    sleep_interruptible(state, 800);
                    break;
                }
            }
            sleep_interruptible(state, 400);
        }
    }
    back_to_lobby(dev, adb, templates, pos_mem, state, 10);
}
