#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LGR Emu ExpressVPN Switcher (Fixnet1 Auto-Recovery Tool)
- เฝ้าหน้าจออีมูฯ MuMu ทุกจอแบบเรียลไทม์ ตรวจจับป๊อปอัพ fixnet1 / fixnet / fixnetv3
- เมื่อจอไหนติด fixnet1 จะสลับเซิร์ฟเวอร์ ExpressVPN ในอีมูฯ (com.expressvpn.vpn) ของจอนั้นทันที
- รองรับทั้งโหมดเปลี่ยน Location อัตโนมัติ (สุ่ม/วนประเทศจากลิสต์หรือรายการในแอป) และโหมดตัด-ต่อใหม่ (Reconnect)
- สลับเสร็จพากลับเข้าเกม LINE Rangers (com.linecorp.LGRGS) พร้อมกด RETRY ให้อัตโนมัติ
"""

import concurrent.futures
import gc
import hashlib
import json
import os
import queue
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
import xml.etree.ElementTree as ET

import cv2
import numpy as np

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

APP_VERSION = "1.0.10"
CONFIG_PATH = os.path.join(BASE_DIR, "emu_expressvpn_config.json")
CREATION_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

GAME_PKG = "com.linecorp.LGRGS"
DEFAULT_EVPN_PKG = "com.expressvpn.vpn"

BASE_W, BASE_H = 960, 540
NET_SCALES = (0.75, 0.85, 1.0, 1.15, 1.25)

_OLD_DEFAULT_COUNTRIES_V1 = (
    "Singapore, Japan, Hong Kong, Taiwan, South Korea, "
    "Malaysia, Vietnam, Thailand, Indonesia, Philippines, Australia"
)

_OLD_DEFAULT_COUNTRIES_V2 = (
    "Albania, Algeria, Andorra, Argentina, Armenia, Austria, Azerbaijan, "
    "Bahamas, Bangladesh, Barbados, Belarus, Belgium, Belize, Bermuda, Bhutan, Bolivia, "
    "Bosnia and Herzegovina, Brazil, Brunei, Bulgaria, Cambodia, Cayman Islands, "
    "Chile, Colombia, Costa Rica, Croatia, Cyprus, Czechia, Denmark, "
    "Dominican Republic, Ecuador, Egypt, El Salvador, Estonia, Finland, "
    "Georgia, Ghana, Gibraltar, Greece, Greenland, Guatemala, Honduras, Hungary, "
    "Iceland, Indonesia, Ireland, Isle of Man, Israel, Jamaica, Jersey, Jordan, "
    "Kazakhstan, Kenya, Kyrgyzstan, Laos, Latvia, Lebanon, Liechtenstein, "
    "Lithuania, Luxembourg, Macau, Malaysia, Malta, Mexico, Moldova, Monaco, "
    "Mongolia, Montenegro, Morocco, Myanmar, Nepal, New Zealand, North Macedonia, "
    "Norway, Pakistan, Panama, Paraguay, Peru, Philippines, Poland, Portugal, "
    "Puerto Rico, Qatar, Romania, Serbia, Slovakia, Slovenia, South Africa, "
    "Spain, Sri Lanka, Sweden, Switzerland, Taiwan, Thailand, Trinidad and Tobago, "
    "Tunisia, Turkey, Ukraine, Uruguay, Uzbekistan, Venezuela, Vietnam"
)

# รายชื่อประเทศที่มีจริงบน ExpressVPN Android เกือบทุกเวอร์ชัน (ตัดประเทศกลุ่มย่อยที่มักขึ้น No Results ออก)
DEFAULT_COUNTRIES = (
    "Argentina, Australia, Austria, Belgium, Brazil, Bulgaria, Cambodia, Canada, "
    "Chile, Colombia, Costa Rica, Croatia, Cyprus, Czech Republic, Denmark, Egypt, "
    "Estonia, Finland, France, Georgia, Germany, Greece, Hong Kong, Hungary, "
    "Iceland, Indonesia, Ireland, Israel, Italy, Japan, Laos, Latvia, "
    "Lithuania, Luxembourg, Macau, Malaysia, Malta, Mexico, Moldova, Mongolia, "
    "Morocco, Netherlands, New Zealand, Norway, Philippines, Poland, Portugal, Romania, "
    "Serbia, Singapore, Slovakia, Slovenia, South Africa, South Korea, Spain, Sweden, "
    "Switzerland, Taiwan, Thailand, Turkey, Ukraine, United Kingdom, United States, Vietnam"
)


# ---------------------------------------------------------------------------
# ADB & Device Discovery
# ---------------------------------------------------------------------------
def _disable_console_quick_edit():
    """ปิด Windows Console QuickEdit Mode กันเผลอคลิกหน้าต่างดำแล้วค้างทั้งโปรแกรม"""
    if os.name != "nt":
        return
    try:
        import ctypes
        STD_INPUT_HANDLE = -10
        ENABLE_QUICK_EDIT_MODE = 0x0040
        ENABLE_EXTENDED_FLAGS = 0x0080
        h = ctypes.windll.kernel32.GetStdHandle(STD_INPUT_HANDLE)
        if not h or h == -1:
            return
        mode = ctypes.c_uint32()
        if ctypes.windll.kernel32.GetConsoleMode(h, ctypes.byref(mode)):
            new_mode = (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS
            ctypes.windll.kernel32.SetConsoleMode(h, new_mode)
    except Exception:
        pass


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


def adb_run(adb_cmd, device_id, args, timeout=10, binary=False):
    cmd = [adb_cmd]
    if device_id:
        cmd.extend(["-s", device_id])
    cmd.extend(args)
    kw = {"creationflags": CREATION_FLAGS}
    if not binary:
        kw.update({"text": True, "encoding": "utf-8", "errors": "replace"})
    return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, **kw)


_MUMU_MANAGER_CACHE = None
_MUMU_VFLAG_OK = {"ok": None}


def find_mumu_manager():
    global _MUMU_MANAGER_CACHE
    if _MUMU_MANAGER_CACHE and os.path.exists(_MUMU_MANAGER_CACHE):
        return _MUMU_MANAGER_CACHE
    candidates = [
        r"C:\Program Files\Netease\MuMu Player 12\shell\MuMuManager.exe",
        r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
        r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\MuMuManager.exe",
        r"C:\Program Files\Netease\MuMuPlayer\nx_main\MuMuManager.exe",
        r"D:\Program Files\Netease\MuMu Player 12\shell\MuMuManager.exe",
        r"D:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
        r"D:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\MuMuManager.exe",
        r"E:\Program Files\Netease\MuMu Player 12\shell\MuMuManager.exe",
    ]
    try:
        r = subprocess.run(
            ["wmic", "process", "where", "name like 'MuMu%'", "get", "ExecutablePath"],
            capture_output=True, text=True, timeout=6, check=False, creationflags=CREATION_FLAGS,
        )
        for ln in (r.stdout or "").splitlines():
            s = ln.strip()
            if s.lower().endswith(".exe") and os.path.exists(s):
                d = os.path.dirname(s)
                for r0 in (d, os.path.dirname(d)):
                    for sub in ("MuMuManager.exe", os.path.join("nx_main", "MuMuManager.exe"), os.path.join("shell", "MuMuManager.exe")):
                        cand = os.path.join(r0, sub)
                        if os.path.exists(cand):
                            candidates.insert(0, cand)
    except Exception:
        pass
    for p in candidates:
        if os.path.exists(p):
            _MUMU_MANAGER_CACHE = p
            return p
    return None


def mumu_running_adb_ports():
    mgr = find_mumu_manager()
    if not mgr:
        return []
    flags = ("-v", "--vmindex", "-vmindex")
    ok = _MUMU_VFLAG_OK.get("ok")
    if ok:
        flags = (ok,) + tuple(f for f in flags if f != ok)
    data = None
    for fl in flags:
        try:
            r = subprocess.run([mgr, "info", fl, "all"], capture_output=True, text=True, timeout=12, check=False, creationflags=CREATION_FLAGS)
            s = (r.stdout or "").strip()
            if "OVERVIEW:" in s and "USAGE:" in s:
                continue
            if s.startswith("{") or s.startswith("["):
                data = json.loads(s)
                _MUMU_VFLAG_OK["ok"] = fl
                break
        except Exception:
            pass
    if data is None:
        return []
    if isinstance(data, dict) and ("index" in data or "name" in data) and not any(str(k).isdigit() for k in data.keys()):
        items = [data]
    elif isinstance(data, dict):
        items = [v for v in data.values() if isinstance(v, dict)]
    elif isinstance(data, list):
        items = [v for v in data if isinstance(v, dict)]
    else:
        items = []
    ports = []
    for v in items:
        running = bool(
            v.get("is_process_started")
            or v.get("is_android_started")
            or str(v.get("player_state", "")).lower() in ("start_finished", "starting", "running")
        )
        if running and v.get("adb_port"):
            try:
                ports.append(int(v["adb_port"]))
            except Exception:
                pass
    return ports


def _device_adb_port(dev):
    if not dev:
        return None
    try:
        if dev.startswith("emulator-"):
            return int(dev.replace("emulator-", "")) + 1
        if dev.startswith("127.0.0.1:"):
            return int(dev.split(":", 1)[1])
    except ValueError:
        return None
    return None


def _read_vm_boot_id(adb_cmd, dev):
    try:
        r = adb_run(adb_cmd, dev, ["shell", "cat", "/proc/sys/kernel/random/boot_id"], timeout=3)
        bid = (r.stdout or "").strip()
        if bid and len(bid) >= 16:
            return bid
    except Exception:
        pass
    return None


def scan_mumu_devices(adb_cmd):
    """สแกนพอร์ต MuMu ทั้งหมด (5555-5755 เลขคี่ + MuMu12 16384+32*i + adb_port จาก MuMuManager) และกรองตัวซ้ำด้วย port + boot_id"""
    ports_set = set(range(5555, 5756, 2))
    for i in range(50):
        ports_set.add(16384 + 32 * i)
    for p in mumu_running_adb_ports():
        ports_set.add(p)

    def _probe(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.18):
                return port
        except OSError:
            return None

    open_ports = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=50) as ex:
        for p in ex.map(_probe, sorted(ports_set)):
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
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
            list(ex.map(_connect, open_ports))

    r = adb_run(adb_cmd, None, ["devices"], timeout=8)
    raw_devs = []
    for ln in (r.stdout or "").splitlines():
        parts = ln.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            raw_devs.append(parts[0])

    if not raw_devs:
        return []

    emu_list = [d for d in raw_devs if d.startswith("emulator-")]
    tcp_list = [d for d in raw_devs if d.startswith("127.0.0.1:")]
    boot_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(raw_devs))) as ex:
        futs = {ex.submit(_read_vm_boot_id, adb_cmd, d): d for d in raw_devs}
        for f, d in futs.items():
            boot_map[d] = f.result()

    emu_boots = {boot_map[d] for d in emu_list if boot_map.get(d)}
    emu_ports = {p for p in (_device_adb_port(d) for d in emu_list) if p is not None}
    orphan_tcp = [
        d for d in tcp_list
        if (_device_adb_port(d) not in emu_ports)
        and (not boot_map.get(d) or boot_map[d] not in emu_boots)
    ]

    if emu_list and not orphan_tcp:
        return sorted(emu_list, key=lambda d: (_device_adb_port(d) or 999999, d))

    if emu_list and tcp_list:
        need_ports = [
            _device_adb_port(d) for d in emu_list
            if _device_adb_port(d) is not None and f"127.0.0.1:{_device_adb_port(d)}" not in tcp_list
        ]
        if need_ports:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(need_ports))) as ex:
                list(ex.map(_connect, need_ports))
            r2 = adb_run(adb_cmd, None, ["devices"], timeout=8)
            raw_devs = [ln.strip().split()[0] for ln in (r2.stdout or "").splitlines() if len(ln.strip().split()) >= 2 and ln.strip().split()[1] == "device"]
            emu_list = [d for d in raw_devs if d.startswith("emulator-")]
            tcp_list = [d for d in raw_devs if d.startswith("127.0.0.1:")]
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(raw_devs))) as ex:
                futs = {ex.submit(_read_vm_boot_id, adb_cmd, d): d for d in raw_devs if d not in boot_map}
                for f, d in futs.items():
                    boot_map[d] = f.result()

    devs = []
    seen_boots = set()
    seen_ports = set()

    for d in sorted(tcp_list, key=lambda x: (0 if (_device_adb_port(x) or 999999) < 10000 else 1, _device_adb_port(x) or 999999, x)):
        bid = boot_map.get(d)
        p = _device_adb_port(d)
        if (bid and bid in seen_boots) or (p is not None and p in seen_ports):
            continue
        if bid:
            seen_boots.add(bid)
        if p is not None:
            seen_ports.add(p)
        devs.append(d)

    for d in sorted(emu_list, key=lambda x: (_device_adb_port(x) or 999999, x)):
        bid = boot_map.get(d)
        p = _device_adb_port(d)
        if (bid and bid in seen_boots) or (p is not None and p in seen_ports):
            continue
        if bid:
            seen_boots.add(bid)
        if p is not None:
            seen_ports.add(p)
        devs.append(d)

    return sorted(devs, key=lambda d: (_device_adb_port(d) or 999999, d))


# ---------------------------------------------------------------------------
# Screen Capture & Fixnet Detection (OpenCV)
# ---------------------------------------------------------------------------
def _decode_raw_screencap(buf):
    if not buf or len(buf) < 16 or buf[:4] == b"\x89PNG":
        return None
    try:
        w, h, _fmt = struct.unpack_from("<III", buf, 0)
        if not (16 <= w <= 8192 and 16 <= h <= 8192):
            return None
        need = w * h * 4
        if len(buf) >= 16 + need:
            off = 16
        elif len(buf) >= 12 + need:
            off = 12
        else:
            return None
        arr = np.frombuffer(buf, dtype=np.uint8, count=need, offset=off).reshape((h, w, 4))
        return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    except Exception:
        return None


def capture_bgr(adb_cmd, device_id, need_bgr=True):
    """จับหน้าจออีมูฯ (ลอง raw screencap ก่อน ลดภาระ PNG บน 17 จอ) คืน (bgr_orig, gray_960x540, orig_w, orig_h)"""
    r = adb_run(adb_cmd, device_id, ["exec-out", "screencap"], timeout=12, binary=True)
    raw = r.stdout or b""
    bgr = _decode_raw_screencap(raw) if len(raw) >= 128 else None
    if bgr is None:
        r2 = adb_run(adb_cmd, device_id, ["exec-out", "screencap", "-p"], timeout=12, binary=True)
        raw2 = r2.stdout or b""
        if len(raw2) >= 128:
            arr = np.frombuffer(raw2, np.uint8)
            bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        return None, None, 0, 0

    oh, ow = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    if (ow, oh) != (BASE_W, BASE_H):
        interp = cv2.INTER_AREA if (ow * oh > BASE_W * BASE_H) else cv2.INTER_LINEAR
        gray_norm = cv2.resize(gray, (BASE_W, BASE_H), interpolation=interp)
    else:
        gray_norm = gray
    return (bgr if need_bgr else None), gray_norm, ow, oh


class TemplateMatcher:
    def __init__(self):
        self._cache = {}
        self._scale_cache = {}

    def _get(self, rel_path):
        if rel_path not in self._cache:
            full = rel_path if os.path.isabs(rel_path) else os.path.join(BASE_DIR, rel_path)
            img = cv2.imread(os.path.normpath(full), cv2.IMREAD_GRAYSCALE) if os.path.isfile(full) else None
            self._cache[rel_path] = img
        return self._cache[rel_path]

    def match(self, gray_norm, device_id, rel_path, threshold=0.80):
        tmpl0 = self._get(rel_path)
        if gray_norm is None or tmpl0 is None:
            return None

        remembered = self._scale_cache.get(device_id)
        scales = (remembered,) if remembered is not None else NET_SCALES

        def _scan(scale_list):
            best = None
            for sc in scale_list:
                if abs(sc - 1.0) < 1e-6:
                    t = tmpl0
                else:
                    interp = cv2.INTER_AREA if sc < 1.0 else cv2.INTER_CUBIC
                    t = cv2.resize(tmpl0, None, fx=sc, fy=sc, interpolation=interp)
                th, tw = t.shape[:2]
                if gray_norm.shape[0] < th or gray_norm.shape[1] < tw:
                    continue
                res = cv2.matchTemplate(gray_norm, t, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, max_loc = cv2.minMaxLoc(res)
                if best is None or max_val > best[0]:
                    best = (float(max_val), max_loc[0] + tw // 2, max_loc[1] + th // 2, sc)
            return best

        best = _scan(scales)
        if (best is None or best[0] < threshold) and remembered is not None:
            best = _scan(NET_SCALES)
        if best and best[0] >= threshold:
            self._scale_cache[device_id] = best[3]
            return best
        return None


def norm_to_device_xy(nx, ny, orig_w, orig_h):
    if orig_w <= 0 or orig_h <= 0:
        return int(nx), int(ny)
    return int(round(nx * orig_w / float(BASE_W))), int(round(ny * orig_h / float(BASE_H)))


# ---------------------------------------------------------------------------
# ExpressVPN In-Emulator Controller (UIAutomator + Color + Coordinate Fallback)
# ---------------------------------------------------------------------------
def detect_expressvpn_pkg(adb_cmd, device_id):
    r = adb_run(adb_cmd, device_id, ["shell", "pm", "list", "packages", "expressvpn"], timeout=6)
    for ln in (r.stdout or "").splitlines():
        s = ln.strip()
        if s.startswith("package:"):
            pkg = s.split(":", 1)[1].strip()
            if pkg:
                return pkg
    return DEFAULT_EVPN_PKG


def get_foreground_package(adb_cmd, device_id):
    r = adb_run(adb_cmd, device_id, ["shell", "dumpsys", "window", "windows"], timeout=6)
    txt = r.stdout or ""
    for pat in (r"mCurrentFocus=Window\{[^\s]+\s+\w+\s+([^/\}\s]+)", r"mFocusedApp=AppWindowToken\{[^\s]+\s+token=Token\{[^\s]+\s+ActivityRecord\{[^\s]+\s+\w+\s+([^/\s]+)"):
        m = re.search(pat, txt)
        if m:
            return m.group(1).strip()
    r2 = adb_run(adb_cmd, device_id, ["shell", "dumpsys", "activity", "activities"], timeout=6)
    m2 = re.search(r"mResumedActivity:.*?\s([a-zA-Z0-9_.]+)/", r2.stdout or "")
    if m2:
        return m2.group(1).strip()
    return ""


def is_android_vpn_up(adb_cmd, device_id):
    """เช็คว่ามี VPN tunnel ใช้งานจริง (มี route tun/ppp/wg หรือ dumpsys VPN CONNECTED)"""
    r = adb_run(
        adb_cmd,
        device_id,
        ["shell", "ip route show table all 2>/dev/null | grep -m1 -E 'dev (tun|ppp|wg)[0-9]+' || true"],
        timeout=5,
    )
    if re.search(r"\bdev\s+(tun|ppp|wg)\d+\b", r.stdout or ""):
        return True
    r2 = adb_run(
        adb_cmd,
        device_id,
        ["shell", "dumpsys connectivity 2>/dev/null | grep -m1 -E 'type: VPN.*state: CONNECTED|VPN CONNECTED|NetworkAgentInfo.*VPN.*CONNECTED' || true"],
        timeout=6,
    )
    return bool((r2.stdout or "").strip())


def get_device_ip_fast(adb_cmd, device_id):
    """เช็ค IP ขาออกจากข้างในอีมูฯ แบบเร็ว (กันค้าง: timeout 2 วิ)"""
    cmd = (
        "(curl -sk --max-time 2 http://api.ipify.org 2>/dev/null "
        "|| timeout 2 toybox wget -q -O - http://api.ipify.org 2>/dev/null "
        "|| wget -T 2 -q -O - http://api.ipify.org 2>/dev/null "
        "|| true)"
    )
    r = adb_run(adb_cmd, device_id, ["shell", cmd], timeout=4)
    m = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", r.stdout or "")
    return m.group(1) if m else None


_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def parse_bounds(s):
    m = _BOUNDS_RE.search(s or "")
    if not m:
        return None
    x1, y1, x2, y2 = map(int, m.groups())
    return x1, y1, x2, y2


def _parse_uiautomator_xml(xml_txt):
    idx = (xml_txt or "").find("<hierarchy")
    if idx < 0:
        return []
    nodes = []
    try:
        root = ET.fromstring(xml_txt[idx:])
        for el in root.iter("node"):
            b = parse_bounds(el.attrib.get("bounds", ""))
            if not b:
                continue
            x1, y1, x2, y2 = b
            nodes.append({
                "text": (el.attrib.get("text") or "").strip(),
                "desc": (el.attrib.get("content-desc") or "").strip(),
                "res_id": (el.attrib.get("resource-id") or "").strip(),
                "cls": (el.attrib.get("class") or "").strip(),
                "pkg": (el.attrib.get("package") or "").strip(),
                "clickable": el.attrib.get("clickable") == "true",
                "enabled": el.attrib.get("enabled") != "false",
                "bounds": b,
                "w": max(0, x2 - x1),
                "h": max(0, y2 - y1),
                "cx": (x1 + x2) // 2,
                "cy": (y1 + y2) // 2,
            })
    except Exception:
        return []
    return nodes


def dump_ui_nodes(adb_cmd, device_id):
    """ดึงหน้าต่าง XML UIAutomator จากอีมูฯ (ใช้ --compressed ก่อนเพื่อกันค้าง animation จุดกระพริบ)"""
    cmds = (
        "rm -f /data/local/tmp/evpn_ui.xml; uiautomator dump --compressed /data/local/tmp/evpn_ui.xml >/dev/null 2>&1 && cat /data/local/tmp/evpn_ui.xml",
        "rm -f /data/local/tmp/evpn_ui.xml; uiautomator dump /data/local/tmp/evpn_ui.xml >/dev/null 2>&1 && cat /data/local/tmp/evpn_ui.xml",
    )
    for i, cmd in enumerate(cmds):
        out = adb_run(adb_cmd, device_id, ["shell", cmd], timeout=10)
        nodes = _parse_uiautomator_xml(out.stdout or "")
        if nodes:
            return nodes
        if i == 0:
            time.sleep(0.25)
    return []


def find_node(nodes, text_pats=None, desc_pats=None, id_pats=None, clickable_only=False):
    for n in nodes:
        if clickable_only and not n["clickable"]:
            continue
        txt = n["text"].lower()
        dsc = n["desc"].lower()
        rid = n["res_id"].lower()
        if text_pats and any(p in txt for p in text_pats):
            return n
        if desc_pats and any(p in dsc for p in desc_pats):
            return n
        if id_pats and any(p in rid for p in id_pats):
            return n
    return None


def analyze_evpn_nodes(nodes):
    """วิเคราะห์สถานะ, IP, Location ปัจจุบัน และปุ่มสำคัญจาก UI nodes (กันคำว่า Time Protected หลอก)"""
    all_texts = [f"{n['text']} {n['desc']}".strip() for n in nodes if n["text"] or n["desc"]]
    joined = " | ".join(all_texts).lower()
    cleaned = re.sub(r"\btime protected\b", " ", joined)

    state = "unknown"
    if any(w in cleaned for w in ("unprotected", "not connected", "disconnected", "unable to connect")):
        state = "disconnected"
    elif any(w in cleaned for w in ("disconnecting", "connecting", "reconnecting")):
        state = "transitioning"
    elif re.search(r"(?<!un)\bprotected\b|(?<!not )(?<!dis)\bconnected\b", cleaned):
        state = "connected"

    ip_found = None
    loc_text = None
    for t in all_texts:
        m = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", t)
        if m:
            if not ip_found:
                ip_found = m.group(1)
            continue
        tl = t.lower()
        if not loc_text and any(k in tl for k in (
            "fastest location", "smart location", "selected location", "recent location",
            "singapore", "japan", "hong kong", "taiwan", "korea", "malaysia",
            "vietnam", "thailand", "indonesia", "philippines", "australia",
            "united states", "united kingdom", "germany", "france", "canada", "netherlands",
        )):
            loc_text = t

    return state, ip_found, loc_text


def handle_android_vpn_permission(adb_cmd, device_id, nodes=None):
    if nodes is None:
        nodes = dump_ui_nodes(adb_cmd, device_id)
    ok_btn = find_node(
        nodes,
        id_pats=("android:id/button1",),
        text_pats=("ok", "allow", "ตกลง", "อนุญาต"),
        clickable_only=True,
    )
    if ok_btn and any(
        any(w in f"{n['text']} {n['desc']}".lower() for w in ("connection request", "vpn", "monitor network", "การเชื่อมต่อ"))
        for n in nodes
    ):
        adb_run(adb_cmd, device_id, ["shell", "input", "tap", str(ok_btn["cx"]), str(ok_btn["cy"])], timeout=5)
        return True
    return False


def get_screen_dims(adb_cmd, device_id):
    bgr, _, ow, oh = capture_bgr(adb_cmd, device_id)
    if ow > 0 and oh > 0:
        return ow, oh, bgr
    r = adb_run(adb_cmd, device_id, ["shell", "wm", "size"], timeout=5)
    m = re.search(r"(\d+)x(\d+)", r.stdout or "")
    if m:
        return int(m.group(1)), int(m.group(2)), None
    return BASE_W, BASE_H, None


def find_power_button_xy(nodes, w, h):
    btn = find_node(
        nodes,
        desc_pats=("connect", "disconnect", "power", "turn on", "turn off"),
        id_pats=("connect", "power", "vpn_button", "toggle", "status_button"),
        clickable_only=True,
    )
    if btn and 0.38 * w <= btn["cx"] <= 0.62 * w and 0.35 * h <= btn["cy"] <= 0.56 * h:
        return btn["cx"], btn["cy"], "uiautomator"

    # หาปุ่มกลมขนาดใหญ่ตรงกลางเหนือการ์ด Location (ไม่เอา FrameLayout เต็มจอ)
    cands = [
        n for n in nodes
        if n["clickable"]
        and 0.38 * w <= n["cx"] <= 0.62 * w
        and 0.35 * h <= n["cy"] <= 0.56 * h
        and 0.08 * min(w, h) <= min(n["w"], n["h"])
        and n["w"] <= 0.35 * w
    ]
    if cands:
        cands.sort(key=lambda n: n["w"] * n["h"], reverse=True)
        return cands[0]["cx"], cands[0]["cy"], "bounds-center"

    return int(w * 0.50), int(h * 0.45), "ratio-fallback"


def find_location_card_xy(nodes, w, h):
    card = find_node(
        nodes,
        text_pats=("fastest location", "smart location", "selected location", "recent location"),
        desc_pats=("location", "server", "country"),
        id_pats=("location", "selected_location", "server"),
    )
    if card and 0.52 * h <= card["cy"] <= 0.85 * h:
        return card["cx"], card["cy"], "uiautomator"

    cands = [
        n for n in nodes
        if n["clickable"]
        and 0.20 * w <= n["cx"] <= 0.80 * w
        and 0.56 * h <= n["cy"] <= 0.80 * h
        and n["w"] >= 0.22 * w
    ]
    if cands:
        cands.sort(key=lambda n: n["w"] * n["h"], reverse=True)
        return cands[0]["cx"], cands[0]["cy"], "bounds-card"

    return int(w * 0.50), int(h * 0.62), "ratio-fallback"


def _evpn_chevron_xy(w, h):
    """ตำแหน่งปุ่มลูกศร '>' ด้านขวาของการ์ด Location (วัดจากหน้าจอ ExpressVPN landscape 960x540)"""
    return int(w * 0.67), int(h * 0.62)


def _evpn_state_by_color(bgr):
    """สำรองกรณี UIAutomator อ่าน text ไม่ได้: ตรวจพิกเซลสีเขียว/ชมพูของแถบ Unprotected/Protected"""
    if bgr is None:
        return "unknown"
    h, w = bgr.shape[:2]
    # pill บนกลาง (~x=0.42..0.58, y=0.10..0.15 ในหน้าจอ Android)
    roi = bgr[int(h * 0.10):int(h * 0.15), int(w * 0.42):int(w * 0.58)]
    if roi.size == 0:
        return "unknown"
    b = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    r = roi[:, :, 2].astype(np.int16)
    total = float(roi.shape[0] * roi.shape[1])
    pink_frac = float(np.sum((r > g + 35) & (r > 150))) / total
    green_frac = float(np.sum((g > r + 25) & (g > 130))) / total
    if pink_frac >= 0.08 and pink_frac > green_frac:
        return "disconnected"
    if green_frac >= 0.08 and green_frac > pink_frac:
        return "connected"
    mb, mg, mr = float(np.mean(b)), float(np.mean(g)), float(np.mean(r))
    if mg > mr + 20 and mg > mb + 5:
        return "connected"
    if mr > mg + 25:
        return "disconnected"
    return "unknown"


def _is_evpn_main_screen(bgr, nodes=None):
    """ตรวจว่ายังอยู่หน้าแรก ExpressVPN (ที่มีการ์ด Time Protected / Unprotected / แผนที่โลก) หรือเข้าหน้า Picker แล้ว"""
    if nodes:
        txt = " | ".join(f"{n['text']} {n['desc']}" for n in nodes if n["text"] or n["desc"]).lower()
        if any(k in txt for k in ("all locations", "recommended", "search location", "recent locations", "vpn locations")):
            return False
        if any(k in txt for k in ("time protected", "unprotected", "fastest location", "smart location", "add-ons")):
            return True
    if bgr is not None:
        h, w = bgr.shape[:2]
        # แถบสถานะสีชมพู/เขียว + พื้นหลังน้ำเงินเข้มด้านข้างแผนที่ มีเฉพาะหน้าแรก ExpressVPN
        if _evpn_state_by_color(bgr) in ("connected", "disconnected"):
            return True
        flank = bgr[int(h * 0.20):int(h * 0.30), int(w * 0.06):int(w * 0.18)]
        if flank.size > 0:
            mb, mg, mr = float(np.mean(flank[:, :, 0])), float(np.mean(flank[:, :, 1])), float(np.mean(flank[:, :, 2]))
            if mb > mr + 20 and mb < 90 and mr < 35:
                return True
    return False


_REGION_HEADERS = {
    "asia pacific", "americas", "europe", "middle east and africa", "middle east & africa",
    "all locations", "recommended", "recent locations", "vpn locations", "smart location",
}


def _is_evpn_search_screen(nodes):
    """ตรวจว่ากำลังอยู่หน้าช่อง Search ของ ExpressVPN หรือไม่"""
    for n in (nodes or []):
        cls = (n.get("cls") or "").lower()
        rid = (n.get("res_id") or "").lower()
        txt = (n.get("text") or "").lower()
        if "edittext" in cls or "search_src_text" in rid or "no results" in txt:
            return True
    return False


class ExpressVpnController:
    def __init__(self, adb_cmd, log_fn, matcher):
        self.adb_cmd = adb_cmd
        self.log = log_fn
        self.matcher = matcher
        self._pkg_cache = {}
        self._last_country = {}
        self._country_idx = {}
        self._dev_locks = {}
        self._pool_lock = threading.Lock()
        self._active_countries = {}   # device_id -> country (lowercase) ห้ามสองจอถือประเทศซ้ำกันเด็ดขาด
        self._bad_countries = {}      # country_lower -> expire_ts (90s หลังเด้ง fixnet)
        self._unsupported_countries = set()
        self._discovered_countries = []  # ประเทศที่มีจริงที่สแกนเจอจาก All Locations ของแอป
        try:
            host = socket.gethostname() or "host"
        except Exception:
            host = "host"
        self._host_seed = int(hashlib.sha1(host.encode("utf-8")).hexdigest(), 16)

    def lock_for(self, device_id):
        if device_id not in self._dev_locks:
            self._dev_locks[device_id] = threading.Lock()
        return self._dev_locks[device_id]

    def pkg_for(self, device_id):
        if device_id not in self._pkg_cache:
            self._pkg_cache[device_id] = detect_expressvpn_pkg(self.adb_cmd, device_id)
        return self._pkg_cache[device_id]

    def launch_app(self, device_id, pkg, force_reset=False, wait_ready=False):
        if force_reset:
            adb_run(self.adb_cmd, device_id, ["shell", "am", "force-stop", pkg], timeout=6)
            time.sleep(0.5)
        adb_run(
            self.adb_cmd,
            device_id,
            ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=8,
        )
        if wait_ready or force_reset:
            time.sleep(1.3)
            deadline = time.time() + 5.5
            while time.time() < deadline:
                nodes_r = dump_ui_nodes(self.adb_cmd, device_id)
                _, _, bgr_r = get_screen_dims(self.adb_cmd, device_id)
                if _is_evpn_main_screen(bgr_r, nodes_r):
                    break
                if len(nodes_r) >= 4 and any(n.get("pkg") == pkg for n in nodes_r):
                    break
                time.sleep(0.6)

    def return_to_game(self, device_id, restart_game=False, auto_retry=True):
        if restart_game:
            adb_run(self.adb_cmd, device_id, ["shell", "am", "force-stop", GAME_PKG], timeout=6)
            time.sleep(0.5)
        adb_run(
            self.adb_cmd,
            device_id,
            ["shell", "monkey", "-p", GAME_PKG, "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=8,
        )
        time.sleep(1.2)
        if auto_retry and not restart_game:
            _, gray, ow, oh = capture_bgr(self.adb_cmd, device_id)
            if gray is not None:
                for tpl in ("img/fixnet1.png", "img/fixnet.png", "img/fixnet-tiket.png", "img/fixnetv3.png"):
                    hit = self.matcher.match(gray, device_id, tpl, threshold=0.80)
                    if hit:
                        _, nx, ny, _ = hit
                        tx, ty = norm_to_device_xy(nx, ny, ow, oh)
                        adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(tx), str(ty)], timeout=5)
                        self.log(f"[{device_id}] [GAME] กดปุ่ม RETRY ({os.path.basename(tpl)}) หลังสลับ VPN แล้ว ({tx}, {ty})")
                        break

    def read_device_vpn_status(self, device_id):
        tun_up = is_android_vpn_up(self.adb_cmd, device_id)
        fg = get_foreground_package(self.adb_cmd, device_id)
        pkg = self.pkg_for(device_id)
        state = "connected" if tun_up else "disconnected"
        ip_found = None
        loc_text = None
        if fg == pkg:
            nodes = dump_ui_nodes(self.adb_cmd, device_id)
            ui_state, ip_found, loc_text = analyze_evpn_nodes(nodes)
            if ui_state != "unknown":
                state = ui_state
        return state, tun_up, ip_found, loc_text

    def _claim_country(self, device_id, country_name):
        if not country_name:
            return
        with self._pool_lock:
            self._active_countries[device_id] = country_name.strip().lower()
            self._last_country[device_id] = country_name.strip()

    def _clear_evpn_search_box(self, device_id, w, h, nodes):
        """ล้างข้อความค้างในช่อง Search ExpressVPN ก่อนพิมพ์ค้นหา ป้องกันคำต่อกันเป็น ParaguayLuxembourg"""
        ed = None
        for n in (nodes or []):
            cls = (n.get("cls") or "").lower()
            rid = (n.get("res_id") or "").lower()
            if "edittext" in cls or "search_src_text" in rid or "search_plate" in rid:
                ed = n
                break
        txt = (ed.get("text") or "").strip() if ed else ""
        has_real_txt = bool(txt and txt.lower() not in ("search", "search locations", "ค้นหา"))
        clear_btn = find_node(
            nodes or [],
            id_pats=("clear", "search_close", "close_btn"),
            desc_pats=("clear", "close"),
            clickable_only=True,
        )
        if clear_btn and clear_btn["cy"] <= 0.18 * h and clear_btn["cx"] >= 0.70 * w:
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(clear_btn["cx"]), str(clear_btn["cy"])], timeout=5)
            time.sleep(0.3)
        elif has_real_txt:
            # ปุ่ม '×' มุมขวาบนของแถบ Search (จากภาพ: ~0.93*W, 0.09*H)
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(int(w * 0.93)), str(int(h * 0.09))], timeout=5)
            time.sleep(0.3)
        # เผื่อยังมีข้อความเหลือ -> โฟกัสช่องค้นหาแล้วยิง MOVE_END + DEL 24 ครั้ง
        nodes_chk = dump_ui_nodes(self.adb_cmd, device_id)
        ed2 = next((n for n in nodes_chk if "edittext" in n["cls"].lower() or "search_src_text" in n["res_id"].lower()), ed)
        txt2 = (ed2.get("text") or "").strip() if ed2 else ""
        if txt2 and txt2.lower() not in ("search", "search locations", "ค้นหา"):
            if ed2:
                adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(ed2["cx"]), str(ed2["cy"])], timeout=5)
                time.sleep(0.2)
            dels = " ".join(["67"] * max(16, len(txt2) + 4))
            adb_run(self.adb_cmd, device_id, ["shell", f"input keyevent 123; input keyevent {dels}"], timeout=6)
            time.sleep(0.25)

    def _exit_evpn_search(self, device_id, w, h, nodes=None):
        """กดลูกศร '←' หรือ Back เพื่อออกจากหน้า Search กลับไปหน้า Location Picker ปกติ"""
        cur = nodes if nodes is not None else dump_ui_nodes(self.adb_cmd, device_id)
        if not _is_evpn_search_screen(cur):
            return cur
        back_btn = find_node(cur, desc_pats=("navigate up", "back", "collapse"), id_pats=("back", "navigate", "up"), clickable_only=True)
        if back_btn and back_btn["cy"] <= 0.18 * h and back_btn["cx"] <= 0.20 * w:
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(back_btn["cx"]), str(back_btn["cy"])], timeout=5)
        else:
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(int(w * 0.065)), str(int(h * 0.09))], timeout=5)
        time.sleep(0.45)
        cur2 = dump_ui_nodes(self.adb_cmd, device_id)
        if _is_evpn_search_screen(cur2):
            adb_run(self.adb_cmd, device_id, ["shell", "input", "keyevent", "4"], timeout=4)
            time.sleep(0.45)
            cur2 = dump_ui_nodes(self.adb_cmd, device_id)
        return cur2

    def scan_available_countries(self, device_id):
        """เปิด ExpressVPN หน้า All Locations เพื่อดึงรายชื่อประเทศที่มีจริงในแอป"""
        pkg = self.pkg_for(device_id)
        self.launch_app(device_id, pkg, force_reset=True, wait_ready=True)
        w, h, bgr = get_screen_dims(self.adb_cmd, device_id)
        nodes = dump_ui_nodes(self.adb_cmd, device_id)

        if _is_evpn_search_screen(nodes):
            nodes = self._exit_evpn_search(device_id, w, h, nodes)
            _, _, bgr = get_screen_dims(self.adb_cmd, device_id)

        if _is_evpn_main_screen(bgr, nodes):
            loc_x, loc_y, _ = find_location_card_xy(nodes, w, h)
            chev_x, chev_y = _evpn_chevron_xy(w, h)
            for tx, ty in ((loc_x, loc_y), (chev_x, chev_y), (int(w * 0.50), int(h * 0.62))):
                adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(tx), str(ty)], timeout=5)
                time.sleep(1.0)
                _, _, bgr2 = get_screen_dims(self.adb_cmd, device_id)
                nodes2 = dump_ui_nodes(self.adb_cmd, device_id)
                if not _is_evpn_main_screen(bgr2, nodes2):
                    nodes = nodes2
                    break

        all_tab = find_node(nodes, text_pats=("all locations", "all"), desc_pats=("all locations",))
        if all_tab and all_tab["cy"] <= 0.28 * h:
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(all_tab["cx"]), str(all_tab["cy"])], timeout=5)
            time.sleep(0.7)
            nodes = dump_ui_nodes(self.adb_cmd, device_id)

        found = []
        seen = set()

        def _harvest(nd_list):
            for n in nd_list:
                if not n["clickable"] or not (0.20 * h <= n["cy"] <= 0.90 * h) or n["w"] < 0.25 * w:
                    continue
                lbl = (n["text"] or n["desc"] or "").strip()
                if not lbl:
                    continue
                base = lbl.split(" - ")[0].split("\n")[0].strip()
                bl = base.lower()
                if not base or bl in _REGION_HEADERS or "fastest" in bl or "smart" in bl or "search" in bl or "no results" in bl:
                    continue
                if len(base) <= 32 and bl not in seen:
                    seen.add(bl)
                    found.append(base)

        # ถ้าเจอหัวข้อทวีป ให้ลองกดขยายก่อน แล้วเลื่อนเก็บรายชื่อประเทศจริง
        for reg_name in ("asia pacific", "europe", "americas", "middle east"):
            rn = find_node(nodes, text_pats=(reg_name,), desc_pats=(reg_name,))
            if rn and 0.18 * h <= rn["cy"] <= 0.85 * h:
                adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(rn["cx"]), str(rn["cy"])], timeout=5)
                time.sleep(0.5)

        for _ in range(6):
            cur = dump_ui_nodes(self.adb_cmd, device_id)
            _harvest(cur)
            adb_run(
                self.adb_cmd,
                device_id,
                ["shell", "input", "swipe", str(int(w * 0.5)), str(int(h * 0.78)), str(int(w * 0.5)), str(int(h * 0.22)), "260"],
                timeout=5,
            )
            time.sleep(0.35)

        if found:
            with self._pool_lock:
                self._discovered_countries = list(found)
        return found

    def _pick_country(self, device_id, country_list, random_pick=True):
        """เลือกประเทศให้จอนี้โดย 'ห้ามซ้ำกับจออื่นที่กำลังใช้อยู่' และเว้นประเทศที่เพิ่งเด้ง fixnet"""
        pool = []
        seen_c = set()
        src_list = country_list if country_list else (self._discovered_countries or [c.strip() for c in DEFAULT_COUNTRIES.split(",")])
        if self._discovered_countries:
            disc_low = {c.lower() for c in self._discovered_countries}
            filtered = [c for c in src_list if c.strip().lower() in disc_low]
            if filtered:
                src_list = filtered
        for c in (src_list or []):
            s = c.strip()
            if s and s.lower() not in seen_c:
                seen_c.add(s.lower())
                pool.append(s)
        if not pool:
            return None

        now = time.time()
        with self._pool_lock:
            # เคลียร์ bad ที่หมดอายุแล้ว + เอาประเทศเดิมของจอนี้ออกไปพักชั่วคราว 90 วิ
            self._bad_countries = {k: exp for k, exp in self._bad_countries.items() if exp > now}
            last = (self._last_country.get(device_id) or "").strip()
            if last:
                self._bad_countries[last.lower()] = now + 90.0

            used_by_others = {
                cname for d, cname in self._active_countries.items()
                if d != device_id and cname
            }

            # หมุน list ตาม hostname ให้คนละเครื่อง PC เริ่มคนละโซนประเทศ
            n = len(pool)
            off = self._host_seed % n
            rotated_pool = pool[off:] + pool[:off]

            # ลำดับความสำคัญ:
            # 1) ไม่ซ้ำจออื่น + ไม่ติด bad/unsupported + ไม่ใช่ประเทศล่าสุดของจอนี้
            # 2) ไม่ซ้ำจออื่น + ไม่ติด unsupported (ยอมใช้ตัวเก่าที่พักไว้ถ้าประเทศใกล้หมด)
            # 3) ไม่ติด unsupported ใดๆ (เฉพาะกรณีจำนวนจอมากกว่าจำนวนประเทศทั้งหมด)
            tier1 = [
                c for c in rotated_pool
                if c.lower() not in used_by_others
                and c.lower() not in self._unsupported_countries
                and c.lower() not in self._bad_countries
                and c.lower() != last.lower()
            ]
            tier2 = [
                c for c in rotated_pool
                if c.lower() not in used_by_others
                and c.lower() not in self._unsupported_countries
                and c.lower() != last.lower()
            ]
            tier3 = [
                c for c in rotated_pool
                if c.lower() not in used_by_others
                and c.lower() not in self._unsupported_countries
            ]
            tier4 = [c for c in rotated_pool if c.lower() != last.lower()] or rotated_pool
            cands = tier1 or tier2 or tier3 or tier4

            if random_pick:
                choice = random.choice(cands)
            else:
                idx = self._country_idx.get(device_id, 0) % len(cands)
                choice = cands[idx]
                self._country_idx[device_id] = idx + 1

            self._active_countries[device_id] = choice.lower()
            self._last_country[device_id] = choice
            return choice

    def _tap_city_subrow_if_open(self, device_id, w, h, parent_label):
        """ถ้ากดประเทศแล้วเปิดหน้ารายชื่อเมืองย่อย ให้จิ้มเมืองแรกให้อัตโนมัติ"""
        time.sleep(0.6)
        n_sub = dump_ui_nodes(self.adb_cmd, device_id)
        if not n_sub:
            return parent_label
        if _is_evpn_main_screen(None, n_sub) or find_node(n_sub, text_pats=("connecting", "protected")):
            return parent_label
        # ถ้ายังอยู่หน้า All Locations/Recommended ปกติ (เห็นแท็บ All Locations) ไม่ใช่หน้าเมืองย่อย
        if find_node(n_sub, text_pats=("all locations",), desc_pats=("all locations",)):
            return parent_label
        sub_rows = [
            n for n in n_sub
            if n["clickable"]
            and 0.18 * h <= n["cy"] <= 0.85 * h
            and n["w"] >= 0.28 * w
            and "edittext" not in n["cls"].lower()
            and (n["text"] or n["desc"]).strip().lower() not in _REGION_HEADERS
        ]
        if sub_rows and len(sub_rows) <= 15:
            sub_rows.sort(key=lambda n: n["cy"])
            first_txt = (sub_rows[0]["text"] or sub_rows[0]["desc"] or "").strip()
            if first_txt and first_txt.lower() != (parent_label or "").strip().lower():
                adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(sub_rows[0]["cx"]), str(sub_rows[0]["cy"])], timeout=5)
                return first_txt
        return parent_label

    def _pick_location_in_picker(self, device_id, w, h, target_country=None, nodes=None, bgr=None):
        """เลือกประเทศ/เซิร์ฟเวอร์ในหน้า Location Picker ของ ExpressVPN Android (ไม่ให้ซ้ำจออื่น)"""
        if nodes is None:
            time.sleep(0.8)
            nodes = dump_ui_nodes(self.adb_cmd, device_id)
        if bgr is None:
            _, _, bgr = get_screen_dims(self.adb_cmd, device_id)

        # ถ้ายังค้างหน้าแรก ExpressVPN (ไม่ได้เข้าหน้า Location Picker จริง) ห้ามกดแถวมั่วตรงกลาง
        if _is_evpn_main_screen(bgr, nodes):
            return None

        # 1) ถ้ามีเป้าหมายประเทศและเจอปุ่ม/ช่อง Search -> ล้างข้อความเก่าให้เกลี้ยงก่อนพิมพ์ค้นหา
        if target_country:
            search_node = find_node(
                nodes,
                desc_pats=("search",),
                text_pats=("search",),
                id_pats=("search", "menu_search", "filter", "search_src_text"),
                clickable_only=False,
            )
            if not search_node and _is_evpn_search_screen(nodes):
                search_node = next(
                    (n for n in nodes if "edittext" in n["cls"].lower() or "search_src_text" in n["res_id"].lower()),
                    None,
                )
            if search_node:
                adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(search_node["cx"]), str(search_node["cy"])], timeout=5)
                time.sleep(0.45)
                nodes_ed = dump_ui_nodes(self.adb_cmd, device_id)
                self._clear_evpn_search_box(device_id, w, h, nodes_ed)

                token = target_country.strip()
                safe_txt = token.replace(" ", "%s")
                adb_run(self.adb_cmd, device_id, ["shell", "input", "text", safe_txt], timeout=6)
                time.sleep(1.1)
                nodes2 = dump_ui_nodes(self.adb_cmd, device_id)
                tl = token.lower()
                results = [
                    n for n in nodes2
                    if 0.16 * h <= n["cy"] <= 0.90 * h
                    and (tl in n["text"].lower() or tl in n["desc"].lower())
                    and "search" not in n["res_id"].lower()
                    and "edittext" not in n["cls"].lower()
                    and "no results" not in n["text"].lower()
                ]
                if results:
                    results.sort(key=lambda n: n["cy"])
                    pick = results[0]
                    adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(pick["cx"]), str(pick["cy"])], timeout=5)
                    lbl = pick["text"] or pick["desc"] or token
                    lbl = self._tap_city_subrow_if_open(device_id, w, h, lbl)
                    self._claim_country(device_id, token)
                    return lbl
                # ไม่พบประเทศนี้ (No Results) -> จำไว้ข้ามครั้งหน้า + ออกหน้า Search ให้สนิท
                with self._pool_lock:
                    self._unsupported_countries.add(tl)
                nodes = self._exit_evpn_search(device_id, w, h, nodes2)

        # 2) ลองสลับไปแท็บ "All Locations" ที่มีอยู่จริงในแอป -> ขยายหัวข้อทวีปถ้ามี -> เลือกแถวที่ไม่ซ้ำกับจออื่น
        all_tab = find_node(nodes, text_pats=("all locations", "all"), desc_pats=("all locations",))
        if all_tab and all_tab["cy"] <= 0.28 * h:
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(all_tab["cx"]), str(all_tab["cy"])], timeout=5)
            time.sleep(0.7)
            nodes = dump_ui_nodes(self.adb_cmd, device_id)

        # ถ้าเจอแค่หัวข้อภูมิภาค (Asia Pacific / Europe / Americas) ให้แตะขยายก่อน
        reg_rows = [
            n for n in nodes
            if n["clickable"] and 0.18 * h <= n["cy"] <= 0.85 * h
            and (n["text"] or n["desc"]).strip().lower() in ("asia pacific", "europe", "americas", "middle east and africa", "middle east & africa")
        ]
        if reg_rows:
            reg_pick = random.choice(reg_rows)
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(reg_pick["cx"]), str(reg_pick["cy"])], timeout=5)
            time.sleep(0.6)

        # สุ่ม scroll 1-3 หน้า เพื่อกระจายไปประเทศที่มีอยู่จริงในรายการ
        swipes = random.randint(1, 3)
        for _ in range(swipes):
            adb_run(
                self.adb_cmd,
                device_id,
                ["shell", "input", "swipe", str(int(w * 0.5)), str(int(h * 0.72)), str(int(w * 0.5)), str(int(h * 0.24)), "240"],
                timeout=5,
            )
            time.sleep(0.4)

        nodes3 = dump_ui_nodes(self.adb_cmd, device_id)
        last_loc = (self._last_country.get(device_id) or "").lower()
        with self._pool_lock:
            used_other = {cname for d, cname in self._active_countries.items() if d != device_id and cname}

        def _is_country_row(n):
            lbl = (n["text"] or n["desc"] or "").strip()
            ll = lbl.lower()
            if not n["clickable"] or not (0.20 * h <= n["cy"] <= 0.88 * h) or n["w"] < 0.28 * w or n["h"] < 24:
                return False
            if not ll or ll in _REGION_HEADERS or "edittext" in n["cls"].lower() or "no results" in ll:
                return False
            return True

        rows = [
            n for n in nodes3
            if _is_country_row(n)
            and (not last_loc or last_loc not in (n["text"] + " " + n["desc"]).lower())
            and not any(u in (n["text"] + " " + n["desc"]).lower() for u in used_other)
        ]
        if not rows:
            rows = [n for n in nodes3 if _is_country_row(n)]
        if rows:
            pick = random.choice(rows[:8])
            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(pick["cx"]), str(pick["cy"])], timeout=5)
            lbl = pick["text"] or pick["desc"] or "Selected Location"
            lbl = self._tap_city_subrow_if_open(device_id, w, h, lbl)
            self._claim_country(device_id, lbl.split(" - ")[0].strip())
            return lbl

        # 3) Fallback กดแถวรายการกลางจอเฉพาะเมื่อมั่นใจว่าอยู่ในหน้า Location Picker แล้ว
        _, _, bgr3 = get_screen_dims(self.adb_cmd, device_id)
        if _is_evpn_main_screen(bgr3, nodes3):
            return None
        fy = random.choice([int(h * 0.38), int(h * 0.50), int(h * 0.62)])
        adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(int(w * 0.50)), str(fy)], timeout=5)
        return f"row@{fy}"

    def _verify_vpn_connected(
        self,
        device_id,
        pre_ip=None,
        chosen_label="",
        timeout_sec=30.0,
        progress_cb=None,
        allow_connect_tap=True,
    ):
        """รอยืนยันจนกว่าจะมั่นใจว่าสลับ VPN ติดจริง (ถ้ายังอยู่หน้า Unprotected จะกดปุ่ม Connect ให้อัตโนมัติ)"""
        start = time.time()
        deadline = start + max(8.0, float(timeout_sec))
        disconn_since = None
        connect_taps = 0
        last_tap_ts = 0.0

        while time.time() < deadline:
            elapsed = int(time.time() - start)
            if progress_cb:
                progress_cb(f"รอเชื่อม... ({elapsed}s)", chosen_label or "-")

            n_wait = dump_ui_nodes(self.adb_cmd, device_id)
            if handle_android_vpn_permission(self.adb_cmd, device_id, n_wait):
                time.sleep(1.0)
                continue

            tun_up = is_android_vpn_up(self.adb_cmd, device_id)
            w_s, h_s, bgr_wait = get_screen_dims(self.adb_cmd, device_id)
            col_w = _evpn_state_by_color(bgr_wait)
            st_w, ui_ip, ui_loc = analyze_evpn_nodes(n_wait)

            txt_joined = " ".join(f"{n['text']} {n['desc']}" for n in n_wait).lower()
            if "unable to connect" in txt_joined or "connection failed" in txt_joined:
                return False, None, ui_loc

            if not tun_up and (col_w == "disconnected" or st_w == "disconnected"):
                now = time.time()
                if allow_connect_tap and connect_taps < 2 and (now - last_tap_ts) >= 3.5:
                    px, py, psrc = find_power_button_xy(n_wait, w_s, h_s)
                    self.log(f"[{device_id}] [EVPN] หน้ายัง Unprotected -> กดปุ่ม Connect ({px},{py} via {psrc})...")
                    adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(px), str(py)], timeout=5)
                    connect_taps += 1
                    last_tap_ts = now
                    disconn_since = now
                    time.sleep(1.2)
                    continue
                if disconn_since is None:
                    disconn_since = now
                elif now - disconn_since >= 9.0:
                    return False, None, ui_loc
            else:
                disconn_since = None

            if tun_up and col_w != "disconnected" and st_w != "disconnected":
                # รอ 1.0 วิ แล้วยืนยันว่า tunnel ยังค้างอยู่จริง -> ถือว่าเชื่อมต่อติดแล้ว (ไม่ล้มเลิกเพราะเช็กเว็บ ipify ช้า)
                time.sleep(1.0)
                if not is_android_vpn_up(self.adb_cmd, device_id):
                    time.sleep(0.5)
                    continue
                if progress_cb:
                    progress_cb("ยืนยัน IP...", chosen_label or "-")
                new_ip = get_device_ip_fast(self.adb_cmd, device_id)
                if new_ip and pre_ip and new_ip == pre_ip:
                    # เผื่อ routing table เพิ่งสลับในเสี้ยววินาทีแรก -> ลองรออีก 1.5 วิแล้วเช็กซ้ำ 1 ครั้ง
                    time.sleep(1.5)
                    new_ip2 = get_device_ip_fast(self.adb_cmd, device_id)
                    if new_ip2:
                        new_ip = new_ip2
                    if new_ip == pre_ip and col_w != "connected" and st_w != "connected":
                        continue
                return True, (new_ip or ui_ip), ui_loc

            elif col_w == "connected":
                time.sleep(1.0)
                _, _, bgr_chk = get_screen_dims(self.adb_cmd, device_id)
                if _evpn_state_by_color(bgr_chk) == "connected" or is_android_vpn_up(self.adb_cmd, device_id):
                    new_ip = get_device_ip_fast(self.adb_cmd, device_id) or ui_ip
                    return True, new_ip, ui_loc

            time.sleep(1.0)

        return False, None, None

    def switch_vpn(
        self,
        device_id,
        mode="location",
        country_list=None,
        random_pick=True,
        restart_game=False,
        auto_retry=True,
        require_confirm=True,
        reset_app=True,
        confirm_timeout=30.0,
        max_attempts=2,
        progress_cb=None,
        reason="manual",
    ):
        """สลับ ExpressVPN บนอีมูฯ ตัวเดียว (รีเซ็ตปิดแอปเปิดใหม่ก่อนสลับได้ + ยืนยันสลับติดก่อนกลับเกม)"""
        lk = self.lock_for(device_id)
        if not lk.acquire(blocking=False):
            self.log(f"[{device_id}] กำลังสลับ ExpressVPN อยู่แล้ว - ข้ามรอบซ้ำ")
            return False, None

        try:
            pkg = self.pkg_for(device_id)
            self.log(f"[{device_id}] [EVPN] เริ่มสลับ ExpressVPN ({reason}, mode={mode}, reset={int(bool(reset_app))})...")

            connected = False
            new_ip = None
            chosen_label = "-"
            pre_ip = None
            if is_android_vpn_up(self.adb_cmd, device_id):
                pre_ip = get_device_ip_fast(self.adb_cmd, device_id)
            attempts = max(1, int(max_attempts))

            for attempt in range(1, attempts + 1):
                if attempt > 1:
                    if is_android_vpn_up(self.adb_cmd, device_id):
                        connected = True
                        new_ip = get_device_ip_fast(self.adb_cmd, device_id)
                        break
                    self.log(f"[{device_id}] [EVPN] รอบที่ 1 ยังไม่ยืนยันว่าติด -> ลองสลับใหม่ (รอบ {attempt}/{attempts})...")
                    if chosen_label and chosen_label not in ("-", "Reconnect", "Power-Connect"):
                        with self._pool_lock:
                            self._bad_countries[chosen_label.split(" - ")[0].strip().lower()] = time.time() + 90.0

                if reset_app or attempt > 1:
                    self.log(f"[{device_id}] [EVPN] ปิด ExpressVPN เพื่อ Reset แล้วเปิดใหม่...")
                    self.launch_app(device_id, pkg, force_reset=True, wait_ready=True)
                else:
                    self.launch_app(device_id, pkg)
                    time.sleep(1.4)

                w, h, bgr = get_screen_dims(self.adb_cmd, device_id)
                nodes = dump_ui_nodes(self.adb_cmd, device_id)
                handle_android_vpn_permission(self.adb_cmd, device_id, nodes)

                ui_state, pre_ui_ip, old_loc = analyze_evpn_nodes(nodes)
                color_state = _evpn_state_by_color(bgr)
                if ui_state == "unknown":
                    ui_state = color_state
                tun_up = is_android_vpn_up(self.adb_cmd, device_id)
                is_conn = tun_up and (ui_state != "disconnected")
                if pre_ip is None:
                    pre_ip = pre_ui_ip or (get_device_ip_fast(self.adb_cmd, device_id) if is_conn else None)

                pwr_x, pwr_y, pwr_src = find_power_button_xy(nodes, w, h)

                if mode == "reconnect":
                    if is_conn:
                        self.log(f"[{device_id}] [EVPN] กดตัดการเชื่อมต่อเก่า ({pwr_x},{pwr_y} via {pwr_src})...")
                        adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(pwr_x), str(pwr_y)], timeout=5)
                        for _ in range(8):
                            time.sleep(0.7)
                            if not is_android_vpn_up(self.adb_cmd, device_id):
                                break
                        time.sleep(0.6)
                    self.log(f"[{device_id}] [EVPN] กดเชื่อมต่อ ExpressVPN ใหม่ ({pwr_x},{pwr_y})...")
                    adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(pwr_x), str(pwr_y)], timeout=5)
                    chosen_label = old_loc or "Reconnect"
                else:
                    if is_conn:
                        self.log(f"[{device_id}] [EVPN] ตัด VPN เดิมก่อนเปลี่ยน Location ({pwr_x},{pwr_y})...")
                        adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(pwr_x), str(pwr_y)], timeout=5)
                        for _ in range(8):
                            time.sleep(0.6)
                            if not is_android_vpn_up(self.adb_cmd, device_id):
                                break
                        time.sleep(0.5)
                        nodes = dump_ui_nodes(self.adb_cmd, device_id)

                    loc_x, loc_y, loc_src = find_location_card_xy(nodes, w, h)
                    chev_x, chev_y = _evpn_chevron_xy(w, h)
                    tap_candidates = [(loc_x, loc_y, loc_src), (chev_x, chev_y, "chevron->")]
                    if loc_y != int(h * 0.62):
                        tap_candidates.append((int(w * 0.50), int(h * 0.62), "card-center"))

                    in_picker = False
                    nodes_p, bgr_p = nodes, bgr
                    if not _is_evpn_main_screen(bgr, nodes):
                        if _is_evpn_search_screen(nodes):
                            nodes_p = self._exit_evpn_search(device_id, w, h, nodes)
                            _, _, bgr_p = get_screen_dims(self.adb_cmd, device_id)
                        in_picker = not _is_evpn_main_screen(bgr_p, nodes_p)

                    if not in_picker:
                        for tx, ty, tsrc in tap_candidates:
                            self.log(f"[{device_id}] [EVPN] เปิดหน้าเลือก Location ({tx},{ty} via {tsrc})...")
                            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(tx), str(ty)], timeout=5)
                            time.sleep(1.0)
                            _, _, bgr_p = get_screen_dims(self.adb_cmd, device_id)
                            nodes_p = dump_ui_nodes(self.adb_cmd, device_id)
                            if not _is_evpn_main_screen(bgr_p, nodes_p):
                                in_picker = True
                                break

                    if in_picker:
                        target_c = self._pick_country(device_id, country_list or [], random_pick=random_pick)
                        chosen_label = self._pick_location_in_picker(
                            device_id, w, h, target_country=target_c, nodes=nodes_p, bgr=bgr_p
                        )
                    else:
                        chosen_label = None

                    if not chosen_label:
                        self.log(f"[{device_id}] [EVPN] เปิดหน้าเลือก Location ไม่เข้า -> กดปุ่ม Power ({pwr_x},{pwr_y}) เพื่อเชื่อม/สลับแทน")
                        adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(pwr_x), str(pwr_y)], timeout=5)
                        chosen_label = old_loc or "Power-Connect"
                    else:
                        self.log(f"[{device_id}] [EVPN] เลือกเซิร์ฟเวอร์: {chosen_label} -> รอยืนยันการเชื่อมต่อ...")

                    time.sleep(1.4)
                    if not is_android_vpn_up(self.adb_cmd, device_id):
                        n_chk = dump_ui_nodes(self.adb_cmd, device_id)
                        handle_android_vpn_permission(self.adb_cmd, device_id, n_chk)
                        st_chk, _, _ = analyze_evpn_nodes(n_chk)
                        _, _, bgr_chk = get_screen_dims(self.adb_cmd, device_id)
                        col_chk = _evpn_state_by_color(bgr_chk)
                        if st_chk == "disconnected" or col_chk == "disconnected":
                            px2, py2, psrc2 = find_power_button_xy(n_chk, w, h)
                            self.log(f"[{device_id}] [EVPN] เลือกประเทศแล้ว -> กดเชื่อม ({px2},{py2} via {psrc2})...")
                            adb_run(self.adb_cmd, device_id, ["shell", "input", "tap", str(px2), str(py2)], timeout=5)
                            time.sleep(0.8)

                connected, new_ip, new_loc = self._verify_vpn_connected(
                    device_id,
                    pre_ip=pre_ip,
                    chosen_label=chosen_label,
                    timeout_sec=confirm_timeout,
                    progress_cb=progress_cb,
                )
                if new_loc:
                    chosen_label = new_loc
                if connected:
                    self.log(
                        f"[{device_id}] [EVPN] ✓ ยืนยันสลับติดแล้ว! ({chosen_label}"
                        + (f" | IP: {new_ip}" if new_ip else " | Tunnel UP")
                        + ")"
                    )
                    break

            if not connected:
                if require_confirm:
                    self.log(f"[{device_id}] [EVPN] ❌ ยังไม่ยืนยันว่า VPN ติดหลังลอง {attempts} รอบ ({chosen_label}) — ค้างหน้า ExpressVPN ไว้ยังไม่กลับเข้าเกม")
                    return False, None
                self.log(f"[{device_id}] [EVPN] ⚠️ รอ tunnel นานเกินกำหนด ({chosen_label}) — กลับเข้าเกมต่อ")

            self.return_to_game(device_id, restart_game=restart_game, auto_retry=auto_retry)
            return connected, (new_ip or chosen_label)
        except Exception as e:
            self.log(f"[{device_id}] [EVPN] ❌ สลับ ExpressVPN ผิดพลาด: {e}")
            if not require_confirm:
                try:
                    self.return_to_game(device_id, restart_game=False, auto_retry=auto_retry)
                except Exception:
                    pass
            return False, None
        finally:
            lk.release()


# ---------------------------------------------------------------------------
# Dark-mode UI + Fixnet1 Background Monitor
# ---------------------------------------------------------------------------
class EmuExpressVpnApp(tk.Tk):
    BG = "#16181d"
    CARD = "#20242c"
    ROW = "#262b35"
    FG = "#e6edf3"
    MUTED = "#9aa4b2"
    BLUE = "#38bdf8"
    GREEN = "#22c55e"
    ORANGE = "#f59e0b"
    RED = "#ef4444"
    PURPLE = "#a855f7"

    def __init__(self):
        super().__init__()
        self.title(f"LGR Emu ExpressVPN Switcher v{APP_VERSION} (สลับ ExpressVPN ในอีมูฯ เมื่อติด fixnet1)")
        self.geometry("1080x700")
        self.minsize(920, 580)
        self.configure(bg=self.BG)

        self.adb_cmd = find_adb_executable()
        self.matcher = TemplateMatcher()
        self.evpn = ExpressVpnController(self.adb_cmd, self.log, self.matcher)

        self.devices = []
        self.device_rows = {}
        self.dev_stats = {}  # dev -> {hits, switches, cooldown_until, state, info, last_action}
        self.monitoring = False
        self.stop_evt = threading.Event()
        self.mon_thread = None
        self._ui_log_q = queue.Queue(maxsize=400)
        self._ui_call_q = queue.Queue(maxsize=100)
        self._ui_row_lock = threading.Lock()
        self._ui_row_dirty = {}
        self._ui_row_cache = {}
        self._ui_banner_pending = None
        self._ui_banner_last = None
        self._switch_sem = threading.Semaphore(3)
        self._last_gc_ts = time.time()

        cfg = self._load_cfg()
        saved_countries = str(cfg.get("countries", "") or "").strip()
        if not saved_countries or saved_countries in (_OLD_DEFAULT_COUNTRIES_V1, _OLD_DEFAULT_COUNTRIES_V2):
            saved_countries = DEFAULT_COUNTRIES
        self.mode_var = tk.StringVar(value=cfg.get("mode", "location"))
        self.countries_var = tk.StringVar(value=saved_countries)
        self.random_pick_var = tk.BooleanVar(value=bool(cfg.get("random_pick", True)))
        self.poll_sec_var = tk.StringVar(value=str(cfg.get("poll_sec", "2.0")))
        self.cooldown_sec_var = tk.StringVar(value=str(cfg.get("cooldown_sec", "20")))
        self.hit_threshold_var = tk.StringVar(value=str(cfg.get("hit_threshold", "1")))
        self.include_v3_var = tk.BooleanVar(value=bool(cfg.get("include_v3", True)))
        self.auto_retry_var = tk.BooleanVar(value=bool(cfg.get("auto_retry", True)))
        self.require_confirm_var = tk.BooleanVar(value=bool(cfg.get("require_confirm", True)))
        self.reset_evpn_var = tk.BooleanVar(value=bool(cfg.get("reset_evpn", True)))
        self.restart_game_var = tk.BooleanVar(value=bool(cfg.get("restart_game", False)))
        self.status_banner_var = tk.StringVar(value="● หยุดเฝ้า (กด ▶ เริ่มเฝ้า fixnet1 หรือกดสลับรายจอ)")

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_closing)

        self.log(f"[INIT] ADB: {self.adb_cmd}")
        self.after(200, self._flush_ui_loop)
        self.after(250, self.scan_devices_async)

    def _load_cfg(self):
        try:
            if os.path.isfile(CONFIG_PATH):
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    return json.load(f) or {}
        except Exception:
            pass
        return {}

    def _save_cfg(self):
        data = {
            "mode": self.mode_var.get(),
            "countries": self.countries_var.get().strip(),
            "random_pick": bool(self.random_pick_var.get()),
            "poll_sec": self.poll_sec_var.get().strip(),
            "cooldown_sec": self.cooldown_sec_var.get().strip(),
            "hit_threshold": self.hit_threshold_var.get().strip(),
            "include_v3": bool(self.include_v3_var.get()),
            "auto_retry": bool(self.auto_retry_var.get()),
            "require_confirm": bool(self.require_confirm_var.get()),
            "reset_evpn": bool(self.reset_evpn_var.get()),
            "restart_game": bool(self.restart_game_var.get()),
        }
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    def _btn(self, parent, text, cmd, bg, fg="#ffffff", padx=10, pady=5):
        return tk.Button(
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

    def _build_ui(self):
        # --- Header + Settings Card ---
        hdr = tk.Frame(self, bg=self.CARD, padx=14, pady=10)
        hdr.pack(fill="x", padx=10, pady=(10, 6))

        top_row = tk.Frame(hdr, bg=self.CARD)
        top_row.pack(fill="x")
        tk.Label(
            top_row,
            text="🛡 LGR Emu ExpressVPN Switcher (fixnet1 Auto-Recover)",
            bg=self.CARD,
            fg=self.FG,
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")

        self.lbl_banner = tk.Label(
            top_row,
            textvariable=self.status_banner_var,
            bg=self.CARD,
            fg=self.MUTED,
            font=("Segoe UI", 10, "bold"),
        )
        self.lbl_banner.pack(side="right")

        # --- Row 1: Mode + Countries ---
        r1 = tk.Frame(hdr, bg=self.CARD)
        r1.pack(fill="x", pady=(8, 0))

        tk.Label(r1, text="วิธีสลับ:", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        tk.Radiobutton(
            r1, text="เปลี่ยน Location ใหม่", variable=self.mode_var, value="location",
            bg=self.CARD, fg=self.GREEN, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(4, 6))
        tk.Radiobutton(
            r1, text="ตัด-ต่อใหม่ (Reconnect)", variable=self.mode_var, value="reconnect",
            bg=self.CARD, fg=self.BLUE, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 12))

        tk.Label(r1, text="ประเทศเป้าหมาย:", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
        tk.Entry(
            r1, textvariable=self.countries_var, bg=self.BG, fg=self.FG, insertbackground=self.FG,
            relief="flat", font=("Consolas", 9),
        ).pack(side="left", fill="x", expand=True, padx=(6, 8), ipady=4)

        tk.Checkbutton(
            r1, text="สุ่มประเทศ (ห้ามซ้ำจออื่น)", variable=self.random_pick_var,
            bg=self.CARD, fg=self.FG, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 6))
        self._btn(
            r1, "🌍 ประเทศที่มี", lambda: self.countries_var.set(DEFAULT_COUNTRIES),
            "#334155", padx=8, pady=3,
        ).pack(side="left", padx=(0, 4))
        self._btn(
            r1, "📥 ดึงจากแอป", self.scan_app_countries_async,
            "#0f766e", padx=8, pady=3,
        ).pack(side="left")

        # --- Row 2: Timings & Options ---
        r2 = tk.Frame(hdr, bg=self.CARD)
        r2.pack(fill="x", pady=(6, 0))

        for lbl, var, w in [
            ("ตรวจทุก (วิ):", self.poll_sec_var, 5),
            ("เห็น fixnet1 ติดกัน (ครั้ง):", self.hit_threshold_var, 4),
            ("พักสลับต่อจอ (วิ):", self.cooldown_sec_var, 5),
        ]:
            tk.Label(r2, text=lbl, bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9)).pack(side="left")
            tk.Entry(
                r2, textvariable=var, width=w, bg=self.BG, fg=self.FG, insertbackground=self.FG,
                relief="flat", font=("Consolas", 9),
            ).pack(side="left", padx=(4, 10), ipady=3)

        r3 = tk.Frame(hdr, bg=self.CARD)
        r3.pack(fill="x", pady=(4, 0))
        tk.Checkbutton(
            r3, text="จับ fixnet / fixnetv3 ด้วย", variable=self.include_v3_var,
            bg=self.CARD, fg=self.FG, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 10))
        tk.Checkbutton(
            r3, text="กลับเกมกด RETRY อัตโนมัติ", variable=self.auto_retry_var,
            bg=self.CARD, fg=self.GREEN, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 10))
        tk.Checkbutton(
            r3, text="รอยืนยันสลับติดก่อนกลับเกม", variable=self.require_confirm_var,
            bg=self.CARD, fg=self.BLUE, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 10))
        tk.Checkbutton(
            r3, text="ปิด ExpressVPN เปิดใหม่ทุกครั้ง (Reset)", variable=self.reset_evpn_var,
            bg=self.CARD, fg=self.PURPLE, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 10))
        tk.Checkbutton(
            r3, text="Force-stop เปิดเกมใหม่หลังสลับ", variable=self.restart_game_var,
            bg=self.CARD, fg=self.ORANGE, selectcolor=self.BG, activebackground=self.CARD, font=("Segoe UI", 9),
        ).pack(side="left")

        # --- Action buttons row ---
        act = tk.Frame(self, bg=self.BG)
        act.pack(fill="x", padx=10, pady=(0, 6))

        self._btn(act, "🔄 สแกนจอ ADB", self.scan_devices_async, "#334155").pack(side="left", padx=(0, 6))
        self._btn(act, "☑ เลือกทั้งหมด", lambda: self._toggle_all(True), "#334155").pack(side="left", padx=(0, 6))
        self._btn(act, "☐ ยกเลิกทั้งหมด", lambda: self._toggle_all(False), "#334155").pack(side="left", padx=(0, 12))

        self.btn_monitor = self._btn(act, "▶ เริ่มเฝ้า fixnet1 อัตโนมัติ", self.toggle_monitor, "#16a34a")
        self.btn_monitor.pack(side="left", padx=(0, 6))

        self._btn(act, "🔀 สลับ VPN ทุกจอที่เลือก", self.switch_all_async, "#0284c7").pack(side="left", padx=(0, 6))
        self._btn(act, "🌐 เช็ค IP ทุกจอ", self.check_all_ips_async, "#475569").pack(side="left", padx=(0, 6))
        self._btn(act, "🔎 Dump UI จอแรก", self.dump_first_ui_async, "#7c3aed").pack(side="right")

        # --- Device List Panel ---
        list_card = tk.Frame(self, bg=self.CARD, padx=8, pady=8)
        list_card.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        col_hdr = tk.Frame(list_card, bg=self.CARD)
        col_hdr.pack(fill="x", padx=4, pady=(0, 4))
        for txt, w in [
            ("เลือก", 5),
            ("เครื่องอีมูฯ", 16),
            ("สถานะ VPN", 14),
            ("IP / Location", 26),
            ("fixnet1", 8),
            ("สลับแล้ว", 8),
            ("จัดการรายจอ", 28),
        ]:
            tk.Label(
                col_hdr, text=txt, width=w, anchor="w", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 9, "bold"),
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
        tk.Label(log_card, text="Log การทำงาน:", bg=self.CARD, fg=self.MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.log_box = scrolledtext.ScrolledText(
            log_card, height=8, bg="#0f1115", fg="#d1d5db", font=("Consolas", 9), relief="flat", state="disabled",
        )
        self.log_box.pack(fill="x", pady=(4, 0))

    def log(self, msg):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        try:
            if self._ui_log_q.full():
                try:
                    self._ui_log_q.get_nowait()
                except Exception:
                    pass
            self._ui_log_q.put_nowait(line)
        except Exception:
            pass

    def _enqueue_ui(self, fn):
        try:
            self._ui_call_q.put_nowait(fn)
        except Exception:
            pass

    def _flush_ui_loop(self):
        """ระบายคิว log / UI จาก main thread เท่านั้น (thread-safe + จำกัดบรรทัด log_box กันคอมค้าง)"""
        try:
            lines = []
            while len(lines) < 80:
                try:
                    lines.append(self._ui_log_q.get_nowait())
                except queue.Empty:
                    break
            if lines:
                self.log_box.configure(state="normal")
                self.log_box.insert("end", "\n".join(lines) + "\n")
                total_lines = int(self.log_box.index("end-1c").split(".")[0])
                if total_lines > 400:
                    self.log_box.delete("1.0", f"{total_lines - 300}.0")
                self.log_box.see("end")
                self.log_box.configure(state="disabled")

            for _ in range(30):
                try:
                    fn = self._ui_call_q.get_nowait()
                except queue.Empty:
                    break
                try:
                    fn()
                except Exception:
                    pass

            with self._ui_row_lock:
                dirty = list(self._ui_row_dirty.keys())
                self._ui_row_dirty.clear()
                banner = self._ui_banner_pending
                self._ui_banner_pending = None

            if banner is not None and banner != self._ui_banner_last:
                self._ui_banner_last = banner
                self.status_banner_var.set(banner)

            for dev in dirty:
                row = self.device_rows.get(dev)
                st = self.dev_stats.get(dev)
                if not row or not st:
                    continue
                st_txt = str(st.get("state", ""))
                st_col = st.get("state_color") or self.FG
                info_txt = str(st.get("info", "-"))[:26]
                hits_txt = str(st.get("hits", 0))
                sw_txt = str(st.get("switches", 0))
                prev = self._ui_row_cache.get(dev, {})
                if prev.get("st") != (st_txt, st_col):
                    row["status"].configure(text=st_txt, fg=st_col)
                if prev.get("info") != info_txt:
                    row["info"].configure(text=info_txt)
                if prev.get("hits") != hits_txt:
                    row["hits"].configure(text=hits_txt)
                if prev.get("sw") != sw_txt:
                    row["sw"].configure(text=sw_txt)
                self._ui_row_cache[dev] = {
                    "st": (st_txt, st_col), "info": info_txt, "hits": hits_txt, "sw": sw_txt,
                }
        except Exception:
            pass
        if not self.stop_evt.is_set():
            try:
                self.after(250, self._flush_ui_loop)
            except Exception:
                pass

    def _toggle_all(self, val):
        for info in self.device_rows.values():
            info["var"].set(val)

    def _rebuild_device_rows(self, devices):
        prev_checked = {d: info["var"].get() for d, info in self.device_rows.items()}
        for child in self.rows_frame.winfo_children():
            child.destroy()
        self.device_rows.clear()
        self._ui_row_cache.clear()
        self.devices = list(devices)

        if not devices:
            tk.Label(
                self.rows_frame,
                text="ไม่พบจออีมูฯ — เปิด MuMu แล้วกด '🔄 สแกนจอ ADB'",
                bg=self.BG, fg=self.MUTED, font=("Segoe UI", 10), pady=24,
            ).pack()
            return

        for idx, dev in enumerate(devices, 1):
            st = self.dev_stats.setdefault(dev, {
                "hits": 0, "streak": 0, "switches": 0, "cooldown_until": 0.0,
                "state": "รอเช็ค", "info": "-",
            })
            row = tk.Frame(self.rows_frame, bg=self.ROW, padx=4, pady=5)
            row.pack(fill="x", pady=2, padx=2)

            var = tk.BooleanVar(value=prev_checked.get(dev, True))
            tk.Checkbutton(
                row, variable=var, bg=self.ROW, selectcolor=self.BG, activebackground=self.ROW,
            ).pack(side="left", padx=(4, 8))

            tk.Label(row, text=f"#{idx} {dev}", width=16, anchor="w", bg=self.ROW, fg=self.FG, font=("Consolas", 9, "bold")).pack(side="left", padx=2)
            lbl_st = tk.Label(row, text=st["state"], width=14, anchor="w", bg=self.ROW, fg=self.MUTED, font=("Segoe UI", 9, "bold"))
            lbl_st.pack(side="left", padx=2)
            lbl_info = tk.Label(row, text=st["info"], width=26, anchor="w", bg=self.ROW, fg=self.BLUE, font=("Consolas", 9))
            lbl_info.pack(side="left", padx=2)
            lbl_hits = tk.Label(row, text=str(st["hits"]), width=8, anchor="w", bg=self.ROW, fg=self.ORANGE, font=("Consolas", 9))
            lbl_hits.pack(side="left", padx=2)
            lbl_sw = tk.Label(row, text=str(st["switches"]), width=8, anchor="w", bg=self.ROW, fg=self.GREEN, font=("Consolas", 9))
            lbl_sw.pack(side="left", padx=2)

            btns = tk.Frame(row, bg=self.ROW)
            btns.pack(side="left", padx=2)
            self._btn(btns, "🔀 สลับ VPN", lambda d=dev: self.switch_one_async(d, "manual"), "#0284c7", padx=7, pady=2).pack(side="left", padx=2)
            self._btn(btns, "🌐 เช็ค IP", lambda d=dev: self.check_one_ip_async(d), "#475569", padx=7, pady=2).pack(side="left", padx=2)
            self._btn(btns, "▶ กลับเกม", lambda d=dev: self.back_to_game_async(d), "#16a34a", padx=7, pady=2).pack(side="left", padx=2)

            self.device_rows[dev] = {
                "var": var, "status": lbl_st, "info": lbl_info, "hits": lbl_hits, "sw": lbl_sw,
            }

    def _update_row_ui(self, dev, state=None, state_color=None, info_text=None):
        with self._ui_row_lock:
            st = self.dev_stats.setdefault(dev, {
                "hits": 0, "streak": 0, "switches": 0, "cooldown_until": 0.0,
                "state": "รอเช็ค", "info": "-",
            })
            if state is not None:
                st["state"] = state
                st["state_color"] = state_color or self.FG
            if info_text is not None:
                st["info"] = str(info_text)[:26]
            self._ui_row_dirty[dev] = True

    def _current_opts(self):
        countries = [c.strip() for c in self.countries_var.get().split(",") if c.strip()]
        try:
            poll_sec = max(0.8, float(self.poll_sec_var.get() or 2.0))
        except Exception:
            poll_sec = 2.0
        try:
            cooldown_sec = max(5.0, float(self.cooldown_sec_var.get() or 20.0))
        except Exception:
            cooldown_sec = 20.0
        try:
            hit_threshold = max(1, int(self.hit_threshold_var.get() or 1))
        except Exception:
            hit_threshold = 1
        return {
            "mode": self.mode_var.get(),
            "countries": countries,
            "random_pick": bool(self.random_pick_var.get()),
            "poll_sec": poll_sec,
            "cooldown_sec": cooldown_sec,
            "hit_threshold": hit_threshold,
            "include_v3": bool(self.include_v3_var.get()),
            "auto_retry": bool(self.auto_retry_var.get()),
            "require_confirm": bool(self.require_confirm_var.get()),
            "reset_evpn": bool(self.reset_evpn_var.get()),
            "restart_game": bool(self.restart_game_var.get()),
        }

    # --- Actions ---
    def scan_devices_async(self):
        self.log("[ADB] กำลังสแกนหาจอ MuMu...")

        def _work():
            devs = scan_mumu_devices(self.adb_cmd)
            self.log(f"[ADB] พบ {len(devs)} จอ: {', '.join(devs) if devs else 'ไม่มี'}")
            self._enqueue_ui(lambda d=devs: self._rebuild_device_rows(d))

        threading.Thread(target=_work, daemon=True).start()

    def switch_one_async(self, dev, reason="manual"):
        opts = self._current_opts()
        self._save_cfg()
        self._update_row_ui(dev, state="กำลังสลับ...", state_color=self.ORANGE)

        def _work():
            with self._switch_sem:
                ok, info = self.evpn.switch_vpn(
                    dev,
                    mode=opts["mode"],
                    country_list=opts["countries"],
                    random_pick=opts["random_pick"],
                    restart_game=opts["restart_game"],
                    auto_retry=opts["auto_retry"],
                    require_confirm=opts["require_confirm"],
                    reset_app=opts["reset_evpn"],
                    progress_cb=lambda s, i: self._update_row_ui(dev, state=s, state_color=self.ORANGE, info_text=i),
                    reason=reason,
                )
            st = self.dev_stats.setdefault(dev, {"hits": 0, "streak": 0, "switches": 0, "cooldown_until": 0.0})
            st["switches"] = st.get("switches", 0) + 1
            st["streak"] = 0
            st["cooldown_until"] = time.time() + opts["cooldown_sec"]
            self._update_row_ui(
                dev,
                state="Protected ✓" if ok else "สลับไม่ผ่าน",
                state_color=self.GREEN if ok else self.RED,
                info_text=info or "-",
            )

        threading.Thread(target=_work, daemon=True).start()

    def switch_all_async(self):
        selected = [d for d, info in self.device_rows.items() if info["var"].get()]
        if not selected:
            messagebox.showwarning("แจ้งเตือน", "กรุณาติ๊กเลือกอย่างน้อย 1 จอ")
            return
        for d in selected:
            self.switch_one_async(d, reason="manual-all")

    def check_one_ip_async(self, dev):
        def _work():
            tun = is_android_vpn_up(self.adb_cmd, dev)
            ip = get_device_ip_fast(self.adb_cmd, dev)
            lbl = "Protected ✓" if tun else "Unprotected"
            col = self.GREEN if tun else self.RED
            self.log(f"[{dev}] [STATUS] VPN={lbl}" + (f" | IP={ip}" if ip else ""))
            self._update_row_ui(dev, state=lbl, state_color=col, info_text=ip or ("VPN ON" if tun else "No VPN"))

        threading.Thread(target=_work, daemon=True).start()

    def check_all_ips_async(self):
        selected = [d for d, info in self.device_rows.items() if info["var"].get()]
        if not selected:
            selected = list(self.devices)
        for d in selected:
            self.check_one_ip_async(d)

    def back_to_game_async(self, dev):
        threading.Thread(
            target=lambda: self.evpn.return_to_game(dev, restart_game=False, auto_retry=True),
            daemon=True,
        ).start()

    def scan_app_countries_async(self):
        selected = [d for d, info in self.device_rows.items() if info["var"].get()] or list(self.devices)
        if not selected:
            messagebox.showwarning("แจ้งเตือน", "กรุณาสแกนหรือเลือกอย่างน้อย 1 จอ")
            return
        dev = selected[0]
        self.log(f"[{dev}] [COUNTRY-SCAN] กำลังอ่านรายชื่อประเทศที่มีจริงในแอป ExpressVPN...")

        def _work():
            found = self.evpn.scan_available_countries(dev)
            if found:
                joined = ", ".join(found)
                def _apply(j=joined):
                    self.countries_var.set(j)
                    self._save_cfg()
                self._enqueue_ui(_apply)
                self.log(f"[{dev}] [COUNTRY-SCAN] ✓ ดึงประเทศที่มีจริงได้ {len(found)} ประเทศ: {', '.join(found[:12])}{'...' if len(found) > 12 else ''}")
            else:
                self.log(f"[{dev}] [COUNTRY-SCAN] ⚠️ ดึงรายชื่อประเทศจาก UI ไม่สำเร็จ — ใช้รายชื่อมาตรฐานในช่องแทน")

        threading.Thread(target=_work, daemon=True).start()

    def dump_first_ui_async(self):
        selected = [d for d, info in self.device_rows.items() if info["var"].get()] or list(self.devices)
        if not selected:
            self.log("[UI-DUMP] ไม่พบจอที่เชื่อมต่อ")
            return
        dev = selected[0]

        def _work():
            nodes = dump_ui_nodes(self.adb_cmd, dev)
            st, ip, loc = analyze_evpn_nodes(nodes)
            self.log(f"[{dev}] [UI-DUMP] nodes={len(nodes)}, state={st}, ip={ip}, loc={loc}")
            for n in nodes:
                if n["clickable"] or n["text"] or n["desc"]:
                    self.log(
                        f"  bounds={n['bounds']} clk={int(n['clickable'])} "
                        f"id={n['res_id']} text={n['text']!r} desc={n['desc']!r}"
                    )

        threading.Thread(target=_work, daemon=True).start()

    def toggle_monitor(self):
        if self.monitoring:
            self.monitoring = False
            self.stop_evt.set()
            self.btn_monitor.configure(text="▶ เริ่มเฝ้า fixnet1 อัตโนมัติ", bg="#16a34a")
            self.status_banner_var.set("● หยุดเฝ้าแล้ว")
            self.lbl_banner.configure(fg=self.MUTED)
            self.log("[MONITOR] หยุดเฝ้าหน้าจอ fixnet1")
        else:
            selected = [d for d, info in self.device_rows.items() if info["var"].get()]
            if not selected:
                messagebox.showwarning("แจ้งเตือน", "กรุณาติ๊กเลือกอย่างน้อย 1 จอ")
                return
            self._save_cfg()
            self.monitoring = True
            self.stop_evt.clear()
            self.btn_monitor.configure(text="⏹ หยุดเฝ้า fixnet1", bg=self.RED)
            self.status_banner_var.set(f"● กำลังเฝ้า fixnet1 ({len(selected)} จอ)")
            self.lbl_banner.configure(fg=self.GREEN)
            self.log(f"[MONITOR] เริ่มเฝ้า fixnet1 อัตโนมัติ ({len(selected)} จอ)")
            self.mon_thread = threading.Thread(target=self._monitor_loop, daemon=True, name="Fixnet1Monitor")
            self.mon_thread.start()

    def _scan_one_device(self, dev, opts):
        st = self.dev_stats.setdefault(dev, {
            "hits": 0, "streak": 0, "switches": 0, "cooldown_until": 0.0,
            "state": "รอเช็ค", "info": "-",
        })
        now = time.time()
        if self.evpn.lock_for(dev).locked():
            return
        if now < st.get("cooldown_until", 0.0) or now < st.get("backoff_until", 0.0):
            return

        _, gray, _, _ = capture_bgr(self.adb_cmd, dev, need_bgr=False)
        if gray is None:
            st["cap_fail"] = st.get("cap_fail", 0) + 1
            if st["cap_fail"] >= 3:
                st["backoff_until"] = time.time() + 20.0
            return
        st["cap_fail"] = 0

        templates = ["img/fixnet1.png"]
        if opts["include_v3"]:
            templates.extend(["img/fixnet.png", "img/fixnetv3.png"])

        matched_tpl = None
        matched_score = 0.0
        for tpl in templates:
            res = self.matcher.match(gray, dev, tpl, threshold=0.80)
            if res:
                matched_tpl = os.path.basename(tpl)
                matched_score = res[0]
                break

        if matched_tpl:
            # ตรวจซ้ำเฉพาะตอนเจอภาพ ว่าไม่ได้ค้างอยู่ในหน้า ExpressVPN เอง (ไม่ต้องยิง dumpsys ทุกรอบ)
            evpn_pkg = self.evpn.pkg_for(dev)
            if get_foreground_package(self.adb_cmd, dev) == evpn_pkg:
                return
            st["hits"] = st.get("hits", 0) + 1
            st["streak"] = st.get("streak", 0) + 1
            self.log(f"[{dev}] [DETECT] พบ {matched_tpl} (score {matched_score:.2f}, streak {st['streak']}/{opts['hit_threshold']})")
            self._update_row_ui(dev, state=f"เจอ {matched_tpl}", state_color=self.ORANGE)
            if st["streak"] >= opts["hit_threshold"]:
                st["streak"] = 0
                st["cooldown_until"] = time.time() + opts["cooldown_sec"]
                self.switch_one_async(dev, reason=f"{matched_tpl} detect")
        else:
            if st.get("streak", 0) > 0:
                st["streak"] = 0

    def _monitor_loop(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            while self.monitoring and not self.stop_evt.is_set():
                opts = self._current_opts()
                targets = [d for d, info in self.device_rows.items() if info["var"].get()]
                if targets:
                    with self._ui_row_lock:
                        self._ui_banner_pending = f"● กำลังเฝ้า fixnet1 ({len(targets)} จอ)"
                    list(ex.map(lambda d: self._scan_one_device(d, opts), targets))
                now = time.time()
                if now - self._last_gc_ts >= 120.0:
                    self._last_gc_ts = now
                    gc.collect()
                self.stop_evt.wait(opts["poll_sec"])

    def on_closing(self):
        self.monitoring = False
        self.stop_evt.set()
        self._save_cfg()
        self.destroy()


if __name__ == "__main__":
    _disable_console_quick_edit()
    app = EmuExpressVpnApp()
    app.mainloop()
