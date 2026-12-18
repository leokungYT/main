use crate::adb::AdbClient;
use crate::config::AppConfig;
use crate::proxy::ProxyBridgeHandle;
use crate::tasks_core::{
    check_task_available, clear_bingo_popup, close_lobby_popups, process_7day,
    process_auto_play_stage, process_box, process_login_kaiby_flow, process_mission,
    scan_folder_items, TaskResult,
};
use crate::tasks_gacha::{process_auto_trade, process_shopgacha, process_swap_shop};
use crate::vision::{best_score, PositionCache, ScreenFrame, TemplateBank};
use chrono::Local;
use std::collections::{HashMap, HashSet, VecDeque};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[derive(Clone, Debug)]
pub struct DeviceUiState {
    pub device_id: String,
    pub status: String,
    pub badge: String, // "idle", "working", "success", "kaiby", "error"
    pub current_file: String,
    pub proxy: String,
    pub iter: u32,
}

pub struct SharedAppState {
    pub running: AtomicBool,
    pub success_count: AtomicUsize,
    pub kaiby_count: AtomicUsize,
    pub fail_count: AtomicUsize,
    pub random_fail_count: AtomicUsize,
    pub queue_count: AtomicUsize,
    pub devices: Mutex<Vec<DeviceUiState>>,
    pub logs: Mutex<VecDeque<String>>,
    pub heroes_found: Mutex<HashMap<String, usize>>,
    pub claimed_files: Mutex<HashSet<PathBuf>>,
    pub cfg: Mutex<AppConfig>,
    pub proxy_bridge: Mutex<Option<Arc<ProxyBridgeHandle>>>,
    pub auth_in_flight: Mutex<usize>,
}

impl SharedAppState {
    pub fn new(cfg: AppConfig) -> Arc<Self> {
        Arc::new(Self {
            running: AtomicBool::new(false),
            success_count: AtomicUsize::new(0),
            kaiby_count: AtomicUsize::new(0),
            fail_count: AtomicUsize::new(0),
            random_fail_count: AtomicUsize::new(0),
            queue_count: AtomicUsize::new(0),
            devices: Mutex::new(Vec::new()),
            logs: Mutex::new(VecDeque::with_capacity(600)),
            heroes_found: Mutex::new(HashMap::new()),
            claimed_files: Mutex::new(HashSet::new()),
            cfg: Mutex::new(cfg),
            proxy_bridge: Mutex::new(None),
            auth_in_flight: Mutex::new(0),
        })
    }

    /// Global Auth Queue (matches login.py _auth_take_turn): allow at most 2 emulators
    /// to run fixid/refresh/check simultaneously so LINE doesn't rate-limit all 15 at once.
    pub fn try_acquire_auth_slot(&self) -> bool {
        if let Ok(mut g) = self.auth_in_flight.lock() {
            if *g < 2 {
                *g += 1;
                return true;
            }
        }
        false
    }

    pub fn release_auth_slot(&self) {
        if let Ok(mut g) = self.auth_in_flight.lock() {
            if *g > 0 {
                *g -= 1;
            }
        }
    }

    pub fn log(&self, msg: impl Into<String>) {
        let ts = Local::now().format("%H:%M:%S");
        let line = format!("[{}] {}", ts, msg.into());
        if let Ok(mut g) = self.logs.lock() {
            if g.len() >= 500 {
                g.pop_front();
            }
            g.push_back(line);
        }
    }

    pub fn record_hero(&self, hero: &str) {
        if let Ok(mut g) = self.heroes_found.lock() {
            *g.entry(hero.to_string()).or_insert(0) += 1;
        }
    }

    pub fn update_device(&self, dev: &str, status: &str, badge: &str, file: Option<&str>, iter: Option<u32>) {
        if let Ok(mut g) = self.devices.lock() {
            if let Some(d) = g.iter_mut().find(|x| x.device_id == dev) {
                d.status = status.to_string();
                d.badge = badge.to_string();
                if let Some(f) = file {
                    d.current_file = f.to_string();
                }
                if let Some(it) = iter {
                    d.iter = it;
                }
            }
        }
    }

    pub fn refresh_device_proxies(&self) {
        let map: HashMap<String, String> = {
            let g = self.proxy_bridge.lock().unwrap();
            match g.as_ref() {
                Some(b) => b.current_proxies(),
                None => HashMap::new(),
            }
        };
        if map.is_empty() {
            return;
        }
        if let Ok(mut devs) = self.devices.lock() {
            for d in devs.iter_mut() {
                if let Some(p) = map.get(&d.device_id) {
                    d.proxy = p.clone();
                }
            }
        }
    }

    pub fn rotate_proxy(&self, reason: &str) {
        if let Ok(g) = self.proxy_bridge.lock() {
            if let Some(b) = g.as_ref() {
                b.rotate(reason);
                return;
            }
        }
        // ExpressVPN / swap_bot mode (no proxy.txt / no Webshare bridge):
        // Write .host_wg_trigger so swap_bot.py rotates host VPN immediately (matches login.py _signal_host_vpn_rotate)
        let msg: String = reason.chars().take(200).collect();
        let _ = fs::write(".host_wg_trigger", &msg);
    }

    fn claim_next_xml(&self) -> Option<PathBuf> {
        let input_dir = self.cfg.lock().unwrap().input_dir.clone();
        let dir = if Path::new(&input_dir).is_dir() {
            PathBuf::from(&input_dir)
        } else if Path::new("backup").is_dir() {
            PathBuf::from("backup")
        } else {
            return None;
        };
        let mut files: Vec<PathBuf> = fs::read_dir(&dir)
            .ok()?
            .filter_map(|e| e.ok().map(|e| e.path()))
            .filter(|p| {
                p.is_file()
                    && p.extension()
                        .and_then(|e| e.to_str())
                        .map(|e| e.eq_ignore_ascii_case("xml"))
                        .unwrap_or(false)
            })
            .collect();
        files.sort();
        self.queue_count.store(files.len(), Ordering::Relaxed);
        let mut claimed = self.claimed_files.lock().unwrap();
        for f in files {
            if !claimed.contains(&f) {
                claimed.insert(f.clone());
                return Some(f);
            }
        }
        None
    }

    fn release_xml(&self, path: &Path) {
        if let Ok(mut g) = self.claimed_files.lock() {
            g.remove(path);
        }
    }
}

enum LoginOutcome {
    Success,
    BackupHero(String),
    Kaiby(String),
    NoKaiby,
    RandomFail,
    Failed(String),
    Requeue(String),
    Stopped,
}

