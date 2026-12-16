use crate::adb::AdbClient;
use crate::vision::{PositionCache, ScreenFrame, TemplateBank};
use crate::worker::{detect_kaiby, find_tmpl, sleep_interruptible, SharedAppState};
use std::fs;
use std::path::Path;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};

#[derive(Debug, PartialEq, Eq)]
pub enum TaskResult {
    Complete,
    BackupComplete(String),
    Kaiby(String),
    NoKaiby,
    RandomFail,
    Restart,
    Stopped,
}

pub fn check_task_available(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    img_name: &str,
    timeout_sec: f64,
) -> bool {
    let dl = Instant::now() + Duration::from_secs_f64(timeout_sec);
    while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if find_tmpl(&f, templates, pos_mem, img_name, 0.82).is_some() {
                return true;
            }
        }
        sleep_interruptible(state, 700);
    }
    false
}

pub fn clear_floating_net_and_gems(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    frame: &ScreenFrame,
) -> bool {
    for net_img in ["fixnet-tiket.png", "fixnet1.png", "fixnet.png", "fixplay.png"] {
        if let Some((x, y, _)) = find_tmpl(frame, templates, pos_mem, net_img, 0.82) {
            adb.tap(dev, x, y);
            if net_img != "fixplay.png" {
                state.rotate_proxy(&format!("fixnet {}", dev));
            }
            sleep_interruptible(state, 600);
            return true;
        }
    }
    if find_tmpl(frame, templates, pos_mem, "fixnetv3.png", 0.80).is_some() {
        state.rotate_proxy(&format!("fixnetv3 {}", dev));
        adb.tap(dev, 472, 361);
        sleep_interruptible(state, 600);
        return true;
    }
    if find_tmpl(frame, templates, pos_mem, "fixgems.png", 0.80).is_some()
        || find_tmpl(frame, templates, pos_mem, "fixnewgacha.png", 0.88).is_some()
    {
        if let Some((x, y, _)) = find_tmpl(frame, templates, pos_mem, "fixgems1.png", 0.80) {
            adb.tap(dev, x, y);
        } else {
            adb.tap(dev, 476, 394);
        }
        sleep_interruptible(state, 700);
        return true;
    }
    false
}

pub fn clear_bingo_popup(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) {
    let dl = Instant::now() + Duration::from_millis(800);
    while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if find_tmpl(&f, templates, pos_mem, "bingo.bmp", 0.80).is_some() {
                state.log(format!("[{}] [BINGO] detected -> tap bingo1 + ESC", dev));
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "bingo1.bmp", 0.80) {
                    adb.tap(dev, x, y);
                }
                sleep_interruptible(state, 800);
                for _ in 0..30 {
                    if !state.running.load(Ordering::Relaxed) {
                        break;
                    }
                    adb.keyevent(dev, "KEYCODE_ESCAPE");
                    sleep_interruptible(state, 400);
                    if let Some(f2) = adb.capture_screen(dev) {
                        if let Some((cx, cy, _)) = find_tmpl(&f2, templates, pos_mem, "cancel.png", 0.82) {
                            adb.tap(dev, cx, cy);
                            sleep_interruptible(state, 600);
                            break;
                        }
                    }
                }
                break;
            }
        }
        sleep_interruptible(state, 250);
    }
}

pub fn close_lobby_popups(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) {
    for _ in 0..6 {
        if !state.running.load(Ordering::Relaxed) {
            break;
        }
        let Some(f) = adb.capture_screen(dev) else { break };
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "cancel.png", 0.82) {
            adb.tap(dev, x, y);
            sleep_interruptible(state, 600);
            continue;
        }
        if find_tmpl(&f, templates, pos_mem, "box1.png", 0.82).is_some()
            || find_tmpl(&f, templates, pos_mem, "gacha.png", 0.82).is_some()
        {
            break;
        }
        sleep_interruptible(state, 400);
    }
}

pub fn back_to_lobby(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    max_backs: u32,
) {
    for _ in 0..max_backs {
        if !state.running.load(Ordering::Relaxed) {
            break;
        }
        if let Some(f) = adb.capture_screen(dev) {
            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                continue;
            }
            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "cancel.png", 0.82) {
                adb.tap(dev, x, y);
                sleep_interruptible(state, 800);
                break;
            }
            if find_tmpl(&f, templates, pos_mem, "stoplogin.png", 0.80).is_some()
                && find_tmpl(&f, templates, pos_mem, "gacha.png", 0.80).is_some()
            {
                break;
            }
        }
        adb.keyevent(dev, "KEYCODE_BACK");
        sleep_interruptible(state, 450);
    }
}

