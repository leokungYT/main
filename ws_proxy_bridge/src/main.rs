use base64::Engine as _;
use rand::seq::SliceRandom;
use rand::{thread_rng, Rng};
use serde_json::{Map, Value};
use std::collections::{HashMap, HashSet};
use std::env;
use std::fs;
use std::io::{self, Write};
use std::net::{IpAddr, SocketAddr, ToSocketAddrs};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::watch;
use tokio::time::timeout;

const BRIDGE_VERSION: u32 = 8;

const JUNK_HOST_SUFFIXES: &[&str] = &[
    "mumu.163.com",
    "netease.com",
    "163.com",
    "easebar.com",
    "nie.netease.com",
    "appsflyer.com",
    "appsflyersdk.com",
    "adjust.com",
    "crashlytics.com",
    "doubleclick.net",
    "googlesyndication.com",
    "googleadservices.com",
    "app-measurement.com",
    "firebaselogging-pa.googleapis.com",
    "firebaseinstallations.googleapis.com",
    "firebaseremoteconfig.googleapis.com",
    "mtalk.google.com",
    "unityads.unity3d.com",
    "vungle.com",
    "applovin.com",
    "ironsrc.com",
    "admob.com",
    "mopub.com",
    "scorecardresearch.com",
];

const CRITICAL_GAME_HOST_SUFFIXES: &[&str] = &[
    "line-apps.com",
    "line.me",
    "line-scdn.net",
    "linecorp.com",
    "naver.jp",
    "naver.com",
    "connectivitycheck.gstatic.com",
    "connectivitycheck.android.com",
    "clients3.google.com",
];

#[derive(Clone, Debug)]
struct ProxyEntry {
    host: String,
    port: u16,
    auth_header: String,
    raw: String,
}

fn is_junk_host(host: &str) -> bool {
    let h = host.trim().trim_end_matches('.').to_ascii_lowercase();
    if h.is_empty() {
        return false;
    }
    JUNK_HOST_SUFFIXES
        .iter()
        .any(|s| h == *s || (h.len() > s.len() && h.ends_with(s) && h.as_bytes()[h.len() - s.len() - 1] == b'.'))
}

fn is_critical_game_host(host: &str) -> bool {
    let h = host.trim().trim_end_matches('.').to_ascii_lowercase();
    if h.is_empty() {
        return false;
    }
    CRITICAL_GAME_HOST_SUFFIXES
        .iter()
        .any(|s| h == *s || (h.len() > s.len() && h.ends_with(s) && h.as_bytes()[h.len() - s.len() - 1] == b'.'))
}

fn fnv1a_32(data: &[u8]) -> u32 {
    let mut h: u32 = 0x811c9dc5;
    for &b in data {
        h ^= b as u32;
        h = h.wrapping_mul(0x01000193);
    }
    h
}

fn load_proxy_pool(path: &PathBuf) -> Vec<ProxyEntry> {
    let content = match fs::read_to_string(path) {
        Ok(c) => c,
        Err(_) => return Vec::new(),
    };
    let mut seen = HashSet::new();
    let mut pool = Vec::new();
    let b64 = base64::engine::general_purpose::STANDARD;

    let mut raw_users: Vec<String> = Vec::new();

    for raw_line in content.lines() {
        let ln = raw_line.trim();
        if ln.is_empty() || ln.starts_with('#') || ln.starts_with(';') {
            continue;
        }
        if !seen.insert(ln.to_string()) {
            continue;
        }
        let mut host = String::new();
        let mut port: u16 = 0;
        let mut user = String::new();
        let mut pass = String::new();

        let body = if let Some(idx) = ln.find("://") {
            &ln[idx + 3..]
        } else {
            ln
        };
        let body = body.split('/').next().unwrap_or(body);

        if let Some((auth_part, addr_part)) = body.rsplit_once('@') {
            if let Some((u, p)) = auth_part.split_once(':') {
                user = u.to_string();
                pass = p.to_string();
            } else {
                user = auth_part.to_string();
            }
            if let Some((h, p_s)) = addr_part.rsplit_once(':') {
                if let Ok(p) = p_s.parse::<u16>() {
                    host = h.trim_matches(&['[', ']'][..]).to_string();
                    port = p;
                }
            }
        } else {
            let parts: Vec<&str> = body.split(':').collect();
            if parts.len() == 4 {
                if let Ok(p) = parts[1].parse::<u16>() {
                    host = parts[0].to_string();
                    port = p;
                    user = parts[2].to_string();
                    pass = parts[3].to_string();
                }
            } else if parts.len() == 2 {
                if let Ok(p) = parts[1].parse::<u16>() {
                    host = parts[0].to_string();
                    port = p;
                }
            }
        }

        if !host.is_empty() && port > 0 {
            let orig_host = host.clone();
            if orig_host.to_ascii_lowercase().ends_with(".sslip.io") {
                let stem = &orig_host[..orig_host.len() - 9];
                if let Some(ip_dash) = stem.rsplit('.').next() {
                    let octs: Vec<&str> = ip_dash.split('-').collect();
                    if octs.len() == 4 && octs.iter().all(|o| o.parse::<u8>().is_ok()) {
                        host = octs.join(".");
                    }
                }
            }
            let auth_header = if !user.is_empty() || !pass.is_empty() {
                let tok = b64.encode(format!("{}:{}", user, pass).as_bytes());
                format!("Proxy-Authorization: Basic {}\r\n", tok)
            } else {
                String::new()
            };
            let raw = format!("{}:{}", orig_host, port);
            raw_users.push(user);
            pool.push(ProxyEntry {
                host,
                port,
                auth_header,
                raw,
            });
        }
    }
    let mut raw_counts: HashMap<String, usize> = HashMap::new();
    for entry in &pool {
        *raw_counts.entry(entry.raw.clone()).or_insert(0) += 1;
    }
    for (entry, user) in pool.iter_mut().zip(raw_users.into_iter()) {
        if raw_counts.get(&entry.raw).copied().unwrap_or(0) > 1 && !user.is_empty() {
            entry.raw = format!("{}@{}", user, entry.raw);
        }
    }
    pool
}

struct SharedState {
    bad_proxies: Mutex<HashMap<String, Instant>>,
    dead_targets: Mutex<HashMap<(String, u16), Instant>>,
    in_use: Mutex<HashMap<String, String>>,
    print_lock: Mutex<()>,
    total_pool: AtomicUsize,
}

