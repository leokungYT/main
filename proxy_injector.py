#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LGR Proxy Injector & Rotator (Standalone Test Tool)
- ฉีด Proxy Webshare (Hybrid iptables DNAT + http_proxy + ws_proxy_bridge v5) ลงอีมูฯ MuMu เท่านั้น
- ไม่แตะไฟล์เกม / ไม่คลิก / ไม่รันบอท ปล่อยจอให้กดเข้าเกมเทสเองได้อิสระ
- มี UI ดู IP ปัจจุบันของแต่ละจอ + ปุ่มสลับ Proxy รายจอ / สลับทุกจอ / เช็ค IP / ล้าง Proxy
"""

import concurrent.futures
import glob
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

CREATION_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


# ---------------------------------------------------------------------------
# ADB & Bridge helpers
# ---------------------------------------------------------------------------
def find_adb_executable():
    candidates = [
        os.path.join(BASE_DIR, "adb", "adb.exe"),
        os.path.join(BASE_DIR, "adb.exe"),
        r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
        r"C:\Program Files\Netease\MuMuPlayer\shell\adb.exe",
        r"C:\Program Files\Netease\MuMu Player 12\shell\adb.exe",
        r"D:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\adb.exe",
        r"D:\Program Files\Netease\MuMuPlayer\shell\adb.exe",
        r"F:\Program Files\Netease\MuMuPlayer\shell\adb.exe",
        r"F:\MuMuPlayerGlobal-12.0\shell\adb.exe",
        shutil.which("adb") or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return "adb"


def adb_run(adb_cmd, device_id, args, timeout=10):
    cmd = [adb_cmd]
    if device_id:
        cmd.extend(["-s", device_id])
    cmd.extend(args)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        creationflags=CREATION_FLAGS,
    )


def scan_mumu_devices(adb_cmd):
    """สแกนพอร์ต MuMu (5555-5755 เลขคี่) + adb devices คืนรายชื่อจอที่ online"""
    def _probe_port(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.18):
                return port
        except OSError:
            return None

    open_ports = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=40) as ex:
        for p in ex.map(_probe_port, range(5555, 5756, 2)):
            if p is not None:
                open_ports.append(p)

    def _connect(p):
        try:
            subprocess.run(
                [adb_cmd, "connect", f"127.0.0.1:{p}"],
                capture_output=True,
                timeout=3,
                check=False,
                creationflags=CREATION_FLAGS,
            )
        except Exception:
            pass

    if open_ports:
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
            list(ex.map(_connect, open_ports))

    r = adb_run(adb_cmd, None, ["devices"], timeout=8)
    devs = []
    for ln in (r.stdout or "").splitlines():
        parts = ln.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    # จัดเรียงตามหมายเลขพอร์ต
    def _sort_key(d):
        digits = "".join(ch for ch in d if ch.isdigit())
        return (int(digits) if digits else 999999, d)

    return sorted(set(devs), key=_sort_key)


def auto_find_proxy_file():
    patterns = [
        os.path.join(BASE_DIR, "proxy-selected", "pc_proxy*.txt"),
        os.path.join(BASE_DIR, "pc_proxy*.txt"),
    ]
    for pat in patterns:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    for cand in (
        os.path.join(BASE_DIR, "proxy.txt"),
        os.path.join(BASE_DIR, "bin", "proxy.txt"),
        os.path.join(BASE_DIR, "proxy-split", "pc_proxy1.txt"),
    ):
        if os.path.isfile(cand):
            return cand
    return ""


def count_proxy_lines(path):
    if not path or not os.path.isfile(path):
        return 0
    seen = set()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                s = ln.strip()
                if s and not s.startswith(("#", ";")):
                    seen.add(s)
    except OSError:
        return 0
    return len(seen)


def ensure_bridge_exe(log_fn=None):
    """หาและอัปเดต bin/ws_proxy_bridge.exe จาก _ws_bridge_bin.py อัตโนมัติ"""
    if os.name == "nt":
        for im in ("ws_proxy_bridge.exe", "ws_proxy_bridge_v3.exe"):
            subprocess.run(["taskkill", "/F", "/IM", im], capture_output=True, timeout=3, check=False, creationflags=CREATION_FLAGS)
    try:
        if BASE_DIR not in sys.path:
            sys.path.insert(0, BASE_DIR)
        import _ws_bridge_bin as wbb
        expected_sha = getattr(wbb, "BRIDGE_SHA256", "")
        if expected_sha:
            bin_dir = os.path.join(BASE_DIR, "bin")
            os.makedirs(bin_dir, exist_ok=True)
            targets = (
                os.path.join(bin_dir, "ws_proxy_bridge.exe"),
                os.path.join(bin_dir, "ws_proxy_bridge_v3.exe"),
            )
            for p in targets:
                if os.path.isfile(p):
                    try:
                        if hashlib.sha256(open(p, "rb").read()).hexdigest().lower() == expected_sha.lower():
                            return p
                    except Exception:
                        pass
            raw = wbb.get_exe_bytes()
            for p in targets:
                try:
                    with open(p, "wb") as fw:
                        fw.write(raw)
                    if log_fn:
                        log_fn(f"[BRIDGE] อัปเดต {os.path.basename(p)} (v{getattr(wbb, 'BRIDGE_VERSION', '?')}) เรียบร้อย ✓")
                    return p
                except OSError:
                    pass
    except Exception:
        pass

    for rel in (
        os.path.join("bin", "ws_proxy_bridge.exe"),
        "ws_proxy_bridge.exe",
        os.path.join("ws_proxy_bridge", "target", "release", "ws_proxy_bridge.exe"),
    ):
        p = os.path.join(BASE_DIR, rel)
        if os.path.isfile(p):
            return p
    return None


def detect_host_ip(adb_cmd, device_id, local_port):
    candidates = ["10.0.2.2"]
    try:
        r = adb_run(adb_cmd, device_id, ["shell", "ip", "route"], timeout=6)
        for ln in (r.stdout or "").splitlines():
            if ln.startswith("default via "):
                gw = ln.split()[2].strip()
                if gw and gw not in candidates:
                    candidates.append(gw)
                break
    except Exception:
        pass
    for ip in candidates:
        cmd = (
            f"(toybox nc -w 2 {ip} {int(local_port)} </dev/null >/dev/null 2>&1 && echo OPEN) "
            f"|| (nc -w 2 {ip} {int(local_port)} </dev/null >/dev/null 2>&1 && echo OPEN) || echo SHUT"
        )
        try:
            r = adb_run(adb_cmd, device_id, ["shell", cmd], timeout=6)
            if "OPEN" in (r.stdout or ""):
                return ip, False
        except Exception:
            pass
    try:
        adb_run(adb_cmd, device_id, ["reverse", f"tcp:{int(local_port)}", f"tcp:{int(local_port)}"], timeout=6)
        return "127.0.0.1", True
    except Exception:
        return "10.0.2.2", False


def inject_tproxy_on_device(adb_cmd, device_id, local_port):
    """ฉีด Hybrid Proxy (iptables DNAT 443/80 + drop UDP 443 + http_proxy) ลง 1 จอ"""
    if os.name == "nt":
        try:
            subprocess.run(
                [
                    "netsh", "advfirewall", "firewall", "add", "rule",
                    f"name=LGRProxy{int(local_port)}", "dir=in", "action=allow",
                    "protocol=TCP", f"localport={int(local_port)}",
                ],
                capture_output=True,
                timeout=4,
                check=False,
                creationflags=CREATION_FLAGS,
            )
        except Exception:
            pass

    host_ip, use_reverse = detect_host_ip(adb_cmd, device_id, local_port)
    endpoint = f"{host_ip}:{int(local_port)}"
    adb_run(adb_cmd, device_id, ["shell", "settings", "put", "global", "http_proxy", endpoint], timeout=6)

    if use_reverse:
        target_act = f"-j REDIRECT --to-ports {int(local_port)}"
        masq_cmd = ""
    else:
        target_act = f"-j DNAT --to-destination {endpoint}"
        masq_cmd = (
            f"iptables -t nat -C POSTROUTING -p tcp -d {host_ip} --dport {int(local_port)} -j MASQUERADE 2>/dev/null "
            f"|| iptables -t nat -A POSTROUTING -p tcp -d {host_ip} --dport {int(local_port)} -j MASQUERADE 2>/dev/null || true; "
        )

    script = (
        f"iptables -t nat -D OUTPUT -p tcp -j LGR_TPROXY 2>/dev/null || true; "
        f"iptables -t nat -D OUTPUT -j LGR_TPROXY 2>/dev/null || true; "
        f"iptables -t nat -F LGR_TPROXY 2>/dev/null || true; "
        f"iptables -t nat -X LGR_TPROXY 2>/dev/null || true; "
        f"iptables -t nat -N LGR_TPROXY; "
        f"iptables -t nat -A LGR_TPROXY -d 127.0.0.0/8 -j RETURN; "
        f"iptables -t nat -A LGR_TPROXY -d 10.0.0.0/8 -j RETURN; "
        f"iptables -t nat -A LGR_TPROXY -d 172.16.0.0/12 -j RETURN; "
        f"iptables -t nat -A LGR_TPROXY -d 192.168.0.0/16 -j RETURN; "
        f"iptables -t nat -A LGR_TPROXY -d 169.254.0.0/16 -j RETURN; "
        f"iptables -t nat -A LGR_TPROXY -d {host_ip} -j RETURN; "
        f"iptables -t nat -A LGR_TPROXY -p tcp --dport 443 {target_act}; "
        f"iptables -t nat -A LGR_TPROXY -p tcp --dport 80 {target_act}; "
        f"iptables -t nat -I OUTPUT 1 -j LGR_TPROXY; "
        f"{masq_cmd}"
        f"iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null || true; "
        f"iptables -F LGR_TPROXY_UDP 2>/dev/null || true; "
        f"iptables -X LGR_TPROXY_UDP 2>/dev/null || true; "
        f"iptables -N LGR_TPROXY_UDP; "
        f"iptables -A LGR_TPROXY_UDP -d 127.0.0.0/8 -j RETURN; "
        f"iptables -A LGR_TPROXY_UDP -d 10.0.0.0/8 -j RETURN; "
        f"iptables -A LGR_TPROXY_UDP -d 172.16.0.0/12 -j RETURN; "
        f"iptables -A LGR_TPROXY_UDP -d 192.168.0.0/16 -j RETURN; "
        f"iptables -A LGR_TPROXY_UDP -p udp --dport 443 -j DROP; "
        f"iptables -I OUTPUT 1 -j LGR_TPROXY_UDP; "
        f"echo TPROXY_OK"
    )
    r = adb_run(adb_cmd, device_id, ["shell", f"su -c '{script}'"], timeout=15)
    ok = "TPROXY_OK" in (r.stdout or "")
    mode_lbl = f"reverse:{local_port}" if use_reverse else f"DNAT->{endpoint}"
    err = (r.stderr or r.stdout or "").strip()[:120]
    return ok, mode_lbl, err


def clear_tproxy_on_device(adb_cmd, device_id):
    """ล้าง Proxy + iptables LGR_TPROXY ออกจากอีมูฯ กลับไปใช้เน็ตเครื่องปกติ"""
    adb_run(adb_cmd, device_id, ["shell", "settings", "put", "global", "http_proxy", ":0"], timeout=6)
    adb_run(adb_cmd, device_id, ["shell", "settings", "delete", "global", "http_proxy"], timeout=6)
    adb_run(adb_cmd, device_id, ["reverse", "--remove-all"], timeout=5)
    script = (
        "iptables -t nat -D OUTPUT -p tcp -j LGR_TPROXY 2>/dev/null || true; "
        "iptables -t nat -D OUTPUT -j LGR_TPROXY 2>/dev/null || true; "
        "iptables -t nat -F LGR_TPROXY 2>/dev/null || true; "
        "iptables -t nat -X LGR_TPROXY 2>/dev/null || true; "
        "iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null || true; "
        "iptables -F LGR_TPROXY_UDP 2>/dev/null || true; "
        "iptables -X LGR_TPROXY_UDP 2>/dev/null || true; "
        "echo CLEAR_OK"
    )
    r = adb_run(adb_cmd, device_id, ["shell", f"su -c '{script}'"], timeout=10)
    return "CLEAR_OK" in (r.stdout or "")


# ---------------------------------------------------------------------------
# Bridge Process Controller
# ---------------------------------------------------------------------------
class BridgeController:
    def __init__(self, log_fn):
        self.log = log_fn
        self.proc = None
        self.stdin_pipe = None
        self.control_port = 0
        self.ports_map = {}
        self.total_pool = 0
        self.bridge_version = 0

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None and self.control_port > 0

    def start(self, devices, proxy_file, split_tunnel=True):
        self.stop()
        exe = ensure_bridge_exe(log_fn=self.log)
        if not exe:
            raise RuntimeError("ไม่พบไฟล์ bin/ws_proxy_bridge.exe")
        if not proxy_file or not os.path.isfile(proxy_file):
            raise RuntimeError("ไม่พบไฟล์ proxy.txt")
        self.total_pool = count_proxy_lines(proxy_file)
        if self.total_pool <= 0:
            raise RuntimeError("ไฟล์ proxy.txt ไม่มีรายการ Proxy")

        ports_file = os.path.join(BASE_DIR, ".injector_ports.json")
        trig_file = os.path.join(BASE_DIR, ".injector_trigger")
        cmd = [
            exe,
            "--watch-stdin",
            "--proxy-file", proxy_file,
            "--devices", ",".join(devices),
            "--ports-file", ports_file,
            "--trigger-file", trig_file,
        ]
        if not split_tunnel:
            cmd.append("--no-split-tunnel")

        if os.name == "nt":
            subprocess.run(
                [
                    "netsh", "advfirewall", "firewall", "add", "rule",
                    "name=LGR_Rust_Webshare", "dir=in", "action=allow",
                    f"program={exe}", "enable=yes",
                ],
                capture_output=True,
                timeout=4,
                check=False,
                creationflags=CREATION_FLAGS,
            )

        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATION_FLAGS,
        )
        self.stdin_pipe = self.proc.stdin

        ready_evt = threading.Event()
        ready_data = {}

        def _pump():
            try:
                for line in self.proc.stdout:
                    s = line.rstrip("\r\n")
                    if s.startswith("WS_BRIDGE_READY "):
                        try:
                            ready_data.update(json.loads(s[len("WS_BRIDGE_READY "):]))
                        except Exception:
                            pass
                        ready_evt.set()
                    elif s:
                        self.log(s)
            except Exception:
                pass
            finally:
                ready_evt.set()

        threading.Thread(target=_pump, daemon=True, name="InjectorBridgePump").start()
        if not ready_evt.wait(timeout=25.0) or not ready_data:
            self.stop()
            raise RuntimeError("ws_proxy_bridge.exe เริ่มทำงานไม่ทันใน 25 วินาที")

        self.bridge_version = int(ready_data.pop("__bridge_version__", 0) or 0)
        self.control_port = int(ready_data.pop("__control_port__", 0) or 0)
        self.ports_map = {k: int(v) for k, v in ready_data.items() if not str(k).startswith("__")}
        return dict(self.ports_map)

    def get_status(self):
        if not self.is_running():
            return None
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.control_port}/status", timeout=0.6) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            return None

    def rotate(self, target="all"):
        if not self.is_running():
            return False
        # ใช้ prefix alert2-clear เพื่อสลับทันที (cooldown 2s + ตัด socket เก่าให้เกมรับ IP ใหม่ทันที)
        reason = "alert2-clear all" if target == "all" else f"alert2-clear {target}"
        url = f"http://127.0.0.1:{self.control_port}/rotate?reason={urllib.parse.quote_plus(reason)}"
        try:
            with urllib.request.urlopen(url, timeout=1.5) as r:
                r.read(64)
            return True
        except Exception:
            return False

    def reset_bad(self):
        if not self.is_running():
            return 0
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.control_port}/reset", timeout=1.5) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
                return int(data.get("cleared", 0) or 0)
        except Exception:
            return 0

    def check_external_ip(self, device_id):
        """เช็ค IP ขาออกจริงผ่านพอร์ต local bridge ของจอนั้น (ยิง api.ipify.org ผ่าน proxy ของจอ)"""
        port = self.ports_map.get(device_id)
        if not port:
            return None
        s = None
        try:
            s = socket.create_connection(("127.0.0.1", int(port)), timeout=6.0)
            s.settimeout(8.0)
            req = (
                "GET http://api.ipify.org/ HTTP/1.1\r\n"
                "Host: api.ipify.org\r\n"
                "User-Agent: LGR-ProxyCheck/1.0\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            s.sendall(req)
            buf = b""
            while len(buf) < 4096:
                chunk = s.recv(1024)
                if not chunk:
                    break
                buf += chunk
            text = buf.decode("utf-8", "replace")
            if "\r\n\r\n" in text:
                body = text.split("\r\n\r\n", 1)[1].strip()
                return body.splitlines()[0].strip() if body else None
            return None
        except Exception:
            return None
        finally:
            if s is not None:
                try:
                    s.close()
                except Exception:
                    pass

    def stop(self):
        if self.control_port:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.control_port}/shutdown", timeout=0.6) as r:
                    r.read(64)
            except Exception:
                pass
        if self.stdin_pipe is not None:
            try:
                self.stdin_pipe.close()
            except Exception:
                pass
            self.stdin_pipe = None
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        self.control_port = 0
        self.ports_map = {}


# ---------------------------------------------------------------------------
# Dark-mode Tkinter GUI
# ---------------------------------------------------------------------------
class ProxyInjectorApp(tk.Tk):
    BG = "#16181d"
    CARD = "#20242c"
    ROW = "#262b35"
    BORDER = "#323846"
    FG = "#e6edf3"
    MUTED = "#9aa4b2"
    BLUE = "#38bdf8"
    GREEN = "#22c55e"
    ORANGE = "#f59e0b"
    RED = "#ef4444"
    PURPLE = "#a855f7"

    def __init__(self):
        super().__init__()
        self.title("LGR Proxy Injector & Rotator (โหมดฉีด Proxy เทสเกม)")
        self.geometry("1040x680")
        self.minsize(900, 560)
        self.configure(bg=self.BG)

        self.adb_cmd = find_adb_executable()
        self.bridge = BridgeController(self.log)
        self.devices = []
        self.device_rows = {}  # dev -> dict of widgets & tk.BooleanVar
        self.injected_set = set()
        self.busy = False

        self.proxy_file_var = tk.StringVar(value=auto_find_proxy_file())
        self.split_tunnel_var = tk.BooleanVar(value=True)
        self.pool_info_var = tk.StringVar(value="● Proxy: ยังไม่เริ่ม")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_closing)

        self.log(f"[INIT] ADB: {self.adb_cmd}")
        if self.proxy_file_var.get():
            n = count_proxy_lines(self.proxy_file_var.get())
            self.log(f"[INIT] ไฟล์ Proxy: {os.path.basename(self.proxy_file_var.get())} ({n} IP)")
        else:
            self.log("[INIT] ⚠️ ยังไม่พบไฟล์ proxy.txt — กดปุ่ม 'เลือกไฟล์' ด้านบนได้เลย")

        self.after(200, self.scan_devices_async)
        self.after(1500, self._poll_status_loop)

    def _btn(self, parent, text, cmd, bg, fg="#ffffff", width=None, padx=10, pady=5):
        b = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
            padx=padx,
            pady=pady,
        )
        if width:
            b.configure(width=width)
        return b

    def _build_ui(self):
        # --- Header bar ---
        hdr = tk.Frame(self, bg=self.CARD, padx=14, pady=10)
        hdr.pack(fill="x", padx=10, pady=(10, 6))

        top_row = tk.Frame(hdr, bg=self.CARD)
        top_row.pack(fill="x")
        tk.Label(
            top_row,
            text="💉 LGR Proxy Injector & Rotator",
            bg=self.CARD,
            fg=self.FG,
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")

        self.lbl_pool = tk.Label(
            top_row,
            textvariable=self.pool_info_var,
            bg=self.CARD,
            fg=self.BLUE,
            font=("Segoe UI", 10, "bold"),
        )
        self.lbl_pool.pack(side="right")

        # --- Proxy file + Split-Tunnel row ---
        cfg_row = tk.Frame(hdr, bg=self.CARD)
        cfg_row.pack(fill="x", pady=(8, 0))

        tk.Label(cfg_row, text="ไฟล์ Proxy:", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        ent = tk.Entry(
            cfg_row,
            textvariable=self.proxy_file_var,
            bg=self.BG,
            fg=self.FG,
            insertbackground=self.FG,
            relief="flat",
            font=("Consolas", 9),
        )
        ent.pack(side="left", fill="x", expand=True, padx=(6, 6), ipady=4)

        self._btn(cfg_row, "📂 เลือกไฟล์", self.browse_proxy_file, "#334155", padx=10, pady=4).pack(side="left", padx=(0, 10))

        chk = tk.Checkbutton(
            cfg_row,
            text="Split-Tunnel ลดกิน GB (ไวสุด)",
            variable=self.split_tunnel_var,
            bg=self.CARD,
            fg=self.GREEN,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.GREEN,
            font=("Segoe UI", 9, "bold"),
        )
        chk.pack(side="left")

        # --- Action buttons row ---
        act = tk.Frame(self, bg=self.BG)
        act.pack(fill="x", padx=10, pady=(0, 6))

        self._btn(act, "🔄 สแกนจอ ADB", self.scan_devices_async, "#334155").pack(side="left", padx=(0, 6))
        self._btn(act, "☑ เลือกทั้งหมด", lambda: self._toggle_all(True), "#334155").pack(side="left", padx=(0, 6))
        self._btn(act, "☐ ยกเลิกทั้งหมด", lambda: self._toggle_all(False), "#334155").pack(side="left", padx=(0, 14))

        self._btn(act, "💉 ฉีด Proxy จอที่เลือก", self.inject_selected_async, "#16a34a").pack(side="left", padx=(0, 6))
        self._btn(act, "🔀 สลับ Proxy ทุกจอ", self.rotate_all_async, "#0284c7").pack(side="left", padx=(0, 6))
        self._btn(act, "♻️ รีเซ็ต IP พัก", self.reset_bad_async, "#7c3aed").pack(side="left", padx=(0, 6))
        self._btn(act, "🧹 ล้าง Proxy ทุกจอ", self.clear_all_async, "#dc2626").pack(side="right")

        # --- Device List Panel ---
        list_card = tk.Frame(self, bg=self.CARD, padx=8, pady=8)
        list_card.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        col_hdr = tk.Frame(list_card, bg=self.CARD)
        col_hdr.pack(fill="x", padx=4, pady=(0, 4))
        for txt, w in [
            ("เลือก", 5),
            ("เครื่องอีมูฯ", 16),
            ("สถานะ", 12),
            ("ท่อเชื่อมต่อ", 18),
            ("Proxy IP ปัจจุบัน", 30),
            ("Conn", 6),
            ("จัดการรายจอ", 24),
        ]:
            tk.Label(
                col_hdr,
                text=txt,
                width=w,
                anchor="w",
                bg=self.CARD,
                fg=self.MUTED,
                font=("Segoe UI", 9, "bold"),
            ).pack(side="left", padx=2)

        canvas_wrap = tk.Frame(list_card, bg=self.BG)
        canvas_wrap.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(canvas_wrap, bg=self.BG, highlightthickness=0)
        sb = ttk.Scrollbar(canvas_wrap, orient="vertical", command=self.canvas.yview)
        self.rows_frame = tk.Frame(self.canvas, bg=self.BG)
        self.rows_frame.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas_win = self.canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfig(self.canvas_win, width=e.width))
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # --- Log Panel ---
        log_card = tk.Frame(self, bg=self.CARD, padx=8, pady=6)
        log_card.pack(fill="x", padx=10, pady=(0, 10))
        tk.Label(log_card, text="Log การทำงาน (ฉีดแล้วกดเข้าเกมบนจออีมูฯ เทสได้เลย):", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.log_box = scrolledtext.ScrolledText(
            log_card,
            height=8,
            bg="#0f1115",
            fg="#d1d5db",
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
        )
        self.log_box.pack(fill="x", pady=(4, 0))

    def log(self, msg):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def _append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        try:
            self.after(0, _append)
        except Exception:
            pass

    def browse_proxy_file(self):
        p = filedialog.askopenfilename(
            title="เลือกไฟล์ Proxy (.txt)",
            initialdir=BASE_DIR,
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if p:
            self.proxy_file_var.set(p)
            n = count_proxy_lines(p)
            self.log(f"[FILE] เลือกไฟล์ Proxy: {p} ({n} IP)")

    def _toggle_all(self, val):
        for info in self.device_rows.values():
            info["var"].set(val)

    def _rebuild_device_rows(self, devices):
        for child in self.rows_frame.winfo_children():
            child.destroy()
        self.device_rows.clear()
        self.devices = list(devices)

        if not devices:
            tk.Label(
                self.rows_frame,
                text="ไม่พบจออีมูฯ — เปิด MuMu แล้วกด '🔄 สแกนจอ ADB'",
                bg=self.BG,
                fg=self.MUTED,
                font=("Segoe UI", 10),
                pady=24,
            ).pack()
            return

        for idx, dev in enumerate(devices, 1):
            row = tk.Frame(self.rows_frame, bg=self.ROW, padx=4, pady=5)
            row.pack(fill="x", pady=2, padx=2)

            var = tk.BooleanVar(value=True)
            tk.Checkbutton(
                row,
                variable=var,
                bg=self.ROW,
                selectcolor=self.BG,
                activebackground=self.ROW,
            ).pack(side="left", padx=(4, 8))

            tk.Label(row, text=f"#{idx} {dev}", width=16, anchor="w", bg=self.ROW, fg=self.FG, font=("Consolas", 9, "bold")).pack(side="left", padx=2)

            is_inj = dev in self.injected_set
            lbl_st = tk.Label(
                row,
                text="✓ ฉีดแล้ว" if is_inj else "ยังไม่ฉีด",
                width=12,
                anchor="w",
                bg=self.ROW,
                fg=self.GREEN if is_inj else self.MUTED,
                font=("Segoe UI", 9, "bold"),
            )
            lbl_st.pack(side="left", padx=2)

            lbl_ep = tk.Label(row, text="-", width=18, anchor="w", bg=self.ROW, fg=self.MUTED, font=("Consolas", 9))
            lbl_ep.pack(side="left", padx=2)

            lbl_ip = tk.Label(row, text="-", width=30, anchor="w", bg=self.ROW, fg=self.BLUE, font=("Consolas", 9))
            lbl_ip.pack(side="left", padx=2)

            lbl_conn = tk.Label(row, text="0", width=6, anchor="w", bg=self.ROW, fg=self.MUTED, font=("Consolas", 9))
            lbl_conn.pack(side="left", padx=2)

            btns = tk.Frame(row, bg=self.ROW)
            btns.pack(side="left", padx=2)
            self._btn(btns, "🔀 สลับ IP", lambda d=dev: self.rotate_one_async(d), "#0284c7", padx=7, pady=2).pack(side="left", padx=2)
            self._btn(btns, "🌐 เช็ค IP", lambda d=dev: self.check_ip_async(d), "#475569", padx=7, pady=2).pack(side="left", padx=2)
            self._btn(btns, "🧹 ล้าง", lambda d=dev: self.clear_one_async(d), "#991b1b", padx=7, pady=2).pack(side="left", padx=2)

            self.device_rows[dev] = {
                "var": var,
                "status": lbl_st,
                "endpoint": lbl_ep,
                "proxy": lbl_ip,
                "conn": lbl_conn,
            }

    # --- Async actions ---
    def scan_devices_async(self):
        self.log("[ADB] กำลังสแกนหาจอ MuMu...")

        def _work():
            devs = scan_mumu_devices(self.adb_cmd)
            self.log(f"[ADB] พบ {len(devs)} จอ: {', '.join(devs) if devs else 'ไม่มี'}")
            self.after(0, lambda: self._rebuild_device_rows(devs))

        threading.Thread(target=_work, daemon=True).start()

    def inject_selected_async(self):
        if self.busy:
            self.log("[WARN] กำลังทำงานอื่นอยู่ รอสักครู่...")
            return
        selected = [d for d, info in self.device_rows.items() if info["var"].get()]
        if not selected:
            messagebox.showwarning("แจ้งเตือน", "กรุณาติ๊กเลือกอย่างน้อย 1 จอ")
            return
        proxy_file = self.proxy_file_var.get().strip()
        if not proxy_file or not os.path.isfile(proxy_file):
            messagebox.showerror("ไม่พบไฟล์ Proxy", "กรุณาเลือกไฟล์ proxy.txt ก่อน")
            return

        self.busy = True
        split_on = bool(self.split_tunnel_var.get())
        self.log(f"[INJECT] เริ่มเปิด Bridge v5 ({'Split-Tunnel ON' if split_on else 'Full Proxy'}) และฉีด {len(selected)} จอ...")

        def _work():
            try:
                ports_map = self.bridge.start(selected, proxy_file, split_tunnel=split_on)
                self.log(f"[BRIDGE] เปิดสะพานสำเร็จ (v{self.bridge.bridge_version}, control={self.bridge.control_port})")

                def _inject_one(dev):
                    p = ports_map.get(dev)
                    if not p:
                        return dev, False, "-", "no port"
                    ok, mode_lbl, err = inject_tproxy_on_device(self.adb_cmd, dev, p)
                    return dev, ok, mode_lbl, err

                with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, len(selected))) as ex:
                    for dev, ok, mode_lbl, err in ex.map(_inject_one, selected):
                        if ok:
                            self.injected_set.add(dev)
                            self.log(f"[INJECT] ✓ {dev} ({mode_lbl}) พร้อมเข้าเกมเทสได้เลย!")
                            self.after(0, lambda d=dev, m=mode_lbl: self._set_row_state(d, "✓ ฉีดแล้ว", self.GREEN, m))
                        else:
                            self.log(f"[INJECT] ❌ {dev} ไม่สำเร็จ: {err}")
                            self.after(0, lambda d=dev: self._set_row_state(d, "⚠️ ไม่สำเร็จ", self.RED, "-"))
            except Exception as e:
                self.log(f"[ERROR] ฉีด Proxy ไม่สำเร็จ: {e}")
            finally:
                self.busy = False

        threading.Thread(target=_work, daemon=True).start()

    def _set_row_state(self, dev, st_text, st_color, endpoint_text):
        info = self.device_rows.get(dev)
        if not info:
            return
        info["status"].configure(text=st_text, fg=st_color)
        info["endpoint"].configure(text=endpoint_text)

    def rotate_one_async(self, dev):
        if not self.bridge.is_running():
            self.log("[WARN] ยังไม่ได้กดฉีด Proxy — กด '💉 ฉีด Proxy จอที่เลือก' ก่อนครับ")
            return
        if dev not in self.bridge.ports_map:
            self.log(f"[WARN] จอ {dev} ยังไม่ได้อยู่ใน Bridge — กดฉีดใหม่ครับ")
            return

        def _work():
            ok = self.bridge.rotate(dev)
            if ok:
                self.log(f"[ROTATE] 🔀 สั่งสลับ Proxy จอ {dev} แล้ว")
            else:
                self.log(f"[ROTATE] ⚠️ สลับ Proxy จอ {dev} ไม่สำเร็จ")

        threading.Thread(target=_work, daemon=True).start()

    def rotate_all_async(self):
        if not self.bridge.is_running():
            self.log("[WARN] ยังไม่ได้เปิด Bridge — กดฉีด Proxy ก่อนครับ")
            return

        def _work():
            ok = self.bridge.rotate("all")
            if ok:
                self.log("[ROTATE] 🔀 สั่งสลับ Proxy ทุกจอแล้ว!")

        threading.Thread(target=_work, daemon=True).start()

    def reset_bad_async(self):
        if not self.bridge.is_running():
            self.log("[WARN] ยังไม่ได้เปิด Bridge")
            return

        def _work():
            n = self.bridge.reset_bad()
            self.log(f"[RESET] ♻️ ดึง Proxy ที่พักกลับมาเป็นสำรองแล้ว ({n} IP)")

        threading.Thread(target=_work, daemon=True).start()

    def check_ip_async(self, dev):
        if not self.bridge.is_running() or dev not in self.bridge.ports_map:
            self.log(f"[CHECK] จอ {dev} ยังไม่ได้ฉีด Proxy")
            return
        self.log(f"[CHECK] กำลังเช็ค IP ขาออกของ {dev}...")

        def _work():
            ip = self.bridge.check_external_ip(dev)
            if ip:
                self.log(f"[CHECK] 🌐 {dev} ออกเน็ตด้วย IP จริง: {ip} ✓")
            else:
                self.log(f"[CHECK] ⚠️ {dev} เช็ค IP ไม่ผ่าน (ลองกด '🔀 สลับ IP' แล้วเช็คใหม่)")

        threading.Thread(target=_work, daemon=True).start()

    def clear_one_async(self, dev):
        def _work():
            ok = clear_tproxy_on_device(self.adb_cmd, dev)
            self.injected_set.discard(dev)
            self.log(f"[CLEAR] {'✓' if ok else '⚠️'} ล้าง Proxy ออกจาก {dev} แล้ว")
            self.after(0, lambda d=dev: self._set_row_state(d, "ล้างแล้ว", self.MUTED, "-"))

        threading.Thread(target=_work, daemon=True).start()

    def clear_all_async(self):
        targets = list(self.devices)
        self.log(f"[CLEAR] กำลังล้าง Proxy และหยุด Bridge ทั้งหมด ({len(targets)} จอ)...")

        def _work():
            self.bridge.stop()
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                list(ex.map(lambda d: clear_tproxy_on_device(self.adb_cmd, d), targets))
            self.injected_set.clear()
            for d in targets:
                self.after(0, lambda dev=d: self._set_row_state(dev, "ยังไม่ฉีด", self.MUTED, "-"))
            self.after(0, lambda: self.pool_info_var.set("● Proxy: หยุดทำงานแล้ว"))
            self.log("[CLEAR] ✓ ล้าง Proxy ทุกจอเรียบร้อย (กลับไปใช้เน็ตเครื่องปกติ)")

        threading.Thread(target=_work, daemon=True).start()

    def _poll_status_loop(self):
        if self.bridge.is_running():
            def _fetch():
                st = self.bridge.get_status()
                if not isinstance(st, dict):
                    return
                total = int(st.get("__total_pool__", self.bridge.total_pool) or self.bridge.total_pool)
                bad = int(st.get("__bad_proxies__", 0) or 0)
                used = sum(1 for k in st if not str(k).startswith("__"))
                spare = max(0, total - used - bad)
                blk = int(st.get("__blocked_conns__", 0) or 0)
                direct = int(st.get("__direct_conns__", 0) or 0)
                prx = int(st.get("__proxy_conns__", 0) or 0)

                bad_txt = f" | พัก {bad}" if bad > 0 else ""
                summary = f"● Proxy: ใช้ {used} | สำรอง {spare}/{total}{bad_txt}  (ตัดขยะ {blk} | ตรง {direct} | Proxy {prx})"
                color = self.BLUE if spare > 0 else self.ORANGE

                def _apply():
                    self.pool_info_var.set(summary)
                    self.lbl_pool.configure(fg=color)
                    for dev, row in self.device_rows.items():
                        dinfo = st.get(dev)
                        if isinstance(dinfo, dict):
                            row["proxy"].configure(text=str(dinfo.get("proxy", "-"))[:30])
                            row["conn"].configure(text=str(dinfo.get("active", 0)))

                self.after(0, _apply)

            threading.Thread(target=_fetch, daemon=True).start()
        self.after(1500, self._poll_status_loop)

    def on_closing(self):
        if self.injected_set:
            ans = messagebox.askyesnocancel(
                "ปิดโปรแกรม",
                "ต้องการ 'ล้าง Proxy ออกจากทุกจอ' ก่อนปิดโปรแกรมด้วยไหม?\n\n"
                "• Yes = ล้าง Proxy กลับเป็นเน็ตปกติ + ปิดโปรแกรม\n"
                "• No = ปิดแค่โปรแกรม (หมายเหตุ: ถ้าปิด Bridge จอที่ฉีดไว้จะออกเน็ตไม่ได้จนกว่าจะล้างหรือฉีดใหม่)",
            )
            if ans is None:
                return
            if ans:
                for d in list(self.injected_set):
                    try:
                        clear_tproxy_on_device(self.adb_cmd, d)
                    except Exception:
                        pass
        self.bridge.stop()
        self.destroy()


if __name__ == "__main__":
    app = ProxyInjectorApp()
    app.mainloop()
