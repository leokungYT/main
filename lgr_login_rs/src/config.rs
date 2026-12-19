use serde_json::{Map, Value};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

#[derive(Clone, Debug)]
pub struct HeroEntry {
    pub stem: String,
    pub name: String,
    pub enabled: bool,
}

#[derive(Clone, Debug)]
pub struct HeroLowEntry {
    pub img: String,
    pub name: String,
    pub enabled: bool,
}

#[derive(Clone, Debug)]
pub struct AppConfig {
    // Core & Login
    pub kaibyskip: bool,
    pub kaibycheck: bool,
    pub pos_cache: bool,
    pub pos_cache_margin: i32,
    pub loop_delay_ms: u64,
    pub black_screen_timeout_sec: f64,
    pub alert2_timeout_sec: f64,
    pub event_back_step: u32,
    pub event_back_wait_sec: f64,
    pub event_after_cancel_wait_sec: f64,

    // Network / Proxy
    pub use_webshare: bool,
    pub proxy_shard: String,

    // Post-Login Tasks (full login.py parity)
    pub seven_day: bool,
    pub box_first_round: bool,
    pub box_second_round: bool,
    pub shopgacha: bool,
    pub swap_shop: bool,
    pub swap_shopevent: bool,
    pub swap_slot: bool,
    pub all_in: bool,
    pub max_gacha: u32,
    pub channels_img: bool,
    pub channel: String,
    pub channels: HashMap<String, (i32, i32)>,
    pub auto_trade_enabled: bool,
    pub misson: bool,
    pub all_tiket: bool,
    pub login_kaiby: bool,
    pub play30: bool,
    pub play100: bool,
    pub play150: bool,
    pub auto_cap: bool,
    pub auto_cap_scroll_rounds: u32,
    pub find_ranger: bool,
    pub check_gear: bool,

    // Hero matching
    pub hero_low_enabled: bool,
    pub hero_low_search: bool,
    pub hero_low: Vec<HeroLowEntry>,
    pub hero_mapping: Vec<HeroEntry>,

    // Directories
    pub input_dir: String,
    pub success_dir: String,
    pub backup_id_dir: String,
    pub random_fail_dir: String,
    pub failed_dir: String,
    pub kaiby_dir: String,
    pub no_kaiby_dir: String,
    pub img_dir: String,
}

impl Default for AppConfig {
    fn default() -> Self {
        let mut channels = HashMap::new();
        channels.insert("ch1".into(), (852, 175));
        channels.insert("ch2".into(), (852, 260));
        channels.insert("ch3".into(), (852, 345));
        channels.insert("ch4".into(), (852, 430));
        channels.insert("ch5".into(), (852, 480));

        Self {
            kaibyskip: true,
            kaibycheck: false,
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
            seven_day: false,
            box_first_round: true,
            box_second_round: false,
            shopgacha: true,
            swap_shop: true,
            swap_shopevent: false,
            swap_slot: false,
            all_in: false,
            max_gacha: 0,
            channels_img: true,
            channel: "ch1".to_string(),
            channels,
            auto_trade_enabled: false,
            misson: false,
            all_tiket: false,
            login_kaiby: false,
            play30: false,
            play100: false,
            play150: false,
            auto_cap: false,
            auto_cap_scroll_rounds: 40,
            find_ranger: false,
            check_gear: false,
            hero_low_enabled: true,
            hero_low_search: true,
            hero_low: Vec::new(),
            hero_mapping: Vec::new(),
            input_dir: "input-id".to_string(),
            success_dir: "login-success".to_string(),
            backup_id_dir: "backup-id".to_string(),
            random_fail_dir: "random-fail".to_string(),
            failed_dir: "login-failed".to_string(),
            kaiby_dir: "kaiby".to_string(),
            no_kaiby_dir: "no-kaiby".to_string(),
            img_dir: "img".to_string(),
        }
    }
}