impl SharedState {
    fn new(total_pool: usize) -> Self {
        Self {
            bad_proxies: Mutex::new(HashMap::new()),
            dead_targets: Mutex::new(HashMap::new()),
            in_use: Mutex::new(HashMap::new()),
            print_lock: Mutex::new(()),
            total_pool: AtomicUsize::new(total_pool),
        }
    }

    #[inline]
    fn low_water_spare(tot: usize, in_use_n: usize) -> usize {
        let non_active = tot.saturating_sub(in_use_n);
        if non_active <= 1 {
            0
        } else {
            (non_active / 10).clamp(1, 5)
        }
    }

    fn prune_and_auto_reset(&self) -> (usize, usize, usize) {
        let now = Instant::now();
        let in_use_keys: HashSet<String> = self
            .in_use
            .lock()
            .map(|u| u.keys().cloned().collect())
            .unwrap_or_default();
        let in_use_n = in_use_keys.len();
        let tot = self.total_pool.load(Ordering::Relaxed);
        let low_water = Self::low_water_spare(tot, in_use_n);
        let mut cleared = 0usize;
        let mut bad_n = 0usize;
        if let Ok(mut g) = self.bad_proxies.lock() {
            g.retain(|k, &mut exp| exp > now && !in_use_keys.contains(k));
            let spare = tot.saturating_sub(in_use_n + g.len());
            if !g.is_empty() && tot > in_use_n && spare <= low_water {
                cleared = g.len();
                g.clear();
            }
            bad_n = g.len();
        }
        if cleared > 0 {
            self.log_line(&format!(
                "[WEBSHARE-RS] [POOL-RESET] Proxy สำรองใกล้หมด (<= {}) -> ดึง Proxy ที่พักทั้งหมด ({} IP) กลับมาเวียนใช้ใหม่ทันที!",
                low_water, cleared
            ));
        }
        (in_use_n, bad_n, cleared)
    }

    fn clear_all_bad(&self, reason: &str) -> usize {
        let mut cleared = 0usize;
        if let Ok(mut g) = self.bad_proxies.lock() {
            cleared = g.len();
            g.clear();
        }
        if cleared > 0 {
            self.log_line(&format!(
                "[WEBSHARE-RS] [POOL-RESET] ย้าย Proxy ที่พักทั้งหมด ({} IP) กลับมาใช้ใหม่ ({})",
                cleared, reason
            ));
        }
        cleared
    }

    fn mark_bad(&self, raw: &str, ttl: Duration) {
        if ttl.is_zero() {
            return;
        }
        let now = Instant::now();
        let in_use_keys: HashSet<String> = self
            .in_use
            .lock()
            .map(|u| u.keys().cloned().collect())
            .unwrap_or_default();
        let in_use_n = in_use_keys.len();
        let tot = self.total_pool.load(Ordering::Relaxed);
        let low_water = Self::low_water_spare(tot, in_use_n);
        let mut cleared = 0usize;
        if let Ok(mut g) = self.bad_proxies.lock() {
            g.retain(|k, &mut exp| exp > now && !in_use_keys.contains(k));
            if !in_use_keys.contains(raw) {
                g.insert(raw.to_string(), now + ttl);
            }
            let spare = tot.saturating_sub(in_use_n + g.len());
            if !g.is_empty() && tot > in_use_n && spare <= low_water {
                cleared = g.len();
                g.clear();
            }
        }
        if cleared > 0 {
            self.log_line(&format!(
                "[WEBSHARE-RS] [POOL-RESET] Proxy สำรองใกล้หมด (<= {}) -> ดึง Proxy ที่พักทั้งหมด ({} IP) กลับมาเวียนใช้ใหม่ทันที!",
                low_water, cleared
            ));
        }
    }

    fn is_bad(&self, raw: &str, now: Instant) -> bool {
        if let Ok(g) = self.bad_proxies.lock() {
            if let Some(&exp) = g.get(raw) {
                return exp > now;
            }
        }
        false
    }

    fn is_target_dead(&self, host: &str, port: u16) -> bool {
        if let Ok(g) = self.dead_targets.lock() {
            if let Some(&exp) = g.get(&(host.to_string(), port)) {
                return exp > Instant::now();
            }
        }
        false
    }

    fn mark_target_dead(&self, host: &str, port: u16, ttl: Duration) {
        if let Ok(mut g) = self.dead_targets.lock() {
            g.insert((host.to_string(), port), Instant::now() + ttl);
        }
    }

    fn log_line(&self, line: &str) {
        if let Ok(_g) = self.print_lock.lock() {
            let mut out = io::stdout().lock();
            let _ = out.write_all(line.as_bytes());
            let _ = out.write_all(b"\n");
            let _ = out.flush();
        }
    }
}

struct PoolCursor {
    pool: Vec<ProxyEntry>,
    cursor: usize,
}

struct DeviceBridge {
    device_id: String,
    local_port: u16,
    shared: Arc<SharedState>,
    pool_cursor: Arc<Mutex<PoolCursor>>,
    current: Mutex<ProxyEntry>,
    last_rotate: Mutex<Option<Instant>>,
    drop_tx: watch::Sender<u64>,
    drop_gen: AtomicU64,
    active_conns: AtomicUsize,
}

impl DeviceBridge {
    fn new(
        device_id: String,
        local_port: u16,
        shared: Arc<SharedState>,
        pool_cursor: Arc<Mutex<PoolCursor>>,
    ) -> Arc<Self> {
        let initial = Self::pick_next_inner(&device_id, &shared, &pool_cursor, None);
        let (drop_tx, _) = watch::channel(0u64);
        Arc::new(Self {
            device_id,
            local_port,
            shared,
            pool_cursor,
            current: Mutex::new(initial),
            last_rotate: Mutex::new(None),
            drop_tx,
            drop_gen: AtomicU64::new(0),
            active_conns: AtomicUsize::new(0),
        })
    }

    fn claim_in_use(device_id: &str, shared: &SharedState, new_raw: &str, _old_raw: Option<&str>) {
        if let Ok(mut g) = shared.in_use.lock() {
            g.retain(|_, owner| owner != device_id);
            g.insert(new_raw.to_string(), device_id.to_string());
        }
        if let Ok(mut bad) = shared.bad_proxies.lock() {
            bad.remove(new_raw);
        }
    }

