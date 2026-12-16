use serde_json::Value;
use std::fs;
use std::path::PathBuf;

#[derive(Clone, Debug)]
pub struct AppConfig {
    pub kaibyskip: bool,
    pub pos_cache: bool,
    pub pos_cache_margin: i32,
    pub loop_delay_ms: u64,
    pub black_screen_timeout_sec: f64,
    pub alert2_timeout_sec: f64,
    pub event_back_step: u32,
    pub event_back_wait_sec: f64,
    pub event_after_cancel_wait_sec: f64,
    pub use_webshare: bool,
    pub proxy_shard: String,
    pub input_dir: String,
    pub success_dir: String,
    pub failed_dir: String,
    pub kaiby_dir: String,
    pub img_dir: String,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            kaibyskip: true,
            pos_cache: true,
            pos_cache_margin: 12,
            loop_delay_ms: 300,
            black_screen_timeout_sec: 8.0,
            alert2_timeout_sec: 15.0,
            event_back_step: 1,
            event_back_wait_sec: 0.8,
            event_after_cancel_wait_sec: 2.0,
            use_webshare: PathBuf::from("proxy.txt").is_file(),
            proxy_shard: String::new(),
            input_dir: "input-id".to_string(),
            success_dir: "login-success".to_string(),
            failed_dir: "login-failed".to_string(),
            kaiby_dir: "kaiby".to_string(),
            img_dir: "img".to_string(),
        }
    }
}

impl AppConfig {
    pub fn load_from_disk() -> Self {
        let mut cfg = Self::default();
        let text = match fs::read_to_string("configmain.json") {
            Ok(t) => t,
            Err(_) => return cfg,
        };
        let v: Value = match serde_json::from_str(&text) {
            Ok(v) => v,
            Err(_) => return cfg,
        };
        if let Some(x) = v.get("kaibyskip").and_then(|x| x.as_i64()) {
            cfg.kaibyskip = x == 1;
        }
        if let Some(x) = v.get("pos_cache").and_then(|x| x.as_i64()) {
            cfg.pos_cache = x == 1;
        }
        if let Some(x) = v.get("pos_cache_margin").and_then(|x| x.as_i64()) {
            cfg.pos_cache_margin = x.max(4) as i32;
        }
        if let Some(x) = v.get("login_loop_delay").and_then(|x| x.as_f64()) {
            cfg.loop_delay_ms = ((x * 1000.0).round() as u64).clamp(100, 3000);
        } else if let Some(x) = v.get("loop_delay").and_then(|x| x.as_f64()) {
            cfg.loop_delay_ms = ((x * 1000.0).round() as u64).clamp(100, 3000);
        }
        if let Some(x) = v.get("black_screen_timeout").and_then(|x| x.as_f64()) {
            cfg.black_screen_timeout_sec = x.clamp(3.0, 30.0);
        }
        if let Some(x) = v.get("alert2_timeout_sec").and_then(|x| x.as_f64()) {
            cfg.alert2_timeout_sec = x.clamp(5.0, 60.0);
        }
        if let Some(x) = v.get("event_back_step").and_then(|x| x.as_u64()) {
            cfg.event_back_step = (x as u32).clamp(1, 5);
        }
        if let Some(x) = v.get("event_back_wait").and_then(|x| x.as_f64()) {
            cfg.event_back_wait_sec = x.clamp(0.2, 5.0);
        }
        if let Some(x) = v.get("event_after_cancel_wait").and_then(|x| x.as_f64()) {
            cfg.event_after_cancel_wait_sec = x.clamp(0.5, 10.0);
        }
        if let Some(s) = v.get("proxy_shard").and_then(|x| x.as_str()) {
            cfg.proxy_shard = s.trim().to_string();
        }
        cfg
    }
}
