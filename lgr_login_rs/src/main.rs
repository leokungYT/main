#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod adb;
mod config;
mod proxy;
mod tasks_core;
mod tasks_gacha;
mod vision;
mod worker;

use adb::AdbClient;
use config::AppConfig;
use eframe::egui;
use proxy::ProxyBridgeHandle;
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};
use vision::TemplateBank;
use worker::{DeviceUiState, SharedAppState};

#[derive(PartialEq, Eq)]
enum ActiveTab {
    Dashboard,
    Config,
}

struct LgrLoginApp {
    state: Arc<SharedAppState>,
    adb: Arc<std::sync::Mutex<Option<AdbClient>>>,
    templates: Arc<TemplateBank>,
    cfg_edit: AppConfig,
    tab: ActiveTab,
    last_proxy_poll: Instant,
    auto_scroll: bool,
    save_msg: String,
}

impl LgrLoginApp {
    fn new() -> Self {
        if let Ok(exe) = std::env::current_exe() {
            if let Some(dir) = exe.parent() {
                if dir.join("img").is_dir() {
                    let _ = std::env::set_current_dir(dir);
                } else if let Some(parent) = dir.parent() {
                    if parent.join("img").is_dir() {
                        let _ = std::env::set_current_dir(parent);
                    }
                }
            }
        }
        let cfg = AppConfig::load_from_disk();
        let cfg_edit = cfg.clone();
        let img_dir = PathBuf::from(&cfg.img_dir);
        let state = SharedAppState::new(cfg);
        let state_init = Arc::clone(&state);
        // Move ADB discovery off the UI thread so the window opens instantly (<0.2s)
        let adb_slot = Arc::new(std::sync::Mutex::new(None));
        let adb_init = Arc::clone(&adb_slot);
        std::thread::spawn(move || {
            if let Some(a) = AdbClient::find() {
                state_init.log(format!("ADB ready: {}", a.adb_path));
                let devs = a.list_devices();
                {
                    let mut g = state_init.devices.lock().unwrap();
                    g.clear();
                    for d in &devs {
                        g.push(DeviceUiState {
                            device_id: d.clone(),
                            status: "Ready".to_string(),
                            badge: "idle".to_string(),
                            current_file: "-".to_string(),
                            proxy: "-".to_string(),
                            iter: 0,
                        });
                    }
                }
                state_init.log(format!("Detected {} emulator(s): {}", devs.len(), devs.join(", ")));
                *adb_init.lock().unwrap() = Some(a);
            } else {
                state_init.log("ERROR: adb.exe not found! Make sure MuMu Player or ADB is installed.");
            }
        });
        Self {
            state,
            adb: adb_slot,
            templates: Arc::new(TemplateBank::new(img_dir)),
            cfg_edit,
            tab: ActiveTab::Dashboard,
            last_proxy_poll: Instant::now(),
            auto_scroll: true,
            save_msg: String::new(),
        }
    }

    fn scan_devices(&mut self) {
        let adb_opt = self.adb.lock().unwrap().clone();
        let Some(adb) = adb_opt else {
            self.state.log("ADB not ready yet...");
            return;
        };
        let st = Arc::clone(&self.state);
        std::thread::spawn(move || {
            let devs = adb.list_devices();
            {
                let mut g = st.devices.lock().unwrap();
                g.clear();
                for d in &devs {
                    g.push(DeviceUiState {
                        device_id: d.clone(),
                        status: "Ready".to_string(),
                        badge: "idle".to_string(),
                        current_file: "-".to_string(),
                        proxy: "-".to_string(),
                        iter: 0,
                    });
                }
            }
            st.log(format!("Detected {} emulator(s): {}", devs.len(), devs.join(", ")));
        });
    }

    fn sync_cfg_to_state(&self) {
        *self.state.cfg.lock().unwrap() = self.cfg_edit.clone();
    }