    fn pick_next_inner(
        device_id: &str,
        shared: &SharedState,
        pool_cursor: &Mutex<PoolCursor>,
        exclude_raw: Option<&str>,
    ) -> ProxyEntry {
        let mut pc = pool_cursor.lock().unwrap();
        let n = pc.pool.len();
        let (_, _, auto_cleared) = shared.prune_and_auto_reset();
        if auto_cleared > 0 {
            pc.pool.shuffle(&mut thread_rng());
            pc.cursor = 0;
        }
        let now = Instant::now();
        let mut fallback_free: Option<ProxyEntry> = None;
        let mut fallback_any: Option<ProxyEntry> = None;
        // True random start offset every pick so devices pick randomly across the full pool
        // (while still strictly enforcing in_use lock = zero collisions between devices)
        let start_idx = if n > 1 { thread_rng().gen_range(0..n) } else { 0 };

        for step in 0..n {
            let idx = (start_idx + step) % n;
            let cand = pc.pool[idx].clone();
            if let Some(ex) = exclude_raw {
                if n > 1 && cand.raw == ex {
                    continue;
                }
            }
            if fallback_any.is_none() {
                fallback_any = Some(cand.clone());
            }
            let owned_by_other = shared
                .in_use
                .lock()
                .ok()
                .and_then(|g| g.get(&cand.raw).cloned())
                .map(|owner| owner != device_id)
                .unwrap_or(false);
            if owned_by_other {
                continue;
            }
            if fallback_free.is_none() {
                fallback_free = Some(cand.clone());
            }
            if !shared.is_bad(&cand.raw, now) {
                pc.cursor = (idx + 1) % n;
                Self::claim_in_use(device_id, shared, &cand.raw, exclude_raw);
                return cand;
            }
        }
        shared.clear_all_bad(&format!("pick-exhausted {}", device_id));
        pc.pool.shuffle(&mut thread_rng());
        pc.cursor = 0;
        let start2 = if n > 1 { thread_rng().gen_range(0..n) } else { 0 };
        for step in 0..n {
            let idx = (start2 + step) % n;
            let cand = pc.pool[idx].clone();
            if let Some(ex) = exclude_raw {
                if n > 1 && cand.raw == ex {
                    continue;
                }
            }
            let owned_by_other = shared
                .in_use
                .lock()
                .ok()
                .and_then(|g| g.get(&cand.raw).cloned())
                .map(|owner| owner != device_id)
                .unwrap_or(false);
            if !owned_by_other {
                pc.cursor = (idx + 1) % n;
                Self::claim_in_use(device_id, shared, &cand.raw, exclude_raw);
                return cand;
            }
        }
        let chosen = fallback_free
            .or(fallback_any)
            .unwrap_or_else(|| pc.pool[0].clone());
        Self::claim_in_use(device_id, shared, &chosen.raw, exclude_raw);
        chosen
    }

    fn current_proxy(&self) -> ProxyEntry {
        self.current.lock().unwrap().clone()
    }

    fn rotate(
        &self,
        reason: &str,
        cooldown: Duration,
        expected_raw: Option<&str>,
        mark_bad_ttl: Duration,
        drop_active: bool,
    ) -> Option<String> {
        let now = Instant::now();
        let new_raw = {
            let mut cur = self.current.lock().unwrap();
            let old_raw = cur.raw.clone();
            if let Some(exp) = expected_raw {
                if old_raw != exp {
                    return Some(old_raw);
                }
            }
            let mut lr = self.last_rotate.lock().unwrap();
            if !cooldown.is_zero() {
                if let Some(prev) = *lr {
                    if now.duration_since(prev) < cooldown {
                        return None;
                    }
                }
            }
            *lr = Some(now);
            let next = Self::pick_next_inner(&self.device_id, &self.shared, &self.pool_cursor, Some(&old_raw));
            let lbl = next.raw.clone();
            *cur = next;
            if !mark_bad_ttl.is_zero() {
                self.shared.mark_bad(&old_raw, mark_bad_ttl);
            }
            lbl
        };
        if drop_active {
            let next_gen = self.drop_gen.fetch_add(1, Ordering::SeqCst) + 1;
            let _ = self.drop_tx.send(next_gen);
        }
        let msg = if reason.is_empty() {
            format!("[WEBSHARE-RS] [{}] สลับ Proxy -> {}", self.device_id, new_raw)
        } else {
            format!("[WEBSHARE-RS] [{}] สลับ Proxy -> {} ({})", self.device_id, new_raw, reason)
        };
        self.shared.log_line(&msg);
        Some(new_raw)
    }

    async fn warmup_probe(&self) -> bool {
        let t0 = Instant::now();
        for attempt in 0..5 {
            let proxy_cfg = self.current_proxy();
            let addr = format!("{}:{}", proxy_cfg.host, proxy_cfg.port);
            let mut up = match timeout(Duration::from_secs(5), TcpStream::connect(&addr)).await {
                Ok(Ok(s)) => s,
                _ => {
                    if attempt < 4 {
                        self.rotate(
                            "boot-warmup-tcp",
                            Duration::ZERO,
                            Some(&proxy_cfg.raw),
                            Duration::from_secs(75),
                            false,
                        );
                    }
                    continue;
                }
            };
            let _ = up.set_nodelay(true);
            let req = format!(
                "CONNECT rangers-api.line-apps.com:443 HTTP/1.1\r\nHost: rangers-api.line-apps.com:443\r\n{}Proxy-Connection: keep-alive\r\n\r\n",
                proxy_cfg.auth_header
            );
            let res = timeout(Duration::from_secs(6), async {
                up.write_all(req.as_bytes()).await?;
                let mut resp = Vec::with_capacity(256);
                let mut buf = [0u8; 1024];
                while resp.len() < 8192 {
                    let n = up.read(&mut buf).await?;
                    if n == 0 {
                        break;
                    }
                    resp.extend_from_slice(&buf[..n]);
                    if resp.windows(4).any(|w| w == b"\r\n\r\n") {
                        break;
                    }
                }
                Ok::<Vec<u8>, io::Error>(resp)
            })
            .await;
            if let Ok(Ok(resp)) = res {
                let first_end = resp.windows(2).position(|w| w == b"\r\n").unwrap_or(resp.len());
                let status_ln = String::from_utf8_lossy(&resp[..first_end]);
                if status_ln.contains(" 200 ") {
                    let ms = t0.elapsed().as_millis();
                    self.shared.log_line(&format!(
                        "[WEBSHARE-RS] [{}] ✓ Boot Warmup OK -> {} ({}ms)",
                        self.device_id, proxy_cfg.raw, ms
                    ));
                    return true;
                }
            }
            if attempt < 4 {
                self.rotate(
                    "boot-warmup-fail",
                    Duration::ZERO,
                    Some(&proxy_cfg.raw),
                    Duration::from_secs(75),
                    false,
                );
            }
        }
        false
    }

