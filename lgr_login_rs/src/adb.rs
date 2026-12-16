use crate::vision::ScreenFrame;
use std::collections::HashMap;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};

const CREATE_NO_WINDOW: u32 = 0x08000000;
pub const GAME_PKG: &str = "com.linecorp.LGRGS";
pub const GAME_ACTIVITY: &str = "com.linecorp.LGRGS/com.linecorp.common.activity.LineActivity";
pub const REMOTE_PREF_PATH: &str = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml";

#[derive(Clone)]
pub struct AdbClient {
    pub adb_path: String,
    tap_scales: Arc<Mutex<HashMap<String, (f64, f64)>>>,
}

impl AdbClient {
    pub fn find() -> Option<Self> {
        let candidates = [
            "adb.exe",
            "adb",
            r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
            r"C:\Program Files\Netease\MuMu Player 12\shell\adb.exe",
            r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\adb.exe",
            r"C:\Program Files\Netease\MuMuPlayer\nx_main\adb.exe",
            r"D:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
            r"D:\Program Files\Netease\MuMu Player 12\shell\adb.exe",
        ];
        for c in candidates {
            let ok = Command::new(c)
                .arg("version")
                .creation_flags(CREATE_NO_WINDOW)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .map(|s| s.success())
                .unwrap_or(false);
            if ok {
                return Some(Self {
                    adb_path: c.to_string(),
                    tap_scales: Arc::new(Mutex::new(HashMap::new())),
                });
            }
        }
        None
    }

    pub fn run(&self, args: &[&str]) -> Option<Vec<u8>> {
        let out = Command::new(&self.adb_path)
            .args(args)
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .ok()?;
        if out.status.success() {
            Some(out.stdout)
        } else {
            None
        }
    }

    pub fn shell(&self, dev: &str, cmd: &str) -> String {
        Command::new(&self.adb_path)
            .args(["-s", dev, "shell", cmd])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .map(|o| {
                let mut s = String::from_utf8_lossy(&o.stdout).to_string();
                if s.trim().is_empty() {
                    s = String::from_utf8_lossy(&o.stderr).to_string();
                }
                s
            })
            .unwrap_or_default()
    }

    pub fn list_devices(&self) -> Vec<String> {
        let out = self.run(&["devices"]).unwrap_or_default();
        let text = String::from_utf8_lossy(&out);
        let mut devs = Vec::new();
        for ln in text.lines().skip(1) {
            let parts: Vec<&str> = ln.split_whitespace().collect();
            if parts.len() >= 2 && parts[1] == "device" {
                let d = parts[0].to_string();
                if d.starts_with("emulator-") {
                    devs.push(d);
                }
            }
        }
        devs.sort_by_key(|d| {
            d.strip_prefix("emulator-")
                .and_then(|s| s.parse::<u32>().ok())
                .unwrap_or(u32::MAX)
        });
        devs
    }

    pub fn is_online(&self, dev: &str) -> bool {
        let out = Command::new(&self.adb_path)
            .args(["-s", dev, "get-state"])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .ok();
        out.map(|o| String::from_utf8_lossy(&o.stdout).trim() == "device")
            .unwrap_or(false)
    }

    fn record_frame_scale(&self, dev: &str, frame: &ScreenFrame) {
        if frame.orig_width > 0 && frame.orig_height > 0 {
            let sx = frame.orig_width as f64 / 960.0;
            let sy = frame.orig_height as f64 / 540.0;
            if let Ok(mut g) = self.tap_scales.lock() {
                g.insert(dev.to_string(), (sx, sy));
            }
        }
    }

    pub fn dev_xy(&self, dev: &str, x: i32, y: i32) -> (i32, i32) {
        let (sx, sy) = self
            .tap_scales
            .lock()
            .ok()
            .and_then(|g| g.get(dev).copied())
            .unwrap_or((1.0, 1.0));
        ((x as f64 * sx).round() as i32, (y as f64 * sy).round() as i32)
    }