const KAIBY_STD: &[&str] = &["kaiby.png", "kaiby1.png", "kaiby2.bmp"];
const KAIBY_NEW: &[&str] = &[
    "fixkaibynew.bmp",
    "fixkaibynew1.bmp",
    "fixkaibynew2.bmp",
    "kaibyslowlv1.bmp",
];

pub fn spawn_worker(
    dev: String,
    adb: AdbClient,
    templates: Arc<TemplateBank>,
    state: Arc<SharedAppState>,
) {
    std::thread::spawn(move || {
        let (pos_cache_on, margin) = {
            let c = state.cfg.lock().unwrap();
            (c.pos_cache, c.pos_cache_margin)
        };
        let mut pos_mem = PositionCache::new(pos_cache_on, margin);
        state.log(format!("[{}] Worker started", dev));

        while state.running.load(Ordering::Relaxed) {
            let xml_path = match state.claim_next_xml() {
                Some(p) => p,
                None => {
                    state.update_device(&dev, "Waiting for XML...", "idle", Some("-"), Some(0));
                    sleep_interruptible(&state, 2000);
                    continue;
                }
            };
            let fname = xml_path
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("id.xml")
                .to_string();

            state.update_device(&dev, "Injecting XML", "working", Some(&fname), Some(0));
            state.log(format!("[{}] Processing: {}", dev, fname));

            if !adb.is_online(&dev) {
                state.log(format!("[{}] ADB offline - requeue {}", dev, fname));
                state.release_xml(&xml_path);
                sleep_interruptible(&state, 4000);
                continue;
            }

            if !adb.inject_xml(&dev, &xml_path) {
                state.log(format!("[{}] Inject failed - requeue {}", dev, fname));
                state.release_xml(&xml_path);
                sleep_interruptible(&state, 3000);
                continue;
            }

            let outcome = run_full_id_flow(&dev, &adb, &templates, &mut pos_mem, &state, &xml_path);
            let cfg = state.cfg.lock().unwrap().clone();

            match outcome {
                LoginOutcome::BackupHero(prefix) => {
                    let _ = fs::create_dir_all(&cfg.backup_id_dir);
                    let out_name = format!("{}{}", prefix, fname);
                    let dst = PathBuf::from(&cfg.backup_id_dir).join(&out_name);
                    let pulled = adb.pull_xml(&dev, &dst);
                    if pulled {
                        let _ = fs::remove_file(&xml_path);
                    } else {
                        let _ = move_file(&xml_path, &dst);
                    }
                    adb.clear_shared_prefs(&dev);
                    adb.force_stop(&dev);
                    state.record_hero(&prefix);
                    state.success_count.fetch_add(1, Ordering::Relaxed);
                    state.update_device(&dev, &format!("🏆 {}", prefix), "success", None, None);
                    state.log(format!("[{}] 🏆 Backup -> {}/{}", dev, cfg.backup_id_dir, out_name));
                }
                LoginOutcome::Success => {
                    state.update_device(&dev, "Backing up...", "success", None, None);
                    let _ = fs::create_dir_all(&cfg.success_dir);
                    let dst = PathBuf::from(&cfg.success_dir).join(&fname);
                    let pulled = adb.pull_xml(&dev, &dst);
                    if pulled {
                        let _ = fs::remove_file(&xml_path);
                    } else {
                        let _ = move_file(&xml_path, &dst);
                    }
                    adb.clear_shared_prefs(&dev);
                    adb.force_stop(&dev);
                    state.success_count.fetch_add(1, Ordering::Relaxed);
                    state.update_device(&dev, "Success ✓", "success", None, None);
                    state.log(format!("[{}] ✓ Success -> {}/{}", dev, cfg.success_dir, fname));
                }
                LoginOutcome::Kaiby(hit) => {
                    adb.clear_shared_prefs(&dev);
                    adb.force_stop(&dev);
                    let _ = fs::create_dir_all(&cfg.kaiby_dir);
                    let dst = PathBuf::from(&cfg.kaiby_dir).join(&fname);
                    let _ = move_file(&xml_path, &dst);
                    state.kaiby_count.fetch_add(1, Ordering::Relaxed);
                    state.update_device(&dev, &format!("Kaiby ({})", hit), "kaiby", None, None);
                    state.log(format!("[{}] ⚠️ Kaiby ({}) -> {}/{}", dev, hit, cfg.kaiby_dir, fname));
                }
                LoginOutcome::NoKaiby => {
                    adb.clear_shared_prefs(&dev);
                    adb.force_stop(&dev);
                    let _ = fs::create_dir_all(&cfg.no_kaiby_dir);
                    let dst = PathBuf::from(&cfg.no_kaiby_dir).join(&fname);
                    let _ = move_file(&xml_path, &dst);
                    state.update_device(&dev, "No Kaiby", "idle", None, None);
                    state.log(format!("[{}] No Kaiby -> {}/{}", dev, cfg.no_kaiby_dir, fname));
                }
                LoginOutcome::RandomFail => {
                    adb.clear_shared_prefs(&dev);
                    adb.force_stop(&dev);
                    let _ = fs::create_dir_all(&cfg.random_fail_dir);
                    let dst = PathBuf::from(&cfg.random_fail_dir).join(&fname);
                    let _ = move_file(&xml_path, &dst);
                    state.random_fail_count.fetch_add(1, Ordering::Relaxed);
                    state.update_device(&dev, "Random Fail", "error", None, None);
                    state.log(format!("[{}] Random Fail -> {}/{}", dev, cfg.random_fail_dir, fname));
                }
                LoginOutcome::Failed(why) => {
                    if !adb.is_online(&dev) {
                        state.log(format!("[{}] ADB offline during {} -> requeue (not login-failed)", dev, why));
                        state.update_device(&dev, "ADB offline (requeue)", "idle", None, None);
                    } else {
                        adb.clear_shared_prefs(&dev);
                        adb.force_stop(&dev);
                        state.rotate_proxy(&format!("login-failed {}", dev));
                        let _ = fs::create_dir_all(&cfg.failed_dir);
                        let dst = PathBuf::from(&cfg.failed_dir).join(&fname);
                        let _ = move_file(&xml_path, &dst);
                        state.fail_count.fetch_add(1, Ordering::Relaxed);
                        state.update_device(&dev, &format!("Failed ({})", why), "error", None, None);
                        state.log(format!("[{}] ✗ Failed ({}) -> {}/{}", dev, why, cfg.failed_dir, fname));
                    }
                }
                LoginOutcome::Requeue(why) => {
                    adb.force_stop(&dev);
                    state.update_device(&dev, &format!("Requeue ({})", why), "idle", None, None);
                    state.log(format!("[{}] Requeued {} ({})", dev, fname, why));
                }
                LoginOutcome::Stopped => {
                    state.update_device(&dev, "Stopped", "idle", None, None);
                }
            }
            state.release_xml(&xml_path);
        }

        state.update_device(&dev, "Stopped", "idle", None, None);
        state.log(format!("[{}] Worker stopped", dev));
    });
}