    async fn try_connect_alt_port(proxy_host: &str, alt_port: u16, req: &str) -> Option<TcpStream> {
        let alt_addr = format!("{}:{}", proxy_host, alt_port);
        let mut up = match timeout(Duration::from_millis(3000), TcpStream::connect(&alt_addr)).await {
            Ok(Ok(s)) => s,
            _ => return None,
        };
        let _ = up.set_nodelay(true);
        let res = timeout(Duration::from_millis(4500), async {
            up.write_all(req.as_bytes()).await?;
            let mut resp2 = Vec::with_capacity(512);
            let mut buf2 = [0u8; 2048];
            while resp2.len() < 16384 {
                let n = up.read(&mut buf2).await?;
                if n == 0 {
                    break;
                }
                resp2.extend_from_slice(&buf2[..n]);
                if resp2.windows(4).any(|w| w == b"\r\n\r\n") {
                    break;
                }
            }
            Ok::<Vec<u8>, io::Error>(resp2)
        })
        .await;
        if let Ok(Ok(resp2)) = res {
            let fe2 = resp2.windows(2).position(|w| w == b"\r\n").unwrap_or(resp2.len());
            if String::from_utf8_lossy(&resp2[..fe2]).contains(" 200 ") {
                return Some(up);
            }
        }
        None
    }

    async fn open_upstream_connect(&self, host: &str, port: u16) -> io::Result<TcpStream> {
        if is_junk_host(host) || !matches!(port, 80 | 443 | 8080 | 8443) {
            return Err(io::Error::new(io::ErrorKind::PermissionDenied, "junk or non-web port"));
        }
        let critical_host = is_critical_game_host(host);
        if !critical_host && self.shared.is_target_dead(host, port) {
            return Err(io::Error::new(io::ErrorKind::HostUnreachable, "target recently dead"));
        }

        let mut last_err: Option<io::Error> = None;
        let mut target_fail_proxies: HashSet<String> = HashSet::new();
        let max_attempts = if critical_host { 5 } else { 4 };

        for attempt in 0..max_attempts {
            let proxy_cfg = self.current_proxy();
            let addr = format!("{}:{}", proxy_cfg.host, proxy_cfg.port);

            // Phase 1: TCP connect to Webshare proxy itself (3.0s fail-fast timeout + auto port fallback 9999/80 -> 3128)
            let is_ws_bb = proxy_cfg.raw.contains(".sslip.io:") || proxy_cfg.host.eq_ignore_ascii_case("p.webshare.io");
            let mut active_port = proxy_cfg.port;
            let mut up = match timeout(Duration::from_millis(3000), TcpStream::connect(&addr)).await {
                Ok(Ok(s)) => s,
                first_err => {
                    let mut fallback_stream: Option<TcpStream> = None;
                    if is_ws_bb && proxy_cfg.port != 3128 {
                        for &alt_port in &[3128u16, 80u16] {
                            if alt_port == proxy_cfg.port {
                                continue;
                            }
                            let alt_addr = format!("{}:{}", proxy_cfg.host, alt_port);
                            if let Ok(Ok(s)) = timeout(Duration::from_millis(2500), TcpStream::connect(&alt_addr)).await {
                                active_port = alt_port;
                                fallback_stream = Some(s);
                                break;
                            }
                        }
                    }
                    if let Some(s) = fallback_stream {
                        s
                    } else {
                        match first_err {
                            Ok(Err(e)) => {
                                let kind_name = format!("{:?}", e.kind());
                                last_err = Some(e);
                                if attempt + 1 < max_attempts {
                                    self.rotate(
                                        &format!("proxy-err:{}", kind_name),
                                        Duration::ZERO,
                                        Some(&proxy_cfg.raw),
                                        Duration::from_secs(75),
                                        false,
                                    );
                                }
                                continue;
                            }
                            Err(_) => {
                                last_err = Some(io::Error::new(io::ErrorKind::TimedOut, "proxy tcp timeout"));
                                if attempt + 1 < max_attempts {
                                    self.rotate(
                                        "proxy-err:TimeoutError",
                                        Duration::ZERO,
                                        Some(&proxy_cfg.raw),
                                        Duration::from_secs(60),
                                        false,
                                    );
                                }
                                continue;
                            }
                            Ok(Ok(_)) => unreachable!(),
                        }
                    }
                }
            };
            let _ = up.set_nodelay(true);

            // Phase 2: HTTP CONNECT to target host:port (4.5s fail-fast so 2 retries don't exceed 15s game/WebView timeouts)
            let req = format!(
                "CONNECT {0}:{1} HTTP/1.1\r\nHost: {0}:{1}\r\n{2}Proxy-Connection: keep-alive\r\n\r\n",
                host, port, proxy_cfg.auth_header
            );
            let connect_res = timeout(Duration::from_millis(4500), async {
                up.write_all(req.as_bytes()).await?;
                let mut resp = Vec::with_capacity(512);
                let mut buf = [0u8; 2048];
                while resp.len() < 16384 {
                    let n = up.read(&mut buf).await?;
                    if n == 0 {
                        break;
                    }
                    resp.extend_from_slice(&buf[..n]);
                    if resp.windows(4).any(|w| w == b"\r\n\r\n") {
                        break;
                    }
                }
                Ok::<Vec<u8>, io::Error>(resp)
            })
            .await;

            match connect_res {
                Ok(Ok(resp)) => {
                    let first_end = resp.windows(2).position(|w| w == b"\r\n").unwrap_or(resp.len());
                    let status_ln = String::from_utf8_lossy(&resp[..first_end]).to_string();
                    if status_ln.contains(" 200 ") {
                        return Ok(up);
                    }
                    // Thai ISP MDES HTTP-80 DPI returns "HTTP/1.0 302 Moved" on port 80 -> retry instantly on port 3128!
                    if is_ws_bb && active_port == 80 && status_ln.contains(" 302 ") {
                        if let Some(up3128) = Self::try_connect_alt_port(&proxy_cfg.host, 3128, &req).await {
                            return Ok(up3128);
                        }
                    }
                    last_err = Some(io::Error::new(
                        io::ErrorKind::Other,
                        format!("upstream CONNECT {}", status_ln),
                    ));
                    let is_proxy_fault = status_ln.is_empty()
                        || status_ln.contains(" 407 ")
                        || status_ln.contains(" 402 ")
                        || status_ln.contains(" 429 ")
                        || status_ln.contains(" 503 ");
                    if is_proxy_fault || critical_host {
                        if attempt + 1 < max_attempts {
                            self.rotate(
                                &format!("proxy-non200:{}", &status_ln.chars().take(24).collect::<String>()),
                                Duration::ZERO,
                                Some(&proxy_cfg.raw),
                                Duration::from_secs(75),
                                false,
                            );
                        }
                        continue;
                    }
                    target_fail_proxies.insert(proxy_cfg.raw.clone());
                    if target_fail_proxies.len() >= 2 {
                        self.shared.mark_target_dead(host, port, Duration::from_secs(60));
                        break;
                    }
                    self.rotate(
                        &format!("connect-non200->{}", host),
                        Duration::ZERO,
                        Some(&proxy_cfg.raw),
                        Duration::from_secs(45),
                        false,
                    );
                }
                Ok(Err(e)) => {
                    // If port 80 got reset/closed by Thai ISP DPI, try port 3128 on same proxy IP before rotating
                    if is_ws_bb && active_port == 80 {
                        if let Some(up3128) = Self::try_connect_alt_port(&proxy_cfg.host, 3128, &req).await {
                            return Ok(up3128);
                        }
                    }
                    let is_reset = matches!(
                        e.kind(),
                        io::ErrorKind::ConnectionReset
                            | io::ErrorKind::ConnectionAborted
                            | io::ErrorKind::BrokenPipe
                    );
                    let kind_name = format!("{:?}", e.kind());
                    last_err = Some(e);
                    if is_reset || critical_host {
                        if attempt + 1 < max_attempts {
                            self.rotate(
                                &format!("proxy-err:{}", kind_name),
                                Duration::ZERO,
                                Some(&proxy_cfg.raw),
                                Duration::from_secs(60),
                                false,
                            );
                        }
                        continue;
                    }
                    target_fail_proxies.insert(proxy_cfg.raw.clone());
                    if target_fail_proxies.len() >= 2 {
                        self.shared.mark_target_dead(host, port, Duration::from_secs(60));
                        break;
                    }
                    if attempt + 1 < max_attempts {
                        self.rotate(
                            &format!("target-err:{}", host),
                            Duration::ZERO,
                            Some(&proxy_cfg.raw),
                            Duration::from_secs(45),
                            false,
                        );
                    }
                }
                Err(_) => {
                    if is_ws_bb && active_port == 80 {
                        if let Some(up3128) = Self::try_connect_alt_port(&proxy_cfg.host, 3128, &req).await {
                            return Ok(up3128);
                        }
                    }
                    last_err = Some(io::Error::new(io::ErrorKind::TimedOut, "connect timeout"));
                    if !critical_host {
                        target_fail_proxies.insert(proxy_cfg.raw.clone());
                        if target_fail_proxies.len() >= 2 {
                            self.shared.mark_target_dead(host, port, Duration::from_secs(60));
                            break;
                        }
                    }
                    if attempt + 1 < max_attempts {
                        self.rotate(
                            &format!("target-timeout:{}", host),
                            Duration::ZERO,
                            Some(&proxy_cfg.raw),
                            Duration::from_secs(if critical_host { 60 } else { 45 }),
                            false,
                        );
                    }
                }
            }
        }
        Err(last_err.unwrap_or_else(|| io::Error::new(io::ErrorKind::Other, "upstream failed")))
    }
}