pub fn process_box(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> TaskResult {
    state.update_device(dev, "Opening Boxes", "working", None, None);
    state.log(format!("[{}] [BOX] Starting box sequence...", dev));

    // Exact 1:1 port of login.py box_seq:
    // ['box1.png', 'box2.png', 'box3.png', 'box4.png', 'box5.png', 'box6.png', 'end_box.png']
    // Special rule after box1.png: wait up to 20s for box2.png or end_box.png.
    // If end_box.png appears or box2.png not found -> click box5.png (Close X) and return!
    let seq = [
        "box1.png",
        "box2.png",
        "box3.png",
        "box4.png",
        "box5.png",
        "box6.png",
        "end_box.png",
    ];

    for item in seq {
        let dl = Instant::now() + Duration::from_secs(20);
        let mut clicked = false;
        while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
            let Some(f) = adb.capture_screen(dev) else {
                sleep_interruptible(state, 500);
                continue;
            };
            if state.cfg.lock().unwrap().kaibyskip {
                if let Some(hit) = detect_kaiby(&f, templates, pos_mem) {
                    return TaskResult::Kaiby(hit);
                }
            }
            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                continue;
            }
            if item == "end_box.png" {
                // end_box.png = empty box indicator -> close via box5.png if visible
                if find_tmpl(&f, templates, pos_mem, "end_box.png", 0.82).is_some() {
                    state.log(format!("[{}] [BOX] end_box.png -> done", dev));
                    if let Some((bx, by, _)) = find_tmpl(&f, templates, pos_mem, "box5.png", 0.82) {
                        adb.tap(dev, bx, by);
                        sleep_interruptible(state, 800);
                    }
                    return TaskResult::Complete;
                }
                // Already back at lobby?
                if find_tmpl(&f, templates, pos_mem, "gacha.png", 0.82).is_some()
                    || find_tmpl(&f, templates, pos_mem, "stoplogin.png", 0.82).is_some()
                {
                    return TaskResult::Complete;
                }
                sleep_interruptible(state, 400);
                continue;
            }

            if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, item, 0.82) {
                state.log(format!("[{}] [BOX] Found {} -> tap ({},{})", dev, item, x, y));
                adb.tap(dev, x, y);
                sleep_interruptible(state, 800);
                clicked = true;

                // SPECIAL CASE: box1.png -> wait up to 20s for box2.png or end_box.png
                if item == "box1.png" {
                    state.log(format!("[{}] [BOX] Waiting 20s for box2.png or end_box.png...", dev));
                    let mut found_cont = false;
                    let w_dl = Instant::now() + Duration::from_secs(20);
                    while Instant::now() < w_dl && state.running.load(Ordering::Relaxed) {
                        if let Some(bf) = adb.capture_screen(dev) {
                            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &bf) {
                                continue;
                            }
                            if find_tmpl(&bf, templates, pos_mem, "box2.png", 0.82).is_some() {
                                state.log(format!("[{}] [BOX] box2.png detected -> proceeding", dev));
                                found_cont = true;
                                break;
                            }
                            if find_tmpl(&bf, templates, pos_mem, "end_box.png", 0.82).is_some() {
                                state.log(format!("[{}] [BOX] end_box.png detected -> closing via box5.png", dev));
                                break;
                            }
                        }
                        sleep_interruptible(state, 400);
                    }
                    if !found_cont {
                        let b5_dl = Instant::now() + Duration::from_secs(10);
                        while Instant::now() < b5_dl && state.running.load(Ordering::Relaxed) {
                            if let Some(bf) = adb.capture_screen(dev) {
                                if let Some((bx, by, _)) = find_tmpl(&bf, templates, pos_mem, "box5.png", 0.82) {
                                    state.log(format!("[{}] [BOX] Clicked box5.png ({},{}) -> done", dev, bx, by));
                                    adb.tap(dev, bx, by);
                                    sleep_interruptible(state, 800);
                                    break;
                                }
                            }
                            sleep_interruptible(state, 300);
                        }
                        return TaskResult::Complete;
                    }
                }
                break;
            }
            sleep_interruptible(state, 450);
        }
        if !clicked && item == "box1.png" {
            state.log(format!("[{}] [BOX] box1.png not found -> skipping box", dev));
            break;
        }
    }
    TaskResult::Complete
}

pub fn process_7day(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> TaskResult {
    state.update_device(dev, "7-Day Login", "working", None, None);
    for item in ["7day.png", "7day1.png", "7day2.png", "fixok.png"] {
        let dl = Instant::now() + Duration::from_secs(12);
        while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
            if let Some(f) = adb.capture_screen(dev) {
                if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                    continue;
                }
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, item, 0.82) {
                    adb.tap(dev, x, y);
                    sleep_interruptible(state, 900);
                    break;
                }
            }
            sleep_interruptible(state, 400);
        }
    }
    back_to_lobby(dev, adb, templates, pos_mem, state, 10);
    TaskResult::Complete
}

pub fn process_mission(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> TaskResult {
    state.update_device(dev, "Mission", "working", None, None);
    for item in ["misson.png", "misson1.png", "misson2.png", "misson3.png", "fixok.png"] {
        let dl = Instant::now() + Duration::from_secs(10);
        while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
            if let Some(f) = adb.capture_screen(dev) {
                if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                    continue;
                }
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, item, 0.82) {
                    adb.tap(dev, x, y);
                    sleep_interruptible(state, 800);
                    break;
                }
            }
            sleep_interruptible(state, 400);
        }
    }
    back_to_lobby(dev, adb, templates, pos_mem, state, 10);
    TaskResult::Complete
}

