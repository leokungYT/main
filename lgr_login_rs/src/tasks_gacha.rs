use crate::adb::AdbClient;
use crate::tasks_core::{clear_floating_net_and_gems, TaskResult};
use crate::vision::{PositionCache, ScreenFrame, TemplateBank};
use crate::worker::{detect_kaiby, find_tmpl, sleep_interruptible, SharedAppState};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};

// =========================================================================
// Helper: clear fixgems / fixnewgacha popup (with max-clears guard)
// =========================================================================
fn clear_fixgems_once(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    frame: &ScreenFrame,
    clears: &mut u32,
    max_clears: u32,
) -> bool {
    if *clears >= max_clears {
        return false;
    }
    let hit = find_tmpl(frame, templates, pos_mem, "fixgems.png", 0.80).is_some()
        || find_tmpl(frame, templates, pos_mem, "fixnewgacha.png", 0.88).is_some();
    if !hit {
        return false;
    }
    let (tx, ty) = find_tmpl(frame, templates, pos_mem, "fixgems1.png", 0.80)
        .map(|(x, y, _)| (x, y))
        .unwrap_or((476, 394));
    *clears += 1;
    state.log(format!(
        "[{}] [GEMS] fixgems/fixnewgacha -> tap ({},{}) (#{})",
        dev, tx, ty, *clears
    ));
    adb.tap(dev, tx, ty);
    sleep_interruptible(state, 900);
    true
}

// =========================================================================
// Helper: finish_shopgacha (Triple-BACK spam until cancel.png if swap_shop)
// =========================================================================
fn finish_shopgacha(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    swap_shop_enabled: bool,
    gems_clears: &mut u32,
) -> TaskResult {
    if !swap_shop_enabled {
        return TaskResult::Complete;
    }
    state.log(format!(
        "[{}] [SHOPGACHA] Triple-BACK spam until cancel.png -> swap_shop",
        dev
    ));
    let mut back_count = 0u32;
    while state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, gems_clears, 15) {
                continue;
            }
            if let Some((cx, cy, _)) = find_tmpl(&f, templates, pos_mem, "cancel.png", 0.85) {
                state.log(format!(
                    "[{}] [SHOPGACHA] Found cancel.png ({},{}) -> tap & stop",
                    dev, cx, cy
                ));
                adb.tap(dev, cx, cy);
                sleep_interruptible(state, 1000);
                break;
            }
        }
        if back_count >= 30 {
            state.log(format!(
                "[{}] [SHOPGACHA] 30 BACKs reached -> moving to swap_shop",
                dev
            ));
            break;
        }
        for _ in 0..3 {
            adb.keyevent(dev, "4");
        }
        back_count += 3;
        state.log(format!(
            "[{}] [SHOPGACHA] Triple Back (Total: {})",
            dev, back_count
        ));
        sleep_interruptible(state, 350);
    }
    TaskResult::Complete
}