fn parse_tls_sni(data: &[u8]) -> Option<String> {
    if data.len() < 43 || data[0] != 0x16 {
        return None;
    }
    let mut p = 5 + 4 + 2 + 32;
    if p >= data.len() {
        return None;
    }
    let sid_len = data[p] as usize;
    p += 1 + sid_len;
    if p + 2 > data.len() {
        return None;
    }
    let cs_len = u16::from_be_bytes([data[p], data[p + 1]]) as usize;
    p += 2 + cs_len;
    if p >= data.len() {
        return None;
    }
    let comp_len = data[p] as usize;
    p += 1 + comp_len;
    if p + 2 > data.len() {
        return None;
    }
    let ext_total = u16::from_be_bytes([data[p], data[p + 1]]) as usize;
    p += 2;
    let end = data.len().min(p + ext_total);
    while p + 4 <= end {
        let et = u16::from_be_bytes([data[p], data[p + 1]]);
        let el = u16::from_be_bytes([data[p + 2], data[p + 3]]) as usize;
        if p + 4 + el > end {
            break;
        }
        let body = &data[p + 4..p + 4 + el];
        if et == 0 && body.len() >= 5 {
            let name_len = u16::from_be_bytes([body[3], body[4]]) as usize;
            if 5 + name_len <= body.len() {
                let sni = String::from_utf8_lossy(&body[5..5 + name_len]).trim().to_string();
                if !sni.is_empty() {
                    return Some(sni);
                }
            }
        }
        p += 4 + el;
    }
    None
}

async fn relay_with_idle_and_drop(
    mut cli: TcpStream,
    mut up: TcpStream,
    mut drop_rx: watch::Receiver<u64>,
    idle_timeout: Duration,
) {
    let (mut cr, mut cw) = cli.split();
    let (mut ur, mut uw) = up.split();

    let copy_both = async {
        let mut b1 = [0u8; 32768];
        let mut b2 = [0u8; 32768];
        loop {
            tokio::select! {
                r1 = timeout(idle_timeout, cr.read(&mut b1)) => {
                    match r1 {
                        Ok(Ok(0)) | Ok(Err(_)) | Err(_) => break,
                        Ok(Ok(n)) => {
                            if uw.write_all(&b1[..n]).await.is_err() { break; }
                        }
                    }
                }
                r2 = timeout(idle_timeout, ur.read(&mut b2)) => {
                    match r2 {
                        Ok(Ok(0)) | Ok(Err(_)) | Err(_) => break,
                        Ok(Ok(n)) => {
                            if cw.write_all(&b2[..n]).await.is_err() { break; }
                        }
                    }
                }
                changed = drop_rx.changed() => {
                    if changed.is_ok() {
                        break;
                    }
                }
            }
        }
    };
    copy_both.await;
}