fn run_full_id_flow(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    xml_path: &Path,
) -> LoginOutcome {
    match run_login_until_lobby(dev, adb, templates, pos_mem, state, xml_path) {
        LoginOutcome::Success => {}
        other => return other,
    }

    // Lobby reached! Clear bingo + lobby popups, then run all enabled post-login tasks
    clear_bingo_popup(dev, adb, templates, pos_mem, state);
    close_lobby_popups(dev, adb, templates, pos_mem, state);

    let cfg = state.cfg.lock().unwrap().clone();

    // Wait up to 15s for lobby icons (box1 / gacha / 7day)
    let lobby_dl = Instant::now() + Duration::from_secs(15);
    while Instant::now() < lobby_dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            if find_tmpl(&f, templates, pos_mem, "box1.png", 0.82).is_some()
                || find_tmpl(&f, templates, pos_mem, "gacha.png", 0.82).is_some()
                || find_tmpl(&f, templates, pos_mem, "7day.png", 0.82).is_some()
            {
                break;
            }
        }
        sleep_interruptible(state, 700);
    }

    // 1. 7-Day Login
    if cfg.seven_day && check_task_available(dev, adb, templates, pos_mem, state, "7day.png", 6.0) {
        let _ = process_7day(dev, adb, templates, pos_mem, state);
    }

    // 2. Box Round 1
    if cfg.box_first_round && check_task_available(dev, adb, templates, pos_mem, state, "box1.png", 6.0) {
        match process_box(dev, adb, templates, pos_mem, state) {
            TaskResult::Kaiby(h) => return LoginOutcome::Kaiby(h),
            TaskResult::Stopped => return LoginOutcome::Stopped,
            _ => {}
        }
    }

    // 3. Login-Kaiby flow (wheel / raid-boss)
    if cfg.login_kaiby {
        let _ = process_login_kaiby_flow(dev, adb, templates, pos_mem, state);
    }

    // 4. Auto Play Stage (play30 / play100 / play150)
    if cfg.play30 || cfg.play100 || cfg.play150 {
        match process_auto_play_stage(dev, adb, templates, pos_mem, state) {
            TaskResult::NoKaiby => return LoginOutcome::NoKaiby,
            TaskResult::Stopped => return LoginOutcome::Stopped,
            _ => {}
        }
    }

    // 5. Mission
    if cfg.misson && check_task_available(dev, adb, templates, pos_mem, state, "misson.png", 6.0) {
        let _ = process_mission(dev, adb, templates, pos_mem, state);
    }

    // 6. Shop Gacha
    if cfg.shopgacha && check_task_available(dev, adb, templates, pos_mem, state, "gacha.png", 8.0) {
        match process_shopgacha(dev, adb, templates, pos_mem, state) {
            TaskResult::Kaiby(h) => return LoginOutcome::Kaiby(h),
            TaskResult::RandomFail => return LoginOutcome::RandomFail,
            TaskResult::Stopped => return LoginOutcome::Stopped,
            _ => {}
        }
    }

    // 7. Swap Shop / Swap Shop Event
    if cfg.swap_shop || cfg.swap_shopevent {
        if check_task_available(dev, adb, templates, pos_mem, state, "gacha.png", 12.0) {
            let mut event_heroes = HashMap::new();
            match process_swap_shop(dev, adb, templates, pos_mem, state, false, &mut event_heroes) {
                TaskResult::BackupComplete(prefix) => return LoginOutcome::BackupHero(prefix),
                TaskResult::Kaiby(h) => return LoginOutcome::Kaiby(h),
                TaskResult::RandomFail => return LoginOutcome::RandomFail,
                TaskResult::Stopped => return LoginOutcome::Stopped,
                _ => {}
            }
            if cfg.auto_trade_enabled {
                process_auto_trade(dev, adb, templates, pos_mem, state);
            }
        }
    }

    // 8. Box Round 2
    if cfg.box_second_round && check_task_available(dev, adb, templates, pos_mem, state, "box1.png", 6.0) {
        match process_box(dev, adb, templates, pos_mem, state) {
            TaskResult::Kaiby(h) => return LoginOutcome::Kaiby(h),
            TaskResult::Stopped => return LoginOutcome::Stopped,
            _ => {}
        }
    }

    // 9. Auto-Cap / Find Ranger / Check Gear folder scans
    let mut scan_tags: Vec<String> = Vec::new();
    if cfg.auto_cap {
        let found = scan_folder_items(dev, adb, templates, pos_mem, state, "auto-cap", cfg.auto_cap_scroll_rounds, 0.85);
        scan_tags.extend(found);
    }
    if cfg.find_ranger {
        let found = scan_folder_items(dev, adb, templates, pos_mem, state, "ranger", 10, 0.88);
        scan_tags.extend(found);
    }
    if cfg.check_gear {
        let found = scan_folder_items(dev, adb, templates, pos_mem, state, "gear", 10, 0.88);
        scan_tags.extend(found);
    }
    if !scan_tags.is_empty() {
        let prefix = scan_tags.iter().map(|s| format!("{}+", s)).collect::<String>();
        return LoginOutcome::BackupHero(prefix);
    }

    LoginOutcome::Success
}