    pub fn capture_screen(&self, dev: &str) -> Option<ScreenFrame> {
        if let Some(raw) = self.run(&["-s", dev, "exec-out", "screencap"]) {
            if raw.len() > 16 {
                let w = u32::from_le_bytes([raw[0], raw[1], raw[2], raw[3]]) as usize;
                let h = u32::from_le_bytes([raw[4], raw[5], raw[6], raw[7]]) as usize;
                if w > 0 && h > 0 && w <= 4096 && h <= 4096 {
                    let body = w * h * 4;
                    let frame_opt = if raw.len() >= 16 + body {
                        ScreenFrame::from_rgba(w, h, &raw[16..16 + body])
                    } else if raw.len() >= 12 + body {
                        ScreenFrame::from_rgba(w, h, &raw[12..12 + body])
                    } else {
                        None
                    };
                    if let Some(frame) = frame_opt {
                        self.record_frame_scale(dev, &frame);
                        return Some(frame);
                    }
                }
            }
            if let Some(frame) = ScreenFrame::from_encoded_bytes(&raw) {
                self.record_frame_scale(dev, &frame);
                return Some(frame);
            }
        }
        // Fallback: PNG via screencap -p
        let png = self.run(&["-s", dev, "exec-out", "screencap", "-p"])?;
        let frame = ScreenFrame::from_encoded_bytes(&png)?;
        self.record_frame_scale(dev, &frame);
        Some(frame)
    }

    pub fn tap(&self, dev: &str, x: i32, y: i32) {
        let (dx, dy) = self.dev_xy(dev, x, y);
        let xs = dx.to_string();
        let ys = dy.to_string();
        let _ = Command::new(&self.adb_path)
            .args(["-s", dev, "shell", "input", "tap", &xs, &ys])
            .creation_flags(CREATE_NO_WINDOW)
            .output();
    }

    pub fn swipe(&self, dev: &str, x1: i32, y1: i32, x2: i32, y2: i32, duration_ms: u32) {
        let (dx1, dy1) = self.dev_xy(dev, x1, y1);
        let (dx2, dy2) = self.dev_xy(dev, x2, y2);
        let s1 = dx1.to_string();
        let s2 = dy1.to_string();
        let s3 = dx2.to_string();
        let s4 = dy2.to_string();
        let sd = duration_ms.to_string();
        let _ = Command::new(&self.adb_path)
            .args(["-s", dev, "shell", "input", "swipe", &s1, &s2, &s3, &s4, &sd])
            .creation_flags(CREATE_NO_WINDOW)
            .output();
    }

    pub fn connect_mumu_ports(&self) {
        for port in (16384..=16512).step_by(32) {
            let addr = format!("127.0.0.1:{}", port);
            let _ = Command::new(&self.adb_path)
                .args(["connect", &addr])
                .creation_flags(CREATE_NO_WINDOW)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
        }
    }

    pub fn keyevent(&self, dev: &str, code: &str) {
        let _ = Command::new(&self.adb_path)
            .args(["-s", dev, "shell", "input", "keyevent", code])
            .creation_flags(CREATE_NO_WINDOW)
            .output();
    }

    pub fn force_stop(&self, dev: &str) {
        let _ = self.shell(dev, &format!("am force-stop {}", GAME_PKG));
    }

    pub fn resolve_game_activity(&self, dev: &str) -> Option<String> {
        let out = self.shell(dev, &format!("cmd package resolve-activity --brief {}", GAME_PKG));
        for ln in out.lines() {
            let s = ln.trim();
            if s.starts_with(&format!("{}/", GAME_PKG)) {
                return Some(s.to_string());
            }
        }
        None
    }

    pub fn start_app(&self, dev: &str) -> bool {
        // 1) Try dynamically resolved activity via am start -S -n
        if let Some(act) = self.resolve_game_activity(dev) {
            let _ = self.shell(dev, &format!("am start -S -n {}", act));
            std::thread::sleep(std::time::Duration::from_millis(2000));
            if self.app_running(dev) {
                return true;
            }
        }
        // 2) Fallback: monkey launcher (works on all Android versions regardless of activity name)
        let _ = self.shell(
            dev,
            &format!("monkey -p {} -c android.intent.category.LAUNCHER 1", GAME_PKG),
        );
        std::thread::sleep(std::time::Duration::from_millis(2500));
        self.app_running(dev)
    }