// =========================================================================
// 1. process_shopgacha — exact 1:1 port of login.py L8461-9014
// =========================================================================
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
    let swap_shop_enabled = cfg.swap_shop || cfg.swap_shopevent;
    state.update_device(dev, "Shop Gacha", "working", None, None);
    state.log(format!("[{}] [SHOPGACHA] Starting...", dev));

    let mut gems_clears = 0u32;

    // Step 1: Entry (event.png or gacha.png within 8s)
    let entry_dl = Instant::now() + Duration::from_secs(8);
    let mut entered = false;
    while Instant::now() < entry_dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, &mut gems_clears, 15) {
                continue;
            }
            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                continue;
            }
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "event.png", 0.85) {
                state.log(format!("[{}] [SHOPGACHA] Entry -> tap event.png ({},{})", dev, x, y));
                adb.tap(dev, x, y);
                entered = true;
                break;
            }
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "gacha.png", 0.80) {
                state.log(format!("[{}] [SHOPGACHA] Entry -> tap gacha.png ({},{})", dev, x, y));
                adb.tap(dev, x, y);
                entered = true;
                break;
            }
        }
        sleep_interruptible(state, 500);
    }
    if entered {
        sleep_interruptible(state, 2000);
    }

    let initial_sequence = ["shopgacha1.png", "shopgacha2.png"];
    let loop_sequence = ["shopgacha3.png", "shopgacha4.png", "shopgacha5.png", "shopgacha6.png"];
    let mut current_initial_step: usize = 0;
    let mut in_loop = false;

    let mut repeat_counter: HashMap<&str, u32> = HashMap::new();
    let max_repeats = 2u32;
    let mut last_clicked_img: Option<&str> = None;

    let mut shopgacha5_clicked = false;
    let mut check_shopgacha2_count = 0u32;
    let max_check_shopgacha2 = 8u32;

    let mut not_found_count = 0u32;
    let max_not_found = 30u32;
    let mut loop_start_time = Instant::now();
    let max_loop_time = Duration::from_secs(300);
    let mut wait_in_shop_started: Option<Instant> = None;
    let max_wait_in_shop = Duration::from_secs(600);

    while state.running.load(Ordering::Relaxed) {
        let waiting_in_shop = (!in_loop) && current_initial_step > 0;
        if !waiting_in_shop {
            wait_in_shop_started = None;
            if loop_start_time.elapsed() > max_loop_time {
                state.log(format!("[{}] [SHOPGACHA] 300s timeout -> finishing", dev));
                return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
            }
        } else {
            let ws = wait_in_shop_started.get_or_insert_with(Instant::now);
            if ws.elapsed() > max_wait_in_shop {
                state.log(format!("[{}] [SHOPGACHA] 600s wait-in-shop timeout -> finishing", dev));
                return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
            }
        }

        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };
        if cfg.kaibyskip {
            if let Some(hit) = detect_kaiby(&f, templates, pos_mem) {
                return TaskResult::Kaiby(hit);
            }
        }
        if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, &mut gems_clears, 15) {
            continue;
        }
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }

        // Stop markers (strict 0.93)
        if find_tmpl(&f, templates, pos_mem, "shopgachastop.png", 0.93).is_some() {
            state.log(format!("[{}] [SHOPGACHA] Found shopgachastop.png (SOLD OUT)", dev));
            if swap_shop_enabled {
                return finish_shopgacha(dev, adb, templates, pos_mem, state, true, &mut gems_clears);
            }
            return TaskResult::RandomFail;
        }
        if find_tmpl(&f, templates, pos_mem, "shopgachastop1.png", 0.93).is_some() {
            state.log(format!("[{}] [SHOPGACHA] Found shopgachastop1.png -> done", dev));
            return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
        }

        // Phase 1: initial_sequence (shopgacha1 -> waitgacha + fixgems -> shopgacha2)
        if !in_loop {
            if current_initial_step < initial_sequence.len() {
                let current_img = initial_sequence[current_initial_step];
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, current_img, 0.80) {
                    state.log(format!("[{}] [SHOPGACHA] Found {} -> tap ({},{})", dev, current_img, x, y));
                    if current_img == "shopgacha2.png" {
                        state.log(format!("[{}] [SHOPGACHA] Waiting 5s before shopgacha2...", dev));
                        sleep_interruptible(state, 5000);
                    }
                    adb.tap(dev, x, y);
                    current_initial_step += 1;
                    last_clicked_img = Some(current_img);
                    sleep_interruptible(state, if current_img == "shopgacha2.png" { 3000 } else { 1000 });

                    // Post-click stop check
                    if let Some(cf) = adb.capture_screen(dev) {
                        if find_tmpl(&cf, templates, pos_mem, "shopgachastop.png", 0.93).is_some() {
                            if swap_shop_enabled {
                                return finish_shopgacha(dev, adb, templates, pos_mem, state, true, &mut gems_clears);
                            }
                            return TaskResult::RandomFail;
                        }
                        if find_tmpl(&cf, templates, pos_mem, "shopgachastop1.png", 0.93).is_some() {
                            return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
                        }
                    }

                    // After shopgacha1: wait for waitgacha / waitgacha1, then check fixgems for 8s
                    if current_img == "shopgacha1.png" {
                        if let Some(res) = wait_gacha_then_gems(
                            dev,
                            adb,
                            templates,
                            pos_mem,
                            state,
                            swap_shop_enabled,
                            cfg.kaibyskip,
                            &mut gems_clears,
                        ) {
                            return res;
                        }
                    }
                    not_found_count = 0;
                } else {
                    not_found_count += 1;
                    if current_initial_step == 0 && not_found_count >= max_not_found {
                        state.log(format!(
                            "[{}] [SHOPGACHA] shopgacha1 not found {}x -> skipping to shopgacha2",
                            dev, max_not_found
                        ));
                        current_initial_step = 1;
                        not_found_count = 0;
                        continue;
                    }
                    sleep_interruptible(state, 500);
                }
                continue;
            } else {
                in_loop = true;
                last_clicked_img = None;
                loop_start_time = Instant::now();
            }
        }

        // Phase 2: loop_sequence (shopgacha3 -> shopgacha4 -> shopgacha5 -> shopgacha6)
        let mut found_any = false;
        if shopgacha5_clicked && check_shopgacha2_count < max_check_shopgacha2 {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "shopgacha2.png", 0.80) {
                state.log(format!(
                    "[{}] [SHOPGACHA] Loop-back shopgacha2 -> wait 5s & tap ({},{})",
                    dev, x, y
                ));
                sleep_interruptible(state, 5000);
                adb.tap(dev, x, y);
                sleep_interruptible(state, 3000);
                shopgacha5_clicked = false;
                check_shopgacha2_count = 0;
                found_any = true;
                not_found_count = 0;
            } else {
                check_shopgacha2_count += 1;
                if check_shopgacha2_count >= max_check_shopgacha2 {
                    state.log(format!(
                        "[{}] [SHOPGACHA] shopgacha2 not found after {} tries -> finishing",
                        dev, max_check_shopgacha2
                    ));
                    return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
                }
            }
            if found_any {
                sleep_interruptible(state, 500);
                continue;
            }
        }

        for img in loop_sequence {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, img, 0.80) {
                if last_clicked_img == Some(img) {
                    let cnt = repeat_counter.entry(img).or_insert(0);
                    *cnt += 1;
                    if *cnt >= max_repeats {
                        continue;
                    }
                } else {
                    repeat_counter.insert(img, 1);
                }

                // Before shopgacha4.png: check gachaout.png for 5s
                if img == "shopgacha4.png" {
                    state.log(format!("[{}] [SHOPGACHA] Pre-check gachaout.png 5s before shopgacha4", dev));
                    let go_dl = Instant::now() + Duration::from_secs(5);
                    let mut go_hit = false;
                    while Instant::now() < go_dl && state.running.load(Ordering::Relaxed) {
                        if let Some(gf) = adb.capture_screen(dev) {
                            if find_tmpl(&gf, templates, pos_mem, "gachaout.png", 0.93).is_some() {
                                go_hit = true;
                                break;
                            }
                        }
                        sleep_interruptible(state, 500);
                    }
                    if go_hit {
                        state.log(format!("[{}] [SHOPGACHA] gachaout.png before shopgacha4 -> finish", dev));
                        return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
                    }
                }

                state.log(format!("[{}] [SHOPGACHA] Found {} -> tap ({},{})", dev, img, x, y));
                adb.tap(dev, x, y);
                last_clicked_img = Some(img);
                found_any = true;
                not_found_count = 0;

                if img == "shopgacha5.png" {
                    shopgacha5_clicked = true;
                    check_shopgacha2_count = 0;
                }
                sleep_interruptible(state, 2000);

                if let Some(cf) = adb.capture_screen(dev) {
                    if find_tmpl(&cf, templates, pos_mem, "shopgachastop.png", 0.93).is_some() {
                        if swap_shop_enabled {
                            return finish_shopgacha(dev, adb, templates, pos_mem, state, true, &mut gems_clears);
                        }
                        return TaskResult::RandomFail;
                    }
                    if find_tmpl(&cf, templates, pos_mem, "shopgachastop1.png", 0.93).is_some() {
                        return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
                    }
                }
                break;
            }
        }

        if !found_any {
            not_found_count += 1;
            if not_found_count >= max_not_found {
                state.log(format!(
                    "[{}] [SHOPGACHA] No button {}x -> finishing",
                    dev, max_not_found
                ));
                return finish_shopgacha(dev, adb, templates, pos_mem, state, swap_shop_enabled, &mut gems_clears);
            }
            last_clicked_img = None;
            repeat_counter.clear();
            sleep_interruptible(state, 1000);
        } else {
            sleep_interruptible(state, 500);
        }
    }

    TaskResult::Stopped
}