fn as_bool(v: &Value, key: &str, default: bool) -> bool {
    match v.get(key) {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_i64().unwrap_or(0) != 0,
        _ => default,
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

        cfg.kaibyskip = as_bool(&v, "kaibyskip", cfg.kaibyskip);
        cfg.kaibycheck = as_bool(&v, "kaibycheck", cfg.kaibycheck);
        cfg.pos_cache = as_bool(&v, "pos_cache", cfg.pos_cache);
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

        // Tasks
        cfg.seven_day = as_bool(&v, "7day", cfg.seven_day);
        if let Some(bs) = v.get("box_settings") {
            cfg.box_first_round = as_bool(bs, "first_round", cfg.box_first_round);
            cfg.box_second_round = as_bool(bs, "second_round", cfg.box_second_round);
        }
        cfg.shopgacha = as_bool(&v, "shopgacha", cfg.shopgacha);
        cfg.swap_shop = as_bool(&v, "swap_shop", cfg.swap_shop);
        cfg.swap_shopevent = as_bool(&v, "swap_shopevent", cfg.swap_shopevent);
        cfg.swap_slot = as_bool(&v, "swap_slot", cfg.swap_slot);
        cfg.all_in = as_bool(&v, "all-in", cfg.all_in);
        if let Some(x) = v.get("max-gacha").and_then(|x| x.as_u64()) {
            cfg.max_gacha = x as u32;
        }
        cfg.channels_img = as_bool(&v, "channels_img", cfg.channels_img);
        if let Some(s) = v.get("channel").and_then(|x| x.as_str()) {
            cfg.channel = s.to_string();
        }
        if let Some(Value::Object(chmap)) = v.get("channels") {
            for (k, val) in chmap {
                if let Some(arr) = val.as_array() {
                    if arr.len() == 2 {
                        if let (Some(x), Some(y)) = (arr[0].as_i64(), arr[1].as_i64()) {
                            cfg.channels.insert(k.clone(), (x as i32, y as i32));
                        }
                    }
                }
            }
        }
        if let Some(at) = v.get("auto_trade") {
            cfg.auto_trade_enabled = as_bool(at, "enabled", false);
        }
        cfg.misson = as_bool(&v, "misson", cfg.misson);
        cfg.all_tiket = as_bool(&v, "all-tiket", cfg.all_tiket);
        cfg.login_kaiby = as_bool(&v, "login-kaiby", cfg.login_kaiby);
        cfg.play30 = as_bool(&v, "play30", cfg.play30);
        cfg.play100 = as_bool(&v, "play100", cfg.play100);
        cfg.play150 = as_bool(&v, "play150", cfg.play150);
        cfg.auto_cap = as_bool(&v, "auto_cap", cfg.auto_cap);
        if let Some(x) = v.get("auto_cap_scroll_rounds").and_then(|x| x.as_u64()) {
            cfg.auto_cap_scroll_rounds = (x as u32).clamp(1, 200);
        }
        cfg.find_ranger = as_bool(&v, "find_ranger", cfg.find_ranger);
        cfg.check_gear = as_bool(&v, "check-gear", cfg.check_gear);

        // Hero_low
        if let Some(Value::Object(hl)) = v.get("Hero_low") {
            cfg.hero_low_enabled = as_bool(v.get("Hero_low").unwrap(), "enabled", true);
            cfg.hero_low_search = as_bool(v.get("Hero_low").unwrap(), "search", true);
            let mut keys: Vec<&String> = hl
                .keys()
                .filter(|k| k.as_str() != "enabled" && k.as_str() != "search")
                .collect();
            keys.sort();
            for k in keys {
                if let Some(Value::Object(item)) = hl.get(k) {
                    let img = item.get("img").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    let name = item.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    let enabled = as_bool(hl.get(k).unwrap(), "enabled", true);
                    if !img.is_empty() && !name.is_empty() && enabled {
                        cfg.hero_low.push(HeroLowEntry { img, name, enabled });
                    }
                }
            }
        }

        // HERO_MAPPING (ensure gachahero1..6 always exist + sync gachahero5_name / gachahero6_name)
        if let Some(Value::Object(hm)) = v.get("HERO_MAPPING") {
            let mut keys: Vec<&String> = hm.keys().collect();
            keys.sort();
            for k in keys {
                match hm.get(k) {
                    Some(Value::Object(item)) => {
                        let name = item.get("name").and_then(|x| x.as_str()).unwrap_or(k).to_string();
                        let enabled = as_bool(hm.get(k).unwrap(), "enabled", true);
                        cfg.hero_mapping.push(HeroEntry {
                            stem: k.clone(),
                            name,
                            enabled,
                        });
                    }
                    Some(Value::String(s)) => {
                        cfg.hero_mapping.push(HeroEntry {
                            stem: k.clone(),
                            name: s.clone(),
                            enabled: true,
                        });
                    }
                    _ => {}
                }
            }
        }
        for idx in 1..=8 {
            let hk = format!("gachahero{}", idx);
            let top_key = format!("{}_name", hk);
            let top_nm = v.get(&top_key).and_then(|x| x.as_str()).map(|s| s.trim().to_string()).unwrap_or_default();
            if let Some(existing) = cfg.hero_mapping.iter_mut().find(|e| e.stem == hk) {
                if !top_nm.is_empty() && (existing.name == hk || existing.name == format!("{}+", hk)) {
                    existing.name = top_nm;
                }
            } else {
                let def_nm = if !top_nm.is_empty() { top_nm } else { format!("{}+", hk) };
                cfg.hero_mapping.push(HeroEntry {
                    stem: hk,
                    name: def_nm,
                    enabled: true,
                });
            }
        }
        cfg.hero_mapping.sort_by(|a, b| a.stem.cmp(&b.stem));

        cfg
    }

    pub fn save_to_disk(&self) -> Result<(), String> {
        let mut root: Map<String, Value> = fs::read_to_string("configmain.json")
            .ok()
            .and_then(|t| serde_json::from_str::<Value>(&t).ok())
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();

        let b = |x: bool| Value::from(if x { 1 } else { 0 });
        root.insert("kaibyskip".into(), b(self.kaibyskip));
        root.insert("kaibycheck".into(), b(self.kaibycheck));
        root.insert("pos_cache".into(), b(self.pos_cache));
        root.insert("7day".into(), b(self.seven_day));
        root.insert("shopgacha".into(), b(self.shopgacha));
        root.insert("swap_shop".into(), b(self.swap_shop));
        root.insert("swap_shopevent".into(), b(self.swap_shopevent));
        root.insert("swap_slot".into(), b(self.swap_slot));
        root.insert("all-in".into(), b(self.all_in));
        root.insert("max-gacha".into(), Value::from(self.max_gacha));
        root.insert("channels_img".into(), b(self.channels_img));
        root.insert("channel".into(), Value::from(self.channel.clone()));
        root.insert("misson".into(), b(self.misson));
        root.insert("all-tiket".into(), b(self.all_tiket));
        root.insert("login-kaiby".into(), b(self.login_kaiby));
        root.insert("play30".into(), b(self.play30));
        root.insert("play100".into(), b(self.play100));
        root.insert("play150".into(), b(self.play150));
        root.insert("auto_cap".into(), b(self.auto_cap));
        root.insert("find_ranger".into(), b(self.find_ranger));
        root.insert("check-gear".into(), b(self.check_gear));
        if !self.proxy_shard.is_empty() {
            root.insert("proxy_shard".into(), Value::from(self.proxy_shard.clone()));
        }

        let mut box_map = root
            .get("box_settings")
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();
        box_map.insert("first_round".into(), b(self.box_first_round));
        box_map.insert("second_round".into(), b(self.box_second_round));
        root.insert("box_settings".into(), Value::Object(box_map));

        let mut at_map = root
            .get("auto_trade")
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();
        at_map.insert("enabled".into(), b(self.auto_trade_enabled));
        root.insert("auto_trade".into(), Value::Object(at_map));

        let mut hm_map = root
            .get("HERO_MAPPING")
            .and_then(|v| v.as_object().cloned())
            .unwrap_or_default();
        for h in &self.hero_mapping {
            let mut obj = Map::new();
            obj.insert("name".into(), Value::from(h.name.clone()));
            obj.insert("enabled".into(), Value::from(if h.enabled { 1 } else { 0 }));
            hm_map.insert(h.stem.clone(), Value::Object(obj));
            if matches!(h.stem.as_str(), "gachahero5" | "gachahero6" | "gachahero7" | "gachahero8") {
                root.insert(format!("{}_name", h.stem), Value::from(h.name.clone()));
            }
        }
        root.insert("HERO_MAPPING".into(), Value::Object(hm_map));

        let out = serde_json::to_string_pretty(&Value::Object(root)).map_err(|e| e.to_string())?;
        fs::write("configmain.json", out).map_err(|e| e.to_string())
    }
}