    pub fn app_running(&self, dev: &str) -> bool {
        !self.shell(dev, &format!("pidof {}", GAME_PKG)).trim().is_empty()
    }

    pub fn clear_shared_prefs(&self, dev: &str) {
        let _ = self.shell(
            dev,
            &format!("su -c 'rm -f {} 2>/dev/null || true'", REMOTE_PREF_PATH),
        );
    }

    pub fn inject_xml(&self, dev: &str, local_path: &Path) -> bool {
        self.force_stop(dev);
        let _ = self.shell(dev, &format!("su -c 'killall -9 {} 2>/dev/null || true'", GAME_PKG));
        std::thread::sleep(std::time::Duration::from_millis(800));

        let tmp_remote = "/data/local/tmp/_lgr_inject.xml";
        let local_s = local_path.to_string_lossy().to_string();
        let push_ok = Command::new(&self.adb_path)
            .args(["-s", dev, "push", &local_s, tmp_remote])
            .creation_flags(CREATE_NO_WINDOW)
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        if !push_ok {
            return false;
        }
        let cmd = format!(
            "su -c 'mkdir -p /data/data/{pkg}/shared_prefs && cp -f {tmp} {dst} && chmod 666 {dst} && rm -f {tmp} && echo INJECT_OK'",
            pkg = GAME_PKG,
            tmp = tmp_remote,
            dst = REMOTE_PREF_PATH
        );
        let out = self.shell(dev, &cmd);
        out.contains("INJECT_OK")
    }

    pub fn pull_xml(&self, dev: &str, dest_local: &PathBuf) -> bool {
        let tmp_remote = "/data/local/tmp/_lgr_pull.xml";
        let prep = self.shell(
            dev,
            &format!(
                "su -c 'cp -f {} {} && chmod 644 {} && echo PULL_READY'",
                REMOTE_PREF_PATH, tmp_remote, tmp_remote
            ),
        );
        if !prep.contains("PULL_READY") {
            return false;
        }
        let dst_s = dest_local.to_string_lossy().to_string();
        let ok = Command::new(&self.adb_path)
            .args(["-s", dev, "pull", tmp_remote, &dst_s])
            .creation_flags(CREATE_NO_WINDOW)
            .status()
            .map(|s| s.success())
            .unwrap_or(false);
        let _ = self.shell(dev, &format!("rm -f {}", tmp_remote));
        ok && dest_local.is_file()
    }