fn run_login_until_lobby(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    xml_path: &Path,
) -> LoginOutcome {
    let cfg = state.cfg.lock().unwrap().clone();
    state.rotate_proxy(&format!("reroll {}", dev));
    adb.force_stop(dev);
    sleep_interruptible(state, 700);
    if !state.running.load(Ordering::Relaxed) {
        return LoginOutcome::Stopped;
    }

    state.update_device(dev, "Launching app", "working", None, Some(0));
    if !adb.start_app(dev) {
        adb.start_app(dev);
    }
    sleep_interruptible(state, 1500);

    // === Black / Dark-Gray Screen Check หลังเปิดแอพ (ลองได้ 3 ครั้งเหมือน login.py L14756) ===
    // ถ้าจอดำ/เทาเกิน black_screen_timeout_sec (8 วิ) -> force-stop + เปิดแอพใหม่ทันที!
    for black_attempt in 1..=3u32 {
        if !state.running.load(Ordering::Relaxed) {
            return LoginOutcome::Stopped;
        }
        let black_deadline = Instant::now() + Duration::from_secs_f64(cfg.black_screen_timeout_sec.max(6.0));
        let mut is_stuck = true;
        while Instant::now() < black_deadline && state.running.load(Ordering::Relaxed) {
            if let Some(frame) = adb.capture_screen(dev) {
                if !frame.is_dark_or_blank() {
                    is_stuck = false;
                    break;
                }
            }
            sleep_interruptible(state, 500);
        }
        if !is_stuck {
            break;
        }
        state.log(format!(
            "[{}] [BLACK] Dark/gray screen {:.0}s after launch (attempt {}/3) -> force-stop & relaunch",
            dev, cfg.black_screen_timeout_sec, black_attempt
        ));
        adb.force_stop(dev);
        sleep_interruptible(state, 1500);
        if !adb.start_app(dev) {
            adb.start_app(dev);
        }
        sleep_interruptible(state, 2500);
    }

    let mut loop_count: u32 = 0;
    let mut idle_loops: u32 = 0;
    let mut dark_streak: u32 = 0;
    let mut cap_fails: u32 = 0;
    let mut fixid_count: u32 = 0;
    let mut fixid_seen = false;
    let mut fixnetv3_count: u32 = 0;
    let mut event_passed = false;
    let mut fixokk_since: Option<Instant> = None;
    let mut alert2_since: Option<Instant> = None;
    let mut checkline_cooldown_until: Option<Instant> = None;
    let mut logged_res = false;
    let mut last_activity = Instant::now();

    while state.running.load(Ordering::Relaxed) {
        loop_count += 1;
        state.update_device(dev, "Logging in...", "working", None, Some(loop_count));

        if last_activity.elapsed() > Duration::from_secs(500) {
            return LoginOutcome::Requeue("500s timeout".to_string());
        }

        if loop_count % 100 == 0 {
            state.log(format!("[{}] [STUCK] {} iter -> relaunch app", dev, loop_count));
            state.rotate_proxy(&format!("force-stop {}", dev));
            adb.force_stop(dev);
            sleep_interruptible(state, 1500);
            adb.start_app(dev);
            sleep_interruptible(state, 3000);
            continue;
        }

        let frame = match adb.capture_screen(dev) {
            Some(f) => {
                cap_fails = 0;
                if !logged_res {
                    logged_res = true;
                    if f.orig_width != 960 || f.orig_height != 540 {
                        state.log(format!(
                            "[{}] [SCREEN] {}x{} -> 960x540 (auto-scale tap x{:.2}/x{:.2})",
                            dev,
                            f.orig_width,
                            f.orig_height,
                            f.orig_width as f64 / 960.0,
                            f.orig_height as f64 / 540.0
                        ));
                    }
                }
                f
            }
            None => {
                cap_fails += 1;
                if cap_fails == 1 || cap_fails % 5 == 0 {
                    state.log(format!("[{}] [CAPTURE] screencap failed ({}x)", dev, cap_fails));
                }
                sleep_interruptible(state, 1000);
                continue;
            }
        };

        if loop_count % 15 == 0 && !adb.app_running(dev) {
            state.log(format!("[{}] App crashed - relaunching", dev));
            adb.start_app(dev);
            sleep_interruptible(state, 3000);
            continue;
        }

        // Ongoing dark/gray screen guard: if stuck dark/blank for 10 consecutive iterations (~10s),
        // force-stop & relaunch immediately instead of waiting until Iter 100!
        if frame.is_dark_or_blank() {
            dark_streak += 1;
            if dark_streak >= 10 {
                state.log(format!(
                    "[{}] [BLACK] Stuck dark/gray screen ({} iters) -> force-stop & relaunch",
                    dev, dark_streak
                ));
                dark_streak = 0;
                adb.force_stop(dev);
                sleep_interruptible(state, 1500);
                adb.start_app(dev);
                sleep_interruptible(state, 2500);
                continue;
            }
        } else {
            dark_streak = 0;
        }

        let kaibyskip_on = state.cfg.lock().unwrap().kaibyskip;

        // 0) หลบไก่บี้ (kaibyskip=1): เจอ kaiby / fixkaibynew / fixkaibynew1 / fixkaibynew2 -> ปิดแอพ + ส่ง kaiby ทันที
        if kaibyskip_on {
            if let Some(hit) = detect_kaiby(&frame, templates, pos_mem) {
                return LoginOutcome::Kaiby(hit);
            }
        }

        // 1) fixaccep.png (DECLINE / ACCEPT) — มักเด้งซ้อนทับทั้ง fixid และหน้า Event -> กดก่อนเสมอ
        if let Some((x, y, sc)) = find_tmpl(&frame, templates, pos_mem, "fixaccep.png", 0.78) {
            last_activity = Instant::now();
            idle_loops = 0;
            state.log(format!("[{}] [POPUP] fixaccep.png ({:.2}) -> tap ({},{})", dev, sc, x, y));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 500);
            continue;
        }

        // 2) fixid1.png -> failed ทันที (sim 0.95 เหมือน login.py L14920)
        //    (ห้ามเช็ค login-failed.png ตรงนี้! ต้องเช็ค fixid.png ก่อนเหมือน login.py L14831 vs L15543
        //     ไม่งั้นหน้า Authentication failed จะโดน login-failed.png จับก่อนแล้วรีแอพ แทนที่จะกด fixokk -> refresh -> check!)
        if find_tmpl(&frame, templates, pos_mem, "fixid1.png", 0.95).is_some() {
            state.log(format!("[{}] Found fixid1.png -> login-failed", dev));
            return LoginOutcome::Failed("fixid1.png".to_string());
        }

        // 3) checkline.png: Full original login.py flow
        // click checkline -> check-l1 -> 4 checkboxes (932,207),(930,279),(928,351),(928,423)
        // -> check-l4 (or fallback Agree 430,475) -> check-ok1 -> wait clear + cooldown
        let cl_cooling = checkline_cooldown_until
            .map(|t| Instant::now() < t)
            .unwrap_or(false);
        if !cl_cooling {
            if let Some((x, y, sc)) = find_tmpl(&frame, templates, pos_mem, "checkline.png", 0.80) {
                last_activity = Instant::now();
                idle_loops = 0;
                state.log(format!(
                    "[{}] [POPUP] checkline.png ({:.2}) detected! Running full sequence...",
                    dev, sc
                ));
                adb.tap(dev, x, y);
                sleep_interruptible(state, 500);

                // Step 1: Wait + CLICK check-l1.png (<=60s, sim 0.85)
                let dl1 = Instant::now() + Duration::from_secs(60);
                while Instant::now() < dl1 && state.running.load(Ordering::Relaxed) {
                    if let Some(f) = adb.capture_screen(dev) {
                        if let Some((cx, cy, _)) = find_tmpl(&f, templates, pos_mem, "check-l1.png", 0.85) {
                            state.log(format!("[{}] [POPUP] Found + click check-l1.png ({},{})", dev, cx, cy));
                            adb.tap(dev, cx, cy);
                            break;
                        }
                    }
                    sleep_interruptible(state, 300);
                }

                // Step 2: Tap 4 checkboxes (72px spacing)
                state.log(format!(
                    "[{}] [POPUP] Tapping 4 checkboxes (932,207), (930,279), (928,351), (928,423)...",
                    dev
                ));
                for (cx, cy) in [(932, 207), (930, 279), (928, 351), (928, 423)] {
                    adb.tap(dev, cx, cy);
                    sleep_interruptible(state, 500);
                }

                // Step 3: Wait + CLICK check-l4.png (<=30s, sim 0.80)
                let dl4 = Instant::now() + Duration::from_secs(30);
                let mut clicked_l4 = false;
                while Instant::now() < dl4 && state.running.load(Ordering::Relaxed) {
                    if let Some(f) = adb.capture_screen(dev) {
                        if let Some((cx, cy, _)) = find_tmpl(&f, templates, pos_mem, "check-l4.png", 0.80) {
                            state.log(format!("[{}] [POPUP] Found + click check-l4.png ({},{})", dev, cx, cy));
                            adb.tap(dev, cx, cy);
                            clicked_l4 = true;
                            break;
                        }
                    }
                    sleep_interruptible(state, 300);
                }

                // Step 3b: Fallback Agree button at (430, 475) if check-l4 missing & checkline still visible
                if !clicked_l4 {
                    if let Some(f) = adb.capture_screen(dev) {
                        if find_tmpl(&f, templates, pos_mem, "checkline.png", 0.80).is_some() {
                            state.log(format!("[{}] [POPUP] check-l4 not found -> tap Agree (430,475)", dev));
                            adb.tap(dev, 430, 475);
                            sleep_interruptible(state, 500);
                        }
                    }
                }

                // Step 4: Wait + CLICK check-ok1.png (60 * 300ms = 18s, sim 0.80)
                for _ in 0..60 {
                    if !state.running.load(Ordering::Relaxed) {
                        break;
                    }
                    if let Some(f) = adb.capture_screen(dev) {
                        if let Some((cx, cy, _)) = find_tmpl(&f, templates, pos_mem, "check-ok1.png", 0.80) {
                            state.log(format!("[{}] [POPUP] Found + click check-ok1.png ({},{}) - DONE", dev, cx, cy));
                            adb.tap(dev, cx, cy);
                            sleep_interruptible(state, 300);
                            break;
                        }
                    }
                    sleep_interruptible(state, 300);
                }

                // Step 5: Wait for popup to clear (<=15s) + cooldown
                let settled_dl = Instant::now() + Duration::from_secs(15);
                let mut settled = false;
                while Instant::now() < settled_dl && state.running.load(Ordering::Relaxed) {
                    if let Some(f) = adb.capture_screen(dev) {
                        if find_tmpl(&f, templates, pos_mem, "checkline.png", 0.80).is_none() {
                            settled = true;
                            break;
                        }
                    }
                    sleep_interruptible(state, 300);
                }
                checkline_cooldown_until = Some(Instant::now() + Duration::from_secs(if settled { 3 } else { 15 }));
                state.log(if settled {
                    format!("[{}] [POPUP] Checkline settled!", dev)
                } else {
                    format!("[{}] [POPUP] Checkline still visible; cooldown 15s", dev)
                });
                continue;
            }
        }

        // 4) Network popups: fixnet1.png / fixnet.png / fixplay.png (repeat until gone up to 10x)
        let mut handled_net = false;
        for net_img in ["fixnet1.png", "fixnet.png", "fixplay.png"] {
            if let Some((x, y, sc)) = find_tmpl(&frame, templates, pos_mem, net_img, 0.80) {
                idle_loops = 0;
                state.log(format!("[{}] [NET] {} ({:.2}) -> tap ({},{})", dev, net_img, sc, x, y));
                adb.tap(dev, x, y);
                if net_img != "fixplay.png" {
                    state.rotate_proxy(&format!("fixnet {}", dev));
                }
                for click_n in 2..=10 {
                    sleep_interruptible(state, 700);
                    let Some(nf) = adb.capture_screen(dev) else { break; };
                    if net_img == "fixplay.png" {
                        if let Some((ox, oy, _)) = find_tmpl(&nf, templates, pos_mem, "check-ok1.png", 0.80) {
                            state.log(format!("[{}] [NET] check-ok1.png after fixplay -> tap ({},{})", dev, ox, oy));
                            adb.tap(dev, ox, oy);
                            sleep_interruptible(state, 400);
                            break;
                        }
                    }
                    if let Some((nx, ny, _)) = find_tmpl(&nf, templates, pos_mem, net_img, 0.80) {
                        state.log(format!("[{}] [NET] {} (#{}) -> tap ({},{})", dev, net_img, click_n, nx, ny));
                        adb.tap(dev, nx, ny);
                    } else {
                        break;
                    }
                }
                handled_net = true;
                break;
            }
        }
        if handled_net {
            continue;
        }

        // 5) fixnetv2.png -> fixnetv2ok.png
        if let Some((x, y, sc)) = find_tmpl(&frame, templates, pos_mem, "fixnetv2.png", 0.80) {
            idle_loops = 0;
            state.log(format!("[{}] [NET] fixnetv2 ({:.2}) -> tap ({},{})", dev, sc, x, y));
            state.rotate_proxy(&format!("fixnetv2 {}", dev));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 600);
            if let Some(f2) = adb.capture_screen(dev) {
                if let Some((ox, oy, _)) = find_tmpl(&f2, templates, pos_mem, "fixnetv2ok.png", 0.80) {
                    state.log(format!("[{}] [NET] fixnetv2ok -> tap ({},{})", dev, ox, oy));
                    adb.tap(dev, ox, oy);
                    sleep_interruptible(state, 300);
                }
            }
            continue;
        }

        // 6) fixnetv3.png -> tap (472, 361)
        if find_tmpl(&frame, templates, pos_mem, "fixnetv3.png", 0.80).is_some() {
            idle_loops = 0;
            fixnetv3_count += 1;
            state.log(format!("[{}] [NET] fixnetv3 (#{}) -> tap (472,361)", dev, fixnetv3_count));
            state.rotate_proxy(&format!("fixnetv3 {}", dev));
            adb.tap(dev, 472, 361);
            if fixnetv3_count >= 8 {
                state.log(format!("[{}] fixnetv3 >= 8 -> force-stop & rotate", dev));
                state.rotate_proxy(&format!("force-stop {}", dev));
                adb.force_stop(dev);
                sleep_interruptible(state, 1500);
                adb.start_app(dev);
                fixnetv3_count = 0;
            }
            sleep_interruptible(state, 700);
            continue;
        } else {
            fixnetv3_count = 0;
        }

        // 7) fixface.bmp -> BACK once; fixalerterror1 / fixcak / unkhow / fixbuglogin
        if find_tmpl(&frame, templates, pos_mem, "fixface.bmp", 0.80).is_some() {
            last_activity = Instant::now();
            idle_loops = 0;
            state.log(format!("[{}] [POPUP] fixface.bmp -> BACK", dev));
            adb.keyevent(dev, "4");
            sleep_interruptible(state, 1000);
            continue;
        }
        if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "fixalerterror1.png", 0.85) {
            last_activity = Instant::now();
            idle_loops = 0;
            state.log(format!("[{}] [POPUP] fixalerterror1.png -> tap ({},{})", dev, x, y));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 800);
            continue;
        }
        if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "fixcak.png", 0.85) {
            last_activity = Instant::now();
            idle_loops = 0;
            state.log(format!("[{}] [POPUP] fixcak.png -> tap ({},{})", dev, x, y));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 800);
            continue;
        }
        if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "unkhow.png", 0.85) {
            state.log(format!("[{}] [POPUP] unkhow.png -> tap ({},{}) & requeue", dev, x, y));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 1500);
            return LoginOutcome::Requeue("unkhow.png".to_string());
        }
        if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "fixbuglogin.png", 0.85) {
            state.log(format!("[{}] [POPUP] fixbuglogin.png -> restart app", dev));
            adb.tap(dev, x, y);
            sleep_interruptible(state, 1500);
            adb.force_stop(dev);
            sleep_interruptible(state, 2000);
            adb.start_app(dev);
            continue;
        }

        // 8) fixid.png (Authentication failed, sim 0.80 เหมือน login.py default similarity=0.80)
        //    -> กด OK -> ขอคิว Auth Queue -> สลับ Proxy / re-inject XML ถ้ารอบสูง -> refresh -> check
        if find_tmpl(&frame, templates, pos_mem, "fixid.png", 0.80).is_some() {
            last_activity = Instant::now();
            idle_loops = 0;
            fixid_seen = true;
            fixokk_since = None;

            // Step 1: Click OK on fixid popup immediately (retry up to 3s like login.py _click_fixid_ok)
            let ok_dl = Instant::now() + Duration::from_secs(3);
            let mut ok_first = true;
            while Instant::now() < ok_dl && state.running.load(Ordering::Relaxed) {
                let ok_frame_opt = if ok_first {
                    ok_first = false;
                    None
                } else {
                    adb.capture_screen(dev)
                };
                let fref = ok_frame_opt.as_ref().unwrap_or(&frame);
                if let Some((ox, oy, _)) = find_tmpl(fref, templates, pos_mem, "fixokk.png", 0.80)
                    .or_else(|| find_tmpl(fref, templates, pos_mem, "fikcheck.png", 0.80))
                    .or_else(|| find_tmpl(fref, templates, pos_mem, "fixok.png", 0.80))
                {
                    state.log(format!("[{}] [FIXID] Clicked OK ({},{}) -> waiting Auth Queue", dev, ox, oy));
                    adb.tap(dev, ox, oy);
                    sleep_interruptible(state, 800);
                    break;
                }
                sleep_interruptible(state, 250);
            }

            // Wait for Auth Queue slot (max 2 concurrent emulators doing auth/refresh)
            if !state.try_acquire_auth_slot() {
                sleep_interruptible(state, 1500);
                continue;
            }

            fixid_count += 1;
            state.log(format!("[{}] [AUTH-Q] fixid.png ({}/15) -> refresh -> check", dev, fixid_count));
            if matches!(fixid_count, 2 | 4 | 6 | 8 | 10 | 12) {
                state.rotate_proxy(&format!("fixid-{} {}", fixid_count, dev));
            }
            // ถ้ารีเฟรชแล้วยังติด fixid ถึงรอบ 5 หรือ 10 -> ยัดไฟล์ XML ซ้ำ + เปิดเกมใหม่ (กันเคสเกมล้าง pref ตอนเน็ตหลุด)
            if matches!(fixid_count, 5 | 10) {
                state.release_auth_slot();
                state.log(format!("[{}] [FIXID] รอบที่ {} -> re-inject XML + relaunch app", dev, fixid_count));
                let _ = adb.inject_xml(dev, xml_path);
                adb.start_app(dev);
                sleep_interruptible(state, 2500);
                continue;
            }
            if fixid_count >= 15 {
                state.release_auth_slot();
                state.rotate_proxy(&format!("fixid-15 {}", dev));
                return LoginOutcome::Failed("fixid x15".to_string());
            }

            // Step 2: click refresh.png (10s)
            let dl_ref = Instant::now() + Duration::from_secs(10);
            while Instant::now() < dl_ref && state.running.load(Ordering::Relaxed) {
                if let Some(f) = adb.capture_screen(dev) {
                    if let Some((rx, ry, _)) = find_tmpl(&f, templates, pos_mem, "refresh.png", 0.80) {
                        state.log(format!("[{}] Clicked refresh.png ({},{})", dev, rx, ry));
                        adb.tap(dev, rx, ry);
                        sleep_interruptible(state, 500);
                        break;
                    }
                }
                sleep_interruptible(state, 400);
            }
            // Step 3: wait for check.png (or fixokk/fixok) (20s)
            wait_and_click_check_after_refresh(dev, adb, templates, pos_mem, state, 20);
            state.release_auth_slot();
            continue;
        }

        // 9) Standalone refresh.png (หน้าล็อกอินที่มีปุ่ม refresh มุมขวาล่าง)
        //    นับรวมใน fixid_count ด้วย กันวนลูปไม่รู้จบถึง Iter 140+ เวลา fixid ถูกกดปิดไปก่อน
        if let Some((rx, ry, _)) = find_tmpl(&frame, templates, pos_mem, "refresh.png", 0.80) {
            if !state.try_acquire_auth_slot() {
                sleep_interruptible(state, 1000);
                continue;
            }
            last_activity = Instant::now();
            idle_loops = 0;
            fixid_count += 1;
            if matches!(fixid_count, 3 | 6 | 9 | 12) {
                state.rotate_proxy(&format!("fixid-{} {}", fixid_count, dev));
            }
            if matches!(fixid_count, 5 | 10) {
                state.release_auth_slot();
                state.log(format!("[{}] [REFRESH] วนหน้า Title ครบ {} รอบ -> re-inject XML + relaunch app", dev, fixid_count));
                let _ = adb.inject_xml(dev, xml_path);
                adb.start_app(dev);
                sleep_interruptible(state, 2500);
                continue;
            }
            if fixid_count >= 15 {
                state.release_auth_slot();
                state.rotate_proxy(&format!("fixid-15 {}", dev));
                return LoginOutcome::Failed("refresh/auth x15".to_string());
            }
            state.log(format!("[{}] [AUTH-Q] Found refresh.png ({}/15) -> click ({},{}) -> wait check.png", dev, fixid_count, rx, ry));
            adb.tap(dev, rx, ry);
            sleep_interruptible(state, 500);
            wait_and_click_check_after_refresh(dev, adb, templates, pos_mem, state, 30);
            state.release_auth_slot();
            continue;
        }

        // 10) alert2.png persistence check
        if find_tmpl(&frame, templates, pos_mem, "alert2.png", 0.80).is_some() {
            idle_loops = 0;
            match alert2_since {
                None => {
                    alert2_since = Some(Instant::now());
                    state.log(format!("[{}] Detected alert2.png... waiting {:.0}s", dev, cfg.alert2_timeout_sec));
                }
                Some(t0) if t0.elapsed().as_secs_f64() >= cfg.alert2_timeout_sec => {
                    state.log(format!("[{}] alert2 stuck {:.0}s -> rotate & restart", dev, cfg.alert2_timeout_sec));
                    state.rotate_proxy(&format!("alert2-clear {}", dev));
                    adb.force_stop(dev);
                    sleep_interruptible(state, 1500);
                    adb.start_app(dev);
                    alert2_since = None;
                    sleep_interruptible(state, 2000);
                    continue;
                }
                _ => {}
            }
        } else {
            alert2_since = None;
        }

        // 11) fixokk.png (immediate if fixid_seen, else wait 5s)
        if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "fixokk.png", 0.80) {
            idle_loops = 0;
            if fixid_seen {
                last_activity = Instant::now();
                state.log(format!("[{}] fixokk.png (post-fixid) -> tap ({},{})", dev, x, y));
                adb.tap(dev, x, y);
                fixokk_since = None;
                sleep_interruptible(state, 1500);
                continue;
            }
            match fixokk_since {
                None => {
                    fixokk_since = Some(Instant::now());
                    state.log(format!("[{}] Detected fixokk.png... waiting 5s", dev));
                }
                Some(t0) if t0.elapsed() >= Duration::from_secs(5) => {
                    last_activity = Instant::now();
                    state.log(format!("[{}] fixokk.png 5s -> tap ({},{})", dev, x, y));
                    adb.tap(dev, x, y);
                    fixokk_since = None;
                    sleep_interruptible(state, 1500);
                    continue;
                }
                _ => {}
            }
        } else {
            fixokk_since = None;
        }

        // 12) fixok.png (before event_passed)
        if !event_passed {
            if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "fixok.png", 0.80) {
                last_activity = Instant::now();
                idle_loops = 0;
                state.log(format!("[{}] [POPUP] fixok.png -> tap ({},{})", dev, x, y));
                adb.tap(dev, x, y);
                sleep_interruptible(state, 700);
                continue;
            }
        }

        // 12b) login-failed.png — เช็คหลัง fixid.png / refresh.png / fixokk.png แล้วเท่านั้น (เหมือน login.py L15543)
        if find_tmpl(&frame, templates, pos_mem, "login-failed.png", 0.95).is_some() {
            state.log(format!("[{}] Found login-failed.png -> requeue", dev));
            return LoginOutcome::Requeue("login-failed.png".to_string());
        }

        // 13) event.png -> กด event แล้วรัว BACK จนเจอ cancel.png (กด) หรือ stoplogin.png (sim 0.90)
        //     + เช็ค event ซ้ำจนเงียบครบ 5 วิ (เหมือน login.py L15582-15603 & _event_back_spam)
        if let Some((x, y, _)) = find_tmpl(&frame, templates, pos_mem, "event.png", 0.85) {
            last_activity = Instant::now();
            idle_loops = 0;
            event_passed = true;
            if let Some(outcome) = run_event_back_spam(dev, adb, templates, pos_mem, state, (x, y), &cfg, kaibyskip_on) {
                return outcome;
            }
            // Quiet check 5s: ถ้ายังมี event.png โผล่อีก -> รัว BACK อีกรอบ; ถ้าเจอ cancel.png -> กดแล้วรีเซ็ตเวลา
            let clear_dur = Duration::from_secs(5);
            let mut quiet_since = Instant::now();
            while quiet_since.elapsed() < clear_dur && state.running.load(Ordering::Relaxed) {
                if let Some(qf) = adb.capture_screen(dev) {
                    if kaibyskip_on {
                        if let Some(hit) = detect_kaiby(&qf, templates, pos_mem) {
                            return LoginOutcome::Kaiby(hit);
                        }
                    }
                    if let Some((ex, ey, _)) = find_tmpl(&qf, templates, pos_mem, "event.png", 0.85) {
                        if let Some(outcome) = run_event_back_spam(dev, adb, templates, pos_mem, state, (ex, ey), &cfg, kaibyskip_on) {
                            return outcome;
                        }
                        quiet_since = Instant::now();
                        continue;
                    }
                    if let Some((cx, cy, _)) = find_tmpl(&qf, templates, pos_mem, "cancel.png", 0.85) {
                        state.log(format!("[{}] [EVENT] cancel.png during quiet wait -> tap ({},{})", dev, cx, cy));
                        adb.tap(dev, cx, cy);
                        sleep_interruptible(state, 1000);
                        quiet_since = Instant::now();
                        continue;
                    }
                }
                sleep_interruptible(state, 500);
            }
            state.log(format!("[{}] [EVENT] Clear for 5s -> done event phase", dev));
            continue;
        }

        // 14) Lobby check (stoplogin / gacha / misson / box1 — matches login.py _at_lobby)
        if let Some(marker) = detect_lobby_marker(&frame, templates, pos_mem) {
            state.log(format!("[{}] [LOBBY] Found {} -> Login complete!", dev, marker));
            return LoginOutcome::Success;
        }

        idle_loops += 1;
        if idle_loops % 15 == 0 {
            log_watch_scores(dev, &frame, templates, state, idle_loops);
        }

        sleep_interruptible(state, cfg.loop_delay_ms);
    }

    LoginOutcome::Stopped
}