    fn start_all(&mut self) {
        if self.state.running.load(Ordering::Relaxed) {
            return;
        }
        let Some(adb) = self.adb.lock().unwrap().clone() else {
            self.state.log("Cannot start: ADB not found");
            return;
        };
        let devs: Vec<String> = {
            let cur: Vec<String> = self
                .state
                .devices
                .lock()
                .unwrap()
                .iter()
                .map(|d| d.device_id.clone())
                .collect();
            if cur.is_empty() {
                adb.list_devices()
            } else {
                cur
            }
        };
        if devs.is_empty() {
            self.state.log("No emulators connected!");
            return;
        }

        self.sync_cfg_to_state();
        self.state.running.store(true, Ordering::Relaxed);
        let state = Arc::clone(&self.state);
        let templates = Arc::clone(&self.templates);
        let use_ws = self.cfg_edit.use_webshare && std::path::Path::new("proxy.txt").is_file();
        let shard = self.cfg_edit.proxy_shard.trim().to_string();

        std::thread::spawn(move || {
            if use_ws {
                use std::os::windows::process::CommandExt;
                for bat in ["DISABLE-ALL-VPN.bat", "clear-proxy.bat"] {
                    if std::path::Path::new(bat).is_file() {
                        state.log(format!("[WEBSHARE] Running {} --nopause ...", bat));
                        let _ = std::process::Command::new("cmd")
                            .args(["/C", bat, "--nopause"])
                            .env("ADB_OVERRIDE", &adb.adb_path)
                            .creation_flags(0x08000000)
                            .status();
                    }
                }
                let st_log = Arc::clone(&state);
                match ProxyBridgeHandle::start(
                    &devs,
                    "proxy.txt",
                    &shard,
                    Arc::new(move |m| st_log.log(m)),
                ) {
                    Ok(handle) => {
                        let ports = handle.ports.clone();
                        *state.proxy_bridge.lock().unwrap() = Some(handle);
                        let mut handles = Vec::new();
                        for d in &devs {
                            if let Some(&port) = ports.get(d) {
                                let adb_c = adb.clone();
                                let d_c = d.clone();
                                let st_c = Arc::clone(&state);
                                handles.push(std::thread::spawn(move || {
                                    let mode = adb_c.setup_webshare_tproxy(&d_c, port);
                                    st_c.log(format!("[{}] Hybrid Proxy ready ({})", d_c, mode));
                                }));
                            }
                        }
                        for h in handles {
                            let _ = h.join();
                        }
                        state.refresh_device_proxies();
                    }
                    Err(e) => {
                        state.log(format!("[WEBSHARE] Rust bridge failed: {} -> fallback ExpressVPN/swap_bot", e));
                        ensure_swap_bot_running(&state);
                    }
                }
            } else {
                state.log("[NET-MODE] No proxy.txt -> ExpressVPN / swap_bot mode");
                // Launch swap_bot immediately in background (never blocks workers!)
                let st_sb = Arc::clone(&state);
                std::thread::spawn(move || ensure_swap_bot_running(&st_sb));
                // Clear stale TProxy in parallel (non-blocking, so 1 slow emulator never freezes startup)
                for d in &devs {
                    let adb_c = adb.clone();
                    let d_c = d.clone();
                    std::thread::spawn(move || adb_c.clear_webshare_tproxy(&d_c));
                }
            }

            for d in devs {
                if !state.running.load(Ordering::Relaxed) {
                    break;
                }
                worker::spawn_worker(d, adb.clone(), Arc::clone(&templates), Arc::clone(&state));
                std::thread::sleep(Duration::from_millis(700));
            }
        });
    }

    fn stop_all(&mut self) {
        self.state.running.store(false, Ordering::Relaxed);
        if let Some(br) = self.state.proxy_bridge.lock().unwrap().take() {
            br.stop();
        }
        self.state.log("Stopping all workers...");
    }
}

impl Drop for LgrLoginApp {
    fn drop(&mut self) {
        self.stop_all();
    }
}