fn wait_gacha_then_gems(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    swap_shop_enabled: bool,
    kaibyskip: bool,
    gems_clears: &mut u32,
) -> Option<TaskResult> {
    state.log(format!("[{}] [SHOPGACHA] Waiting for waitgacha / waitgacha1...", dev));
    let wait_dl = Instant::now() + Duration::from_secs(600);
    let mut rounds = 0u32;
    let mut seen = false;

    while !seen && state.running.load(Ordering::Relaxed) {
        if Instant::now() > wait_dl {
            return Some(finish_shopgacha(
                dev,
                adb,
                templates,
                pos_mem,
                state,
                swap_shop_enabled,
                gems_clears,
            ));
        }
        if let Some(f) = adb.capture_screen(dev) {
            if kaibyskip {
                if let Some(hit) = detect_kaiby(&f, templates, pos_mem) {
                    return Some(TaskResult::Kaiby(hit));
                }
            }
            if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, gems_clears, 15) {
                continue;
            }
            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                continue;
            }
            if find_tmpl(&f, templates, pos_mem, "waitgacha.png", 0.80).is_some()
                || find_tmpl(&f, templates, pos_mem, "waitgacha1.png", 0.80).is_some()
            {
                seen = true;
                break;
            }
            if find_tmpl(&f, templates, pos_mem, "shopgachastop.png", 0.93).is_some() {
                if swap_shop_enabled {
                    return Some(finish_shopgacha(dev, adb, templates, pos_mem, state, true, gems_clears));
                }
                return Some(TaskResult::RandomFail);
            }
            if find_tmpl(&f, templates, pos_mem, "shopgachastop1.png", 0.93).is_some() {
                return Some(finish_shopgacha(
                    dev,
                    adb,
                    templates,
                    pos_mem,
                    state,
                    swap_shop_enabled,
                    gems_clears,
                ));
            }
            // Skip tutorial speech bubbles if blocking
            for sk in ["distskip.png", "step3skip.png"] {
                if let Some((sx, sy, _)) = find_tmpl(&f, templates, pos_mem, sk, 0.85) {
                    adb.tap(dev, sx, sy);
                    sleep_interruptible(state, 1000);
                    break;
                }
            }
            // Bounced back to Lobby? Re-enter gacha -> shopgacha1
            if rounds % 6 == 5 {
                if let Some((gx, gy, _)) = find_tmpl(&f, templates, pos_mem, "gacha.png", 0.80) {
                    state.log(format!("[{}] [SHOPGACHA] Back in Lobby -> re-enter gacha", dev));
                    adb.tap(dev, gx, gy);
                    sleep_interruptible(state, 2000);
                    for _ in 0..10 {
                        if let Some(f2) = adb.capture_screen(dev) {
                            if let Some((s1x, s1y, _)) = find_tmpl(&f2, templates, pos_mem, "shopgacha1.png", 0.80) {
                                adb.tap(dev, s1x, s1y);
                                sleep_interruptible(state, 1000);
                                break;
                            }
                        }
                        sleep_interruptible(state, 1000);
                    }
                }
            }
        }
        rounds += 1;
        sleep_interruptible(state, 500);
    }

    if !seen {
        return Some(TaskResult::Stopped);
    }

    // Check fixgems for 8s after waitgacha
    let gems_dl = Instant::now() + Duration::from_secs(8);
    while Instant::now() < gems_dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, gems_clears, 15) {
                return None;
            }
        }
        sleep_interruptible(state, 500);
    }
    None
}