async fn handle_client(bridge: Arc<DeviceBridge>, mut cli: TcpStream) {
    bridge.active_conns.fetch_add(1, Ordering::Relaxed);
    let _guard = ActiveGuard(Arc::clone(&bridge));
    let _ = cli.set_nodelay(true);
    let drop_rx = bridge.drop_tx.subscribe();
    let idle = Duration::from_secs(120);

    let mut peek_buf = [0u8; 4096];
    let n = match timeout(Duration::from_secs(25), cli.peek(&mut peek_buf)).await {
        Ok(Ok(n)) if n > 0 => n,
        _ => return,
    };

    // 1) Transparent TLS (iptables DNAT/REDIRECT)
    if peek_buf[0] == 0x16 {
        let sni = match parse_tls_sni(&peek_buf[..n]) {
            Some(s) => s,
            None => return,
        };
        match bridge.open_upstream_connect(&sni, 443).await {
            Ok(up) => relay_with_idle_and_drop(cli, up, drop_rx, idle).await,
            Err(_) => {}
        }
        return;
    }

    // 2) HTTP CONNECT or Plain HTTP
    let mut req_buf = Vec::with_capacity(2048);
    let mut tmp = [0u8; 4096];
    let sep = loop {
        if req_buf.len() >= 65536 {
            return;
        }
        match timeout(Duration::from_secs(25), cli.read(&mut tmp)).await {
            Ok(Ok(0)) | Ok(Err(_)) | Err(_) => return,
            Ok(Ok(r)) => {
                req_buf.extend_from_slice(&tmp[..r]);
                if let Some(pos) = req_buf.windows(4).position(|w| w == b"\r\n\r\n") {
                    break pos;
                }
            }
        }
    };

    let head = String::from_utf8_lossy(&req_buf[..sep]).to_string();
    let rest = &req_buf[sep + 4..];
    let mut lines = head.split("\r\n");
    let first_line = match lines.next() {
        Some(l) => l,
        None => return,
    };
    let parts: Vec<&str> = first_line.splitn(3, ' ').collect();
    if parts.len() < 2 {
        return;
    }
    let method = parts[0].to_ascii_uppercase();
    let target = parts[1];

    if method == "CONNECT" {
        let (host, port) = if let Some((h, p_s)) = target.rsplit_once(':') {
            (h.trim_matches(&['[', ']'][..]), p_s.parse::<u16>().unwrap_or(443))
        } else {
            (target.trim_matches(&['[', ']'][..]), 443)
        };
        match bridge.open_upstream_connect(host, port).await {
            Ok(mut up) => {
                if cli.write_all(b"HTTP/1.1 200 Connection Established\r\n\r\n").await.is_err() {
                    return;
                }
                if !rest.is_empty() && up.write_all(rest).await.is_err() {
                    return;
                }
                relay_with_idle_and_drop(cli, up, drop_rx, idle).await;
            }
            Err(_) => {
                let _ = cli.write_all(b"HTTP/1.1 502 Bad Gateway\r\n\r\n").await;
            }
        }
        return;
    }

    // Plain HTTP
    let header_lines: Vec<&str> = lines.collect();
    let (host, port, first_out) = if target.to_ascii_lowercase().starts_with("http://")
        || target.to_ascii_lowercase().starts_with("https://")
    {
        let is_https = target.to_ascii_lowercase().starts_with("https://");
        let after = target.split_once("://").map(|x| x.1).unwrap_or("");
        let (authority, rel) = match after.find('/') {
            Some(i) => (&after[..i], &after[i..]),
            None => (after, "/"),
        };
        let (h, p) = if let Some((hh, pp)) = authority.rsplit_once(':') {
            (
                hh.trim_matches(&['[', ']'][..]).to_string(),
                pp.parse::<u16>().unwrap_or(if is_https { 443 } else { 80 }),
            )
        } else {
            (
                authority.trim_matches(&['[', ']'][..]).to_string(),
                if is_https { 443 } else { 80 },
            )
        };
        (h, p, format!("{} {} HTTP/1.1", method, rel))
    } else {
        let mut host_hdr = String::new();
        for ln in &header_lines {
            if ln.to_ascii_lowercase().starts_with("host:") {
                host_hdr = ln[5..].trim().to_string();
                break;
            }
        }
        let (h, p) = if let Some((hh, pp)) = host_hdr.rsplit_once(':') {
            (hh.trim_matches(&['[', ']'][..]).to_string(), pp.parse::<u16>().unwrap_or(80))
        } else {
            (host_hdr.trim_matches(&['[', ']'][..]).to_string(), 80)
        };
        (h, p, first_line.to_string())
    };
    if host.is_empty() {
        return;
    }

    match bridge.open_upstream_connect(&host, port).await {
        Ok(mut up) => {
            let mut out = String::with_capacity(head.len() + 64);
            out.push_str(&first_out);
            out.push_str("\r\n");
            for ln in header_lines {
                let low = ln.to_ascii_lowercase();
                if low.starts_with("proxy-authorization:")
                    || low.starts_with("proxy-connection:")
                    || low.starts_with("connection:")
                {
                    continue;
                }
                out.push_str(ln);
                out.push_str("\r\n");
            }
            out.push_str("Connection: close\r\n\r\n");
            if up.write_all(out.as_bytes()).await.is_err() {
                return;
            }
            if !rest.is_empty() && up.write_all(rest).await.is_err() {
                return;
            }
            relay_with_idle_and_drop(cli, up, drop_rx, idle).await;
        }
        Err(_) => {
            let _ = cli.write_all(b"HTTP/1.1 502 Bad Gateway\r\n\r\n").await;
        }
    }
}

struct ActiveGuard(Arc<DeviceBridge>);
impl Drop for ActiveGuard {
    fn drop(&mut self) {
        self.0.active_conns.fetch_sub(1, Ordering::Relaxed);
    }
}