pub fn process_login_kaiby_flow(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> TaskResult {
    state.update_device(dev, "Login-Kaiby", "working", None, None);
    let idle_dl = Instant::now() + Duration::from_secs(15);
    while Instant::now() < idle_dl && state.running.load(Ordering::Relaxed) {
        let Some(f) = adb.capture_screen(dev) else {
            sleep_interruptible(state, 500);
            continue;
        };
        if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
            continue;
        }
        // Wheel
        if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, "login-kaiby/wheel/wheel1.bmp", 0.80) {
            state.log(format!("[{}] [LOGIN-KAIBY] wheel1 -> spin", dev));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 1200);
            for step in ["login-kaiby/wheel/wheel2.bmp", "login-kaiby/wheel/wheel3.bmp"] {
                if let Some(f2) = adb.capture_screen(dev) {
                    if let Some((sx, sy, _)) = find_tmpl(&f2, templates, pos_mem, step, 0.80) {
                        if step.contains("wheel3") {
                            for _ in 0..20 {
                                adb.tap(dev, sx, sy);
                                sleep_interruptible(state, 180);
                            }
                        } else {
                            adb.tap(dev, sx, sy);
                            sleep_interruptible(state, 1200);
                        }
                    }
                }
            }
            back_to_lobby(dev, adb, templates, pos_mem, state, 10);
            continue;
        }
        // Raid boss
        if find_tmpl(&f, templates, pos_mem, "login-kaiby/raid-boss/checkpoint-rainboss.bmp", 0.80).is_some() {
            state.log(format!("[{}] [LOGIN-KAIBY] raid-boss detected", dev));
            for i in 1..=6 {
                let p = format!("login-kaiby/raid-boss/raid-boss{}.bmp", i);
                if let Some(fr) = adb.capture_screen(dev) {
                    if let Some((rx, ry, _)) = find_tmpl(&fr, templates, pos_mem, &p, 0.80) {
                        adb.tap(dev, rx, ry);
                        sleep_interruptible(state, 1200);
                    }
                }
            }
            back_to_lobby(dev, adb, templates, pos_mem, state, 10);
            continue;
        }
        sleep_interruptible(state, 500);
    }
    TaskResult::Complete
}

pub fn process_auto_play_stage(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
) -> TaskResult {
    state.update_device(dev, "Play Stage", "working", None, None);
    if !check_task_available(dev, adb, templates, pos_mem, state, "auto-play-stage/verify-kaiby.png", 10.0) {
        state.log(format!("[{}] [PLAY-STAGE] verify-kaiby not found -> no-kaiby", dev));
        return TaskResult::NoKaiby;
    }
    let dl = Instant::now() + Duration::from_secs(60);
    while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if clear_floating_net_and_gems(dev, adb, templates, pos_mem, state, &f) {
                continue;
            }
            for step in ["auto-play-stage/stage-start.png", "auto-play-stage/next.png", "auto-play-stage/ok.png"] {
                if let Some((x, y, _)) = find_tmpl(&f, templates, pos_mem, step, 0.80) {
                    adb.tap(dev, x, y);
                    sleep_interruptible(state, 900);
                }
            }
        }
        sleep_interruptible(state, 600);
    }
    back_to_lobby(dev, adb, templates, pos_mem, state, 10);
    TaskResult::Complete
}

pub fn scan_folder_items(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    rel_folder: &str,
    scroll_rounds: u32,
    threshold: f32,
) -> Vec<String> {
    let mut found = Vec::new();
    let dir_path = Path::new("img").join(rel_folder);
    let entries: Vec<String> = match fs::read_dir(&dir_path) {
        Ok(rd) => rd
            .filter_map(|e| e.ok())
            .filter(|e| e.path().is_file())
            .filter_map(|e| {
                let n = e.file_name().to_string_lossy().to_string();
                let low = n.to_ascii_lowercase();
                if low.ends_with(".png") || low.ends_with(".bmp") {
                    Some(format!("{}/{}", rel_folder, n))
                } else {
                    None
                }
            })
            .collect(),
        Err(_) => return found,
    };
    if entries.is_empty() {
        return found;
    }
    for round in 0..=scroll_rounds {
        if !state.running.load(Ordering::Relaxed) {
            break;
        }
        if let Some(f) = adb.capture_screen(dev) {
            for rel in &entries {
                if find_tmpl(&f, templates, pos_mem, rel, threshold).is_some() {
                    let stem = Path::new(rel)
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .unwrap_or(rel)
                        .to_string();
                    if !found.contains(&stem) {
                        found.push(stem.clone());
                        state.log(format!("[{}] [SCAN] Found {} (round {})", dev, stem, round));
                    }
                }
            }
        }
        if round < scroll_rounds {
            adb.swipe(dev, 257, 455, 3, 442, 1200);
            sleep_interruptible(state, 500);
        }
    }
    found
}