impl eframe::App for LgrLoginApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        ctx.request_repaint_after(Duration::from_millis(250));
        if self.last_proxy_poll.elapsed() >= Duration::from_secs(3) {
            self.last_proxy_poll = Instant::now();
            self.state.refresh_device_proxies();
        }

        let is_running = self.state.running.load(Ordering::Relaxed);

        egui::TopBottomPanel::top("top_bar").show(ctx, |ui| {
            ui.add_space(6.0);
            ui.horizontal(|ui| {
                ui.heading(
                    egui::RichText::new("LGR Bot (Rust Full)")
                        .strong()
                        .color(egui::Color32::from_rgb(100, 210, 255)),
                );
                ui.separator();

                if !is_running {
                    if ui
                        .add(
                            egui::Button::new(egui::RichText::new("▶ START").strong().color(egui::Color32::WHITE))
                                .fill(egui::Color32::from_rgb(30, 150, 70)),
                        )
                        .clicked()
                    {
                        self.start_all();
                    }
                } else if ui
                    .add(
                        egui::Button::new(egui::RichText::new("■ STOP").strong().color(egui::Color32::WHITE))
                            .fill(egui::Color32::from_rgb(190, 45, 45)),
                    )
                    .clicked()
                {
                    self.stop_all();
                }

                if ui.add_enabled(!is_running, egui::Button::new("🔄 Scan ADB")).clicked() {
                    self.scan_devices();
                }

                ui.separator();
                ui.selectable_value(&mut self.tab, ActiveTab::Dashboard, "📊 Dashboard");
                ui.selectable_value(&mut self.tab, ActiveTab::Config, "⚙ Config");

                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let ok = self.state.success_count.load(Ordering::Relaxed);
                    let kb = self.state.kaiby_count.load(Ordering::Relaxed);
                    let rf = self.state.random_fail_count.load(Ordering::Relaxed);
                    let fl = self.state.fail_count.load(Ordering::Relaxed);
                    let q = self.state.queue_count.load(Ordering::Relaxed);
                    ui.label(egui::RichText::new(format!("✗ Fail: {}", fl)).color(egui::Color32::from_rgb(240, 95, 95)));
                    ui.label(egui::RichText::new(format!("🎲 RFail: {}", rf)).color(egui::Color32::from_rgb(230, 140, 80)));
                    ui.label(egui::RichText::new(format!("⚠ Kaiby: {}", kb)).color(egui::Color32::from_rgb(245, 190, 65)));
                    ui.label(egui::RichText::new(format!("✓ OK: {}", ok)).color(egui::Color32::from_rgb(80, 220, 120)));
                    ui.label(egui::RichText::new(format!("Queue: {}", q)).color(egui::Color32::LIGHT_GRAY));
                });
            });
            ui.add_space(6.0);
        });

        egui::TopBottomPanel::bottom("log_panel")
            .resizable(true)
            .default_height(190.0)
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.label(egui::RichText::new("Live Logs").strong());
                    ui.checkbox(&mut self.auto_scroll, "Auto-scroll");
                    if ui.button("Clear").clicked() {
                        self.state.logs.lock().unwrap().clear();
                    }
                });
                ui.separator();
                egui::ScrollArea::vertical()
                    .stick_to_bottom(self.auto_scroll)
                    .show(ui, |ui| {
                        let logs = self.state.logs.lock().unwrap();
                        for ln in logs.iter() {
                            ui.label(egui::RichText::new(ln).monospace().size(11.5));
                        }
                    });
            });

        egui::CentralPanel::default().show(ctx, |ui| match self.tab {
            ActiveTab::Dashboard => {
                egui::SidePanel::right("heroes_panel")
                    .resizable(true)
                    .default_width(210.0)
                    .show_inside(ui, |ui| {
                        ui.heading("🏆 Heroes Found");
                        ui.separator();
                        let heroes = self.state.heroes_found.lock().unwrap().clone();
                        if heroes.is_empty() {
                            ui.label(egui::RichText::new("No heroes yet...").color(egui::Color32::GRAY));
                        } else {
                            let mut items: Vec<(String, usize)> = heroes.into_iter().collect();
                            items.sort_by(|a, b| b.1.cmp(&a.1));
                            for (name, cnt) in items {
                                ui.horizontal(|ui| {
                                    ui.label(egui::RichText::new(&name).color(egui::Color32::from_rgb(255, 220, 100)).strong());
                                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                                        ui.monospace(format!("x{}", cnt));
                                    });
                                });
                            }
                        }
                    });

                ui.heading("Emulators");
                ui.separator();
                let devs = self.state.devices.lock().unwrap().clone();
                egui::ScrollArea::vertical().show(ui, |ui| {
                    egui::Grid::new("devices_grid")
                        .num_columns(6)
                        .striped(true)
                        .spacing([12.0, 6.0])
                        .show(ui, |ui| {
                            ui.strong("#");
                            ui.strong("Device");
                            ui.strong("Status");
                            ui.strong("Iter");
                            ui.strong("Proxy IP");
                            ui.strong("Current XML");
                            ui.end_row();

                            for (idx, d) in devs.iter().enumerate() {
                                let color = match d.badge.as_str() {
                                    "working" => egui::Color32::from_rgb(90, 190, 255),
                                    "success" => egui::Color32::from_rgb(80, 220, 120),
                                    "kaiby" => egui::Color32::from_rgb(245, 190, 65),
                                    "error" => egui::Color32::from_rgb(240, 95, 95),
                                    _ => egui::Color32::GRAY,
                                };
                                ui.label(format!("{}", idx + 1));
                                ui.monospace(&d.device_id);
                                ui.label(egui::RichText::new(&d.status).color(color).strong());
                                ui.monospace(format!("{}", d.iter));
                                ui.monospace(&d.proxy);
                                ui.label(&d.current_file);
                                ui.end_row();
                            }
                        });
                });
            }
            ActiveTab::Config => {
                ui.horizontal(|ui| {
                    ui.heading("⚙ Bot Configuration (configmain.json)");
                    if ui.button("💾 Save Config").clicked() {
                        self.sync_cfg_to_state();
                        match self.cfg_edit.save_to_disk() {
                            Ok(_) => {
                                self.save_msg = "Saved configmain.json ✓".to_string();
                                self.state.log("Saved configmain.json");
                            }
                            Err(e) => self.save_msg = format!("Save error: {}", e),
                        }
                    }
                    if !self.save_msg.is_empty() {
                        ui.label(egui::RichText::new(&self.save_msg).color(egui::Color32::from_rgb(80, 220, 120)));
                    }
                });
                ui.separator();

                egui::ScrollArea::vertical().show(ui, |ui| {
                    ui.columns(2, |cols| {
                        cols[0].strong("Login & Network");
                        cols[0].checkbox(&mut self.cfg_edit.use_webshare, "🌐 Webshare Proxy (Rust Bridge)");
                        cols[0].horizontal(|ui| {
                            ui.label("Proxy Shard (e.g. 1/5):");
                            ui.add(egui::TextEdit::singleline(&mut self.cfg_edit.proxy_shard).desired_width(60.0));
                        });
                        cols[0].checkbox(&mut self.cfg_edit.kaibyskip, "⚡ Kaibyskip (หลบไก่บี้ + fixkaibynew*)");
                        cols[0].checkbox(&mut self.cfg_edit.kaibycheck, "⏩ Kaibycheck (ข้ามเช็คไก่บี้)");
                        cols[0].checkbox(&mut self.cfg_edit.pos_cache, "🧠 Position Cache (จำตำแหน่งปุ่ม)");
                        cols[0].separator();

                        cols[0].strong("Boxes & Daily Tasks");
                        cols[0].checkbox(&mut self.cfg_edit.seven_day, "📅 7-Day Login (7day)");
                        cols[0].checkbox(&mut self.cfg_edit.box_first_round, "📦 Gift Box Round 1");
                        cols[0].checkbox(&mut self.cfg_edit.box_second_round, "📦 Gift Box Round 2");
                        cols[0].checkbox(&mut self.cfg_edit.misson, "📋 Mission");
                        cols[0].checkbox(&mut self.cfg_edit.login_kaiby, "🎡 Login-Kaiby (Wheel / Raid-Boss)");

                        cols[1].strong("Gacha & Swap Shop");
                        cols[1].checkbox(&mut self.cfg_edit.shopgacha, "🏪 Leonard Shop Gacha (shopgacha)");
                        cols[1].checkbox(&mut self.cfg_edit.swap_shop, "🎲 Swap Shop (swap_shop)");
                        cols[1].checkbox(&mut self.cfg_edit.swap_shopevent, "🎉 Swap Shop Event (swap_shopevent)");
                        cols[1].checkbox(&mut self.cfg_edit.swap_slot, "🔀 สลับตู้หลัก/รอง 3 รอบ (swap_slot)");
                        cols[1].checkbox(&mut self.cfg_edit.all_in, "💎 All-In Mode (สุ่มด้วยเพชร)");
                        cols[1].checkbox(&mut self.cfg_edit.channels_img, "🖼 Use gachaslot.png (channels_img)");
                        cols[1].checkbox(&mut self.cfg_edit.auto_trade_enabled, "🔄 Auto Trade");
                        cols[1].horizontal(|ui| {
                            ui.label("Max Gacha (0=unlimited):");
                            ui.add(egui::DragValue::new(&mut self.cfg_edit.max_gacha).range(0..=100));
                        });
                        cols[1].separator();

                        cols[1].strong("Stage & Scan Modes");
                        cols[1].checkbox(&mut self.cfg_edit.play30, "🎮 Play Stage 30");
                        cols[1].checkbox(&mut self.cfg_edit.play100, "🎮 Play Stage 100");
                        cols[1].checkbox(&mut self.cfg_edit.play150, "🎮 Play Stage 150");
                        cols[1].checkbox(&mut self.cfg_edit.auto_cap, "🧩 Auto-Cap Scan");
                        cols[1].checkbox(&mut self.cfg_edit.find_ranger, "🔍 Find Ranger Scan");
                        cols[1].checkbox(&mut self.cfg_edit.check_gear, "🛡 Check Gear Scan");
                        cols[1].separator();

                        cols[1].strong("🦸 ตั้งชื่อตัวหลัก (HERO_MAPPING: gachahero1–8)");
                        for h in &mut self.cfg_edit.hero_mapping {
                            cols[1].horizontal(|ui| {
                                ui.checkbox(&mut h.enabled, "");
                                ui.monospace(format!("{:<11}", h.stem));
                                ui.add(egui::TextEdit::singleline(&mut h.name).desired_width(130.0));
                            });
                        }
                    });
                });
            }
        });
    }
}