fn rotate_for(bridges: &HashMap<String, Arc<DeviceBridge>>, reason: &str) {
    let low = reason.to_ascii_lowercase();
    let is_hard = low.contains("alert2-clear")
        || low.contains("reroll")
        || low.contains("force-stop")
        || low.contains("fixid-15")
        || low.contains("login-failed");
    let is_soft_fast = low.contains("soft-");
    let cd = if is_hard || is_soft_fast { Duration::from_secs(2) } else { Duration::from_secs(12) };
    let bad_ttl = if (is_hard || is_soft_fast) && !low.contains("reroll") {
        Duration::from_secs(45)
    } else if low.contains("reroll") {
        Duration::ZERO
    } else {
        Duration::from_secs(25)
    };
    let mut matched = false;
    for (dev, br) in bridges {
        if reason.contains(dev) {
            br.rotate(reason, cd, None, bad_ttl, is_hard);
            matched = true;
        }
    }
    if !matched {
        let trimmed = low.trim();
        if trimmed == "all" || trimmed.starts_with("all ") || trimmed.contains("rotate-all") {
            for br in bridges.values() {
                br.rotate(reason, cd, None, bad_ttl, is_hard);
            }
        }
    }
}

fn percent_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'+' {
            out.push(b' ');
            i += 1;
        } else if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(hex_str) = std::str::from_utf8(&bytes[i + 1..i + 3]) {
                if let Ok(v) = u8::from_str_radix(hex_str, 16) {
                    out.push(v);
                    i += 3;
                    continue;
                }
            }
            out.push(bytes[i]);
            i += 1;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).to_string()
}

