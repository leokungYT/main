#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod adb;
mod config;
mod proxy;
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

struct LgrLoginApp {
    state: Arc<SharedAppState>,
    adb: Option<AdbClient>,
    templates: Arc<TemplateBank>,
    kaibyskip_ui: bool,
    webshare_ui: bool,
    proxy_shard_ui: String,
    last_proxy_poll: Instant,
    auto_scroll: bool,
}

impl LgrLoginApp {
    fn new() -> Self {
        // Always run in exe's folder (or parent if inside bin/)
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
        let kaibyskip_ui = cfg.kaibyskip;
        let webshare_ui = cfg.use_webshare;
        let proxy_shard_ui = cfg.proxy_shard.clone();
        let img_dir = PathBuf::from(&cfg.img_dir);
        let state = SharedAppState::new(cfg);
        let adb = AdbClient::find();
        if let Some(ref a) = adb {
            state.log(format!("ADB ready: {}", a.adb_path));
        } else {
            state.log("ERROR: adb.exe not found! Make sure MuMu Player or ADB is installed.");
        }
        let mut app = Self {
            state,
            adb,
            templates: Arc::new(TemplateBank::new(img_dir)),
            kaibyskip_ui,
            webshare_ui,
            proxy_shard_ui,
            last_proxy_poll: Instant::now(),
            auto_scroll: true,
        };
        app.scan_devices();
        app
    }

    fn scan_devices(&mut self) {
        let Some(ref adb) = self.adb else { return };
        let devs = adb.list_devices();
        let mut g = self.state.devices.lock().unwrap();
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
        drop(g);
        self.state.log(format!("Detected {} emulator(s): {}", devs.len(), devs.join(", ")));
    }

    fn start_all(&mut self) {
        if self.state.running.load(Ordering::Relaxed) {
            return;
        }
        let Some(adb) = self.adb.clone() else {
            self.state.log("Cannot start: ADB not found");
            return;
        };
        self.scan_devices();
        let devs: Vec<String> = self
            .state
            .devices
            .lock()
            .unwrap()
            .iter()
            .map(|d| d.device_id.clone())
            .collect();
        if devs.is_empty() {
            self.state.log("No emulators connected!");
            return;
        }

        // Sync UI toggles into config
        {
            let mut c = self.state.cfg.lock().unwrap();
            c.kaibyskip = self.kaibyskip_ui;
            c.use_webshare = self.webshare_ui;
            c.proxy_shard = self.proxy_shard_ui.trim().to_string();
        }

        self.state.running.store(true, Ordering::Relaxed);
        let state = Arc::clone(&self.state);
        let templates = Arc::clone(&self.templates);
        let use_ws = self.webshare_ui;
        let shard = self.proxy_shard_ui.trim().to_string();

        // Setup proxy + launch workers in background thread so GUI never freezes
        std::thread::spawn(move || {
            if use_ws {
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
                        state.log(format!("[WEBSHARE] Failed to start Rust bridge: {} (running direct)", e));
                    }
                }
            } else {
                for d in &devs {
                    adb.clear_webshare_tproxy(d);
                }
            }

            for d in devs {
                if !state.running.load(Ordering::Relaxed) {
                    break;
                }
                worker::spawn_worker(d, adb.clone(), Arc::clone(&templates), Arc::clone(&state));
                std::thread::sleep(Duration::from_millis(400));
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
                ui.heading(egui::RichText::new("LGR Login Bot (Rust)").strong().color(egui::Color32::from_rgb(100, 210, 255)));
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
                if ui.checkbox(&mut self.kaibyskip_ui, "⚡ Kaibyskip").changed() {
                    self.state.cfg.lock().unwrap().kaibyskip = self.kaibyskip_ui;
                }
                ui.add_enabled(!is_running, egui::Checkbox::new(&mut self.webshare_ui, "🌐 Webshare Proxy"));
                ui.label("Shard:");
                ui.add_enabled(
                    !is_running,
                    egui::TextEdit::singleline(&mut self.proxy_shard_ui)
                        .desired_width(48.0)
                        .hint_text("1/5"),
                );

                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let ok = self.state.success_count.load(Ordering::Relaxed);
                    let kb = self.state.kaiby_count.load(Ordering::Relaxed);
                    let fl = self.state.fail_count.load(Ordering::Relaxed);
                    let q = self.state.queue_count.load(Ordering::Relaxed);
                    ui.label(egui::RichText::new(format!("✗ Fail: {}", fl)).color(egui::Color32::from_rgb(240, 95, 95)));
                    ui.label(egui::RichText::new(format!("⚠ Kaiby: {}", kb)).color(egui::Color32::from_rgb(245, 190, 65)));
                    ui.label(egui::RichText::new(format!("✓ OK: {}", ok)).color(egui::Color32::from_rgb(80, 220, 120)));
                    ui.label(egui::RichText::new(format!("Queue: {}", q)).color(egui::Color32::LIGHT_GRAY));
                });
            });
            ui.add_space(6.0);
        });

        egui::TopBottomPanel::bottom("log_panel")
            .resizable(true)
            .default_height(210.0)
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

        egui::CentralPanel::default().show(ctx, |ui| {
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
        });
    }
}

fn main() -> eframe::Result<()> {
    let opts = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([980.0, 620.0])
            .with_title("LGR Login Bot (Rust v0.1.0)"),
        ..Default::default()
    };
    eframe::run_native(
        "LGR Login Bot (Rust)",
        opts,
        Box::new(|cc| {
            cc.egui_ctx.set_visuals(egui::Visuals::dark());
            Ok(Box::new(LgrLoginApp::new()))
        }),
    )
}
