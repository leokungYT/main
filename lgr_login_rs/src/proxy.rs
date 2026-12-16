use serde_json::Value;
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::os::windows::process::CommandExt;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::time::Duration;

const CREATE_NO_WINDOW: u32 = 0x08000000;

pub struct ProxyBridgeHandle {
    child: Mutex<Option<Child>>,
    pub ports: HashMap<String, u16>,
    pub control_port: u16,
}

impl ProxyBridgeHandle {
    pub fn find_exe() -> Option<PathBuf> {
        for rel in ["bin/ws_proxy_bridge.exe", "ws_proxy_bridge.exe"] {
            let p = PathBuf::from(rel);
            if p.is_file() {
                return Some(p);
            }
        }
        None
    }

    pub fn start(
        devices: &[String],
        proxy_file: &str,
        shard: &str,
        log_fn: Arc<dyn Fn(String) + Send + Sync>,
    ) -> Result<Arc<Self>, String> {
        let exe = Self::find_exe().ok_or_else(|| "bin/ws_proxy_bridge.exe not found".to_string())?;
        if !PathBuf::from(proxy_file).is_file() {
            return Err(format!("{} not found", proxy_file));
        }
        let mut cmd = Command::new(&exe);
        cmd.args([
            "--proxy-file",
            proxy_file,
            "--devices",
            &devices.join(","),
            "--ports-file",
            ".webshare_ports.json",
            "--trigger-file",
            ".webshare_rotate_trigger",
        ]);
        if !shard.is_empty() {
            cmd.args(["--shard", shard]);
        }
        cmd.creation_flags(CREATE_NO_WINDOW)
            .stdout(Stdio::piped())
            .stderr(Stdio::null());

        let mut child = cmd.spawn().map_err(|e| format!("spawn bridge failed: {}", e))?;
        let stdout = child.stdout.take().ok_or_else(|| "no stdout".to_string())?;
        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        let mut ports = HashMap::new();
        let mut control_port = 0u16;

        let deadline = std::time::Instant::now() + Duration::from_secs(8);
        while std::time::Instant::now() < deadline {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) => break,
                Ok(_) => {
                    let s = line.trim();
                    if let Some(json_s) = s.strip_prefix("WS_BRIDGE_READY ") {
                        if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(json_s) {
                            for (k, v) in map {
                                if let Some(p) = v.as_u64() {
                                    if k == "__control_port__" {
                                        control_port = p as u16;
                                    } else {
                                        ports.insert(k, p as u16);
                                    }
                                }
                            }
                        }
                        break;
                    } else if !s.is_empty() {
                        log_fn(s.to_string());
                    }
                }
                Err(_) => break,
            }
        }

        if ports.is_empty() || control_port == 0 {
            let _ = child.kill();
            return Err("ws_proxy_bridge.exe did not report ready".to_string());
        }

        // Background log pump
        let log_pump = Arc::clone(&log_fn);
        std::thread::spawn(move || {
            let mut l = String::new();
            while reader.read_line(&mut l).unwrap_or(0) > 0 {
                let s = l.trim();
                if !s.is_empty() {
                    log_pump(s.to_string());
                }
                l.clear();
            }
        });

        Ok(Arc::new(Self {
            child: Mutex::new(Some(child)),
            ports,
            control_port,
        }))
    }

    pub fn rotate(&self, reason: &str) {
        if self.control_port == 0 {
            return;
        }
        let encoded: String = reason
            .bytes()
            .map(|b| match b {
                b'a'..=b'z' | b'A'..=b'Z' | b'0'..=b'9' | b'-' | b'_' | b'.' => (b as char).to_string(),
                b' ' => "+".to_string(),
                _ => format!("%{:02X}", b),
            })
            .collect();
        let _ = http_get_local(self.control_port, &format!("/rotate?reason={}", encoded));
    }

    pub fn current_proxies(&self) -> HashMap<String, String> {
        let mut out = HashMap::new();
        if self.control_port == 0 {
            return out;
        }
        if let Some(body) = http_get_local(self.control_port, "/status") {
            if let Ok(Value::Object(map)) = serde_json::from_str::<Value>(&body) {
                for (k, v) in map {
                    if let Some(p) = v.get("proxy").and_then(|x| x.as_str()) {
                        out.insert(k, p.to_string());
                    }
                }
            }
        }
        out
    }

    pub fn stop(&self) {
        if self.control_port != 0 {
            let _ = http_get_local(self.control_port, "/shutdown");
        }
        if let Ok(mut g) = self.child.lock() {
            if let Some(mut c) = g.take() {
                let _ = c.kill();
                let _ = c.wait();
            }
        }
    }
}

fn http_get_local(port: u16, path: &str) -> Option<String> {
    let addr = format!("127.0.0.1:{}", port);
    let mut s = TcpStream::connect_timeout(&addr.parse().ok()?, Duration::from_millis(800)).ok()?;
    let _ = s.set_read_timeout(Some(Duration::from_millis(800)));
    let _ = s.set_write_timeout(Some(Duration::from_millis(800)));
    let req = format!("GET {} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n", path);
    s.write_all(req.as_bytes()).ok()?;
    let mut resp = Vec::new();
    let _ = s.read_to_end(&mut resp);
    let text = String::from_utf8_lossy(&resp);
    text.split_once("\r\n\r\n").map(|x| x.1.to_string())
}