    pub fn setup_webshare_tproxy(&self, dev: &str, local_port: u16) -> String {
        let mut candidates = vec!["10.0.2.2".to_string()];
        let route = self.shell(dev, "ip route");
        for ln in route.lines() {
            if let Some(rest) = ln.strip_prefix("default via ") {
                if let Some(gw) = rest.split_whitespace().next() {
                    if !gw.is_empty() && !candidates.iter().any(|c| c == gw) {
                        candidates.push(gw.to_string());
                    }
                }
            }
        }
        let mut host_ip = "10.0.2.2".to_string();
        let mut use_reverse = false;
        let mut found = false;
        for ip in &candidates {
            let probe = self.shell(
                dev,
                &format!(
                    "(toybox nc -w 2 {0} {1} </dev/null >/dev/null 2>&1 && echo OPEN) || (nc -w 2 {0} {1} </dev/null >/dev/null 2>&1 && echo OPEN) || echo SHUT",
                    ip, local_port
                ),
            );
            if probe.contains("OPEN") {
                host_ip = ip.clone();
                found = true;
                break;
            }
        }
        if !found {
            let _ = self.run(&[
                "-s",
                dev,
                "reverse",
                &format!("tcp:{}", local_port),
                &format!("tcp:{}", local_port),
            ]);
            host_ip = "127.0.0.1".to_string();
            use_reverse = true;
        }
        let endpoint = format!("{}:{}", host_ip, local_port);
        let _ = self.shell(dev, &format!("settings put global http_proxy {}", endpoint));
        let _ = self.shell(dev, &format!("settings put global https_proxy {}", endpoint));

        let (target_act, masq_cmd) = if use_reverse {
            (format!("-j REDIRECT --to-ports {}", local_port), String::new())
        } else {
            (
                format!("-j DNAT --to-destination {}", endpoint),
                format!(
                    "iptables -t nat -C POSTROUTING -p tcp -d {0} --dport {1} -j MASQUERADE 2>/dev/null || iptables -t nat -A POSTROUTING -p tcp -d {0} --dport {1} -j MASQUERADE 2>/dev/null || true; ",
                    host_ip, local_port
                ),
            )
        };
        let script = format!(
            "iptables -t nat -D OUTPUT -p tcp -j LGR_TPROXY 2>/dev/null || true; \
             iptables -t nat -D OUTPUT -j LGR_TPROXY 2>/dev/null || true; \
             iptables -t nat -F LGR_TPROXY 2>/dev/null || true; \
             iptables -t nat -X LGR_TPROXY 2>/dev/null || true; \
             iptables -t nat -N LGR_TPROXY; \
             iptables -t nat -A LGR_TPROXY -d 127.0.0.0/8 -j RETURN; \
             iptables -t nat -A LGR_TPROXY -d 10.0.0.0/8 -j RETURN; \
             iptables -t nat -A LGR_TPROXY -d 172.16.0.0/12 -j RETURN; \
             iptables -t nat -A LGR_TPROXY -d 192.168.0.0/16 -j RETURN; \
             iptables -t nat -A LGR_TPROXY -d 169.254.0.0/16 -j RETURN; \
             iptables -t nat -A LGR_TPROXY -d {host} -j RETURN; \
             iptables -t nat -A LGR_TPROXY -p tcp --dport 443 {act}; \
             iptables -t nat -A LGR_TPROXY -p tcp --dport 80 {act}; \
             iptables -t nat -I OUTPUT 1 -j LGR_TPROXY; \
             {masq}\
             iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null || true; \
             iptables -F LGR_TPROXY_UDP 2>/dev/null || true; \
             iptables -X LGR_TPROXY_UDP 2>/dev/null || true; \
             iptables -N LGR_TPROXY_UDP; \
             iptables -A LGR_TPROXY_UDP -d 127.0.0.0/8 -j RETURN; \
             iptables -A LGR_TPROXY_UDP -d 10.0.0.0/8 -j RETURN; \
             iptables -A LGR_TPROXY_UDP -d 172.16.0.0/12 -j RETURN; \
             iptables -A LGR_TPROXY_UDP -d 192.168.0.0/16 -j RETURN; \
             iptables -A LGR_TPROXY_UDP -p udp --dport 443 -j DROP; \
             iptables -I OUTPUT 1 -j LGR_TPROXY_UDP; \
             echo TPROXY_OK",
            host = host_ip,
            act = target_act,
            masq = masq_cmd
        );
        let out = self.shell(dev, &format!("su -c '{}'", script));
        if out.contains("TPROXY_OK") {
            if use_reverse {
                "adb-reverse".to_string()
            } else {
                format!("DNAT->{}", endpoint)
            }
        } else {
            format!("http_proxy({})", endpoint)
        }
    }

    pub fn clear_webshare_tproxy(&self, dev: &str) {
        let _ = self.shell(
            dev,
            "su -c 'iptables -t nat -D OUTPUT -j LGR_TPROXY 2>/dev/null || true; \
             iptables -t nat -F LGR_TPROXY 2>/dev/null || true; \
             iptables -t nat -X LGR_TPROXY 2>/dev/null || true; \
             iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null || true; \
             iptables -F LGR_TPROXY_UDP 2>/dev/null || true; \
             iptables -X LGR_TPROXY_UDP 2>/dev/null || true'",
        );
        let _ = self.shell(dev, "settings put global http_proxy :0");
        let _ = self.shell(dev, "settings delete global http_proxy");
        let _ = self.shell(dev, "settings delete global https_proxy");
    }
}