fn run_event_back_spam(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    event_xy: (i32, i32),
    cfg: &AppConfig,
    kaibyskip_on: bool,
) -> Option<LoginOutcome> {
    state.log(format!(
        "[{}] [EVENT] Detected event.png ({},{}) -> tap & BACK spam",
        dev, event_xy.0, event_xy.1
    ));
    adb.tap(dev, event_xy.0, event_xy.1);
    sleep_interruptible(state, 1000);

    let step = cfg.event_back_step.max(1);
    let wait_ms = (cfg.event_back_wait_sec.max(0.2) * 1000.0) as u64;
    let after_cancel_ms = (cfg.event_after_cancel_wait_sec.max(0.5) * 1000.0) as u64;
    let mut back_press_count: u32 = 0;

    while back_press_count < 30 && state.running.load(Ordering::Relaxed) {
        for _ in 0..step {
            adb.keyevent(dev, "4");
            back_press_count += 1;
        }
        state.log(format!(
            "[{}] [EVENT] Back x{} (Total: {})",
            dev, step, back_press_count
        ));
        sleep_interruptible(state, wait_ms);

        if let Some(ef) = adb.capture_screen(dev) {
            if kaibyskip_on {
                if let Some(hit) = detect_kaiby(&ef, templates, pos_mem) {
                    return Some(LoginOutcome::Kaiby(hit));
                }
            }
            if let Some((cx, cy, _)) = find_tmpl(&ef, templates, pos_mem, "cancel.png", 0.85) {
                state.log(format!("[{}] [EVENT] Found cancel.png -> tap ({},{})", dev, cx, cy));
                adb.tap(dev, cx, cy);
                sleep_interruptible(state, after_cancel_ms);
                break;
            }
            if find_tmpl(&ef, templates, pos_mem, "stoplogin.png", 0.90).is_some() {
                state.log(format!("[{}] [EVENT] Found stoplogin.png -> breaking BACK loop", dev));
                break;
            }
        }
    }
    None
}