// =========================================================================
// Hero Scanners (main + Hero_low)
// =========================================================================
fn scan_main_heroes(
    frame: &ScreenFrame,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> Option<(String, String)> {
    let cfg = state.cfg.lock().unwrap().clone();
    for entry in &cfg.hero_mapping {
        if !entry.enabled {
            continue;
        }
        for ext in [".png", ".bmp", ".jpg", ".jpeg"] {
            let rel = format!("ranger-gacha/{}{}", entry.stem, ext);
            if let Some(tmpl) = templates.get(&rel) {
                let key = format!("main_hero:{}", rel);
                if pos_mem.find_bright(frame, &tmpl, &key, 0.90, 0.65).is_some() {
                    return Some((entry.stem.clone(), entry.name.clone()));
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
        let candidates = [format!("ranger-gacha/{}", entry.img), entry.img.clone()];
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

// =========================================================================
// Helper: search_gachaslot_image (exact 1:1 port of login.py L6604)
// =========================================================================
fn search_gachaslot_image(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    img_name: &str,
    until_found: bool,
) -> Option<(i32, i32)> {
    let max_swipes = 5u32;
    let mut swipe_count = 0u32;
    let mut dir_down = true;
    let mut gems_clears = 0u32;

    while state.running.load(Ordering::Relaxed) {
        if !until_found && swipe_count > max_swipes {
            return None;
        }
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };
        if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, &mut gems_clears, 20) {
            continue;
        }
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }
        if until_found {
            if let Some((gx, gy, _)) = find_tmpl(&f, templates, pos_mem, "gacha.png", 0.90) {
                state.log(format!(
                    "[{}] [SLOT] Back in Lobby while searching {} -> re-tap gacha.png",
                    dev, img_name
                ));
                adb.tap(dev, gx, gy);
                sleep_interruptible(state, 2000);
                continue;
            }
        }
        if let Some((sx, sy, sc)) = find_tmpl(&f, templates, pos_mem, img_name, 0.80) {
            state.log(format!(
                "[{}] [SLOT] Found {} ({:.2}) at ({},{})",
                dev, img_name, sc, sx, sy
            ));
            return Some((sx, sy));
        }
        if until_found || swipe_count < max_swipes {
            if dir_down {
                adb.swipe(dev, 824, 240, 808, 109, 800);
            } else {
                adb.swipe(dev, 808, 109, 824, 240, 800);
            }
            swipe_count += 1;
            if until_found && swipe_count >= max_swipes {
                swipe_count = 0;
                dir_down = !dir_down;
            }
            sleep_interruptible(state, 1000);
        } else {
            return None;
        }
    }
    None
}

// =========================================================================
// 2. process_swap_shop — exact 1:1 port of login.py L9896-10630
// =========================================================================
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
    state.update_device(
        dev,
        if do_event { "Swap Event" } else { "Swap Shop" },
        "working",
        None,
        None,
    );
    state.log(format!(
        "[{}] [SWAP] Starting (all_in={}, max={}, event={}, channels_img={})",
        dev, cfg.all_in, cfg.max_gacha, do_event, cfg.channels_img
    ));

    let mut found_initial_swap_shop = false;
    let mut checked_waitgacha = false;
    let mut first_seq_pos: usize = 0;
    let mut second_seq_pos: usize = 0;
    let mut gacha_count: u32 = 0;
    let mut found_low: Vec<String> = Vec::new();
    let mut slot_found_names: Vec<String> = Vec::new();
    let mut slot_round: u32 = 1;
    let slot_max_rounds: u32 = 3;
    let mut stopgacha4_clicked = false;
    let mut stopgacha4_streak: u32 = 0;
    let mut stopgacha4_prev = false;
    let mut last_gacha1_check = Instant::now();
    let mut current_img_start = Instant::now();
    let mut gems_clears = 0u32;
    let deadline = Instant::now() + Duration::from_secs(1200);

    let build_prefix = |ev_map: &HashMap<String, u32>, lows: &[String], slots: &[String], main_name: Option<&str>| -> Option<String> {
        let mut s = String::new();
        let mut ev_keys: Vec<&String> = ev_map.keys().collect();
        ev_keys.sort();
        for k in ev_keys {
            let v = ev_map[k];
            if v > 0 {
                s.push_str(&format!("{}x{}+", k.trim_end_matches('+'), v));
            }
        }
        let push_plus = |dst: &mut String, part: &str| {
            if !part.is_empty() {
                dst.push_str(part);
                if !part.ends_with('+') {
                    dst.push('+');
                }
            }
        };
        for l in lows {
            push_plus(&mut s, l);
        }
        for sl in slots {
            push_plus(&mut s, sl);
        }
        if let Some(m) = main_name {
            push_plus(&mut s, m);
        }
        if s.is_empty() { None } else { Some(s) }
    };

    let finish_no_main = |ev_map: &HashMap<String, u32>, lows: &[String], slots: &[String]| -> TaskResult {
        if let Some(prefix) = build_prefix(ev_map, lows, slots, None) {
            TaskResult::BackupComplete(prefix)
        } else {
            TaskResult::RandomFail
        }
    };

    // Quick check gachaout after a tap (only when !all_in)
    let check_gachaout_quick = |dur_ms: u64,
                                adb: &AdbClient,
                                templates: &TemplateBank,
                                pos_mem: &mut PositionCache,
                                state: &SharedAppState|
     -> bool {
        if cfg.all_in || dur_ms == 0 {
            return false;
        }
        let dl = Instant::now() + Duration::from_millis(dur_ms);
        while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
            if let Some(gf) = adb.capture_screen(dev) {
                if find_tmpl(&gf, templates, pos_mem, "gachaout.png", 0.93).is_some()
                    || find_tmpl(&gf, templates, pos_mem, "gachaout1.png", 0.93).is_some()
                {
                    return true;
                }
            }
            sleep_interruptible(state, 150);
        }
        false
    };

    // Initial event.png click if present
    if let Some(f0) = adb.capture_screen(dev) {
        if let Some((ex, ey, _)) = find_tmpl(&f0, templates, pos_mem, "event.png", 0.85) {
            state.log(format!("[{}] [SWAP] Initial event.png -> tap ({},{})", dev, ex, ey));
            adb.tap(dev, ex, ey);
            sleep_interruptible(state, 2000);
        }
    }

    while Instant::now() < deadline && state.running.load(Ordering::Relaxed) {
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };

        if !stopgacha4_prev {
            stopgacha4_streak = 0;
        }
        stopgacha4_prev = false;

        // 1) Kaiby check
        if cfg.kaibyskip {
            if let Some(hit) = detect_kaiby(&f, templates, pos_mem) {
                return TaskResult::Kaiby(hit);
            }
        }
        if find_tmpl(&f, templates, pos_mem, "kaibyswap_shop.png", 0.93).is_some() {
            return TaskResult::Kaiby("kaibyswap_shop.png".to_string());
        }

        // 1.5) Floating fixnetswapshop1 -> tap fixnetswapshop2 (fallback 0.68 / cancel.png) and continue normally
        if find_tmpl(&f, templates, pos_mem, "fixnetswapshop1.png", 0.75).is_some() {
            let mut tapped = false;
            if let Some((x2, y2, _)) = find_tmpl(&f, templates, pos_mem, "fixnetswapshop2.png", 0.75)
                .or_else(|| find_tmpl(&f, templates, pos_mem, "fixnetswapshop2.png", 0.68))
                .or_else(|| find_tmpl(&f, templates, pos_mem, "cancel.png", 0.75))
            {
                state.log(format!("[{}] 🌐 พบ fixnetswapshop1 -> กด fixnetswapshop2 ({},{})", dev, x2, y2));
                adb.tap(dev, x2, y2);
                tapped = true;
            } else {
                let dl_ns = Instant::now() + Duration::from_secs(3);
                while Instant::now() < dl_ns && state.running.load(Ordering::Relaxed) {
                    if let Some(sf) = adb.capture_screen(dev) {
                        if let Some((x2, y2, _)) = find_tmpl(&sf, templates, pos_mem, "fixnetswapshop2.png", 0.75)
                            .or_else(|| find_tmpl(&sf, templates, pos_mem, "fixnetswapshop2.png", 0.68))
                            .or_else(|| find_tmpl(&sf, templates, pos_mem, "cancel.png", 0.75))
                        {
                            state.log(format!("[{}] 🌐 พบ fixnetswapshop1 -> กด fixnetswapshop2 ({},{})", dev, x2, y2));
                            adb.tap(dev, x2, y2);
                            tapped = true;
                            break;
                        }
                    }
                    sleep_interruptible(state, 300);
                }
            }
            if tapped {
                sleep_interruptible(state, 900);
                continue;
            }
        }

        // 2) Hero_low scan (every loop)
        let new_lows = scan_low_heroes(&f, templates, pos_mem, state, &found_low);
        if !new_lows.is_empty() {
            for nl in new_lows {
                state.log(format!("[{}] [HERO-LOW] Found {}", dev, nl));
                found_low.push(nl);
            }
            if !cfg.hero_low_enabled {
                let main_h = scan_main_heroes(&f, templates, pos_mem, state).map(|(_, n)| n);
                if let Some(prefix) = build_prefix(event_heroes, &found_low, &slot_found_names, main_h.as_deref()) {
                    return TaskResult::BackupComplete(prefix);
                }
            }
        }

        // 3) Main hero scan (every loop) + swap_slot (up to 3 rounds across primary/secondary banners)
        if let Some((hero_stem, main_name)) = scan_main_heroes(&f, templates, pos_mem, state) {
            state.log(format!("[{}] 🏆 [HERO] Found {} ({})", dev, main_name, hero_stem));
            slot_found_names.push(main_name.clone());
            if cfg.swap_slot
                && slot_round < slot_max_rounds
                && matches!(hero_stem.as_str(), "gachahero1" | "gachahero2" | "gachahero5" | "gachahero6")
            {
                let target_slot = if matches!(hero_stem.as_str(), "gachahero1" | "gachahero2") {
                    "gachaslotnew2.png"
                } else {
                    "gachaslotnew3.png"
                };
                slot_round += 1;
                state.log(format!(
                    "[{}] [SWAP-SLOT] รอบ {}/{}: เจอ {} ({}) -> สลับไป {}",
                    dev, slot_round, slot_max_rounds, hero_stem, main_name, target_slot
                ));

                // 1) Wait up to 10s for fixokk1 / fixokk / fixok (skip immediately if backgachanew1 is already visible)
                let dl_ok1 = Instant::now() + Duration::from_secs(10);
                while Instant::now() < dl_ok1 && state.running.load(Ordering::Relaxed) {
                    if let Some(sf) = adb.capture_screen(dev) {
                        if find_tmpl(&sf, templates, pos_mem, "backgachanew1.png", 0.78).is_some()
                            || find_tmpl(&sf, templates, pos_mem, "backgacha1.bmp", 0.78).is_some()
                        {
                            break;
                        }
                        if let Some((ox, oy, _)) = find_tmpl(&sf, templates, pos_mem, "fixokk1.png", 0.78)
                            .or_else(|| find_tmpl(&sf, templates, pos_mem, "fixokk1.bmp", 0.78))
                            .or_else(|| find_tmpl(&sf, templates, pos_mem, "fixokk.png", 0.78))
                            .or_else(|| find_tmpl(&sf, templates, pos_mem, "fixok.png", 0.78))
                        {
                            adb.tap(dev, ox, oy);
                            sleep_interruptible(state, 800);
                            break;
                        }
                    }
                    sleep_interruptible(state, 400);
                }

                // 2a) Tap backgachanew1 (fallback backgacha1.bmp) — dismiss blocking OK if needed
                let dl_bk1 = Instant::now() + Duration::from_secs(18);
                let mut last_ok_try = Instant::now() - Duration::from_secs(5);
                while Instant::now() < dl_bk1 && state.running.load(Ordering::Relaxed) {
                    if let Some(sf) = adb.capture_screen(dev) {
                        if let Some((bx, by, _)) = find_tmpl(&sf, templates, pos_mem, "backgachanew1.png", 0.75)
                            .or_else(|| find_tmpl(&sf, templates, pos_mem, "backgacha1.bmp", 0.75))
                        {
                            state.log(format!("[{}] [SWAP-SLOT] กด backgachanew1 ({},{})", dev, bx, by));
                            adb.tap(dev, bx, by);
                            sleep_interruptible(state, 1000);
                            break;
                        }
                        if last_ok_try.elapsed() >= Duration::from_millis(2500) {
                            last_ok_try = Instant::now();
                            if let Some((ox, oy, _)) = find_tmpl(&sf, templates, pos_mem, "fixokk1.png", 0.78)
                                .or_else(|| find_tmpl(&sf, templates, pos_mem, "fixokk.png", 0.78))
                                .or_else(|| find_tmpl(&sf, templates, pos_mem, "fixok.png", 0.78))
                            {
                                adb.tap(dev, ox, oy);
                                sleep_interruptible(state, 800);
                                continue;
                            }
                        }
                    }
                    sleep_interruptible(state, 400);
                }

                // 2b) Tap backgachanew2 (re-tap backgachanew1 every 4s if menu didn't open)
                let dl_bk2 = Instant::now() + Duration::from_secs(18);
                let mut last_bk1_retry = Instant::now();
                while Instant::now() < dl_bk2 && state.running.load(Ordering::Relaxed) {
                    if let Some(sf) = adb.capture_screen(dev) {
                        if let Some((bx, by, _)) = find_tmpl(&sf, templates, pos_mem, "backgachanew2.png", 0.75) {
                            state.log(format!("[{}] [SWAP-SLOT] กด backgachanew2 ({},{})", dev, bx, by));
                            adb.tap(dev, bx, by);
                            sleep_interruptible(state, 1800);
                            break;
                        }
                        if last_bk1_retry.elapsed() >= Duration::from_secs(4) {
                            last_bk1_retry = Instant::now();
                            if let Some((bx, by, _)) = find_tmpl(&sf, templates, pos_mem, "backgachanew1.png", 0.75)
                                .or_else(|| find_tmpl(&sf, templates, pos_mem, "backgacha1.bmp", 0.75))
                            {
                                adb.tap(dev, bx, by);
                                sleep_interruptible(state, 1000);
                                continue;
                            }
                        }
                    }
                    sleep_interruptible(state, 400);
                }

                // 3) Scroll/search target_slot and tap to continue rolling
                let mut slot_xy = search_gachaslot_image(dev, adb, templates, pos_mem, state, target_slot, false);
                if slot_xy.is_none() {
                    for _ in 0..5 {
                        adb.swipe(dev, 808, 109, 824, 240, 1200);
                        sleep_interruptible(state, 800);
                        if let Some(sf) = adb.capture_screen(dev) {
                            if let Some((sx, sy, _)) = find_tmpl(&sf, templates, pos_mem, target_slot, 0.80) {
                                slot_xy = Some((sx, sy));
                                break;
                            }
                        }
                    }
                }
                if let Some((sx, sy)) = slot_xy {
                    state.log(format!("[{}] [SWAP-SLOT] กดเข้า {} ({},{})", dev, target_slot, sx, sy));
                    adb.tap(dev, sx, sy);
                    sleep_interruptible(state, 1500);
                    first_seq_pos = 0;
                    second_seq_pos = 0;
                    stopgacha4_streak = 0;
                    current_img_start = Instant::now();
                    continue;
                }
                state.log(format!("[{}] [SWAP-SLOT] ไม่พบ {} -> จบและบันทึก backup-id", dev, target_slot));
            }
            if let Some(prefix) = build_prefix(event_heroes, &found_low, &slot_found_names, None) {
                return TaskResult::BackupComplete(prefix);
            }
        }

        // 4) fixrandom1 -> fixrandom2
        if find_tmpl(&f, templates, pos_mem, "fixrandom1.bmp", 0.85).is_some() {
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "fixrandom2.bmp", 0.85) {
                state.log(format!("[{}] [SWAP] fixrandom1 -> tap fixrandom2 ({},{})", dev, x, y));
                adb.tap(dev, x, y);
                sleep_interruptible(state, 1000);
                continue;
            }
        }

        // 5) Clear floating net & gems
        if clear_fixgems_once(dev, adb, templates, pos_mem, state, &f, &mut gems_clears, 20) {
            continue;
        }
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }

        // 6) Exit conditions: clear-ruby / gachaout / gachaout1
        if find_tmpl(&f, templates, pos_mem, "clear-ruby.bmp", 0.93).is_some() {
            state.log(format!("[{}] [SWAP] clear-ruby.bmp -> exit", dev));
            return finish_no_main(event_heroes, &found_low, &slot_found_names);
        }
        let gachaout_hit = if cfg.all_in {
            find_tmpl(&f, templates, pos_mem, "gachaout1.png", 0.93).is_some()
        } else {
            find_tmpl(&f, templates, pos_mem, "gachaout.png", 0.93).is_some()
                || find_tmpl(&f, templates, pos_mem, "gachaout1.png", 0.93).is_some()
        };
        if gachaout_hit {
            state.log(format!("[{}] [SWAP] gachaout detected -> exit", dev));
            return finish_no_main(event_heroes, &found_low, &slot_found_names);
        }

        // 7) fixunkown.png -> tap (477, 349) & fixbuggacha.png
        if find_tmpl(&f, templates, pos_mem, "fixunkown.png", 0.92).is_some() {
            state.log(format!("[{}] [SWAP] fixunkown.png -> tap (477,349)", dev));
            adb.tap(dev, 477, 349);
            sleep_interruptible(state, 1500);
            continue;
        }
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "fixbuggacha.png", 0.85) {
            state.log(format!("[{}] [SWAP] fixbuggacha -> tap ({},{})", dev, x, y));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 1500);
            continue;
        }

        // 8) stopgacha5 / stopgacha7 / stopgacha8 (spend ruby or end)
        let mut spent_ruby = false;
        for stop_img in ["stopgacha5.png", "stopgacha7.png", "stopgacha8.png"] {
            if find_tmpl(&f, templates, pos_mem, stop_img, 0.93).is_some() {
                if let Some((_, main_name)) = scan_main_heroes(&f, templates, pos_mem, state) {
                    if let Some(prefix) = build_prefix(event_heroes, &found_low, &slot_found_names, Some(&main_name)) {
                        return TaskResult::BackupComplete(prefix);
                    }
                }
                if cfg.all_in {
                    if let Some((ox, oy, _)) = find_tmpl(&f, templates, pos_mem, "stopgacha6.png", 0.82) {
                        state.log(format!(
                            "[{}] [ALL-IN] {} -> tap stopgacha6 ({},{})",
                            dev, stop_img, ox, oy
                        ));
                        adb.tap(dev, ox, oy);
                        sleep_interruptible(state, 700);
                    }
                    spent_ruby = true;
                    break;
                }
                state.log(format!("[{}] [SWAP] {} -> exit", dev, stop_img));
                return finish_no_main(event_heroes, &found_low, &slot_found_names);
            }
        }
        if spent_ruby {
            continue;
        }

        // 9) stopgachaok.png -> tap (480, 353) + 5s gachaout check
        if find_tmpl(&f, templates, pos_mem, "stopgachaok.png", 0.93).is_some() {
            state.log(format!("[{}] [SWAP] stopgachaok.png -> tap (480,353)", dev));
            adb.tap(dev, 480, 353);
            sleep_interruptible(state, 2000);
            if check_gachaout_quick(3000, adb, templates, pos_mem, state) {
                return finish_no_main(event_heroes, &found_low, &slot_found_names);
            }
            continue;
        }

        // 10) Every 15s: check gacha1.png
        if last_gacha1_check.elapsed() >= Duration::from_secs(15) {
            last_gacha1_check = Instant::now();
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "gacha1.png", 0.82) {
                state.log(format!("[{}] [SWAP] gacha1.png -> tap ({},{})", dev, x, y));
                adb.tap(dev, x, y);
                sleep_interruptible(state, 1500);
                continue;
            }
        }

        // 11) stopgacha4.png (double-tap + 15x stuck reset)
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "stopgacha4.png", 0.82) {
            stopgacha4_prev = true;
            stopgacha4_streak += 1;
            if stopgacha4_streak > 15 {
                state.log(format!(
                    "[{}] [SWAP] stopgacha4 stuck 15x -> cancel & reset seq",
                    dev
                ));
                stopgacha4_streak = 0;
                stopgacha4_prev = false;
                if let Some((cx, cy, _)) = find_tmpl(&f, templates, pos_mem, "cancel.png", 0.82) {
                    adb.tap(dev, cx, cy);
                } else {
                    adb.keyevent(dev, "4");
                }
                sleep_interruptible(state, 1500);
                first_seq_pos = 0;
                second_seq_pos = 0;
                current_img_start = Instant::now();
                continue;
            }
            stopgacha4_clicked = true;
            state.log(format!("[{}] [SWAP] stopgacha4 -> double tap ({},{})", dev, x, y));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 150);
            adb.tap(dev, x, y);
            if check_gachaout_quick(300, adb, templates, pos_mem, state) {
                return finish_no_main(event_heroes, &found_low, &slot_found_names);
            }
            continue;
        }

        // 12) gachafix.png -> stopgacha6.png (double-tap + count max_gacha)
        if find_tmpl(&f, templates, pos_mem, "gachafix.png", 0.82).is_some() {
            if stopgacha4_clicked && check_gachaout_quick(150, adb, templates, pos_mem, state) {
                return finish_no_main(event_heroes, &found_low, &slot_found_names);
            }
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "stopgacha6.png", 0.82) {
                if cfg.max_gacha > 0 && gacha_count >= cfg.max_gacha {
                    state.log(format!(
                        "[{}] [SWAP] Reached max_gacha ({}/{}) -> exit",
                        dev, gacha_count, cfg.max_gacha
                    ));
                    return finish_no_main(event_heroes, &found_low, &slot_found_names);
                }
                state.log(format!(
                    "[{}] [SWAP] gachafix -> stopgacha6 double tap ({},{})",
                    dev, x, y
                ));
                adb.tap(dev, x, y);
                sleep_interruptible(state, 150);
                adb.tap(dev, x, y);
                gacha_count += 1;
                stopgacha4_streak = 0;
                if check_gachaout_quick(300, adb, templates, pos_mem, state) {
                    return finish_no_main(event_heroes, &found_low, &slot_found_names);
                }
                continue;
            }
        }

        // 13) Entry: gacha.png -> wait fixnewgacha/fixgems or waitgacha -> select channel
        if !found_initial_swap_shop {
            if let Some((gx, gy, _)) = find_tmpl(&f, templates, pos_mem, "gacha.png", 0.82) {
                state.log(format!("[{}] [SWAP] Entry -> tap gacha.png ({},{})", dev, gx, gy));
                adb.tap(dev, gx, gy);
                found_initial_swap_shop = true;
                sleep_interruptible(state, 2000);

                // Wait for fixgems/fixnewgacha or waitgacha (up to 60s)
                let mut wait_t0 = Instant::now();
                let mut found_waitgacha = false;
                while state.running.load(Ordering::Relaxed) {
                    if let Some(wf) = adb.capture_screen(dev) {
                        if clear_fixgems_once(dev, adb, templates, pos_mem, state, &wf, &mut gems_clears, 20) {
                            checked_waitgacha = true;
                            break;
                        }
                        if !found_waitgacha {
                            if find_tmpl(&wf, templates, pos_mem, "waitgacha.png", 0.80).is_some() {
                                found_waitgacha = true;
                                wait_t0 = Instant::now();
                            } else if wait_t0.elapsed() > Duration::from_secs(60) {
                                checked_waitgacha = true;
                                break;
                            }
                        } else if wait_t0.elapsed() > Duration::from_secs(3) {
                            checked_waitgacha = true;
                            break;
                        }
                    }
                    sleep_interruptible(state, 500);
                }

                // Select channel / banner
                if do_event {
                    let ev_img = if templates.get("gachaslot-event.png").is_some() {
                        "gachaslot-event.png"
                    } else {
                        "gachaslot-event.bmp"
                    };
                    if let Some((ex, ey)) =
                        search_gachaslot_image(dev, adb, templates, pos_mem, state, ev_img, true)
                    {
                        adb.tap(dev, ex, ey);
                        sleep_interruptible(state, 1000);
                        let ev_res = run_swap_shopevent(dev, adb, templates, pos_mem, state, event_heroes);
                        if !cfg.swap_shop {
                            if let Some(prefix) = build_prefix(event_heroes, &found_low, &slot_found_names, None) {
                                return TaskResult::BackupComplete(prefix);
                            }
                            return ev_res;
                        }
                        found_initial_swap_shop = false;
                        continue;
                    }
                } else if cfg.channels_img {
                    if let Some((sx, sy)) =
                        search_gachaslot_image(dev, adb, templates, pos_mem, state, "gachaslot.png", false)
                    {
                        adb.tap(dev, sx, sy);
                        sleep_interruptible(state, 1000);
                    }
                } else if let Some(&(cx, cy)) = cfg.channels.get(&cfg.channel) {
                    if cfg.channel == "ch4" || cfg.channel == "ch5" {
                        for _ in 0..2 {
                            adb.swipe(dev, 852, 316, 855, 116, 1800);
                            sleep_interruptible(state, 200);
                        }
                    }
                    state.log(format!("[{}] [SWAP] Channel {} -> tap ({},{})", dev, cfg.channel, cx, cy));
                    adb.tap(dev, cx, cy);
                    sleep_interruptible(state, 1000);
                }
                continue;
            }
        }

        if !checked_waitgacha {
            if find_tmpl(&f, templates, pos_mem, "waitgacha.png", 0.80).is_some() {
                checked_waitgacha = true;
                sleep_interruptible(state, 1500);
                continue;
            }
        }

        // 14) Phase 1 roll sequence: stopgacha.png -> stopgacha1.png -> stopgacha2.png
        if first_seq_pos < 3 {
            let purchase_seq = ["stopgacha.png", "stopgacha1.png", "stopgacha2.png"];
            let cur = purchase_seq[first_seq_pos];
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, cur, 0.82) {
                state.log(format!("[{}] [SWAP] Seq1 {} -> tap ({},{})", dev, cur, x, y));
                adb.tap(dev, x, y);
                first_seq_pos += 1;
                if cur == "stopgacha2.png" {
                    first_seq_pos = 3;
                }
                if check_gachaout_quick(300, adb, templates, pos_mem, state) {
                    return finish_no_main(event_heroes, &found_low, &slot_found_names);
                }
                continue;
            }
            // Also allow skipping ahead if stopgacha1/stopgacha2 already visible
            for idx in (first_seq_pos + 1)..purchase_seq.len() {
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, purchase_seq[idx], 0.82) {
                    state.log(format!(
                        "[{}] [SWAP] Seq1(skip) {} -> tap ({},{})",
                        dev, purchase_seq[idx], x, y
                    ));
                    adb.tap(dev, x, y);
                    first_seq_pos = idx + 1;
                    if check_gachaout_quick(300, adb, templates, pos_mem, state) {
                        return finish_no_main(event_heroes, &found_low, &slot_found_names);
                    }
                    break;
                }
            }
        } else {
            // 15) Phase 2 roll sequence: stopgacha4.png -> stopgacha6.png -> stopgacha2.png (2s cycle)
            let second_seq = ["stopgacha4.png", "stopgacha6.png", "stopgacha2.png"];
            if current_img_start.elapsed() >= Duration::from_secs(2) {
                second_seq_pos = (second_seq_pos + 1) % second_seq.len();
                current_img_start = Instant::now();
            }
            let cur = second_seq[second_seq_pos];
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, cur, 0.82) {
                state.log(format!("[{}] [SWAP] Seq2 {} -> tap ({},{})", dev, cur, x, y));
                adb.tap(dev, x, y);
                second_seq_pos = (second_seq_pos + 1) % second_seq.len();
                current_img_start = Instant::now();
                if cur == "stopgacha6.png" {
                    gacha_count += 1;
                }
                if check_gachaout_quick(300, adb, templates, pos_mem, state) {
                    return finish_no_main(event_heroes, &found_low, &slot_found_names);
                }
                continue;
            }
        }

        sleep_interruptible(state, 350);
    }

    finish_no_main(event_heroes, &found_low, &slot_found_names)
}

fn run_swap_shopevent(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    event_heroes: &mut HashMap<String, u32>,
) -> TaskResult {
    state.log(format!("[{}] [SWAP-EVENT] Running event gacha sequence...", dev));
    let mut ev_imgs: Vec<(String, String)> = Vec::new();
    if let Ok(rd) = fs::read_dir(Path::new("img").join("hero-event")) {
        for e in rd.flatten() {
            if e.path().is_file() {
                let n = e.file_name().to_string_lossy().to_string();
                let low = n.to_ascii_lowercase();
                if low.ends_with(".png") || low.ends_with(".bmp") {
                    let stem = Path::new(&n)
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .unwrap_or(&n)
                        .to_string();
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
    state.log(format!("[{}] [TRADE] Starting auto trade...", dev));
    for step in ["trade1.png", "trade2.png", "trade3.png", "trade4.png", "fixok.png"] {
        let dl = Instant::now() + Duration::from_secs(10);
        while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
            if let Some(f) = adb.capture_screen(dev) {
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, step, 0.82) {
                    adb.tap(dev, x, y);
                    sleep_interruptible(state, 800);
                    break;
                }
            }
            sleep_interruptible(state, 400);
        }
    }
}