fn install_thai_font(ctx: &egui::Context) {
    let candidates = [
        r"C:\Windows\Fonts\tahoma.ttf",
        r"C:\Windows\Fonts\leelawui.ttf",
        r"C:\Windows\Fonts\LeelawUI.ttf",
    ];
    for p in candidates {
        if let Ok(bytes) = std::fs::read(p) {
            let mut fonts = egui::FontDefinitions::default();
            fonts.font_data.insert("thai".to_owned(), egui::FontData::from_owned(bytes));
            fonts
                .families
                .entry(egui::FontFamily::Proportional)
                .or_default()
                .push("thai".to_owned());
            fonts
                .families
                .entry(egui::FontFamily::Monospace)
                .or_default()
                .push("thai".to_owned());
            ctx.set_fonts(fonts);
            break;
        }
    }
}

fn ensure_swap_bot_running(state: &SharedAppState) {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    const CREATE_NO_WINDOW: u32 = 0x08000000;

    // 1) Check if swap_bot.py or swap_bot.exe is already running
    let ps_cmd = "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe' OR Name='swap_bot.exe'\" | ForEach-Object { \"$($_.CommandLine)\" }";
    if let Ok(out) = Command::new("powershell")
        .args(["-NoProfile", "-Command", ps_cmd])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
    {
        let txt = String::from_utf8_lossy(&out.stdout).to_ascii_lowercase();
        if txt.contains("swap_bot.py") || txt.contains("swap_bot.exe") {
            state.log("[SWAP_BOT] already running -> using .host_wg_trigger");
            return;
        }
    }

    // 2) Try launching swap_bot/swap_bot.py via pythonw/python, or fallback swap_bot/dist/swap_bot.exe
    let py_candidates = [
        PathBuf::from("swap_bot").join("swap_bot.py"),
        PathBuf::from("swap_bot.py"),
    ];
    if let Some(py_path) = py_candidates.into_iter().find(|p| p.is_file()) {
        let abs = std::fs::canonicalize(&py_path).unwrap_or(py_path);
        let work_dir = abs
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| PathBuf::from("."));
        for interp in ["pythonw.exe", "python.exe", "py.exe"] {
            if let Ok(child) = Command::new(interp)
                .arg(&abs)
                .current_dir(&work_dir)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .creation_flags(CREATE_NO_WINDOW)
                .spawn()
            {
                state.log(format!(
                    "[SWAP_BOT] Auto-launched {} (PID {})",
                    abs.display(),
                    child.id()
                ));
                return;
            }
        }
    }

    let exe_candidates = [
        PathBuf::from("swap_bot").join("dist").join("swap_bot.exe"),
        PathBuf::from("swap_bot").join("swap_bot.exe"),
        PathBuf::from("swap_bot.exe"),
    ];
    if let Some(exe_path) = exe_candidates.into_iter().find(|p| p.is_file()) {
        let abs = std::fs::canonicalize(&exe_path).unwrap_or(exe_path);
        let work_dir = abs
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| PathBuf::from("."));
        if let Ok(child) = Command::new(&abs).current_dir(&work_dir).spawn() {
            state.log(format!(
                "[SWAP_BOT] Auto-launched {} (PID {})",
                abs.display(),
                child.id()
            ));
            return;
        }
    }

    state.log("[SWAP_BOT] swap_bot not found (writing .host_wg_trigger anyway)");
}

fn main() {
    std::panic::set_hook(Box::new(|info| {
        let _ = std::fs::write("lgr_login_crash.log", format!("PANIC: {}\n", info));
    }));
    let opts = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1060.0, 660.0])
            .with_title("LGR Bot (Rust Full v0.2.14)"),
        renderer: eframe::Renderer::Wgpu,
        ..Default::default()
    };
    if let Err(e) = eframe::run_native(
        "LGR Bot (Rust Full)",
        opts,
        Box::new(|cc| {
            cc.egui_ctx.set_visuals(egui::Visuals::dark());
            install_thai_font(&cc.egui_ctx);
            Ok(Box::new(LgrLoginApp::new()))
        }),
    ) {
        let _ = std::fs::write("lgr_login_crash.log", format!("EFRAME ERROR: {:?}\n", e));
    }
}