fn detect_lobby_marker(
    frame: &ScreenFrame,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
) -> Option<&'static str> {
    for name in ["stoplogin.png", "gacha.png", "misson.png", "box1.png"] {
        if find_tmpl(frame, templates, pos_mem, name, 0.80).is_some() {
            return Some(name);
        }
    }
    None
}

fn wait_and_click_check_after_refresh(
    dev: &str,
    adb: &AdbClient,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    state: &SharedAppState,
    timeout_secs: u64,
) {
    let dl = Instant::now() + Duration::from_secs(timeout_secs);
    while Instant::now() < dl && state.running.load(Ordering::Relaxed) {
        if let Some(f) = adb.capture_screen(dev) {
            // ถ้ามี fixid.png อยู่ด้วย ห้ามแอบกด fixokk ตรงนี้ ให้กลับไปลูปหลักเพื่อนับ fixid_count + หมุน Proxy!
            if find_tmpl(&f, templates, pos_mem, "fixid.png", 0.80).is_some() {
                return;
            }
            if let Some((ox, oy, _)) = find_tmpl(&f, templates, pos_mem, "fixokk.png", 0.80)
                .or_else(|| find_tmpl(&f, templates, pos_mem, "fixok.png", 0.80))
            {
                state.log(format!("[{}] Found fixok/fixokk -> tap ({},{})", dev, ox, oy));
                adb.tap(dev, ox, oy);
                sleep_interruptible(state, 300);
                return;
            }
            if let Some((cx, cy, _)) = find_tmpl(&f, templates, pos_mem, "check.png", 0.85) {
                state.log(format!("[{}] Found check.png -> tap ({},{})", dev, cx, cy));
                adb.tap(dev, cx, cy);
                sleep_interruptible(state, 400);
                for _ in 0..4 {
                    if let Some(f2) = adb.capture_screen(dev) {
                        if find_tmpl(&f2, templates, pos_mem, "fixid.png", 0.80).is_some() {
                            return;
                        }
                        if let Some((ox, oy, _)) = find_tmpl(&f2, templates, pos_mem, "fixokk.png", 0.80)
                            .or_else(|| find_tmpl(&f2, templates, pos_mem, "fixok.png", 0.80))
                            .or_else(|| find_tmpl(&f2, templates, pos_mem, "fikcheck.png", 0.80))
                        {
                            adb.tap(dev, ox, oy);
                            sleep_interruptible(state, 300);
                            return;
                        }
                    }
                    sleep_interruptible(state, 250);
                }
                return;
            }
        }
        sleep_interruptible(state, 250);
    }
}