async fn run_control_server(
    listener: TcpListener,
    bridges: Arc<HashMap<String, Arc<DeviceBridge>>>,
    shared: Arc<SharedState>,
    shutdown_tx: watch::Sender<bool>,
) {
    loop {
        let (mut cli, _) = match listener.accept().await {
            Ok(x) => x,
            Err(_) => break,
        };
        let bridges_c = Arc::clone(&bridges);
        let shared_c = Arc::clone(&shared);
        let shutdown_c = shutdown_tx.clone();
        tokio::spawn(async move {
            let mut buf = [0u8; 4096];
            let n = match timeout(Duration::from_secs(5), cli.read(&mut buf)).await {
                Ok(Ok(n)) if n > 0 => n,
                _ => return,
            };
            let req = String::from_utf8_lossy(&buf[..n]);
            let path = req
                .lines()
                .next()
                .and_then(|l| l.split_whitespace().nth(1))
                .unwrap_or("/");

            let body = if path.starts_with("/rotate") {
                let mut reason = String::new();
                if let Some((_, q)) = path.split_once('?') {
                    for kv in q.split('&') {
                        if let Some((k, v)) = kv.split_once('=') {
                            if k == "reason" {
                                reason = percent_decode(v);
                            }
                        }
                    }
                }
                rotate_for(&bridges_c, &reason);
                "{\"ok\":true}".to_string()
            } else if path.starts_with("/reset") {
                let cleared = shared_c.clear_all_bad("api-reset");
                format!("{{\"ok\":true,\"cleared\":{}}}", cleared)
            } else if path.starts_with("/status") {
                let mut m = Map::new();
                for (dev, br) in bridges_c.iter() {
                    let mut info = Map::new();
                    info.insert("port".into(), Value::from(br.local_port));
                    info.insert("proxy".into(), Value::from(br.current_proxy().raw));
                    info.insert("active".into(), Value::from(br.active_conns.load(Ordering::Relaxed)));
                    m.insert(dev.clone(), Value::Object(info));
                }
                let (_, bad_n, _) = shared_c.prune_and_auto_reset();
                m.insert("__bad_proxies__".into(), Value::from(bad_n));
                m.insert("__total_pool__".into(), Value::from(shared_c.total_pool.load(Ordering::Relaxed)));
                m.insert("__bridge_version__".into(), Value::from(BRIDGE_VERSION));
                Value::Object(m).to_string()
            } else if path.starts_with("/shutdown") {
                let _ = shutdown_c.send(true);
                "{\"shutdown\":true}".to_string()
            } else {
                "{\"ok\":true}".to_string()
            };

            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            let _ = cli.write_all(resp.as_bytes()).await;
        });
    }
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = env::args().collect();
    let mut proxy_file = PathBuf::from("proxy.txt");
    let mut devices: Vec<String> = Vec::new();
    let mut ports_file = PathBuf::from(".webshare_ports.json");
    let mut trigger_file = PathBuf::from(".webshare_rotate_trigger");
    let mut shard_spec = env::var("LGR_PROXY_SHARD").unwrap_or_default();
    let mut watch_stdin = false;

    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "--version" | "-V" => {
                println!("ws_proxy_bridge {}", BRIDGE_VERSION);
                std::process::exit(0);
            }
            "--watch-stdin" => {
                watch_stdin = true;
                i += 1;
            }
            "--proxy-file" if i + 1 < args.len() => {
                proxy_file = PathBuf::from(&args[i + 1]);
                i += 2;
            }
            "--devices" if i + 1 < args.len() => {
                devices = args[i + 1]
                    .split(',')
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
                    .collect();
                i += 2;
            }
            "--ports-file" if i + 1 < args.len() => {
                ports_file = PathBuf::from(&args[i + 1]);
                i += 2;
            }
            "--trigger-file" if i + 1 < args.len() => {
                trigger_file = PathBuf::from(&args[i + 1]);
                i += 2;
            }
            "--shard" if i + 1 < args.len() => {
                shard_spec = args[i + 1].clone();
                i += 2;
            }
            _ => i += 1,
        }
    }

    if devices.is_empty() {
        eprintln!("[WEBSHARE-RS] ERROR: --devices is required");
        std::process::exit(1);
    }

    let mut base_pool = load_proxy_pool(&proxy_file);
    if base_pool.is_empty() {
        eprintln!("[WEBSHARE-RS] ERROR: no proxies loaded from {:?}", proxy_file);
        std::process::exit(1);
    }
    base_pool.sort_by(|a, b| a.raw.cmp(&b.raw));

    let mut shard_label = String::new();
    if let Some((k_s, t_s)) = shard_spec.trim().split_once('/') {
        if let (Ok(k), Ok(t)) = (k_s.parse::<usize>(), t_s.parse::<usize>()) {
            if k >= 1 && k <= t && base_pool.len() >= t {
                base_pool = base_pool
                    .into_iter()
                    .enumerate()
                    .filter(|(idx, _)| idx % t == (k - 1))
                    .map(|(_, p)| p)
                    .collect();
                shard_label = format!("shard {}/{} -> {} IP", k, t, base_pool.len());
            }
        }
    }
    if shard_label.is_empty() && base_pool.len() > 1 {
        let hn = env::var("COMPUTERNAME")
            .or_else(|_| env::var("HOSTNAME"))
            .unwrap_or_else(|_| "host".to_string());
        let off = (fnv1a_32(hn.as_bytes()) as usize) % base_pool.len();
        base_pool.rotate_left(off);
        shard_label = format!("host={} offset={}/{}", hn, off, base_pool.len());
    }

    // Pre-resolve any proxy hostnames (e.g. p.webshare.io) to IPv4 ONCE at startup
    // so every TCP connect has 0ms DNS overhead across all 17+ emulators!
    let mut dns_cache: HashMap<String, String> = HashMap::new();
    for entry in &mut base_pool {
        if entry.host.parse::<IpAddr>().is_err() {
            if let Some(cached_ip) = dns_cache.get(&entry.host) {
                entry.host = cached_ip.clone();
            } else if let Ok(addrs) = (entry.host.as_str(), entry.port).to_socket_addrs() {
                if let Some(v4) = addrs.into_iter().find(|a| a.is_ipv4()) {
                    let ip_s = v4.ip().to_string();
                    dns_cache.insert(entry.host.clone(), ip_s.clone());
                    entry.host = ip_s;
                }
            }
        }
    }

    let shared = Arc::new(SharedState::new(base_pool.len()));
    let n_dev = devices.len();
    base_pool.shuffle(&mut thread_rng());
    shared.log_line(&format!(
        "[WEBSHARE-RS] Rust Async Bridge v{} พร้อม | สุ่มหยิบเต็มพูล {} IP ({} จอ, 0ms DNS + 3.5s/5.5s fast-failover + auto-reset | {})",
        BRIDGE_VERSION,
        base_pool.len(),
        n_dev,
        shard_label
    ));

    let shared_cursor = Arc::new(Mutex::new(PoolCursor {
        pool: base_pool.clone(),
        cursor: 0,
    }));

    let mut bridges_map: HashMap<String, Arc<DeviceBridge>> = HashMap::new();
    let mut ports_json = Map::new();

    for (_idx_dev, dev) in devices.iter().enumerate() {
        let listener = TcpListener::bind("0.0.0.0:0").await.expect("bind device listener");
        let local_port = listener.local_addr().unwrap().port();
        let dev_cursor = Arc::clone(&shared_cursor);
        let pool_len = base_pool.len();

        let br = DeviceBridge::new(dev.clone(), local_port, Arc::clone(&shared), dev_cursor);
        shared.log_line(&format!(
            "[WEBSHARE-RS] {} -> 10.0.2.2:{} => {} (pool {} IP)",
            dev,
            local_port,
            br.current_proxy().raw,
            pool_len
        ));
        ports_json.insert(dev.clone(), Value::from(local_port));
        bridges_map.insert(dev.clone(), Arc::clone(&br));

        tokio::spawn(async move {
            loop {
                match listener.accept().await {
                    Ok((cli, _addr)) => {
                        let br_c = Arc::clone(&br);
                        tokio::spawn(async move {
                            handle_client(br_c, cli).await;
                        });
                    }
                    Err(_) => break,
                }
            }
        });
    }

    let ctrl_listener = TcpListener::bind(SocketAddr::from(([127, 0, 0, 1], 0)))
        .await
        .expect("bind control listener");
    let ctrl_port = ctrl_listener.local_addr().unwrap().port();
    ports_json.insert("__control_port__".into(), Value::from(ctrl_port));
    ports_json.insert("__bridge_version__".into(), Value::from(BRIDGE_VERSION));

    // Parallel boot pre-warmup: verify every device's initial proxy can CONNECT to LINE Rangers API before workers launch
    {
        let mut warm_handles = Vec::with_capacity(bridges_map.len());
        for br in bridges_map.values() {
            let br_w = Arc::clone(br);
            warm_handles.push(tokio::spawn(async move {
                let _ = timeout(Duration::from_secs(12), br_w.warmup_probe()).await;
            }));
        }
        for h in warm_handles {
            let _ = h.await;
        }
    }

    let json_text = Value::Object(ports_json).to_string();
    let _ = fs::write(&ports_file, &json_text);
    shared.log_line(&format!("WS_BRIDGE_READY {}", json_text));

    let bridges_arc = Arc::new(bridges_map);
    let (shutdown_tx, mut shutdown_rx) = watch::channel(false);

    // Control HTTP API
    tokio::spawn(run_control_server(
        ctrl_listener,
        Arc::clone(&bridges_arc),
        Arc::clone(&shared),
        shutdown_tx.clone(),
    ));

    // Background maintenance: prune expired rested proxies and auto-reset immediately if spare == 0
    let shared_maint = Arc::clone(&shared);
    tokio::spawn(async move {
        loop {
            tokio::time::sleep(Duration::from_secs(2)).await;
            let _ = shared_maint.prune_and_auto_reset();
        }
    });

    // Exit automatically when parent python.exe closes/crashes/gets killed (prevents locked exe during autoupdate)
    if watch_stdin {
        let shutdown_stdin = shutdown_tx.clone();
        std::thread::spawn(move || {
            let mut stdin = io::stdin();
            let mut buf = [0u8; 64];
            loop {
                match io::Read::read(&mut stdin, &mut buf) {
                    Ok(0) | Err(_) => {
                        let _ = shutdown_stdin.send(true);
                        std::thread::sleep(Duration::from_millis(150));
                        std::process::exit(0);
                    }
                    Ok(_) => {}
                }
            }
        });
    }

    // Fallback trigger file watcher
    let bridges_trig = Arc::clone(&bridges_arc);
    tokio::spawn(async move {
        loop {
            tokio::time::sleep(Duration::from_millis(500)).await;
            if trigger_file.exists() {
                if let Ok(text) = fs::read_to_string(&trigger_file) {
                    let _ = fs::remove_file(&trigger_file);
                    for ln in text.lines() {
                        let s = ln.trim();
                        if !s.is_empty() {
                            rotate_for(&bridges_trig, s);
                        }
                    }
                }
            }
        }
    });

    tokio::select! {
        _ = tokio::signal::ctrl_c() => {}
        _ = shutdown_rx.changed() => {}
    }
}