fn log_watch_scores(
    dev: &str,
    frame: &ScreenFrame,
    templates: &TemplateBank,
    state: &SharedAppState,
    idle_n: u32,
) {
    let watch = [
        "checkline.png",
        "fixnet1.png",
        "fixnetv3.png",
        "fixplay.png",
        "fixaccep.png",
        "fixid.png",
        "refresh.png",
        "check.png",
        "event.png",
        "stoplogin.png",
        "alert2.png",
        "fixok.png",
        "fixokk.png",
    ];
    let mut scores: Vec<(f32, &str)> = Vec::new();
    for name in watch {
        if let Some(t) = templates.get(name) {
            scores.push((best_score(frame, &t), name));
        }
    }
    scores.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let top: String = scores
        .iter()
        .take(5)
        .map(|(sc, n)| format!("{}={:.2}", n, sc))
        .collect::<Vec<_>>()
        .join(" ");
    state.log(format!(
        "[{}] [WATCH] idle {} ({}x{}) | {}",
        dev, idle_n, frame.orig_width, frame.orig_height, top
    ));
}

pub fn detect_kaiby(
    frame: &ScreenFrame,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
) -> Option<String> {
    for name in KAIBY_STD {
        if find_tmpl(frame, templates, pos_mem, name, 0.85).is_some() {
            return Some((*name).to_string());
        }
    }
    for name in KAIBY_NEW {
        if find_tmpl(frame, templates, pos_mem, name, 0.85).is_some() {
            return Some((*name).to_string());
        }
    }
    None
}

pub fn find_tmpl(
    frame: &ScreenFrame,
    templates: &TemplateBank,
    pos_mem: &mut PositionCache,
    name: &str,
    threshold: f32,
) -> Option<(i32, i32, f32)> {
    let tmpl = templates.get(name)?;
    let key = format!("{}:{:.2}", name, threshold);
    pos_mem.find(frame, &tmpl, &key, threshold)
}

fn move_file(src: &Path, dst: &Path) -> std::io::Result<()> {
    if fs::rename(src, dst).is_ok() {
        return Ok(());
    }
    fs::copy(src, dst)?;
    fs::remove_file(src)?;
    Ok(())
}

pub fn sleep_interruptible(state: &SharedAppState, total_ms: u64) {
    let mut left = total_ms;
    while left > 0 && state.running.load(Ordering::Relaxed) {
        let step = left.min(200);
        std::thread::sleep(Duration::from_millis(step));
        left -= step;
    }
}
