import cv2
import numpy as np
import subprocess
import os
import sys
# ทำงานในโฟลเดอร์ของไฟล์นี้เสมอ - เปิดจากโฟลเดอร์อื่น (เช่น VS Code ที่โฟลเดอร์แม่) แล้วหา img/... ไม่เจอ
try:
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
except Exception:
    pass
# บังคับ stdout/stderr เป็น UTF-8 บน Windows - แก้ 'charmap' codec can't encode เวลา print ภาษาไทย
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import struct
import re
import traceback
import random

# เลขเวอร์ชัน - ขึ้นทุกครั้งที่ commit login.py จะได้ดูออกว่าเครื่องบอตใช้โค้ดเก่าหรือใหม่
BOT_VERSION = "5.9.151"

# === HARDCODED KILL SWITCH: ปิด VPN ถาวรทั่วทั้งฝูงบอต (ไม่ต้องแก้ config ราย remote) ===
# เหตุผล: configmain.json ถูก untrack ไปแล้ว (commit d07b13d) บอต remote มี config ตัวเอง
#   -> การปิด VPN ผ่าน no_proxy_mode ต้องรัน DISABLE-ALL-VPN.bat ทีละเครื่อง
#   ฝัง flag นี้ใน code แทน -> git pull ครั้งเดียว ทั้งฝูงปิด WG ทันที
# ถ้าอยากเปิด VPN กลับ: เปลี่ยน False -> True ด้านล่าง แล้ว git push (บอตจะกลับมาใช้ config)
KILL_VPN_HARDCODED = True

# no-proxy mode: บังคับใช้ IP เครื่องตรง ๆ - ไม่ต่อ VPN, ไม่สลับ WG, ไม่หมุนออก
#   configmain.json "no_proxy_mode": 1 -> ปิดทั้ง wg_enabled และ windscribe_autostart ที่ runtime
#   configmain.json "login_min_gap_sec": 45 -> เว้นระยะระหว่าง login บนบอตเดียวกัน (กันเซิร์ฟฟลายจาก IP เดียว)
#   เมื่อเปิด: fingerprint = IP + udid + UA คงที่, จังหวะยิงเท่านั้นที่ป้องกันแบน
def _no_proxy_mode():
    if os.environ.get("LGR_NET_MODE", "").strip() == "3":
        return False
    if KILL_VPN_HARDCODED:
        return True
    try:
        return bool(int(globals().get("config", {}).get("no_proxy_mode", 0) or 0))
    except Exception:
        return False


_ACTIVE_WEBSHARE_MANAGER = None


def _direct_game_only():
    """direct_game_only=1: ไม่ใช้ Proxy / VPN / Spoof / Bypass เด็ดขาด แค่เข้าเกมตรง ๆ"""
    try:
        return bool(int(globals().get("config", {}).get("direct_game_only", 0) or 0))
    except Exception:
        return False


def _webshare_mode():
    if _direct_game_only():
        return False
    return os.environ.get("LGR_NET_MODE", "").strip() == "2"


def _iter_ws_bridge_control_ports(device_id=""):
    """Discover active ws_proxy_bridge HTTP control ports from both login.py
    (.webshare_ports.json) and standalone proxy_injector.py (.injector_ports.json)."""
    if _direct_game_only():
        return []
    import glob as _glob
    import json as _j
    _script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(_script_dir, ".webshare_ports.json"),
        os.path.join(_script_dir, ".injector_ports.json"),
    ]
    try:
        candidates.extend(sorted(_glob.glob(os.path.join(os.path.dirname(_script_dir), "*", ".injector_ports.json"))))
    except Exception:
        pass
    seen_ports = set()
    matched_ports = []
    fallback_ports = []
    for pf in candidates:
        if not pf or not os.path.isfile(pf):
            continue
        try:
            with open(pf, "r", encoding="utf-8", errors="replace") as fh:
                data = _j.load(fh) or {}
            ctrl = int(data.get("__control_port__", 0) or 0)
            if ctrl <= 0 or ctrl in seen_ports:
                continue
            seen_ports.add(ctrl)
            if device_id and device_id in data:
                matched_ports.append(ctrl)
            else:
                fallback_ports.append(ctrl)
        except Exception:
            pass
    return matched_ports + fallback_ports


def _rotate_ws_bridge_http(reason="", device_id=""):
    """Rotate proxy via active ws_proxy_bridge HTTP API (same protocol as proxy_injector.py)."""
    if _direct_game_only():
        return False
    reason_s = str(reason or "")[:200]
    mgr = _ACTIVE_WEBSHARE_MANAGER
    if mgr is not None:
        try:
            res = mgr.rotate_for(reason_s)
            if res is not False:
                return True
        except Exception:
            pass
    try:
        import urllib.parse as _up
        import urllib.request as _ur
        for ctrl_port in _iter_ws_bridge_control_ports(device_id=device_id):
            url = f"http://127.0.0.1:{ctrl_port}/rotate?reason={_up.quote_plus(reason_s)}"
            try:
                with _ur.urlopen(url, timeout=1.5) as resp:
                    resp.read(64)
                return True
            except Exception:
                pass
    except Exception:
        pass
    return False


def _signal_host_vpn_rotate(reason="", device_id=""):
    """เขียนไฟล์ trigger เพื่อให้ host_wg_rotator.py / windscribe_gui_rotator.py สลับ IP ทันที
    หรือถ้ามี ws_proxy_bridge (โหมด Proxy Webshare หรือ proxy_injector.py) ให้ยิง HTTP /rotate ทันที"""
    if _direct_game_only():
        return
    try:
        import os as _os
        _script_dir = _os.path.dirname(_os.path.abspath(__file__))
        reason_s = str(reason)[:200]
        if _rotate_ws_bridge_http(reason_s, device_id=device_id):
            return
        if _webshare_mode():
            _ws_trig = _os.path.join(_script_dir, ".webshare_rotate_trigger")
            with open(_ws_trig, "a", encoding="utf-8") as f:
                f.write(reason_s + "\n")
            return
        _trigger = _os.path.join(_script_dir, ".host_wg_trigger")
        with open(_trigger, "w", encoding="utf-8") as f:
            f.write(reason_s)
    except Exception:
        pass


def _is_swap_bot_mutex_open():
    try:
        import ctypes as _ct
        _k32 = _ct.windll.kernel32
        for _mn in ("Global\\LGR_ExpressVPN_Rotator_Singleton", "Local\\LGR_ExpressVPN_Rotator_Singleton"):
            _h = _k32.OpenMutexW(0x00100000, False, _mn)
            if _h:
                try:
                    _k32.CloseHandle(_h)
                except Exception:
                    pass
                return True
    except Exception:
        pass
    return False


def _ensure_swap_bot_running():
    """เช็ค swap_bot.py ว่ารันอยู่ไหม - ถ้าไม่ เปิดให้ (รัน .py ตรงๆ ไม่ใช้ .exe)
    - รันได้ทั้งจาก login.py / ranger-gear.py / .bat ต่างๆ
    - กันเปิดซ้ำด้วย: (0) Windows Named Mutex (1) global file-lock mutex (2) PID file (3) CIM/wmic scan
    """
    try:
        import os as _os
        import sys as _sys
        import tempfile as _tmp
        import subprocess as _sp
        import time as _time
        _CREATE_NO_WINDOW = getattr(_sp, "CREATE_NO_WINDOW", 0x08000000)

        # (0) OS-level Named Mutex — เร็วและแม่นยำ 100% แม้ไม่มี wmic หรือ PID เปลี่ยนจาก runas
        if _is_swap_bot_mutex_open():
            print("[SWAP_BOT] already running (mutex) - ไม่เปิดซ้ำ")
            return

        # (1) file-lock mutex - กัน race condition จาก login.py / ranger-gear.py เปิดพร้อมกัน
        _lock_path = _os.path.join(_tmp.gettempdir(), "swap_bot_launch.lock")
        _lock_fh = None
        try:
            import msvcrt as _mv
            _lock_fh = open(_lock_path, "a+b")
            _mv.locking(_lock_fh.fileno(), _mv.LK_LOCK, 1)   # blocking lock
        except Exception:
            pass

        try:
            # เช็ค mutex อีกรอบหลังได้ file-lock (เผื่ออีก process เพิ่งเปิดเสร็จ)
            if _is_swap_bot_mutex_open():
                print("[SWAP_BOT] already running (mutex) - ไม่เปิดซ้ำ")
                return

            # (2) PID file - ถ้า process ยังอยู่ ไม่เปิดซ้ำ
            _pid_path = _os.path.join(_tmp.gettempdir(), "swap_bot.pid")
            if _os.path.exists(_pid_path):
                try:
                    with open(_pid_path, "r") as f:
                        _pid = int(f.read().strip())
                    r = _sp.run(["tasklist", "/FI", f"PID eq {_pid}"],
                                capture_output=True, text=True, timeout=5,
                                creationflags=_CREATE_NO_WINDOW)
                    if str(_pid) in (r.stdout or ""):
                        print(f"[SWAP_BOT] already running (PID {_pid}) - ไม่เปิดซ้ำ")
                        return
                except Exception:
                    pass   # pid file เสีย = เปิดใหม่

            # (3) CIM / wmic scan เผื่อ process เก่ายังรันอยู่ (รุ่นก่อนมี mutex)
            try:
                _ps_cmd = (
                    "Get-CimInstance Win32_Process -Filter "
                    "\"Name='python.exe' OR Name='pythonw.exe' OR Name='swap_bot.exe'\" | "
                    "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
                )
                r = _sp.run(["powershell", "-NoProfile", "-Command", _ps_cmd],
                            capture_output=True, text=True, timeout=15,
                            creationflags=_CREATE_NO_WINDOW)
                _out = r.stdout or ""
                if "swap_bot.py" in _out.lower() or "swap_bot.exe" in _out.lower():
                    for _ln in _out.splitlines():
                        if "|" in _ln and ("swap_bot.py" in _ln.lower() or "swap_bot.exe" in _ln.lower()):
                            try:
                                with open(_pid_path, "w") as f:
                                    f.write(_ln.split("|", 1)[0].strip())
                            except Exception:
                                pass
                            break
                    print("[SWAP_BOT] already running (CIM) - ไม่เปิดซ้ำ")
                    return
            except Exception:
                try:
                    r = _sp.run(["wmic", "process", "where", "name='python.exe' or name='pythonw.exe' or name='swap_bot.exe'",
                                 "get", "ProcessId,CommandLine", "/FORMAT:LIST"],
                                capture_output=True, text=True, timeout=15,
                                creationflags=_CREATE_NO_WINDOW)
                    _out = (r.stdout or "").lower()
                    if "swap_bot.py" in _out or "swap_bot.exe" in _out:
                        print("[SWAP_BOT] already running (wmic) - ไม่เปิดซ้ำ")
                        return
                except Exception:
                    pass

            # หา swap_bot.py
            _script_dir = _os.path.dirname(_os.path.abspath(__file__))
            candidates = [
                _os.path.join(_script_dir, "swap_bot", "swap_bot.py"),
                _os.path.join(_script_dir, "swap_bot.py"),
            ]
            py = next((p for p in candidates if _os.path.isfile(p)), None)
            if not py:
                print("[SWAP_BOT] ไม่พบ swap_bot.py (จะข้าม - trigger เขียนทิ้งเฉยๆ)")
                return
            # ใช้ pythonw.exe (ถ้ามี) เพื่อซ่อน console - UI tkinter เปิดเองอยู่แล้ว
            exe_dir = _os.path.dirname(_sys.executable)
            pyw = _os.path.join(exe_dir, "pythonw.exe")
            interp = pyw if _os.path.isfile(pyw) else _sys.executable
            print(f"[SWAP_BOT] launching: {interp} {py}")
            # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP - ปล่อยลอยไม่ตายตามบอท
            _p = _sp.Popen([interp, py], cwd=_os.path.dirname(py),
                           creationflags=0x00000008 | 0x00000200,
                           close_fds=True, stdin=_sp.DEVNULL,
                           stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
            # เขียน pid file + รอให้ mutex ขึ้น (สูงสุด 2 วิ) กัน process อื่นที่รอ lock อยู่เปิดซ้ำ
            try:
                with open(_pid_path, "w") as f:
                    f.write(str(_p.pid))
            except Exception:
                pass
            _wait_end = _time.time() + 2.0
            while _time.time() < _wait_end:
                if _is_swap_bot_mutex_open():
                    break
                _time.sleep(0.15)
        finally:
            if _lock_fh is not None:
                try:
                    import msvcrt as _mv
                    _mv.locking(_lock_fh.fileno(), _mv.LK_UNLCK, 1)
                except Exception: pass
                try: _lock_fh.close()
                except Exception: pass
    except Exception as e:
        print(f"[SWAP_BOT] launch ล้มเหลว (ไม่กระทบบอท): {e}")


def _wait_for_host_vpn_ready(timeout_sec=35):
    """โหมด ExpressVPN (Mode 1): รอให้ ExpressVPN เชื่อมต่อนิ่ง + ออกเน็ตได้จริงก่อนเริ่มบอททุกจอ"""
    if os.name != "nt":
        return
    try:
        import socket as _sock
        _script_dir = os.path.dirname(os.path.abspath(__file__))
        _trig = os.path.join(_script_dir, ".host_wg_trigger")
        try:
            if os.path.exists(_trig):
                os.remove(_trig)
        except OSError:
            pass

        _cli = None
        for _cand in (
            r"C:\Program Files (x86)\ExpressVPN\services\ExpressVPN.Cli.exe",
            r"C:\Program Files\ExpressVPN\services\ExpressVPN.Cli.exe",
            r"C:\Program Files (x86)\ExpressVPN\expressvpn-ui\ExpressVPN.Cli.exe",
        ):
            if os.path.isfile(_cand):
                _cli = _cand
                break

        _kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
        _deadline = time.time() + float(timeout_sec)
        _vpn_ok = (_cli is None)
        _announced = False
        while time.time() < _deadline:
            if _cli is not None:
                try:
                    _r = subprocess.run([_cli, "status"], capture_output=True, text=True, timeout=8, **_kw)
                    _out = ((_r.stdout or "") + "\n" + (_r.stderr or "")).strip()
                    _low = _out.lower()
                    _bad = any(b in _low for b in (
                        "not connected", "disconnected", "disconnecting",
                        "connecting", "reconnecting", "unable", "failed", "error"
                    ))
                    if _r.returncode == 0 and ("connected" in _low) and not _bad:
                        _vpn_ok = True
                    elif not _announced:
                        print(f"[VPN-BOOT] รอ ExpressVPN เชื่อมต่อให้เสร็จก่อนเริ่มบอท (สูงสุด {timeout_sec}s)...")
                        _announced = True
                except Exception:
                    pass
            if _vpn_ok:
                try:
                    with _sock.create_connection(("rangers-api.line-apps.com", 443), timeout=4.0):
                        print("[VPN-BOOT] ✓ ExpressVPN + เน็ตเชื่อมต่อพร้อมใช้งาน (rangers-api:443 OK)")
                        return
                except Exception:
                    try:
                        with _sock.create_connection(("1.1.1.1", 443), timeout=3.0):
                            print("[VPN-BOOT] ✓ ExpressVPN เชื่อมต่อพร้อมใช้งาน (1.1.1.1:443 OK)")
                            return
                    except Exception:
                        pass
            time.sleep(1.5)
        print("[VPN-BOOT] หมดเวลารอ VPN boot check - เริ่มทำงานต่อตามปกติ")
    except Exception as _e:
        print(f"[VPN-BOOT] ข้ามการตรวจ VPN boot: {_e}")


# หมายเหตุ: _ensure_swap_bot_running() ย้ายไปเรียกหลังเลือกโหมดใน CMD (1 = ExpressVPN, 2 = Proxy Webshare)
# เพื่อไม่ให้เปิด swap_bot.py ขึ้นมาถ้าผู้ใช้เลือกใช้ Proxy Webshare


# ============================================================
# IP-METER BYPASS — เซิร์ฟนับ (IP, login_count, window)
#   ชน cap -> block หน้าเข้าเกม (API cookie ยังใช้ได้ แต่ UI client เข้าไม่ได้)
#   ปลดโดย: นับ login per-IP ลง state, เว้นช่วงให้หลุดหน้าต่าง, สลับ fingerprint
#           ที่ไม่ผูกบัญชี (Android ID / build.prop / FCM / GAID) + airplane toggle
#           churn session token ของเกม - IP เดิม แต่ "เครื่อง" ใหม่ในสายตา server
# ============================================================
import json as _json
import hashlib as _hashlib
import random as _random

_IP_METER_PATH = "ip_meter.json"
_IP_METER_LOCK = _threading.Lock() if False else None
try:
    import threading as _threading2
    _IP_METER_LOCK = _threading2.Lock()
except Exception:
    pass

# สูตร cap ต่อหน้าต่าง (ชน -> block หน้าเกม)
_IP_WINDOWS = [(3600, 3), (6 * 3600, 8), (24 * 3600, 20)]


# ============================================================
# ALWAYS-ON 24/7 — ลูปไม่หยุด + IP pool rotation
#   รันบอตค้างไว้ 24 ชม. ไม่มีช่วงเฉย ๆ
#   โควตา IP เดียว = 20/วัน -> 1 บัญชียิงทุก ~70 นาที = พอ
#   หลายบัญชี หรือยิงถี่กว่านั้น -> ต้องมี IP pool (wg/)
#   ลูป: หา (บัญชี, IP) ที่ว่าง -> login -> cooldown ตามสูตร -> วนใหม่
# ============================================================


def _pool_pick_ip(wg_dir="wg"):
    """เลือก IP จาก wg/ pool ที่ 'ใกล้ว่างสุด' (รอน้อยสุด)
    คืน (conf_path, endpoint_ip, wait_seconds). ถ้าว่างทันที wait=0.
    ไม่มีไฟล์เลย -> คืน (None, 'local', wait=per-IP cap ปัจจุบัน)"""
    confs = _wg_list_configs(wg_dir) if "_wg_list_configs" in globals() else []
    if not confs:
        return None, "local", _ip_meter_cap_wait("local")
    best = None
    for c in confs:
        try:
            ep = _wg_endpoint(c)
        except Exception:
            ep = os.path.basename(c)
        w = _ip_meter_cap_wait(ep)
        if best is None or w < best[2]:
            best = (c, ep, w)
        if w <= 0:
            return c, ep, 0
    return best


def _always_on_cycle_delay():
    """ระยะหยุดระหว่างรอบลูปใหญ่ - ไม่ให้ busy loop
    base 60s + jitter 0-30s (เลียน user เปิดแอปแวบ ๆ)"""
    base = float(globals().get("config", {}).get("always_on_cycle_sec", 60) or 60)
    return base + _random.uniform(0, base * 0.5)


def _always_on_enabled():
    try:
        return bool(int(globals().get("config", {}).get("always_on", 0) or 0))
    except Exception:
        return False


# ============================================================
# ASN BLACKLIST — ตัดผู้ให้บริการ IP ทั้งเจ้าออกจาก pool
#   log: ทุก IP ที่ WG หมุนจาก whiskergalaxy.com (Windscribe/Datapacket ASN)
#   โดนตีตราแล้ว - สลับใน pool เดียวกัน = วนในแบล็กลิสต์เดียว
#   แก้: ตัดชื่อเจ้าของ ASN ออกจาก pool, สร้างแต่เซิร์ฟที่ไม่อยู่ใน blacklist
# ============================================================
# ASN blacklist ปิดถาวร: user ยืนยันซื้อ Windscribe (whiskergalaxy.com) 3 บัญชีมาใช้ -
# การ auto-prune ลบไฟล์ที่ generate ใหม่ทิ้งหมด = loop ตาย ไม่เหลือ .conf ใน pool
_ASN_BLACKLIST = set()


def _conf_in_asn_blacklist(conf_path):
    """ไฟล์ .conf นี้ชี้ไป ASN ที่ blacklist ไหม - อ่าน endpoint แล้วเช็กสาย hostname"""
    try:
        ep = _wg_endpoint(conf_path) or ""
    except Exception:
        return False
    ep_lower = ep.lower()
    # อ่าน comment ในไฟล์ด้วย กัน endpoint เป็น IP ไม่ใช่ hostname
    try:
        with open(conf_path, "r", encoding="utf-8") as f:
            body = f.read().lower()
    except Exception:
        body = ""
    for bad in _ASN_BLACKLIST:
        if bad in ep_lower or bad in body:
            return True
    return False


def _prune_blacklisted_confs(wg_dir):
    """ลบไฟล์ wg/*.conf ที่ชี้ไป ASN blacklist ออกทั้งหมด - เรียกก่อนเริ่มรอบใหม่"""
    try:
        confs = _wg_list_configs(wg_dir)
    except Exception:
        return 0
    gone = 0
    for c in confs:
        if _conf_in_asn_blacklist(c):
            try:
                os.remove(c)
                gone += 1
                print(f"[ASN] ลบ {os.path.basename(c)} - อยู่ใน ASN blacklist")
            except OSError:
                pass
    return gone


# ============================================================
# AUTH-FAIL CHURN — Authentication failed ไม่ใช่ IP block
#   fixokk popup = login server ปฏิเสธ device/cookie combo
#   สลับ WG ไม่ช่วย เพราะทุก IP ใน blacklisted ASN ก็เจอเหมือนกัน
#   แก้: churn fingerprint + replay บน IP เดิม 2 ครั้ง ก่อนค่อยสลับ WG
# ============================================================
def _auth_fail_action():
    """config auth_fail_action: 'churn' | 'swap_wg' (default churn)
    churn = fingerprint rotate + retry IP เดิม 2 ครั้งก่อนสลับ WG
    swap_wg = พฤติกรรมเก่า (สลับ WG ทันที)"""
    return str(globals().get("config", {}).get("auth_fail_action", "churn") or "churn").lower()


# ============================================================
# MOBILE NETWORK SPOOF — ปลอมให้ MuMu รายงานว่าใช้ 4G/LTE
#   เซิร์ฟเช็ก ConnectivityManager.getActiveNetworkInfo().getType()
#   TYPE_WIFI = 1 (default ของ MuMu) -> เซิร์ฟรู้ว่าไม่ใช่มือถือ
#   TYPE_MOBILE = 0 -> เซิร์ฟคิดว่าเล่นผ่าน SIM data
#   ยิง settings + prop ก่อน login ทุกครั้ง (idempotent)
# ============================================================
def _mobile_spoof_enabled():
    try:
        return bool(int(globals().get("config", {}).get("mobile_spoof", 1) or 0))
    except Exception:
        return False


# ============================================================
# BLIND MODE — ปิดตาบอตไม่ให้ตรวจ auth-fail
#   เซิร์ฟปฏิเสธจริง client เห็น error -> บอตเดิมจะสลับ WG วนไม่จบ
#   โหมดนี้: บอตไม่ detect fixokk/fixid/Authentication failed เลย
#            MITM เขียน response เป็น OK + Frida ซ่อน popup -> หน้าเกมเดินต่อ
#   ใช้คู่กับ no_proxy_mode=1 ที่เน็ตบ้าน IP เดียว
# ============================================================
def _blind_mode():
    try:
        return bool(int(globals().get("config", {}).get("blind_mode", 0) or 0))
    except Exception:
        return False


def _adb_prefix(adb_cmd, device_id=None):
    """Build `[adb_exe, '-s', device_id]` cleanly whether adb_cmd is a str or list."""
    if isinstance(adb_cmd, (list, tuple)):
        cmd = [str(x) for x in adb_cmd]
    else:
        cmd = [str(adb_cmd)]
    if device_id and "-s" not in cmd:
        cmd.extend(["-s", str(device_id)])
    return cmd


def _spoof_mobile_network(adb_cmd, device_id):
    """ตั้ง system prop ให้ Android รายงานตัวเองว่าเป็น mobile data
    - gsm.operator.alpha = ชื่อ carrier (AIS/TRUE-H/DTAC)
    - gsm.operator.numeric = MCC+MNC (ไทย: 520xx)
    - gsm.network.type = LTE
    - net.hostname = android-xxxx (เลียน device จริง)
    - ro.telephony.default_network = 9 (LTE/CDMA)
    MuMu ส่วนใหญ่ไม่มี SIM จริง -> ปลอม prop อย่างเดียวพอ เพราะเกมอ่าน prop ไม่ได้เช็กฮาร์ดแวร์"""
    if not _mobile_spoof_enabled():
        return
    # เลือก carrier แบบ deterministic ต่อ device_id -> จอเดียวกันได้ carrier เดิมเสมอ
    carriers = [
        ("AIS",         "52003"),   # AIS 1-2-Call
        ("TRUE-H",      "52004"),   # TrueMove H
        ("dtac",        "52005"),   # DTAC
        ("CAT",         "52001"),   # CAT (NT)
    ]
    pick = carriers[int(_hashlib.sha1(device_id.encode()).hexdigest(), 16) % len(carriers)]
    alpha, numeric = pick
    prefix = _adb_prefix(adb_cmd, device_id)
    cmds = [
        # SIM state - LOADED/READY = มี SIM
        ["shell", "setprop", "gsm.sim.state", "READY"],
        ["shell", "setprop", "gsm.sim.operator.alpha", alpha],
        ["shell", "setprop", "gsm.sim.operator.numeric", numeric],
        ["shell", "setprop", "gsm.sim.operator.iso-country", "th"],
        # network registered
        ["shell", "setprop", "gsm.operator.alpha", alpha],
        ["shell", "setprop", "gsm.operator.numeric", numeric],
        ["shell", "setprop", "gsm.operator.iso-country", "th"],
        ["shell", "setprop", "gsm.network.type", "LTE"],
        ["shell", "setprop", "gsm.operator.isroaming", "false"],
        # default data network = LTE (TelephonyManager.NETWORK_TYPE_LTE = 13)
        ["shell", "setprop", "ro.telephony.default_network", "9"],
        # บังคับ ConnectivityManager รายงาน TYPE_MOBILE
        ["shell", "settings", "put", "global", "preferred_network_mode", "9"],
        ["shell", "settings", "put", "global", "mobile_data", "1"],
    ]
    for c in cmds:
        try:
            subprocess.run([*prefix, *c], capture_output=True, timeout=5, check=False)
        except Exception:
            pass


# ============================================================
# MITM + FRIDA BYPASS — ตัดเซ็นเซอร์ที่เซิร์ฟ ไม่สนใจ IP
#   เซิร์ฟคืน 403/1052/1055 -> mitmdump เขียนทับเป็น 200 ก่อนถึงเกม
#   client อ่าน flag ipBlocked/deviceBlocked -> Frida flip เป็น false
#   เปิดครั้งเดียวต่อเครื่อง bot, แชร์ให้ทุกจอ (listen port เดียว)
# ============================================================
_MITM_PROC = [None]
_MITM_LOCK = _threading2.Lock() if "_threading2" in globals() else None


def _mitm_enabled():
    try:
        return bool(int(globals().get("config", {}).get("mitm_bypass", 0) or 0))
    except Exception:
        return False


def _frida_enabled():
    try:
        return bool(int(globals().get("config", {}).get("frida_bypass", 0) or 0))
    except Exception:
        return False


def _mitm_script_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "api", "lgr_mitm.py")


def _frida_script_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "api", "lgr_frida.js")


def _mitm_port():
    try:
        return int(globals().get("config", {}).get("mitm_port", 8888) or 8888)
    except Exception:
        return 8888


def _ensure_mitm_running():
    """เปิด mitmdump ครั้งเดียวต่อโปรเซสบอต - ทุกจอชี้ proxy เข้าพอร์ตเดียวกัน
    ปิดบอต = mitmdump ถูก kill ตาม (child process ของบอต)"""
    if not _mitm_enabled():
        return False
    lock = _MITM_LOCK or _threading2.Lock()
    with lock:
        if _MITM_PROC[0] and _MITM_PROC[0].poll() is None:
            return True
        script = _mitm_script_path()
        port = _mitm_port()
        if not os.path.exists(script):
            print(f"[MITM] ไม่เจอสคริปต์ {script} - ข้าม")
            return False
        exe = globals().get("config", {}).get("mitmdump_exe", "")
        # fallback: อ่าน bypass_paths.json ที่ setup_bypass.bat เซฟไว้
        if not exe or exe == "mitmdump":
            try:
                with open("bypass_paths.json", "r", encoding="utf-8") as f:
                    exe = _json.load(f).get("mitmdump_exe", "") or "mitmdump"
            except Exception:
                exe = "mitmdump"
        try:
            # transparent + script + ssl ignore cert errors ของ emulator CA
            _MITM_PROC[0] = subprocess.Popen(
                [exe, "-s", script, "--listen-port", str(port),
                 "--set", "block_global=false",
                 "--set", "ssl_insecure=true",
                 "--set", "console_eventlog_verbosity=warn"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0)
            _real_sleep(2.0)
            if _MITM_PROC[0].poll() is None:
                print(f"[MITM] mitmdump up on :{port}")
                return True
            print("[MITM] mitmdump ออกเองทันที - เช็ก mitmproxy ติดตั้งหรือยัง (pip install mitmproxy)")
            return False
        except FileNotFoundError:
            print(f"[MITM] ไม่เจอ {exe} - pip install mitmproxy หรือระบุ mitmdump_exe ใน config")
            return False


def _emu_set_proxy(adb_cmd, device_id, port):
    """ชี้อีมูไป mitmdump บน host - 10.0.2.2 = host-loopback จาก emulator"""
    host = "10.0.2.2"
    prefix = _adb_prefix(adb_cmd, device_id)
    cmds = [
        ["shell", "settings", "put", "global", "http_proxy", f"{host}:{port}"],
        ["shell", "settings", "put", "global", "https_proxy", f"{host}:{port}"],
    ]
    for c in cmds:
        try:
            subprocess.run([*prefix, *c], capture_output=True, timeout=6, check=False)
        except Exception:
            pass


def _emu_clear_proxy(adb_cmd, device_id):
    prefix = _adb_prefix(adb_cmd, device_id)
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    for c in (["shell", "settings", "put", "global", "http_proxy", ":0"],
              ["shell", "settings", "delete", "global", "http_proxy"],
              ["shell", "settings", "delete", "global", "https_proxy"],
              ["shell", "settings", "delete", "global", "global_http_proxy_host"],
              ["shell", "settings", "delete", "global", "global_http_proxy_port"],
              ["shell", "settings", "delete", "global", "proxy_exclusion_list"]):
        try:
            subprocess.run([*prefix, *c], capture_output=True, timeout=6, check=False, **kw)
        except Exception:
            pass


# ============================================================
# WEBSHARE PROXY POOL + LOCAL AUTH-FORWARDER BRIDGE
#   โหลด proxy.txt (รูปแบบ ip:port:user:pass จาก api-meoz)
#   เปิด local proxy forwarder ต่อ 1 จอ (127.0.0.1:<port>)
#   เพื่อเติม Proxy-Authorization ให้อีมู Android ที่ไม่รองรับ user:pass โดยตรง
# ============================================================
def _clean_webshare_base_user(user):
    """ตัด suffix -1..-99999 หรือ -rotate ออกจาก Webshare username เพื่อให้เติมเลข 1..N ได้ถูกต้อง"""
    u = str(user or "").strip()
    if not u:
        return ""
    u = re.sub(r"-(?:rotate|\d+)$", "", u, flags=re.IGNORECASE)
    return u.strip()


_WEBSHARE_FALLBACK_IPS = (
    "23.81.42.155", "23.81.44.13", "72.46.86.41", "72.46.86.5",
    "23.106.231.9", "173.234.67.227", "23.81.44.12", "180.149.230.245",
)


def _resolve_webshare_backbone_ips():
    import socket as _sock
    ips = []
    try:
        for info in _sock.getaddrinfo("p.webshare.io", 80, _sock.AF_INET, _sock.SOCK_STREAM):
            ip = info[4][0]
            if ip and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips if ips else list(_WEBSHARE_FALLBACK_IPS)


_WEBSHARE_BEST_PORT_CACHE = {}


def _pick_best_webshare_port(username, password, ip_index=1, timeout_sec=3.5):
    """ทดสอบพอร์ต Webshare Backbone (3128, 80, 9999) แบบขนานด้วย CONNECT จริง
    เลือกพอร์ตที่ตอบ 200 OK เร็วสุดอัตโนมัติ (หลบทั้ง ISP บล็อก 9999 และ MDES 302 บนพอร์ต 80)"""
    import base64 as _b64
    import socket as _sock
    import time as _t
    import concurrent.futures as _cf

    u = _clean_webshare_base_user(username)
    p = str(password or "").strip()
    cache_key = (u, p)
    if cache_key in _WEBSHARE_BEST_PORT_CACHE:
        return _WEBSHARE_BEST_PORT_CACHE[cache_key]

    tok = _b64.b64encode(f"{u}-{int(ip_index)}:{p}".encode("utf-8")).decode("ascii")
    req = (
        "CONNECT rangers-api.line-apps.com:443 HTTP/1.1\r\n"
        "Host: rangers-api.line-apps.com:443\r\n"
        f"Proxy-Authorization: Basic {tok}\r\n\r\n"
    ).encode("ascii")

    def _probe(port):
        t0 = _t.monotonic()
        s = None
        try:
            s = _sock.create_connection(("p.webshare.io", port), timeout=timeout_sec)
            s.settimeout(timeout_sec)
            s.sendall(req)
            resp = s.recv(512).decode("latin1", errors="replace")
            first = resp.split("\r\n", 1)[0]
            if " 200 " in first:
                return (port, int((_t.monotonic() - t0) * 1000))
        except Exception:
            pass
        finally:
            if s:
                try:
                    s.close()
                except Exception:
                    pass
        return None

    results = {}
    try:
        with _cf.ThreadPoolExecutor(max_workers=3) as ex:
            for r in ex.map(_probe, (3128, 9999, 80)):
                if r:
                    results[r[0]] = r[1]
    except Exception:
        pass

    # ลำดับความสำคัญ: 3128 (เร็ว + ไม่โดน MDES 302 บนพอร์ต 80 + ไม่โดนบล็อกเหมือน 9999) -> 9999 -> 80 (สำรองสุดท้าย)
    for pref_port in (3128, 9999, 80):
        if pref_port in results:
            best_port = pref_port
            best_ms = results[pref_port]
            _WEBSHARE_BEST_PORT_CACHE[cache_key] = best_port
            try:
                summary = ", ".join(f"{pt}({ms}ms)" for pt, ms in results.items())
                print(f"[WEBSHARE] Auto-port: เลือกพอร์ต {best_port} ({best_ms}ms) | ที่ผ่าน: {summary}")
            except Exception:
                pass
            return best_port

    return 3128


def ensure_webshare_backbone_file(username=None, password=None, ip_start=None, ip_count=None):
    """สร้างไฟล์ .webshare_backbone_pool.txt จาก Username + Password ในรูปแบบเดียวกับ proxy.txt เป๊ะ
    (s0001.<ip-dashes>.sslip.io:<port>:<user>-<i>:<pass>) และจำกัดช่วง IP จริงตาม webshare_ip_start / webshare_ip_count
    คืน path ของไฟล์ถ้ามี Username+Password ครบ หรือ None ถ้าไม่ได้ตั้งค่า"""
    _script_dir = os.path.dirname(os.path.abspath(__file__))
    # อ่านจาก configmain.json ล่าสุดบนดิสก์เสมอ เพื่อให้ค่า webshare_ip_start / webshare_ip_count มีผลจริงทุกครั้ง
    cfg = dict(globals().get("config") or {})
    try:
        import json as _json
        _cfg_p = os.path.join(_script_dir, "configmain.json")
        if os.path.isfile(_cfg_p):
            with open(_cfg_p, "r", encoding="utf-8", errors="replace") as _cf:
                _disk_cfg = _json.load(_cf)
            if isinstance(_disk_cfg, dict):
                cfg.update(_disk_cfg)
    except Exception:
        pass
    out_path = os.path.join(_script_dir, ".webshare_backbone_pool.txt")
    u = _clean_webshare_base_user(username if username is not None else cfg.get("webshare_username", ""))
    p = str(password if password is not None else cfg.get("webshare_password", "") or "").strip()
    if not u or not p or int(cfg.get("direct_game_only", 0) or 0):
        try:
            if os.path.isfile(out_path):
                os.remove(out_path)
        except OSError:
            pass
        return None
    try:
        st = max(1, int(ip_start if ip_start is not None else (cfg.get("webshare_ip_start", 1) or 1)))
    except Exception:
        st = 1
    try:
        cnt = max(1, min(5000, int(ip_count if ip_count is not None else (cfg.get("webshare_ip_count", 1000) or 1000))))
    except Exception:
        cnt = 1000
    _raw_port = cfg.get("webshare_port", 3128)
    try:
        bb_port = int(_raw_port or 3128)
    except Exception:
        bb_port = 3128
    bb_ips = _resolve_webshare_backbone_ips()
    lines = []
    for i in range(st, st + cnt):
        _ip_dash = bb_ips[(i - st) % len(bb_ips)].replace(".", "-")
        lines.append(f"s{i:04d}.{_ip_dash}.sslip.io:{bb_port}:{u}-{i}:{p}\n")
    content = "".join(lines)
    try:
        if os.path.isfile(out_path):
            with open(out_path, "r", encoding="utf-8", errors="replace") as _fr:
                if _fr.read() == content:
                    return out_path
        with open(out_path, "w", encoding="utf-8", newline="\n") as _fw:
            _fw.write(content)
        return out_path
    except OSError:
        return None


def test_webshare_credentials(username, password, ip_index=1, timeout_sec=8.0):
    """ทดสอบ Webshare Username + Password ผ่าน p.webshare.io:80 (~1 KB) คืน (ok, ip_or_err, ms)"""
    import base64 as _b64
    import socket as _sock
    import time as _t
    u = _clean_webshare_base_user(username)
    p = str(password or "").strip()
    if not u or not p:
        return False, "กรุณากรอก Username และ Password", 0
    _raw_port = config.get("webshare_port", 3128)
    try:
        bb_port = int(_raw_port or 3128)
    except Exception:
        bb_port = 3128
    t0 = _t.monotonic()
    s = None
    try:
        s = _sock.create_connection(("p.webshare.io", bb_port), timeout=timeout_sec)
        s.settimeout(timeout_sec)
        tok = _b64.b64encode(f"{u}-{int(ip_index)}:{p}".encode("utf-8")).decode("ascii")
        req = (
            "GET http://api.ipify.org/ HTTP/1.1\r\n"
            "Host: api.ipify.org\r\n"
            f"Proxy-Authorization: Basic {tok}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        s.sendall(req)
        buf = b""
        while len(buf) < 4096:
            ch = s.recv(1024)
            if not ch:
                break
            buf += ch
        ms = int((_t.monotonic() - t0) * 1000)
        head, _, body = buf.partition(b"\r\n\r\n")
        status_ln = head.split(b"\r\n", 1)[0].decode("latin-1", "ignore")
        if " 200 " in status_ln:
            ip = body.decode("utf-8", "replace").strip().splitlines()[0].strip()
            return True, ip, ms
        if " 407 " in status_ln:
            return False, "Username หรือ Password ไม่ถูกต้อง (407)", ms
        if " 402 " in status_ln:
            return False, "โควต้า Bandwidth Webshare หมด (402)", ms
        return False, f"เชื่อมต่อไม่ผ่าน ({status_ln[:40]})", ms
    except Exception as e:
        ms = int((_t.monotonic() - t0) * 1000)
        return False, f"{type(e).__name__}: {e}", ms
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def resolve_proxy_file(path=None):
    """ค้นหาไฟล์ proxy ที่จะใช้ (คืน full path หรือ None)
    ลำดับความสำคัญ:
      1) path ที่ระบุมาตรงๆ (ถ้ามี)
      1b) webshare_username + webshare_password ใน configmain.json -> Backbone p.webshare.io:80
      2) proxy-selected/selected.txt (จำถาวรจากเมนูเลือกครั้งแรก — ลบโฟลเดอร์ proxy-selected เพื่อเลือกใหม่)
         - ถ้าเขียนว่า NONE -> คืน None (ไม่ใช้ Proxy / ไป ExpressVPN)
         - ถ้าเขียนชื่อไฟล์ เช่น pc_proxy3.txt -> หาใน proxy-split/pc_proxy3.txt ก่อน แล้วค่อยหาในโฟลเดอร์หลัก
      3) pc_proxy1.txt .. pc_proxy99.txt (หรือ pc_proxy1 .. pc_proxy99 ไม่มีนามสกุล) ในโฟลเดอร์เดียวกับ login.py
      4) proxy.txt ในโฟลเดอร์เดียวกับ login.py
      5) bin/proxy.txt
    """
    if path and os.path.isfile(path):
        return path
    _bb_file = ensure_webshare_backbone_file()
    if _bb_file and os.path.isfile(_bb_file):
        return _bb_file
    _script_dir = os.path.dirname(os.path.abspath(__file__))

    # 2) เช็คค่าที่จำไว้ใน proxy-selected/selected.txt
    _sel_file = os.path.join(_script_dir, "proxy-selected", "selected.txt")
    if os.path.isfile(_sel_file):
        try:
            with open(_sel_file, "r", encoding="utf-8", errors="replace") as _sf:
                _saved = _sf.readline().strip()
            if _saved.upper() == "NONE":
                return None
            if _saved:
                for _cand in (
                    os.path.join(_script_dir, "proxy-split", _saved),
                    os.path.join(_script_dir, _saved),
                    _saved,
                ):
                    if os.path.isfile(_cand) and os.path.getsize(_cand) > 0:
                        return _cand
        except OSError:
            pass

    # 3) ตรวจจับ pc_proxy1 .. pc_proxy99 ในโฟลเดอร์หลัก (รองรับทั้ง .txt และไม่มีนามสกุล, ไม่สนตัวพิมพ์เล็ก/ใหญ่)
    try:
        pc_matches = []
        _pat = re.compile(r"^pc_proxy([1-9]|[1-9]\d)(\.txt)?$", re.IGNORECASE)
        for name in os.listdir(_script_dir):
            m = _pat.match(name)
            if not m:
                continue
            full = os.path.join(_script_dir, name)
            if os.path.isfile(full):
                try:
                    if os.path.getsize(full) > 0:
                        pc_matches.append((int(m.group(1)), 0 if (m.group(2) or "").lower() == ".txt" else 1, full))
                except OSError:
                    pass
        if pc_matches:
            pc_matches.sort()
            return pc_matches[0][2]
    except OSError:
        pass
    for cand in (
        os.path.join(_script_dir, "proxy.txt"),
        os.path.join(_script_dir, "bin", "proxy.txt"),
    ):
        if os.path.isfile(cand):
            return cand
    return None


def load_proxy_pool(path=None):
    """อ่านรายการ proxy จาก pc_proxy1..99 / proxy.txt (รองรับ ip:port:user:pass, user:pass@ip:port, http://..., ip:port)
    คืนค่า list ของ dict: {"host", "port", "user", "password", "raw"}"""
    import urllib.parse as _up
    chosen = resolve_proxy_file(path)
    if not chosen:
        return []
    try:
        with open(chosen, "r", encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh]
    except OSError:
        return []
    seen = set()
    pool = []
    for ln in lines:
        if not ln or ln.startswith(("#", ";")):
            continue
        if ln in seen:
            continue
        seen.add(ln)
        host = port = user = pwd = ""
        if "://" in ln:
            u = _up.urlparse(ln)
            host = u.hostname or ""
            port = int(u.port or 80)
            user = _up.unquote(u.username or "")
            pwd = _up.unquote(u.password or "")
        else:
            parts = ln.split(":")
            if "@" not in ln and len(parts) == 4 and parts[1].isdigit():
                host, port, user, pwd = parts[0], int(parts[1]), parts[2], parts[3]
            elif "@" in ln:
                auth_part, addr_part = ln.rsplit("@", 1)
                if ":" in auth_part:
                    user, pwd = auth_part.split(":", 1)
                if ":" in addr_part:
                    h, p = addr_part.rsplit(":", 1)
                    if p.isdigit():
                        host, port = h, int(p)
            elif len(parts) == 2 and parts[1].isdigit():
                host, port = parts[0], int(parts[1])
        if host and port:
            orig_host = host
            if host.lower().endswith(".sslip.io"):
                _hparts = host[:-9].split(".")
                if _hparts:
                    _octs = _hparts[-1].split("-")
                    if len(_octs) == 4 and all(o.isdigit() and 0 <= int(o) <= 255 for o in _octs):
                        host = ".".join(str(int(o)) for o in _octs)
            pool.append({
                "host": host,
                "port": int(port),
                "user": user,
                "password": pwd,
                "raw": f"{orig_host}:{int(port)}",
            })
    _raw_counts = {}
    for _e in pool:
        _raw_counts[_e["raw"]] = _raw_counts.get(_e["raw"], 0) + 1
    for _e in pool:
        if _raw_counts.get(_e["raw"], 0) > 1 and _e.get("user"):
            _e["raw"] = f"{_e['user']}@{_e['raw']}"
    return pool


class _WebshareProxyBridge:
    """Local HTTP/CONNECT proxy forwarder สำหรับ 1 จอ -> ยิงออก Webshare พร้อม Basic Auth"""

    def __init__(self, device_id, pool, cursor_ref, cursor_lock, bad_proxies=None, bad_lock=None,
                 dead_targets=None, dead_targets_lock=None, in_use=None, in_use_lock=None):
        import socket as _sock
        import threading as _thr
        self.device_id = device_id
        self._pool = pool
        self._cursor_ref = cursor_ref
        self._cursor_lock = cursor_lock
        self._lock = _thr.Lock()
        self._bad_proxies = bad_proxies if bad_proxies is not None else {}
        self._bad_lock = bad_lock if bad_lock is not None else _thr.Lock()
        self._dead_targets = dead_targets if dead_targets is not None else {}
        self._dead_targets_lock = dead_targets_lock if dead_targets_lock is not None else _thr.Lock()
        self._in_use = in_use if in_use is not None else {}
        self._in_use_lock = in_use_lock if in_use_lock is not None else _thr.Lock()
        self._active_upstreams = set()
        self._active_lock = _thr.Lock()
        self._current = self._pick_next()
        self._last_rotate_ts = 0.0
        self._stop_evt = _thr.Event()

        self._srv = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
        self._srv.setsockopt(_sock.SOL_SOCKET, _sock.SO_REUSEADDR, 1)
        self._srv.bind(("0.0.0.0", 0))
        self._srv.listen(128)
        self._srv.settimeout(1.0)
        self.local_port = self._srv.getsockname()[1]

        self._accept_thread = _thr.Thread(target=self._serve_loop, daemon=True, name=f"WSBridge-{device_id}")
        self._accept_thread.start()

    def _claim_in_use(self, new_raw, old_raw=None):
        with self._in_use_lock:
            for _k in [r for r, d in self._in_use.items() if d == self.device_id]:
                del self._in_use[_k]
            self._in_use[new_raw] = self.device_id
        with self._bad_lock:
            self._bad_proxies.pop(new_raw, None)

    def _release_in_use(self):
        with self._in_use_lock:
            for k in [r for r, d in self._in_use.items() if d == self.device_id]:
                del self._in_use[k]

    def _pick_next(self, exclude_raw=None):
        import time as _t
        with self._cursor_lock:
            n = len(self._pool)
            now = _t.time()
            fallback_free = None
            fallback_any = None
            for _ in range(n):
                if self._cursor_ref[0] > 0 and self._cursor_ref[0] % n == 0:
                    try:
                        _random.SystemRandom().shuffle(self._pool)
                    except Exception:
                        _random.shuffle(self._pool)
                idx = self._cursor_ref[0] % n
                self._cursor_ref[0] += 1
                cand = self._pool[idx]
                raw = cand["raw"]
                if exclude_raw and n > 1 and raw == exclude_raw:
                    continue
                if fallback_any is None:
                    fallback_any = cand
                with self._in_use_lock:
                    owner = self._in_use.get(raw)
                if owner is not None and owner != self.device_id:
                    continue
                if fallback_free is None:
                    fallback_free = cand
                with self._bad_lock:
                    exp = self._bad_proxies.get(raw, 0.0)
                if exp <= now:
                    self._claim_in_use(raw, old_raw=exclude_raw)
                    return cand
            with self._bad_lock:
                cleared = len(self._bad_proxies)
                self._bad_proxies.clear()
            if cleared > 0:
                print(f"[WEBSHARE] [{self.device_id}] [POOL-RESET] Proxy สำรองเหลือ 0 -> ดึง Proxy ที่พักทั้งหมด ({cleared} IP) กลับมาใช้ใหม่ทันที!")
            try:
                _random.SystemRandom().shuffle(self._pool)
            except Exception:
                _random.shuffle(self._pool)
            self._cursor_ref[0] = 0
            for _i, cand in enumerate(self._pool):
                raw = cand["raw"]
                if exclude_raw and n > 1 and raw == exclude_raw:
                    continue
                with self._in_use_lock:
                    owner = self._in_use.get(raw)
                if owner is None or owner == self.device_id:
                    self._cursor_ref[0] = _i + 1
                    self._claim_in_use(raw, old_raw=exclude_raw)
                    return cand
            chosen = fallback_free or fallback_any or self._pool[0]
            self._claim_in_use(chosen["raw"], old_raw=exclude_raw)
            return chosen

    def mark_bad(self, raw, ttl_sec=75.0):
        import time as _t
        if ttl_sec <= 0:
            return
        now = _t.time()
        with self._in_use_lock:
            in_use_keys = set(self._in_use.keys())
        in_use_n = len(in_use_keys)
        tot = len(self._pool)
        non_active = max(0, tot - in_use_n)
        low_water = 0 if non_active <= 1 else max(1, min(5, non_active // 10))
        cleared = 0
        with self._bad_lock:
            for _k in [k for k, exp in self._bad_proxies.items() if exp <= now or k in in_use_keys]:
                del self._bad_proxies[_k]
            if raw not in in_use_keys:
                self._bad_proxies[raw] = now + ttl_sec
            spare = max(0, tot - in_use_n - len(self._bad_proxies))
            if self._bad_proxies and tot > in_use_n and spare <= low_water:
                cleared = len(self._bad_proxies)
                self._bad_proxies.clear()
        if cleared > 0:
            print(f"[WEBSHARE] [POOL-RESET] Proxy สำรองใกล้หมด (<= {low_water}) -> ดึง Proxy ที่พักทั้งหมด ({cleared} IP) กลับมาเวียนใช้ใหม่ทันที!")

    def _is_target_dead(self, host, port):
        import time as _t
        key = (host, int(port))
        with self._dead_targets_lock:
            exp = self._dead_targets.get(key, 0.0)
        return exp > _t.time()

    def _mark_target_dead(self, host, port, ttl_sec=60.0):
        import time as _t
        key = (host, int(port))
        with self._dead_targets_lock:
            self._dead_targets[key] = _t.time() + ttl_sec

    def _register_upstream(self, sock):
        with self._active_lock:
            self._active_upstreams.add(sock)

    def _unregister_upstream(self, sock):
        with self._active_lock:
            self._active_upstreams.discard(sock)

    def _drop_active_upstreams(self):
        """ปิด socket ค้างที่กำลังวิ่งผ่าน Proxy ตัวเก่า เพื่อให้เกมเปิดการเชื่อมต่อใหม่ผ่าน Proxy ตัวใหม่ทันที"""
        with self._active_lock:
            socks = list(self._active_upstreams)
            self._active_upstreams.clear()
        for s in socks:
            try:
                s.shutdown(2)
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass

    def current_label(self):
        with self._lock:
            return self._current["raw"]

    def rotate(self, reason="", cooldown_sec=5.0, expected_raw=None, mark_current_bad_ttl=0.0, drop_active=False):
        import time as _t
        now = _t.time()
        with self._lock:
            old_raw = self._current["raw"]
            # CAS: ถ้าเธรดอื่นสลับหนี expected_raw ไปแล้ว ไม่ต้องสลับซ้ำ (กันพายุสลับ 6-10 รอบติด)
            if expected_raw is not None and old_raw != expected_raw:
                return old_raw
            if cooldown_sec > 0 and (now - self._last_rotate_ts < cooldown_sec):
                return None
            self._last_rotate_ts = now
            self._current = self._pick_next(exclude_raw=old_raw)
            lbl = self._current["raw"]
            if mark_current_bad_ttl > 0:
                self.mark_bad(old_raw, ttl_sec=mark_current_bad_ttl)
        if drop_active:
            self._drop_active_upstreams()
        msg = f"[WEBSHARE] [{self.device_id}] สลับ Proxy -> {lbl}" + (f" ({reason})" if reason else "") + "\n"
        try:
            sys.stdout.write(msg)
            sys.stdout.flush()
        except Exception:
            pass
        return lbl

    def stop(self):
        self._stop_evt.set()
        self._release_in_use()
        self._drop_active_upstreams()
        try:
            self._srv.close()
        except Exception:
            pass

    def _serve_loop(self):
        import socket as _sock
        import threading as _thr
        while not self._stop_evt.is_set():
            try:
                cli, _ = self._srv.accept()
            except _sock.timeout:
                continue
            except OSError:
                break
            _thr.Thread(target=self._handle_client, args=(cli,), daemon=True).start()

    @staticmethod
    def _parse_tls_sni(data):
        try:
            if len(data) < 43 or data[0] != 0x16:
                return ""
            p = 5 + 4 + 2 + 32
            sid_len = data[p]
            p += 1 + sid_len
            if p + 2 > len(data):
                return ""
            cs_len = int.from_bytes(data[p:p + 2], "big")
            p += 2 + cs_len
            if p >= len(data):
                return ""
            comp_len = data[p]
            p += 1 + comp_len
            if p + 2 > len(data):
                return ""
            ext_total = int.from_bytes(data[p:p + 2], "big")
            p += 2
            end = min(len(data), p + ext_total)
            while p + 4 <= end:
                et = int.from_bytes(data[p:p + 2], "big")
                el = int.from_bytes(data[p + 2:p + 4], "big")
                body = data[p + 4:p + 4 + el]
                if et == 0 and len(body) >= 5:
                    name_len = int.from_bytes(body[3:5], "big")
                    return body[5:5 + name_len].decode("latin-1", "ignore").strip()
                p += 4 + el
        except Exception:
            pass
        return ""

    @staticmethod
    def _tune_sock(s):
        import socket as _sock
        try:
            s.setsockopt(_sock.IPPROTO_TCP, _sock.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            s.setsockopt(_sock.SOL_SOCKET, _sock.SO_KEEPALIVE, 1)
            if hasattr(_sock, "SIO_KEEPALIVE_VALS"):
                s.ioctl(_sock.SIO_KEEPALIVE_VALS, (1, 25000, 5000))
        except OSError:
            pass

    # โดเมนขยะ/โฆษณา/Telemetry ของ MuMu และ SDK ที่ไม่เกี่ยวกับเกม LINE Rangers
    # ตัดทิ้งทันทีไม่ให้กินโควต้า connection (500 concurrent) ของ Webshare Proxy
    _JUNK_HOST_SUFFIXES = (
        "mumu.163.com", "netease.com", "163.com", "easebar.com", "nie.netease.com",
        "appsflyer.com", "appsflyersdk.com", "adjust.com", "crashlytics.com",
        "doubleclick.net", "googlesyndication.com", "googleadservices.com",
        "app-measurement.com", "firebaselogging-pa.googleapis.com",
        "firebaseinstallations.googleapis.com", "firebaseremoteconfig.googleapis.com",
        "mtalk.google.com",
        "unityads.unity3d.com", "vungle.com", "applovin.com", "ironsrc.com",
        "admob.com", "mopub.com", "scorecardresearch.com",
    )

    _CRITICAL_GAME_HOST_SUFFIXES = (
        "line-apps.com", "line.me", "line-scdn.net", "linecorp.com",
        "naver.jp", "naver.com",
    )

    @classmethod
    def _is_junk_host(cls, host):
        h = (host or "").lower().rstrip(".")
        if not h:
            return False
        return any(h == s or h.endswith("." + s) for s in cls._JUNK_HOST_SUFFIXES)

    @classmethod
    def _is_critical_game_host(cls, host):
        h = (host or "").lower().rstrip(".")
        if not h:
            return False
        return any(h == s or h.endswith("." + s) for s in cls._CRITICAL_GAME_HOST_SUFFIXES)

    def warmup_probe(self):
        import socket as _sock
        import base64 as _b64
        import time as _t
        t0 = _t.monotonic()
        for attempt in range(5):
            with self._lock:
                proxy_cfg = dict(self._current)
            auth_hdr = ""
            if proxy_cfg.get("user") or proxy_cfg.get("password"):
                token = _b64.b64encode(
                    f"{proxy_cfg['user']}:{proxy_cfg['password']}".encode("utf-8")
                ).decode("ascii")
                auth_hdr = f"Proxy-Authorization: Basic {token}\r\n"
            up = None
            try:
                up = _sock.create_connection((proxy_cfg["host"], proxy_cfg["port"]), timeout=5.0)
                up.settimeout(6.0)
                req = (
                    "CONNECT rangers-api.line-apps.com:443 HTTP/1.1\r\n"
                    "Host: rangers-api.line-apps.com:443\r\n"
                    f"{auth_hdr}"
                    "Proxy-Connection: keep-alive\r\n\r\n"
                ).encode("latin-1")
                up.sendall(req)
                resp = b""
                while b"\r\n\r\n" not in resp and len(resp) < 8192:
                    chunk = up.recv(2048)
                    if not chunk:
                        break
                    resp += chunk
                if b" 200 " in resp.split(b"\r\n", 1)[0]:
                    ms = int((_t.monotonic() - t0) * 1000)
                    print(f"[WEBSHARE] [{self.device_id}] ✓ Boot Warmup OK -> {proxy_cfg['raw']} ({ms}ms)")
                    return True
            except Exception:
                pass
            finally:
                if up is not None:
                    try:
                        up.close()
                    except Exception:
                        pass
            if attempt < 4:
                self.rotate(
                    "boot-warmup-fail",
                    cooldown_sec=0.0,
                    expected_raw=proxy_cfg["raw"],
                    mark_current_bad_ttl=75.0,
                    drop_active=False,
                )
        return False

    def _open_upstream_connect(self, host, port):
        import socket as _sock
        import base64 as _b64
        if self._is_junk_host(host) or int(port) not in (80, 443, 8080, 8443):
            raise OSError(f"blocked junk/non-web host {host}:{port}")
        critical_host = self._is_critical_game_host(host)
        if not critical_host and self._is_target_dead(host, port):
            raise OSError(f"target {host}:{port} recently unreachable")
        last_err = None
        target_fail_proxies = set()
        max_attempts = 5 if critical_host else 4
        for attempt in range(max_attempts):
            with self._lock:
                proxy_cfg = dict(self._current)
            auth_hdr = ""
            if proxy_cfg.get("user") or proxy_cfg.get("password"):
                token = _b64.b64encode(
                    f"{proxy_cfg['user']}:{proxy_cfg['password']}".encode("utf-8")
                ).decode("ascii")
                auth_hdr = f"Proxy-Authorization: Basic {token}\r\n"
            up = None
            phase = "tcp"
            try:
                # ขั้นที่ 1: เชื่อม TCP ไปที่ตัว Proxy เอง (timeout 7s กันพังตอน 15 จอเปิดพร้อมกัน)
                up = _sock.create_connection((proxy_cfg["host"], proxy_cfg["port"]), timeout=7.0)
                phase = "connect"
                # ขั้นที่ 2: สั่ง Proxy CONNECT ไปยังปลายทาง host:port
                up.settimeout(12.0)
                connect_req = (
                    f"CONNECT {host}:{port} HTTP/1.1\r\n"
                    f"Host: {host}:{port}\r\n"
                    f"{auth_hdr}"
                    f"Proxy-Connection: keep-alive\r\n\r\n"
                ).encode("latin-1")
                up.sendall(connect_req)
                resp = b""
                while b"\r\n\r\n" not in resp and len(resp) < 16384:
                    chunk = up.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
                status_ln = resp.split(b"\r\n", 1)[0]
                if b" 200 " in status_ln:
                    self._register_upstream(up)
                    return up, resp
                try:
                    up.close()
                except Exception:
                    pass
                up = None
                last_err = OSError(f"upstream CONNECT {status_ln!r}")
                is_proxy_fault = (not status_ln) or any(
                    c in status_ln for c in (b" 407 ", b" 402 ", b" 429 ", b" 503 ")
                )
                if is_proxy_fault or critical_host:
                    if attempt + 1 < max_attempts:
                        self.rotate(
                            f"proxy-non200:{status_ln.decode('latin-1', 'ignore')[:24]}",
                            cooldown_sec=0.0,
                            expected_raw=proxy_cfg["raw"],
                            mark_current_bad_ttl=75.0,
                            drop_active=False,
                        )
                    continue
                target_fail_proxies.add(proxy_cfg["raw"])
                if len(target_fail_proxies) >= 2:
                    self._mark_target_dead(host, port, ttl_sec=60.0)
                    break
                self.rotate(
                    f"connect-non200->{host}",
                    cooldown_sec=0.0,
                    expected_raw=proxy_cfg["raw"],
                    mark_current_bad_ttl=45.0,
                )
            except Exception as e:
                last_err = e
                if up is not None:
                    try:
                        up.close()
                    except Exception:
                        pass
                if phase == "tcp" or critical_host or isinstance(e, (ConnectionRefusedError, ConnectionResetError, BrokenPipeError)):
                    if attempt + 1 < max_attempts:
                        self.rotate(
                            f"proxy-err:{type(e).__name__}",
                            cooldown_sec=0.0,
                            expected_raw=proxy_cfg["raw"],
                            mark_current_bad_ttl=60.0,
                            drop_active=False,
                        )
                    continue
                target_fail_proxies.add(proxy_cfg["raw"])
                if len(target_fail_proxies) >= 2:
                    self._mark_target_dead(host, port, ttl_sec=60.0)
                    break
                if attempt + 1 < max_attempts:
                    self.rotate(
                        f"target-timeout:{host}",
                        cooldown_sec=0.0,
                        expected_raw=proxy_cfg["raw"],
                        mark_current_bad_ttl=45.0,
                    )
        raise last_err or OSError("upstream proxy connect failed")

    @staticmethod
    def _relay(sock_a, sock_b):
        import select as _sel
        import time as _t
        socks = [sock_a, sock_b]
        for s in socks:
            try:
                s.setblocking(False)
            except OSError:
                pass
        last_io = _t.monotonic()
        try:
            while True:
                r, _, err = _sel.select(socks, [], socks, 5.0)
                if err:
                    break
                if not r:
                    if _t.monotonic() - last_io > 120.0:
                        break
                    continue
                last_io = _t.monotonic()
                for s in r:
                    dst = sock_b if s is sock_a else sock_a
                    try:
                        data = s.recv(32768)
                    except BlockingIOError:
                        continue
                    if not data:
                        return
                    view = memoryview(data)
                    sent = 0
                    while sent < len(view):
                        try:
                            n = dst.send(view[sent:])
                            if n <= 0:
                                return
                            sent += n
                        except BlockingIOError:
                            _, w, _ = _sel.select([], [dst], [], 5.0)
                            if not w:
                                return
        except Exception:
            pass

    def _handle_client(self, cli):
        import socket as _sock
        import base64 as _b64
        up = None
        try:
            self._tune_sock(cli)
            cli.settimeout(20.0)
            peek = cli.recv(8192, _sock.MSG_PEEK)
            if not peek:
                return

            # 1) Transparent TLS redirect (iptables DNAT -> ClientHello with SNI)
            if peek[0:1] == b"\x16":
                sni = self._parse_tls_sni(peek)
                if not sni:
                    return
                up, _ = self._open_upstream_connect(sni, 443)
                self._tune_sock(up)
                self._relay(cli, up)
                return

            # 2) Explicit HTTP CONNECT or HTTP request (global http_proxy / transparent port 80)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 65536:
                chunk = cli.recv(8192)
                if not chunk:
                    return
                buf += chunk
            sep = buf.find(b"\r\n\r\n")
            if sep < 0:
                return
            head_bytes = buf[:sep]
            rest = buf[sep + 4:]
            lines = head_bytes.split(b"\r\n")
            if not lines:
                return
            req_line = lines[0].decode("latin-1", errors="replace")
            parts = req_line.split(" ", 2)
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]

            if method == "CONNECT":
                if ":" in target:
                    h, p_s = target.rsplit(":", 1)
                    port = int(p_s) if p_s.isdigit() else 443
                else:
                    h, port = target, 443
                up, _ = self._open_upstream_connect(h.strip("[]"), port)
                self._tune_sock(up)
                cli.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if rest:
                    up.sendall(rest)
                self._relay(cli, up)
                return

            # Plain HTTP (explicit http://... OR transparent port 80 with Host header)
            import urllib.parse as _up
            if target.lower().startswith(("http://", "https://")):
                sp = _up.urlsplit(target)
                host = sp.hostname or ""
                port = sp.port or (443 if sp.scheme == "https" else 80)
                rel = (sp.path or "/") + (f"?{sp.query}" if sp.query else "")
                first_out = f"{method} {rel} HTTP/1.1".encode("latin-1")
            else:
                host_hdr = ""
                for ln in lines[1:]:
                    if ln.lower().startswith(b"host:"):
                        host_hdr = ln.split(b":", 1)[1].decode("latin-1", "ignore").strip()
                        break
                if ":" in host_hdr:
                    h, p_s = host_hdr.rsplit(":", 1)
                    host = h.strip("[]")
                    port = int(p_s) if p_s.isdigit() else 80
                else:
                    host, port = host_hdr.strip("[]"), 80
                first_out = lines[0]
            if not host:
                return

            up, _ = self._open_upstream_connect(host, port)
            self._tune_sock(up)
            filtered_headers = [
                ln for ln in lines[1:]
                if not ln.lower().startswith((b"proxy-authorization:", b"proxy-connection:", b"connection:"))
            ]
            filtered_headers.append(b"Connection: close")
            rebuilt = first_out + b"\r\n" + b"\r\n".join(filtered_headers) + b"\r\n\r\n" + rest
            up.sendall(rebuilt)
            self._relay(cli, up)
        except Exception:
            try:
                cli.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except Exception:
                pass
        finally:
            try:
                cli.close()
            except Exception:
                pass
            if up is not None:
                self._unregister_upstream(up)
                try:
                    up.close()
                except Exception:
                    pass


class _WebshareProxyManager:
    """จัดการ proxy.txt + local bridge ของทุกจอ และเฝ้า trigger เพื่อสลับ IP อัตโนมัติ"""

    def __init__(self, devices, pool):
        import threading as _thr
        import socket as _sock
        import zlib as _zlib

        # 1) จัดเรียงคงที่ตาม IP:Port ก่อนแบ่งโซนข้ามเครื่อง (proxy_shard เช่น "1/5" หรือ offset ตาม hostname)
        base_pool = sorted(list(pool), key=lambda x: x["raw"])
        shard_spec = (os.environ.get("LGR_PROXY_SHARD", "") or str(config.get("proxy_shard", "") or "")).strip()
        shard_label = ""
        if "/" in shard_spec:
            try:
                _k_s, _t_s = shard_spec.split("/", 1)
                _k, _t = int(_k_s), int(_t_s)
                if 1 <= _k <= _t and len(base_pool) >= _t:
                    base_pool = [p for i, p in enumerate(base_pool) if (i % _t) == (_k - 1)]
                    shard_label = f"shard {_k}/{_t} -> {len(base_pool)} IP"
            except Exception:
                pass
        if not shard_label and len(base_pool) > 1:
            # หมุนจุดเริ่มต้นตามชื่อเครื่อง (hostname) เพื่อให้แต่ละ PC เริ่มคนละโซนของ proxy.txt อัตโนมัติ
            try:
                _hn = _sock.gethostname() or "host"
            except Exception:
                _hn = "host"
            _off = _zlib.crc32(_hn.encode("utf-8", "ignore")) % len(base_pool)
            base_pool = base_pool[_off:] + base_pool[:_off]
            shard_label = f"host={_hn} offset={_off}/{len(base_pool)}"

        self.pool = base_pool
        self.cursor = [0]
        self.cursor_lock = _thr.Lock()
        self.bad_proxies = {}
        self.bad_lock = _thr.Lock()
        self.dead_targets = {}
        self.dead_targets_lock = _thr.Lock()
        self.in_use = {}
        self.in_use_lock = _thr.Lock()
        self.bridges = {}
        self._last_rotate_ts = 0.0
        self._stop_evt = _thr.Event()
        self._script_dir = os.path.dirname(os.path.abspath(__file__))
        self._trigger_path = os.path.join(self._script_dir, ".webshare_rotate_trigger")
        self._ports_path = os.path.join(self._script_dir, ".webshare_ports.json")
        try:
            if os.path.exists(self._trigger_path):
                os.remove(self._trigger_path)
        except OSError:
            pass

        # เปิด Windows Firewall ให้ python.exe ก่อน bind 0.0.0.0 กันหน้าต่าง Firewall เด้ง
        if os.name == "nt":
            try:
                _kw = {"creationflags": subprocess.CREATE_NO_WINDOW}
                subprocess.run(
                    ["netsh", "advfirewall", "firewall", "add", "rule",
                     "name=LGR_Python_Webshare", "dir=in", "action=allow",
                     f"program={sys.executable}", "enable=yes"],
                    capture_output=True, timeout=4, check=False, **_kw
                )
            except Exception:
                pass

        # 2) ใช้พูลรวมทุกจอ + in_use lock กันชนซ้ำ 100% + auto-reset ทันทีเมื่อสำรองเหลือ 0
        dev_list = list(devices)
        try:
            _random.SystemRandom().shuffle(self.pool)
        except Exception:
            _random.shuffle(self.pool)
        print(f"[WEBSHARE] ใช้พูลรวม {len(self.pool)} IP ({len(dev_list)} จอ, in_use lock + auto-reset เมื่อสำรอง=0 | {shard_label})")

        ports_map = {}
        for dev in dev_list:
            br = _WebshareProxyBridge(
                dev, self.pool, self.cursor, self.cursor_lock,
                self.bad_proxies, self.bad_lock,
                self.dead_targets, self.dead_targets_lock,
                self.in_use, self.in_use_lock,
            )
            self.bridges[dev] = br
            ports_map[dev] = br.local_port
            print(f"[WEBSHARE] {dev} -> 10.0.2.2:{br.local_port} => {br.current_label()} (pool {len(self.pool)} IP)")

        # Parallel boot warmup: ตรวจ Proxy เริ่มต้นของทุกจอว่า CONNECT เข้าเกมได้จริงก่อนเริ่มบอท
        try:
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=max(1, min(20, len(self.bridges) or 1))) as _ex:
                list(_ex.map(lambda b: b.warmup_probe(), self.bridges.values()))
        except Exception:
            pass

        os.environ["LGR_WEBSHARE_PORTS"] = _json.dumps(ports_map)
        try:
            with open(self._ports_path, "w", encoding="utf-8") as f:
                _json.dump(ports_map, f)
        except Exception:
            pass

        global _ACTIVE_WEBSHARE_MANAGER
        _ACTIVE_WEBSHARE_MANAGER = self

        self._watch_thread = _thr.Thread(target=self._watch_triggers, daemon=True, name="WSRotateWatch")
        self._watch_thread.start()

    def rotate_for(self, reason="", cooldown_sec=5.0, mark_bad_ttl=60.0, drop_active=False):
        """สลับ Proxy ทันทีในหน่วยความจำ (0ms)
        - cooldown 12 วิ + ไม่ตัด socket กลางทางตอน fixnet/fixnetv3 (กันตัดสายที่กำลังโหลดจนเด้ง fixnet ซ้ำ)
        - จะตัด socket เก่า (drop_active=True) เฉพาะตอนรีสตาร์ทแอป (alert2-clear / reroll / force-stop / fixid-15)"""
        reason_s = str(reason or "")
        low = reason_s.lower()
        is_hard = any(k in low for k in ("alert2-clear", "reroll", "force-stop", "fixid-15", "login-failed"))
        is_soft_fast = "soft-" in low
        cd = 2.0 if (is_hard or is_soft_fast) else cooldown_sec
        bad_ttl = 45.0 if ((is_hard or is_soft_fast) and "reroll" not in low) else (0.0 if "reroll" in low else min(float(mark_bad_ttl), 25.0))
        do_drop = True if is_hard else drop_active
        matched = False
        for dev, br in self.bridges.items():
            if dev in reason_s:
                br.rotate(
                    reason=reason_s,
                    cooldown_sec=cd,
                    mark_current_bad_ttl=bad_ttl,
                    drop_active=do_drop,
                )
                matched = True
        if not matched:
            trimmed = low.strip()
            if trimmed == "all" or trimmed.startswith("all ") or "rotate-all" in trimmed:
                for br in self.bridges.values():
                    br.rotate(
                        reason=reason_s,
                        cooldown_sec=cd,
                        mark_current_bad_ttl=bad_ttl,
                        drop_active=do_drop,
                    )

    def _watch_triggers(self):
        import time as _t
        while not self._stop_evt.is_set():
            try:
                if os.path.exists(self._trigger_path):
                    with open(self._trigger_path, "r", encoding="utf-8", errors="replace") as f:
                        lines = [ln.strip() for ln in f if ln.strip()]
                    try:
                        os.remove(self._trigger_path)
                    except OSError:
                        pass
                    for reason in lines:
                        self.rotate_for(reason)
            except Exception:
                pass
            _t.sleep(0.5)

    def get_proxy_stats(self):
        import time as _t
        now = _t.time()
        total = len(self.pool)
        with self.in_use_lock:
            in_use_keys = set(self.in_use.keys())
        used = max(len(self.bridges), len(in_use_keys)) if self.bridges else len(in_use_keys)
        non_active = max(0, total - used)
        low_water = 0 if non_active <= 1 else max(1, min(5, non_active // 10))
        cleared = 0
        with self.bad_lock:
            for _k in [k for k, exp in self.bad_proxies.items() if exp <= now or k in in_use_keys]:
                del self.bad_proxies[_k]
            if self.bad_proxies and total > used and max(0, total - used - len(self.bad_proxies)) <= low_water:
                cleared = len(self.bad_proxies)
                self.bad_proxies.clear()
            bad = len(self.bad_proxies)
        if cleared > 0:
            print(f"[WEBSHARE] [POOL-RESET] Proxy สำรองใกล้หมด (<= {low_water}) -> ดึง Proxy ที่พักทั้งหมด ({cleared} IP) กลับมาเวียนใช้ใหม่ทันที!")
        spare = max(0, total - used - bad)
        return {"total": total, "used": used, "bad": bad, "spare": spare}

    def stop(self):
        global _ACTIVE_WEBSHARE_MANAGER
        if _ACTIVE_WEBSHARE_MANAGER is self:
            _ACTIVE_WEBSHARE_MANAGER = None
        self._stop_evt.set()
        for br in self.bridges.values():
            br.stop()


class _RustWebshareProxyManager:
    """เรียกใช้ ws_proxy_bridge.exe (Rust/Tokio async proxy bridge) แทน Python bridge
    - ไม่มี GIL, กิน RAM ต่ำมาก (~10-20MB), รับหลายพัน connection พร้อมกันไม่สะดุด"""

    MIN_BRIDGE_VERSION = 8

    @staticmethod
    def _kill_running_bridges():
        if os.name != "nt":
            return
        _kw = {"creationflags": subprocess.CREATE_NO_WINDOW}
        for _im in ("ws_proxy_bridge.exe", "ws_proxy_bridge_v3.exe"):
            try:
                subprocess.run(["taskkill", "/F", "/IM", _im], capture_output=True, timeout=3, check=False, **_kw)
            except Exception:
                pass

    @classmethod
    def find_exe(cls):
        import hashlib as _hl
        import time as _t
        base = os.path.dirname(os.path.abspath(__file__))
        cls._kill_running_bridges()

        # อัปเดต bin/ws_proxy_bridge.exe อัตโนมัติจาก _ws_bridge_bin.py (แก้ปัญหา autoupdate.bat ตัวเก่าข้าม/ติดล็อกไฟล์ .exe)
        try:
            import _ws_bridge_bin as _wbb
            expected_sha = getattr(_wbb, "BRIDGE_SHA256", "")
            if expected_sha:
                bin_dir = os.path.join(base, "bin")
                os.makedirs(bin_dir, exist_ok=True)
                targets = (
                    os.path.join(bin_dir, "ws_proxy_bridge.exe"),
                    os.path.join(bin_dir, "ws_proxy_bridge_v3.exe"),
                )
                for p in targets:
                    if os.path.isfile(p):
                        try:
                            with open(p, "rb") as _fh:
                                if _hl.sha256(_fh.read()).hexdigest().lower() == expected_sha.lower():
                                    return p
                        except Exception:
                            pass
                raw_bytes = _wbb.get_exe_bytes()
                for p in targets:
                    for _ in range(3):
                        try:
                            with open(p, "wb") as _fw:
                                _fw.write(raw_bytes)
                            print(f"[WEBSHARE] อัปเดต {os.path.basename(p)} เป็นเวอร์ชันล่าสุด (v{cls.MIN_BRIDGE_VERSION}) เรียบร้อย ✓")
                            return p
                        except OSError:
                            cls._kill_running_bridges()
                            _t.sleep(0.4)
        except Exception as _e:
            print(f"[WEBSHARE] auto-extract ws_proxy_bridge skip: {_e}")

        for rel in (
            os.path.join("bin", "ws_proxy_bridge.exe"),
            os.path.join("bin", "ws_proxy_bridge_v3.exe"),
            "ws_proxy_bridge.exe",
            os.path.join("ws_proxy_bridge", "target", "release", "ws_proxy_bridge.exe"),
        ):
            p = os.path.join(base, rel)
            if os.path.isfile(p):
                return p
        return None

    def __init__(self, exe_path, devices, proxy_file=None):
        import atexit as _atexit
        import threading as _thr
        import time as _t
        self._script_dir = os.path.dirname(os.path.abspath(__file__))
        self._ports_path = os.path.join(self._script_dir, ".webshare_ports.json")
        self._trigger_path = os.path.join(self._script_dir, ".webshare_rotate_trigger")
        self._control_port = 0
        self._proc = None
        self._stdin_pipe = None

        if not proxy_file:
            proxy_file = resolve_proxy_file()
        if not proxy_file or not os.path.isfile(proxy_file):
            raise FileNotFoundError("proxy.txt / pc_proxy1..99 not found")

        if os.name == "nt":
            try:
                _kw = {"creationflags": subprocess.CREATE_NO_WINDOW}
                self._kill_running_bridges()
                subprocess.run(
                    ["netsh", "advfirewall", "firewall", "add", "rule",
                     "name=LGR_Rust_Webshare", "dir=in", "action=allow",
                     f"program={exe_path}", "enable=yes"],
                    capture_output=True, timeout=4, check=False, **_kw
                )
            except Exception:
                pass

        cmd = [
            exe_path,
            "--watch-stdin",
            "--proxy-file", proxy_file,
            "--devices", ",".join(devices),
            "--ports-file", self._ports_path,
            "--trigger-file", self._trigger_path,
        ]
        shard_spec = (os.environ.get("LGR_PROXY_SHARD", "") or str(config.get("proxy_shard", "") or "")).strip()
        if shard_spec:
            cmd.extend(["--shard", shard_spec])

        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **kw,
        )
        self._stdin_pipe = self._proc.stdin
        _atexit.register(self.stop)

        ready_evt = _thr.Event()
        ready_data = {}

        def _pump():
            try:
                for line in self._proc.stdout:
                    s = line.rstrip("\r\n")
                    if s.startswith("WS_BRIDGE_READY "):
                        try:
                            ready_data.update(_json.loads(s[len("WS_BRIDGE_READY "):]))
                        except Exception:
                            pass
                        ready_evt.set()
                    elif s:
                        try:
                            sys.stdout.write(s + "\n")
                            sys.stdout.flush()
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                ready_evt.set()

        self._pump_thread = _thr.Thread(target=_pump, daemon=True, name="WSRustPump")
        self._pump_thread.start()

        if not ready_evt.wait(timeout=25.0) or not ready_data:
            self.stop()
            raise RuntimeError("ws_proxy_bridge.exe did not become ready within 25s")

        bridge_ver = int(ready_data.pop("__bridge_version__", 0) or 0)
        self._control_port = int(ready_data.pop("__control_port__", 0) or 0)
        if bridge_ver < self.MIN_BRIDGE_VERSION:
            self.stop()
            raise RuntimeError(f"outdated ws_proxy_bridge.exe (v{bridge_ver} < v{self.MIN_BRIDGE_VERSION})")
        self._devices_count = len([k for k in ready_data.keys() if not str(k).startswith("__")])
        self._total_pool = 0
        try:
            _raw_pool = load_proxy_pool(proxy_file)
            _n_pool = len(_raw_pool)
            if "/" in shard_spec:
                _ks, _ts = shard_spec.split("/", 1)
                _k, _t = int(_ks), int(_ts)
                if 1 <= _k <= _t and _n_pool >= _t:
                    _n_pool = sum(1 for _i in range(_n_pool) if (_i % _t) == (_k - 1))
            self._total_pool = _n_pool
        except Exception:
            pass
        self._stats_cache = {"total": self._total_pool, "used": self._devices_count, "bad": 0, "spare": max(0, self._total_pool - self._devices_count)}
        self._stats_cache_ts = 0.0
        os.environ["LGR_WEBSHARE_PORTS"] = _json.dumps(ready_data)
        global _ACTIVE_WEBSHARE_MANAGER
        _ACTIVE_WEBSHARE_MANAGER = self

    def get_proxy_stats(self):
        import time as _t
        now = _t.time()
        if (now - getattr(self, "_stats_cache_ts", 0.0)) < 1.8:
            return dict(self._stats_cache)
        total = int(getattr(self, "_total_pool", 0) or 0)
        used = int(getattr(self, "_devices_count", 0) or 0)
        bad = 0
        if self._control_port:
            try:
                import urllib.request as _ur
                with _ur.urlopen(f"http://127.0.0.1:{self._control_port}/status", timeout=0.4) as _r:
                    data = _json.loads(_r.read().decode("utf-8", "replace"))
                if isinstance(data, dict):
                    used = sum(1 for k in data.keys() if not str(k).startswith("__"))
                    bad = int(data.get("__bad_proxies__", 0) or 0)
                    if data.get("__total_pool__"):
                        total = int(data.get("__total_pool__") or total)
                    _non_active = max(0, total - used)
                    _low_water = 0 if _non_active <= 1 else max(1, min(5, _non_active // 10))
                    if total > used and bad > 0 and max(0, total - used - bad) <= _low_water:
                        try:
                            with _ur.urlopen(f"http://127.0.0.1:{self._control_port}/reset", timeout=0.5) as _rr:
                                _rr.read(128)
                            bad = 0
                        except Exception:
                            pass
            except Exception:
                pass
        spare = max(0, total - used - bad)
        res = {"total": total, "used": used, "bad": bad, "spare": spare}
        self._stats_cache = res
        self._stats_cache_ts = now
        return dict(res)

    def rotate(self, target="all"):
        """หลักการสลับเดียวกับ proxy_injector.py (BridgeController.rotate): ใช้ alert2-clear ตัด socket ค้าง + สลับทันที (cd 2s, bad 45s)."""
        reason = "alert2-clear all" if target == "all" else f"alert2-clear {target}"
        return self.rotate_for(reason)

    def rotate_for(self, reason="", **_kwargs):
        if not self._control_port:
            return False
        try:
            import urllib.request as _ur
            import urllib.parse as _up
            url = f"http://127.0.0.1:{self._control_port}/rotate?reason={_up.quote_plus(str(reason or ''))}"
            with _ur.urlopen(url, timeout=1.0) as _r:
                _r.read(64)
            return True
        except Exception:
            return False

    def stop(self):
        global _ACTIVE_WEBSHARE_MANAGER
        if _ACTIVE_WEBSHARE_MANAGER is self:
            _ACTIVE_WEBSHARE_MANAGER = None
        if self._control_port:
            try:
                import urllib.request as _ur
                with _ur.urlopen(f"http://127.0.0.1:{self._control_port}/shutdown", timeout=0.8) as _r:
                    _r.read(64)
            except Exception:
                pass
        if getattr(self, "_stdin_pipe", None) is not None:
            try:
                self._stdin_pipe.close()
            except Exception:
                pass
            self._stdin_pipe = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


def _create_webshare_manager(devices, pool):
    """ใช้ Rust ws_proxy_bridge.exe ก่อน (ลื่นกว่า ไม่มี GIL) ถ้าไม่มีค่อย fallback เป็น Python bridge"""
    if int(config.get("use_rust_proxy_bridge", 1) or 0):
        exe = _RustWebshareProxyManager.find_exe()
        if exe:
            try:
                print(f"[WEBSHARE] เปิด Rust Async Bridge: {exe}")
                return _RustWebshareProxyManager(exe, devices)
            except Exception as e:
                print(f"[WEBSHARE] Rust bridge เริ่มไม่สำเร็จ ({e}) -> fallback ใช้ Python bridge")
    return _WebshareProxyManager(devices, pool)


def _webshare_port_for_device(device_id):
    raw = os.environ.get("LGR_WEBSHARE_PORTS", "")
    if raw:
        try:
            port = _json.loads(raw).get(device_id)
            if port:
                return int(port)
        except Exception:
            pass
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".webshare_ports.json")
        with open(p, "r", encoding="utf-8") as f:
            port = _json.load(f).get(device_id)
            if port:
                return int(port)
    except Exception:
        pass
    return 0


def _webshare_apply_proxy(adb_cmd, device_id):
    if not _webshare_mode():
        return
    port = _webshare_port_for_device(device_id)
    if port:
        _emu_set_proxy(adb_cmd, device_id, port)


def _webshare_detect_host_ip(adb_cmd, device_id, local_port):
    """หา IP ของเครื่อง Windows ที่อีมูฯ ติดต่อได้จริง (10.0.2.2 -> default gateway -> adb reverse)"""
    prefix = _adb_prefix(adb_cmd, device_id)
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    candidates = ["10.0.2.2"]
    try:
        r = subprocess.run([*prefix, "shell", "ip", "route"], capture_output=True, text=True, timeout=6, **kw)
        for ln in (r.stdout or "").splitlines():
            if ln.startswith("default via "):
                gw = ln.split()[2].strip()
                if gw and gw not in candidates:
                    candidates.append(gw)
                break
    except Exception:
        pass
    for ip in candidates:
        cmd = f"(toybox nc -w 2 {ip} {int(local_port)} </dev/null >/dev/null 2>&1 && echo OPEN) || (nc -w 2 {ip} {int(local_port)} </dev/null >/dev/null 2>&1 && echo OPEN) || echo SHUT"
        try:
            r = subprocess.run([*prefix, "shell", cmd], capture_output=True, text=True, timeout=6, **kw)
            if "OPEN" in (r.stdout or ""):
                return ip, False
        except Exception:
            pass
    # Fallback: adb reverse tcp:<port> tcp:<port>
    try:
        subprocess.run([*prefix, "reverse", f"tcp:{int(local_port)}", f"tcp:{int(local_port)}"],
                       capture_output=True, timeout=6, check=False, **kw)
        return "127.0.0.1", True
    except Exception:
        return "10.0.2.2", False


def _webshare_setup_tproxy(adb_cmd, device_id, local_port):
    """ตั้งค่า hybrid proxy แบบ proxy_bridge.py ของ api-meoz:
    1) iptables DNAT พอร์ต 443/80 ตรงไปที่ bridge บน Windows (อ่าน TLS SNI / HTTP Host)
    2) บล็อก UDP 443 (QUIC) เพื่อให้เกมใช้ TCP 443 ผ่าน Proxy 100%
    3) ไม่ต้องลง binary gost ในอีมูฯ"""
    prefix = _adb_prefix(adb_cmd, device_id)
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        # เปิด Windows Firewall ให้พอร์ต bridge (best-effort)
        if os.name == "nt":
            try:
                subprocess.run(
                    ["netsh", "advfirewall", "firewall", "add", "rule",
                     f"name=LGRProxy{int(local_port)}", "dir=in", "action=allow",
                     "protocol=TCP", f"localport={int(local_port)}"],
                    capture_output=True, timeout=4, check=False, **kw
                )
            except Exception:
                pass

        # ปิด gost เก่า + ล้าง proxy/reverse ค้างบนจอก่อนฉีดใหม่เสมอ
        subprocess.run([*prefix, "shell", "su -c 'pkill -f \"/[d]ata/local/tmp/gost\" 2>/dev/null || killall -9 gost 2>/dev/null || true'"],
                       capture_output=True, timeout=6, check=False, **kw)
        subprocess.run([*prefix, "reverse", "--remove-all"], capture_output=True, timeout=5, check=False, **kw)
        _emu_clear_proxy(adb_cmd, device_id)

        host_ip, use_reverse = _webshare_detect_host_ip(adb_cmd, device_id, local_port)
        endpoint = f"{host_ip}:{int(local_port)}"
        uid_only_pref = bool(int(config.get("proxy_game_uid_only", 0) if config.get("proxy_game_uid_only", 0) is not None else 0))

        # หา UID ของ com.linecorp.LGRGS ฝั่ง Python ล่วงหน้า (ไม่ใช้ single-quote ซ้อนใน su -c)
        lgr_uid = 0
        if uid_only_pref:
            try:
                _ru = subprocess.run(
                    [*prefix, "shell", "su -c 'stat -c %u /data/data/com.linecorp.LGRGS 2>/dev/null'"],
                    capture_output=True, text=True, timeout=6, check=False, **kw
                )
                _s = (_ru.stdout or "").strip().splitlines()
                if _s and _s[0].strip().isdigit() and int(_s[0].strip()) > 0:
                    lgr_uid = int(_s[0].strip())
            except Exception:
                pass
            if not lgr_uid:
                try:
                    _rp = subprocess.run(
                        [*prefix, "shell", "dumpsys package com.linecorp.LGRGS"],
                        capture_output=True, text=True, timeout=8, check=False, **kw
                    )
                    _m = re.search(r"userId=(\d+)", _rp.stdout or "")
                    if _m and int(_m.group(1)) > 0:
                        lgr_uid = int(_m.group(1))
                except Exception:
                    pass

        if use_reverse:
            target_act = f"-j REDIRECT --to-ports {int(local_port)}"
            masq_cmd = ""
        else:
            target_act = f"-j DNAT --to-destination {endpoint}"
            masq_cmd = (
                f"iptables -t nat -C POSTROUTING -p tcp -d {host_ip} --dport {int(local_port)} -j MASQUERADE 2>/dev/null "
                f"|| iptables -t nat -A POSTROUTING -p tcp -d {host_ip} --dport {int(local_port)} -j MASQUERADE 2>/dev/null || true; "
            )

        if lgr_uid > 0:
            uid_filter_block = (
                f"UID_OK=0; "
                f"if iptables -t nat -A LGR_TPROXY -m owner --uid-owner {lgr_uid} -p tcp --dport 443 {target_act} 2>/dev/null; then "
                f"  iptables -t nat -A LGR_TPROXY -m owner --uid-owner {lgr_uid} -p tcp --dport 80 {target_act}; "
                f"  UID_OK=1; "
                f"else "
                f"  iptables -t nat -A LGR_TPROXY -p tcp --dport 443 {target_act}; "
                f"  iptables -t nat -A LGR_TPROXY -p tcp --dport 80 {target_act}; "
                f"fi; "
            )
            udp_block = (
                f"if [ $UID_OK -eq 1 ]; then "
                f"  iptables -A LGR_TPROXY_UDP -m owner --uid-owner {lgr_uid} -p udp --dport 443 -j DROP; "
                f"else "
                f"  iptables -A LGR_TPROXY_UDP -p udp --dport 443 -j DROP; "
                f"fi; "
            )
            end_echo = f"if [ $UID_OK -eq 1 ]; then echo TPROXY_UID_OK:{lgr_uid}; else echo TPROXY_OK; fi"
        else:
            uid_filter_block = (
                f"iptables -t nat -A LGR_TPROXY -p tcp --dport 443 {target_act}; "
                f"iptables -t nat -A LGR_TPROXY -p tcp --dport 80 {target_act}; "
            )
            udp_block = "iptables -A LGR_TPROXY_UDP -p udp --dport 443 -j DROP; "
            end_echo = "echo TPROXY_OK"

        tproxy_script = (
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
            f"{uid_filter_block}"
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
            f"{udp_block}"
            f"iptables -I OUTPUT 1 -j LGR_TPROXY_UDP; "
            f"sysctl -w net.ipv6.conf.all.disable_ipv6=1 2>/dev/null || true; "
            f"ip6tables -D OUTPUT -j LGR_IP6DROP 2>/dev/null || true; "
            f"ip6tables -N LGR_IP6DROP 2>/dev/null || true; "
            f"ip6tables -F LGR_IP6DROP 2>/dev/null || true; "
            f"ip6tables -A LGR_IP6DROP -d ::1 -j RETURN 2>/dev/null || true; "
            f"ip6tables -A LGR_IP6DROP -j DROP 2>/dev/null || true; "
            f"ip6tables -I OUTPUT 1 -j LGR_IP6DROP 2>/dev/null || true; "
            f"{end_echo}"
        )
        res = subprocess.run([*prefix, "shell", f"su -c '{tproxy_script}'"],
                             capture_output=True, text=True, timeout=15, **kw)
        out_s = res.stdout or ""
        if "TPROXY_UID_OK:" in out_s:
            # ล้าง global http_proxy ทิ้ง เพื่อไม่ให้ Google Play / ระบบ Android วิ่งผ่าน Proxy
            subprocess.run([*prefix, "shell", "settings", "put", "global", "http_proxy", ":0"],
                           capture_output=True, timeout=6, check=False, **kw)
            subprocess.run([*prefix, "shell", "settings", "delete", "global", "http_proxy"],
                           capture_output=True, timeout=6, check=False, **kw)
            _uid_val = out_s.split("TPROXY_UID_OK:", 1)[1].strip().splitlines()[0]
            mode_lbl = "adb-reverse" if use_reverse else f"DNAT->{endpoint}"
            print(f"[WEBSHARE] [{device_id}] Hybrid Proxy (เฉพาะแอปเกม UID={_uid_val} ประหยัด GB | {mode_lbl}) พร้อมใช้งาน ✓")
        elif "TPROXY_OK" in out_s:
            subprocess.run([*prefix, "shell", "settings", "put", "global", "http_proxy", endpoint],
                           capture_output=True, timeout=6, check=False, **kw)
            mode_lbl = "adb-reverse" if use_reverse else f"DNAT->{endpoint}"
            print(f"[WEBSHARE] [{device_id}] Hybrid Proxy ({mode_lbl}) พร้อมใช้งาน ✓")
        else:
            err = (res.stderr or res.stdout or "").strip()[:120]
            print(f"[WEBSHARE] [{device_id}] ⚠️ ตั้งค่า Hybrid Proxy ไม่สมบูรณ์: {err}")
    except Exception as e:
        print(f"[WEBSHARE] [{device_id}] ⚠️ setup hybrid proxy ล้มเหลว: {e}")


def _webshare_clear_tproxy(adb_cmd, device_id):
    """ล้างเฉพาะ iptables LGR_TPROXY + LGR_TPROXY_UDP + rule 10.0.2.2 + adb reverse + DNS/conntrack + gost (ไม่แตะ VPN ของผู้ใช้)"""
    prefix = _adb_prefix(adb_cmd, device_id)
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    cmd = (
        "iptables -t nat -D OUTPUT -p tcp -j LGR_TPROXY 2>/dev/null || true; "
        "iptables -t nat -D OUTPUT -j LGR_TPROXY 2>/dev/null || true; "
        "iptables -t nat -F LGR_TPROXY 2>/dev/null || true; "
        "iptables -t nat -X LGR_TPROXY 2>/dev/null || true; "
        "iptables -D OUTPUT -j LGR_TPROXY_UDP 2>/dev/null || true; "
        "iptables -F LGR_TPROXY_UDP 2>/dev/null || true; "
        "iptables -X LGR_TPROXY_UDP 2>/dev/null || true; "
        "ip6tables -D OUTPUT -j LGR_IP6DROP 2>/dev/null || true; "
        "ip6tables -F LGR_IP6DROP 2>/dev/null || true; "
        "ip6tables -X LGR_IP6DROP 2>/dev/null || true; "
        "iptables -t nat -S POSTROUTING 2>/dev/null | grep \"10\\.0\\.2\\.2\" | sed \"s/^-A /-D /\" | while read r; do iptables -t nat $r 2>/dev/null || true; done; "
        "pkill -f \"/[d]ata/local/tmp/gost\" 2>/dev/null || killall -9 gost 2>/dev/null || true; "
        "conntrack -F 2>/dev/null || true; "
        "ndc resolver flushdefaultif 2>/dev/null || true"
    )
    try:
        subprocess.run([*prefix, "shell", f"su -c '{cmd}'"], capture_output=True, timeout=10, check=False, **kw)
        subprocess.run([*prefix, "reverse", "--remove-all"], capture_output=True, timeout=5, check=False, **kw)
    except Exception:
        pass


def _webshare_reset_and_reinject_device(adb_cmd, device_id, local_port=0, rotate_reason="", clear_app_cache=True):
    """ล้าง Proxy เดิมบนอีมูฯ ให้หมด (iptables + http_proxy + reverse + DNS/conntrack + app cache) -> สลับ IP ใหม่ -> ฉีด Proxy กลับเข้าไปใหม่สะอาด ๆ"""
    import time as _t
    lp = int(local_port or _webshare_port_for_device(device_id) or 0)
    if lp <= 0:
        return False
    print(f"[WEBSHARE] [{device_id}] 🧹 ล้าง Proxy เดิม + สลับ IP + ฉีด Proxy ใหม่ (port={lp})...")
    _webshare_clear_tproxy(adb_cmd, device_id)
    _emu_clear_proxy(adb_cmd, device_id)
    if clear_app_cache:
        prefix = _adb_prefix(adb_cmd, device_id)
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            subprocess.run(
                [*prefix, "shell", "su -c 'rm -rf /data/data/com.linecorp.LGRGS/cache/* /data/data/com.linecorp.LGRGS/code_cache/* /data/data/com.linecorp.LGRGS/app_webview/Default/Cache/* 2>/dev/null || true'"],
                capture_output=True, timeout=6, check=False, **kw,
            )
        except Exception:
            pass
    _t.sleep(0.3)
    if rotate_reason:
        if not _rotate_ws_bridge_http(rotate_reason, device_id=device_id):
            _signal_host_vpn_rotate(rotate_reason, device_id=device_id)
        _t.sleep(0.2)
    _webshare_setup_tproxy(adb_cmd, device_id, lp)
    return True


def _cleanup_bot_injected_proxies(adb_cmd, devices, stop_game=False):
    """ล้างเฉพาะ Proxy / Bridge / iptables ที่บอทฉีดไว้แบบคลีน ๆ (ไม่แตะ VPN ที่ผู้ใช้เปิดเอง)
    และปิดเกม com.linecorp.LGRGS เพื่อเริ่มใหม่สะอาดเมื่อ stop_game=True"""
    import concurrent.futures as _cf
    global _ACTIVE_WEBSHARE_MANAGER
    try:
        if _ACTIVE_WEBSHARE_MANAGER is not None:
            _ACTIVE_WEBSHARE_MANAGER.stop()
    except Exception:
        pass
    if os.name == "nt":
        _kw = {"creationflags": subprocess.CREATE_NO_WINDOW}
        for _im in ("ws_proxy_bridge.exe", "ws_proxy_bridge_v3.exe"):
            try:
                subprocess.run(["taskkill", "/F", "/IM", _im, "/T"], capture_output=True, timeout=4, check=False, **_kw)
            except Exception:
                pass
    _base_dir = os.path.dirname(os.path.abspath(__file__))
    for _fn in (".webshare_ports.json", ".webshare_rotate_trigger"):
        try:
            _fp = os.path.join(_base_dir, _fn)
            if os.path.exists(_fp):
                os.remove(_fp)
        except Exception:
            pass

    devs = [d for d in (devices or []) if d]
    if not devs or not adb_cmd:
        return

    def _clean_one(dev):
        _webshare_clear_tproxy(adb_cmd, dev)
        prefix = _adb_prefix(adb_cmd, dev)
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        for c in (
            ["shell", "settings", "put", "global", "http_proxy", ":0"],
            ["shell", "settings", "delete", "global", "http_proxy"],
            ["shell", "settings", "delete", "global", "https_proxy"],
            ["shell", "settings", "delete", "global", "global_http_proxy_host"],
            ["shell", "settings", "delete", "global", "global_http_proxy_port"],
            ["shell", "settings", "delete", "global", "global_http_proxy_exclusion_list"],
            ["reverse", "--remove-all"],
        ):
            try:
                subprocess.run([*prefix, *c], capture_output=True, timeout=6, check=False, **kw)
            except Exception:
                pass
        if stop_game:
            try:
                subprocess.run([*prefix, "shell", "am", "force-stop", "com.linecorp.LGRGS"],
                               capture_output=True, timeout=8, check=False, **kw)
            except Exception:
                pass

    try:
        with _cf.ThreadPoolExecutor(max_workers=max(1, min(16, len(devs)))) as ex:
            list(ex.map(_clean_one, devs))
    except Exception:
        for d in devs:
            _clean_one(d)
    print(f"[CLEAN-PROXY] ล้าง Proxy ที่บอทฉีดไว้บน {len(devs)} จอเรียบร้อย (ไม่แตะ VPN ของผู้ใช้)"
          + (" + ปิดเกมเตรียมเปิดใหม่แล้ว" if stop_game else ""))


def _relaunch_on_config_toggle(parent_gui=None):
    """หยุดบอทลูก ล้างเฉพาะ Proxy ที่บอทฉีด + ปิดเกม แล้วเปิดโปรแกรมใหม่ทันทีตาม config ล่าสุด"""
    try:
        procs = dict(getattr(parent_gui, "_bot_processes", {}) or {})
        for _dev, _p in procs.items():
            try:
                if _p is not None and _p.is_alive():
                    _p.terminate()
            except Exception:
                pass
        for _dev, _p in procs.items():
            try:
                if _p is not None and _p.is_alive():
                    _p.join(timeout=1.5)
                    if _p.is_alive():
                        _p.kill()
            except Exception:
                pass
    except Exception:
        pass

    devs = list(getattr(parent_gui, "devices", []) or [])
    _cleanup_bot_injected_proxies(adb_path, devs, stop_game=True)

    script = os.path.abspath(__file__)
    clean_args = []
    skip_next = False
    for a in sys.argv[1:]:
        if skip_next:
            skip_next = False
            continue
        if a == "--net-mode":
            skip_next = True
            continue
        if a.startswith("--net-mode="):
            continue
        clean_args.append(a)

    child_env = os.environ.copy()
    child_env.pop("LGR_NET_MODE", None)
    child_env.pop("LGR_SCREEN_FIX_ROUND", None)
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        subprocess.Popen([sys.executable, script] + clean_args,
                         cwd=os.path.dirname(script), env=child_env, **kwargs)
    except Exception as e:
        print(f"[CONFIG] รีสตาร์ทโปรแกรมไม่สำเร็จ: {e}")
        return False

    try:
        if parent_gui is not None:
            parent_gui.destroy()
    except Exception:
        pass
    os._exit(0)


def _ensure_frida_server(adb_cmd, device_id=None):
    """push frida-server เข้าอีมูถ้ายังไม่รัน - ไฟล์วาง tools/frida-server (user ดาวน์โหลดเอง)
    skip ถ้าไม่มีไฟล์ หรือ server รันอยู่แล้ว"""
    prefix = _adb_prefix(adb_cmd, device_id)
    r = subprocess.run([*prefix, "shell", "pgrep", "-f", "frida-server"],
                       capture_output=True, timeout=6)
    if r.returncode == 0 and r.stdout.strip():
        return True
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "frida-server")
    if not os.path.exists(local):
        print("[FRIDA] ไม่เจอ tools/frida-server - ดาวน์โหลด android-arm64 build จาก github.com/frida/frida/releases")
        return False
    subprocess.run([*prefix, "push", local, "/data/local/tmp/frida-server"],
                   capture_output=True, timeout=30, check=False)
    subprocess.run([*prefix, "shell", "chmod", "755", "/data/local/tmp/frida-server"],
                   capture_output=True, timeout=6, check=False)
    subprocess.Popen([*prefix, "shell", "/data/local/tmp/frida-server", "&"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _real_sleep(1.5)
    return True


def _frida_attach(device_id):
    """ยิง frida script เข้าเกม - spawn mode ทันที process_name=com.linecorp.LGRGS
    ต้องมี frida-tools: pip install frida-tools"""
    if not _frida_enabled():
        return
    script = _frida_script_path()
    if not os.path.exists(script):
        print(f"[FRIDA] ไม่เจอ {script} - ข้าม")
        return
    pkg = globals().get("config", {}).get("game_pkg", "com.linecorp.LGRGS")
    try:
        subprocess.Popen(
            ["frida", "-U", "-f", pkg, "-l", script, "--no-pause",
             "--device", device_id, "--runtime=v8"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == "nt" else 0)
        print(f"[FRIDA] attached {pkg} on {device_id}")
    except FileNotFoundError:
        print("[FRIDA] ไม่เจอ frida CLI - pip install frida-tools")


def _bypass_arm(adb_cmd, device_id):
    """เรียกก่อน login ทุกครั้ง - ติด mitm proxy + Frida ให้อีมูนี้
    idempotent: mitm ถูกเปิดครั้งเดียว, proxy ถูกตั้งซ้ำได้ไม่พัง"""
    if _mitm_enabled():
        if _ensure_mitm_running():
            _emu_set_proxy(adb_cmd, device_id, _mitm_port())
    if _frida_enabled():
        _ensure_frida_server(adb_cmd, device_id)
        _frida_attach(device_id)


def _ip_meter_load():
    try:
        with open(_IP_METER_PATH, "r", encoding="utf-8") as f:
            return _json.load(f)
    except Exception:
        return {}


def _ip_meter_save(d):
    tmp = _IP_METER_PATH + f".{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump(d, f)
        os.replace(tmp, _IP_METER_PATH)
    except Exception:
        try: os.remove(tmp)
        except Exception: pass


def _current_public_ip():
    """ดึง public IP ของเครื่องนี้ - ใช้แยก bucket per-IP ใน state file
    (ปิดได้ด้วย ip_meter_endpoint = "" ใน config -> ใช้ 'local' เป็นคีย์แทน)"""
    url = str(globals().get("config", {}).get("ip_meter_endpoint", "https://api.ipify.org") or "")
    if not url:
        return "local"
    try:
        import urllib.request as _ur
        with _ur.urlopen(url, timeout=6) as r:
            ip = r.read().decode("ascii").strip()
            if ip and len(ip) <= 45:
                return ip
    except Exception:
        pass
    return "local"


def _ip_meter_cap_wait(ip):
    """ชน cap หน้าต่างไหน -> คืนวินาทีที่ต้องรอให้หลุดหน้าต่างนั้น (เอามากที่สุด). 0 = ยิงได้"""
    with _IP_METER_LOCK or _threading2.Lock():
        d = _ip_meter_load()
        hist = [t for t in d.get(ip, []) if t > time.time() - 48 * 3600]
        now = time.time()
        max_wait = 0.0
        for window, cap in _IP_WINDOWS:
            recent = [t for t in hist if t > now - window]
            if len(recent) >= cap:
                oldest = min(recent)
                wait = (oldest + window) - now
                if wait > max_wait:
                    max_wait = wait
        return max_wait


def _ip_meter_mark(ip):
    with _IP_METER_LOCK or _threading2.Lock():
        d = _ip_meter_load()
        hist = [t for t in d.get(ip, []) if t > time.time() - 48 * 3600]
        hist.append(time.time())
        d[ip] = hist
        _ip_meter_save(d)


def _ip_meter_gate():
    """เรียกก่อน login ทุกครั้ง (เฉพาะเมื่อเปิด ip_meter_enabled/ip_meter_force): ถ้าชน cap -> ยิง trigger ให้ swap_bot สลับ IP แล้วรอสั้นๆ"""
    if _webshare_mode():
        return
    cfg = globals().get("config", {})
    if not (int(cfg.get("ip_meter_enabled", 0) or 0) or int(cfg.get("ip_meter_force", 0) or 0)):
        return
    ip = _current_public_ip()
    wait = _ip_meter_cap_wait(ip)
    if wait > 0:
        mins = wait / 60.0
        _signal_host_vpn_rotate(f"ip-meter-cap {ip} wait={int(wait)}s")
        print(f"[IP-METER] IP {ip} ชน cap - signal swap_bot rotate + รอ {mins:.1f} นาที (หรือจน IP เปลี่ยน)")
        _real_sleep(min(wait + 5, 90))   # รอสั้น เพื่อให้รอบหน้า gate เช็ค IP ใหม่
    _ip_meter_mark(ip)


# ---------- device profile pool: real-world flagships, randomized per login ----------
# ไม่ใช้ profile เดียวทุกจอ (= ban cluster). pool นี้สุ่มแบบ consistent ต่อ device_id+login
# ทุก field มาจาก device จริง - brand/model/manufacturer/fingerprint/gpu ต้อง match กัน
# ไม่งั้น rangers anti-tamper เตือน (เช่น model=Pixel + gpu=Mali = fake)
_DEVICE_POOL = [
    {
        "brand": "asus", "manufacturer": "asus",
        "model": "ASUS_AI2401", "device": "WW_AI2401",
        "product": "WW_AI2401", "board": "taro",
        "fingerprint": "asus/WW_AI2401/ASUS_AI2401:14/UKQ1.230917.001/33.2210.2210.84-0:user/release-keys",
        "gpu": "Adreno (TM) 740",
    },
    {
        "brand": "samsung", "manufacturer": "samsung",
        "model": "SM-S928B", "device": "e3q",
        "product": "e3qxxx", "board": "kalama",
        "fingerprint": "samsung/e3qxxx/e3q:14/UP1A.231005.007/S928BXXU1AXBC:user/release-keys",
        "gpu": "Adreno (TM) 750",
    },
    {
        "brand": "samsung", "manufacturer": "samsung",
        "model": "SM-S921B", "device": "e1q",
        "product": "e1qxxx", "board": "kalama",
        "fingerprint": "samsung/e1qxxx/e1q:14/UP1A.231005.007/S921BXXU1AXBC:user/release-keys",
        "gpu": "Adreno (TM) 750",
    },
    {
        "brand": "samsung", "manufacturer": "samsung",
        "model": "SM-A556B", "device": "a55x",
        "product": "a55xeea", "board": "s5e8845",
        "fingerprint": "samsung/a55xeea/a55x:14/UP1A.231005.007/A556BXXU2AXD1:user/release-keys",
        "gpu": "Mali-G68",
    },
    {
        "brand": "google", "manufacturer": "Google",
        "model": "Pixel 8 Pro", "device": "husky",
        "product": "husky", "board": "husky",
        "fingerprint": "google/husky/husky:14/UD1A.230803.041/10808477:user/release-keys",
        "gpu": "Mali-G715",
    },
    {
        "brand": "google", "manufacturer": "Google",
        "model": "Pixel 8", "device": "shiba",
        "product": "shiba", "board": "shiba",
        "fingerprint": "google/shiba/shiba:14/UD1A.230803.041/10808477:user/release-keys",
        "gpu": "Mali-G715",
    },
    {
        "brand": "google", "manufacturer": "Google",
        "model": "Pixel 7", "device": "panther",
        "product": "panther", "board": "panther",
        "fingerprint": "google/panther/panther:14/UP1A.231105.003/11010452:user/release-keys",
        "gpu": "Mali-G710",
    },
    {
        "brand": "Xiaomi", "manufacturer": "Xiaomi",
        "model": "23116PN5BC", "device": "shennong",
        "product": "shennong", "board": "shennong",
        "fingerprint": "Xiaomi/shennong_global/shennong:14/UKQ1.230804.001/V816.0.7.0.UNCMIXM:user/release-keys",
        "gpu": "Adreno (TM) 750",
    },
    {
        "brand": "Redmi", "manufacturer": "Xiaomi",
        "model": "23090RA98G", "device": "corot",
        "product": "corot_global", "board": "corot",
        "fingerprint": "Redmi/corot_global/corot:13/TKQ1.221114.001/V816.0.5.0.TNUMIXM:user/release-keys",
        "gpu": "Mali-G57",
    },
    {
        "brand": "POCO", "manufacturer": "Xiaomi",
        "model": "23113RKC6G", "device": "aristotle",
        "product": "aristotle_global", "board": "aristotle",
        "fingerprint": "POCO/aristotle_global/aristotle:14/UKQ1.230804.001/V816.0.5.0.UNNMIXM:user/release-keys",
        "gpu": "Adreno (TM) 740",
    },
    {
        "brand": "OnePlus", "manufacturer": "OnePlus",
        "model": "CPH2573", "device": "OP5EB9L1",
        "product": "CPH2573EEA", "board": "kalama",
        "fingerprint": "OnePlus/CPH2573EEA/OP5EB9L1:14/UKQ1.230924.001/T.R.1-20240130:user/release-keys",
        "gpu": "Adreno (TM) 750",
    },
    {
        "brand": "OnePlus", "manufacturer": "OnePlus",
        "model": "CPH2449", "device": "OP5G0DL1",
        "product": "CPH2449EEA", "board": "taro",
        "fingerprint": "OnePlus/CPH2449EEA/OP5G0DL1:14/UKQ1.230924.001/T.R.1-20240215:user/release-keys",
        "gpu": "Adreno (TM) 730",
    },
    {
        "brand": "vivo", "manufacturer": "vivo",
        "model": "V2324A", "device": "PD2338",
        "product": "PD2338", "board": "kalama",
        "fingerprint": "vivo/PD2338/PD2338:14/UKQ1.230924.001/compiler12011241:user/release-keys",
        "gpu": "Adreno (TM) 750",
    },
    {
        "brand": "OPPO", "manufacturer": "OPPO",
        "model": "CPH2609", "device": "OP5FA9L1",
        "product": "CPH2609", "board": "kalama",
        "fingerprint": "OPPO/CPH2609/OP5FA9L1:14/UKQ1.230924.001/T.R.1-20240215:user/release-keys",
        "gpu": "Adreno (TM) 750",
    },
    {
        "brand": "realme", "manufacturer": "realme",
        "model": "RMX3842", "device": "RE54C1L1",
        "product": "RMX3842", "board": "s5e8835",
        "fingerprint": "realme/RMX3842/RE54C1L1:14/UKQ1.230924.001/R.1402e65_1-20240418:user/release-keys",
        "gpu": "Mali-G68",
    },
    {
        "brand": "HUAWEI", "manufacturer": "HUAWEI",
        "model": "ALN-AL00", "device": "HWALN",
        "product": "ALN-AL00", "board": "kirin9000s",
        "fingerprint": "HUAWEI/ALN-AL00/HWALN:12/HUAWEIALN-AL00/104.0.0.126C00:user/release-keys",
        "gpu": "Maleoon 910",
    },
    {
        "brand": "HONOR", "manufacturer": "HONOR",
        "model": "VER-N49", "device": "HNVER",
        "product": "VER-N49", "board": "kirin9010",
        "fingerprint": "HONOR/VER-N49/HNVER:14/HONORVER-N49/8.0.0.125C185:user/release-keys",
        "gpu": "Maleoon 910",
    },
    {
        "brand": "motorola", "manufacturer": "motorola",
        "model": "motorola edge 50 pro", "device": "aura",
        "product": "aura_g", "board": "sm7475",
        "fingerprint": "motorola/aura_g/aura:14/U1TG34.19-72-2/d80d4-2e4f6:user/release-keys",
        "gpu": "Adreno (TM) 710",
    },
    {
        "brand": "Nothing", "manufacturer": "Nothing",
        "model": "A142P", "device": "Pacman",
        "product": "Pacman", "board": "Pacman",
        "fingerprint": "Nothing/Pacman/Pacman:14/UKQ1.230917.001/00.1215-240521:user/release-keys",
        "gpu": "Adreno (TM) 720",
    },
    {
        "brand": "Infinix", "manufacturer": "INFINIX",
        "model": "Infinix X6871", "device": "Infinix-X6871",
        "product": "X6871-GL", "board": "mt6886",
        "fingerprint": "Infinix/X6871-OP/Infinix-X6871:14/UP1A.231005.007/240409V1316:user/release-keys",
        "gpu": "Mali-G615",
    },
]


def _pick_device_profile(device_id):
    """สุ่ม profile per login - seed ด้วย device_id+timestamp เพื่อให้ ban/unban หมุนได้
    แต่ภายใน 1 login session ค่าคงที่ (session_seed)"""
    seed_src = f"{device_id}:{int(time.time() // 1800)}:{_random.random()}"
    seed_int = int(_hashlib.sha256(seed_src.encode()).hexdigest()[:8], 16)
    rng = _random.Random(seed_int)
    return rng.choice(_DEVICE_POOL)


# ---------- fingerprint churn per-login (ไม่ผูกบัญชี) ----------
def _churn_device_fingerprint(adb_cmd, device_id):
    """ยิง build.prop ที่เกมเช็ก, Android ID, GAID, FCM, model/brand/fingerprint เผาใหม่ก่อน login
    เซิร์ฟเห็น (IP เดิม) แต่ (device signature ใหม่) -> ไม่เข้า counter เครื่องเดิม
    ของพวกนี้ไม่ผูก account - เปลี่ยนได้ทุก login ไม่กระทบ cookie/udid"""
    if not int(globals().get("config", {}).get("fp_churn", 0) or 0):
        return
    # Android ID 16 hex - ค่าที่ /settings_secure เก็บ, แอปอ่านผ่าน Settings.Secure.ANDROID_ID
    new_aid = _hashlib.sha1(f"{device_id}:{time.time()}:{_random.random()}".encode()).hexdigest()[:16]
    # serial 16 hex uppercase - ro.serialno ที่ Build.getSerial() อ่าน
    new_serial = _hashlib.sha1(f"serial:{device_id}:{time.time()}".encode()).hexdigest()[:16].upper()
    prefix = _adb_prefix(adb_cmd, device_id)

    cmds = [
        ["shell", "settings", "put", "secure", "android_id", new_aid],
        # GAID (Google Advertising ID) reset - ของผูก ad tracking ไม่ผูก game account
        ["shell", "settings", "put", "secure", "advertising_id", _uuid4_lower()],
        # ro.serialno / ro.boot.serialno - บาง game อ่านเป็น hardware id
        ["shell", "setprop", "ro.serialno", new_serial],
        ["shell", "setprop", "ro.boot.serialno", new_serial],
        # รีสตาร์ท media stack เพื่อให้ FCM token หมุน (บางเกมอ่าน FCM เป็น device key)
        ["shell", "am", "force-stop", "com.google.android.gms"],
    ]

    # device profile rotation - model/brand/fingerprint/gpu pool (ถ้าเปิด fp_profile_rotate)
    if int(globals().get("config", {}).get("fp_profile_rotate", 1) or 0):
        prof = _pick_device_profile(device_id)
        prop_map = [
            ("ro.product.model", prof["model"]),
            ("ro.product.brand", prof["brand"]),
            ("ro.product.manufacturer", prof["manufacturer"]),
            ("ro.product.device", prof["device"]),
            ("ro.product.name", prof["product"]),
            ("ro.product.board", prof["board"]),
            ("ro.build.fingerprint", prof["fingerprint"]),
            ("ro.product.vendor.model", prof["model"]),
            ("ro.product.vendor.brand", prof["brand"]),
            ("ro.product.vendor.manufacturer", prof["manufacturer"]),
            ("ro.product.system.model", prof["model"]),
            ("ro.product.system.brand", prof["brand"]),
        ]
        for prop, val in prop_map:
            cmds.append(["shell", "setprop", prop, val])
        print(f"[{device_id}] [FP-ROTATE] profile={prof['brand']}/{prof['model']} gpu={prof['gpu']}")

    for c in cmds:
        try:
            subprocess.run([*prefix, *c], capture_output=True, timeout=8, check=False)
        except Exception:
            pass


def _uuid4_lower():
    import uuid as _u
    return str(_u.uuid4())


# ---------- airplane toggle: churn เซสชันเกม + DHCP lease ของอีมู ----------
def _airplane_bounce(adb_cmd, device_id, hold=4.0):
    """เปิด-ปิด airplane mode: เกมเสีย socket -> ตัด session server-side,
    อีมู renew DHCP ใน NAT อาจได้ internal ip ใหม่ (public ip เดิมถ้าไม่สลับ VPN)
    - ทำให้ (session_id, device_boot_id) ใหม่ แม้ public IP เดิม"""
    if not int(globals().get("config", {}).get("airplane_bounce", 0) or 0):
        return
    prefix = _adb_prefix(adb_cmd, device_id)
    try:
        subprocess.run([*prefix, "shell", "cmd", "connectivity", "airplane-mode", "enable"],
                       capture_output=True, timeout=6, check=False)
        _real_sleep(hold)
        subprocess.run([*prefix, "shell", "cmd", "connectivity", "airplane-mode", "disable"],
                       capture_output=True, timeout=6, check=False)
        _real_sleep(3.5)  # รอ network กลับมา
    except Exception:
        pass


_LAST_LOGIN_T = [0.0]
def _login_pace():
    """เว้นช่วงระหว่าง login ของบอตเดียวกัน (ปรับได้ด้วย login_min_gap_sec; 0 = ไม่หน่วง)"""
    if _webshare_mode() or not _no_proxy_mode():
        return
    try:
        gap = float(globals().get("config", {}).get("login_min_gap_sec", 0) or 0)
    except Exception:
        gap = 0.0
    if gap <= 0:
        return
    import random as _r
    wait = (_LAST_LOGIN_T[0] + gap + _r.uniform(0, gap * 0.3)) - time.time()
    if wait > 0:
        _real_sleep(wait)
    _LAST_LOGIN_T[0] = time.time()

# ลดการแย่งชิง CPU สำหรับ OpenCV เมื่อรันหลายเครื่องพร้อมกัน
cv2.setNumThreads(1)
import time
from time import sleep
_real_sleep = time.sleep


def sleep(sec):
    """พักแบบปรับความเร็วได้ทั้งบอท: configmain.json "delay_scale" (1 = เท่าเดิม, 0.5 = พักครึ่งเดียว)
    ใช้แทน sleep()/time.sleep() ในงานกดเกม - ส่วน VPN ใช้ _real_sleep (ต้องรอเวลาจริง)"""
    try:
        k = float(globals().get("config", {}).get("delay_scale", 1.0))
    except Exception:
        k = 1.0
    if sec and sec > 0:
        _real_sleep(max(0.05, sec * k) if k < 1 else sec * k)
import sys
import shutil
import glob
import tempfile
import json
import threading
import base64
import contextlib
import queue
import concurrent.futures
import argparse
import colorama
from colorama import Fore, Style
import ssl
from datetime import datetime
import tkinter as tk
from tkinter import messagebox
from PIL import Image, ImageTk
import hashlib
import gc

# Try to import customtkinter for the modern UI
try:
    import customtkinter as ctk
    GUI_AVAILABLE = True
except ImportError:
    GUI_AVAILABLE = False
    print("[WARN] customtkinter not found. GUI mode will be disabled. Run 'pip install customtkinter' to enable.")

# Shared tap/position helpers (minitouch + remembered button positions).
# Optional: if the file is missing the bot keeps working the old way.
try:
    import touch_helper
    TOUCH_HELPER_AVAILABLE = True
except Exception as _touch_err:
    touch_helper = None
    TOUCH_HELPER_AVAILABLE = False
    print(f"[WARN] touch_helper.py not loaded ({_touch_err}). Using plain ADB taps + full-screen search.")

colorama.init(autoreset=True)

# Fix SSL certificate error for downloading EasyOCR models
ssl._create_default_https_context = ssl._create_unverified_context

REQUIRED_PY_PACKAGES = [
    "pure-python-adb",
    "opencv-python",
    "numpy",
    "psutil",
    "pytesseract",
    "pyperclip",
    "customtkinter",
    "Pillow",
    "easyocr",
]


def print_startup_banner():
    print("============================================")
    print("  Cloudflare WARP + norandom-reid Bot")
    print("============================================")


def ensure_warp_bootstrap():
    """Match the bot-tiket launcher flow: ensure WARP is installed and connected before bot startup."""
    # เปิด/ปิดได้ที่ configmain.json -> "warp_autostart": 1 = เปิด VPN 1.1.1.1 อัตโนมัติ, 0 = ไม่ยุ่งกับ WARP
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json"), "r", encoding="utf-8-sig") as f:
            _warp_on = int(json.load(f).get("warp_autostart", 0))
    except Exception:
        _warp_on = 0
    if not _warp_on:
        print("[WARP] ปิด autostart อยู่ (configmain.json: warp_autostart = 0) - ข้าม")
        return
    print("[WARP] ตรวจสอบ Cloudflare WARP...")
    warp_root_candidates = [
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Cloudflare", "Cloudflare WARP"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Cloudflare", "Cloudflare WARP"),
    ]
    warp_cli = None
    warp_dir = None
    for candidate in warp_root_candidates:
        cli = os.path.join(candidate, "warp-cli.exe")
        if os.path.exists(cli):
            warp_cli = cli
            warp_dir = candidate
            break

    if not warp_cli:
        print("[WARP] ยังไม่ได้ติดตั้ง - กำลังติดตั้งผ่าน winget...")
        try:
            subprocess.run(["winget", "install", "--id", "Cloudflare.Warp", "-e", "--accept-package-agreements", "--accept-source-agreements"], check=False)
        except Exception as e:
            print(f"[WARP] winget ล้มเหลว: {e}")
        for candidate in warp_root_candidates:
            cli = os.path.join(candidate, "warp-cli.exe")
            if os.path.exists(cli):
                warp_cli = cli
                warp_dir = candidate
                break

    if not warp_cli:
        print("[WARP] winget ไม่ได้ผล - พยายามโหลดตัวติดตั้ง...")
        try:
            msi_path = os.path.join(tempfile.gettempdir(), "warp_installer.msi")
            subprocess.run(["curl", "-k", "-L", "-o", msi_path, "https://1111-releases.cloudflareclient.com/win/latest"], check=False)
            if os.path.exists(msi_path):
                subprocess.run(["msiexec", "/i", msi_path, "/qn", "/norestart"], check=False)
                for candidate in warp_root_candidates:
                    cli = os.path.join(candidate, "warp-cli.exe")
                    if os.path.exists(cli):
                        warp_cli = cli
                        warp_dir = candidate
                        break
        except Exception as e:
            print(f"[WARP] โหลด installer ล้มเหลว: {e}")

    if warp_cli and os.path.exists(warp_cli):
        warp_exe = os.path.join(warp_dir, "Cloudflare WARP.exe")
        try:
            if os.path.exists(warp_exe):
                print("[WARP] เปิดโปรแกรม Cloudflare WARP...")
                subprocess.Popen([warp_exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
                time.sleep(4)
            print("[WARP] กำลังเชื่อมต่อ...")
            subprocess.run([warp_cli, "--accept-tos", "connect"], check=False)
        except Exception as e:
            print(f"[WARP] connect ล้มเหลว: {e}")

        for _ in range(15):
            try:
                status = subprocess.run([warp_cli, "status"], capture_output=True, text=True, check=False)
                out = (status.stdout or "") + (status.stderr or "")
                if "Connected" in out or "connected" in out:
                    print("[WARP] เชื่อมต่อสำเร็จ!")
                    return True
            except Exception:
                pass
            time.sleep(4)
        print("[WARP] ยังไม่ Connected แต่จะรันบอทต่อ...")
        return False

    print("[WARP] ติดตั้ง WARP ไม่สำเร็จ - รันบอทต่อโดยไม่มี VPN")
    return False


# ชื่อแพ็กเกจบน pip -> ชื่อที่ import จริง (ใช้เช็คว่ามีอยู่แล้วไหม)
PY_PACKAGE_IMPORTS = {
    "pure-python-adb": "ppadb",
    "opencv-python": "cv2",
    "numpy": "numpy",
    "psutil": "psutil",
    "pytesseract": "pytesseract",
    "pyperclip": "pyperclip",
    "customtkinter": "customtkinter",
    "Pillow": "PIL",
    "easyocr": "easyocr",
}


def _missing_py_packages():
    """แพ็กเกจที่ยังไม่มีบนเครื่องนี้ (เช็คด้วย find_spec - ไม่ import จริง เลยเร็ว)"""
    import importlib.util
    missing = []
    for pkg in REQUIRED_PY_PACKAGES:
        mod = PY_PACKAGE_IMPORTS.get(pkg, pkg.replace("-", "_"))
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(pkg)
        except Exception:
            missing.append(pkg)      # เช็คไม่ได้ = ถือว่าขาด ให้ pip ตัดสิน
    return missing


def ensure_python_requirements():
    """ลง Python package ที่ขาด - ต้องไม่ค้างเงียบไม่ว่าจะเน็ตแย่แค่ไหน

    ของเดิมยิง `pip install --quiet <ทุกแพ็กเกจ>` ทุกครั้งที่เปิดโปรแกรม โดยไม่มี timeout
    ปัญหา: easyocr ลาก torch มาด้วย (หลาย GB) พอต่อ WARP อยู่ pip จะช้า/สะดุด
    แล้ว --quiet ทำให้ไม่มี output อะไรเลย = เหมือนโปรแกรมค้างตายตรง [PIP] ทั้งที่มันรออยู่
    ตอนนี้:
      1. เช็คก่อนว่าขาดอะไรจริง ๆ - ครบแล้วไม่เรียก pip เลย (เครื่องที่ตั้งค่าไว้แล้วผ่านทันที)
      2. ลงเฉพาะตัวที่ขาด และไม่ใส่ --quiet (เห็นความคืบหน้า ไม่นึกว่าค้าง)
      3. มี timeout (pip_timeout, default 600 วิ) + --no-input กัน pip รอคำตอบจาก stdin
         ครบเวลาก็ไปต่อ พร้อมบอกวิธีลงเองด้วยมือ
    ข้ามทั้งขั้นตอนนี้ได้ด้วย --skip-pip หรือ env LGR_SKIP_PIP=1
    """
    if os.environ.get("LGR_SKIP_PIP", "").strip() in ("1", "true", "yes"):
        print("[PIP] LGR_SKIP_PIP=1 - ข้ามการเช็คแพ็กเกจ")
        return
    print("[PIP] เช็คแพ็กเกจที่บอทต้องใช้...")
    try:
        missing = _missing_py_packages()
    except Exception as e:
        print(f"[PIP] เช็คแพ็กเกจไม่ได้ ({e}) - ข้ามไปเลย")
        return
    if not missing:
        print(f"[PIP] ครบทุกตัวแล้ว ({len(REQUIRED_PY_PACKAGES)} แพ็กเกจ) - ไม่ต้องลงอะไร")
        return

    try:
        timeout = float(os.environ.get("LGR_PIP_TIMEOUT", "600"))
    except ValueError:
        timeout = 600.0
    print(f"[PIP] ขาด {len(missing)} ตัว: {', '.join(missing)}")
    print(f"[PIP] กำลังลง (เพดาน {timeout:.0f} วิ) - ตัวใหญ่อย่าง easyocr/torch ใช้เวลาหลายนาที ขึ้นความคืบหน้าให้เห็น")
    cmd = [sys.executable, "-m", "pip", "install", "--no-input",
           "--disable-pip-version-check", "--retries", "2", "--timeout", "30", *missing]
    try:
        subprocess.run(cmd, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f"[PIP] pip ใช้เวลาเกิน {timeout:.0f} วิ - ข้ามไปก่อน (บอทอาจพังถ้าแพ็กเกจยังไม่ครบ)")
        print(f"[PIP] ลงเองด้วยมือ: {sys.executable} -m pip install {' '.join(missing)}")
    except Exception as e:
        print(f"[PIP] pip install ล้มเหลว: {e}")


# =========================================================
# Windscribe VPN (Pro) - ต่อทั้งเครื่องแทน WARP 1.1.1.1
# adb คุยกับอีมูฯ ผ่าน 127.0.0.1 ไม่โดน VPN กระทบ ; เกมในอีมูฯ ออกเน็ตผ่าน VPN ของเครื่อง
# config (configmain.json):
#   windscribe_autostart  1 = ต่อ Windscribe ตอนเปิดบอต (0 = ไม่ยุ่ง)
#   windscribe_location   "best" / รหัสประเทศ "SG" / ชื่อเมือง "Tokyo" (ดูได้จาก windscribe-cli locations)
#   windscribe_protocol   "wireguard" (เร็วสุด) / "ikev2" / "udp" / "tcp" / "stealth" / "wstunnel"
#   windscribe_rotate_every  สลับ IP ทุก N ไอดี (0 = ไม่สลับ) - ใช้ "ip rotate" ของ Pro
#     ระวัง: ตอนสลับเน็ตทุกจอสะดุด 2-5 วิ (บอทมีระบบกดป๊อปอัพเน็ตอยู่แล้ว)
# =========================================================
WINDSCRIBE_CLI_CANDIDATES = [
    os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Windscribe", "windscribe-cli.exe"),
    os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Windscribe", "windscribe-cli.exe"),
]
_windscribe_lock = threading.Lock()
_windscribe_account_count = 0


def _read_main_config():
    """อ่าน configmain.json ตรง ๆ (ใช้ตอนบูต ก่อนตัวแปร config หลักจะโหลด)"""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json"), "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {}


def _windscribe_cli_path():
    for p in WINDSCRIBE_CLI_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def _windscribe(args, timeout=90):
    """เรียก windscribe-cli - คืน (สำเร็จไหม, ข้อความ stdout)"""
    cli = _windscribe_cli_path()
    if not cli:
        return False, "ไม่เจอ windscribe-cli.exe (ยังไม่ได้ติดตั้ง Windscribe)"
    try:
        r = subprocess.run([cli, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode == 0, (r.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return False, f"timeout {timeout} วิ"
    except Exception as e:
        return False, str(e)


def _windscribe_status():
    ok, out = _windscribe(["status"], timeout=30)
    info = {}
    for line in out.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info[k.strip().lower()] = v.strip()
    return info


def ensure_windscribe_bootstrap():
    """ต่อ Windscribe ตอนเปิดบอต (ถ้าเปิด windscribe_autostart) - ไม่สำเร็จก็ยังรันบอทต่อ"""
    cfg = _read_main_config()
    if int(cfg.get("no_proxy_mode", 0) or 0):
        print("[NO-PROXY] no_proxy_mode=1 - ข้าม Windscribe/WG ทั้งหมด ใช้ IP เครื่องตรง ๆ")
        return
    if not int(cfg.get("windscribe_autostart", 0) or 0):
        return
    if int(cfg.get("wg_enabled", 1) or 0):
        if _wg_list_configs(str(cfg.get("wg_dir", "wg"))):
            print("[WINDSCRIBE] ใช้ WireGuard แยกจอ (wg/) อยู่ - ไม่ต่อ VPN ทั้งเครื่อง กันซ้อน 2 ชั้น")
            return
        print("[WINDSCRIBE] wg_enabled แต่ยังไม่มีไฟล์ .conf ใน wg/ - ต่อ VPN ทั้งเครื่องไปก่อน")
    if not _windscribe_cli_path():
        print("[WINDSCRIBE] ไม่เจอโปรแกรม Windscribe - ข้าม (ติดตั้งจาก windscribe.com แล้วล็อกอินในแอปก่อน)")
        return
    st = _windscribe_status()
    if "logged in" not in st.get("login state", "").lower():
        print("[WINDSCRIBE] ยังไม่ได้ล็อกอิน - เปิดแอป Windscribe แล้วล็อกอินก่อน (ข้ามไปก่อน)")
        return
    # WARP กับ Windscribe ต่อพร้อมกันจะตีกัน -> ตัด WARP ทิ้งถ้ามี
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        warp_cli = os.path.join(base, "Cloudflare", "Cloudflare WARP", "warp-cli.exe")
        if os.path.exists(warp_cli):
            try:
                subprocess.run([warp_cli, "disconnect"], capture_output=True, timeout=20, check=False)
                print("[WINDSCRIBE] ตัด WARP ออกก่อน (กันตีกัน)")
            except Exception:
                pass
            break
    if st.get("connect state", "").lower().startswith("connected"):
        print(f"[WINDSCRIBE] ต่ออยู่แล้ว - IP {(st.get('vpn ip') or st.get('public ip', '?'))}")
        return
    loc = str(cfg.get("windscribe_location", "best") or "best").strip()
    proto = str(cfg.get("windscribe_protocol", "wireguard") or "").strip()
    args = ["connect", loc] + ([proto] if proto else [])
    print(f"[WINDSCRIBE] กำลังต่อ {loc} ({proto or 'auto'})...")
    ok, out = _windscribe(args, timeout=90)
    st = _windscribe_status()
    if st.get("connect state", "").lower().startswith("connected"):
        print(f"[WINDSCRIBE] ต่อสำเร็จ - IP {(st.get('vpn ip') or st.get('public ip', '?'))}")
    else:
        print(f"[WINDSCRIBE] ต่อไม่สำเร็จ ({out[-200:] or 'ไม่มีข้อความ'}) - รันบอทต่อโดยไม่มี VPN")


def _wg_endpoint(conf):
    """host ของ Endpoint ในไฟล์ .conf (= IP ขาออกของ VPN)"""
    try:
        with open(conf, encoding="utf-8-sig") as f:
            for l in f:
                if l.strip().lower().startswith("endpoint"):
                    return l.split("=", 1)[1].strip().rsplit(":", 1)[0]
    except Exception:
        pass
    return os.path.basename(conf)


def _wg_machine_no(wg_dir=None):
    """เลขเครื่องสำหรับแบ่งช่วงเซิร์ฟเวอร์ (กันชนกับเครื่องอื่นที่ใช้กุญแจเดียวกัน)
    ใช้เลขที่ server (RemoteFileManager) แจกมาก่อน - server เขียนไว้ใน wg/.managed -> จำไว้ที่ wg/machine.txt
    (.managed โดนลบตอนล้าง wg/) ; ยังไม่เคยได้จาก server -> ใช้ wg_machine ใน config"""
    wg_dir = wg_dir or str(config.get("wg_dir", "wg"))
    mt = os.path.join(wg_dir, "machine.txt")
    try:
        with open(os.path.join(wg_dir, ".managed"), encoding="utf-8") as f:
            n = f.read().strip()
        if n.isdigit() and int(n) > 0:
            with open(mt, "w", encoding="utf-8") as f:
                f.write(n)
    except OSError:
        pass
    try:
        with open(mt, encoding="utf-8") as f:
            n = f.read().strip()
        if n.isdigit() and int(n) > 0:
            return int(n)
    except OSError:
        pass
    return int(config.get("wg_machine", 0) or 0)


def _wg_generate_more(wg_dir, want, dev=""):
    """สร้างไฟล์เซิร์ฟเวอร์เพิ่มให้มี want ไฟล์ (ล็อกให้สร้างทีละจอ) - คืน True ถ้ามีไฟล์เพิ่มจริง"""
    os.makedirs(wg_dir, exist_ok=True)   # โฟลเดอร์หาย -> สร้างไฟล์ล็อกไม่ได้ แล้วเลิกเงียบ ๆ
    lock = os.path.join(wg_dir, ".gen.lock")
    try:
        if os.path.exists(lock) and time.time() - os.path.getmtime(lock) > 300:
            os.remove(lock)
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except Exception:
        return False
    try:
        before = len(_wg_list_configs(wg_dir))
        managed = os.path.exists(os.path.join(wg_dir, ".managed"))
        kp = os.path.join(wg_dir, "keypair.txt")
        confs = _wg_list_configs(wg_dir)
        if managed and not os.path.exists(kp) and confs:
            with open(confs[0], "rb") as f_src, open(kp, "wb") as f_dst:
                f_dst.write(f_src.read())
        print(f"[{dev}] [WG] ไฟล์ VPN ว่างไม่พอ - สร้างเซิร์ฟเวอร์ใหม่เพิ่ม (มี {before} -> {want})")
        import wg_gen
        if managed or os.path.exists(kp):   # มีกุญแจของเครื่อง (จาก server) -> ใช้อันนี้ ไม่ใช้กุญแจรวม wg_accounts/
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir, _wg_machine_no(wg_dir), "", 0, managed_ok=True)
        else:
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir,
                            _wg_machine_no(),
                            str(config.get("wg_account", "") or "").strip() or None,
                            int(config.get("wg_total_machines", 30) or 30))
        return len(_wg_list_configs(wg_dir)) > before
    except Exception as e:
        print(f"[{dev}] [WG] สร้างไฟล์เพิ่มไม่สำเร็จ: {e}")
        return False
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def _wg_replace_blocked(conf, dev=""):
    """เซิร์ฟเวอร์นี้โดนเกมบล็อก -> จดลง wg/.blocked.json (wg_gen ไม่สร้างซ้ำ), ลบไฟล์ทิ้ง,
    แล้วสั่ง wg_gen สร้างเซิร์ฟเวอร์ใหม่มาแทนให้จำนวนไฟล์เท่าเดิม
    (ข้ามถ้าไฟล์มาจาก server RemoteFileManager (.managed) ; หลายจอพร้อมกัน -> ล็อกให้สร้างทีละจอ)"""
    wg_dir = os.path.dirname(conf) or "."
    managed = os.path.exists(os.path.join(wg_dir, ".managed"))
    if not os.path.exists(conf) or (managed and not int(config.get("wg_regen_managed", 1) or 0)):
        return
    os.makedirs(wg_dir, exist_ok=True)   # โฟลเดอร์หาย -> สร้างไฟล์ล็อกไม่ได้ แล้วเลิกเงียบ ๆ
    lock = os.path.join(wg_dir, ".gen.lock")
    try:
        if os.path.exists(lock) and time.time() - os.path.getmtime(lock) > 300:
            os.remove(lock)                 # ล็อกค้างจาก process ที่ตายไป
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except Exception:
        return                              # จออื่นกำลังสร้างอยู่ - รอบนั้นจะเติมให้ครบเอง
    try:
        ep = _wg_endpoint(conf)
        bp = os.path.join(wg_dir, ".blocked.json")
        try:
            with open(bp, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            d = {}
        d[ep] = time.time()
        with open(bp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        want = len(_wg_list_configs(wg_dir))
        kp = os.path.join(wg_dir, "keypair.txt")
        if managed and not os.path.exists(kp):
            # ไฟล์จาก server: เก็บกุญแจไว้ก่อนลบ -> ไฟล์ใน wg/ หมดเกลี้ยงก็ยังสร้างใหม่ได้
            with open(conf, "rb") as f_src, open(kp, "wb") as f_dst:
                f_dst.write(f_src.read())
        # ไฟล์ที่ออก IP เดียวกัน (แชร์เซิร์ฟเวอร์หลายจอ คนละกุญแจ) โดนบล็อกด้วยกันหมด -> ลบทุกตัว
        gone = [c for c in _wg_list_configs(wg_dir) if _wg_endpoint(c) == ep] or [conf]
        for c in gone:
            try:
                os.remove(c)
            except OSError:
                pass
        print(f"[{dev}] [WG] ลบ {', '.join(os.path.basename(c) for c in gone)} (เกมบล็อก IP {ep}) - สร้างเซิร์ฟเวอร์ใหม่มาแทน")
        import wg_gen
        if managed or os.path.exists(kp):   # มีกุญแจของเครื่อง (จาก server) -> ใช้อันนี้ ไม่ใช้กุญแจรวม wg_accounts/
            # เครื่องที่รับไฟล์จาก server: ใช้กุญแจเดิมของเครื่อง (keypair.txt) สร้างเซิร์ฟเวอร์ใหม่ที่ยังไม่มีในเครื่อง
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir, _wg_machine_no(wg_dir), "", 0, managed_ok=True)
        else:
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir,
                            _wg_machine_no(),
                            str(config.get("wg_account", "") or "").strip() or None,
                            int(config.get("wg_total_machines", 30) or 30))
    except Exception as e:
        print(f"[{dev}] [WG] สร้างไฟล์แทนไม่สำเร็จ: {e}")
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


def _wg_cooldown_load(wg_dir):
    """{endpoint: หมดเวลาพัก} ที่ยังไม่หมด (ใช้ร่วมทุกจอผ่านไฟล์ wg/.cooldown.json)"""
    try:
        with open(os.path.join(wg_dir, ".cooldown.json"), encoding="utf-8") as f:
            d = json.load(f)
        now = time.time()
        return {k: v for k, v in d.items() if v > now}
    except Exception:
        return {}


def _wg_cooldown_add(wg_dir, endpoint):
    h = float(config.get("wg_cooldown_hours", 6) or 0)
    if h <= 0 or not endpoint:
        return
    d = _wg_cooldown_load(wg_dir)
    d[endpoint] = time.time() + h * 3600
    try:
        tmp = os.path.join(wg_dir, f".cooldown.{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, os.path.join(wg_dir, ".cooldown.json"))
    except Exception:
        pass


def _wg_list_configs(wg_dir=None):
    """รายการไฟล์ config WireGuard ตามลำดับจอ (path ในเครื่อง)

    1) wg/wg.txt (Notepad ไฟล์เดียว) - วาง config ต่อกันได้หลายอัน แต่ละอันเริ่มด้วย [Interface]
       อันแรก = จอ 1, อันที่สอง = จอ 2 ... บรรทัดที่ขึ้นต้นด้วย # คือหมายเหตุ ไม่สนใจ
       (แยกเก็บเป็นไฟล์ไว้ใน wg/.split/ ให้บอทส่งเข้าเครื่อง)
    2) ตามด้วยไฟล์ *.conf ในโฟลเดอร์ wg/ เรียงตามชื่อ
    """
    if wg_dir is None:
        wg_dir = str(config.get("wg_dir", "wg"))
    out = []
    txt = os.path.join(wg_dir, "wg.txt")
    if os.path.exists(txt):
        try:
            with open(txt, "r", encoding="utf-8-sig", errors="replace") as f:
                lines = [ln.rstrip() for ln in f if not ln.lstrip().startswith(("#", "//"))]
            blocks, cur = [], []
            for ln in lines:
                if ln.strip().lower() == "[interface]" and cur:
                    blocks.append(cur)
                    cur = []
                cur.append(ln)
            if cur:
                blocks.append(cur)
            split_dir = os.path.join(wg_dir, ".split")
            os.makedirs(split_dir, exist_ok=True)
            for i, blk in enumerate(blocks, 1):
                text = "\n".join(blk).strip()
                if "privatekey" not in text.lower() or "endpoint" not in text.lower():
                    continue
                p = os.path.join(split_dir, f"wg{i:02d}.conf")
                old = open(p, encoding="utf-8").read() if os.path.exists(p) else None
                if old != text + "\n":
                    with open(p, "w", encoding="utf-8", newline="\n") as f:
                        f.write(text + "\n")
                out.append(p)
        except Exception as e:
            print(f"[WG] อ่าน wg.txt ไม่ได้: {e}")
    try:
        out += [os.path.join(wg_dir, f) for f in sorted(os.listdir(wg_dir)) if f.lower().endswith(".conf")]
    except Exception:
        pass
    # ตัดไฟล์ที่ข้างในซ้ำกัน: กุญแจ (PrivateKey) เดียวกัน + เซิร์ฟเวอร์ (Endpoint) เดียวกัน
    # ต่อพร้อมกันหลายจอ = แย่งกันเน็ตหลุดทุกจอ (เช่นโหลด Singapore ซ้ำ ๆ ด้วย Key Pair เดิม) -> ใช้ได้แค่ไฟล์เดียว
    seen, uniq, dup = {}, [], []
    for p in out:
        try:
            with open(p, encoding="utf-8-sig", errors="replace") as f:
                kv = {}
                for ln in f:
                    if "=" in ln:
                        k, v = ln.split("=", 1)
                        kv[k.strip().lower()] = v.strip()
            ident = (kv.get("privatekey", ""), kv.get("endpoint", "").rsplit(":", 1)[0].lower())
        except Exception:
            ident = (p, "")
        if ident in seen:
            dup.append((os.path.basename(p), os.path.basename(seen[ident])))
            continue
        seen[ident] = p
        uniq.append(p)
    if dup and not _wg_dup_warned:
        _wg_dup_warned.append(1)
        print(f"[WG] เตือน: มี {len(dup)} ไฟล์ซ้ำ (กุญแจ+เซิร์ฟเวอร์เดียวกัน ใช้พร้อมกันไม่ได้) - ไม่ใช้ไฟล์พวกนี้:")
        for a, b in dup:
            print(f"[WG]   {a}  ซ้ำกับ  {b}")
        print("[WG]   แก้: โหลดใหม่เป็น 'คนละเมือง' หรือเมืองเดิมแต่เลือก New Key Pair")
    return uniq


_wg_dup_warned = []   # เตือนไฟล์ซ้ำครั้งเดียวต่อ process


WG_APK_URL = "https://download.wireguard.com/android-client/com.wireguard.android-1.0.20260315.apk"
_wg_apk_lock = threading.Lock()


def _wg_apk_path():
    """ไฟล์ติดตั้งแอป WireGuard (Android) - หาจากหลายจุดก่อนโหลดใหม่
    (ทุกจอ/ทุก sub-folder ใช้ apk ตัวเดียวกัน ไม่ควรเก็บแยกใต้ wg/.pool, wg/ip-chan/*)
    ลำดับการค้นหา:
      1) <wg_dir>/wireguard.apk          (sub ปัจจุบัน เช่น wg/.pool/)
      2) wg/wireguard.apk                 (จุดกลาง - ที่ควรเก็บถาวร)
      3) script_dir/wg/wireguard.apk     (absolute - กันกรณี cwd ต่าง)
    ไม่เจอทั้งหมด -> โหลดลง wg/ (ไม่ลงใต้ .pool/ sub) ทุกจอจะใช้ร่วม
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    wg_dir = str(config.get("wg_dir", "wg"))
    # ลำดับ: ของกลางก่อน (wg/) แล้วค่อย sub-folder เผื่อมีคน copy ลงเฉพาะ sub
    # ตัว sub (wg/.pool, wg/ip-chan/*) ไม่ควรเก็บ apk แยก - ใช้ wg/ ร่วมกัน
    candidates = [
        os.path.join(script_dir, "wg", "wireguard.apk"),
        os.path.join("wg", "wireguard.apk"),
        os.path.join(wg_dir, "wireguard.apk"),
    ]
    with _wg_apk_lock:
        for p in candidates:
            if os.path.exists(p) and os.path.getsize(p) > 1_000_000:
                return p
        # เก็บถาวรที่ wg/ (ไม่ใช่ sub) - คงอยู่ข้าม restart แม้ wg_profile เปลี่ยน
        central_dir = os.path.join(script_dir, "wg")
        try:
            os.makedirs(central_dir, exist_ok=True)
            import urllib.request
            print("[WG] กำลังโหลดแอป WireGuard (ครั้งแรกครั้งเดียว) ลง wg/wireguard.apk...")
            path = os.path.join(central_dir, "wireguard.apk")
            tmp = path + ".part"
            urllib.request.urlretrieve(str(config.get("wg_apk_url", WG_APK_URL)), tmp)
            os.replace(tmp, path)
            return path
        except Exception as e:
            print(f"[WG] โหลดแอป WireGuard ไม่ได้: {e}")
            return None


def windscribe_count_account():
    """เรียกทุกครั้งที่เริ่มไอดีใหม่ - ครบ windscribe_rotate_every ไอดี สลับ IP ให้ 1 ครั้ง"""
    global _windscribe_account_count
    try:
        every = int(config.get("windscribe_rotate_every", 0) or 0)
    except Exception:
        every = 0
    if every <= 0 or not int(config.get("windscribe_autostart", 0) or 0):
        return
    with _windscribe_lock:
        _windscribe_account_count += 1
        if _windscribe_account_count % every:
            return
        ok, out = _windscribe(["ip", "rotate"], timeout=60)
        _st = _windscribe_status()
        ip = _st.get("vpn ip") or _st.get("public ip", "?")
        print(f"[WINDSCRIBE] ครบ {every} ไอดี - สลับ IP {'สำเร็จ' if ok else 'ไม่สำเร็จ'} -> {ip}")


# Backward-compatible alias for startup flow compatibility.
ensure_runtime_bootstrap = lambda: (print_startup_banner(), ensure_warp_bootstrap(), ensure_windscribe_bootstrap(), ensure_python_requirements())

# =========================================================
# Statistics and GUI Tracking
# =========================================================
# ----- Simplified UI Stats Class -----
class RestartTimeoutError(BaseException):
    """ไม่มีการกดอะไรเลยเกิน 500 วิ -> ต้องเด้งออกไปเริ่มไฟล์ใหม่

    สืบจาก BaseException ไม่ใช่ Exception โดยตั้งใจ: ในไฟล์นี้มี `except Exception`
    กับ bare `except` ครอบ capture_screen() อยู่ 20 กว่าจุด ถ้าเป็น Exception ธรรมดา
    มันจะโดนกลืนหมด แล้ววนอยู่ในลูปเดิมตลอดไป (log จะขึ้นคู่ "TIMEOUT: Inactive for
    500s" + "Error: 500s Timeout" ทุก 500 วิ ไม่จบ) พอเป็น BaseException มันจะทะลุ
    ขึ้นไปถึง handler ที่เขียนดักชื่อนี้ไว้จริง ๆ ใน run() แล้ว clear_and_restart
    ไปทำไฟล์ถัดไปได้ตามที่ตั้งใจไว้แต่แรก
    """
    pass


def _fetch_wg_key():
    """เครื่องบอตไม่มีกุญแจ Windscribe -> ดึงจากเครื่องหลักผ่าน Tailscale (wg_key_server.py)
    กุญแจไม่ขึ้น git (repo public) - วิ่งในวง Tailscale ส่วนตัวเท่านั้น"""
    url = str(config.get("wg_key_url", "http://100.80.76.47:8765/key.conf") or "").strip()
    acc = str(config.get("wg_account", "") or "").strip() or "account1"
    acc_dir = os.path.join(os.path.dirname(os.path.abspath(str(config.get("wg_dir", "wg")))), "wg_accounts", acc)
    if not url or glob.glob(os.path.join(acc_dir, "*.conf")):
        return
    try:
        import urllib.request
        data = urllib.request.urlopen(url, timeout=10).read()
        if b"PrivateKey" not in data:
            print(f"[WG-KEY] ได้ข้อมูลจาก {url} แต่ไม่ใช่ไฟล์กุญแจ")
            return
        os.makedirs(acc_dir, exist_ok=True)
        with open(os.path.join(acc_dir, "key.conf"), "wb") as f:
            f.write(data)
        print(f"[WG-KEY] ดึงกุญแจ Windscribe จากเครื่องหลักแล้ว -> {acc_dir}")
    except Exception as e:
        print(f"[WG-KEY] ดึงกุญแจจาก {url} ไม่ได้ ({e}) - เช็คว่าเครื่องหลักรัน wg_key_server.py + Tailscale เปิดอยู่")


class WGNotUpError(RestartTimeoutError):
    """ต่อ VPN ไม่ขึ้น (wg_required) - ไม่ใช่ความผิดของไฟล์ -> คืนไฟล์กลับคิว ไม่ส่ง login-failed"""
    pass


class KaibyDetectedError(RestartTimeoutError):
    """เจอรูปไก่บี้ (เช่น fixkaibynew.bmp) ขณะเปิดหลบไก่บี้ (kaibyskip=1) -> ปิดแอพ ส่งไป kaiby/ และเริ่ม ID ใหม่ทันที"""
    pass

class SimpleUIStats:
    def __init__(self):
        self.total_files = 0
        self.successful_logins = 0
        self.failed_logins = 0
        self.processed_files = 0
        self.connected_devices = 0
        self.lock = threading.RLock()
        self.last_update = time.time()
        self.update_interval = 30
        self.device_statuses = {}
        self.hero_counts = {}
        # Counter สำหรับ hero found/not-found
        self.success_count = 0 # Matches bot success_count
        self.fail_count = 0    # Matches bot fail_count
        self.random_fail_count = 0 # Counter for gacha/swap_shop failures
        # hero found list with counts
        self.hero_found_list = {}  # {hero_combo: count} e.g. {'Yor': 1, 'Yor+Anya': 2}
        self.total_login_time = 0.0
        self.login_time_count = 0
        
    def _get_shared_file(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared_stats.json")

    def save_shared(self):
        """Save stats to a shared file for multi-process sync (Atomic write)"""
        try:
            with self.lock:
                data = {
                    "success_count": self.success_count,
                    "fail_count": self.fail_count,
                    "random_fail_count": self.random_fail_count,
                    "hero_found_list": self.hero_found_list,
                    "device_statuses": self.device_statuses,
                    "last_update": time.time(),
                    "total_login_time": getattr(self, "total_login_time", 0),
                    "login_time_count": getattr(self, "login_time_count", 0)
                }
                path = self._get_shared_file()
                tmp_path = f"{path}.{os.getpid()}.tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                
                # Atomic replace with retry for Windows WinError 32
                for _ in range(5):
                    try:
                        os.replace(tmp_path, path)
                        break
                    except OSError:
                        time.sleep(0.1)
                else:
                    # Fallback
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
        except Exception as e:
            print(f"[DEBUG] save_shared error: {e}")

    def load_shared(self):
        """Load stats from the shared file with retries"""
        shared_file = self._get_shared_file()
        if not os.path.exists(shared_file):
            return
            
        for _ in range(5): # Retry up to 5 times
            try:
                with open(shared_file, "r", encoding="utf-8") as f:
                    content = f.read()
                    if not content: continue
                    data = json.loads(content)
                    with self.lock:
                        # Only update if shared data is newer or to merge
                        self.success_count = max(self.success_count, data.get("success_count", 0))
                        self.fail_count = max(self.fail_count, data.get("fail_count", 0))
                        self.random_fail_count = max(self.random_fail_count, data.get("random_fail_count", 0))
                        
                        # Merge hero lists (take max count), normalize trailing '+' to avoid 'Deku' vs 'Deku+' duplicates
                        shared_heroes = data.get("hero_found_list", {})
                        for h, count in shared_heroes.items():
                            nh = _normalize_hero_label(h) or h
                            self.hero_found_list[nh] = max(self.hero_found_list.get(nh, 0), count)
                            
                        # Load login times
                        self.total_login_time = data.get("total_login_time", self.total_login_time)
                        self.login_time_count = data.get("login_time_count", self.login_time_count)
                            
                        # Update device statuses
                        self.device_statuses.update(data.get("device_statuses", {}))
                break
            except Exception as e:
                time.sleep(0.1)

    def record_login_time(self, duration_sec):
        self.load_shared()
        with self.lock:
            self.total_login_time += duration_sec
            self.login_time_count += 1
            self.save_shared()

    def update(self, total=None, processed=None, success=None, fail=None, random_fail=None, devices=None, hero_found=None, hero_not_found=None):
        self.load_shared() # Pull latest from others first to avoid overwriting counts
        with self.lock:
            if total is not None: self.total_files = total
            if processed is not None: self.processed_files = processed
            if success is not None: 
                # For success/fail, we take the max of (local incremented) vs (shared latest)
                # This is safer than just setting it.
                self.success_count = max(self.success_count, success)
            if fail is not None: 
                self.fail_count = max(self.fail_count, fail)
            if random_fail is not None:
                self.random_fail_count = max(self.random_fail_count, random_fail)
            if devices is not None: self.connected_devices = devices
            if hero_found is not None: self.success_count += hero_found
            if hero_not_found is not None: self.fail_count += hero_not_found
            self.save_shared()
    
    def update_device(self, device_serial, status):
        """Update device status and sync with shared file"""
        self.load_shared() # Pull latest from others first
        with self.lock:
            self.device_statuses[device_serial] = status
            self.save_shared() # Save merged state back
    
    def update_hero(self, hero_name, count=1):
        """Update hero found count and sync"""
        if str(hero_name).endswith(".png") or str(hero_name).startswith(("gachahero", "heroo")):
            hero_name = _hero_display_name(hero_name)
        hero_name = _normalize_hero_label(hero_name) or str(hero_name or "")
        self.load_shared() # Pull latest first
        with self.lock:
            if hero_name not in self.hero_found_list:
                self.hero_found_list[hero_name] = 0
            self.hero_found_list[hero_name] += count
            self.save_shared()

    def get_hero_combo_stats(self):
        self.load_shared() # Always refresh before getting
        with self.lock:
            return dict(self.hero_found_list)

def _parse_hero_mapping_entry(val, fallback=""):
    """แปลงค่าใน HERO_MAPPING -> (display_name, enabled)
    รองรับทั้งแบบใหม่ {"name": "DekuU+", "enabled": 1}, แบบ list ["DekuU+", 1],
    และแบบเดิม "DekuU+" (ถือว่า enabled=True; ค่าว่าง/0 = ปิด)"""
    if isinstance(val, dict):
        disp = str(val.get("name") or fallback or "").strip()
        en = bool(int(val.get("enabled", 1)))
        return disp or str(fallback or ""), en
    if isinstance(val, (list, tuple)) and len(val) >= 2:
        disp = str(val[0] or fallback or "").strip()
        try:
            en = bool(int(val[1]))
        except Exception:
            en = bool(val[1])
        return disp or str(fallback or ""), en
    if isinstance(val, (int, bool)):
        return str(fallback or ""), bool(val)
    if isinstance(val, str):
        s = val.strip()
        return s or str(fallback or ""), bool(s)
    return str(fallback or ""), True


def _is_hero_enabled(name):
    """เช็คว่าฮีโร่ตัวนี้เปิดการค้นหาใน HERO_MAPPING ไหม (1=เปิด, 0=ปิด; ไม่ได้กำหนดถือว่าเปิด)"""
    n = str(name or "")
    key = os.path.splitext(os.path.basename(n))[0].replace("heroo", "gachahero")
    m = config.get("HERO_MAPPING") or {}
    if key in m:
        return _parse_hero_mapping_entry(m[key], key)[1]
    if n in m:
        return _parse_hero_mapping_entry(m[n], n)[1]
    return True


def _normalize_hero_label(name):
    """ตัด '+' หัว/ท้าย และยุบ '++' ซ้ำกลางคำออกจากชื่อฮีโร่ (กันซ้ำ 'Deku' กับ 'Deku+' ใน UI และชื่อไฟล์)"""
    s = str(name or "").strip()
    return re.sub(r'\+{2,}', '+', s).strip('+')


def _hero_display_name(name):
    """ชื่อรูปฮีโร่ -> ชื่อตัวละครตาม HERO_MAPPING (gachahero1.png / heroo1.png / gachahero1 -> Lelouch)
    เดิมถ้าใน config ไม่มี HERO_MAPPING (เคยหายตอน config ถูกบันทึกทับ) จะโชว์/ตั้งชื่อไฟล์เป็น gachahero1.png"""
    n = str(name or "")
    key = os.path.splitext(os.path.basename(n))[0].replace("heroo", "gachahero")
    m = config.get("HERO_MAPPING") or {}
    if key in m:
        raw = _parse_hero_mapping_entry(m[key], key)[0]
        return _normalize_hero_label(raw) or raw
    if n in m:
        raw = _parse_hero_mapping_entry(m[n], n)[0]
        return _normalize_hero_label(raw) or raw
    return _normalize_hero_label(key or n) or (key or n)

ui_stats = SimpleUIStats()
GUI_INSTANCE = None
_PUT_FAIL_STREAK = {}   # device_id -> consecutive Injection FAILED count (auto-recover stuck emu)

if GUI_AVAILABLE:
    class MainConfigWindow(ctk.CTkToplevel):
        """Window to edit config.json settings"""
        def __init__(self, parent):
            super().__init__(parent)
            self.title("⚙️ ตั้งค่า Config")
            self.geometry("550x650")
            self.parent = parent
            
            self.transient(parent)
            self.grab_set()
            self.focus_force()
            
            self.cfg = self.load_config()
            self.vars = {}
            
            scroll_frame = ctk.CTkScrollableFrame(self, width=500, height=500)
            scroll_frame.pack(fill="both", expand=True, padx=20, pady=10)

            # === Direct Mode (ไม่ใช้ Proxy / VPN เด็ดขาด — เข้าเกมเฉย ๆ) ===
            direct_box = ctk.CTkFrame(scroll_frame, fg_color="#1f2937", corner_radius=8)
            direct_box.pack(fill="x", padx=6, pady=(6, 8))
            self.add_switch(
                direct_box,
                "🚫 ไม่ใช้ Proxy / VPN เด็ดขาด (เข้าเกมเฉย ๆ ไม่ทำอะไรเลย)",
                "direct_game_only",
                default=0,
            )
            ctk.CTkLabel(
                direct_box,
                text="   เปิด = ข้าม Proxy Webshare, ExpressVPN, WireGuard, WARP และไม่ตั้งค่าเน็ตใด ๆ",
                font=ctk.CTkFont(size=10),
                text_color="#9ca3af",
                anchor="w",
            ).pack(fill="x", padx=20, pady=(0, 6))

            # === Proxy (Webshare) Username / Password (Backbone p.webshare.io:80) ===
            ctk.CTkLabel(scroll_frame, text="🌐 Proxy (Webshare) — ใส่ Username / Password", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(6, 4), anchor="w")
            ws_box = ctk.CTkFrame(scroll_frame, fg_color="#1f232b", corner_radius=8)
            ws_box.pack(fill="x", padx=6, pady=(0, 10))

            ws_r1 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r1.pack(fill="x", padx=12, pady=(10, 4))
            ctk.CTkLabel(ws_r1, text="Username:", width=85, anchor="w").pack(side="left")
            self.ws_user_entry = ctk.CTkEntry(ws_r1, placeholder_text="เช่น hhdiiqge (ว่างไว้ = ใช้ proxy.txt)")
            self.ws_user_entry.insert(0, str(self.cfg.get("webshare_username", "") or ""))
            self.ws_user_entry.pack(side="left", fill="x", expand=True, padx=(4, 0))

            ws_r2 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r2.pack(fill="x", padx=12, pady=4)
            ctk.CTkLabel(ws_r2, text="Password:", width=85, anchor="w").pack(side="left")
            self.ws_pass_entry = ctk.CTkEntry(ws_r2, placeholder_text="password", show="*")
            self.ws_pass_entry.insert(0, str(self.cfg.get("webshare_password", "") or ""))
            self.ws_pass_entry.pack(side="left", fill="x", expand=True, padx=(4, 6))
            self._ws_show_pw = False
            def _toggle_ws_pw():
                self._ws_show_pw = not self._ws_show_pw
                self.ws_pass_entry.configure(show="" if self._ws_show_pw else "*")
            ctk.CTkButton(ws_r2, text="👁", width=34, fg_color="#334155", command=_toggle_ws_pw).pack(side="left")

            ws_r3 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r3.pack(fill="x", padx=12, pady=4)
            ctk.CTkLabel(ws_r3, text="ช่วง IP:", width=85, anchor="w").pack(side="left")
            ctk.CTkLabel(ws_r3, text="เริ่ม").pack(side="left", padx=(4, 4))
            self.ws_ip_start_entry = ctk.CTkEntry(ws_r3, width=65)
            self.ws_ip_start_entry.insert(0, str(self.cfg.get("webshare_ip_start", 1) or 1))
            self.ws_ip_start_entry.pack(side="left", padx=(0, 10))
            ctk.CTkLabel(ws_r3, text="จำนวน").pack(side="left", padx=(0, 4))
            self.ws_ip_count_entry = ctk.CTkEntry(ws_r3, width=75)
            self.ws_ip_count_entry.insert(0, str(self.cfg.get("webshare_ip_count", 1000) or 1000))
            self.ws_ip_count_entry.pack(side="left")
            ctk.CTkLabel(ws_r3, text="IP (p.webshare.io:3128)", font=ctk.CTkFont(size=11), text_color="gray").pack(side="left", padx=8)

            self.ws_uid_only_var = ctk.BooleanVar(value=bool(int(self.cfg.get("proxy_game_uid_only", 0) if self.cfg.get("proxy_game_uid_only", 0) is not None else 0)))
            ctk.CTkSwitch(
                ws_box,
                text="ประหยัด GB (ฉีด Proxy เฉพาะแอปเกม LGRGS — Google Play ใช้ 0 GB)",
                variable=self.ws_uid_only_var,
            ).pack(anchor="w", padx=14, pady=(4, 6))

            ws_r4 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r4.pack(fill="x", padx=12, pady=(2, 10))
            self.ws_test_status = ctk.CTkLabel(ws_r4, text="ทดสอบจาก PC ใช้เน็ต proxy ~1 KB", font=ctk.CTkFont(size=11), text_color="gray")
            def _run_ws_test():
                _u = self.ws_user_entry.get().strip()
                _p = self.ws_pass_entry.get().strip()
                try:
                    _idx = max(1, int(self.ws_ip_start_entry.get().strip() or 1))
                except Exception:
                    _idx = 1
                self.ws_test_status.configure(text="กำลังทดสอบ p.webshare.io:3128...", text_color="#38bdf8")
                def _bg():
                    ok, info, ms = test_webshare_credentials(_u, _p, ip_index=_idx)
                    if ok:
                        self.after(0, lambda: self.ws_test_status.configure(text=f"✓ สำเร็จ! IP: {info} ({ms}ms)", text_color="#22c55e"))
                    else:
                        self.after(0, lambda: self.ws_test_status.configure(text=f"❌ {info}", text_color="#ef4444"))
                threading.Thread(target=_bg, daemon=True).start()
            ctk.CTkButton(ws_r4, text="🔍 ทดสอบ Proxy", width=130, fg_color="#0284c7", command=_run_ws_test).pack(side="left")
            self.ws_test_status.pack(side="left", padx=10)

            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=6)
            ctk.CTkLabel(scroll_frame, text="🎮 ฟีเจอร์เกม", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(6, 5), anchor="w")
            
            self.add_switch(scroll_frame, "Loop1 (เปิดเกมครั้งแรก)", "first_loop")
            
            # Black Screen Timeout - ใส่ตัวเลข
            black_timeout_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            black_timeout_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(black_timeout_frame, text="TimeOut จอดำ (วินาที):", anchor="w").pack(side="left")
            self.black_timeout_entry = ctk.CTkEntry(black_timeout_frame, width=80)
            self.black_timeout_entry.insert(0, str(self.cfg.get("black_screen_timeout", 8)))
            self.black_timeout_entry.pack(side="left", padx=10)

            self.add_switch(scroll_frame, "7-Day (รับของ 7 วัน)", "7day")

            # เช็คเลเวลบัญชี: อ่านเลขเลเวลหลังล็อกอิน แล้วแยกไฟล์ตามเกณฑ์
            self.add_switch(scroll_frame, "🔢 เช็คเลเวล (แยก lv5+)", "check_lv")
            lv_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            lv_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(lv_frame, text="เกณฑ์เลเวล (<= ค่านี้ = ต่ำ):", anchor="w").pack(side="left")
            self.lv_threshold_entry = ctk.CTkEntry(lv_frame, width=60)
            self.lv_threshold_entry.insert(0, str(self.cfg.get("lv_threshold", 4)))
            self.lv_threshold_entry.pack(side="left", padx=10)
            ctk.CTkLabel(scroll_frame,
                         text=f"      เลเวล <= เกณฑ์ -> {self.cfg.get('lv_low_dir', 'lv-under5')}/    "
                              f"เลเวลมากกว่าเกณฑ์ -> {self.cfg.get('lv_high_dir', 'lv5+')}/\n"
                              "      เปิดโหมดนี้แล้วบอทจะจบที่การคัดเลเวล ไม่ทำกล่อง/สุ่ม/7วันต่อ",
                         font=ctk.CTkFont(size=10), text_color="gray", justify="left").pack(anchor="w", padx=25)
            # เช็ค Ruby/ตั๋ว (พอร์ตจาก ranger-gear.py): เข้าหน้ากาชาแล้ว OCR อ่านเลข
            # เปิดคู่กับเช็คเลเวล = อ่านเลเวลก่อน แล้วค่อยอ่าน ruby/ตั๋ว -> ชื่อไฟล์ ruby[x]+ticket[y]+ชื่อเดิม
            self.add_switch(scroll_frame, "💎 เช็ค Ruby/ตั๋ว (ใส่ในชื่อไฟล์)", "check_ruby_ticket")
            self.add_switch(scroll_frame, "แลกแต้มเขียว Leonard", "shopgacha")
            self.add_switch(scroll_frame, "สุ่มตัว (Swap Shop)", "swap_shop")
            self.add_switch(scroll_frame, "สุ่มตัว Event", "swap_shopevent")
            self.add_switch(scroll_frame, "สลับตู้หลัก/รอง (swap_slot)", "swap_slot")
            _hm_cur = self.cfg.get("HERO_MAPPING") if isinstance(self.cfg.get("HERO_MAPPING"), dict) else {}
            self.swap_slot_hero_entries = {}
            for _hkey in ("gachahero5", "gachahero6", "gachahero7", "gachahero8"):
                _fallback_nm = str(self.cfg.get(f"{_hkey}_name") or f"{_hkey}+").strip()
                _disp_nm, _is_en = _parse_hero_mapping_entry(_hm_cur.get(_hkey, {"name": _fallback_nm, "enabled": 1}), _fallback_nm)
                _hf = ctk.CTkFrame(scroll_frame, fg_color="transparent")
                _hf.pack(fill="x", padx=40, pady=(0, 3))
                ctk.CTkLabel(_hf, text=f"↳ ชื่อ {_hkey}:", anchor="w", width=115).pack(side="left")
                _he = ctk.CTkEntry(_hf, width=130)
                _he.insert(0, _disp_nm)
                _he.pack(side="left", padx=5)
                _hev = ctk.BooleanVar(value=_is_en)
                ctk.CTkSwitch(_hf, text="ค้นหา", width=65, variable=_hev).pack(side="left", padx=5)
                self.swap_slot_hero_entries[_hkey] = (_he, _hev)
            self.add_switch(scroll_frame, "🧩 Auto-Cap (จัดทีมหลัง login)", "auto_cap")
            _ac_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            _ac_frame.pack(fill="x", padx=40, pady=(0, 4))
            ctk.CTkLabel(_ac_frame, text="↳ จำนวนเลื่อนหาตัว:", anchor="w", width=150).pack(side="left")
            self.auto_cap_rounds = ctk.CTkEntry(_ac_frame, width=60)
            self.auto_cap_rounds.insert(0, str(self.cfg.get("auto_cap_scroll_rounds", 40)))
            self.auto_cap_rounds.pack(side="left", padx=5)
            ctk.CTkLabel(_ac_frame, text="ครั้ง", anchor="w").pack(side="left")
            self.add_switch(scroll_frame, "   ↳ 📸 cab-sell (แคปทั้งจอ + รวมรูป ruby/ตั๋ว)", "cab-sell")
            self.add_switch(scroll_frame, "⚡ หลบไก่บี้ (kaibyskip)", "kaibyskip")
            self.add_switch(scroll_frame, "⏩ ข้ามเช็คไก่บี้ (kaibycheck)", "kaibycheck")
            self.add_switch(scroll_frame, "🎮 เล่นด่าน 30 (play30)", "play30")
            self.add_switch(scroll_frame, "🎮 เล่นด่าน 100 (play100)", "play100")
            self.add_switch(scroll_frame, "🎮 เล่นด่าน 150 (play150)", "play150")
            self.add_switch(scroll_frame, "🎡 login-kaiby (wheel / raid-boss หลัง event)", "login-kaiby")
            _lk_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            _lk_frame.pack(fill="x", padx=40, pady=(0, 4))
            ctk.CTkLabel(_lk_frame, text="↳ หาต่อ(วิ) / รอรูป(วิ) / กด wheel3:", anchor="w", width=200).pack(side="left")
            self.login_kaiby_entries = {}
            for _key, _default in (("login_kaiby_idle_sec", 15), ("login_kaiby_step_timeout", 0), ("login_kaiby_wheel_taps", 20)):
                _e = ctk.CTkEntry(_lk_frame, width=45)
                _e.insert(0, str(self.cfg.get(_key, _default)))
                _e.pack(side="left", padx=3)
                self.login_kaiby_entries[_key] = (_e, _default)
            self.add_switch(scroll_frame, "ใช้ตั๋วทั้งหมด", "all-tiket")
            self.add_switch(scroll_frame, "ระบบ Link", "link")
            self.add_switch(scroll_frame, "🎯 ทำเควส (Mission)", "misson")
            self.add_switch(scroll_frame, "ใช้เพชรในการสุ่ม", "all-in")
            
            # Max Gacha - ใส่ตัวเลข
            max_gacha_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            max_gacha_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(max_gacha_frame, text="จำนวนสุ่มสูงสุด (0=ไม่จำกัด):", anchor="w").pack(side="left")
            self.max_gacha_entry = ctk.CTkEntry(max_gacha_frame, width=80)
            self.max_gacha_entry.insert(0, str(self.cfg.get("max-gacha", 0)))
            self.max_gacha_entry.pack(side="left", padx=10)
            
            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="⚙️ ตั้งค่า Gear", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")
            
            self.add_switch(scroll_frame, "Ruby-Gear 200", "ruby-gear200")
            self.add_switch(scroll_frame, "สุ่ม Gear", "random-gear")
            self.add_switch(scroll_frame, "ตรวจสอบ Gear", "check-gear")
            self.add_switch(scroll_frame, "ใช้ OCR (อ่านข้อความ)", "use_ocr")
            
            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="🔸 ตัวรอง (Hero_low)", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")

            low_cfg = self.cfg.get("Hero_low", {}) or {}
            self.hero_low_search = ctk.BooleanVar(value=bool(low_cfg.get("search", 1)))
            self.hero_low_mode = ctk.BooleanVar(value=bool(low_cfg.get("enabled", 0)))
            ctk.CTkSwitch(scroll_frame, text="หาตัวรอง (low1 / low2)",
                          variable=self.hero_low_search).pack(pady=5, padx=20, anchor="w")
            ctk.CTkSwitch(scroll_frame, text="เจอแล้วสุ่มต่อ  (ปิด = เจอแล้วจบเลย)",
                          variable=self.hero_low_mode).pack(pady=5, padx=20, anchor="w")
            ctk.CTkLabel(scroll_frame,
                         text="ตั้งชื่อรูป/ชื่อที่จะใส่ไฟล์ ได้ที่ปุ่ม 🏷 ตั้งชื่อ Ranger",
                         font=ctk.CTkFont(size=10), text_color="gray").pack(anchor="w", padx=25)

            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="🚀 ความเร็ว (Performance)", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")

            self.add_switch(scroll_frame, "⚡ Minitouch (กดเร็ว ไม่เรียก adb ทุกครั้ง)", "minitouch", default=0)
            self.add_switch(scroll_frame, "🧠 จำตำแหน่งปุ่ม (ไม่สแกนทั้งจอซ้ำ)", "pos_cache", default=1)

            scan_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            scan_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(scan_frame, text="สแกน error ทุกกี่วิ (0=ทุกเฟรม):", anchor="w", width=210).pack(side="left")
            self.scan_interval_entry = ctk.CTkEntry(scan_frame, width=60)
            self.scan_interval_entry.insert(0, str(self.cfg.get("scan_interval", 1.0)))
            self.scan_interval_entry.pack(side="left", padx=5)

            loop_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            loop_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(loop_frame, text="หน่วงลูปหาปุ่ม (ว่าง=ค่าเดิม):", anchor="w", width=210).pack(side="left")
            self.loop_delay_entry = ctk.CTkEntry(loop_frame, width=60)
            if self.cfg.get("loop_delay") is not None:
                self.loop_delay_entry.insert(0, str(self.cfg.get("loop_delay")))
            self.loop_delay_entry.pack(side="left", padx=5)

            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="📦 ตั้งค่ากล่อง", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")
            
            box_settings = self.cfg.get("box_settings", {})
            self.box_first_round = ctk.BooleanVar(value=bool(box_settings.get("first_round", 1)))
            self.box_second_round = ctk.BooleanVar(value=bool(box_settings.get("second_round", 1)))
            
            ctk.CTkSwitch(scroll_frame, text="รอบแรก", variable=self.box_first_round).pack(pady=5, padx=20, anchor="w")
            ctk.CTkSwitch(scroll_frame, text="รอบที่สอง", variable=self.box_second_round).pack(pady=5, padx=20, anchor="w")
            
            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="📡 ตั้งค่าช่อง", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")
            
            self.channel_var = ctk.StringVar(value=self.cfg.get("channel", "ch2"))
            channel_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            channel_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(channel_frame, text="เลือกช่อง:").pack(side="left")
            channel_options = ["ch1", "ch2", "ch3", "ch4", "ch5"]
            ctk.CTkOptionMenu(channel_frame, variable=self.channel_var, values=channel_options, width=100).pack(side="left", padx=10)
            
            self.add_switch(scroll_frame, "ใช้รูปช่อง", "channels_img")
            
            # =============================================
            # ส่วนตั้งค่า Auto Trade
            # =============================================
            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="🛒 Auto Trade (ซื้อของ Swap Shop)", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")
            
            auto_trade_cfg = self.cfg.get("auto_trade", {})
            self.auto_trade_enabled = ctk.BooleanVar(value=bool(auto_trade_cfg.get("enabled", 1)))
            ctk.CTkSwitch(scroll_frame, text="เปิดใช้งาน Auto Trade", variable=self.auto_trade_enabled).pack(pady=5, padx=20, anchor="w")
            
            # Shop1 - เพชร
            shop1_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            shop1_frame.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(shop1_frame, text="💎 เพชร (swap_shop1):", anchor="w", width=180).pack(side="left")
            self.auto_trade_shop1 = ctk.CTkEntry(shop1_frame, width=60)
            self.auto_trade_shop1.insert(0, str(auto_trade_cfg.get("swap_shop1", 1)))
            self.auto_trade_shop1.pack(side="left", padx=5)
            ctk.CTkLabel(shop1_frame, text="ครั้ง", anchor="w").pack(side="left")
            
            # Shop2 - ตั๋ว
            shop2_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            shop2_frame.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(shop2_frame, text="🎟️ ตั๋ว (swap_shop2):", anchor="w", width=180).pack(side="left")
            self.auto_trade_shop2 = ctk.CTkEntry(shop2_frame, width=60)
            self.auto_trade_shop2.insert(0, str(auto_trade_cfg.get("swap_shop2", 1)))
            self.auto_trade_shop2.pack(side="left", padx=5)
            ctk.CTkLabel(shop2_frame, text="ครั้ง", anchor="w").pack(side="left")
            
            # Shopkom - กบฟ้า
            shopkom_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            shopkom_frame.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(shopkom_frame, text="🐸 กบฟ้า (swap_shopkom):", anchor="w", width=180).pack(side="left")
            self.auto_trade_shopkom = ctk.CTkEntry(shopkom_frame, width=60)
            self.auto_trade_shopkom.insert(0, str(auto_trade_cfg.get("swap_shopkom", 1)))
            self.auto_trade_shopkom.pack(side="left", padx=5)
            ctk.CTkLabel(shopkom_frame, text="ครั้ง", anchor="w").pack(side="left")
            
            # Shopkom9star - กบ9ดาว
            shopkom9_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            shopkom9_frame.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(shopkom9_frame, text="⭐ กบ9ดาว (swap_shopkom9star):", anchor="w", width=180).pack(side="left")
            self.auto_trade_shopkom9star = ctk.CTkEntry(shopkom9_frame, width=60)
            self.auto_trade_shopkom9star.insert(0, str(auto_trade_cfg.get("swap_shopkom9star", 1)))
            self.auto_trade_shopkom9star.pack(side="left", padx=5)
            ctk.CTkLabel(shopkom9_frame, text="ครั้ง", anchor="w").pack(side="left")

            # =============================================
            # ส่วนย้ายไฟล์ login-success → input-id (ตั้งเวลา + ย้ายเอง)
            # =============================================
            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="📤 ย้ายไฟล์ Success → input-id", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(5, 5), anchor="w")

            move_cfg = self.cfg.get("move_success", {})
            self.move_success_enabled = ctk.BooleanVar(value=bool(move_cfg.get("enabled", 0)))
            ctk.CTkSwitch(scroll_frame, text="เปิดย้ายอัตโนมัติตามเวลา", variable=self.move_success_enabled).pack(pady=5, padx=20, anchor="w")

            move_time_frame = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            move_time_frame.pack(fill="x", padx=20, pady=5)
            ctk.CTkLabel(move_time_frame, text="เวลาที่ย้าย (HH:MM):", anchor="w").pack(side="left")
            self.move_time_entry = ctk.CTkEntry(move_time_frame, width=80)
            self.move_time_entry.insert(0, str(move_cfg.get("time", "09:00")))
            self.move_time_entry.pack(side="left", padx=10)

            ctk.CTkButton(scroll_frame, text="📤 ย้ายเลยตอนนี้", command=self.manual_move_success, fg_color="#3b8ed0", hover_color="#2f72a8", width=150).pack(pady=5, padx=20, anchor="w")

            # =============================================
            # ส่วนตั้งค่าหน้าจออีมูเลเตอร์ (ต้องตรง ไม่งั้นบอทกดเพี้ยน)
            # =============================================
            ctk.CTkFrame(scroll_frame, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll_frame, text="⚙ ตั้งค่าจอ MuMu — ความละเอียด / FPS / CPU / RAM / root / renderer / App running (ปล่อยว่าง = ไม่แตะค่าเดิม)", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=(5, 5), anchor="w")

            mumu_row = ctk.CTkFrame(scroll_frame, fg_color="transparent")
            mumu_row.pack(fill="x", padx=20, pady=5)

            def _entry(parent, label, value, width=60, color=None):
                ctk.CTkLabel(parent, text=label, anchor="w",
                             text_color=color or "#dddddd").pack(side="left", padx=(0, 3))
                e = ctk.CTkEntry(parent, width=width)
                e.insert(0, "" if value is None else str(value))
                e.pack(side="left", padx=(0, 10))
                return e

            self.screen_w_entry = _entry(mumu_row, "กว้าง", self.cfg.get("screen_width", 960))
            self.screen_h_entry = _entry(mumu_row, "สูง", self.cfg.get("screen_height", 540))
            self.screen_dpi_entry = _entry(mumu_row, "DPI", self.cfg.get("screen_dpi", 160))
            self.mumu_fps_entry = _entry(mumu_row, "FPS", self.cfg.get("mumu_fps", 30), color="#3b8ed0")
            self.mumu_cpu_entry = _entry(mumu_row, "CPU core", self.cfg.get("mumu_cpu", 2))
            self.mumu_ram_entry = _entry(mumu_row, "RAM GB", self.cfg.get("mumu_ram", 2))

            ctk.CTkLabel(mumu_row, text="root", anchor="w").pack(side="left", padx=(0, 3))
            self.mumu_root_menu = ctk.CTkOptionMenu(mumu_row, width=80, values=["", "เปิด", "ปิด"])
            self.mumu_root_menu.set(str(self.cfg.get("mumu_root", "เปิด")))
            self.mumu_root_menu.pack(side="left", padx=(0, 10))

            ctk.CTkLabel(mumu_row, text="renderer", anchor="w").pack(side="left", padx=(0, 3))
            self.mumu_renderer_menu = ctk.CTkOptionMenu(mumu_row, width=100, values=["", "DirectX", "Vulkan"])
            self.mumu_renderer_menu.set(str(self.cfg.get("mumu_renderer", "DirectX")))
            self.mumu_renderer_menu.pack(side="left", padx=(0, 10))

            ctk.CTkLabel(mumu_row, text="App running", anchor="w").pack(side="left", padx=(0, 3))
            self.mumu_app_menu = ctk.CTkOptionMenu(mumu_row, width=80, values=["", "เปิด", "ปิด"])
            self.mumu_app_menu.set(str(self.cfg.get("mumu_app_running", "เปิด")))
            self.mumu_app_menu.pack(side="left", padx=(0, 10))

            ctk.CTkLabel(scroll_frame, text="ค่าที่ปล่อยว่างจะไม่ถูกแตะ · ความละเอียดต้องใส่ครบทั้ง กว้าง+สูง+DPI ถึงจะมีผล · จอที่ปิดอยู่ค่าจะมีผลตอนเปิดครั้งถัดไป",
                         font=ctk.CTkFont(size=11), text_color="#7a8fa6", anchor="w").pack(padx=20, anchor="w")

            self.screen_check_var = ctk.BooleanVar(value=bool(self.cfg.get("screen_check", 1)))
            ctk.CTkSwitch(scroll_frame, text="เช็คค่าพวกนี้ก่อนเริ่ม (ไม่ตรง = ตั้งให้อัตโนมัติ)", variable=self.screen_check_var).pack(pady=5, padx=20, anchor="w")

            self.screen_auto_apply_all_var = ctk.BooleanVar(value=bool(self.cfg.get("screen_auto_apply_all", 1)))
            ctk.CTkSwitch(scroll_frame, text="auto apply to all devices (ทุกจอใช้ profile เดียว)", variable=self.screen_auto_apply_all_var).pack(pady=5, padx=20, anchor="w")

            self.screen_restart_var = ctk.BooleanVar(value=bool(self.cfg.get("screen_restart_mumu", 1)))
            ctk.CTkSwitch(scroll_frame, text="ตั้งค่าแล้วรี MuMu ให้เอง", variable=self.screen_restart_var).pack(pady=5, padx=20, anchor="w")

            self.screen_relaunch_var = ctk.BooleanVar(value=bool(self.cfg.get("screen_auto_relaunch", 1)))
            ctk.CTkSwitch(scroll_frame, text="รีเสร็จแล้วรันโปรแกรมใหม่เอง (auto)", variable=self.screen_relaunch_var).pack(pady=5, padx=20, anchor="w")

            ctk.CTkButton(scroll_frame, text="⚙ ตั้งค่าจอเลยตอนนี้", command=self.manual_set_display,
                          fg_color="#3b8ed0", hover_color="#2f72a8", width=180).pack(pady=5, padx=20, anchor="w")

            btn_frame = ctk.CTkFrame(self, fg_color="transparent")
            btn_frame.pack(fill="x", padx=20, pady=10)
            
            ctk.CTkButton(btn_frame, text="💾 บันทึก", command=self.save, fg_color="#2cc985", hover_color="#229f69", width=150).pack(side="left", padx=5)
            ctk.CTkButton(btn_frame, text="❌ ยกเลิก", command=self.destroy, fg_color="#555555", hover_color="#444444", width=100).pack(side="right", padx=5)
        
        def load_config(self):
            try:
                if os.path.exists('configmain.json'):
                    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json"), 'r', encoding='utf-8') as f:
                        return json.load(f)
            except Exception as e:
                print(f"Error loading config: {e}")
            return {}
        
        def add_switch(self, parent, label, key, default=0):
            val = self.cfg.get(key, default)
            var = ctk.BooleanVar(value=bool(val))
            self.vars[key] = var
            ctk.CTkSwitch(parent, text=label, variable=var).pack(pady=5, padx=20, anchor="w")

        def manual_set_display(self):
            """กดตั้งค่าจอ MuMu ตามช่องข้างบนเดี๋ยวนี้ (บันทึกก่อนแล้วค่อยสั่ง)"""
            try:
                self.save(close=False)
                r = mumu_set_display(restart=bool(config.get("screen_restart_mumu", 1)))
                if r["changed"]:
                    msg = f"ตั้งค่าแล้ว {len(set(r['changed']))} จอ, รีสตาร์ท {len(r['restarted'])} จอ"
                elif r["errors"]:
                    msg = "ตั้งค่าไม่สำเร็จ"
                else:
                    msg = "ทุกจอค่าตรงอยู่แล้ว ไม่ต้องแก้"
                if r["errors"]:
                    msg += chr(10)*2 + chr(10).join(r["errors"][:5])
                messagebox.showinfo("ตั้งค่าจอ MuMu", msg)
            except Exception as e:
                messagebox.showerror("Error", f"ตั้งค่าจอไม่สำเร็จ: {e}")

        def manual_move_success(self):
            """ย้ายไฟล์จาก login-success ไป input-id เดี๋ยวนี้ (กดเอง)"""
            try:
                move_cfg = self.cfg.get("move_success", {})
                src = move_cfg.get("source", "login-success")
                dst = move_cfg.get("dest", "input-id")
                moved, msg = move_success_to_input(src, dst)
                messagebox.showinfo("ย้ายไฟล์", msg)
                try:
                    self.parent.log("INFO", f"📤 {msg}")
                except Exception:
                    pass
            except Exception as e:
                messagebox.showerror("Error", f"ย้ายไม่สำเร็จ: {e}")

        def save(self, close=True):
            """close=False = บันทึกเงียบ ๆ ไม่ปิดหน้าต่าง (ใช้ตอนกดปุ่มตั้งค่าจอ)"""
            try:
                _prev_direct = int(self.cfg.get("direct_game_only", 0) or 0)
                for key, var in self.vars.items():
                    self.cfg[key] = 1 if var.get() else 0
                
                if "box_settings" not in self.cfg:
                    self.cfg["box_settings"] = {}
                self.cfg["box_settings"]["first_round"] = 1 if self.box_first_round.get() else 0
                self.cfg["box_settings"]["second_round"] = 1 if self.box_second_round.get() else 0
                self.cfg["channel"] = self.channel_var.get()
                
                # Save max-gacha as number
                try:
                    self.cfg["max-gacha"] = int(self.max_gacha_entry.get())
                except:
                    self.cfg["max-gacha"] = 0

                # เกณฑ์เลเวล (ใช้คู่กับสวิตช์ "เช็คเลเวล")
                try:
                    self.cfg["lv_threshold"] = int(self.lv_threshold_entry.get())
                except Exception:
                    self.cfg["lv_threshold"] = 4
                self.cfg.setdefault("lv_low_dir", "lv-under5")
                self.cfg.setdefault("lv_high_dir", "lv5+")
                
                # Save black_screen_timeout as number
                try:
                    self.cfg["black_screen_timeout"] = int(self.black_timeout_entry.get())
                except:
                    self.cfg["black_screen_timeout"] = 8

                # Hero_low - แตะแค่ 2 สวิตช์นี้ ชื่อรูป/ชื่อไฟล์ (low1, low2) เป็นของ
                # หน้าต่าง "ตั้งชื่อ Ranger" ต้องคงไว้ ไม่งั้นกดบันทึกที่นี่แล้วชื่อหาย
                low_cfg = self.cfg.get("Hero_low")
                if not isinstance(low_cfg, dict):
                    low_cfg = {}
                low_cfg["search"] = 1 if self.hero_low_search.get() else 0
                low_cfg["enabled"] = 1 if self.hero_low_mode.get() else 0
                self.cfg["Hero_low"] = low_cfg

                # บันทึกชื่อ + สถานะของ gachahero5-8 โดยคง mapping อื่นจากดิสก์ไว้
                try:
                    _disk_cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json")
                    if os.path.exists(_disk_cfg_path):
                        with open(_disk_cfg_path, "r", encoding="utf-8") as _df:
                            _disk_hm = (json.load(_df) or {}).get("HERO_MAPPING")
                            if isinstance(_disk_hm, dict):
                                self.cfg["HERO_MAPPING"] = _disk_hm
                except Exception:
                    pass
                _hm_save = self.cfg.get("HERO_MAPPING")
                if not isinstance(_hm_save, dict):
                    _hm_save = {}
                for _hkey, (_he, _hev) in getattr(self, "swap_slot_hero_entries", {}).items():
                    _nm_val = _he.get().strip() or f"{_hkey}+"
                    _hm_save[_hkey] = {"name": _nm_val, "enabled": 1 if _hev.get() else 0}
                    self.cfg[f"{_hkey}_name"] = _nm_val
                self.cfg["HERO_MAPPING"] = _hm_save

                try:
                    self.cfg["scan_interval"] = float(self.scan_interval_entry.get())
                except:
                    self.cfg["scan_interval"] = 1.0

                # blank = ไม่ override ปล่อยให้แต่ละลูปใช้ค่าเดิมของมัน
                loop_txt = self.loop_delay_entry.get().strip()
                if not loop_txt:
                    self.cfg["loop_delay"] = None
                else:
                    try:
                        self.cfg["loop_delay"] = float(loop_txt)
                    except:
                        self.cfg["loop_delay"] = None
                
                # Save auto_trade settings
                if "auto_trade" not in self.cfg:
                    self.cfg["auto_trade"] = {}
                self.cfg["auto_trade"]["enabled"] = 1 if self.auto_trade_enabled.get() else 0
                try:
                    self.cfg["auto_cap_scroll_rounds"] = max(1, int(self.auto_cap_rounds.get()))
                except Exception:
                    self.cfg["auto_cap_scroll_rounds"] = 40
                for _key, (_e, _default) in self.login_kaiby_entries.items():
                    try:
                        self.cfg[_key] = max(0 if _key == "login_kaiby_step_timeout" else 1, int(_e.get()))
                    except Exception:
                        self.cfg[_key] = _default
                try:
                    self.cfg["auto_trade"]["swap_shop1"] = int(self.auto_trade_shop1.get())
                except:
                    self.cfg["auto_trade"]["swap_shop1"] = 1
                try:
                    self.cfg["auto_trade"]["swap_shop2"] = int(self.auto_trade_shop2.get())
                except:
                    self.cfg["auto_trade"]["swap_shop2"] = 1
                try:
                    self.cfg["auto_trade"]["swap_shopkom"] = int(self.auto_trade_shopkom.get())
                except:
                    self.cfg["auto_trade"]["swap_shopkom"] = 1
                try:
                    self.cfg["auto_trade"]["swap_shopkom9star"] = int(self.auto_trade_shopkom9star.get())
                except:
                    self.cfg["auto_trade"]["swap_shopkom9star"] = 1

                # Save move_success settings (ย้ายไฟล์ login-success → input-id)
                if "move_success" not in self.cfg:
                    self.cfg["move_success"] = {}
                self.cfg["move_success"]["enabled"] = 1 if self.move_success_enabled.get() else 0
                self.cfg["move_success"]["time"] = (self.move_time_entry.get().strip() or "09:00")
                self.cfg["move_success"].setdefault("source", "login-success")
                self.cfg["move_success"].setdefault("dest", "input-id")

                # Save screen settings (ตั้งค่าหน้าจออีมูเลเตอร์)
                self.cfg["screen_check"] = 1 if self.screen_check_var.get() else 0
                self.cfg["screen_auto_apply_all"] = 1 if self.screen_auto_apply_all_var.get() else 0
                self.cfg["screen_restart_mumu"] = 1 if self.screen_restart_var.get() else 0
                self.cfg["screen_auto_relaunch"] = 1 if self.screen_relaunch_var.get() else 0
                # ช่องตัวเลข: ว่าง = "" (ไม่แตะค่าเดิมของอีมู), ไม่ใช่เลข = คืนค่าเดิมใน config
                for key, entry in (("screen_width", self.screen_w_entry),
                                   ("screen_height", self.screen_h_entry),
                                   ("screen_dpi", self.screen_dpi_entry),
                                   ("mumu_fps", self.mumu_fps_entry),
                                   ("mumu_cpu", self.mumu_cpu_entry),
                                   ("mumu_ram", self.mumu_ram_entry)):
                    raw = entry.get().strip()
                    if raw == "":
                        self.cfg[key] = ""
                        continue
                    try:
                        self.cfg[key] = int(float(raw))
                    except Exception:
                        pass   # กรอกมั่ว = เก็บค่าเดิมไว้
                self.cfg["mumu_root"] = self.mumu_root_menu.get().strip()
                self.cfg["mumu_renderer"] = self.mumu_renderer_menu.get().strip()
                self.cfg["mumu_app_running"] = self.mumu_app_menu.get().strip()

                # Save Webshare Username / Password Backbone settings
                self.cfg["webshare_username"] = _clean_webshare_base_user(self.ws_user_entry.get())
                self.cfg["webshare_password"] = self.ws_pass_entry.get().strip()
                try:
                    self.cfg["webshare_ip_start"] = max(1, int(self.ws_ip_start_entry.get().strip() or 1))
                except Exception:
                    self.cfg["webshare_ip_start"] = 1
                try:
                    self.cfg["webshare_ip_count"] = max(1, min(5000, int(self.ws_ip_count_entry.get().strip() or 1000)))
                except Exception:
                    self.cfg["webshare_ip_count"] = 1000
                self.cfg["proxy_game_uid_only"] = 1 if self.ws_uid_only_var.get() else 0

                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json"), 'w', encoding='utf-8') as f:
                    json.dump(self.cfg, f, indent=4, ensure_ascii=False)
                
                try:
                    global load_config
                    load_config()
                    if not _direct_game_only():
                        ensure_webshare_backbone_file()
                except Exception as ex:
                    print(ex)
                self.parent.log("INFO", "✅ Config.json อัพเดทแล้ว")

                _new_direct = int(self.cfg.get("direct_game_only", 0) or 0)
                if close and (_new_direct != _prev_direct):
                    self.parent.log("INFO", "🔄 เปลี่ยนโหมด Proxy/Direct -> ล้าง proxy ที่บอทฉีด + ปิดเกม + รีสตาร์ทโปรแกรมใหม่ทันที")
                    try:
                        self.destroy()
                    except Exception:
                        pass
                    _relaunch_on_config_toggle(self.parent)
                    return

                if close:
                    messagebox.showinfo("สำเร็จ", "บันทึก Config เรียบร้อย!")
                    self.destroy()
            except Exception as e:
                messagebox.showerror("Error", f"บันทึกไม่สำเร็จ: {e}")


    class HeroConfigWindow(ctk.CTkToplevel):
        """
        หน้าต่างตั้งค่าชื่อ Ranger และ Gear
        HERO_MAPPING = ตั้งชื่อ Ranger ที่จะได้เมื่อพบรูป
        เช่น gachahero1.png พบแล้วจะตั้งชื่อไฟล์เป็น "som+"
        """
        def __init__(self, parent):
            super().__init__(parent)
            self.title("🦸 ตั้งชื่อ Ranger & Gear")
            self.geometry("600x700")
            self.parent = parent
            
            self.transient(parent)
            self.grab_set()
            self.focus_force()
            
            self.cfg = self.load_config()
            
            self.tabview = ctk.CTkTabview(self, width=550, height=550)
            self.tabview.pack(fill="both", expand=True, padx=20, pady=10)
            
            self.tabview.add("🦸 Rangers")
            self.tabview.add("⚙️ Gears")
            self.tabview.add("🔫 Weapons")
            
            self.setup_hero_tab()
            self.setup_gear_tab()
            self.setup_weapon_tab()
            
            ctk.CTkButton(self, text="💾 บันทึกทั้งหมด", command=self.save_all, fg_color="#2cc985", hover_color="#229f69").pack(pady=10)
        
        def load_config(self):
            try:
                if os.path.exists('configmain.json'):
                    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json"), 'r', encoding='utf-8') as f:
                        return json.load(f)
            except Exception as e:
                print(f"Error loading config: {e}")
            return {}
        
        def setup_hero_tab(self):
            tab = self.tabview.tab("🦸 Rangers")
            
            # คำอธิบาย
            desc_frame = ctk.CTkFrame(tab, fg_color="#2b2b2b", corner_radius=8)
            desc_frame.pack(fill="x", padx=10, pady=(10, 5))
            ctk.CTkLabel(
                desc_frame, 
                text="📌 ตั้งชื่อ Ranger ที่จะบันทึก (gachahero1–8)\n📂 รูปอยู่ที่: img/ranger-gacha/gachahero1..8 (.png / .bmp / .jpg)\n💡 swap_slot=1: เจอ gachahero1/2 -> ไปตู้ gachaslotnew2 | เจอ gachahero5/6 -> ไปตู้ gachaslotnew3",
                font=ctk.CTkFont(size=11),
                text_color="gray",
                justify="left"
            ).pack(padx=10, pady=5)
            
            ctk.CTkLabel(tab, text="รูป → ชื่อ Ranger", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=5)
            
            self.hero_entries = {}
            hero_mapping = dict(self.cfg.get("HERO_MAPPING") or {})
            for _i in range(1, 9):
                _hk = f"gachahero{_i}"
                if _hk not in hero_mapping:
                    _def_nm = str(self.cfg.get(f"{_hk}_name") or _hk).strip()
                    hero_mapping[_hk] = {"name": _def_nm, "enabled": 1}
            if os.path.isdir("img/ranger-gacha"):
                for _fn in sorted(os.listdir("img/ranger-gacha")):
                    if _fn.lower().startswith("gachahero") and _fn.lower().endswith((".png", ".bmp", ".jpg", ".jpeg")):
                        _st = os.path.splitext(_fn)[0]
                        if _st not in hero_mapping:
                            hero_mapping[_st] = {"name": _st, "enabled": 1}
            
            scroll = ctk.CTkScrollableFrame(tab, width=480, height=300)
            scroll.pack(fill="both", expand=True, padx=10)
            
            for img, raw_val in hero_mapping.items():
                disp_name, is_en = _parse_hero_mapping_entry(raw_val, img)
                frame = ctk.CTkFrame(scroll, fg_color="transparent")
                frame.pack(fill="x", pady=2)
                ctk.CTkLabel(frame, text=f"{img}.png:", width=110, anchor="e").pack(side="left")
                entry = ctk.CTkEntry(frame, width=180)
                entry.insert(0, disp_name)
                entry.pack(side="left", padx=5)
                en_var = ctk.BooleanVar(value=is_en)
                ctk.CTkSwitch(frame, text="ค้นหา", width=70, variable=en_var).pack(side="left", padx=5)
                self.hero_entries[img] = (entry, en_var)

            # ---- Hero_low: ตัวรอง เจอแล้วไม่จบงาน แค่เอาชื่อไปต่อหน้าชื่อไฟล์ ----
            ctk.CTkFrame(scroll, height=2, fg_color="gray30").pack(fill="x", pady=10)
            ctk.CTkLabel(scroll, text="🔸 ตัวรอง (Hero_low)",
                         font=ctk.CTkFont(size=13, weight="bold")).pack(pady=(5, 2), anchor="w")
            ctk.CTkLabel(
                scroll,
                text="ตั้งชื่อรูปและชื่อที่จะใส่ในชื่อไฟล์ (วางรูปที่ img/ranger-gacha/)\n"
                     "  เปิด  = จดชื่อไว้แล้วสุ่มต่อ เจอตัวหลักทีหลัง -> ตัวรอง+ตัวหลัก\n"
                     "          สุ่มจนจบไม่เจอตัวหลัก -> เก็บเข้า backup-id ด้วยชื่อตัวรอง\n"
                     "  ปิด   = เจอแล้วจบเลย ส่งไฟล์ออกทันที ไม่สุ่มต่อ\n"
                     "ไม่อยากให้หาตัวไหน -> ปิดสวิตช์ หรือลบชื่อให้ว่าง",
                font=ctk.CTkFont(size=10), text_color="gray", justify="left").pack(anchor="w", padx=5)

            low_cfg = self.cfg.get("Hero_low", {}) or {}
            self.hero_low_enabled = ctk.BooleanVar(value=bool(low_cfg.get("enabled", 0)))
            ctk.CTkSwitch(scroll, text="เจอตัวรองแล้วสุ่มต่อ  (ปิด = เจอแล้วจบเลย)",
                          variable=self.hero_low_enabled).pack(pady=5, padx=5, anchor="w")

            self.hero_low_entries = {}
            low_keys = sorted(k for k in low_cfg.keys() if k not in ("enabled", "search"))
            if not low_keys:
                low_keys = ["low1", "low2"]
            # เพิ่มไฟล์ low*.bmp / low*.png ที่มีจริงใน img/ranger-gacha/ ด้วยถ้ายังไม่อยู่ใน list
            if os.path.isdir("img/ranger-gacha"):
                for _fn in sorted(os.listdir("img/ranger-gacha")):
                    if _fn.lower().startswith("low") and _fn.lower().endswith((".bmp", ".png")):
                        _stem = os.path.splitext(_fn)[0]
                        if _stem not in low_keys:
                            low_keys.append(_stem)
            for key in low_keys:
                item = low_cfg.get(key)
                if isinstance(item, dict):
                    img_v = item.get("img", f"{key}.bmp")
                    name_v = item.get("name", "")
                    low_en = bool(int(item.get("enabled", 1)))
                elif isinstance(item, str):
                    img_v, name_v, low_en = f"{key}.bmp", item, True
                else:
                    img_v, name_v, low_en = f"{key}.bmp", "", True
                frame = ctk.CTkFrame(scroll, fg_color="transparent")
                frame.pack(fill="x", pady=2)
                ctk.CTkLabel(frame, text=f"{key}:", width=50, anchor="e").pack(side="left")
                e_img = ctk.CTkEntry(frame, width=110, placeholder_text="low1.bmp")
                e_img.insert(0, img_v)
                e_img.pack(side="left", padx=3)
                ctk.CTkLabel(frame, text="→", width=18).pack(side="left")
                e_name = ctk.CTkEntry(frame, width=130, placeholder_text="kikoru+")
                e_name.insert(0, name_v)
                e_name.pack(side="left", padx=3)
                en_var = ctk.BooleanVar(value=low_en)
                ctk.CTkSwitch(frame, text="", width=45, variable=en_var).pack(side="left", padx=3)
                self.hero_low_entries[key] = (e_img, e_name, en_var)

        def setup_gear_tab(self):
            tab = self.tabview.tab("⚙️ Gears")
            
            desc_frame = ctk.CTkFrame(tab, fg_color="#2b2b2b", corner_radius=8)
            desc_frame.pack(fill="x", padx=10, pady=(10, 5))
            ctk.CTkLabel(
                desc_frame, 
                text="📌 ตั้งชื่อ Gear ที่จะบันทึก\\nเมื่อบอทพบรูป gearimgX.png จะตั้งชื่อไฟล์ตามที่กำหนด", 
                font=ctk.CTkFont(size=11),
                text_color="gray",
                justify="left"
            ).pack(padx=10, pady=5)
            
            ctk.CTkLabel(tab, text="รูป → ชื่อ Gear", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=5)
            
            self.gear_entries = {}
            gear_mapping = self.cfg.get("gearname", {})
            
            scroll = ctk.CTkScrollableFrame(tab, width=480, height=300)
            scroll.pack(fill="both", expand=True, padx=10)
            
            for img, name in gear_mapping.items():
                frame = ctk.CTkFrame(scroll, fg_color="transparent")
                frame.pack(fill="x", pady=2)
                ctk.CTkLabel(frame, text=f"{img}.png:", width=130, anchor="e").pack(side="left")
                entry = ctk.CTkEntry(frame, width=200)
                entry.insert(0, name)
                entry.pack(side="left", padx=5)
                self.gear_entries[img] = entry
        
        def setup_weapon_tab(self):
            tab = self.tabview.tab("🔫 Weapons")
            ctk.CTkLabel(tab, text="เปิด/ปิด Weapon ที่ต้องการตรวจสอบ", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=10)
            
            self.weapon_vars = {}
            weapon_mapping = self.cfg.get("weaponname", {})
            
            for img, enabled in weapon_mapping.items():
                var = ctk.BooleanVar(value=enabled == "true" or enabled == True)
                self.weapon_vars[img] = var
                ctk.CTkSwitch(tab, text=img, variable=var).pack(pady=5, padx=20, anchor="w")
        
        def save_all(self):
            try:
                hero_mapping = {}
                for img, (entry, en_var) in self.hero_entries.items():
                    _nm = entry.get().strip()
                    hero_mapping[img] = {
                        "name": _nm,
                        "enabled": 1 if en_var.get() else 0
                    }
                    if img in ("gachahero5", "gachahero6", "gachahero7", "gachahero8") and _nm:
                        self.cfg[f"{img}_name"] = _nm
                self.cfg["HERO_MAPPING"] = hero_mapping

                # Hero_low - เก็บทุกแถวที่มีชื่อรูปไว้ (ชื่อว่างหรือปิด enabled=0 จะไม่ถูกค้นหา แต่ยังโชว์ให้แก้ชื่อได้)
                prev_low = self.cfg.get("Hero_low")
                prev_search = prev_low.get("search", 1) if isinstance(prev_low, dict) else 1
                hero_low = {"search": prev_search,
                            "enabled": 1 if self.hero_low_enabled.get() else 0}
                for key, (e_img, e_name, en_var) in self.hero_low_entries.items():
                    img_v, name_v = e_img.get().strip(), e_name.get().strip()
                    if img_v:
                        hero_low[key] = {
                            "img": img_v,
                            "name": name_v,
                            "enabled": 1 if en_var.get() else 0
                        }
                self.cfg["Hero_low"] = hero_low

                gear_mapping = {}
                for img, entry in self.gear_entries.items():
                    gear_mapping[img] = entry.get()
                self.cfg["gearname"] = gear_mapping
                
                weapon_mapping = {}
                for img, var in self.weapon_vars.items():
                    weapon_mapping[img] = "true" if var.get() else "false"
                self.cfg["weaponname"] = weapon_mapping
                
                with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json"), 'w', encoding='utf-8') as f:
                    json.dump(self.cfg, f, indent=4, ensure_ascii=False)
                
                messagebox.showinfo("สำเร็จ", "บันทึก Ranger & Gear เรียบร้อย!")
                try:
                    global load_config
                    load_config()
                    if not _direct_game_only():
                        ensure_webshare_backbone_file()
                except Exception as ex:
                    print(ex)
                self.parent.log("INFO", "✅ Ranger & Gear อัพเดทแล้ว")
                self.destroy()
            except Exception as e:
                messagebox.showerror("Error", f"บันทึกไม่สำเร็จ: {e}")


    class DeviceMonitorWidget(ctk.CTkFrame):
        def __init__(self, parent, device_id, index):
            super().__init__(parent, fg_color="#383838", corner_radius=6, height=32)
            self.device_id = device_id
            self.pack_propagate(False)
            
            chk = ctk.CTkCheckBox(self, text="", width=20, height=20, checkbox_width=16, checkbox_height=16)
            chk.pack(side="left", padx=(6, 2))
            chk.select()
            
            ctk.CTkLabel(self, text=f"#{index}", font=ctk.CTkFont(size=11, weight="bold"), text_color="#ffffff", width=25).pack(side="left", padx=(0, 4))
            ctk.CTkLabel(self, text=device_id, font=ctk.CTkFont(family="Consolas", size=10), text_color="#ccc").pack(side="left", padx=(0, 6))
            
            self.lbl_status = ctk.CTkLabel(self, text="Ready", font=ctk.CTkFont(size=10, weight="bold"), text_color="#4caf50", width=60)
            self.lbl_status.pack(side="right", padx=6)
            
            ctk.CTkButton(self, text="↺", width=22, height=20, font=ctk.CTkFont(size=11, weight="bold"), fg_color="#e53935").pack(side="right", padx=2)

        def update_state(self, status=None, **kwargs):
            if status:
                color_map = {'working': "#4caf50", 'waiting': "#ff9800", 'error': "#e53935", 'idle': "#888"}
                self.lbl_status.configure(text=status.upper(), text_color=color_map.get(status, "#888"))

    class ModernBotGUI(ctk.CTk):
        def __init__(self, devices, args):
            super().__init__()
            global GUI_INSTANCE
            GUI_INSTANCE = self
            
            self.title("loginสะสม")
            self.geometry("720x550")
            self.devices = devices
            self.args = args
            self.bot_threads = []
            self._bot_processes = {}
            self._bot_restart_attempts = {}
            self._bot_retry_at = {}
            self._bot_started_at = {}
            self.device_monitors = {}
            self.hero_stats_labels = {}
            self.hero_rows = {}
            self.hero_filter_text = ""
            self.is_started = False
            self._last_move_date = None  # กันย้ายซ้ำในวันเดียวกัน (scheduled move)

            self.setup_ui()

            # Handle window close
            self.protocol("WM_DELETE_WINDOW", self.on_closing)

            # Use after to start the stats loop without blocking the constructor
            self.after(100, self.update_realtime_stats)
            self.after(5000, self._monitor_bot_processes)
            # Scheduled file-move checker (login-success → input-id)
            self.after(5000, self.check_scheduled_move)
            
            # Ensure window is visible and raised to the front before any auto-start trigger.
            self.deiconify()
            self.lift()
            self.focus_force()
            try:
                self.attributes('-topmost', True)
                self.update_idletasks()
                self.after(50, lambda: self.attributes('-topmost', False))
            except Exception:
                pass
            print("[GUI] Launched Successfully. Waiting for manual start.")
            
            if getattr(self.args, 'no_start', False):
                print("[GUI] Monitor mode active (No internal threads).")
                self.lbl_auto_start.configure(text="[ DASHBOARD MODE ]", text_color="#ffae42")
            else:
                self.lbl_auto_start.configure(text="[ WAITING FOR START ]", text_color="#aaaaaa")
                # Auto-start is opt-in only. Default is disabled to prevent accidental launches.
                # auto_start หรือ cloud_fast_start ตัวไหนเป็น 1 ก็เริ่มเอง (เดิม cloud_fast_start: 0 ทับ auto_start: 1 จนไม่เริ่ม)
                cloud_fast_enabled = bool(int(config.get("auto_start", 0) or 0) or int(config.get("cloud_fast_start", 0) or 0))
                delay_sec = float(config.get("cloud_start_delay_sec", 2.0))
                if cloud_fast_enabled:
                    print(f"[GUI] cloud_fast_start=1 - จะเริ่มบอทอัตโนมัติใน {delay_sec:.1f} วินาที")
                    self.lbl_auto_start.configure(text=f"[ AUTO-START IN {delay_sec:.0f}s ]", text_color="#ff9800")
                    self.after(int(delay_sec * 1000), lambda: (self.lift(), self.focus_force(), self.start_bot()))
                else:
                    print("[GUI] Auto-start disabled. Press START to launch the bot.")

            # Initialize cached stats and start background thread to offload disk I/O from Main Thread
            self.qsize = 0
            self.backup_id_counts = {}
            self.folder_counts = {}       # นับไฟล์จริงในโฟลเดอร์ (รีเฟรชทุก 30 วิ)
            self.bg_stats_thread = threading.Thread(target=self._bg_stats_counter_loop, daemon=True)
            self.bg_stats_thread.start()

        def _bg_stats_counter_loop(self):
            while True:
                try:
                    # 1. Count files in queue folders (backup/ + input-id/)
                    _base = os.path.dirname(os.path.abspath(__file__))
                    qsize = 0
                    for _qf in queue_folder_names():
                        source_folder = os.path.join(_base, _qf)
                        if os.path.exists(source_folder):
                            for _root, _dirs, _files in os.walk(source_folder):
                                qsize += len([f for f in _files if f.lower().endswith(".xml")])
                    self.qsize = qsize

                    # 2. Count files in backup-id folder
                    backup_id_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backup-id")
                    counts = {}
                    if os.path.exists(backup_id_folder):
                        for f in os.listdir(backup_id_folder):
                            if os.path.isfile(os.path.join(backup_id_folder, f)) and f.lower().endswith(".xml"):
                                prefix = _normalize_hero_label(f.split("-")[0].replace(".xml", "").replace(".XML", ""))
                                if prefix:
                                    counts[prefix] = counts.get(prefix, 0) + 1
                    self.backup_id_counts = counts
                    # 3. นับไฟล์จริงในโฟลเดอร์ผลลัพธ์ (login-success / login-failed / ฯลฯ)
                    #    ของหนัก -> ทำทุก 30 วิพอ ไม่ให้ดิสก์ทำงานถี่เกิน
                    if time.time() - getattr(self, "_last_folder_scan", 0) >= 30:
                        self._last_folder_scan = time.time()
                        fc = {}
                        for name in ("login-success", "login-failed", "random-fail",
                                     "not-found", "kaiby", "7day-check"):
                            folder = os.path.join(_base, name)
                            n = 0
                            if os.path.isdir(folder):
                                for _root, _dirs, _files in os.walk(folder):
                                    n += len([f for f in _files if f.lower().endswith(".xml")])
                            fc[name] = n
                        self.folder_counts = fc
                except Exception as e:
                    print(f"[GUI BG] Stats helper error: {e}")
                time.sleep(5)  # Scan every 5 seconds

        def setup_ui(self):
            # 1. TOP TOOLBAR
            toolbar = ctk.CTkFrame(self, height=40, fg_color="#333333", corner_radius=0)
            toolbar.pack(fill="x")
            toolbar.pack_propagate(False)
            
            self.lbl_status = ctk.CTkLabel(toolbar, text=f"   ● ONLINE ({len(self.devices)})", font=ctk.CTkFont(size=12, weight="bold"), text_color="#4caf50")
            self.lbl_status.pack(side="left", padx=5)

            self.btn_start = ctk.CTkButton(toolbar, text="▶ START", font=ctk.CTkFont(size=12, weight="bold"), width=80, height=24, fg_color="#e53935", hover_color="#c62828", command=self.start_bot)
            self.btn_start.pack(side="left", padx=10)
            
            self.lbl_auto_start = ctk.CTkLabel(toolbar, text="[ WAITING FOR START ]", font=ctk.CTkFont(size=10, weight="bold"), text_color="#aaaaaa")
            self.lbl_auto_start.pack(side="left", padx=5)
            # Stats on Toolbar (right)
            counter_frame = ctk.CTkFrame(toolbar, fg_color="transparent")
            counter_frame.pack(side="right", padx=10)
            
            self.lbl_file_count = ctk.CTkLabel(counter_frame, text="📁 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#aaaaaa")
            self.lbl_file_count.pack(side="left", padx=8)

            self.lbl_succ_count = ctk.CTkLabel(counter_frame, text="✅ 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#4caf50")
            self.lbl_succ_count.pack(side="left", padx=8)
            
            self.lbl_fail_count = ctk.CTkLabel(counter_frame, text="❌ 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff5555")
            self.lbl_fail_count.pack(side="left", padx=8)

            self.lbl_random_fail = ctk.CTkLabel(counter_frame, text="🎲 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ffa500")
            self.lbl_random_fail.pack(side="left", padx=8)
            
            self.lbl_avg_time = ctk.CTkLabel(toolbar, text="Avg: -", font=ctk.CTkFont(size=12, weight="bold"), text_color="#2196f3")
            self.lbl_avg_time.pack(side="right", padx=15)

            from datetime import datetime
            start_time_str = datetime.now().strftime("%H:%M:%S")
            self.lbl_start_time = ctk.CTkLabel(toolbar, text=f"Started: {start_time_str}", font=ctk.CTkFont(size=12, weight="bold"), text_color="#aaaaaa")
            self.lbl_start_time.pack(side="right", padx=15)
            
            # 2. MAIN CONTENT
            main_frame = ctk.CTkFrame(self, fg_color="transparent")
            main_frame.pack(fill="both", expand=True, padx=6, pady=4)
            main_frame.grid_columnconfigure(0, weight=3)
            main_frame.grid_columnconfigure(1, weight=2)
            main_frame.grid_rowconfigure(0, weight=1)
            
            # Left: Devices
            left_frame = ctk.CTkFrame(main_frame, fg_color="#2b2b2b", corner_radius=8)
            left_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 3))
            
            dev_header = ctk.CTkFrame(left_frame, fg_color="#383838", corner_radius=0, height=28)
            dev_header.pack(fill="x")
            ctk.CTkLabel(dev_header, text="   DEVICES", font=ctk.CTkFont(size=11, weight="bold"), text_color="#cccccc", anchor="w").pack(side="left")
            self.lbl_proxy_stats = ctk.CTkLabel(
                dev_header,
                text=self._get_proxy_status_display()[0],
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=self._get_proxy_status_display()[1],
                anchor="e",
            )
            self.lbl_proxy_stats.pack(side="right", padx=10)
            
            self.dev_scroll = ctk.CTkScrollableFrame(left_frame, fg_color="transparent")
            self.dev_scroll.pack(fill="both", expand=True, padx=3, pady=3)
            for i, dev in enumerate(self.devices):
                m = DeviceMonitorWidget(self.dev_scroll, dev, i+1)
                m.pack(fill="x", pady=1)
                self.device_monitors[dev] = m
            
            # Right: Heroes
            right_frame = ctk.CTkFrame(main_frame, fg_color="#2b2b2b", corner_radius=8)
            right_frame.grid(row=0, column=1, sticky="nsew", padx=(3, 0))
            
            hero_header = ctk.CTkFrame(right_frame, fg_color="#383838", corner_radius=0, height=56)
            hero_header.pack(fill="x")
            hero_header.pack_propagate(False)
            
            title_row = ctk.CTkFrame(hero_header, fg_color="transparent", height=28)
            title_row.pack(fill="x")
            ctk.CTkLabel(title_row, text="   🏆 HEROES FOUND", font=ctk.CTkFont(size=11, weight="bold"), text_color="#f2c94c", anchor="w").pack(side="left")
            self.lbl_filter_count = ctk.CTkLabel(title_row, text="Filtered: 0", font=ctk.CTkFont(size=10), text_color="#aaaaaa")
            self.lbl_filter_count.pack(side="right", padx=10)
            
            # Filter Entry
            filter_frame = ctk.CTkFrame(hero_header, fg_color="transparent", height=24)
            filter_frame.pack(fill="x", padx=5, pady=2)
            self.ent_filter = ctk.CTkEntry(filter_frame, placeholder_text="🔍 Search heroes or gear (e.g. lapel)...", font=ctk.CTkFont(size=11), height=22, fg_color="#1e1e1e", border_width=1)
            self.ent_filter.pack(fill="x", expand=True)
            self.ent_filter.bind("<KeyRelease>", lambda e: self.on_filter_changed())
            
            self.hero_scroll = ctk.CTkScrollableFrame(right_frame, fg_color="transparent")
            self.hero_scroll.pack(fill="both", expand=True, padx=3, pady=3)
            
            # 3. LOG AREA
            log_frame = ctk.CTkFrame(self, fg_color="#1e1e1e", corner_radius=6, height=80)
            log_frame.pack(fill="x", padx=6, pady=(0, 4))
            log_frame.pack_propagate(False)
            
            self.log_text = ctk.CTkTextbox(log_frame, font=ctk.CTkFont(family="Consolas", size=10), text_color="#8b949e", fg_color="#1e1e1e")
            self.log_text.pack(fill="both", expand=True, padx=2, pady=2)
            self.log_text.configure(state="disabled")
            
            # 4. BOTTOM BAR
            bottom_bar = ctk.CTkFrame(self, height=32, fg_color="#333333", corner_radius=0)
            bottom_bar.pack(fill="x")
            
            base_path = os.path.dirname(os.path.abspath(__file__))
            backup_folder = os.path.join(base_path, queue_folder_names()[0])   # ปุ่ม Backup เปิดโฟลเดอร์คิว
            heroes_folder = os.path.join(base_path, "backup-id")
            
            ctk.CTkButton(bottom_bar, text="🔌 Connect Missing", width=85, height=22, font=ctk.CTkFont(size=10), fg_color="#4caf50", command=self.connect_missing_devices).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="⚙ Config", width=70, height=22, font=ctk.CTkFont(size=10), fg_color="#555555", command=self.open_config).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="📡 Apply All", width=80, height=22, font=ctk.CTkFont(size=10), fg_color="#3b8ed0", hover_color="#2f72a8", command=self.apply_display_to_all_devices_gui).pack(side="left", padx=3, pady=4)
            # HeroConfigWindow เคยไม่มีปุ่มเปิดเลย - ตั้งชื่อ Ranger/Gear/Weapon และ Hero_low อยู่ในนี้
            ctk.CTkButton(bottom_bar, text="🏷 ตั้งชื่อ Ranger", width=100, height=22, font=ctk.CTkFont(size=10), fg_color="#7a5cc4", hover_color="#63499f", command=self.open_heroes).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="📁 Backup", width=70, height=22, font=ctk.CTkFont(size=10), fg_color="#555555", command=lambda: subprocess.Popen(f'explorer "{backup_folder}"')).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="🦸 Heroes", width=70, height=22, font=ctk.CTkFont(size=10), fg_color="#555555", command=lambda: subprocess.Popen(f'explorer "{heroes_folder}"')).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="📤 ย้าย Success", width=85, height=22, font=ctk.CTkFont(size=10), fg_color="#3b8ed0", command=self.move_success_now).pack(side="left", padx=3, pady=4)
            ctk.CTkLabel(bottom_bar, text=f"v{BOT_VERSION}", font=ctk.CTkFont(size=10), text_color="#888888").pack(side="right", padx=8)

        def connect_missing_devices(self):
            """Scan for missing adb connections and start them dynamically without dropping active ADB sessions."""
            self.log("INFO", "Scanning for missing emulators...")
            connect_known_ports(restart_server=False)

            current_devices = get_connected_devices()
            emulator_devices = [d for d in current_devices if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
            known_ports = {p for p in (_device_adb_port(d) for d in self.devices) if p is not None}

            new_count = 0
            for dev in emulator_devices:
                dev_port = _device_adb_port(dev)
                if dev in self.devices or (dev_port is not None and dev_port in known_ports):
                    continue
                new_count += 1
                self.devices.append(dev)
                if dev_port is not None:
                    known_ports.add(dev_port)
                # Add to UI
                m = DeviceMonitorWidget(self.dev_scroll, dev, len(self.devices))
                m.pack(fill="x", pady=1)
                self.device_monitors[dev] = m

                # Start bot process (แยก process เหมือน CLI mode)
                if getattr(self, 'is_started', False) and not getattr(self.args, 'no_start', False):
                    self._start_single_bot(dev)
                self.log("SUCCESS", f"Connected new device: {dev}")

            if new_count > 0:
                self.lbl_status.configure(text=f"   ● ONLINE ({len(self.devices)})")
            else:
                self.log("INFO", "No new devices found.")

        def apply_display_to_all_devices_gui(self):
            """Push the current resolution/FPS/renderer profile to every connected MuMu device."""
            try:
                self.log("INFO", "Applying display profile to all connected devices...")
                result = apply_display_to_all_devices(self.devices)
                changed = len(set(result.get("changed", []))) if result.get("changed") else 0
                restarted = len(set(result.get("restarted", []))) if result.get("restarted") else 0
                errors = result.get("errors", [])
                if changed or restarted:
                    self.log("SUCCESS", f"Apply all devices: updated {changed} device(s), restarted {restarted} device(s)")
                else:
                    self.log("INFO", "Apply all devices: already aligned with configured profile")
                if errors:
                    self.log("WARN", "; ".join(errors[:3]))
            except Exception as e:
                self.log("ERROR", f"Apply all devices failed: {e}")

        def log(self, level, message): 
            ts = datetime.now().strftime("%H:%M:%S")
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{ts}] {message}\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        def _start_single_bot(self, device_id):
            import multiprocessing
            current = self._bot_processes.get(device_id)
            if current is not None and current.is_alive():
                return
            args_dict = vars(self.args) if hasattr(self.args, '__dict__') else {}
            p = multiprocessing.Process(
                target=run_bot_process,
                args=(device_id, args_dict, getattr(self, "_ready_q", None)),
                name=f"Bot-{device_id}"
            )
            p.daemon = True
            p.start()
            self.bot_threads.append(p)
            self._bot_processes[device_id] = p
            self._bot_started_at[device_id] = time.time()
            self._bot_retry_at.pop(device_id, None)
            self.log("INFO", f"🚀 Started bot process on {device_id} (PID: {p.pid})")

        def _monitor_bot_processes(self):
            now = time.time()
            try:
                for device_id, process in list(self._bot_processes.items()):
                    if process.is_alive():
                        if now - self._bot_started_at.get(device_id, now) >= 300:
                            self._bot_restart_attempts.pop(device_id, None)
                        continue

                    exit_code = process.exitcode
                    self._bot_processes.pop(device_id, None)
                    self._bot_started_at.pop(device_id, None)
                    if process in self.bot_threads:
                        self.bot_threads.remove(process)
                    process.close()
                    if exit_code == 0:
                        self.log("WARN", f"{device_id} bot process stopped normally; automatic restart skipped")
                        continue

                    if device_id not in self._bot_retry_at:
                        attempt = self._bot_restart_attempts.get(device_id, 0) + 1
                        self._bot_restart_attempts[device_id] = attempt
                        delay = min(60, 5 * (2 ** min(attempt - 1, 4)))
                        self._bot_retry_at[device_id] = now + delay
                        self.log("ERROR", f"{device_id} bot process exited ({exit_code}); retrying in {delay}s")

                for device_id, retry_at in list(self._bot_retry_at.items()):
                    if now >= retry_at:
                        self.log("INFO", f"Restarting bot process on {device_id}")
                        self._start_single_bot(device_id)
            except Exception as e:
                self.log("ERROR", f"Bot process monitor error: {e}")
            finally:
                self.after(5000, self._monitor_bot_processes)

        def _ramp_tick(self):
            """ปล่อยบอทตัวถัดไปทันทีที่ตัวก่อนหน้าพร้อม - ไม่นอนรอเวลาเปล่า ๆ

            เดิมจองเวลาไว้ล่วงหน้าตายตัว (i // batch * delay) เครื่องที่พร้อมเร็ว
            ก็ต้องรอจนครบเวลาอยู่ดี ตอนนี้ delay เหลือเป็นแค่เพดานกันค้าง
            """
            # 1) เก็บสัญญาณ "พร้อมแล้ว" ที่บอทส่งกลับมา
            while True:
                try:
                    dev = self._ready_q.get_nowait()
                except Exception:
                    break
                if self._starting.pop(dev, None) is not None:
                    self.log("SUCCESS", f"✓ {dev} พร้อม (เหลือรอคิว {len(self._pending)})")
            # 2) ตัวที่เงียบเกินเพดาน ไม่รอแล้ว (emulator ค้าง/ยังบูตไม่เสร็จ)
            now = time.time()
            for dev, t0 in list(self._starting.items()):
                if now - t0 > self._start_timeout:
                    self._starting.pop(dev, None)
                    self.log("WARN", f"{dev} ไม่ตอบใน {self._start_timeout:.0f}s - ปล่อยตัวถัดไปเลย")
            # 3) มีสล็อตว่างเท่าไหร่ ปล่อยเท่านั้น - แต่ห้ามปล่อยติดกันเร็วกว่า _gap วิ
            #    (เน็ตดึงกันตอนหลายจอโหลดเกมพร้อมกัน = ค้าง/หลุดตั้งแต่หน้าโหลด)
            while self._pending and len(self._starting) < self._slots:
                wait = self._gap - (time.time() - self._last_launch)
                if wait > 0:
                    break                      # ยังไม่ถึงเวลา - รอ tick ถัดไป (เช็คทุก 200ms)
                dev = self._pending.pop(0)
                self._starting[dev] = time.time()
                self._last_launch = time.time()
                self._start_single_bot(dev)
            if self._pending or self._starting:
                self.after(200, self._ramp_tick)
            else:
                self.log("SUCCESS", f"ปล่อยบอทครบ {len(self.devices)} เครื่องแล้ว "
                                    f"(ใช้เวลา {time.time() - self._ramp_started:.0f}s)")


        def start_bot(self):
            if getattr(self, 'is_started', False):
                self.log("WARN", "Bot is already running.")
                return
            self.is_started = True
            if hasattr(self, 'btn_start'):
                self.btn_start.configure(state="disabled", fg_color="#555555", text="⏳ RUNNING")
            self.lbl_auto_start.configure(text="[ BOT IS RUNNING ]", text_color="#4caf50")
            
            # กด START = ปล่อย "ทีละจอ" ไม่ปล่อยพร้อมกัน - เน็ตจะได้ไม่ดึงกันตอนโหลดเกม
            # ตัวถัดไปออกเมื่อ "ตัวก่อนหน้าพร้อม (หรือเกินเพดาน)" และ "ห่างจากตัวก่อน
            # อย่างน้อย thread_delay วิ" แล้วแต่อย่างไหนช้ากว่า
            import multiprocessing
            self._ready_q = multiprocessing.Queue()
            self._pending = list(self.devices)
            self._starting = {}
            self._slots = max(1, int(config.get("start_slots", 1)))      # 1 = ทีละจอ
            self._gap = float(config.get("thread_delay", 5))             # เว้นระยะระหว่างจอ
            self._last_launch = 0.0
            self._start_timeout = float(config.get("start_timeout", float(config.get("thread_delay", 5)) * 4))
            self._ramp_started = time.time()
            self.log("INFO", f"Starting {len(self._pending)} Bot Processes: ปล่อยทีละ {self._slots} จอ "
                             f"เว้น {self._gap:.0f}s ต่อจอ (เพดานรอต่อจอ {self._start_timeout:.0f}s)")
            self._ramp_tick()

        def on_closing(self):
            if messagebox.askokcancel("Quit", "คุณต้องการหยุดบอทและปิดโปรแกรมใช่หรือไม่?\n(จะทำการ Kill ADB และ Python ทั้งหมด)"):
                print("[GUI] Shutting down... Killing background processes.")
                try:
                    if _ACTIVE_WEBSHARE_MANAGER is not None:
                        _ACTIVE_WEBSHARE_MANAGER.stop()
                except Exception:
                    pass
                try:
                    # Kill ADB and Proxy Bridge processes on Windows
                    if os.name == 'nt':
                        subprocess.run("taskkill /F /IM ws_proxy_bridge.exe /T", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        subprocess.run("taskkill /F /IM ws_proxy_bridge_v3.exe /T", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        subprocess.run("taskkill /F /IM adb.exe /T", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        # We don't kill python.exe here because it would kill THIS process too early.
                        # We use os._exit(0) at the end.
                except:
                    pass
                self.destroy()
                os._exit(0)

        def _get_proxy_status_display(self):
            try:
                if _direct_game_only():
                    return "● Direct (ไม่ใช้ Proxy/VPN)", "#81c784"
                if _webshare_mode():
                    mgr = _ACTIVE_WEBSHARE_MANAGER
                    if mgr is not None and hasattr(mgr, "get_proxy_stats"):
                        st = mgr.get_proxy_stats()
                        bad_txt = f" | พัก {st['bad']}" if st.get("bad", 0) > 0 else ""
                        color = "#4fc3f7" if st.get("spare", 0) > 0 else "#ffb74d"
                        return f"● Proxy: ใช้ {st['used']} | สำรอง {st['spare']}/{st['total']}{bad_txt}", color
                    return "● Proxy: กำลังเตรียม...", "#aaaaaa"
                if os.environ.get("LGR_NET_MODE", "").strip() == "3":
                    return "● WireGuard Mode", "#81c784"
                return "● ExpressVPN Mode", "#81c784"
            except Exception:
                return "● Net: Ready", "#aaaaaa"

        def update_realtime_stats(self):
            try:
                # Load shared stats from other processes
                ui_stats.load_shared()
                
                with ui_stats.lock:
                    # Get cached file count from background thread
                    qsize = getattr(self, "qsize", 0)
                    
                    # ตัวเลขบนแถบบน = จำนวนไฟล์จริงในโฟลเดอร์ (อัปเดตทุก 30 วิจาก bg thread)
                    # ถ้ายังไม่ได้สแกนรอบแรก ค่อยใช้ตัวนับในหน่วยความจำไปก่อน
                    folder_counts = getattr(self, "folder_counts", {})
                    succ_count = folder_counts.get("login-success", ui_stats.success_count)
                    fail_count = folder_counts.get("login-failed", ui_stats.fail_count)
                    rand_count = folder_counts.get("random-fail", ui_stats.random_fail_count)

                    self.lbl_file_count.configure(text=f"📁 {qsize}")
                    self.lbl_succ_count.configure(text=f"✅ {succ_count}")
                    self.lbl_fail_count.configure(text=f"❌ {fail_count}")
                    self.lbl_random_fail.configure(text=f"🎲 {rand_count}")
                    
                    for dev, stat in ui_stats.device_statuses.items():
                        if dev in self.device_monitors:
                            self.device_monitors[dev].update_state(status=stat.get('status'))
                    
                    hero_raw_data = ui_stats.get_hero_combo_stats()
                    hero_data = {}
                    for _hk, _hv in hero_raw_data.items():
                        _nhk = _normalize_hero_label(_hk) or _hk
                        hero_data[_nhk] = max(hero_data.get(_nhk, 0), _hv)
                    
                    # Use cached backup-id file counts from background thread
                    backup_id_counts = getattr(self, "backup_id_counts", {})
                    for prefix, count in backup_id_counts.items():
                        _np = _normalize_hero_label(prefix) or prefix
                        hero_data[_np] = count
                    
                    # Handle Login Failures (fixid x 8) - ใช้จำนวนไฟล์จริงใน login-failed/
                    login_fail_count = fail_count
                    if login_fail_count > 0:
                        hero_data["❌ เข้าไม่ได้ (Login Failed)"] = login_fail_count
                    
                    # Handle Gacha Failures (swap_shop/gachaout)
                    random_fail_count = rand_count
                    # Also collect raw "สุ่มไม่ได้" from hero_found_list
                    raw_random_fail = hero_data.pop("สุ่มไม่ได้", 0)
                    total_gacha_fail = max(random_fail_count, raw_random_fail)
                    if total_gacha_fail > 0:
                        hero_data["❌ สุ่มไม่ได้"] = total_gacha_fail
                    
                    # 2. Handle "Success but No Hero/Gear Found"
                    # Merge various 'Success' or 'Not Found' keys into one positive label
                    not_found_count = (hero_data.pop("ไม่เจอ", 0) + 
                                       hero_data.pop("Not Found", 0) + 
                                       hero_data.pop("Success", 0))
                    
                    # ถ้าสแกนโฟลเดอร์แล้ว ใช้จำนวนไฟล์จริงใน login-success/ เป็นตัวเลขหลัก
                    if "login-success" in folder_counts:
                        not_found_count = folder_counts["login-success"]
                    if not_found_count > 0:
                        # Hide "Success" label if swap_shop is enabled as per user request
                        if not config.get("swap_shop", 0):
                            hero_data["✅ สำเร็จ (Success)"] = not_found_count
                    
                    for hero, count in hero_data.items():
                        if hero not in self.hero_stats_labels:
                            # Color coding: Red for failures, Green for others
                            # Only Login Failed, Cannot Gacha, and Kaiby are real errors
                            is_error_row = "Login Failed" in hero or "สุ่มไม่ได้" in hero or "ไก่บี้" in hero
                            self.add_hero_row(hero, is_error_row)
                        
                        self.hero_stats_labels[hero].configure(text=str(count))
                    
                    # Explicitly hide rows based on conditions
                    to_hide = ["ไม่เจอ", "❌ ไม่เจอ"]
                    if config.get("swap_shop", 0): to_hide.append("✅ สำเร็จ (Success)")
                    for old_key in to_hide:
                        if old_key in self.hero_rows:
                            self.hero_rows[old_key].pack_forget()
                    
                    # Update Filter
                    self.filter_heroes()
                    
                    # Update Proxy / Net Mode counter on DEVICES header
                    if hasattr(self, "lbl_proxy_stats"):
                        try:
                            _ptxt, _pcol = self._get_proxy_status_display()
                            self.lbl_proxy_stats.configure(text=_ptxt, text_color=_pcol)
                        except Exception:
                            pass

                    # Update Avg Time
                    if ui_stats.login_time_count > 0:
                        avg_sec = ui_stats.total_login_time / ui_stats.login_time_count
                        if avg_sec >= 60:
                            self.lbl_avg_time.configure(text=f"Avg: {avg_sec/60:.1f}m")
                        else:
                            self.lbl_avg_time.configure(text=f"Avg: {avg_sec:.0f}s")
            except Exception as e:
                print(f"[GUI] Update error: {e}")
            
            self.after(2000, self.update_realtime_stats)

        def on_filter_changed(self):
            self.hero_filter_text = self.ent_filter.get().lower()
            self.filter_heroes()

        def filter_heroes(self):
            total_filtered = 0
            for hero, row in self.hero_rows.items():
                if not self.hero_filter_text or self.hero_filter_text in hero.lower():
                    row.pack(fill="x", pady=1)
                    # Get count from label text
                    try:
                        count = int(self.hero_stats_labels[hero].cget("text"))
                        total_filtered += count
                    except: pass
                else:
                    row.pack_forget()
            
            if hasattr(self, 'lbl_filter_count'):
                self.lbl_filter_count.configure(text=f"Filtered: {total_filtered}")


        def add_hero_row(self, hero_name, is_not_found):
            bg = "#3d2020" if is_not_found else "#2a3a2a"
            txt_color = "#e53935" if is_not_found else "#4caf50"
            row = ctk.CTkFrame(self.hero_scroll, fg_color=bg, corner_radius=6, height=26)
            row.pack(fill="x", pady=1)
            row.pack_propagate(False)
            ctk.CTkLabel(row, text=f"  {hero_name}", font=ctk.CTkFont(size=11, weight="bold"), text_color="white", anchor="w").pack(side="left", fill="x", expand=True)
            lbl_count = ctk.CTkLabel(row, text="0", font=ctk.CTkFont(size=12, weight="bold"), text_color=txt_color)
            lbl_count.pack(side="right", padx=8)
            self.hero_stats_labels[hero_name] = lbl_count
            self.hero_rows[hero_name] = row

        def open_config(self): MainConfigWindow(self)
        def open_heroes(self): HeroConfigWindow(self)

        def move_success_now(self):
            """ปุ่มย้ายไฟล์เดี๋ยวนี้ (login-success → input-id)"""
            try:
                load_config()
                move_cfg = config.get("move_success", {})
                src = move_cfg.get("source", "login-success")
                dst = move_cfg.get("dest", "input-id")
                moved, msg = move_success_to_input(src, dst)
                self.log("INFO", f"📤 {msg}")
            except Exception as e:
                self.log("ERROR", f"ย้ายไฟล์ไม่สำเร็จ: {e}")

        def check_scheduled_move(self):
            """เช็คทุก 30 วิ ถ้าถึงเวลาที่ตั้งไว้และเปิดใช้งาน -> ย้ายไฟล์ (วันละครั้ง)"""
            try:
                load_config()
                move_cfg = config.get("move_success", {})
                if move_cfg.get("enabled", 0) == 1:
                    target_time = str(move_cfg.get("time", "09:00")).strip()
                    now = datetime.now()
                    current_hm = now.strftime("%H:%M")
                    today = now.strftime("%Y-%m-%d")
                    if current_hm == target_time and self._last_move_date != today:
                        self._last_move_date = today
                        src = move_cfg.get("source", "login-success")
                        dst = move_cfg.get("dest", "input-id")
                        moved, msg = move_success_to_input(src, dst)
                        self.log("INFO", f"📤 [ตั้งเวลา {target_time}] {msg}")
            except Exception as e:
                print(f"[MOVE] scheduler error: {e}")
            self.after(30000, self.check_scheduled_move)

# =============================================================
# Global Config
# =============================================================
# Default config (will be overridden by config files)
config = {
    "first_loop": True,
    "thread_delay": 1,
    "find_ranger": 0,
    "find_gear": 0,
    "find_all": 1,
    "custommode": 0,
    "custom": {"characters": []},
    "characters": [],
    "ranger_images": {},
    "gearname": {},
    "weaponname": {},
    "ocr_region": {"x": 463, "y": 153, "w": 397, "h": 321},
    # Speed options (see touch_helper.py)
    "minitouch": 0,          # 1 = tap via minitouch socket instead of `adb shell input tap`
    "pos_cache": 1,          # 1 = remember where each button was found, re-check only that spot
    "pos_cache_margin": 12,  # px of slack around the remembered spot
    "scan_interval": 0.35,   # sec between full popup/error sweeps (0 = every frame, old behaviour)
    "loop_delay": 0.25,       # lower than the previous safe defaults to keep the bot responsive
    "auto_start": 1,
    "cloud_fast_start": 1,
    "cloud_start_delay_sec": 2.0,
    "auth_queue": 0,
    "auth_slots": 2,
    "auth_max_hold": 15,
    "auth_backoff_min": 2,
    "auth_backoff_max": 8,
    "device_identity_check": 1,
    "device_identity_block_on_duplicate": 1
}

adb_path = "adb"

# EasyOCR reader - loaded once globally
_ocr_reader = None
_ocr_lock = threading.Lock()  # Thread-safe OCR init

# Guards the one-time minitouch startup (shared by every bot thread).
_minitouch_init_lock = threading.Lock()

def get_ocr_reader():
    """Get or create EasyOCR reader (singleton, thread-safe)"""
    global _ocr_reader
    if _ocr_reader is None:
        with _ocr_lock:
            if _ocr_reader is None:
                import easyocr
                print("[INFO] Loading EasyOCR model (first time only)...")
                _ocr_reader = easyocr.Reader(['en'], gpu=False)
                print("[OK] EasyOCR model loaded!")
    return _ocr_reader

_ocr_run_lock = threading.Lock()  # Serialize readtext กัน CPU ตันตอนรันหลายเครื่องพร้อมกัน


# จำกัดจำนวนจอที่ส่งไฟล์เข้าเครื่องพร้อมกัน - หลายจอยิงพร้อมกันคือต้นเหตุ "ไฟล์เข้าไม่ได้"
_inject_sem = None
_inject_sem_lock = threading.Lock()

# =============================================================
# Device fingerprint checks for cloned MuMu images
# =============================================================
_DEVICE_FINGERPRINT_LOCK = threading.Lock()
_DEVICE_FINGERPRINTS = {}


def _fp_value(value):
    if value is None:
        return ""
    value = str(value).strip().strip('"\'')
    return value.lower()


def _device_identity_snapshot(adb_cmd, device_id):
    """ดึง Android ID / serial / MAC จากเครื่องจริงแบบเร็ว < 10s เพื่อจับ MuMu clone"""
    vals = {
        "android_id": "",
        "serialno": "",
        "boot_serialno": "",
        "product_serial": "",
        "wifi_mac": "",
        "eth_mac": "",
    }
    checks = [
        (["settings", "get", "secure", "android_id"], "android_id"),
        (["getprop", "ro.serialno"], "serialno"),
        (["getprop", "ro.boot.serialno"], "boot_serialno"),
        (["getprop", "ro.product.serial"], "product_serial"),
        (["cat", "/sys/class/net/wlan0/address"], "wifi_mac"),
        (["cat", "/sys/class/net/eth0/address"], "eth_mac"),
    ]
    # วลี error ของ adb เอง (ไม่ได้ขึ้นต้น "error:" ทุกครั้ง เช่น "adb.exe: device '...' not found")
    # -> เครื่องตาย/ต่อไม่ติด: อย่าเก็บข้อความ error เป็นค่า fingerprint และเลิกเช็คที่เหลือทันที
    adb_err = ("error:", "device offline", "not found", "no devices",
               "cannot connect", "device unauthorized", "closed",
               # shell error ของคำสั่งในเครื่อง (เช่น cat eth0 ที่อีมูไม่มี) — กันค่า error
               # เหมือนกันข้ามเครื่องจน dedupe จับผิดว่าเป็น alias เดียวกันแล้วตัดจอทิ้ง
               "no such file", "permission denied", "not a directory")

    def _is_adb_err(s):
        s = s.lower()
        return any(p in s for p in adb_err)

    for cmd, key in checks:
        try:
            proc = subprocess.run([adb_cmd, "-s", device_id, "shell", *cmd],
                                  capture_output=True, text=True, timeout=8)
            raw = (proc.stdout or "") + (proc.stderr or "")
            # alias ค้าง (เช่น MuMu โผล่ 2 พอร์ต) ผ่าน filter "device" แต่ shell ตอบ transport error
            # -> break กัน 6×8s=48s ซ้อนกันจนดูเหมือนแฮงก์ + ไม่ให้ error ปนเข้า fingerprint
            if _is_adb_err(raw):
                break
            out = _fp_value(raw)
            if out and out != "null" and not _is_adb_err(out):
                vals[key] = out
        except subprocess.TimeoutExpired:
            break   # เครื่องตาย/ไม่ตอบ -> หยุดเลย ไม่ต้องรอ timeout อีก 5 คำสั่ง
        except Exception:
            pass
    return vals


def _device_identity_signature(snapshot):
    non_empty = []
    for key in ("android_id", "serialno", "boot_serialno", "product_serial", "wifi_mac", "eth_mac"):
        value = _fp_value(snapshot.get(key))
        if value:
            non_empty.append(f"{key}={value}")
    return "|".join(non_empty)


def _device_identity_map(sig):
    mapping = {}
    for part in (sig or "").split("|"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key:
            mapping[key] = value
    return mapping


def _device_identity_duplicate_check(adb_cmd, device_id):
    """คืน tuple (is_duplicate, reason, self_fingerprint) ถ้าเจอ device clone หรือ shared identity"""
    fp = _device_identity_snapshot(adb_cmd, device_id)
    sig = _device_identity_signature(fp)
    with _DEVICE_FINGERPRINT_LOCK:
        current = _DEVICE_FINGERPRINTS.get(device_id)
        if current is None or current.get("fp") != sig:
            _DEVICE_FINGERPRINTS[device_id] = {"fp": sig, "ts": time.time()}
        seen = {k: v for k, v in _DEVICE_FINGERPRINTS.items() if k != device_id and v.get("fp")}
    if not sig:
        return False, "empty-fingerprint", sig
    duplicates = []
    for other_id, other in seen.items():
        other_sig = other.get("fp") or ""
        if not other_sig:
            continue
        other_map = _device_identity_map(other_sig)
        # exact same signature = definitely cloned
        if other_sig == sig:
            duplicates.append(other_id)
            continue
        for key in ("android_id", "serialno", "boot_serialno", "product_serial", "wifi_mac", "eth_mac"):
            v1 = _fp_value(fp.get(key))
            v2 = _fp_value(other_map.get(key, ""))
            if v1 and v1 == v2:
                duplicates.append(other_id)
                break
    if duplicates:
        reason = ", ".join(sorted(set(duplicates)))
        return True, reason, sig
    return False, "ok", sig


@contextlib.contextmanager
def _inject_gate():
    """คิวส่งไฟล์: ให้ส่งพร้อมกันได้ไม่เกิน config "inject_max_concurrent" (0 = ไม่จำกัด)"""
    global _inject_sem
    n = int(config.get("inject_max_concurrent", 2) or 0)
    if n <= 0:
        yield
        return
    with _inject_sem_lock:
        if _inject_sem is None or getattr(_inject_sem, "_lgr_n", None) != n:
            _inject_sem = threading.BoundedSemaphore(n)
            _inject_sem._lgr_n = n
        sem = _inject_sem
    sem.acquire()
    try:
        yield
    finally:
        try: sem.release()
        except ValueError: pass

# =============================================================
# คิว auth ข้ามโปรเซส - ให้ "จังหวะยืนยันตัวตน" (refresh/check) เกิดทีละไม่กี่จอ
#
# ทำไมต้องมี: จอเดียวล็อกอินผ่าน 100% เสมอ แต่เปิดพร้อมกันหลายจอแล้วบางจอ
# วน fixid/refresh ไม่จบ = เซิร์ฟเวอร์ไม่รับ session ไม่ใช่ไฟล์ไม่เข้า
# (ไฟล์ผ่าน md5 แล้ว และเกมอ่านได้ถึงได้เด้งหน้าขอ auth ใหม่)
# ตัวคิวนี้กันเฉพาะ "ช่วงกด refresh" ซึ่งกินเวลาไม่กี่วินาทีต่อจอ
# งานอื่น (โหลดเกม กล่อง สุ่ม) ยังวิ่งพร้อมกันทุกจอเหมือนเดิม
#
# ใช้ไฟล์ล็อกใน temp เพราะแต่ละจอเป็นคนละ process (multiprocessing)
# =============================================================
_AUTH_DIR = os.path.join(tempfile.gettempdir(), "ranger-locks")


def _auth_cfg():
    """(เปิดใช้ไหม, จำนวนสล็อต, วินาทีที่ถือคิวได้ก่อนโดนยึด, backoff min/max)"""
    enabled = False if _webshare_mode() else bool(config.get("auth_queue", 0))
    slots = max(1, min(3, int(config.get("auth_slots", 1) or 1)))
    hold = float(config.get("auth_max_hold", 45))
    backoff_min = max(0.0, float(config.get("auth_backoff_min", 30)))
    backoff_max = max(backoff_min, float(config.get("auth_backoff_max", 60)))
    return (enabled, slots, hold, backoff_min, backoff_max)


def _auth_slot_path(i):
    return os.path.join(_AUTH_DIR, f"_auth_slot{i}.lock")


def _auth_cleanup_stale():
    """ล้าง lock auth ที่ค้างเกิน auth_max_hold อัตโนมัติ เพื่อไม่ให้จอ fail ติดคิว"""
    try:
        os.makedirs(_AUTH_DIR, exist_ok=True)
    except OSError:
        return
    _, _, hold, *_ = _auth_cfg()
    stale_after = max(10.0, float(hold))
    try:
        for entry in os.scandir(_AUTH_DIR):
            if not entry.name.startswith("_auth_slot") or not entry.name.endswith(".lock"):
                continue
            try:
                if time.time() - entry.stat().st_mtime > stale_after:
                    os.remove(entry.path)
            except OSError:
                pass
    except OSError:
        pass


def _auth_backoff_delay(blocked_retries=0):
    """คำนวณ cooldown หลังโดนบล็อก auth queue; เพิ่มแบบค่อย ๆ จนถึง auth_backoff_max"""
    on, slots, hold, backoff_min, backoff_max = _auth_cfg()
    if not on or (backoff_min <= 0 and backoff_max <= 0):
        return 0.0
    retry = max(0, int(blocked_retries))
    if retry <= 0:
        return backoff_min
    if backoff_max <= backoff_min:
        return backoff_min
    delay = backoff_min * (2 ** max(0, retry - 1))
    return min(backoff_max, delay)


def _auth_acquire(device_id):
    """ขอคิว auth แบบไม่รอ - คืนหมายเลขสล็อตที่ได้ หรือ None ถ้าเต็ม

    สล็อตที่ถูกถือนานเกิน auth_max_hold (จอค้าง/โปรเซสตาย) จะถูกยึดมาใช้ต่อ
    """
    _auth_cleanup_stale()
    on, slots, hold, *_ = _auth_cfg()
    if not on:
        return -1                      # ปิดคิว = ผ่านตลอด (ใช้ -1 แทนสล็อตจริง)
    try:
        os.makedirs(_AUTH_DIR, exist_ok=True)
    except OSError:
        pass
    for i in range(slots):
        path = _auth_slot_path(i)
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(device_id).encode())
            os.close(fd)
            return i
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > hold:
                    os.remove(path)     # คนถือหายไป - ยึดมา
                    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(fd, str(device_id).encode())
                    os.close(fd)
                    return i
            except OSError:
                pass
        except OSError:
            pass
    return None


def _auth_touch(i):
    """ยังทำงานอยู่ - เลื่อนเวลาออกไปกันโดนยึดคิวกลางคัน"""
    if i is None or i < 0:
        return
    try:
        os.utime(_auth_slot_path(i), None)
    except OSError:
        pass


def _auth_release(i):
    if i is None or i < 0:
        return
    try:
        os.remove(_auth_slot_path(i))
    except OSError:
        pass

def queue_folder_names():
    """ชื่อโฟลเดอร์คิวตาม config ("queue_folders") - ใช้ร่วมกันทั้ง 3 สคริปต์
    ตั้งที่ ranger-gear_config.json ที่เดียว คุมทั้ง loginสะสม / หาตัว+เกียร์ / หาพร
    """
    folders = config.get("queue_folders") or ["backup", "input-id"]
    if isinstance(folders, str):
        folders = [folders]
    return [str(f) for f in folders]


_last_recycle_ts = 0.0


def recycle_failed_into_queue(source_dir="login-failed"):
    """คิวหมด -> ย้ายไฟล์ใน login-failed/ กลับเข้าโฟลเดอร์คิวตัวสุดท้าย (input-id) เพื่อวนใหม่

    - ปิดได้ด้วย config "recycle_failed": 0
    - กันหลาย process ย้ายพร้อมกันด้วย lock file แบบ O_EXCL
    - ไฟล์ชื่อซ้ำกับที่มีอยู่แล้วในคิว = ข้าม (ไม่ทับของเดิม)
    คืน True ถ้าย้ายได้อย่างน้อย 1 ไฟล์
    """
    global _last_recycle_ts
    if not config.get("recycle_failed", 1):
        return False
    # กันวนรัว ๆ: ไฟล์ที่ล็อกอินไม่ผ่านจริงจะเด้งกลับมา login-failed ทันที
    # ถ้าไม่หน่วงไว้จะกลายเป็นลูปย้ายไฟล์ไม่จบ
    cooldown = float(config.get("recycle_failed_cooldown", 600))
    if time.time() - _last_recycle_ts < cooldown:
        return False
    _last_recycle_ts = time.time()
    base = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(base, source_dir)
    if not os.path.isdir(src):
        return False
    qnames = queue_folder_names()
    dst = os.path.join(base, qnames[-1] if qnames else "input-id")

    lock_path = os.path.join(src, ".recycle.lock")
    try:
        if os.path.exists(lock_path) and time.time() - os.path.getmtime(lock_path) > 300:
            try: os.remove(lock_path)
            except OSError: pass
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except (FileExistsError, OSError):
        return False   # process อื่นกำลังวนอยู่

    moved = 0
    try:
        os.makedirs(dst, exist_ok=True)
        for root, _dirs, filenames in os.walk(src):
            for f in filenames:
                if not f.lower().endswith(".xml"):
                    continue
                s_path = os.path.join(root, f)
                d_path = os.path.join(dst, f)
                if os.path.exists(d_path):
                    continue
                try:
                    shutil.move(s_path, d_path)
                    moved += 1
                except Exception:
                    pass
    finally:
        try: os.remove(lock_path)
        except OSError: pass

    if moved:
        print(f"[QUEUE] คิวหมด - ดึง {moved} ไฟล์จาก {source_dir}/ กลับไปวนต่อที่ {os.path.basename(dst)}/")
    return moved > 0


_last_7day_recycle_ts = 0.0
SEVEN_DAY_PREFIX_RE = re.compile(r"^\[7=(\d+)\]\+")


def recycle_7day_into_queue(source_dir="7day-check"):
    """คิวหมด -> ดึงไฟล์ใน 7day-check/ ที่ยังรับของไม่ครบ (ไม่ใช่ [7=7]) กลับเข้าคิวเพื่อรับต่อ

    ใช้ตอนเปิด box + 7day: จบรอบแล้วไฟล์จะไปกองที่ 7day-check/ ชื่อ "[7=N]+เดิม"
    ไฟล์ที่ N < 7 = ยังรับของ 7 วันไม่ครบ เอากลับไปวนใหม่ได้เรื่อย ๆ จนครบ 7/7
    - ปิดได้ด้วย config "recycle_7day": 0 ; กันวนรัว ๆ ด้วย "recycle_7day_cooldown" (วินาที)
    - ตัดคำนำหน้า "[7=N]+" ออกก่อนย้าย ชื่อไฟล์จะได้ไม่ยาวขึ้นทุกรอบ
    คืน True ถ้าย้ายได้อย่างน้อย 1 ไฟล์
    """
    global _last_7day_recycle_ts
    if not config.get("recycle_7day", 1):
        return False
    if not config.get("7day", 0):
        return False                      # ไม่ได้เปิดโหมด 7 วัน = ไม่ต้องวนกลับ
    target = int(config.get("recycle_7day_target", 7))
    cooldown = float(config.get("recycle_7day_cooldown", 60))
    if time.time() - _last_7day_recycle_ts < cooldown:
        return False
    _last_7day_recycle_ts = time.time()

    base = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(base, source_dir)
    if not os.path.isdir(src):
        return False
    qnames = queue_folder_names()
    dst = os.path.join(base, qnames[-1] if qnames else "input-id")

    lock_path = os.path.join(src, ".recycle7day.lock")
    try:
        if os.path.exists(lock_path) and time.time() - os.path.getmtime(lock_path) > 300:
            try: os.remove(lock_path)
            except OSError: pass
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
    except (FileExistsError, OSError):
        return False   # process อื่นกำลังวนอยู่

    moved = skipped_done = 0
    try:
        os.makedirs(dst, exist_ok=True)
        for root, _dirs, filenames in os.walk(src):
            for f in filenames:
                if not f.lower().endswith(".xml"):
                    continue
                m = SEVEN_DAY_PREFIX_RE.match(f)
                if not m:
                    continue              # ไม่มี [7=N] = ไม่รู้สถานะ ปล่อยไว้
                if int(m.group(1)) >= target:
                    skipped_done += 1     # ครบ 7/7 แล้ว จบ ไม่ต้องวนอีก
                    continue
                s_path = os.path.join(root, f)
                clean = f[m.end():]        # ตัด "[7=N]+" ออก
                stem, ext = os.path.splitext(clean)
                d_path = os.path.join(dst, clean)
                seq = 2
                while os.path.exists(d_path):
                    d_path = os.path.join(dst, f"{stem}_{seq}{ext}")
                    seq += 1
                try:
                    shutil.move(s_path, d_path)
                    moved += 1
                except Exception:
                    pass
    finally:
        try: os.remove(lock_path)
        except OSError: pass

    if moved:
        print(f"[QUEUE] คิวหมด - ดึง {moved} ไฟล์ที่ยังไม่ครบ {target}/{target} จาก {source_dir}/ "
              f"กลับไปรับของต่อที่ {os.path.basename(dst)}/ (ครบแล้วข้าม {skipped_done} ไฟล์)")
    return moved > 0


def load_config():
    global config
    
    # 1. Load main config from ranger-gear_config.json
    #    ไฟล์นี้ใช้เป็น "ข้อมูลพื้นฐาน" เท่านั้น (ชื่อเกียร์/ตัวละคร/ocr_region/ranger_images)
    #    สวิตช์โหมด find_ranger/find_gear/find_all เป็นของบอท ranger-gear.py (สคริปต์แยก)
    #    login.py ต้องกำหนดโหมด "STRICTLY from configmain.json" จึงตัด key เหล่านี้ทิ้ง
    #    ไม่ให้รั่วมาบังคับให้ login.py วิ่งกระบวนการ FIND-RANGER/CHECK-GEAR เอง
    main_config_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ranger-gear_config.json")
    if os.path.exists(main_config_file):
        try:
            with open(main_config_file, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
            for mode_key in ("find_ranger", "find_gear", "find_all"):
                loaded.pop(mode_key, None)
            config.update(loaded)
        except Exception as e:
            print(f"[WARN] Error loading base config: {e}")

    # 2. Load UI settings from configmain.json (Post-login tasks etc.)
    ui_config_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json")
    loaded_ui = {}
    if os.path.exists(ui_config_file):
        try:
            with open(ui_config_file, 'r', encoding='utf-8') as f:
                loaded_ui = json.load(f) or {}
                config.update(loaded_ui)
        except Exception as e:
            print(f"[WARN] Error loading UI config: {e}")

    # 2b. Ensure HERO_MAPPING always has gachahero1..8 + sync configured names.
    _hm_cfg = config.get("HERO_MAPPING")
    if not isinstance(_hm_cfg, dict):
        _hm_cfg = {}
    for _idx in range(1, 9):
        _hk = f"gachahero{_idx}"
        if _hk not in _hm_cfg:
            _hm_cfg[_hk] = {"name": str(config.get(f"{_hk}_name") or f"{_hk}+").strip(), "enabled": 1}
    for _hk in ("gachahero5", "gachahero6", "gachahero7", "gachahero8"):
        _top_nm = str(loaded_ui.get(f"{_hk}_name") or "").strip()
        if _top_nm:
            _cur_disp, _cur_en = _parse_hero_mapping_entry(_hm_cfg.get(_hk), _top_nm)
            # ซิงค์ค่า _name กับ HERO_MAPPING เมื่อ mapping ยังเป็นชื่อเริ่มต้น
            if _cur_disp in (_hk, f"{_hk}+") or f"{_hk}_name" in loaded_ui:
                if _cur_disp in (_hk, f"{_hk}+"):
                    _hm_cfg[_hk] = {"name": _top_nm, "enabled": 1 if _cur_en else 0}
    config["HERO_MAPPING"] = _hm_cfg

    # 3. wg_profile: สลับโฟลเดอร์ IP (เช่น ip-chan / ip-boy) โดยไม่ต้องแก้ wg_dir
    #    KILL_VPN_HARDCODED=True -> ปิด VPN ถาวรทั่วทั้งฝูง (อ่านไม่เอาค่าจาก config remote)
    #    no_proxy_mode=1 -> kill switch ชนะทุก flag อื่น (รวม wg_enabled=1 ที่ค้างจากรอบเก่า)
    #    wg_enabled=0 -> ข้ามทั้ง resolve + clear + wg_gen (เสียเวลา startup ฟรี)
    #    use_host_vpn=1 -> VPN อยู่บน Windows host - ข้าม resolve + gen ทั้งหมด (ไม่แตะโฟลเดอร์ wg/)
    if _direct_game_only():
        config["wg_enabled"] = 0
        config["use_host_vpn"] = 0
        config["windscribe_autostart"] = 0
        config["warp_autostart"] = 0
        config["wg_auto_gen"] = 0
    elif os.environ.get("LGR_NET_MODE", "").strip() == "3":
        config["no_proxy_mode"] = 0
        config["use_host_vpn"] = 0
        config["wg_enabled"] = 1

    if _direct_game_only():
        print("[CONFIG] direct_game_only=1 - ปิด Proxy/VPN ทั้งหมด (เข้าเกมตรง ๆ ไม่ตั้งค่าเครือข่ายใด ๆ)")
    elif _no_proxy_mode():
        pass
    elif int(config.get("use_host_vpn", 0) or 0):
        print("[CONFIG] use_host_vpn=1 - ข้าม wg_profile resolve + wg_gen (VPN อยู่บน Windows host)")
    elif int(config.get("wg_enabled", 1) or 0):
        _wg_resolve_profile()
    else:
        print("[CONFIG] wg_enabled=0 - ข้าม wg_profile resolve + wg_gen (ใช้ IP ของ PC ตรง ๆ)")


def _wg_resolve_profile():
    """อ่าน config['wg_profile'] -> ตั้ง config['wg_dir']
    - string เดียว: "ip-chan/main-1" -> wg_dir='wg/ip-chan/main-1'
    - list / comma: ["ip-chan/main-1","ip-chan/main-2"] -> รวม .conf ทุกโฟลเดอร์เข้า wg/.pool/ แล้วใช้ pool
      (blacklist/cooldown เขียนที่ pool - restart bot ก็ rebuild ให้ใหม่)

    wg_profile_clear_on_start=1 (default 1): ลบ Windscribe-*.conf ทุก sub + .pool/ + .blocked.json
      เก็บเฉพาะ key*.conf / template.conf (keypair ต้นแบบ) แล้วให้ wg_gen generate IP ใหม่ทั้งหมด
    """
    prof = config.get("wg_profile", "")
    if isinstance(prof, (list, tuple)):
        profs = [str(p).strip() for p in prof if str(p).strip()]
    else:
        s = str(prof or "").strip()
        profs = [p.strip() for p in s.split(",") if p.strip()] if s else []
    if not profs:
        return
    script_dir = os.path.dirname(os.path.abspath(__file__))
    resolved = []
    for p in profs:
        for cand in (os.path.join("wg", p), p):
            if os.path.isdir(os.path.join(script_dir, cand)):
                resolved.append(cand.replace("\\", "/"))
                break
        else:
            print(f"[CONFIG] wg_profile='{p}' ไม่พบโฟลเดอร์ - ข้าม")
    if not resolved:
        print(f"[CONFIG] wg_profile: ไม่พบโฟลเดอร์ที่ใช้ได้เลย ({profs}) - ใช้ wg_dir='{config.get('wg_dir', 'wg')}' เดิม")
        return

    # === FORCE Proton mode: บังคับใช้ Proton เท่านั้น - ปิด wg_gen + clear_on_start ทุกกรณี
    # user เลือกใช้ Proton แล้ว ไม่ต้อง auto-detect อีก
    # ถ้าอยากกลับไปใช้ Windscribe: แก้ตรงนี้ให้ auto-detect อีกครั้ง (git revert)
    forced = []
    if int(config.get("wg_auto_gen", 1) or 0):
        config["wg_auto_gen"] = 0
        forced.append("wg_auto_gen=0")
    if int(config.get("wg_profile_clear_on_start", 1) or 0):
        config["wg_profile_clear_on_start"] = 0
        forced.append("wg_profile_clear_on_start=0")
    if int(config.get("wg_clear_on_start", 1) or 0):
        config["wg_clear_on_start"] = 0
        forced.append("wg_clear_on_start=0")
    if float(config.get("wg_regen_every_min", 0) or 0) > 0:
        config["wg_regen_every_min"] = 0
        forced.append("wg_regen_every_min=0")
    if forced:
        print(f"[CONFIG] FORCE Proton mode - override: {', '.join(forced)}")
    else:
        print(f"[CONFIG] FORCE Proton mode - config already set")

    # === FORCE Proton: ลบไฟล์ .conf ที่ไม่ใช่ proton-*.conf ออกจากทุก sub-folder
    # (Windscribe/wg_gen สร้างทิ้งไว้จากรอบก่อน - ต้องเคลียร์เพื่อไม่ให้ bot ไปใช้)
    try:
        purged = 0
        for d in resolved:
            d_abs = os.path.join(script_dir, d)
            try:
                for f in os.listdir(d_abs):
                    low = f.lower()
                    if not low.endswith(".conf"):
                        continue
                    if low.startswith("proton-"):
                        continue        # เก็บไฟล์ Proton
                    try:
                        os.remove(os.path.join(d_abs, f))
                        purged += 1
                    except OSError:
                        pass
            except OSError:
                continue
        if purged:
            print(f"[CONFIG] FORCE Proton mode - ลบ non-Proton .conf เก่า {purged} ไฟล์ (Windscribe/key*.conf)")
    except Exception as e:
        print(f"[CONFIG] FORCE Proton cleanup ล้มเหลว: {e}")

    # Auto-promote keypair.txt -> key.conf (user โยนไฟล์ Windscribe มาแล้ว rename เป็น .txt
    #   หรือ copy จาก wg_accounts/account1/keypair.txt ตามคู่มือเก่า)
    # ทำก่อน clear เพื่อให้ sub ที่มีแต่ keypair.txt มี .conf ให้ wg_gen ใช้ generate
    for d in resolved:
        d_abs = os.path.join(script_dir, d)
        try:
            files = os.listdir(d_abs)
        except OSError:
            continue
        has_conf = any(f.lower().endswith(".conf") for f in files)
        has_keypair_txt = "keypair.txt" in [f.lower() for f in files]
        if not has_conf and has_keypair_txt:
            src = os.path.join(d_abs, [f for f in files if f.lower() == "keypair.txt"][0])
            dst = os.path.join(d_abs, "key.conf")
            try:
                shutil.copy2(src, dst)
                print(f"[CONFIG] wg_profile: {d} เจอ keypair.txt (ไม่มี .conf) - copy เป็น key.conf ให้ wg_gen ใช้")
            except OSError as e:
                print(f"[CONFIG] wg_profile: {d} copy keypair.txt -> key.conf ล้มเหลว: {e}")

    # ลบ IP เดิมทุกโฟลเดอร์ก่อน generate ใหม่ (เก็บเฉพาะ key*.conf / template.conf = keypair ต้นแบบ)
    # ทำให้ bot restart ทุกครั้ง = IP ชุดใหม่ล่าสุด ไม่ติด IP ที่โดนบล็อกไปแล้ว
    if int(config.get("wg_profile_clear_on_start", 1) or 0):
        total_deleted = 0
        for d in resolved:
            d_abs = os.path.join(script_dir, d)
            try:
                for f in os.listdir(d_abs):
                    low = f.lower()
                    if not low.endswith(".conf"):
                        continue
                    # เก็บ key.conf / key2.conf / template.conf ไว้ (keypair ต้นแบบ)
                    if low.startswith("key") or low == "template.conf":
                        continue
                    try:
                        os.remove(os.path.join(d_abs, f))
                        total_deleted += 1
                    except OSError:
                        pass
            except OSError:
                pass
        # ลบไฟล์กลางที่เก็บ IP บล็อก/cooldown ของ pool (จะได้ลองใหม่กับ IP ที่เคยโดนบล็อก เผื่อหลุด blacklist)
        for junk in (os.path.join(script_dir, "wg", ".pool"),
                     os.path.join(script_dir, "wg", ".blocked.json"),
                     os.path.join(script_dir, "wg", ".cooldown.json")):
            try:
                if os.path.isdir(junk):
                    for f in os.listdir(junk):
                        try:
                            os.remove(os.path.join(junk, f))
                        except OSError:
                            pass
                elif os.path.isfile(junk):
                    os.remove(junk)
            except OSError:
                pass
        print(f"[CONFIG] wg_profile_clear_on_start: ลบ IP เก่า {total_deleted} ไฟล์ + .pool/ + blacklist - จะ generate IP ใหม่ทั้งหมด")
    if len(resolved) == 1:
        config["wg_dir"] = resolved[0]
        print(f"[CONFIG] wg_profile -> wg_dir='{resolved[0]}'")
        return
    pool = "wg/.pool"
    pool_abs = os.path.join(script_dir, pool)
    try:
        os.makedirs(pool_abs, exist_ok=True)
        for f in os.listdir(pool_abs):
            if f.lower().endswith(".conf"):
                try:
                    os.remove(os.path.join(pool_abs, f))
                except OSError:
                    pass
    except OSError:
        pass
    # ก่อน copy เข้า pool: generate เพิ่มใน sub แต่ละอันให้ครบจำนวน (ถ้า user โยน 1 ไฟล์เป็นต้นแบบ) - ใช้ keypair ของ sub นั้น ๆ
    # wg_auto_gen=0 (Proton mode) -> ข้าม pre-generate ทั้งหมด (wg_gen ใช้ไม่ได้กับ Proton + ไม่ต้องเติม)
    try:
        if not int(config.get("wg_auto_gen", 1) or 0):
            raise StopIteration   # ข้ามทั้ง block (จับใน except ด้านล่าง)
        import wg_gen
        _per = int(config.get("wg_per_machine", 15) or 15)
        for d in resolved:
            d_abs = os.path.join(script_dir, d)
            # Mullvad sub: ถ้ามี keys.txt -> รัน wg_gen_mullvad gen conf จาก Mullvad API
            keys_path = os.path.join(d_abs, "keys.txt")
            if os.path.exists(keys_path):
                try:
                    n_cur = len([f for f in os.listdir(d_abs) if f.lower().endswith(".conf")])
                except OSError:
                    n_cur = 0
                if n_cur < _per:
                    # mullvad_country: "" หรือ "any" = ทุกประเทศ (pool ใหญ่สุด), "jp"/"sg"/.. = เฉพาะประเทศนั้น
                    country_raw = str(config.get("mullvad_country", "") or "").strip().lower()
                    country = None if country_raw in ("", "any", "all") else country_raw
                    print(f"[CONFIG] wg_profile: {d} เจอ keys.txt - รัน wg_gen_mullvad gen {_per} conf (country={country or 'ALL'})")
                    try:
                        import wg_gen_mullvad
                        keys = wg_gen_mullvad.load_keys(keys_path)
                        addrs = wg_gen_mullvad.load_addresses(os.path.join(d_abs, "addresses.txt"))
                        _strict = bool(int(config.get("mullvad_strict", 1) or 0))
                        relays = wg_gen_mullvad.fetch_relays(country_filter=country, strict=_strict)
                        if keys and relays:
                            per_key = max(1, _per // max(1, len(keys)))
                            made = wg_gen_mullvad.gen_confs(keys, relays, d_abs, per_key=per_key, addresses=addrs)
                            print(f"[CONFIG] wg_profile: {d} gen {made} conf (Mullvad {country.upper() if country else 'ALL'}, addrs={len(addrs)})")
                        else:
                            print(f"[CONFIG] wg_profile: {d} Mullvad gen fail - keys={len(keys)} relays={len(relays)}")
                    except Exception as _e:
                        print(f"[CONFIG] wg_profile: {d} Mullvad gen error: {_e}")
                continue
            try:
                n_cur = len([f for f in os.listdir(d_abs) if f.lower().endswith(".conf")])
            except OSError:
                n_cur = 0
            if n_cur == 0:
                print(f"[CONFIG] wg_profile: {d} ไม่มีไฟล์ .conf เลย - โยนไฟล์จาก Windscribe 1 ไฟล์ลงโฟลเดอร์นี้")
                continue
            if n_cur < _per:
                print(f"[CONFIG] wg_profile: {d} มี {n_cur} ไฟล์ (<{_per}) - generate เพิ่มจาก keypair ของ sub นี้")
                wg_gen.generate(_per, config.get("wg_gen_countries") or None, d, 0, "", 0)
    except StopIteration:
        pass   # Proton mode - ข้าม pre-generate
    except Exception as e:
        print(f"[CONFIG] wg_profile pre-generate ล้มเหลว: {e}")
    n = 0
    for d in resolved:
        d_abs = os.path.join(script_dir, d)
        try:
            for f in os.listdir(d_abs):
                if not f.lower().endswith(".conf"):
                    continue
                src = os.path.join(d_abs, f)
                prefix = d.replace("/", "__").replace("\\", "__")
                dst = os.path.join(pool_abs, f"{prefix}__{f}")
                try:
                    shutil.copy2(src, dst)
                    n += 1
                except OSError:
                    pass
        except OSError:
            pass
    config["wg_dir"] = pool
    print(f"[CONFIG] wg_profile -> รวม {n} ไฟล์จาก {len(resolved)} โฟลเดอร์ ({', '.join(resolved)}) -> wg_dir='{pool}'")


def reset_network_all(devices):
    """ก่อนเริ่มบอท: ล้างของค้างทุกจอ (พร้อมกัน) - tunnel WireGuard, แอป WireGuard, proxy
    แล้ว ping 1.1.1.1 จากในอีมูฯ บอกใน log ว่าจอไหนเน็ตใช้ได้/ไม่ได้
    ปิดได้ด้วย config "reset_network_on_start": 0

    wg_enabled=0 (proxy mode): ข้ามทั้งหมด - ไม่ล้าง http_proxy ของ Android
      (ที่ proxy_switcher.py ตั้งไว้ให้ emulator วิ่งผ่าน TOT/ISP ไทย)
    """
    if _direct_game_only():
        return
    if not int(config.get("reset_network_on_start", 1) or 0):
        return
    if _no_proxy_mode():
        print("[NET-RESET] no_proxy_mode / KILL_VPN=on - ข้าม VPN reset / WG-INSTALL / hard-reset ทั้งหมด (ใช้ IP เครื่องตรง ๆ)")
        return
    if int(config.get("use_host_vpn", 0) or 0):
        print("[NET-RESET] use_host_vpn=1 - host_wg_rotator คุมบน Windows (ข้าม VPN setup ในอีมูฯ)")
        # กำจัด WireGuard app ค้างในทุกอีมู - ป้องกันหน้าจอแอป WG โผล่/ค้างจากรอบก่อน
        # host_vpn_purge_emu_wg=0 ปิดการถอน (ถ้าอยากเก็บแอปไว้ในอีมู)
        if int(config.get("host_vpn_purge_emu_wg", 1) or 0):
            pkg = "com.wireguard.android"
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            def _purge(dev):
                try:
                    # 1) ปิด tunnel ค้าง (เผื่อ VPN ในอีมูยังรันจากรอบก่อน)
                    subprocess.run([adb_path, "-s", dev, "shell",
                                    f"su -c 'am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_DOWN --es tunnel wg0'"],
                                   capture_output=True, timeout=10, **kw)
                    # 2) ฆ่าแอป WG
                    subprocess.run([adb_path, "-s", dev, "shell", f"am force-stop {pkg}"],
                                   capture_output=True, timeout=10, **kw)
                    # 3) ถอน app ออกเลย - ไม่ให้โผล่ในจอ/launcher อีก
                    if int(config.get("host_vpn_uninstall_emu_wg", 1) or 0):
                        r = subprocess.run([adb_path, "-s", dev, "uninstall", pkg],
                                           capture_output=True, text=True, timeout=30, **kw)
                        out = (r.stdout or "") + (r.stderr or "")
                        if "Success" in out:
                            print(f"[NET-RESET] {dev}: ถอนแอป WireGuard ออกจากอีมูแล้ว ✓")
                except Exception:
                    pass
            threads = []
            import threading as _t
            for d in devices:
                t = _t.Thread(target=_purge, args=(d,), daemon=True)
                t.start()
                threads.append(t)
            for t in threads:
                t.join(timeout=35)
        return
    if not int(config.get("wg_enabled", 1) or 0):
        print("[NET-RESET] wg_enabled=0 (proxy mode) - ข้าม VPN reset ทั้งหมด")
        print("            Android http_proxy ที่ proxy_switcher ตั้งไว้คงอยู่")
        return
    pkg = "com.wireguard.android"
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

    def sh(dev, cmd, timeout=20):
        try:
            return subprocess.run([adb_path, "-s", dev, "shell", cmd], capture_output=True,
                                  text=True, errors="replace", timeout=timeout, **kw).stdout or ""
        except Exception:
            return ""

    def ensure_wg_installed(dev):
        """ติดตั้งแอป WireGuard ลงอีมูฯ ถ้ายังไม่มี - ทำก่อนล้าง VPN กันต่อ VPN ครั้งแรกต้องรอโหลด+ลง
        พิมพ์ status ทุกจอ: มี/ลงใหม่/ลงไม่ได้ - จะได้รู้ว่า bot เช็คแล้ว

        เช็ค 2 ชั้น (ไม่พึ่ง su - จะได้ไม่ false negative เวลา su ค้าง/ไม่รูท):
          1) pm path com.wireguard.android -> ถ้ามี path = ติดตั้งอยู่ (ไม่ต้องมีรูท)
          2) ถ้า pm ไม่ตอบ -> fallback su test -d
        """
        if not int(config.get("wg_enabled", 1) or 0):
            return
        got = sh(dev, f"pm path {pkg}", timeout=8)
        if "package:" in (got or "").lower():
            print(f"[WG-INSTALL] {dev}: มีแอป WireGuard อยู่แล้ว ✓")
            return
        # fallback (บาง build pm ตอบช้า) - เช็คด้วย su test -d
        got2 = sh(dev, f"su -c 'test -d /data/data/{pkg} && echo YES'", timeout=10)
        if "YES" in (got2 or ""):
            print(f"[WG-INSTALL] {dev}: มีแอป WireGuard อยู่แล้ว ✓ (via su)")
            return
        apk = _wg_apk_path()
        if not apk:
            print(f"[WG-INSTALL] {dev}: ไม่พบแอป + โหลดไฟล์ wg/wireguard.apk ไม่ได้ - ข้ามเครื่องนี้")
            return
        print(f"[WG-INSTALL] {dev}: ไม่พบแอป WireGuard - กำลังติดตั้งจาก {apk}...")
        try:
            r = subprocess.run([adb_path, "-s", dev, "install", "-r", apk],
                               capture_output=True, text=True, errors="replace",
                               timeout=180, **kw)
            out = (r.stdout or "") + (r.stderr or "")
            if "Success" in out:
                print(f"[WG-INSTALL] {dev}: ติดตั้ง WireGuard สำเร็จ ✓")
            else:
                print(f"[WG-INSTALL] {dev}: ติดตั้งไม่สำเร็จ -> {out.strip()[:200]}")
        except Exception as e:
            print(f"[WG-INSTALL] {dev}: ติดตั้งผิดพลาด {e}")

    def hard_reset_vpn(dev):
        """hard reset: ล้าง VPN state ทั้งหมดแต่ไม่ลบตัวแอป (pm clear = ลบ apk ด้วย = reinstall timeout)
        รวมเป็นสคริปต์ชุดเดียว ยิง adb shell รอบเดียว - ไม่ค้าง sh() ซ้ำซ้อนทีละตัว
        timeout 8 วิ (เร็ว ถ้า adb/emulator เน่า จะหลุดก่อน network block)
        - ปิด tunnel + force-stop app
        - ลบ tunnel configs/databases/shared_prefs (ไม่ pm clear)
        - ลบ always_on_vpn setting
        - ลบ tun0/wg0 interface (ไม่ ip rule flush รวม - จะพัง Android routing)
        - flush iptables mangle/nat
        - ล้าง DNS cache
        - ล้าง system http_proxy"""
        print(f"[NET-RESET-HARD] {dev}: hard reset VPN state (keep app)...")
        # รวมเป็น script เดียว ยิง sh รอบเดียว + timeout สั้น - คำสั่งใดๆที่ค้างจะโดนตัด
        script = (
            f"am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_DOWN --es tunnel lgr 2>/dev/null; "
            f"sleep 1; "
            f"am force-stop {pkg} 2>/dev/null; "
            f"su -c 'rm -f /data/data/{pkg}/files/*.conf; "
            f"rm -rf /data/data/{pkg}/databases/*; "
            f"rm -rf /data/data/{pkg}/shared_prefs/*; "
            f"ip link delete tun0; ip link delete wg0; "
            f"iptables -t mangle -F; iptables -t nat -F; "
            f"ndc resolver clearnetdns wlan0; ndc resolver flushnet wlan0' 2>/dev/null; "
            f"settings delete global always_on_vpn_app 2>/dev/null; "
            f"settings delete global always_on_vpn_lockdown 2>/dev/null; "
            f"settings put global http_proxy :0 2>/dev/null; "
            f"settings delete global http_proxy 2>/dev/null; "
            f"settings delete global global_http_proxy_host 2>/dev/null; "
            f"settings delete global global_http_proxy_port 2>/dev/null; "
            f"echo DONE_HARD_RESET"
        )
        out = sh(dev, script, timeout=15)
        done = "DONE_HARD_RESET" in (out or "")
        tag = "ล้าง tunnels/configs/iptables/DNS/proxy - WG app ยังอยู่" if done else "ล้างค้าง - บางคำสั่ง timeout (ข้ามไปต่อ)"
        print(f"[NET-RESET-HARD] {dev}: {tag}")

    def one(dev):
        if not int(config.get("minitouch", 0) or 0):
            # minitouch ค้างในอีมู = ระบบกันโกง (LIAPP) ขึ้น "Malicious tool(s) has been found" -> ฆ่า+ลบทิ้งทุกจอ
            sh(dev, "su -c 'pkill -9 -f minitouch; rm -f /data/local/tmp/minitouch'")
        # hard reset: ล้างทุก state VPN ก่อน (nuclear option - olivia เลือก)
        # กด wg_hard_reset_on_start=0 ปิดได้ ถ้าอยากกลับไป soft reset แบบเดิม
        if int(config.get("wg_hard_reset_on_start", 1) or 0):
            hard_reset_vpn(dev)
        ensure_wg_installed(dev)
        had = bool(sh(dev, "ip -o link show 2>/dev/null | grep -E ' tun[0-9]+:' || true").strip())
        if int(config.get("wg_enabled", 1) or 0) and int(config.get("wg_once", 1) or 0):
            # wg_once: VPN ต้องเปิดแช่ไว้ - ตอนเริ่มห้ามปิด tunnel ที่เปิดอยู่ ล้างแค่ proxy ค้าง
            # (ถ้า hard_reset ทำไปแล้ว tunnel หายหมด - จะต่อใหม่เอง)
            sh(dev, "settings put global http_proxy :0; settings delete global http_proxy; "
                    "settings delete global global_http_proxy_host; settings delete global global_http_proxy_port")
            print(f"[NET-RESET] {dev}: VPN {'เปิดอยู่แล้ว - ไม่ยุ่ง' if had else 'ปิดอยู่ - จะเปิดให้ก่อนเข้าเกม'}")
            return
        sh(dev, f"su -c 'am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_DOWN --es tunnel lgr'")
        time.sleep(1.5)
        sh(dev, f"su -c 'am force-stop {pkg}'")
        sh(dev, "settings put global http_proxy :0; settings delete global http_proxy; "
                "settings delete global global_http_proxy_host; settings delete global global_http_proxy_port")
        still = bool(sh(dev, "ip -o link show 2>/dev/null | grep -E ' tun[0-9]+:' || true").strip())
        ping = sh(dev, "ping -c 1 -W 3 1.1.1.1 >/dev/null 2>&1 && echo OK || echo FAIL", timeout=10).strip()
        state = ("ปิด VPN ค้างแล้ว" if had else "ไม่มี VPN ค้าง") + (" (แต่ tunnel ยังอยู่!)" if still else "")
        print(f"[NET-RESET] {dev}: {state} | เน็ต: {'ใช้ได้' if ping == 'OK' else 'ออกเน็ตไม่ได้!'}")

    print(f"[NET-RESET] ล้าง VPN/proxy ค้างทุกจอก่อนเริ่ม ({len(devices)} จอ)...")
    ts = [threading.Thread(target=one, args=(d,), daemon=True) for d in devices]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    wait = float(config.get("net_reset_wait", 30) or 0)
    if int(config.get("wg_enabled", 1) or 0) and int(config.get("wg_once", 1) or 0):
        wait = 0                     # wg_once: ไม่ได้ปิด VPN -> ไม่ต้องรอเน็ตนิ่ง
    if wait > 0:
        print(f"[NET-RESET] ปิด VPN ทุกจอแล้ว - รอเน็ตนิ่ง {wait:.0f} วิ ก่อนเริ่มทำงาน...")
        time.sleep(wait)


def find_adb_executable():
    global adb_path
    
    # Check common locations
    script_dir = os.path.dirname(os.path.abspath(__file__))
    adb_locations = [
        os.path.join(script_dir, "adb", "adb.exe"),
        os.path.join(script_dir, "adb", "adb"),
        "adb",
    ]
    
    # Add current working directory as another check
    adb_locations.append(os.path.join(os.getcwd(), "adb", "adb.exe"))
    
    for loc in adb_locations:
        if not loc.endswith(".exe") and sys.platform == 'win32' and not os.path.isabs(loc):
             pass # Skip simple "adb" for exists check if it's just a command
        elif os.path.exists(loc):
            print(f"[ADB] Found file at {loc}, testing...")
            try:
                result = subprocess.run(
                    [loc, "version"],
                    capture_output=True, text=True, timeout=15,
                    shell=(sys.platform == 'win32')
                )
                if result.returncode == 0:
                    adb_path = loc
                    print(f"[ADB] Verified: {adb_path}")
                    return True
            except Exception as e:
                print(f"[ADB] Error testing {loc}: {e}")
        
        # Also try running loc directly if it's a command name like "adb"
        if loc == "adb":
            try:
                result = subprocess.run(
                    [loc, "version"],
                    capture_output=True, text=True, timeout=15,
                    shell=(sys.platform == 'win32')
                )
                if result.returncode == 0:
                    adb_path = loc
                    print(f"[ADB] Verified command: {adb_path}")
                    return True
            except:
                pass
    
    # Try system PATH
    adb_in_path = shutil.which("adb")
    if adb_in_path:
        adb_path = os.path.abspath(adb_in_path)
        print(f"[ADB] Found in PATH: {adb_path}")
        return True
    
    # Try common fallback "adb" string
    try:
        subprocess.run(["adb", "--version"], capture_output=True, timeout=5, check=True)
        adb_path = "adb"
        print(f"[ADB] Found 'adb' command in system")
        return True
    except:
        pass
    
    # Try MuMu emulator paths
    mumu_adb_paths = [
        "F:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "C:\\Program Files\\Netease\\MuMuPlayerGlobal-12.0\\shell\\adb.exe",
        "C:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "F:\\MuMuPlayerGlobal-12.0\\shell\\adb.exe",
        "D:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "E:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe"
    ]
    
    for path in mumu_adb_paths:
        if os.path.exists(path):
            adb_path = path
            print(f"[ADB] Found MuMu ADB: {path}")
            return True
    
    return False


_MUMU_MANAGER_CACHE = None

# รีสตาร์ทจอค้าง (HUNG) - กันรีสตาร์ทรัว ๆ ทั้งเครื่อง
_hung_lock = threading.Lock()
_hung_last_restart = 0.0          # เวลาที่สั่งรีสตาร์ทจอล่าสุด (จอไหนก็ได้)
_hung_timeout_seen = {}           # device_id -> เวลาที่ screencap timeout ล่าสุด


def find_mumu_manager():
    """หา path ของ MuMuManager.exe (วิธีเดียวกับ pes) - ลองข้างๆ adb ก่อน แล้วค่อยไล่ตาม install ทั่วไป"""
    global _MUMU_MANAGER_CACHE
    if _MUMU_MANAGER_CACHE and os.path.exists(_MUMU_MANAGER_CACHE):
        return _MUMU_MANAGER_CACHE
    candidates = []
    # ถ้า adb ที่ใช้อยู่เป็นของ MuMu (…\shell\adb.exe) ลองหา MuMuManager ใน install เดียวกันก่อน
    try:
        if adb_path and adb_path.lower().endswith("adb.exe"):
            root = os.path.dirname(os.path.dirname(adb_path))
            candidates.append(os.path.join(root, "nx_main", "MuMuManager.exe"))
            candidates.append(os.path.join(root, "shell", "MuMuManager.exe"))
    except Exception:
        pass
    bases = [r"C:\Program Files\Netease", r"C:\Program Files (x86)\Netease",
             r"D:\Program Files\Netease", r"E:\Program Files\Netease",
             r"F:\Program Files\Netease", r"F:\MuMuPlayerGlobal-12.0"]
    subs = [r"MuMuPlayer\nx_main\MuMuManager.exe",
            r"MuMuPlayerGlobal-12.0\nx_main\MuMuManager.exe",
            r"MuMuPlayer-12.0\nx_main\MuMuManager.exe",
            r"MuMuPlayerGlobal-12.0\shell\MuMuManager.exe",
            r"MuMu Player 12\shell\MuMuManager.exe",
            r"MuMuPlayer\shell\MuMuManager.exe"]
    for b in bases:
        for s in subs:
            candidates.append(os.path.join(b, s))
    # จาก process MuMu ที่รันอยู่ (แม่นสุด - ไม่ต้องเดา path ติดตั้ง): ถาม wmic/PowerShell
    # ว่า MuMuPlayer.exe / MuMuManager.exe / MuMuVMMHeadless.exe อยู่ที่ไหน แล้วไล่หาจาก root นั้น
    try:
        kwargs = {'creationflags': 0x08000000} if os.name == 'nt' else {}
        q = subprocess.run(["wmic", "process", "where", "name like 'MuMu%'", "get", "ExecutablePath"],
                           capture_output=True, text=True, timeout=10, **kwargs)
        roots = set()
        for line in (q.stdout or "").splitlines():
            line = line.strip()
            if line.lower().endswith(".exe") and os.path.exists(line):
                d = os.path.dirname(line)
                roots.add(d)
                roots.add(os.path.dirname(d))
        for r0 in sorted(roots, key=len):
            for sub_ in ("MuMuManager.exe", os.path.join("nx_main", "MuMuManager.exe"), os.path.join("shell", "MuMuManager.exe")):
                cand = os.path.join(r0, sub_)
                if os.path.exists(cand):
                    candidates.insert(0, cand)
    except Exception:
        pass
    for p in candidates:
        if os.path.exists(p):
            _MUMU_MANAGER_CACHE = p
            return p
    # ท้ายสุด: ไล่ walk หาใน bases
    for b in bases:
        if os.path.isdir(b):
            try:
                for r, _d, files in os.walk(b):
                    if "MuMuManager.exe" in files:
                        _MUMU_MANAGER_CACHE = os.path.join(r, "MuMuManager.exe")
                        return _MUMU_MANAGER_CACHE
            except Exception:
                pass
    return None


def get_mumu_instances():
    """ถาม MuMuManager (info -v all) ว่า instance ไหนเปิด Android อยู่จริง + adb port อะไร
    คืน list ของ (index, "ip:port") เฉพาะที่รันอยู่ / คืน None ถ้าใช้ MuMuManager ไม่ได้ (ให้ fallback วิธีเดิม)
    นี่คือแหล่งความจริง - พอร์ต ghost ที่ไม่ใช่ instance จริงจะไม่อยู่ในลิสต์นี้"""
    exe = find_mumu_manager()
    if not exe:
        return None
    try:
        kwargs = {'creationflags': 0x08000000} if os.name == 'nt' else {}
        r = subprocess.run([exe, "info", "-v", "all"], capture_output=True,
                           text=True, timeout=30, **kwargs)
        raw = (r.stdout or "").strip()
        if not raw:
            return None
        data = json.loads(raw)
        # กรณีมี instance เดียว MuMuManager คืน object เดี่ยว ไม่ใช่ dict ของหลายตัว
        if "index" in data and "adb_port" in data:
            data = {str(data.get("index", "0")): data}
        out = []
        for key, inf in data.items():
            if not isinstance(inf, dict):
                continue
            if inf.get("is_android_started") and inf.get("adb_port"):
                ip = inf.get("adb_host_ip", "127.0.0.1")
                out.append((str(inf.get("index", key)), f"{ip}:{inf['adb_port']}"))
        return out
    except Exception as e:
        print(f"[MuMu] อ่านข้อมูล instance ไม่ได้: {e}")
        return None


# =========================================================
# MuMu 12 IPC Fast Capture (external_renderer_ipc.dll)
# อ่านภาพจากหน่วยความจำ MuMu ตรงๆ (~1-3ms/เฟรม) แทนการ spawn adb exec-out screencap
# ลด CPU ทั้งฝั่ง MuMuVM + adb.exe + Python พร้อมเช็คเทียบกับ ADB 1 เฟรมแรกเพื่อกันจับผิดจอ/กลับหัว
# เปิด/ปิดได้ใน configmain.json: "mumu_ipc": 1 (default 1 = เปิด, 0 = ใช้ ADB ล้วน)
# =========================================================
_MUMU_IPC_LIB_CACHE = None          # (dll_path, mumu_root, ctypes.CDLL) หรือ False ถ้าไม่มี
_MUMU_IPC_INSTANCES_CACHE = None    # cache ของ get_mumu_instances() ต่อ process


def _load_mumu_ipc_lib():
    """ค้นหาและโหลด external_renderer_ipc.dll ของ MuMu 12 (cache ไว้ต่อ process)"""
    global _MUMU_IPC_LIB_CACHE
    if _MUMU_IPC_LIB_CACHE is not None:
        return _MUMU_IPC_LIB_CACHE if _MUMU_IPC_LIB_CACHE is not False else None
    if os.name != "nt":
        _MUMU_IPC_LIB_CACHE = False
        return None
    try:
        import ctypes as _ct
        dll_name = "external_renderer_ipc.dll" if _ct.sizeof(_ct.c_void_p) == 8 else "external_renderer_ipc_32.dll"
        roots = []
        mgr = find_mumu_manager()
        if mgr:
            r0 = os.path.dirname(os.path.dirname(os.path.abspath(mgr)))
            if os.path.isdir(r0):
                roots.append(r0)
        for drv in ("C:", "D:", "E:", "F:"):
            for sub in (
                r"Program Files\Netease\MuMuPlayer",
                r"Program Files\Netease\MuMuPlayer-12.0",
                r"Program Files\Netease\MuMuPlayerGlobal-12.0",
                r"Program Files\Netease\MuMu Player 12",
                r"Program Files (x86)\Netease\MuMuPlayer",
                r"MuMuPlayer",
                r"MuMuPlayer-12.0",
            ):
                cand = os.path.join(drv + os.sep, sub)
                if os.path.isdir(cand) and cand not in roots:
                    roots.append(cand)
        for root in roots:
            for rel in (
                os.path.join("nx_main", "sdk", dll_name),
                os.path.join("nx_device", "12.0", "shell", "sdk", dll_name),
                os.path.join("shell", "sdk", dll_name),
            ):
                dll_path = os.path.join(root, rel)
                if not os.path.isfile(dll_path):
                    continue
                try:
                    lib = _ct.CDLL(dll_path)
                    lib.nemu_connect.argtypes = [_ct.c_wchar_p, _ct.c_int]
                    lib.nemu_connect.restype = _ct.c_int
                    lib.nemu_disconnect.argtypes = [_ct.c_int]
                    lib.nemu_disconnect.restype = None
                    lib.nemu_capture_display.argtypes = [
                        _ct.c_int, _ct.c_int, _ct.c_int,
                        _ct.POINTER(_ct.c_int), _ct.POINTER(_ct.c_int), _ct.c_void_p
                    ]
                    lib.nemu_capture_display.restype = _ct.c_int
                    _MUMU_IPC_LIB_CACHE = (dll_path, root, lib)
                    return _MUMU_IPC_LIB_CACHE
                except Exception:
                    continue
    except Exception:
        pass
    _MUMU_IPC_LIB_CACHE = False
    return None


def _resolve_mumu_instance_index(device_id):
    """หา MuMu instance index จาก device_id แบบปลอดภัย 100%
    - ใช้เฉพาะพอร์ตที่ตรงกับ MuMuManager (info -v all) จริง หรือ 127.0.0.1:16384+ (16384 + 32*idx)
    - ห้ามเดาเลขจอจาก emulator-55xx ด้วยสูตร (n-5554)//2 เพราะถ้ามีจอที่ปิดไว้คั่นกลาง (เช่น #4 Powered)
      เลขจอหลังช่องว่างจะเลื่อนไปจับภาพผิดจอ!"""
    global _MUMU_IPC_INSTANCES_CACHE
    try:
        adb_port = None
        if device_id.startswith("emulator-"):
            adb_port = int(device_id.split("-")[1]) + 1
        elif ":" in device_id:
            adb_port = int(device_id.rsplit(":", 1)[1])

        if adb_port is not None:
            if _MUMU_IPC_INSTANCES_CACHE is None:
                _MUMU_IPC_INSTANCES_CACHE = get_mumu_instances() or []
            for idx_s, addr in _MUMU_IPC_INSTANCES_CACHE:
                try:
                    p = int(str(addr).rsplit(":", 1)[1])
                    if p == adb_port:
                        return int(idx_s)
                except Exception:
                    continue

        if adb_port is not None and adb_port >= 16384:
            idx, off = divmod(adb_port - 16384 + 16, 32)
            off -= 16
            if idx >= 0 and off in (-2, -1, 0, 1, 2):
                return idx
    except Exception:
        pass
    return None


class _MuMuIPCClient:
    """Fast screenshot client for one MuMu 12 instance via external_renderer_ipc.dll."""
    def __init__(self, device_id):
        self.device_id = device_id
        self.lib = None
        self.mumu_root = None
        self.instance_id = None
        self.connect_id = 0
        self.width = 0
        self.height = 0
        self._buf = None
        self._buf_len = 0
        self.verified = False
        self.is_rgba = True
        self.do_flip = True

    def connect(self):
        loaded = _load_mumu_ipc_lib()
        if not loaded:
            return False, "no_dll"
        _dll_path, root, lib = loaded
        idx = _resolve_mumu_instance_index(self.device_id)
        if idx is None or idx < 0:
            return False, "no_index"
        self.lib = lib
        self.mumu_root = root
        self.instance_id = idx

        folder_cands = [root]
        for sub in (os.path.join(root, "nx_device", "12.0"), os.path.join(root, "nx_main")):
            if os.path.isdir(sub) and sub not in folder_cands:
                folder_cands.append(sub)

        for folder in folder_cands:
            try:
                cid = int(lib.nemu_connect(folder, int(idx)))
                if cid > 0:
                    self.connect_id = cid
                    return True, f"ok(idx={idx})"
            except Exception:
                continue
        return False, f"connect_failed(idx={idx})"

    def disconnect(self):
        if self.lib is not None and self.connect_id > 0:
            try:
                self.lib.nemu_disconnect(int(self.connect_id))
            except Exception:
                pass
        self.connect_id = 0
        self.verified = False

    def _grab_raw4(self):
        """คืน numpy array shape (h, w, 4) uint8 หรือ None ถ้าจับภาพไม่ได้"""
        if self.lib is None or self.connect_id <= 0:
            return None
        import ctypes as _ct
        w_c = _ct.c_int(self.width)
        h_c = _ct.c_int(self.height)
        if self.width <= 0 or self.height <= 0 or self._buf is None:
            ret = self.lib.nemu_capture_display(
                int(self.connect_id), 0, 0, _ct.byref(w_c), _ct.byref(h_c), None
            )
            if ret != 0 or w_c.value <= 0 or h_c.value <= 0 or w_c.value > 4096 or h_c.value > 4096:
                return None
            self.width = w_c.value
            self.height = h_c.value
            need = self.width * self.height * 4
            if need != self._buf_len or self._buf is None:
                self._buf = (_ct.c_ubyte * need)()
                self._buf_len = need

        w_c = _ct.c_int(self.width)
        h_c = _ct.c_int(self.height)
        ret = self.lib.nemu_capture_display(
            int(self.connect_id), 0, self._buf_len,
            _ct.byref(w_c), _ct.byref(h_c), _ct.cast(self._buf, _ct.c_void_p)
        )
        if ret != 0:
            return None
        # ถ้าความละเอียดจอเปลี่ยนระหว่างรัน -> รีเซ็ต buffer แล้วจับใหม่รอบเดียว
        if w_c.value != self.width or h_c.value != self.height:
            if 0 < w_c.value <= 4096 and 0 < h_c.value <= 4096:
                self.width = w_c.value
                self.height = h_c.value
                need = self.width * self.height * 4
                self._buf = (_ct.c_ubyte * need)()
                self._buf_len = need
                ret = self.lib.nemu_capture_display(
                    int(self.connect_id), 0, self._buf_len,
                    _ct.byref(w_c), _ct.byref(h_c), _ct.cast(self._buf, _ct.c_void_p)
                )
                if ret != 0:
                    return None
            else:
                return None
        return np.ctypeslib.as_array(self._buf).reshape((self.height, self.width, 4))

    def verify_against_adb(self, adb_bgr):
        """เทียบภาพ IPC 1 เฟรมกับภาพ ADB จริง เพื่อยืนยันทั้งเลขจอ, ทิศทาง (flip), และสี (RGBA/BGRA)
        - ห้าม verify บนจอดำ/จอโหลด (std < 25) หรือภาพสมมาตรบน-ล่าง (v_asym < 20) -> คืน ("defer", 0.0)
        - ต้องได้ diff < 10.0 และต้องดีกว่าทิศตรงข้ามอย่างน้อย 15.0"""
        if adb_bgr is None or adb_bgr.ndim != 3:
            return "defer", 999.0
        if float(adb_bgr.std()) < 25.0:
            return "defer", 999.0
        if float(np.mean(cv2.absdiff(adb_bgr, adb_bgr[::-1]))) < 20.0:
            return "defer", 999.0
        raw = self._grab_raw4()
        if raw is None or int(raw.max()) == 0:
            return False, 999.0
        ah, aw = adb_bgr.shape[:2]
        scores = []
        for is_rgba in (True, False):
            bgr0 = cv2.cvtColor(raw, cv2.COLOR_RGBA2BGR if is_rgba else cv2.COLOR_BGRA2BGR)
            if bgr0.shape[0] != ah or bgr0.shape[1] != aw:
                bgr0 = cv2.resize(bgr0, (aw, ah), interpolation=cv2.INTER_AREA)
            for do_flip in (True, False):
                cand = bgr0[::-1] if do_flip else bgr0
                diff = float(np.mean(cv2.absdiff(cand, adb_bgr)))
                scores.append((diff, is_rgba, do_flip))
        scores.sort(key=lambda x: x[0])
        diff, is_rgba, do_flip = scores[0]
        opp_diff = next((s[0] for s in scores if s[1] == is_rgba and s[2] != do_flip), 999.0)
        if diff < 10.0 and (opp_diff - diff) >= 15.0:
            self.is_rgba = is_rgba
            self.do_flip = do_flip
            self.verified = True
            return True, diff
        return False, diff

    def grab_bgr_gray(self):
        """จับภาพเร็ว -> คืน (bgr, gray) พร้อมใช้งานใน login.py"""
        raw = self._grab_raw4()
        if raw is None:
            return None, None
        frame4 = raw[::-1] if self.do_flip else raw
        bgr = cv2.cvtColor(frame4, cv2.COLOR_RGBA2BGR if self.is_rgba else cv2.COLOR_BGRA2BGR)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        return bgr, gray


# =========================================================
# ตรวจ/ตั้งค่าความละเอียดหน้าจออีมูเลเตอร์ (default 960x540 dpi 160)
# template ทุกรูปใน img/ ตัดมาจากจอ 960x540 ถ้าจอไม่ตรงบอทจะกดเพี้ยน
# ตั้งค่าได้ใน config: screen_check / screen_width / screen_height / screen_dpi
#                      screen_restart_mumu / screen_boot_wait / screen_auto_relaunch
# =========================================================


def _adb_out(dev, args, timeout=15):
    kwargs = {'creationflags': 0x08000000} if os.name == 'nt' else {}
    try:
        r = subprocess.run([adb_path, "-s", dev] + args, capture_output=True,
                           text=True, timeout=timeout, **kwargs)
        return (r.stdout or "") + (r.stderr or "")
    except Exception:
        return ""


def get_device_screen(dev):
    """อ่านขนาดจอ+dpi ของเครื่องนี้ คืน dict หรือ None ถ้าอ่านไม่ได้

    {"size": (w, h), "dpi": n, "override": True/False}
    - size/dpi = ค่าที่ Android ใช้จริงตอนนี้ (มี Override ก็เอา Override)
    - override = มีใครไปสั่ง wm size/density ทับไว้ไหม
    """
    size_out = _adb_out(dev, ["shell", "wm", "size"])
    den_out = _adb_out(dev, ["shell", "wm", "density"])
    w = h = dpi = None
    override = False
    for line in size_out.splitlines():
        m = re.search(r"(Override|Physical) size:\s*(\d+)x(\d+)", line)
        if m:
            if m.group(1) == "Override":
                override = True
            if m.group(1) == "Override" or w is None:
                w, h = int(m.group(2)), int(m.group(3))
    for line in den_out.splitlines():
        m = re.search(r"(Override|Physical) density:\s*(\d+)", line)
        if m:
            if m.group(1) == "Override":
                override = True
            if m.group(1) == "Override" or dpi is None:
                dpi = int(m.group(2))
    if w and h and dpi:
        return {"size": (w, h), "dpi": dpi, "override": override}
    return None


def reset_wm_override(dev):
    """ล้าง wm size/density ที่ถูกสั่งทับไว้ ให้กลับไปใช้ค่าของ MuMu เอง

    บอทรุ่นก่อนเคยสั่ง wm size 960x540 ทับ ทั้งที่จอของ MuMu เป็นแนวตั้ง
    (540x960 = จอเดียวกันแค่คนละแนว) ทำให้จอเพี้ยน - เจอ override เมื่อไหร่ล้างทิ้ง
    """
    _adb_out(dev, ["shell", "wm", "size", "reset"], timeout=25)
    _adb_out(dev, ["shell", "wm", "density", "reset"], timeout=25)
    print(f"[SCREEN] {dev} ล้าง wm size/density override แล้ว (กลับไปใช้ค่าของ MuMu)")


def wait_devices_boot(devs, timeout=180):
    """รอให้เครื่องที่รีไปบูตเสร็จ (sys.boot_completed = 1) ภายในเวลาที่กำหนด"""
    deadline = time.time() + timeout
    left = list(devs)
    while left and time.time() < deadline:
        for d in list(left):
            try:
                subprocess.run([adb_path, "connect", d], capture_output=True, timeout=10,
                               **({'creationflags': 0x08000000} if os.name == 'nt' else {}))
            except Exception:
                pass
            if "1" in _adb_out(d, ["shell", "getprop", "sys.boot_completed"], timeout=10):
                print(f"[SCREEN] {d} บูตเสร็จแล้ว")
                left.remove(d)
        if left:
            time.sleep(5)
    if left:
        print(f"[SCREEN] รอบูตไม่ครบ ({', '.join(left)}) - ไปต่อเลย")
    return not left


def kill_host_vpn():
    """ปิด Surfshark + Cloudflare WARP บนเครื่องหลักตอนเปิดบอท (ผู้ใช้สั่ง 2026-10-10: ไม่ใช้แล้ว)
    ดึงเน็ตทั้งเครื่องรวมอีมูไปวิ่งผ่าน VPN ซ้อนกับ VPN ในอีมู - + Radmin VPN - ไม่แตะ Tailscale (remote ใช้อยู่)
    config kill_host_vpn=0 ปิด"""
    if _direct_game_only() or not int(config.get("kill_host_vpn", 1) or 0) or os.name != "nt":
        return
    kw = {'creationflags': 0x08000000}
    def _q(args, t=20):
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=t, **kw)
        except Exception:
            return None
    for cli in ("warp-cli", r"C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe"):
        _q([cli, "disconnect"])
    _q(["powershell", "-NoProfile", "-Command",
        "Get-Service | Where-Object { $_.Name -match 'surfshark|cloudflarewarp|rvcontrolsvc|radmin' -or $_.DisplayName -match 'Surfshark|Cloudflare WARP|Radmin' } | "
        "ForEach-Object { Set-Service $_.Name -StartupType Manual -ErrorAction SilentlyContinue; Stop-Service $_.Name -Force -ErrorAction SilentlyContinue }"], 60)
    for exe in ("Surfshark.exe", "Surfshark.Service.exe", "SurfsharkService.exe", "Surfshark.AntivirusService.exe",
                "Cloudflare WARP.exe", "warp-svc.exe", "RvRvpnGui.exe", "RvControlSvc.exe"):
        _q(["taskkill", "/f", "/im", exe])
    # คืน DNS ให้ Windows: WARP/Surfshark ตั้ง DNS ชี้ไปที่ตัวมันเอง พอโดน kill แล้ว DNS ค้างชี้ไปที่ไม่มีคนตอบ
    # = ทั้งเครื่องหาชื่อเว็บไม่เจอ (getaddrinfo failed) -> รีเซ็ต DNS ทุกการ์ดเน็ตกลับเป็นอัตโนมัติ (DHCP) แล้วล้างแคช
    _q(["powershell", "-NoProfile", "-Command",
        "Get-NetAdapter | Where-Object Status -eq 'Up' | ForEach-Object { Set-DnsClientServerAddress -InterfaceIndex $_.ifIndex -ResetServerAddresses -ErrorAction SilentlyContinue }"], 60)
    _q(["ipconfig", "/flushdns"])
    # silenced: dead line noise - kill_host_vpn ยังทำงาน แค่ไม่ปริ้นว่าทำอะไร


def warn_host_vpn():
    """เตือนถ้ามี VPN เปิดบนเครื่องหลัก (diag 2026-10-10: WARP+Surfshark+Tailscale+Radmin เปิดพร้อมกัน ตอนที่จอ adb ตายเกือบหมด)
    ไม่ปิดให้เอง - RemoteFileManager อาจใช้ Tailscale/WARP ต่อกับ server"""
    if _direct_game_only():
        return
    try:
        r = subprocess.run(["tasklist"], capture_output=True, text=True, timeout=15,
                           **({'creationflags': 0x08000000} if os.name == 'nt' else {}))
        # ExpressVPN + Tailscale เป็นของที่ user เปิดเจตนา (ExpressVPN = exit IP, Tailscale = Remote Desktop)
        # เตือนเฉพาะตัวที่เราไม่ได้ใช้และแกว่งเน็ตอีมู (Surfshark/Radmin); WARP+Tailscale เงียบไป
        names = {"warp-svc.exe": "Cloudflare WARP", "Surfshark.exe": "Surfshark",
                 "RvRvpnGui.exe": "Radmin VPN"}
        on = sorted({v for k, v in names.items() if k.lower() in (r.stdout or "").lower()})
        if on:
            print(f"[WARN] VPN บนเครื่องหลักเปิดอยู่: {', '.join(on)} - ทำเน็ต/adb ของอีมูแกว่งได้ ถ้าไม่ได้ใช้ให้ปิดก่อนรันบอท")
    except Exception:
        pass


def revive_dead_screens():
    """จอที่ adb ใน MuMu ตาย (state=offline ทั้ง emulator-N และ 127.0.0.1:port) ต่อใหม่กี่รอบก็ไม่กลับ
    -> ตอนเปิดบอท สั่ง MuMuManager รีสตาร์ทเฉพาะจอนั้น รอบูต แล้วค่อยเริ่มงาน (config revive_offline_on_start=0 ปิด)
    diag 2026-10-10: 15 จอ ใช้ได้แค่ 4 จอ ที่เหลือ offline/ค้าง -> บอทได้ทำงานแค่ 4 จอ"""
    if not int(config.get("revive_offline_on_start", 1) or 0):
        return
    try:
        r = subprocess.run([adb_path, "devices"], capture_output=True, text=True, timeout=15,
                           **({'creationflags': 0x08000000} if os.name == 'nt' else {}))
    except Exception:
        return
    good, bad = set(), set()
    for line in (r.stdout or "").splitlines()[1:]:
        p = line.split()
        if len(p) < 2:
            continue
        idx = None
        try:
            if p[0].startswith("emulator-"):
                idx = (int(p[0].split("-")[1]) - 5554) // 2
            elif p[0].startswith("127.0.0.1:"):
                port = int(p[0].split(":")[1])
                if 5555 <= port <= 5755:
                    idx = (port - 5555) // 2
        except Exception:
            idx = None
        if idx is None:
            continue
        (good if p[1] == "device" else bad).add(idx)
    dead = sorted(bad - good)
    if not dead:
        return
    mgr = find_mumu_manager()
    if not mgr:
        print(f"[REVIVE] จอ adb ตาย {len(dead)} จอ (#{', #'.join(map(str, dead))}) แต่หา MuMuManager ไม่เจอ - ปิดเปิดจอเองใน MuMu")
        return
    print(f"[REVIVE] จอ adb ตาย {len(dead)} จอ (#{', #'.join(map(str, dead))}) - สั่ง MuMu รีสตาร์ทจอเหล่านี้...")
    for i in dead:
        try:
            _mumu_run_v(mgr, "control", i, "restart", timeout=120)
        except Exception as e:
            print(f"[REVIVE] รีสตาร์ทจอ #{i} ไม่สำเร็จ: {e}")
    time.sleep(15)
    wait_devices_boot([f"127.0.0.1:{5555 + 2 * i}" for i in dead], timeout=int(config.get("screen_boot_wait", 180)))
    connect_known_ports()


# =========================================================
# ตั้งค่าจอ MuMu ผ่าน MuMuManager — พอร์ตมาจากตัว remote ที่ใช้งานได้จริง
# (คีย์/รูปแบบคำสั่งอ้างอิงจาก `MuMuManager setting -v 0 -aw` ของ MuMu 12 / nx_main 5.27)
# =========================================================

_MUMU_VFLAGS = ("-v", "--vmindex")
_mumu_vflag = {"ok": None}      # จำ flag ที่เครื่องนี้รับได้ ครั้งต่อไปจะได้ยิงถูกตั้งแต่ครั้งแรก

MUMU_KEEPALIVE_KEY = "app_keptlive"   # "App running" (ตั้งค่า > Others) - ไม่ใช่ app_keptalive


def _run_hidden(args, timeout=30):
    """รันคำสั่งแบบไม่โผล่หน้าต่าง คืน (stdout_text, returncode)"""
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    r = subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)
    out = (r.stdout or b"").decode("utf-8", "ignore")
    if not out.strip():
        out = (r.stderr or b"").decode("utf-8", "ignore")
    return out, r.returncode


def _mumu_is_help(out):
    """MuMuManager พ่นหน้า help/error ออกมาแทนที่จะทำงานให้หรือเปล่า"""
    t = out or ""
    return ("OVERVIEW:" in t and "USAGE:" in t) or "error !!!" in t


def _mumu_vflag_order():
    ok = _mumu_vflag["ok"]
    if ok:
        return (ok,) + tuple(f for f in _MUMU_VFLAGS if f != ok)
    return _MUMU_VFLAGS


def _mumu_run_v(mgr, subcmd, vvalue, *rest, timeout=60):
    """เรียกคำสั่งที่ต้องระบุเลขจอ ลองทั้ง -v และ --vmindex

    MuMuManager บางเวอร์ชันไม่รู้จัก -v พอใส่ไปจะพ่นหน้า help ออกมาเฉย ๆ
    (คำสั่งไม่ทำงานแต่ rc=0 - เช็คแค่ returncode จะนึกว่าสำเร็จ)
    คืน (out, rc, flag ที่ใช้ได้ หรือ None ถ้าไม่มีอันไหนผ่าน)"""
    last_out, last_rc = "", -1
    for flag in _mumu_vflag_order():
        out, rc = _run_hidden([mgr, subcmd, flag, str(vvalue), *rest], timeout=timeout)
        if not _mumu_is_help(out):
            _mumu_vflag["ok"] = flag
            return out, rc, flag
        last_out, last_rc = out, rc
    return last_out, last_rc, None


def _mumu_json(out):
    """แกะ JSON ออกจากผลลัพธ์ MuMuManager (บางเครื่องมีข้อความนำหน้า/ต่อท้ายปนมา)"""
    if not out:
        return None
    text = out.strip().lstrip("﻿").strip("\x00")
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        return None
    start = min(starts)
    for end in sorted((text.rfind("}"), text.rfind("]")), reverse=True):
        if end > start:
            try:
                return json.loads(text[start:end + 1])
            except Exception:
                continue
    return None


def _mumu_entry_ok(v):
    """จอนี้มีอยู่จริงไหม (จอที่ไม่มีจะตอบ errcode -200)"""
    return isinstance(v, dict) and not v.get("errcode") and not v.get("errmsg")


def mumu_list_instances():
    """รายชื่อ instance ทั้งหมด คืน list ของ {"index", "name", "running"}"""
    mgr = find_mumu_manager()
    if not mgr:
        return []
    data = None
    for flag in _mumu_vflag_order():
        try:
            out, _rc = _run_hidden([mgr, "info", flag, "all"],
                                   timeout=int(config.get("mumu_info_timeout", 25)))
        except Exception:
            continue
        data = _mumu_json(out)
        if data is not None:
            _mumu_vflag["ok"] = flag
            break
    if data is None:
        return []
    if isinstance(data, dict) and ("index" in data or "name" in data) and not any(k.isdigit() for k in data.keys()):
        items = {str(data.get("index", 0)): data}
    elif isinstance(data, dict):
        items = data
    else:
        return []
    out_list = []
    for k, v in items.items():
        if not _mumu_entry_ok(v):
            continue
        idx = v.get("index", k)
        try:
            idx = int(idx)
        except Exception:
            pass
        running = bool(v.get("is_process_started") or v.get("is_android_started")
                       or str(v.get("player_state", "")).lower() in ("start_finished", "starting", "running"))
        out_list.append({"index": idx, "name": v.get("name") or f"MuMu-{idx}", "running": running})
    out_list.sort(key=lambda x: (isinstance(x["index"], str), x["index"]))
    return out_list


def _mumu_apply_kv(mgr, targets, kv, timeout=180):
    """สั่ง setting ชุด key/value เดียวให้ทุกจอใน targets

    ลองรวมเป็นคำสั่งเดียวก่อน (มีหลายสิบจอ ถ้าเปิดโปรเซสทีละจอจะช้ามาก)
    เวอร์ชันเก่าไม่รับหลายจอค่อยไล่ทีละจอ คืน (done_indices, errors)"""
    done, errors = [], []
    idxs = [str(x["index"]) for x in targets]
    bulk_ok = False
    try:
        out, rc, flag = _mumu_run_v(mgr, "setting", ",".join(idxs), *kv, timeout=timeout)
        if flag is not None and rc == 0:
            done = [x["index"] for x in targets]
            bulk_ok = True
        elif flag is not None:
            errors.append(f"ตั้งค่ารวมไม่ผ่าน ({' '.join((out or '').split())[:70]})")
    except Exception as e:
        errors.append(f"ตั้งค่ารวมไม่สำเร็จ: {e}")

    if not bulk_ok:
        for inst in targets:
            idx = inst["index"]
            try:
                out, rc, flag = _mumu_run_v(mgr, "setting", idx, *kv, timeout=60)
                if flag is None:
                    errors.append(f"จอ {idx}: ไม่รับคำสั่ง setting ({' '.join((out or '').split())[:60]})")
                elif rc != 0:
                    errors.append(f"จอ {idx}: ตั้งค่าไม่สำเร็จ ({' '.join((out or '').split())[:60]})")
                else:
                    done.append(idx)
            except Exception as e:
                errors.append(f"จอ {idx}: {e}")
    return done, errors


def _mumu_get_setting(mgr, idx, key):
    """อ่านค่า setting ตัวเดียวกลับมา (ใช้ยืนยันว่าที่สั่งไปติดจริง)"""
    try:
        out, _rc, flag = _mumu_run_v(mgr, "setting", idx, "-k", key, timeout=30)
        if flag is None:
            return None
        data = _mumu_json(out)
        if isinstance(data, dict):
            if key in data:
                return str(data[key])
            if "value" in data:
                return str(data["value"])
            for v in data.values():
                if isinstance(v, dict) and key in v:
                    return str(v[key])
        txt = " ".join((out or "").split())
        return txt[:60] or None
    except Exception:
        return None


def _mumu_get_all_settings(mgr, idx):
    """ดัมป์ setting ทั้งหมดของจอนั้น (setting -v idx -aw) คืน dict ว่างถ้าอ่านไม่ได้"""
    try:
        out, _rc, flag = _mumu_run_v(mgr, "setting", idx, "-aw", timeout=30)
        if flag is None:
            return {}
        data = _mumu_json(out)
        if isinstance(data, dict):
            if str(idx) in data and isinstance(data[str(idx)], dict):
                data = data[str(idx)]
            return {str(k): str(v) for k, v in data.items() if not isinstance(v, (dict, list))}
    except Exception:
        pass
    return {}


def _as_bool(v):
    """เปิด/ปิด, 1/0, true/false -> True/False ; ว่าง -> None (= ไม่แตะของเดิม)"""
    t = str(v if v is not None else "").strip().lower()
    if t == "":
        return None
    if t in ("1", "true", "yes", "on", "เปิด"):
        return True
    if t in ("0", "false", "no", "off", "ปิด"):
        return False
    return None


def _as_int(v):
    """เลขจำนวนเต็ม หรือ None ถ้าว่าง/ไม่ใช่เลข (= ไม่แตะของเดิม)"""
    try:
        t = str(v if v is not None else "").strip()
        return int(float(t)) if t else None
    except Exception:
        return None


def _as_renderer(v):
    """DirectX -> dx, Vulkan -> vk (ค่าที่ MuMuManager รับจริง) ; อย่างอื่น/ว่าง -> None"""
    t = str(v or "").strip().lower()
    if t in ("dx", "directx", "d3d"):
        return "dx"
    if t in ("vk", "vulkan"):
        return "vk"
    return None


def mumu_display_config():
    """ค่าที่ตั้งไว้ใน config -> dict (None = ปล่อยว่าง ไม่แตะของเดิม)"""
    return {
        "width": _as_int(config.get("screen_width", "")),
        "height": _as_int(config.get("screen_height", "")),
        "dpi": _as_int(config.get("screen_dpi", "")),
        "fps": _as_int(config.get("mumu_fps", "")),
        "cpu": _as_int(config.get("mumu_cpu", "")),
        "ram": _as_int(config.get("mumu_ram", "")),
        "root": _as_bool(config.get("mumu_root", "")),
        "renderer": _as_renderer(config.get("mumu_renderer", "")),
        "keepalive": _as_bool(config.get("mumu_app_running", "")),
    }


def _mumu_wanted_kv(c):
    """แปลง config เป็น (kv ของคำสั่งหลัก, dict {key: ค่าที่ต้องการ} ไว้เทียบกับของเดิม)

    ชื่อคีย์ตามที่ MuMuManager ตอบใน `setting -v 0 -aw`:
      resolution_mode / resolution_{width,height,dpi}.custom
      max_frame_rate / performance_mode / performance_{cpu,mem}.custom
      root_permission / app_keptlive   (renderer_mode ยิงแยกทีหลัง)"""
    kv, want = [], {}
    if c["width"] and c["height"] and c["dpi"]:
        want.update({"resolution_mode": "custom",
                     "resolution_width.custom": str(c["width"]),
                     "resolution_height.custom": str(c["height"]),
                     "resolution_dpi.custom": str(c["dpi"])})
    if c["fps"]:
        want["max_frame_rate"] = str(c["fps"])
    if c["cpu"] or c["ram"]:
        want["performance_mode"] = "custom"
        if c["cpu"]:
            want["performance_cpu.custom"] = str(c["cpu"])
        if c["ram"]:
            want["performance_mem.custom"] = str(c["ram"])
    if c["root"] is not None:
        want["root_permission"] = "true" if c["root"] else "false"
    if c["keepalive"] is not None:
        want[MUMU_KEEPALIVE_KEY] = "true" if c["keepalive"] else "false"
    for k, v in want.items():
        kv += ["-k", k, "-val", v]
    return kv, want


def _same_setting(cur, want):
    """ค่าเดิมกับค่าที่ต้องการถือว่าเท่ากันไหม

    MuMuManager คืนตัวเลขเป็นทศนิยม ("960.000000", "2.000000") เทียบเป็น string ตรง ๆ
    จะไม่มีวันตรงเลย -> ตั้งค่า+รีอีมูซ้ำทุกครั้งที่เปิดโปรแกรม
    """
    a, b = str(cur).strip(), str(want).strip()
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return a.lower() == b.lower()


def mumu_set_display(targets=None, restart=True):
    """ตั้งค่าจอ MuMu ตาม config — ความละเอียด / FPS / CPU / RAM / root / renderer / App running

    เขียนเฉพาะจอที่ค่ายังไม่ตรง (อ่านเทียบด้วย setting -aw ก่อน) แล้วรีสตาร์ท
    เฉพาะจอที่เปิดอยู่ จอที่ปิดอยู่ค่าจะมีผลเองตอนเปิดครั้งถัดไป
    คืน {"changed": [...], "restarted": [...], "errors": [...]}"""
    res = {"changed": [], "restarted": [], "errors": []}
    mgr = find_mumu_manager()
    if not mgr:
        res["errors"].append("หา MuMuManager.exe ไม่เจอ")
        return res

    insts = mumu_list_instances()
    if not insts:
        res["errors"].append("อ่านรายชื่อจอจาก MuMuManager ไม่ได้")
        return res
    if targets:
        want_idx = {str(i) for i in targets}
        insts = [x for x in insts if str(x["index"]) in want_idx]
    if not insts:
        return res

    c = mumu_display_config()
    kv, want = _mumu_wanted_kv(c)
    renderer = c["renderer"]
    if not kv and not renderer:
        return res     # ปล่อยว่างหมด = ไม่ต้องทำอะไร

    # จอไหนค่ายังไม่ตรงบ้าง (อ่านค่าไม่ได้ = ถือว่าไม่ตรง จะได้ตั้งให้แน่ ๆ)
    todo, todo_renderer = [], []
    for inst in insts:
        cur = _mumu_get_all_settings(mgr, inst["index"])
        if want:
            if not cur or any(not _same_setting(cur.get(k, ""), v) for k, v in want.items()):
                todo.append(inst)
        if renderer:
            cur_r = cur.get("renderer_mode") if cur else _mumu_get_setting(mgr, inst["index"], "renderer_mode")
            if not cur_r or renderer not in str(cur_r).lower():
                todo_renderer.append(inst)

    if kv and todo:
        done, errs = _mumu_apply_kv(mgr, todo, kv)
        res["changed"] += done
        res["errors"] += errs
        if c["keepalive"] is not None and done:
            cur = _mumu_get_setting(mgr, todo[0]["index"], MUMU_KEEPALIVE_KEY)
            want_v = "true" if c["keepalive"] else "false"
            if cur and len(cur) <= 12 and cur.strip().lower() != want_v:
                res["errors"].append(f"App running: สั่ง '{want_v}' แต่จออ่านค่าได้เป็น '{cur}' "
                                     f"— key '{MUMU_KEEPALIVE_KEY}' อาจไม่ตรงกับ MuMu เวอร์ชันนี้")

    # renderer ยิงเป็นคำสั่งแยก - ถ้า key ไม่ตรงเวอร์ชันจะได้ไม่ทำค่าอื่นพังไปด้วย
    if renderer and todo_renderer:
        rdone, rerrs = _mumu_apply_kv(mgr, todo_renderer, ["-k", "renderer_mode", "-val", renderer])
        res["errors"] += ["renderer: " + e for e in rerrs]
        if rdone:
            res["changed"] += [i for i in rdone if i not in res["changed"]]
            cur = _mumu_get_setting(mgr, todo_renderer[0]["index"], "renderer_mode")
            if cur and renderer not in str(cur).lower() and len(cur) <= 12:
                res["errors"].append(f"renderer: สั่ง '{renderer}' แต่จออ่านค่าได้เป็น '{cur}' "
                                     f"— key/ค่าอาจไม่ตรงกับ MuMu เวอร์ชันนี้")

    if res["changed"]:
        parts = []
        if c["width"] and c["height"] and c["dpi"]:
            parts.append(f"{c['width']}x{c['height']} dpi {c['dpi']}")
        if c["fps"]:
            parts.append(f"{c['fps']} FPS")
        if c["cpu"]:
            parts.append(f"CPU {c['cpu']} core")
        if c["ram"]:
            parts.append(f"RAM {c['ram']} GB")
        if c["root"] is not None:
            parts.append("เปิด root" if c["root"] else "ปิด root")
        if c["keepalive"] is not None:
            parts.append("เปิด App running" if c["keepalive"] else "ปิด App running")
        if renderer:
            parts.append("Vulkan" if renderer == "vk" else "DirectX")
        print(f"[SCREEN] ตั้งค่า MuMu {len(set(res['changed']))} จอ: {', '.join(parts)}")

    # รีเฉพาะจอที่เปิดอยู่และเพิ่งถูกตั้งค่า
    if restart and res["changed"]:
        run_idxs = [x["index"] for x in insts if x.get("running") and x["index"] in res["changed"]]
        if run_idxs:
            csv = ",".join(str(i) for i in run_idxs)
            try:
                _out, rc, flag = _mumu_run_v(mgr, "control", csv, "restart", timeout=180)
                if flag is not None and rc == 0:
                    res["restarted"] = list(run_idxs)
                else:
                    for i in run_idxs:
                        _o, rc2, fl2 = _mumu_run_v(mgr, "control", i, "restart", timeout=60)
                        if fl2 is not None and rc2 == 0:
                            res["restarted"].append(i)
            except Exception as e:
                res["errors"].append(f"รีสตาร์ทไม่สำเร็จ: {e}")
            print(f"[SCREEN] รีสตาร์ท {len(res['restarted'])} จอให้ค่าใหม่มีผล")
    for e in res["errors"]:
        print(f"[SCREEN] ! {e}")
    return res


def apply_display_to_all_devices(devices=None):
    """Apply the current display profile to all connected MuMu devices in one batch.

    This is the safe equivalent of 'auto apply to all devices': it uses the existing MuMuManager
    settings API, then restarts only the devices that actually changed. It does not delete game data.
    """
    if devices is None:
        devices = get_connected_devices()
    if not devices:
        return {"changed": [], "restarted": [], "errors": ["No connected devices"]}
    try:
        result = mumu_set_display(targets=None, restart=bool(config.get("screen_restart_mumu", 1)))
        if result.get("changed"):
            print(f"[SCREEN] auto apply to all devices: {len(set(result['changed']))} device(s) updated")
        return result
    except Exception as e:
        print(f"[SCREEN] apply_display_to_all_devices failed: {e}")
        return {"changed": [], "restarted": [], "errors": [str(e)]}


def ensure_screen_resolution(devices):
    """ตั้งค่าจอ MuMu ให้ตรง config ก่อนเริ่มงาน คืน True ถ้ามีการรีจอ (= ควรรันตัวเองใหม่)

    ทำแบบเดียวกับตัว remote เป๊ะ ๆ คือ **ตั้งผ่าน MuMuManager อย่างเดียว**
    ไม่ไปสั่ง wm size/density ทับ เพราะ:
      - จอของ MuMu เป็นแนวตั้ง (adb รายงาน 540x960) ส่วนเกมหมุนเป็นแนวนอนเอง
        540x960 กับ 960x540 = จอเดียวกัน คนละแนวเท่านั้น
      - สั่ง wm size ทับ = จอเพี้ยนทั้งเครื่อง (บั๊กของรุ่นก่อน) เจอ override เมื่อไหร่ล้างทิ้ง
    """
    if not config.get("screen_check", 1):
        return False

    if bool(config.get("screen_auto_apply_all", 1)):
        apply_display_to_all_devices(devices)

    # 0) ล้างร่องรอย wm override ที่รุ่นก่อนเคยสั่งทับไว้
    if config.get("screen_clear_wm_override", 1):
        for dev in devices:
            cur = get_device_screen(dev)
            if cur and cur["override"]:
                reset_wm_override(dev)

    # 1) ตั้งค่าฝั่ง MuMuManager (ความละเอียด/FPS/CPU/RAM/root/renderer/App running)
    restarted = []
    try:
        r = mumu_set_display(restart=bool(config.get("screen_restart_mumu", 1)))
        restarted = r["restarted"]
    except Exception as e:
        print(f"[SCREEN] ตั้งค่า MuMu ไม่สำเร็จ: {e}")
        return False

    if not restarted:
        # ไม่ได้รีจอไหนเลย = ค่าตรงอยู่แล้ว หรือแก้เฉพาะจอที่ปิดอยู่ (มีผลตอนเปิดเอง)
        _report_screen_mismatch(devices)
        return False

    print(f"[SCREEN] รอจอที่รีสตาร์ท {len(restarted)} จอ บูตกลับมา...")
    time.sleep(8)
    connect_known_ports()
    wait_devices_boot(devices, timeout=int(config.get("screen_boot_wait", 180)))
    return True


def _report_screen_mismatch(devices):
    """เตือนเฉย ๆ ถ้าจอที่ Android เห็นยังไม่ใช่ขนาดที่ตั้งไว้ (ไม่แตะอะไรทั้งนั้น)

    เทียบแบบไม่สนแนวจอ: 540x960 ถือว่าตรงกับ 960x540
    """
    c = mumu_display_config()
    if not (c["width"] and c["height"] and c["dpi"]):
        return
    want = tuple(sorted((c["width"], c["height"])))
    for dev in devices:
        cur = get_device_screen(dev)
        if not cur:
            continue
        got = tuple(sorted(cur["size"]))
        if got != want or cur["dpi"] != c["dpi"]:
            print(f"[SCREEN] {dev} จอ {cur['size'][0]}x{cur['size'][1]} dpi {cur['dpi']} "
                  f"ยังไม่ตรงกับที่ตั้งไว้ ({c['width']}x{c['height']} dpi {c['dpi']}) "
                  f"- ลองปิด/เปิดจอนี้ใน MuMu ใหม่อีกที")


def relaunch_self(reason=""):
    """รันสคริปต์ตัวเองใหม่ (หลังตั้งจอ+รีอีมู) กันลูปด้วยตัวนับใน env"""
    if not config.get("screen_auto_relaunch", 1):
        print("[SCREEN] screen_auto_relaunch=0 - ไม่รันใหม่ ไปต่อเลย")
        return False
    rounds = int(os.environ.get("LGR_SCREEN_FIX_ROUND", "0"))
    if rounds >= int(config.get("screen_max_relaunch", 2)):
        print("[SCREEN] ตั้งจอ+รันใหม่ครบจำนวนรอบแล้ว ยังไม่ตรงอีก - ไปต่อเลย")
        return False
    os.environ["LGR_SCREEN_FIX_ROUND"] = str(rounds + 1)
    print(f"[SCREEN] {reason} -> รันโปรแกรมใหม่ (รอบที่ {rounds + 1})")
    sys.stdout.flush()
    try:
        script = os.path.abspath(__file__)
        # ห้ามใช้ os.execv บน Windows: มันเอา argv ไปต่อเป็นสตริงเดียวแล้ว
        # path ที่มีช่องว่าง ("C:\Program Files\Python311\python.exe") จะโดนตัดกลางคัน
        # -> "C:\Program: can't open file ..." (บั๊กที่เจอ) ใช้ Popen เปิดโปรเซสใหม่แทน
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen([sys.executable, script] + sys.argv[1:],
                         cwd=os.path.dirname(script), env=os.environ.copy(), **kwargs)
    except Exception as e:
        print(f"[SCREEN] รันใหม่ไม่สำเร็จ: {e} - ไปต่อด้วยโปรเซสเดิม")
        return False
    return True


def connect_known_ports(restart_server=True):
    """Auto-scan ALL emulator ports, connect everything that responds"""
    try:
        if restart_server:
            # Kill & start adb server
            subprocess.run([adb_path, "kill-server"], capture_output=True, timeout=3)
            time.sleep(0.1)
            subprocess.run([adb_path, "start-server"], capture_output=True, timeout=3)
            time.sleep(0.5)

        # สแกนพอร์ตคี่ตั้งแต่ 5555-5755 (รองรับ 100 จอ MuMu)
        ports = list(range(5555, 5756, 2))  # [5555, 5557, 5559, ..., 5755]

        print(f"\n--- [ADB] Auto-scanning {len(ports)} ports (5555-5755 odd) ---")
        
        connected = []
        
        def try_connect_port(port):
            """ยิงเชื่อมต่อทีละพอร์ต"""
            try:
                addr = f"127.0.0.1:{port}"
                result = subprocess.run(
                    [adb_path, "connect", addr],
                    capture_output=True, timeout=1, text=True
                )
                out = result.stdout.lower()
                if ("connected" in out or "already connected" in out) and "cannot" not in out:
                    return addr
            except Exception:
                pass
            return None

        # ยิงเชื่อมต่อพร้อมกัน
        with concurrent.futures.ThreadPoolExecutor(max_workers=50) as executor:
            futures = {executor.submit(try_connect_port, p): p for p in ports}
            for future in concurrent.futures.as_completed(futures):
                result = future.result()
                if result:
                    connected.append(result)
        
        if connected:
            print(f"[ADB] Port scan found {len(connected)} device(s): {', '.join(sorted(connected))}")
        else:
            print("[ADB] Port scan found no devices.")
                
        print("--- Scan Complete ---\n")
    except Exception as e:
        print(f"[ADB] Port scan error: {e}")


def _device_adb_port(device_id):
    """Map `emulator-5556` or `127.0.0.1:5557` to the odd ADB port number for deduplication."""
    if not device_id:
        return None
    try:
        if device_id.startswith("emulator-"):
            return int(device_id.replace("emulator-", "")) + 1
        if device_id.startswith("127.0.0.1:"):
            return int(device_id.split(":", 1)[1])
    except ValueError:
        return None
    return None


def _read_vm_boot_id(dev):
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    for _ in range(2):
        try:
            r = subprocess.run(
                [adb_path, "-s", dev, "shell", "cat", "/proc/sys/kernel/random/boot_id"],
                capture_output=True, text=True, timeout=5, **kw
            )
            bid = (r.stdout or "").strip()
            if bid and len(bid) >= 16:
                return bid
        except Exception:
            pass
    return None


def _parse_online_adb_devices():
    result = subprocess.run([adb_path, "devices"], capture_output=True, text=True, timeout=10)
    raw = []
    for line in result.stdout.strip().split("\n")[1:]:
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == "device":
            raw.append(parts[0])
    return raw


def get_connected_devices():
    """ดึงรายชื่อ devices แบบเลือกใช้รูปแบบเดียวทั้งชุด (100% emulator-* หรือ 100% 127.0.0.1:*) และกรองตัวซ้ำด้วย boot_id + port"""
    try:
        raw_devices = _parse_online_adb_devices()
        if not raw_devices:
            return []

        emu_list = [d for d in raw_devices if d.startswith("emulator-")]
        tcp_list = [d for d in raw_devices if d.startswith("127.0.0.1:")]
        other_list = [d for d in raw_devices if d not in emu_list and d not in tcp_list]

        boot_map = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(raw_devices))) as ex:
            futs = {ex.submit(_read_vm_boot_id, d): d for d in raw_devices}
            for f, d in futs.items():
                boot_map[d] = f.result()

        emu_boots = {boot_map[d] for d in emu_list if boot_map.get(d)}
        emu_ports = {p for p in (_device_adb_port(d) for d in emu_list) if p is not None}

        orphan_tcp = [
            d for d in tcp_list
            if (_device_adb_port(d) not in emu_ports)
            and (not boot_map.get(d) or boot_map[d] not in emu_boots)
        ]

        # กรณี A: emulator-* ครอบทุก VM จริงครบหมดแล้ว -> ใช้เฉพาะ emulator-* รูปแบบเดียวล้วน!
        if emu_list and not orphan_tcp:
            return sorted(emu_list + other_list, key=lambda d: (_device_adb_port(d) or 999999, d))

        # กรณี B: มี VM จริงที่อยู่บน 127.0.0.1:* -> เชื่อม 127.0.0.1:<even+1> ให้ emulator-<even> ทุกตัว
        # เพื่อให้ทุกจอใช้รูปแบบ 127.0.0.1:* เหมือนกันหมด (ไม่ปน emulator-* + 127.0.0.1:*) และกรองซ้ำด้วย boot_id!
        if emu_list and tcp_list:
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            need_ports = [
                _device_adb_port(d) for d in emu_list
                if _device_adb_port(d) is not None
                and f"127.0.0.1:{_device_adb_port(d)}" not in tcp_list
            ]
            if need_ports:
                def _conn(p):
                    try:
                        subprocess.run([adb_path, "connect", f"127.0.0.1:{p}"], capture_output=True, timeout=2.5, **kw)
                    except Exception:
                        pass
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(need_ports))) as ex:
                    list(ex.map(_conn, need_ports))
                raw_devices = _parse_online_adb_devices()
                emu_list = [d for d in raw_devices if d.startswith("emulator-")]
                tcp_list = [d for d in raw_devices if d.startswith("127.0.0.1:")]
                other_list = [d for d in raw_devices if d not in emu_list and d not in tcp_list]
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(raw_devices))) as ex:
                    futs = {ex.submit(_read_vm_boot_id, d): d for d in raw_devices if d not in boot_map}
                    for f, d in futs.items():
                        boot_map[d] = f.result()

        def _tcp_sort(d):
            p = _device_adb_port(d) or 999999
            return (0 if p < 10000 else 1, p, d)

        chosen = []
        seen_boots = set()
        seen_ports = set()

        for d in sorted(tcp_list, key=_tcp_sort):
            bid = boot_map.get(d)
            p = _device_adb_port(d)
            if bid and bid in seen_boots:
                continue
            if p is not None and p in seen_ports:
                continue
            if bid:
                seen_boots.add(bid)
            if p is not None:
                seen_ports.add(p)
            chosen.append(d)

        for d in sorted(emu_list, key=lambda x: (_device_adb_port(x) or 999999, x)):
            bid = boot_map.get(d)
            p = _device_adb_port(d)
            if bid and bid in seen_boots:
                continue
            if p is not None and p in seen_ports:
                continue
            if bid:
                seen_boots.add(bid)
            if p is not None:
                seen_ports.add(p)
            chosen.append(d)

        for d in other_list:
            if d not in chosen:
                chosen.append(d)

        return sorted(chosen, key=lambda d: (_device_adb_port(d) or 999999, d))
    except Exception as e:
        print(f"[ERR] get_connected_devices: {e}")
        return []


class DeviceLogTee:
    """เก็บ log ลงไฟล์ .txt แยกราย device (logs/<device>.txt) + รวมทั้งหมดใน logs/all.txt

    ครอบ stdout/stderr เดิม: คอนโซล/GUI เห็นเหมือนเดิมทุกประการ แค่จดลงไฟล์เพิ่ม
    ระบุ device จาก thread ที่พิมพ์ (RangerGearBot มี device_id) เป็นหลัก
    ถ้าพิมพ์จาก thread อื่นจะดู prefix [127.0.0.1:xxxx] / [emulator-xxxx] แทน
    ไฟล์เกิน 20MB สลับไปเป็น .old.txt กันโตไม่จำกัด
    """

    MAX_BYTES = 20 * 1024 * 1024

    def __init__(self, real):
        self.real = real
        self.lock = threading.Lock()
        self.bufs = {}
        self.dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
        try:
            os.makedirs(self.dir, exist_ok=True)
        except Exception:
            pass

    def write(self, text):
        try:
            self.real.write(text)
        except Exception:
            pass
        try:
            tid = threading.get_ident()
            buf = self.bufs.get(tid, "") + str(text)
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                self._emit(line.rstrip("\r"))
            self.bufs[tid] = buf
        except Exception:
            pass
        return len(text) if isinstance(text, str) else 0

    def _emit(self, line):
        if not line.strip():
            return
        dev = getattr(threading.current_thread(), "device_id", None)
        if not dev and (line.startswith("[127.0.0.1:") or line.startswith("[emulator-")):
            end = line.find("]")
            if end > 1:
                dev = line[1:end]
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with self.lock:
            self._append("all", stamp, line)
            if dev:
                self._append(str(dev).replace(":", "_"), stamp, line)

    def _append(self, name, stamp, line):
        try:
            path = os.path.join(self.dir, f"{name}.txt")
            try:
                if os.path.getsize(path) > self.MAX_BYTES:
                    old = os.path.join(self.dir, f"{name}.old.txt")
                    if os.path.exists(old):
                        os.remove(old)
                    os.rename(path, old)
            except OSError:
                pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {line}\n")
        except Exception:
            pass

    def flush(self):
        try:
            self.real.flush()
        except Exception:
            pass

    def isatty(self):
        try:
            return self.real.isatty()
        except Exception:
            return False


_imgsearch_err_seen = set()

_IMG_SEARCH_CACHE = {}


def _imread_unicode(path, flag=cv2.IMREAD_COLOR):
    """อ่านรูปผ่าน numpy.fromfile + cv2.imdecode รองรับ path ภาษาไทยบน Windows และไม่พ่น cv::findDecoder WARN"""
    try:
        if not path or not os.path.isfile(path):
            return None
        buf = np.fromfile(path, dtype=np.uint8)
        if buf.size == 0:
            return None
        return cv2.imdecode(buf, flag)
    except Exception:
        return None


def ImgSearchADB(adb_img, find_img_path, threshold=0.95, method=cv2.TM_CCOEFF_NORMED):
    """หา template บนภาพจอ คืน list จุดกึ่งกลาง เรียงจากคะแนนมากไปน้อย

    ส่วนคัดจุดเขียนใหม่ด้วย numpy ล้วน - เดิมใช้ cv2.groupRectangles ซึ่งพังเงียบ
    บน OpenCV/numpy บางเวอร์ชัน (อาการ: คะแนน match ถึงเกณฑ์แต่คืนค่าว่างตลอด
    เพราะ except กลืน error) และถ้ามี error จริงจะ print ให้เห็นครั้งแรกเสมอ
    """
    try:
        if adb_img is None:
            return []
        if find_img_path not in _IMG_SEARCH_CACHE:
            full_path = find_img_path
            if not os.path.isabs(full_path):
                full_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), full_path)
            full_path = os.path.normpath(full_path)
            if not os.path.isfile(full_path):
                _root, _ext = os.path.splitext(full_path)
                _alt = _root + (".bmp" if _ext.lower() == ".png" else ".png")
                if os.path.isfile(_alt):
                    full_path = _alt
            _IMG_SEARCH_CACHE[find_img_path] = _imread_unicode(full_path, cv2.IMREAD_COLOR)
        find_img = _IMG_SEARCH_CACHE.get(find_img_path)
        if find_img is None:
            return []
        h, w = find_img.shape[:2]
        result = cv2.matchTemplate(adb_img, find_img, method)
        points = []
        for _ in range(10):  # เก็บสูงสุด 10 จุดต่อรูป เกินพอสำหรับทุกจุดที่ใช้งาน
            idx = int(np.argmax(result))
            y, x = divmod(idx, result.shape[1])
            if float(result[y, x]) < threshold:
                break
            points.append((int(x) + w // 2, int(y) + h // 2))
            # ลบบริเวณรอบจุดที่เจอ (ขนาดเท่า template) กันนับจุดเดิมซ้ำ
            y0 = max(0, y - h // 2)
            x0 = max(0, x - w // 2)
            result[y0:y + h // 2 + 1, x0:x + w // 2 + 1] = -2.0
        return points
    except Exception as e:
        key = f"{find_img_path}:{type(e).__name__}"
        if key not in _imgsearch_err_seen:
            _imgsearch_err_seen.add(key)
            print(f"[ImgSearchADB] ERROR {find_img_path}: {type(e).__name__}: {e}")
        return []


_REQUIRED_IMG_MARKERS = (
    "img/event.png",
    "img/stoplogin.png",
    "img/alert2.png",
    "img/fixok.png",
    "img/fixokk.png",
    "img/refresh.png",
    "img/check.png",
    "img/cancel.png",
    "img/gacha.png",
    "img/misson.png",
    "img/box1.png",
    "img/gachaslot.png",
    "img/gachaslotv2.png",
    "img/gachaslotnew2.png",
    "img/gachaslotnew3.png",
)
_LAST_IMG_HEAL_TS = 0.0


def _ensure_img_assets_present():
    """ตรวจสอบว่าโฟลเดอร์ img/ มีรูปหลักครบหรือไม่ (แก้ปัญหา autoupdate ลบ/ข้ามโฟลเดอร์ img/ จนบอทตาบอดไม่กดอะไรเลย)
    ถ้าหายไป จะกู้คืนจากโฟลเดอร์ข้างเคียงในเครื่องก่อน แล้วค่อยดึงเฉพาะโฟลเดอร์ img/ จาก GitHub อัตโนมัติ"""
    global _LAST_IMG_HEAL_TS
    import shutil as _shutil
    import tempfile as _tmpf
    import time as _t
    import zipfile as _zf

    base_dir = os.path.dirname(os.path.abspath(__file__))
    missing = [m for m in _REQUIRED_IMG_MARKERS if not os.path.isfile(os.path.join(base_dir, m))]
    if not missing:
        return True

    now = _t.time()
    if now - _LAST_IMG_HEAL_TS < 20.0:
        return False
    _LAST_IMG_HEAL_TS = now

    print(f"[AUTO-HEAL] ⚠️ พบว่าไฟล์รูปหายไป ({len(missing)} รูป เช่น {missing[0]}) -> กำลังกู้คืนโฟลเดอร์ img/ อัตโนมัติ...")
    target_img_dir = os.path.join(base_dir, "img")
    os.makedirs(target_img_dir, exist_ok=True)

    # 1) ลองกู้จากโฟลเดอร์ข้างเคียงในเครื่องก่อน (เร็ว 0.1s ไม่ต้องง้อเน็ต)
    home = os.path.expanduser("~")
    donor_candidates = [
        os.path.join(base_dir, "main", "img"),
        os.path.join(os.path.dirname(base_dir), "main", "img"),
        os.path.join(os.path.dirname(base_dir), "img"),
        os.path.join(home, "Desktop", "main", "img"),
        os.path.join(home, "Desktop", "pes", "img"),
        os.path.join(home, "Downloads", "main", "img"),
    ]
    local_restored = 0
    for donor in donor_candidates:
        try:
            if not os.path.isdir(donor):
                continue
            if os.path.normcase(os.path.abspath(donor)) == os.path.normcase(os.path.abspath(target_img_dir)):
                continue
            if not os.path.isfile(os.path.join(donor, "event.png")):
                continue
            for root, _dirs, files in os.walk(donor):
                rel_dir = os.path.relpath(root, donor)
                dst_dir = target_img_dir if rel_dir == "." else os.path.join(target_img_dir, rel_dir)
                os.makedirs(dst_dir, exist_ok=True)
                for fn in files:
                    dst_f = os.path.join(dst_dir, fn)
                    if not os.path.isfile(dst_f):
                        _shutil.copy2(os.path.join(root, fn), dst_f)
                        local_restored += 1
        except Exception:
            pass

    missing = [m for m in _REQUIRED_IMG_MARKERS if not os.path.isfile(os.path.join(base_dir, m))]
    if not missing:
        _IMG_SEARCH_CACHE.clear()
        _MULTISCALE_IMG_CACHE.clear()
        print(f"[AUTO-HEAL] ✓ กู้คืนโฟลเดอร์ img/ จากในเครื่องสำเร็จ (+{local_restored} ไฟล์)")
        return True

    # 2) ดึงโฟลเดอร์ img/ ล่าสุดจาก GitHub zip อัตโนมัติ
    urls = (
        "https://codeload.github.com/leokungYT/main/zip/refs/heads/main",
        "https://github.com/leokungYT/main/archive/refs/heads/main.zip",
    )
    tmp_zip = os.path.join(_tmpf.gettempdir(), f"lgr_img_heal_{os.getpid()}.zip")
    downloaded = False
    for url in urls:
        try:
            import ssl as _ssl
            import urllib.request as _ur
            ctx = _ssl._create_unverified_context()
            req = _ur.Request(url, headers={"User-Agent": "Mozilla/5.0 LGR-AutoHeal"})
            with _ur.urlopen(req, timeout=45, context=ctx) as resp, open(tmp_zip, "wb") as fw:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fw.write(chunk)
            if os.path.isfile(tmp_zip) and os.path.getsize(tmp_zip) > 50000:
                downloaded = True
                break
        except Exception as _e:
            print(f"[AUTO-HEAL] urllib download skip ({url}): {_e}")

    if not downloaded:
        for url in urls:
            try:
                _kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
                subprocess.run(
                    ["curl", "-k", "-L", "--connect-timeout", "15", "--max-time", "60", url, "-o", tmp_zip],
                    capture_output=True, timeout=65, check=False, **_kw,
                )
                if os.path.isfile(tmp_zip) and os.path.getsize(tmp_zip) > 50000:
                    downloaded = True
                    break
            except Exception:
                pass

    restored = 0
    if downloaded:
        try:
            force_overwrite = {"img/gachaslotnew2.png", "img/gachaslotnew3.png"}
            with _zf.ZipFile(tmp_zip, "r") as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    norm_name = info.filename.replace("\\", "/")
                    parts = norm_name.split("/", 1)
                    if len(parts) < 2:
                        continue
                    rel_path = parts[1]
                    if not rel_path.startswith("img/"):
                        continue
                    dst_path = os.path.join(base_dir, *rel_path.split("/"))
                    if os.path.isfile(dst_path) and rel_path not in force_overwrite:
                        continue
                    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
                    with zf.open(info, "r") as src_f, open(dst_path, "wb") as dst_f:
                        _shutil.copyfileobj(src_f, dst_f)
                    restored += 1
        except Exception as _ze:
            print(f"[AUTO-HEAL] แตกไฟล์ img/ ไม่สำเร็จ: {_ze}")
    try:
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)
    except OSError:
        pass

    _IMG_SEARCH_CACHE.clear()
    _MULTISCALE_IMG_CACHE.clear()
    still_missing = [m for m in _REQUIRED_IMG_MARKERS if not os.path.isfile(os.path.join(base_dir, m))]
    if not still_missing:
        print(f"[AUTO-HEAL] ✓ กู้คืนโฟลเดอร์ img/ จาก GitHub สำเร็จ (+{restored} ไฟล์) พร้อมทำงานต่อทันที!")
        return True
    print(f"[AUTO-HEAL] ❌ ยังขาดไฟล์รูป {len(still_missing)} ไฟล์ (เช่น {still_missing[0]}) กรุณาเช็คอินเทอร์เน็ตแล้วรัน UPDATE.bat")
    return False


_MULTISCALE_IMG_CACHE = {}
_MULTISCALE_FACTORS = (0.61, 0.58, 0.64, 0.54, 0.68, 0.75, 0.85, 0.50, 1.15, 1.25, 1.33, 1.50, 1.64)


def ImgSearchMultiScale(adb_img, find_img_path, threshold=0.80):
    """ค้นหา template บนเฟรม 960x540 โดยลอง 1.0x ก่อน แล้วไล่หลายสเกลอัตโนมัติ
    (แก้ปัญหารูปที่ครอปจากหน้าต่างอีมู 1280x720 / 1600x900 / 1920x1080 ไม่ตรงสเกล 960x540)
    คืน (points, best_score, best_scale)"""
    if adb_img is None:
        return [], 0.0, 1.0
    pts = ImgSearchADB(adb_img, find_img_path, threshold=threshold)
    base_tmpl = _IMG_SEARCH_CACHE.get(find_img_path)
    best_score = 0.0
    best_scale = 1.0
    best_pt = None
    sh, sw = adb_img.shape[:2]
    if base_tmpl is not None:
        th, tw = base_tmpl.shape[:2]
        if th <= sh and tw <= sw:
            try:
                _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(adb_img, base_tmpl, cv2.TM_CCOEFF_NORMED))
                best_score = float(mx)
                best_pt = (int(loc[0]) + tw // 2, int(loc[1]) + th // 2)
            except Exception:
                pass
    if pts:
        return pts, max(best_score, threshold), 1.0
    if base_tmpl is None:
        return [], 0.0, 1.0
    bh, bw = base_tmpl.shape[:2]
    for sc in _MULTISCALE_FACTORS:
        nw = max(8, int(round(bw * sc)))
        nh = max(8, int(round(bh * sc)))
        if nh > sh or nw > sw:
            continue
        ck = (find_img_path, nw, nh)
        rt = _MULTISCALE_IMG_CACHE.get(ck)
        if rt is None:
            rt = cv2.resize(base_tmpl, (nw, nh), interpolation=cv2.INTER_AREA if sc < 1.0 else cv2.INTER_CUBIC)
            _MULTISCALE_IMG_CACHE[ck] = rt
        try:
            _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(adb_img, rt, cv2.TM_CCOEFF_NORMED))
            val = float(mx)
            if val > best_score:
                best_score = val
                best_scale = sc
                best_pt = (int(loc[0]) + nw // 2, int(loc[1]) + nh // 2)
        except Exception:
            pass
    if best_pt is not None and best_score >= threshold:
        return [best_pt], best_score, best_scale
    return [], best_score, best_scale

class NetworkMonitor:
    def __init__(self):
        self.last_check = time.time()
        self.check_interval = 10
        
    def check_network(self, bot, adb_img):
        current_time = time.time()
        if current_time - self.last_check >= self.check_interval:
            # Note: bot here is the RangerGearBot instance
            fixnet_pos = ImgSearchADB(adb_img, 'img/fixnet.png')
            if fixnet_pos:
                print(f"[{bot.device_id}] พบปัญหาการเชื่อมต่อ (fixnet.png)")
                bot.tap(fixnet_pos[0][0], fixnet_pos[0][1])
                time.sleep(1)
                return True
            self.last_check = current_time
        return False

def check_critical_errors(bot, adb_img, context=""):
    """
    ตรวจสอบ fixid.png, fixunkown.png, apple.png
    """
    try:
        # ตรวจสอบ fixid.png
        fixid_pos = ImgSearchADB(adb_img, 'img/fixid.png')
        if fixid_pos:
            print(f"[{bot.device_id}] ⚠️ Found fixid.png in {context}!")
            bot.backup_to_backupxml()
            bot.clear_and_restart()
            time.sleep(6)
            return "fixid"
        
        # ตรวจสอบ fixunkown.png
        fixunkown_pos = ImgSearchADB(adb_img, 'img/fixunkown.png')
        if fixunkown_pos:
            print(f"[{bot.device_id}] ⚠️ Found fixunkown.png in {context}!")
            bot.backup_to_backupxml()
            bot.clear_and_restart()
            time.sleep(6)
            return "fixunkown"
        
        # ตรวจสอบ apple.png
        apple_pos = ImgSearchADB(adb_img, 'img/apple.png')
        if apple_pos:
            print(f"[{bot.device_id}] ⚠️ Found apple.png in {context}!")
            bot.backup_failed_login()
            bot.clear_and_restart()
            time.sleep(6)
            return "apple"
            
        # ตรวจสอบ fixnet1.png / fixnet.png (ปัญหาเน็ตหลุดเด้งป๊อปอัพ)
        fixnet_pos = ImgSearchADB(adb_img, 'img/fixnet1.png') or ImgSearchADB(adb_img, 'img/fixnet.png')
        if fixnet_pos:
            print(f"[{bot.device_id}] 📶 พบปัญหาการเชื่อมต่อ (fixnet1/fixnet) ใน {context} - กด OK/RETRY...")
            bot.tap(fixnet_pos[0][0], fixnet_pos[0][1])
            if hasattr(bot, "_maybe_rotate_on_net_popup"):
                bot._maybe_rotate_on_net_popup(f"fixnet1-{context}")
            time.sleep(1)
            # return None เพื่อให้ลูปทำงานปกติต่อไป (แค่กดป๊อปอัพทิ้ง ไม่สลับยกแผง)
        
        return None
    except Exception as e:
        print(f"[ERROR] check_critical_errors: {e}")
        return None

def load_hero_mapping():
    try:
        # Access global config
        hero_mapping = config.get('HERO_MAPPING', {})
        if not hero_mapping:
            return {
                'heroo1.png': 'Denji',
                'heroo2.png': 'DenjiU',
                'heroo3.png': 'Power',
                'heroo4.png': 'PowerU'
            }
        
        converted_mapping = {}
        for key, value in hero_mapping.items():
            disp, en = _parse_hero_mapping_entry(value, key)
            if not en:
                continue
            if key.startswith("gachahero") and key[9:].isdigit():
                converted_mapping[f"heroo{key[9:]}.png"] = disp
            else: converted_mapping[key] = disp # Preserve others
        
        return converted_mapping
    except:
        return {'heroo1.png': 'Denji', 'heroo2.png': 'DenjiU', 'heroo3.png': 'Power', 'heroo4.png': 'PowerU'}

def check_hero_images(bot, adb_img):
    try:
        for idx in range(1, 9):
            hero_key = f"gachahero{idx}"
            if not _is_hero_enabled(hero_key):
                continue
            image_paths = (
                f"img/ranger-gacha/{hero_key}.png",
                f"img/ranger-gacha/{hero_key}.bmp",
                f"img/ranger/heroo{idx}.png",
                f"img/ranger/heroo{idx}.bmp",
            )
            for image_path in image_paths:
                if os.path.isfile(image_path) and ImgSearchADB(adb_img, image_path):
                    print(f"[{bot.device_id}] พบ {os.path.basename(image_path)}")
                    return True
        return False
    except: return False


def wait_checkhero_with_event_fallback(bot, timeout_per_round=30, max_rounds=5):
    """รอ checkhero1.png - ถ้าไม่เจอครบ 30 วิ -> ลองกด event1.png (or event.png)
    1 รอบ แล้วรอใหม่. วนสูงสุด max_rounds รอบ. คืน True ถ้าเจอ checkhero1.png

    user request: ถ้าไปหา checkhero1.png แล้วไม่เจอครบ 30 วิ ให้ลองกด
    event1.png (หน้า popup event อาจทับอยู่) 1 ครั้ง แล้วหาใหม่"""
    for round_idx in range(max_rounds):
        t0 = time.time()
        while time.time() - t0 < timeout_per_round:
            try:
                bot.capture_screen()
                pos = ImgSearchADB(bot._screen_color, "img/checkhero1.png")
                if pos:
                    print(f"[{bot.device_id}] [CHECKHERO] พบ checkhero1.png (รอบ {round_idx+1})")
                    return True
            except Exception:
                pass
            sleep(1)
        # 30s ผ่านไป - ลองกด event1.png (fallback: event.png)
        clicked = False
        for ev_img in ("img/event1.png", "img/event.png"):
            if not os.path.exists(ev_img):
                continue
            try:
                bot.capture_screen()
                pos_ev = ImgSearchADB(bot._screen_color, ev_img)
                if pos_ev:
                    bot.tap(pos_ev[0], pos_ev[1])
                    print(f"[{bot.device_id}] [CHECKHERO] ไม่เจอ checkhero1 ใน {timeout_per_round}s "
                          f"-> กด {ev_img} 1 ครั้ง แล้วหาต่อ (รอบ {round_idx+1}/{max_rounds})")
                    clicked = True
                    sleep(2)   # รอ animation popup หาย
                    break
            except Exception:
                pass
        if not clicked:
            print(f"[{bot.device_id}] [CHECKHERO] ไม่เจอทั้ง checkhero1 และ event - รอบ {round_idx+1}/{max_rounds}")
    print(f"[{bot.device_id}] [CHECKHERO] ยอมแพ้หลัง {max_rounds} รอบ (~{timeout_per_round*max_rounds}s)")
    return False


# =============================================================
# Hero_low - ตัวรอง เจอแล้วไม่จบงาน แค่จดชื่อไว้ใส่ในชื่อไฟล์
# =============================================================
def hero_low_keeps_rolling():
    """เจอตัวรองแล้วจะสุ่มต่อไหม

    "enabled" ไม่ใช่สวิตช์เปิด/ปิดการหา - หาเสมอถ้าตั้งค่ารูปไว้ มันบอกแค่ว่า
    เจอแล้วจะเอายังไงต่อ:
        1 = จดชื่อไว้แล้วสุ่มต่อ เผื่อได้ตัวหลักทีหลัง
        0 = เจอแล้วจบเลย ส่งไฟล์ออกทันที ไม่สุ่มต่อ
    ถ้าไม่อยากให้หาเลย ให้ตั้ง search=0 หรือปิด enabled=0 รายตัว หรือลบชื่อให้ว่าง
    """
    try:
        return bool((config.get("Hero_low", {}) or {}).get("enabled", 0))
    except Exception:
        return False


def load_hero_low():
    """อ่าน config Hero_low -> [(ชื่อรูป, ชื่อที่จะใส่ในไฟล์), ...]

    รูปแบบใน configmain.json:
        "Hero_low": {
            "search": 1,     <- หาตัวรองไหม (0 = ไม่หาเลย ไม่เสียเวลา match)
            "enabled": 1,    <- เจอแล้วทำอะไร (1 = สุ่มต่อ, 0 = จบเลย)
            "low1": {"img": "low1.bmp", "name": "kikoru+", "enabled": 1},
            "low2": {"img": "low2.bmp", "name": "kikoruU+", "enabled": 1}
        }
    ไม่มี "search" ถือว่าเปิด (config เก่าจะได้ทำงานเหมือนเดิม)
    ปิด search / ปิด enabled รายตัว / ไม่มีชื่อ = ไม่ต้องหาตัวนั้น
    """
    try:
        cfg = config.get("Hero_low", {}) or {}
        if not cfg.get("search", 1):
            return []
        entries = []
        # เรียงตามชื่อ key (low1, low2, ...) ให้ลำดับคงที่ทุกรอบ
        for key in sorted(k for k in cfg.keys() if k not in ("enabled", "search")):
            item = cfg.get(key)
            if isinstance(item, dict):
                if not bool(int(item.get("enabled", 1))):
                    continue
                img = str(item.get("img") or f"{key}.bmp").strip()
                name = str(item.get("name") or "").strip()
            elif isinstance(item, str):
                # เขียนสั้น ๆ แบบ "low1": "kikoru+" ก็ได้ ชื่อรูปเดาจาก key
                img, name = f"{key}.bmp", item.strip()
            else:
                continue
            if img and name:
                entries.append((img, name))
        return entries
    except Exception as e:
        print(f"[WARN] อ่าน Hero_low ไม่ได้: {e}")
        return []


def _resolve_hero_low_path(img_name):
    """หาไฟล์รูปตัวรองจาก img/ranger-gacha/ ก่อน แล้วค่อย img/ (รองรับทั้ง .bmp และ .png)"""
    if os.path.isfile(img_name):
        return img_name
    base, ext = os.path.splitext(img_name)
    alt_ext = ".png" if ext.lower() == ".bmp" else ".bmp"
    candidates = [img_name, base + alt_ext] if ext else [f"{img_name}.bmp", f"{img_name}.png"]
    for folder in ("img/ranger-gacha", "img"):
        for cand in candidates:
            p = f"{folder}/{cand}"
            if os.path.exists(p):
                return p
    return None


def _is_gacha_banner_screen(adb_img):
    """คืน True ถ้าตอนนี้อยู่หน้าเลือกตู้ GACHA (waitgacha) — ห้ามจับรูปฮีโร่จากป้ายโฆษณาตู้เด็ดขาด"""
    if adb_img is None:
        return True
    try:
        if ImgSearchADB(adb_img, "img/waitgacha.png", threshold=0.82):
            return True
        if ImgSearchADB(adb_img, "img/waitgacha1.png", threshold=0.82):
            return True
    except Exception:
        pass
    return False


def _hero_in_reveal_roi(pts):
    """กรองเฉพาะจุดที่อยู่บนแท่นโชว์ตัวละครตอนสุ่มออกจริง (ซ้าย-กลางจอ 160..600, 80..430)
    กันจับรูปตัวละครจากป้ายตู้ฝั่งขวา (x > 620) หรือแถบเมนู"""
    for pt in (pts or []):
        hx, hy = int(pt[0]), int(pt[1])
        if 160 <= hx <= 600 and 80 <= hy <= 430:
            return (hx, hy)
    return None


def find_hero_low_images(bot, adb_img, already_found):
    """หา low ทุกตัวบนจอ คืนเฉพาะ 'ชื่อ' ที่ยังไม่เคยเจอมาก่อน (เรียงตามที่เจอ)

    ใช้ 1:1 exact match (threshold 0.93) + กรองหน้าเลือกตู้ + กรองพิกัดแท่นโชว์ตัวละครเท่านั้น
    """
    if adb_img is None or _is_gacha_banner_screen(adb_img):
        return []
    found = []
    for img_name, display in load_hero_low():
        if display in already_found or display in found:
            continue
        path = _resolve_hero_low_path(img_name)
        if path is None:
            print(f"[{bot.device_id}] [WARN] Hero_low: ไม่พบไฟล์รูป {img_name} "
                  f"(.bmp/.png ก็ได้ วางที่ img/ranger-gacha/ หรือ img/)")
            continue
        try:
            _pts_low = ImgSearchADB(adb_img, path, threshold=0.93)
            _hit = _hero_in_reveal_roi(_pts_low)
            if _hit:
                print(f"[{bot.device_id}] 🔸 พบตัวรอง {os.path.basename(path)} -> {display} ที่ {_hit} (จดไว้ ทำงานต่อ)")
                found.append(display)
        except Exception:
            pass
    return found

def search_gachaslot_image(bot, img_path='img/gachaslot.png', until_found=False):
    """Search for gacha slot/banner image with swiping logic from mainLG.py.
    รองรับส่ง img_path เป็น string เดียว หรือ list/tuple (เช่น ['img/gachaslot.png', 'img/gachaslotv2.png'])
    เจอรูปไหนก่อนก็นับว่าเจอแล้วทำงานต่อทันที
    หาก until_found=True (เช่น gachaslot-event.bmp) จะไม่มี timeout และวนเลื่อนหาจนกว่าจะเจอ
    พร้อมกดเคลียร์ป๊อปอัพ fixgems/fixnewgacha อัตโนมัติทุกครั้งที่เจอ"""
    if isinstance(img_path, (list, tuple)):
        raw_paths = [p for p in img_path if p]
    else:
        raw_paths = [img_path]
    existing_paths = [p for p in raw_paths if os.path.exists(p)]
    img_paths = existing_paths if existing_paths else raw_paths
    img_name = " / ".join(os.path.basename(p) for p in img_paths)
    max_swipes = 5
    swipe_count = 0
    direction = "down"  # down = เลื่อนลง (824,240 -> 808,109), up = เลื่อนกลับขึ้นบน

    def _clear_fixgems_popup(adb_img):
        if adb_img is None:
            return False
        if not (ImgSearchADB(adb_img, 'img/fixnewgacha.png', threshold=0.8)
                or ImgSearchADB(adb_img, 'img/fixgems.png', threshold=0.8)):
            return False
        for _try in range(5):
            _ok = ImgSearchADB(bot._screen_color, 'img/fixgems1.png', threshold=0.8)
            if _ok and len(_ok) > 0:
                _tx, _ty = _ok[0][0], _ok[0][1]
                print(f"[{bot.device_id}] fixgems ({img_name}) - กด fixgems1 ที่ ({_tx},{_ty}) [try {_try+1}/5]")
            else:
                _tx, _ty = 476, 394
                print(f"[{bot.device_id}] fixgems ({img_name}) - fallback tap ({_tx},{_ty}) [try {_try+1}/5]")
            bot.tap(_tx, _ty)
            sleep(1)
            bot.capture_screen()
            if not (ImgSearchADB(bot._screen_color, 'img/fixnewgacha.png', threshold=0.8)
                    or ImgSearchADB(bot._screen_color, 'img/fixgems.png', threshold=0.8)):
                print(f"[{bot.device_id}] fixgems ({img_name}) - หายแล้วหลังกด {_try+1} ครั้ง")
                break
        return True

    while getattr(bot, "_running", True):
        if not until_found and swipe_count > max_swipes:
            return None
        bot.capture_screen()
        adb_img = bot._screen_color
        # เคลียร์ป๊อปอัพ fixgems/fixnewgacha ทันทีถ้าเจอ (ไม่นับเป็นการเลื่อน)
        if _clear_fixgems_popup(adb_img):
            continue
        # ถ้ายังอยู่หน้า Lobby (gacha.png ยังอยู่) ให้กดเข้า gacha ซ้ำก่อนหา slot
        if until_found:
            _g_pos = ImgSearchADB(adb_img, 'img/gacha.png', threshold=0.9)
            if _g_pos:
                print(f"[{bot.device_id}] ยังอยู่หน้า Lobby (พบ gacha.png) ระหว่างหา {img_name} -> กด gacha.png ซ้ำที่ {_g_pos[0]}")
                bot.tap(_g_pos[0][0], _g_pos[0][1])
                sleep(2)
                continue
        best_score = 0.0
        for _cand_path in img_paths:
            gachaslot_pos, _cand_score, _sc = ImgSearchMultiScale(adb_img, _cand_path, threshold=0.80)
            if _cand_score > best_score:
                best_score = _cand_score
            if gachaslot_pos:
                print(f"[{bot.device_id}] พบ {os.path.basename(_cand_path)} (score {_cand_score:.2f}, x{_sc:.2f}) ที่ {gachaslot_pos[0]}")
                return gachaslot_pos[0]
        score = best_score
        if until_found or swipe_count < max_swipes:
            swipe_count += 1
            if until_found:
                dir_th = "ลง" if direction == "down" else "ขึ้น"
                print(f"[{bot.device_id}] ไม่พบ {img_name} (match สี {score:.2f}) - เลื่อน{dir_th}ครั้งที่ {swipe_count} (ไม่มี timeout)")
                if direction == "down":
                    bot._adb_swipe(824, 240, 808, 109, 5000)
                else:
                    bot._adb_swipe(808, 109, 824, 240, 5000)
                sleep(1)
                if swipe_count % max_swipes == 0:
                    direction = "up" if direction == "down" else "down"
            else:
                print(f"[{bot.device_id}] ไม่พบ {img_name} (match สี {score:.2f}) - เลื่อนหน้าจอครั้งที่ {swipe_count}")
                bot._adb_swipe(824, 240, 808, 109, 5000)
                sleep(1)
        else:
            return None
    return None

def get_next_backup_id():
    filename_prefix = config.get('filename_prefix', 'conyfly')
    backup_dir = "backup-id"
    if not os.path.exists(backup_dir):
        os.makedirs(backup_dir)
        return 1, filename_prefix
        
    existing_files = glob.glob(os.path.join(backup_dir, f"{filename_prefix}-id*_LINE_COCOS_PREF_KEY_*.xml"))
    if not existing_files: return 1, filename_prefix
        
    ids = []
    for file in existing_files:
        try:
            id_part = file.split(f"{filename_prefix}-id")[1].split("_")[0]
            if id_part.isdigit(): ids.append(int(id_part))
        except: continue
    return (max(ids) + 1 if ids else 1), filename_prefix


def move_success_to_input(source_dir="login-success", dest_dir="input-id"):
    """ย้ายไฟล์ .xml ทั้งหมดจาก source_dir ไป dest_dir (กันชื่อซ้ำด้วย timestamp)
    คืนค่า (จำนวนไฟล์ที่ย้าย, ข้อความสรุป)
    """
    base = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(base, source_dir)
    dst = os.path.join(base, dest_dir)
    if not os.path.exists(src):
        return 0, f"ไม่พบโฟลเดอร์ {source_dir}"
    os.makedirs(dst, exist_ok=True)
    moved = 0
    for f in os.listdir(src):
        sp = os.path.join(src, f)
        if os.path.isfile(sp) and f.lower().endswith(".xml"):
            try:
                target = os.path.join(dst, f)
                # กันชื่อซ้ำ: ถ้ามีไฟล์ชื่อเดิมอยู่แล้ว เติม timestamp ต่อท้าย
                if os.path.exists(target):
                    name, ext = os.path.splitext(f)
                    target = os.path.join(dst, f"{name}_{int(time.time())}{ext}")
                shutil.move(sp, target)
                moved += 1
            except Exception as e:
                print(f"[MOVE] error moving {f}: {e}")
    return moved, f"ย้าย {moved} ไฟล์ จาก {source_dir} → {dest_dir}"

# =============================================================
# RangerGearBot Class - Unified Bot for Ranger + Gear
# =============================================================
class RangerGearBot(threading.Thread):
    PIDOF_INTERVAL = 3.0   # seconds between app-alive checks (see check_error_images)

    @property
    def SCAN_INTERVAL(self):
        """Seconds between full popup/error sweeps. 0 = every frame (old behaviour)."""
        try:
            return float(config.get("scan_interval", 1.0))
        except (TypeError, ValueError):
            return 1.0

    def loop_delay(self, default):
        """Pause between polls in a wait-for-image loop.

        Returns `default` (whatever that loop used before) unless "loop_delay" is
        set in the config, so behaviour is unchanged out of the box. Lower = spots
        a button sooner but issues more screencaps, which is adb-bound, so the
        right value depends on how many emulators are running - tune per machine.
        """
        v = config.get("loop_delay")
        if v is None:
            return max(default, self._adb_backoff())
        try:
            return max(float(v), self._adb_backoff())
        except (TypeError, ValueError):
            return default

    def _adb_backoff(self):
        """เร็วสุดแต่ไม่ให้ offline: จอนี้แคปจอ timeout เมื่อไหร่ -> ชะลอรอบเป็น adb_backoff_delay (1.0 วิ)
        ไว้ adb_backoff_sec (60 วิ) ถ้าไม่ timeout ซ้ำก็กลับไปเร็วเหมือนเดิมเอง"""
        t = getattr(self, "_adb_slow_until", 0)
        return float(config.get("adb_backoff_delay", 1.0)) if time.time() < t else 0.0

    def __init__(self, device_id, args=None, start_popup_monitor=True):
        threading.Thread.__init__(self)
        self.device_id = device_id
        self.args = args # Store command line args
        self.daemon = True
        
        def update_gui_status(self, step, status="working"):
            ui_stats.update_device(self.device_id, {'step': step, 'status': status})
        self.update_gui_status = update_gui_status.__get__(self, RangerGearBot)
        
        # Determine which modes to run STRICTLY from configmain.json toggles
        self.do_ranger = config.get("find_ranger", 0)
        self.do_gear = (config.get("check-gear", 0) or 
                        config.get("ruby-gear200", 0) or 
                        config.get("random-gear", 0))
        
        print(f"[{self.device_id}] Mode - Ranger Scan: {self.do_ranger}, Gear Scan: {self.do_gear}")
        
        # Unique filename for this thread
        safe_dev = device_id.replace(":", "_")
        self.filename = os.path.join(tempfile.gettempdir(), f"screen-{safe_dev}.png")
        self.first_loop_done = not config.get("first_loop", True)
        self.last_activity_time = time.time()
        
        # Ranger Characters List (Always try to get from configmain first)
        if self.do_ranger:
            # Check characters in configmain first, then fallback to base config
            self.characters = config.get("characters", [])
            print(f"[{self.device_id}] Ranger mode -> searching {len(self.characters)} characters")
            
            # Auto-scan img/ranger/ folder - รองรับทั้ง .png และ .bmp
            self.ranger_image_mapping = config.get("ranger_images", {})
            ranger_folder = os.path.join("img", "ranger")
            self.ranger_files = []
            if os.path.exists(ranger_folder):
                for f in sorted(os.listdir(ranger_folder)):
                    if f.lower().endswith((".png", ".bmp")):
                        self.ranger_files.append(f"ranger/{f}")
                print(f"[{self.device_id}] Auto-loaded {len(self.ranger_files)} ranger images from img/ranger/")
        
        # Gear Config
        if self.do_gear:
            self.gear_names = config.get("gearname", {})
            self.weapon_names = config.get("weaponname", {})
            self.ocr_region = config.get("ocr_region", {"x": 463, "y": 153, "w": 397, "h": 321})
            print(f"[{self.device_id}] Gear mode -> {len(self.gear_names)} gears to check")
        
        # Store original filename for backup
        self.current_original_filename = None
        
        # Sequence Definitions (Reverted to use coordinates for checkboxes)
        # Sequence Definitions (synced from ranger-gear.py)
        self.seq1 = ['icon.png', 'apple.png', '@check-l1.png', 'check-l4.png', 'check-ok1.png']
        self.seq2 = ['check-gusetid.png', 'check-gusetid1.png', '@check-l1.png', 'check-l4.png', 'check-ok1.png', 'check-ok2.png', 'check-ok3.png', 'check-ok4.png']
        
        self.adb_cmd = adb_path
        self._screen = None
        self._screen_color = None
        self._screen_raw_png = None  # raw PNG for lazy color decode
        self._screen_raw_rgba = None  # raw RGBA data for ultra-fast decode
        self._screen_width = 0
        self._screen_height = 0
        self._template_cache = {}
        self._black_start_time = None
        
        # Post-Login Task Sequences
        self.box_seq = ['box1.png', 'box2.png', 'box3.png', 'box4.png', 'box5.png', 'box6.png', 'end_box.png']
        self.seven_day_seq = ['7day.png', '7day1.png', '7day2.png', 'fixok.png']
        self.shop_gacha_seq = ['gacha.png', 'gacha1.png', 'gacha3.png', 'fixok.png']
        self.swap_shop_seq = ['swap_shop.png', 'swap_shop1.png', 'swap_shop2.png', 'swap_shop3.png', 'swap_shop4.png', 'fixok.png']
        
        self._fixnetv3_count = 0
        # จำนวนเครื่องหมายถูก (check7day) ที่นับได้ตอนจบขั้นตอน 7 วันของ "ไฟล์ที่กำลังทำอยู่"
        # None = ยังไม่ได้ทำ 7 วันรอบนี้ -> ส่งไฟล์ออกทางเดิม (login-success)
        self._check7day_count = None
        self._need_restart = False
        self._running = True
        self._capture_count = 0  # throttle popup checks

        # Bumped on every new frame. check_floating_popups() uses it to avoid
        # re-scanning the same frame twice (it gets called from the loop AND
        # from check_error_images).
        self._screen_gen = 0
        self._popups_clean_gen = -1
        self._tap_count = 0
        self._last_pidof_check = 0.0
        self._app_gone_cached = False
        self._last_popup_scan = 0.0
        self._last_error_scan = 0.0

        # --- Speed helpers ---------------------------------------------------
        # Remembered button positions: after the first full-screen match we only
        # re-check a small ROI around the last hit instead of scanning again.
        if TOUCH_HELPER_AVAILABLE:
            self._pos_mem = touch_helper.PositionMemory(
                enabled=bool(config.get("pos_cache", 1)),
                margin=int(config.get("pos_cache_margin", 12)),
                label=self.device_id,
            )
        else:
            self._pos_mem = None
        # minitouch is started lazily on the first tap so startup stays fast.
        self._minitouch = None
        self._minitouch_tried = False

        # ประสานงานระหว่าง thread หลักกับ monitor thread:
        # - _cap_lock: กันยิง exec-out screencap ซ้อนกัน 2 thread บนจอเดียวกัน
        # - _hung_restarting / _hung_done_event: ให้ thread หลักหยุดรอเมื่อ monitor สั่ง MuMu รีสตาร์ทจอ
        # - _pause_monitor_cap: พัก monitor screencap ระหว่างเช็คแอป/inject/WG-CLEAR/เปิดแอป
        self._cap_lock = threading.Lock()
        self._hung_restarting = False
        self._hung_done_event = threading.Event()
        self._hung_done_event.set()
        self._pause_monitor_cap = True
        self._mumu_ipc = None
        self._mumu_ipc_disabled = False
        self._mumu_ipc_retry_at = 0.0

        # Allow capture_auto to reuse the WireGuard recovery methods without
        # starting a second screen-monitor thread for the same emulator.
        self.monitor_thread = None
        if start_popup_monitor:
            self.monitor_thread = threading.Thread(target=self._popup_monitor_loop, daemon=True)
            self.monitor_thread.start()

    # =========================================================
    # WireGuard ต่อจอ (IP ไม่ซ้ำกันแต่ละอีมูฯ) - ใช้ไฟล์ .conf จาก Windscribe Config Generator
    # วางไฟล์ไว้ในโฟลเดอร์ wg/ (ไม่ขึ้น git) จอที่ i ได้ไฟล์ที่ i ตามลำดับชื่อ
    # หรือกำหนดเองใน config "wg_per_device": {"127.0.0.1:16384": "Tokyo.conf", ...}
    # ขั้นตอน (ต้อง root): ลงแอป WireGuard -> เขียนไฟล์ tunnel ลง data ของแอป ->
    #   เปิด "allow remote control" + อนุญาต VPN ล่วงหน้า -> ยิง intent SET_TUNNEL_UP
    # =========================================================
    WG_PKG = "com.wireguard.android"
    WG_TUNNEL = "lgr"

    def _wg_conf_for_device(self):
        """ไฟล์ .conf ของจอนี้ (None = ไม่มีไฟล์/ไม่เปิดใช้)

        wg_stick_on_success=1 (default 1): IP ไหน login ผ่านแล้ว (._wg_ok() fired)
          -> ยึด IP นั้นถาวร ไม่สลับ จนกว่าจะเจอ fixnet1 ที่ start เกม (_wg_failover clear)
        """
        # sticky: เคย login ผ่านด้วย IP นี้ -> ใช้ซ้ำไปเรื่อย ๆ ไม่ต้องคำนวณใหม่
        stuck = getattr(self, "_wg_stuck_conf", None)
        if stuck and os.path.exists(stuck) and int(config.get("wg_stick_on_success", 1) or 0):
            return stuck
        wg_dir = str(config.get("wg_dir", "wg"))
        mapped = (config.get("wg_per_device") or {}).get(self.device_id)
        if mapped:
            p = mapped if os.path.isabs(mapped) else os.path.join(wg_dir, mapped)
            return p if os.path.exists(p) else None
        confs = _wg_list_configs(wg_dir)
        if (not confs and int(config.get("wg_regen_blocked", 1) or 0)
                and time.time() - getattr(self, "_wg_empty_gen_t", 0) > 60):
            # ไม่มีไฟล์ IP เลย (ถูกลบ/หาย) -> สร้างใหม่เองทันที (โหมดบัญชีไม่มี keypair.txt ก็สร้างได้)
            self._wg_empty_gen_t = time.time()
            # ไฟล์ใน wg/ หมด (ลบตัวที่โดนบล็อกไปหมด) แต่ยังมีกุญแจ -> สร้างชุดใหม่
            _wg_generate_more(wg_dir, int(config.get("wg_gen_extra", 5)) + 10, self.device_id)
            confs = _wg_list_configs(wg_dir)

        # Sub-folder round-robin: pool mode ปกติสุ่มทุก sub รวมกัน
        # ตั้ง wg_sub_round_robin=1 -> แต่ละจอ "ล็อก sub เดียว" ต่อรอบ
        #   -> fixnet1 -> _wg_failover ขยับ _wg_sub_idx ไป sub ถัดไป
        #   ประโยชน์: ถ้า ip-chan main-1 ตาย ยังเหลือ main-2/main-3/ip-boy ให้ลอง
        #   ไม่กระโดดมั่วทำให้ไม่รู้ว่า sub ไหนใช้ได้/ไม่ได้
        if int(config.get("wg_sub_round_robin", 1) or 0) and confs:
            # แยกชื่อ sub จาก prefix ของไฟล์ (รูปแบบ: wg__ip-chan__main-1__xxx.conf)
            subs = []
            for c in confs:
                bn = os.path.basename(c)
                parts = bn.split("__")
                if len(parts) >= 4 and parts[0] == "wg":
                    sub = "__".join(parts[:3])   # "wg__ip-chan__main-1"
                    if sub not in subs:
                        subs.append(sub)
            if len(subs) >= 2:
                subs.sort()   # ลำดับคงที่: ip-boy/main-1, ip-chan/main-1, main-2, main-3
                cur_idx = getattr(self, "_wg_sub_idx", None)
                if cur_idx is None:
                    # เริ่มที่ sub ตาม device_id (จอต่าง ๆ เริ่มคนละ sub = กระจายโหลด)
                    try:
                        port = int(self.device_id.rsplit(":", 1)[1])
                        cur_idx = ((port - 16384) // 32) % len(subs) if port >= 16384 else 0
                    except Exception:
                        cur_idx = sum(map(ord, self.device_id)) % len(subs)
                    self._wg_sub_idx = cur_idx
                cur_sub = subs[cur_idx % len(subs)]
                filtered = [c for c in confs if os.path.basename(c).startswith(cur_sub + "__")]
                if filtered:
                    confs = filtered   # จำกัดการเลือกเฉพาะ sub นี้
        if not confs:
            return None
        # แต่ละจอ "จอง" ไฟล์ของตัวเอง ไม่ใช้ซ้ำกับจออื่น (กุญแจเดียวกันต่อพร้อมกัน = ตีกันเน็ตหลุด)
        # ลองไฟล์ตามลำดับจอ MuMu ก่อน (พอร์ต 16384 + 32*i) จะได้ไฟล์เดิมทุกครั้งที่เปิดบอต
        try:
            port = int(self.device_id.rsplit(":", 1)[1])
            idx = (port - 16384) // 32 if port >= 16384 else port
        except Exception:
            idx = sum(map(ord, self.device_id))
        # แต่ละจอเป็นคนละ process -> จองด้วยไฟล์ล็อก wg/.claims/<ชื่อไฟล์>.lock (สร้างแบบ O_EXCL = ได้คนเดียว)
        claim_dir = os.path.join(wg_dir, ".claims")
        os.makedirs(claim_dir, exist_ok=True)

        def _owner(p):
            try:
                with open(os.path.join(claim_dir, os.path.basename(p) + ".lock"), encoding="utf-8") as f:
                    return f.read().strip()
            except Exception:
                return None

        bad = set(getattr(self, "_wg_bad", set()))   # ไฟล์ที่เน็ตหลุดซ้ำบนจอนี้ (auto failover) - ไม่กลับไปใช้
        # เซิร์ฟเวอร์ (IP ขาออก) ที่จอไหนก็ตามเพิ่งโดน block -> พักไว้ wg_cooldown_hours ชม. ทุกจอเลี่ยง
        cool = {} if getattr(self, "_wg_ignore_cool", False) else _wg_cooldown_load(wg_dir)
        bad |= {c for c in confs if _wg_endpoint(c) in cool}
        if int(config.get("wg_random", 1) or 0):
            # สุ่ม IP เอาเลย: สุ่มจากตัวที่ยังไม่มีจออื่นจองก่อน ถ้าไม่เหลือก็ใช้ซ้ำกับจออื่น
            # เลี่ยงตัวที่เพิ่งพัง/โดนพักถ้ายังมีตัวอื่นเหลือ
            import random
            cur = getattr(self, "_wg_rand_conf", None)
            if cur in confs and cur not in bad:
                return cur
            ok = [c for c in confs if c not in bad] or confs
            free = [c for c in ok if _owner(c) in (None, self.device_id)]
            random.shuffle(free)
            for p in free:
                try:
                    with open(os.path.join(claim_dir, os.path.basename(p) + ".lock"), "w", encoding="utf-8") as f:
                        f.write(self.device_id)
                except Exception:
                    pass
                self._wg_rand_conf = p
                return p
            self._wg_rand_conf = random.choice(ok)
            return self._wg_rand_conf
        # จำกัดจำนวนจอต่อเซิร์ฟเวอร์เดียวกัน (IP ขาออกเดียวกัน) ; 0 = ไม่จำกัด
        max_ip = int(config.get("wg_max_per_ip", 0) or 0)
        if max_ip > 0:
            used = {}
            for c in confs:
                o = _owner(c)
                if o and o != self.device_id:
                    e = _wg_endpoint(c)
                    used[e] = used.get(e, 0) + 1
            full = {c for c in confs if used.get(_wg_endpoint(c), 0) >= max_ip}
            if len(full | bad) < len(confs):
                bad |= full
        for p in confs:                      # จองไว้แล้วจากรอบก่อน -> ใช้อันเดิม
            if _owner(p) == self.device_id and p not in bad:
                return p
        order = confs[idx % len(confs):] + confs[:idx % len(confs)]
        for p in order:
            if p in bad:
                continue
            lock = os.path.join(claim_dir, os.path.basename(p) + ".lock")
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                continue
            except Exception:
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(self.device_id)
            return p
        if (not getattr(self, "_wg_gen_tried", False) and int(config.get("wg_regen_blocked", 1) or 0)
                and time.time() - getattr(self, "_wg_gen_last_t", 0) > 600):   # สร้างไม่ได้แล้ว อย่าลองซ้ำทุกรอบ (เสียเวลาโหลดรายชื่อเซิร์ฟเวอร์)
            self._wg_gen_last_t = time.time()
            # ไม่มีไฟล์ว่างให้ใช้เลย (โดนบล็อก/พัก/จองเต็ม) -> สร้างเซิร์ฟเวอร์ใหม่เพิ่มแล้วลองอีกรอบ (ไม่ปล่อยจอไปใช้เน็ตบ้าน)
            self._wg_gen_tried = True
            try:
                if _wg_generate_more(wg_dir, len(confs) + int(config.get("wg_gen_extra", 5)), self.device_id):
                    return self._wg_conf_for_device()
            finally:
                self._wg_gen_tried = False
        if bad and len(bad) >= len(confs):
            # ลองครบทุกไฟล์แล้ว -> ให้โอกาสใหม่ทั้งหมด (วนรอบใหม่) แทนที่จะไม่มี VPN
            print(f"[{self.device_id}] [WG] ลองครบทุกเซิร์ฟเวอร์แล้ว - เริ่มวนใหม่")
            if not getattr(self, "_wg_bad", None):
                # ทุกตัวติดพัก -> ยอมใช้ตัวที่ติดพักไปก่อน ดีกว่าไม่มี VPN เลย (wg_required ห้ามเข้าเกมด้วยเน็ตบ้าน)
                if getattr(self, "_wg_ignore_cool", False):
                    if int(config.get("wg_lock", 1) or 0) and confs:
                        # wg_lock: ไม่มีไฟล์ว่าง -> ห้ามปล่อยจอไม่มี IP: ใช้ IP เดิมของจอ ถ้าไม่มีก็ใช้ไฟล์ร่วมกับจออื่น
                        last = getattr(self, "_wg_last_conf", None)
                        pick = last if last and os.path.isfile(last) else confs[idx % len(confs)]
                        if not getattr(self, "_wg_share_warned", False):
                            self._wg_share_warned = True
                            print(f"[{self.device_id}] [WG] ไฟล์ว่างไม่พอ - ใช้ {os.path.basename(pick)} ร่วมกับจออื่นไปก่อน (ไม่ปล่อยให้ไม่มี IP)")
                        return pick
                    return None              # ไม่สนการพักแล้วก็ยังไม่ว่าง = ไฟล์ถูกจออื่นจองหมดจริง
                self._wg_ignore_cool = True
                try:
                    return self._wg_conf_for_device()
                finally:
                    self._wg_ignore_cool = False
            self._wg_bad = set()
            return self._wg_conf_for_device()
        if not getattr(self, "_wg_short_warned", False):
            self._wg_short_warned = True
            print(f"[{self.device_id}] [WG] ไฟล์ config ไม่พอ ({len(confs)} ไฟล์ ถูกจออื่นจองหมดแล้ว) - จอนี้ไม่ต่อ VPN "
                  f"(โหลด .conf เพิ่มมาใส่ {wg_dir}/)")
        if int(config.get("wg_lock", 1) or 0) and confs:
            # wg_lock: ไม่มีไฟล์ว่าง -> ห้ามปล่อยจอไม่มี IP: ใช้ IP เดิมของจอ ถ้าไม่มีก็ใช้ไฟล์ร่วมกับจออื่น
            last = getattr(self, "_wg_last_conf", None)
            pick = last if last and os.path.isfile(last) else confs[idx % len(confs)]
            if not getattr(self, "_wg_share_warned", False):
                self._wg_share_warned = True
                print(f"[{self.device_id}] [WG] ไฟล์ว่างไม่พอ - ใช้ {os.path.basename(pick)} ร่วมกับจออื่นไปก่อน (ไม่ปล่อยให้ไม่มี IP)")
            return pick
        return None

    def _click_fixid_ok(self, max_wait=3.0):
        """เจอ fixid (Authentication failed) -> กดปุ่ม OK ทันที ไม่ต้องรอ
        เช็คจากเฟรมที่จับไว้แล้วก่อน (ไม่เสียเวลาแคปใหม่) ไม่เจอค่อยแคปซ้ำถี่ ๆ สูงสุด max_wait วิ
        fixokk = ปุ่ม OK เขียวของ popup นี้ / fikcheck = OK อีกแบบ (สำรอง)"""
        deadline = time.time() + max_wait
        first = True
        while True:
            if not first:
                self.capture_screen()
            first = False
            for ok_img in ("img/fixokk.png", "img/fikcheck.png"):
                if self.exists_in_cache(ok_img, similarity=0.8):
                    self.click(ok_img, similarity=0.8)
                    print(f"[{self.device_id}] [FIXID] กด {ok_img[4:]} ทันที -> ไปหา refresh ต่อ")
                    sleep(0.8)
                    return True
            if time.time() >= deadline:
                print(f"[{self.device_id}] [FIXID] ไม่เจอปุ่ม OK ใน {max_wait:.0f}s -> ไปหา refresh เลย")
                return False
            sleep(0.25)

    def _wg_after_refresh(self):
        """wg_after_login: กด refresh แล้ว -> ต่อ VPN ตรงนี้เลย (ส่งไฟล์/เปิดเกมไปด้วยเน็ตปกติแล้ว)"""
        if _direct_game_only():
            return
        if int(config.get("use_host_vpn", 0) or 0):
            return   # host VPN mode: ไม่ต่อ WG ในอีมูฯ (host_wg_rotator.py คุม)
        if int(config.get("wg_after_login", 0) or 0):
            self._ensure_wireguard()

    def _wg_vpn_active(self):
        """Android ยังมี VPN ต่ออยู่ไหม (ดูทั้ง tun interface และ VPN network ใน connectivity)"""
        if self._wg_is_up():
            return True
        r = self.adb_shell("dumpsys connectivity 2>/dev/null | grep -c 'VPN CONNECTED' || true", timeout=15)
        try:
            return int((r.stdout or b"0").strip().splitlines()[0] or 0) > 0
        except Exception:
            return False

    # cache: จอไหน clear WG ไปแล้วรอบนี้ - ไม่ต้องทำซ้ำทุกไฟล์
    _WG_CLEARED_DEVICES = set()

    def _force_kill_wg_on_emu(self):
        """KILL_VPN mode: clear WireGuard บน emulator เด็ดขาด ครั้งเดียวต่อ process
        - ฆ่าแอป WireGuard (force-stop)
        - disable tunnel ทั้งหมด
        - clear app data (ลบ tunnel config หมด)
        - ใช้ตอน user ย้ายไป ExpressVPN บน Windows แทน"""
        if _direct_game_only():
            return
        dev = self.device_id
        if dev in self._WG_CLEARED_DEVICES:
            return
        try:
            print(f"[{dev}] [WG-CLEAR] kill WireGuard + clear all tunnels (KILL_VPN mode)")
            try:
                self.adb_shell(f"su -c 'am force-stop {self.WG_PKG}'", timeout=10)
                self.adb_shell(f"am force-stop {self.WG_PKG}", timeout=10)
            except Exception:
                pass
            for tun in (self.WG_TUNNEL, "lgr", "default"):
                try:
                    self.adb_shell(f"su -c 'am broadcast -f 0x20 -p {self.WG_PKG} "
                                   f"-a {self.WG_PKG}.action.SET_TUNNEL_DOWN --es tunnel {tun}'",
                                   timeout=10)
                except Exception:
                    pass
            try:
                self.adb_shell(f"pm clear {self.WG_PKG}", timeout=15)
            except Exception:
                pass
            self._WG_CLEARED_DEVICES.add(dev)
            _net_ctl = "Proxy Webshare คุม IP แทน" if _webshare_mode() else "ExpressVPN บน Windows คุม IP แทน"
            print(f"[{dev}] [WG-CLEAR] done - {_net_ctl}")
        except Exception as e:
            print(f"[{dev}] [WG-CLEAR] error (non-fatal): {e}")

    def _wg_down(self, force=False):
        """ปิด VPN ของจอนี้ "สนิท" ก่อนส่งไฟล์/เปิดเกม ให้ออกเน็ตด้วย IP ปกติ

        ทำทุกครั้ง (ไม่ใช่เฉพาะตอนเห็น tun): สั่งปิด tunnel -> ฆ่าแอป WireGuard ->
        รอจน Android ไม่มี VPN ค้าง -> รอจนออกเน็ตได้จริง (ping) -> พักให้เน็ตนิ่ง แล้วค่อยไปต่อ
        """
        if _direct_game_only():
            return None
        if int(config.get("use_host_vpn", 0) or 0):
            return None   # host VPN mode: VPN อยู่นอกอีมูฯ ไม่แตะ
        if int(config.get("wg_lock", 1) or 0) and not force:
            return None   # wg_lock: ห้ามปิด VPN เด็ดขาด (ปิดแล้วเข้าเกมไม่ได้)
        if not int(config.get("wg_enabled", 1) or 0):
            return
        try:
            was = self._wg_vpn_active()
            self.adb_shell(f"su -c 'am broadcast -f 0x20 -p {self.WG_PKG} "
                           f"-a {self.WG_PKG}.action.SET_TUNNEL_DOWN --es tunnel {self.WG_TUNNEL}'", timeout=20)
            _real_sleep(1)
            self.adb_shell(f"su -c 'am force-stop {self.WG_PKG}'", timeout=15)
            self._wg_conf_applied = None
            gone = False
            for _ in range(10):
                if not self._wg_vpn_active():
                    gone = True
                    break
                _real_sleep(1)
            net = False
            for _ in range(10):
                r = self.adb_shell("ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1 && echo OK || echo FAIL", timeout=8)
                if b"OK" in (r.stdout or b""):
                    net = True
                    break
                _real_sleep(1)
            if was or not gone or not net:
                _real_sleep(float(config.get("wg_down_settle", 0.5)))   # เน็ตเพิ่งสลับ - พักให้นิ่งก่อนเปิดเกม
                print(f"[{self.device_id}] [WG] ปิด VPN ก่อนเปิดเกม: "
                      f"{'ปิดสนิทแล้ว' if gone else 'ยังเห็น VPN ค้าง!'} | เน็ต: {'ใช้ได้' if net else 'ยังออกไม่ได้!'}")
        except Exception as e:
            print(f"[{self.device_id}] [WG] ปิด VPN ไม่สำเร็จ: {e}")

    def _wg_request_net_recover(self, where, switch_now=False, force_switch=False):
        """เจอ Unstable network (fixnetv3) บนจอที่ต่อ VPN อยู่ -> ทำทันทีตรงนี้ (ไม่ต้องรอลูปล็อกอิน):
        ปิดเกม -> ปิด VPN สนิท -> เปิด VPN ใหม่ -> เปิดเกมใหม่
        ไม่ล้าง shared_prefs (ไฟล์บัญชีที่ส่งเข้าไปยังอยู่ เปิดเกมแล้วเป็นไอดีเดิม)
        คืน True = จัดการแล้ว (ไม่ต้องกด RETRY) ; จอที่ไม่ได้ต่อ VPN / ครบโควตา -> False (กด RETRY แบบเดิม)"""
        if _direct_game_only():
            return False
        # host VPN mode: ไม่แตะ VPN ในอีมู แต่บอก host rotator ให้สลับ IP ทันที (trigger-rotate)
        # ให้ bot ยัง return True = "จัดการแล้ว" เพื่อไม่ให้กด RETRY ซ้ำ (รอ host สลับใน 5-10 วิ)
        if int(config.get("use_host_vpn", 0) or 0):
            _signal_host_vpn_rotate(f"{where} {self.device_id}")
            print(f"[{self.device_id}] [HOST-VPN] {where} - signal host rotator ให้สลับ IP (trigger file)")
            return True
        if getattr(self, "_wg_past_login", False):
            return False   # ผ่าน stoplogin แล้ว - เลิกสลับ IP (กด RETRY แบบเดิม)
        if int(config.get("wg_lock", 1) or 0) and not force_switch:
            return False   # wg_lock: ไม่ปิด/สลับ VPN ตอนเน็ตหลุด -> กด RETRY แบบเดิม
        if not int(config.get("wg_enabled", 1) or 0):
            return False
        if int(config.get("wg_once", 1) or 0) and not force_switch:
            # wg_once: เน็ตแกว่งครั้งเดียวไม่เปลี่ยน IP (กด RETRY) แต่ถ้าเจอซ้ำครบ wg_net_switch_after ครั้ง
            # = IP นี้ใช้ไม่ได้แล้ว -> เปลี่ยน IP ทันที (VPN ปิดแค่ช่วงสลับ แล้วต่อตัวใหม่ก่อนเปิดเกมเสมอ)
            self._wg_net_hits = getattr(self, "_wg_net_hits", 0) + 1
            lim = int(config.get("wg_net_switch_after", 1) or 1)   # 1 = เน็ตหลุดครั้งแรกก็ ปิดแอป -> IP ใหม่ -> เปิดเกมใหม่
            if self._wg_net_hits < lim:
                # ยังไม่ครบ -> ปิดแอปแล้วเปิดใหม่ด้วย IP เดิมก่อน (VPN ไม่แตะ เปิดค้างไว้)
                print(f"[{self.device_id}] [WG] เน็ตหลุด ({where}) {self._wg_net_hits}/{lim} - ปิดแอปเข้าใหม่ (IP เดิม) ครบแล้วจะเปลี่ยน IP")
                try:
                    self.last_activity_time = time.time()
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                    _real_sleep(2)
                    self._wg_must_be_up()     # VPN ยังต่ออยู่ = ข้ามเร็ว ; หลุด = ต่อใหม่ก่อนเปิดเกม
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "start", "-n", self._resolve_game_activity()], timeout=15)
                    self.last_activity_time = time.time()
                    _real_sleep(3)
                    return True
                except Exception as e:
                    print(f"[{self.device_id}] [WG] ปิดแอปเข้าใหม่ไม่สำเร็จ: {e}")
                    return False
            self._wg_net_hits = 0
            switch_now = True
        if force_switch:
            self._wg_net_hits = 0
            switch_now = True
        if not getattr(self, "_wg_conf_applied", None):
            return False                      # จอนี้ไม่ได้ต่อ VPN -> ไม่ใช่เรื่อง VPN
        lock = self.__dict__.setdefault("_wg_recover_lock", threading.Lock())
        if not lock.acquire(blocking=False):
            return True                       # อีกเธรดกำลังกู้อยู่ -> ไม่ต้องกดอะไร
        try:
            n = getattr(self, "_wg_recover_n", 0)
            if n >= int(config.get("wg_net_recover_max", 10)):
                return False                  # ครบโควตาแล้ว -> กลับไปกด RETRY แบบเดิม
            self._wg_recover_n = n + 1
            print(f"[{self.device_id}] [WG] เจอ Unstable network ({where}) - ปิดเกม + สลับ IP + เปิดเกมใหม่ "
                  f"(ครั้งที่ {n + 1})")
            self.last_activity_time = time.time()
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
            if force_switch:
                print(f"[{self.device_id}] [NET] ล้าง Android system proxy ก่อนปิด VPN", flush=True)
                self._clear_proxy_for_device()
            self._wg_down(force=force_switch)
            if switch_now:
                # fixnet1: เปลี่ยน IP ทันที (ไม่รอนับ 2 ครั้ง) - พักเซิร์ฟเวอร์นี้ไว้ แต่ไม่ลบไฟล์
                cur = getattr(self, "_wg_last_conf", None)
                if cur:
                    self.__dict__.setdefault("_wg_bad", set()).add(cur)
                    if not str(where).startswith("fixnet"):
                        # เน็ตหลุด (fixnet) ไม่ใช่โดนบล็อก -> ไม่พักเซิร์ฟเวอร์ 6 ชม. (เคยพักจนหมดทุกตัว ไม่เหลือให้ต่อ)
                        _wg_cooldown_add(os.path.dirname(cur), _wg_endpoint(cur))
                    try:
                        os.remove(os.path.join(os.path.dirname(cur), ".claims", os.path.basename(cur) + ".lock"))
                    except OSError:
                        pass
                    self._wg_conf_written = None
                    print(f"[{self.device_id}] [WG] {where}: เลิกใช้ {os.path.basename(cur)} - เปลี่ยน IP")
            else:
                # เน็ตหลุดซ้ำบนเซิร์ฟเวอร์เดิม -> สลับไปเซิร์ฟเวอร์สำรองที่ว่างอยู่ (auto failover)
                self._wg_strike("Unstable network")
            self._wg_must_be_up()
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "start", "-n",
                          self._resolve_game_activity()], timeout=15)
            self.last_activity_time = time.time()
            print(f"[{self.device_id}] [WG] เปิดเกมใหม่แล้ว (VPN: {os.path.basename(str(getattr(self, '_wg_conf_applied', '') or '-'))})")
            _real_sleep(3)
            return True
        except Exception as e:
            print(f"[{self.device_id}] [WG] กู้เน็ตไม่สำเร็จ: {e}")
            return False
        finally:
            lock.release()

    def _wg_auth_failed(self):
        """Authentication failed (fixid) ตอนต่อ VPN -> ด่าน login ของ LINE ไม่รับ IP ของ VPN
        เจอครบ wg_auth_fallback ไอดี (default 2) -> ปิด VPN ของจอนี้ไปจนปิดบอท ใช้เน็ตบ้านแทน (0 = ไม่ปิด)"""
        if _direct_game_only():
            return None
        if self._check_blind("wg_auth_failed"):
            return None
        if int(config.get("wg_lock", 1) or 0):
            return None   # wg_lock: ไม่ปิด VPN แม้ login ไม่ผ่าน
        if not int(config.get("wg_enabled", 1) or 0) or not getattr(self, "_wg_conf_applied", None):
            return
        lim = int(config.get("wg_auth_fallback", 0) or 0)
        if lim <= 0:
            return
        self._wg_auth_fail = getattr(self, "_wg_auth_fail", 0) + 1
        print(f"[{self.device_id}] [WG] Authentication failed ผ่าน VPN ({self._wg_auth_fail}/{lim})")
        if self._wg_auth_fail >= lim:
            self._wg_off = True
            self._wg_down()
            print(f"[{self.device_id}] [WG] ด่าน login LINE ไม่รับ IP VPN - ปิด VPN จอนี้ ใช้เน็ตบ้านแทน (จนกว่าจะเปิดบอทใหม่)")

    def _check_blind(self, where=""):
        """blind_mode: ปิดตาบอตไม่ให้ตีความ auth-fail / fixokk / Authentication failed
        เรียกก่อน _wg_strike/_wg_auth_failed - ถ้า blind=1 คืน True = skip action
        บอตจะเดินผ่าน popup error เหมือนไม่มี, MITM/Frida รับผิดชอบที่หน้าแทน"""
        if _blind_mode():
            print(f"[{self.device_id}] [BLIND] skip auth-fail path ({where}) - MITM/Frida คุมที่หน้าแทน")
            return True
        return False

    def _auth_churn_retry(self):
        """Authentication failed = login server ปฏิเสธ device/cookie - ไม่ใช่ IP block
        หมุน fingerprint (Android ID + GAID + GMS stop) + airplane bounce + rety บน IP เดิม
        สะสม _auth_churn_n ครั้ง - เกิน auth_churn_max (2) ค่อยยอมสลับ WG"""
        self._auth_churn_n = getattr(self, "_auth_churn_n", 0) + 1
        lim = int(config.get("auth_churn_max", 2) or 2)
        print(f"[{self.device_id}] [AUTH-CHURN] Authentication failed ({self._auth_churn_n}/{lim}) - "
              f"หมุน device fingerprint + replay IP เดิม")
        try:
            _churn_device_fingerprint(self.adb_cmd, self.device_id)
            _airplane_bounce(self.adb_cmd, self.device_id, hold=5.0)
        except Exception as e:
            print(f"[{self.device_id}] [AUTH-CHURN] skip churn: {e}")
        # clear เกม app state บางส่วน (ไม่ล้างทั้ง data กันโดน relogin จาก guest)
        try:
            subprocess.run([*self.adb_cmd, "-s", self.device_id, "shell", "am",
                            "force-stop", "com.linecorp.LGRGS"],
                           capture_output=True, timeout=8, check=False)
        except Exception:
            pass
        if self._auth_churn_n >= lim:
            # churn ครบแล้วยังไม่ผ่าน -> ยอมสลับ WG (ของเดิม)
            self._auth_churn_n = 0
            return False
        return True   # retry IP เดิม

    def _wg_strike(self, reason, now_switch=False):
        """จอนี้เข้าเกมไม่ได้บนเซิร์ฟเวอร์ VPN ปัจจุบัน 1 ครั้ง (Unstable network / fixid ครบ / LINE GAME ค้าง /
        จอดำ / login failed) - ครบ wg_failover_after (2) ครั้งบนเซิร์ฟเวอร์เดิม -> เลิกใช้ แล้วจองเซิร์ฟเวอร์อื่น
        (มีผลตอนเปิดเกมครั้งถัดไป: open_app จะต่อ VPN ตัวใหม่ให้เอง) ; คืน True = สลับแล้ว

        auth-fail churn: Authentication failed ไม่ใช่ IP block - log ยืนยัน code 401 ผ่าน probe
        แต่ login reject -> หมุน fingerprint + replay IP เดิมก่อนค่อยสลับ WG"""
        if _direct_game_only():
            return False
        # Authentication failed path: churn ก่อน swap
        if _auth_fail_action() == "churn" and any(k in str(reason) for k in (
                "Authentication failed", "fixid", "login failed")):
            if self._auth_churn_retry():
                return False   # retry IP เดิม ไม่ switch
        if int(config.get("wg_lock", 1) or 0):
            # wg_lock: ใช้ IP เดิมต่อไป - ยกเว้นค้างหน้า LINE GAME ซ้ำ (LINE ไม่รับ IP นี้ = ไม่มีทางเข้าเกมได้)
            if not any(k in str(reason) for k in ("LINE GAME", "fixid", "login failed")):   # fixid/login failed ครบ = LINE ไม่รับ IP นี้ -> สลับด้วย
                return False
            self._wg_line_stuck = getattr(self, "_wg_line_stuck", 0) + 1
            lim = int(config.get("wg_line_stuck_switch", 2) or 2)
            cur = getattr(self, "_wg_conf_applied", None) or getattr(self, "_wg_last_conf", None)
            print(f"[{self.device_id}] [WG] ค้างหน้า LINE GAME {self._wg_line_stuck}/{lim} บน {os.path.basename(str(cur or '-'))}")
            if self._wg_line_stuck < lim or not cur or not os.path.isfile(str(cur)):
                return False
            self._wg_line_stuck = 0
            self.__dict__.setdefault("_wg_bad", set()).add(cur)
            try:
                os.remove(os.path.join(os.path.dirname(cur), ".claims", os.path.basename(cur) + ".lock"))
            except OSError:
                pass
            self._wg_conf_applied = None      # open_app ครั้งถัดไปจะต่อ IP ตัวใหม่ (VPN ไม่ปิด แค่เปลี่ยนไฟล์)
            self._wg_conf_written = None
            print(f"[{self.device_id}] [WG] LINE ไม่รับ IP {os.path.basename(cur)} - สลับ IP ใหม่ตอนเปิดเกมรอบหน้า")
            return True
        if not int(config.get("wg_enabled", 1) or 0) or getattr(self, "_wg_off", False):
            return False
        if int(config.get("wg_once", 1) or 0) and not any(k in str(reason) for k in ("fixid", "login failed")):
            return False                      # wg_once: เปลี่ยนเซิร์ฟเวอร์เฉพาะโดนบล็อก (fixid / login failed) - เน็ตแกว่ง/จอดำ/ค้าง ไม่นับ
        cur = getattr(self, "_wg_conf_applied", None) or getattr(self, "_wg_last_conf", None)
        if not cur:
            return False
        strikes = self.__dict__.setdefault("_wg_strikes", {})
        strikes[cur] = strikes.get(cur, 0) + 1
        lim = int(config.get("wg_failover_after", 2))
        print(f"[{self.device_id}] [WG] เข้าเกมไม่ได้ ({reason}) บน {os.path.basename(cur)} - ครั้งที่ {strikes[cur]}/{lim}")
        ev = self._block_evidence(reason, cur)
        ev_code = ev[1] if isinstance(ev, tuple) else "000"
        # IP ban ยืนยัน (403/429/451) -> ไม่ต้องรอ strike ครบ สลับทันที
        if ev_code in ("403", "429", "451"):
            print(f"[{self.device_id}] [WG] IP ถูกแบน (code {ev_code}) - บังคับ failover ทันที")
            self._wg_down()
            self._wg_failover(cur, confirmed=True)
            return True
        if strikes[cur] >= lim:
            self._wg_down()
            self._wg_failover(cur)
            return True
        return False

    def _net_probe(self):
        """(IP ขาออก, HTTP code ของเซิร์ฟเวอร์เกม) ผ่านเน็ตที่เกมใช้จริง
        วัดด้วย UID ของเกม (com.linecorp.LGRGS) โดยตรง - split tunnel IncludedApplications ใช้ UID filter
        ถ้าใช้ UID 0 (root) จะได้ IP จริงเสมอเพราะ root ไม่อยู่ใน IncludedApplications
        code: 401 = ต่อได้ปกติ (แค่ไม่ได้ล็อกอิน) / 000 = ไม่ตอบ (IP โดนบล็อกหรือเน็ตไม่ออก) / 403,429 = ถูกปฏิเสธ"""
        safe = self.device_id.replace(":", "_")
        sh = f"/data/local/tmp/probe_{safe}.sh"
        local = os.path.join(tempfile.gettempdir(), f"probe_{safe}.sh")
        script = chr(10).join([
            "command -v curl >/dev/null 2>&1 || { echo 'P NA NA'; rm -f " + sh + "; exit 0; }",
            # หา UID ของเกม LGR - split tunnel ใช้ UID filter ผ่าน IncludedApplications
            "UID=$(stat -c %u /data/data/com.linecorp.LGRGS 2>/dev/null)",
            "if [ -z \"$UID\" ] || [ \"$UID\" = \"0\" ]; then",
            "  # ไม่มีเกม -> probe UID 0 แบบเดิม (ใช้ ip rule trick)",
            "  R=0",
            "  if ip -o link | grep -q ' tun0'; then ip rule add pref 10500 uidrange 0-0 lookup tun0 2>/dev/null && R=1; fi",
            "  IP=$(curl -s -m 8 https://api.ipify.org)",
            "  C=$(curl -s -m 12 -o /dev/null -w '%{http_code}' https://rangers-api.line-apps.com/v12.3/home)",
            "  [ $R = 1 ] && ip rule del pref 10500",
            "else",
            "  # ยิง curl ผ่าน UID ของเกม - traffic จะเข้า split tunnel เหมือนเกมจริง",
            "  IP=$(su $UID -c 'curl -s -m 8 https://api.ipify.org' 2>/dev/null)",
            "  [ -z \"$IP\" ] && IP=$(su -c \"su $UID -c 'curl -s -m 8 https://api.ipify.org'\" 2>/dev/null)",
            "  C=$(su $UID -c 'curl -s -m 12 -o /dev/null -w %{http_code} https://rangers-api.line-apps.com/v12.3/home' 2>/dev/null)",
            "  [ -z \"$C\" ] && C=$(su -c \"su $UID -c 'curl -s -m 12 -o /dev/null -w %{http_code} https://rangers-api.line-apps.com/v12.3/home'\" 2>/dev/null)",
            "fi",
            "echo \"P ${IP:--} ${C:-000}\"",
            f"rm -f {sh}",
            "",
        ])
        with open(local, "w", newline=chr(10)) as f:
            f.write(script)
        self.adb_run([self.adb_cmd, "-s", self.device_id, "push", local, sh], timeout=20)
        r = self.adb_shell(f"su -c 'sh {sh}'", timeout=40)
        for line in (r.stdout or b"").decode("utf-8", "ignore").splitlines():
            if line.startswith("P "):
                parts = line.split()
                return parts[1], parts[2]
        return "-", "000"

    def _block_evidence(self, reason, conf=None):
        """เก็บหลักฐานตอนเข้าเกมไม่ได้ -> logs/block_log.csv + รูปจอ logs/block/ (ใช้หาว่าโดน block เพราะอะไร)
        api = HTTP code จากเซิร์ฟเวอร์เกมผ่านเน็ตของจอนี้: 401 = IP ใช้ได้ปกติ / 403,429,000 = IP โดน block หรือเน็ตไม่ออก
        ถ้า code = 403/429/451 -> ยืนยันว่า IP โดน ban จริง -> บังคับ failover + จดลง banned_ips.txt"""
        if not int(config.get("block_log", 1) or 0):
            return "-", "000"
        ip, code = "-", "000"
        try:
            ip, code = self._net_probe()
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            os.makedirs(os.path.join("logs", "block"), exist_ok=True)
            shot = os.path.join("logs", "block", time.strftime("%Y%m%d_%H%M%S_") + self.device_id.replace(":", "_") + ".png")
            try:
                with open(shot, "wb") as f:
                    f.write(self.adb_run(["exec-out", "screencap", "-p"], timeout=20).stdout or b"")
            except Exception:
                shot = "-"
            new = not os.path.exists(os.path.join("logs", "block_log.csv"))
            with open(os.path.join("logs", "block_log.csv"), "a", encoding="utf-8-sig") as f:
                if new:
                    f.write("time,device,reason,server,exit_ip,api_code,screenshot" + chr(10))
                f.write(f"{ts},{self.device_id},{reason},{_wg_endpoint(conf) if conf else '-'},{ip},{code},{shot}" + chr(10))
            print(f"[{self.device_id}] [BLOCK] {reason} | IP {ip} | game api {code} | {shot}")

            # IP banned confirmation: 403/429/451 = เซิร์ฟเวอร์เกมปฏิเสธ IP นี้ตรงๆ
            if code in ("403", "429", "451") and conf:
                try:
                    bad_file = os.path.join("logs", "banned_ips.txt")
                    endpoint = _wg_endpoint(conf) if conf else "-"
                    rec = f"{ts}\t{os.path.basename(conf)}\t{endpoint}\t{ip}\t{code}\n"
                    exists = False
                    if os.path.exists(bad_file):
                        with open(bad_file, "r", encoding="utf-8") as bf:
                            exists = os.path.basename(conf) in bf.read()
                    if not exists:
                        with open(bad_file, "a", encoding="utf-8") as bf:
                            bf.write(rec)
                    print(f"[{self.device_id}] [BAN] IP {ip} โดนเกมแบนจริง (code {code}) - ขึ้น banned_ips.txt + บังคับ failover")
                except Exception:
                    pass
        except Exception as e:
            print(f"[{self.device_id}] [BLOCK] เก็บหลักฐานไม่ได้: {e}")
        return ip, code

    def _wg_ok(self):
        """ล็อกอินผ่านบนเซิร์ฟเวอร์นี้ -> ล้างตัวนับ (นับเฉพาะครั้งที่ล้มติดกัน) + ยึด IP ไว้ถาวร"""
        if _direct_game_only():
            return
        cur = getattr(self, "_wg_conf_applied", None) or getattr(self, "_wg_last_conf", None)
        if cur:
            self.__dict__.setdefault("_wg_strikes", {})[cur] = 0
            # sticky: ยึด IP นี้ถาวร - _wg_conf_for_device จะคืน cur เสมอ จนกว่า _wg_failover
            # จะ clear (เฉพาะตอนเจอ fixnet1 ที่ start เกม)
            if int(config.get("wg_stick_on_success", 1) or 0):
                prev = getattr(self, "_wg_stuck_conf", None)
                if prev != cur:
                    self._wg_stuck_conf = cur
                    print(f"[{self.device_id}] [WG] ล็อก IP นี้ไว้ถาวร ({os.path.basename(cur)}) - จะสลับเฉพาะเจอ fixnet1")
            # สลับ IP เป็นช่วง: ใช้เซิร์ฟเวอร์เดิมครบ wg_rotate_logins รอบ -> ปล่อยไฟล์นี้ให้จออื่น
            # แล้วเปิดเกมรอบหน้าจะต่อเซิร์ฟเวอร์ใหม่ (ไม่ตัดเน็ตตอนกำลังเล่น ; ไม่นับเป็นโดนบล็อก ไม่ติดพัก)
            n = int(config.get("wg_rotate_logins", 0) or 0)
            if n > 0:
                used = self.__dict__.setdefault("_wg_uses", {})
                used[cur] = used.get(cur, 0) + 1
                if used[cur] >= n:
                    used[cur] = 0
                    self.__dict__.setdefault("_wg_bad", set()).add(cur)
                    try:
                        os.remove(os.path.join(os.path.dirname(cur), ".claims", os.path.basename(cur) + ".lock"))
                    except OSError:
                        pass
                    print(f"[{self.device_id}] [WG] ใช้ {os.path.basename(cur)} ครบ {n} รอบ - รอบหน้าสลับ IP")

    def _wg_failover(self, conf, confirmed=False):
        """เลิกใช้ไฟล์นี้บนจอนี้ (ปล่อยการจอง) -> รอบหน้า _wg_conf_for_device จะจองไฟล์สำรองอันอื่นให้"""
        if _direct_game_only():
            return None
        if _no_proxy_mode():
            return None   # KILL_VPN: ไม่มี WG ให้ failover
        if int(config.get("wg_lock", 1) or 0):
            return None   # wg_lock: ไม่สลับเซิร์ฟเวอร์
        # clear sticky lock - IP ที่เคยยึดไว้ตอน login success ตอนนี้ fail -> ปล่อยให้สลับได้
        if getattr(self, "_wg_stuck_conf", None) == conf:
            print(f"[{self.device_id}] [WG] ปลดล็อก IP ({os.path.basename(conf)}) - จะหาใหม่")
            self._wg_stuck_conf = None
        # sub-folder round-robin: ขยับ sub index -> รอบหน้าจะไป sub ถัดไป
        if int(config.get("wg_sub_round_robin", 1) or 0):
            cur_idx = getattr(self, "_wg_sub_idx", 0)
            self._wg_sub_idx = cur_idx + 1
            # หา name ของ sub ปัจจุบันจาก conf ที่ fail
            bn = os.path.basename(conf)
            parts = bn.split("__")
            cur_sub = "__".join(parts[:3]) if len(parts) >= 4 else "?"
            print(f"[{self.device_id}] [WG] สลับ sub-pool: {cur_sub} -> next (idx {self._wg_sub_idx})")
        self.__dict__.setdefault("_wg_bad", set()).add(conf)
        _wg_cooldown_add(os.path.dirname(conf), _wg_endpoint(conf))
        # ลบไฟล์ + จดว่าโดนบล็อก 7 วัน เฉพาะตอน "ยืนยันแล้ว" (ทดสอบผ่าน VPN ได้ IP จริงแต่เซิร์ฟเวอร์เกมไม่ตอบ)
        # เข้าเกมไม่ได้เฉย ๆ อาจเป็นเน็ตกระตุก/ไอดีเสีย -> แค่พักไว้ (cooldown) ไม่ลบทิ้ง
        if confirmed and int(config.get("wg_regen_blocked", 1) or 0):
            _wg_replace_blocked(conf, self.device_id)
        try:
            os.remove(os.path.join(os.path.dirname(conf), ".claims", os.path.basename(conf) + ".lock"))
        except OSError:
            pass
        self._wg_conf_applied = None
        self._wg_conf_written = None
        print(f"[{self.device_id}] [WG] เข้าเกมไม่ได้ซ้ำบน {os.path.basename(conf)} - สลับไปเซิร์ฟเวอร์/ประเทศอื่น")

    def _wg_tuned_conf(self, conf):
        """ปรับไฟล์ก่อนส่งเข้าเครื่อง (ไม่แก้ไฟล์ต้นฉบับ):
        - IncludedApplications = เกม  -> ให้เฉพาะเกมผ่าน VPN (split tunnel) ระบบ/แอปอื่นใช้เน็ตปกติ
        - PersistentKeepalive = 25    -> ส่งสัญญาณเลี้ยง tunnel กันเราเตอร์/NAT ตัดทิ้งตอนเกมเงียบ"""
        try:
            with open(conf, encoding="utf-8-sig") as f:
                lines = f.read().replace(chr(13), "").split(chr(10))
        except Exception:
            return conf
        apps = str(config.get("wg_split_apps", "com.linecorp.LGRGS") or "").strip()   # ดีฟอลต์ = เฉพาะเกมผ่าน VPN - ถ้าทั้งเครื่องผ่าน VPN adbd ตอบกลับไม่ถึงพีซี -> adb offline/not found ทุกจอ ("" = ทั้งเครื่อง)
        ka = int(config.get("wg_keepalive", 25) or 0)
        mtu = int(config.get("wg_mtu", 1280) or 0)   # MuMu virtio NIC มี overhead - 1280 รองปลอดภัยสุด
        low = [l.strip().lower() for l in lines]
        out = []
        section = ""
        mtu_injected = False
        for l in lines:
            s = l.strip().lower()
            if s.startswith("[") and section == "[interface]":
                if apps and not any(x.startswith("includedapplications") for x in low):
                    out.append(f"IncludedApplications = {apps}")
                if mtu and not any(x.startswith("mtu") for x in low) and not mtu_injected:
                    out.append(f"MTU = {mtu}")
                    mtu_injected = True
            if s.startswith("["):
                section = s
            out.append(l)
        if ka and not any(x.startswith("persistentkeepalive") for x in low):
            while out and not out[-1].strip():
                out.pop()
            out.append(f"PersistentKeepalive = {ka}")
        tuned = os.path.join(tempfile.gettempdir(), f"wg_tuned_{self.device_id.replace(':', '_')}.conf")
        with open(tuned, "w", encoding="utf-8", newline=chr(10)) as f:
            f.write(chr(10).join(out).rstrip() + chr(10))
        return tuned

    def _wg_is_up(self):
        r = self.adb_shell("ip -o link show 2>/dev/null | grep -E ' tun[0-9]+:' || true", timeout=10)
        return bool((r.stdout or b"").strip())

    def _ensure_wireguard(self):
        """ต่อ WireGuard ในอีมูฯ จอนี้ (เรียกก่อนเปิดเกมทุกครั้ง - ต่ออยู่แล้วจะข้ามเร็ว)"""
        if _direct_game_only():
            return
        if _no_proxy_mode():
            self._wg_off = True
            return   # KILL_VPN_HARDCODED / no_proxy_mode: ใช้เน็ตเครื่อง/exness VPN - ไม่ต่อ WG ในอีมูฯ
        if int(config.get("use_host_vpn", 0) or 0):
            self._wg_off = True
            return   # host VPN mode: ไม่ต่อ WG ในอีมูฯ (host_wg_rotator.py คุม)
        if not int(config.get("wg_enabled", 1) or 0) or getattr(self, "_wg_off", False):
            return
        # ASN prune ปิดแล้ว - ไม่ลบไฟล์ตาม hostname (ดู _ASN_BLACKLIST)
        conf = self._wg_conf_for_device()
        if not conf and not getattr(self, "_wg_down_done", False):
            # ไม่ได้ไฟล์รอบนี้ แต่ tunnel เก่าจากรอบก่อนยังค้าง (อาจใช้กุญแจชนกับจออื่น) -> ปิดทิ้ง
            self._wg_down_done = True
            if self._wg_is_up() and not int(config.get("wg_lock", 1) or 0):   # wg_lock: tunnel ที่เปิดอยู่ห้ามปิด
                self.adb_shell(f"su -c 'am broadcast -f 0x20 -p {self.WG_PKG} "
                               f"-a {self.WG_PKG}.action.SET_TUNNEL_DOWN --es tunnel {self.WG_TUNNEL}'", timeout=20)
                print(f"[{self.device_id}] [WG] ปิด tunnel เก่าที่ค้างอยู่ (จอนี้ไม่มีไฟล์ config ของตัวเอง)")
        if not conf:
            if not getattr(self, "_wg_warned", False):
                self._wg_warned = True
                print(f"[{self.device_id}] [WG] ไม่มีไฟล์ .conf ในโฟลเดอร์ {config.get('wg_dir', 'wg')}/ - ข้าม (ใช้เน็ตปกติ)")
            return
        if getattr(self, "_wg_conf_applied", None) == conf and self._wg_is_up():
            return
        if getattr(self, "_wg_fail", 0) >= 2:
            return                          # จอนี้ต่อ VPN ไม่ขึ้นมา 2 รอบแล้ว - เลิกลอง (ไม่เสียเวลาทุกไอดี)
        try:
            self._wg_setup(conf)
            if getattr(self, "_wg_conf_applied", None) == conf and int(config.get("wg_probe", 1) or 0):
                # ต่อแล้ว -> ยิงเซิร์ฟเวอร์เกมผ่าน VPN ทันที: ไม่ตอบ/ถูกปฏิเสธ = IP นี้โดนบล็อก -> สลับเลย ไม่ต้องรอเกมพัง
                ip, code = self._net_probe()
                # ทดสอบไม่ได้ (ไม่มี curl / ip rule ใช้ไม่ได้ -> IP เป็น "-") = ไม่ตัดสิน ปล่อยเข้าเกม
                # (เดิมเครื่องที่ทดสอบไม่ได้ถูกนับว่าโดนบล็อกทุกเซิร์ฟเวอร์ -> สลับวนไม่ได้เข้าเกมเลย)
                if code == "NA" or ip in ("-", "", "NA"):
                    print(f"[{self.device_id}] [WG] ทดสอบเซิร์ฟเวอร์เกมไม่ได้บนเครื่องนี้ (IP {ip}) - ข้ามการทดสอบ เข้าเกมเลย")
                    code = "skip"
                if code in ("000", "403", "429") and not int(config.get("wg_lock", 1) or 0):   # wg_lock: โดน block ก็ใช้ต่อ
                    print(f"[{self.device_id}] [WG] เซิร์ฟเวอร์เกมไม่รับ IP {ip} ({os.path.basename(conf)}, code {code}) - สลับเซิร์ฟเวอร์")
                    self._wg_down()
                    self._wg_failover(conf, confirmed=True)
                    tries = getattr(self, "_wg_probe_tries", 0) + 1
                    self._wg_probe_tries = tries
                    if tries < int(config.get("wg_probe_max", 5)):
                        return self._ensure_wireguard()
                    print(f"[{self.device_id}] [WG] ลองแล้ว {tries} เซิร์ฟเวอร์ยังไม่ผ่าน - เล่นต่อแบบไม่มี VPN รอบนี้")
                    self._wg_probe_tries = 0
                    return
                self._wg_probe_tries = 0
                print(f"[{self.device_id}] [WG] เซิร์ฟเวอร์เกมตอบปกติผ่าน IP {ip} (code {code})")
            if getattr(self, "_wg_conf_applied", None) == conf:
                self._wg_fail = 0
            else:
                self._wg_fail = getattr(self, "_wg_fail", 0) + 1
                if self._wg_fail >= 2:
                    print(f"[{self.device_id}] [WG] ต่อ VPN ไม่ขึ้น 2 รอบติด - ปิด VPN ของจอนี้ไปจนกว่าจะเปิดบอทใหม่ "
                          f"(ถ้าเจอ 'pm ยังไม่เจอแอป' ด้วย = MuMu จอนี้ค้าง ให้รีสตาร์ทจอ)")
        except Exception as e:
            print(f"[{self.device_id}] [WG] ต่อไม่สำเร็จ: {e} - เล่นต่อด้วยเน็ตปกติ")

    def _wg_device_is_split(self):
        """tunnel ที่เปิดค้างในจอเป็นแบบ "เฉพาะเกม" ไหม (มี IncludedApplications)
        ไฟล์ที่เขียนช่วง 4-8 ต.ค. เป็นแบบทั้งเครื่อง -> adbd ตอบกลับไม่ถึงพีซี = adb timeout/offline
        ถ้าไม่ใช่แบบเฉพาะเกม -> คืน False ให้เขียนไฟล์ใหม่ทับ (ถ้าตั้ง wg_split_apps เป็น "" = ทั้งเครื่องโดยตั้งใจ ก็ปล่อย)"""
        if not str(config.get("wg_split_apps", "com.linecorp.LGRGS") or "").strip():
            return True
        try:
            r = self.adb_shell(f"su -c 'grep -c IncludedApplications /data/data/{self.WG_PKG}/files/{self.WG_TUNNEL}.conf'", timeout=10)
            n = int(((r.stdout or b"0").decode(errors="ignore").strip().splitlines() or ["0"])[0] or 0)
        except Exception:
            n = 0
        if n <= 0:
            print(f"[{self.device_id}] [WG] tunnel ที่เปิดอยู่เป็นแบบทั้งเครื่อง (ทำ adb หลุด) - เขียนใหม่เป็นแบบเฉพาะเกม")
        return n > 0

    def _wg_must_be_up(self):
        """wg_required (default 1): เปิดเกมได้เฉพาะตอน VPN ต่ออยู่ - เน็ตบ้านเข้าเกมไม่ได้
        ล้างตัวนับที่ทำให้ _ensure_wireguard ยอมแพ้ (_wg_fail / _wg_off / probe) แล้วลองใหม่เรื่อย ๆ
        ครบ wg_required_tries ยังไม่ขึ้น -> RestartTimeoutError (clear + เริ่มใหม่) แทนการเข้าเกมด้วยเน็ตบ้าน"""
        if _direct_game_only():
            return
        if _no_proxy_mode():
            # KILL_VPN / no_proxy_mode: 6 ชั้นก่อน login บน IP เดิม
            #   1) _spoof_mobile_network: ปลอม prop ให้รายงาน TYPE_MOBILE + carrier TH
            #   2) _bypass_arm: mitm rewrite + Frida flip
            #   3) _ip_meter_gate: ชน cap -> รอให้หลุดหน้าต่าง
            #   4) _churn_device_fingerprint: Android ID / GAID / GMS reset
            #   5) _airplane_bounce: ตัด socket เกม + หมุน session server-side
            #   6) _login_pace: jitter ก่อนยิง
            try:
                _spoof_mobile_network(self.adb_cmd, self.device_id)
                _bypass_arm(self.adb_cmd, self.device_id)
                if _webshare_mode() and not _mitm_enabled():
                    _webshare_apply_proxy(self.adb_cmd, self.device_id)
            except Exception as e:
                print(f"[{self.device_id}] [BYPASS] skip: {e}")
            _ip_meter_gate()
            try:
                _churn_device_fingerprint(self.adb_cmd, self.device_id)
                _airplane_bounce(self.adb_cmd, self.device_id)
            except Exception as e:
                print(f"[{self.device_id}] [FP-CHURN] skip: {e}")
            _login_pace()
            return
        if int(config.get("use_host_vpn", 0) or 0):
            return   # host VPN mode: VPN อยู่บน Windows host - ไม่ต้องเช็ค tunnel ในอีมูฯ
        if not int(config.get("wg_enabled", 1) or 0):
            return
        if not int(config.get("wg_required", 0) or 0):   # 0 = VPN ไม่ขึ้นก็เล่นต่อด้วยเน็ตบ้าน (แบบเดิม)
            return self._ensure_wireguard()
        if (int(config.get("wg_once", 1) or 0) and not getattr(self, "_wg_conf_applied", None)
                and not getattr(self, "_wg_started", False) and self._wg_is_up()
                and self._wg_device_is_split()):
            # ตอนเริ่ม: tunnel เปิดแช่อยู่แล้ว -> ใช้ต่อเลย ห้ามยุ่ง (ไม่เขียนไฟล์ใหม่/ไม่ปิดเปิด)
            self._wg_started = True
            self._wg_conf_applied = self._wg_conf_for_device() or "(เปิดอยู่แล้ว)"
            self._wg_last_conf = self._wg_conf_applied if os.path.isfile(str(self._wg_conf_applied)) else None
            print(f"[{self.device_id}] [WG] VPN เปิดอยู่แล้ว - ใช้ต่อ ไม่ยุ่ง")
            return
        if (int(config.get("wg_once", 1) or 0) and getattr(self, "_wg_started", False)
                and getattr(self, "_wg_conf_applied", None) and self._wg_is_up()):
            return                          # เปิดแช่อยู่ -> ห้ามยุ่ง (แม้ไฟล์ใน wg/ ถูกสร้างใหม่ตามรอบแล้วก็ตาม)
        self._wg_started = True
        tries = int(config.get("wg_required_tries", 10) or 10)
        for n in range(1, tries + 1):
            self._wg_off = False
            self._wg_fail = 0
            self._wg_probe_tries = 0
            self.last_activity_time = time.time()
            self._ensure_wireguard()
            if getattr(self, "_wg_conf_applied", None) and self._wg_is_up():
                return
            _c = self._wg_conf_for_device()
            _why = ("ไม่มีไฟล์ .conf ใน " + str(config.get("wg_dir", "wg")) + "/") if not _c else ("ใช้ " + os.path.basename(_c) + " แต่ tunnel ไม่ขึ้น")
            print(f"[{self.device_id}] [WG] VPN ยังไม่ขึ้น ({n}/{tries}) - {_why} - ลองใหม่...")
            if _c:
                # ไฟล์นี้ต่อไม่ขึ้น -> รอบหน้าสุ่มไฟล์อื่น (ไม่วนไฟล์เดิม 10 รอบ) ; เสียหมดทุกไฟล์ก็สุ่มจากทั้งหมดใหม่
                self.__dict__.setdefault("_wg_bad", set()).add(_c)
                self._wg_rand_conf = None
                # sub-round-robin: VPN ไม่ขึ้น 2 รอบ -> ขยับ sub-pool (ไม่วนรอ 10 รอบใน sub เดิม)
                if int(config.get("wg_sub_round_robin", 1) or 0) and n >= 2:
                    cur_idx = getattr(self, "_wg_sub_idx", 0)
                    self._wg_sub_idx = cur_idx + 1
                    print(f"[{self.device_id}] [WG] VPN ไม่ขึ้น {n} รอบ -> สลับ sub-pool (idx {self._wg_sub_idx})")
            else:
                self._wg_bad = set()        # ให้วนกลับไปลองทุกเซิร์ฟเวอร์ได้อีก
            _real_sleep(5)
        print(f"[{self.device_id}] [WG] ต่อ VPN ไม่ขึ้น {tries} รอบ - รีสตาร์ทไฟล์นี้แทนการเข้าเกมด้วยเน็ตบ้าน")
        raise WGNotUpError("wg_required: VPN not up")

    def _wg_setup(self, conf):
        if _no_proxy_mode():
            return   # KILL_VPN: ไม่ต่อ WG ใด ๆ
        pkg, name = self.WG_PKG, self.WG_TUNNEL
        # ทางลัด: ไฟล์ config นี้เคยเขียนลงเครื่องแล้ว (แค่ปิดไปตอนส่งไฟล์) -> สั่งเปิด tunnel อย่างเดียว ไม่ต้องส่งไฟล์ใหม่
        # (เทียบเวลาแก้ไฟล์ด้วย - server ส่งไฟล์ชื่อเดิมแต่เนื้อหาใหม่มา ต้องเขียนลงเครื่องใหม่)
        if getattr(self, "_wg_conf_written", None) == (conf, os.path.getmtime(conf)):
            self.adb_shell(f"su -c 'am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_UP --es tunnel {name}'",
                           timeout=20)
            for _ in range(8):
                _real_sleep(0.5)
                if self._wg_is_up():
                    self._wg_conf_applied = conf
                    print(f"[{self.device_id}] [WG] ต่อ VPN แล้ว ({os.path.basename(conf)})")
                    return
            self._wg_conf_written = None    # ไม่ขึ้น -> รอบนี้ทำแบบเต็มต่อเลย
        # 1) ลงแอป WireGuard ถ้ายังไม่มี - เช็คจากโฟลเดอร์แอปในเครื่อง (ไม่พึ่ง pm ที่ตอบช้าตอนเครื่องโหลดหนัก)
        #    เคยเจอ: pm ตอบไม่ทัน -> นึกว่ายังไม่ลง -> ติดตั้ง 17 MB ซ้ำทุกจอทุกรอบ -> pm ยิ่งช้า หาแม้แต่ตัวเกมไม่เจอ
        if not getattr(self, "_wg_installed", False):
            r = self.adb_shell(f"su -c 'test -d /data/data/{pkg} && echo YES'", timeout=15)
            if b"YES" in (r.stdout or b""):
                self._wg_installed = True
            elif getattr(self, "_wg_install_tried", False):
                print(f"[{self.device_id}] [WG] ติดตั้ง WireGuard ไปแล้วรอบนี้แต่ยังไม่เห็นแอป - ไม่ติดตั้งซ้ำ (ข้าม VPN ของจอนี้ไปก่อน)")
                return
            else:
                apk = _wg_apk_path()
                if not apk:
                    print(f"[{self.device_id}] [WG] ไม่มีไฟล์แอป WireGuard (โหลดไม่ได้) - ข้าม")
                    return
                self._wg_install_tried = True
                print(f"[{self.device_id}] [WG] ติดตั้งแอป WireGuard (ครั้งเดียว)...")
                self.adb_run([self.adb_cmd, "-s", self.device_id, "install", "-r", apk], timeout=180)
                r = self.adb_shell(f"su -c 'test -d /data/data/{pkg} && echo YES'", timeout=15)
                self._wg_installed = b"YES" in (r.stdout or b"")

        # 2) เขียนไฟล์ tunnel + ตั้งค่าแอป (ต้องปิดแอปก่อน ไม่งั้นมันเขียนทับ)
        self.adb_shell(f"am force-stop {pkg}")
        safe_dev = self.device_id.replace(":", "_")
        tmp_conf = f"/data/local/tmp/wg_{safe_dev}.conf"
        tmp_pb = f"/data/local/tmp/wg_{safe_dev}.pb"
        local_pb = os.path.join(tempfile.gettempdir(), f"wg_{safe_dev}.pb")
        # DataStore (protobuf) ของแอป: allow_remote_control_intents = true
        key = b"allow_remote_control_intents"
        entry = b"\x0a" + bytes([len(key)]) + key + b"\x12\x02\x08\x01"
        with open(local_pb, "wb") as f:
            f.write(b"\x0a" + bytes([len(entry)]) + entry)
        # คำสั่ง root เขียนเป็นสคริปต์แล้วรันทีเดียว - su ของ MuMu กิน $ / quote ถ้าส่งเป็นสตริงตรง ๆ
        d = f"/data/data/{pkg}"
        tmp_sh = f"/data/local/tmp/wg_{safe_dev}.sh"
        local_sh = os.path.join(tempfile.gettempdir(), f"wg_{safe_dev}.sh")
        script = chr(10).join([
            f"mkdir -p {d}/files/datastore",
            f"cp {tmp_conf} {d}/files/{name}.conf",
            f"cp {tmp_pb} {d}/files/datastore/settings.preferences_pb",
            f"U=$(stat -c %u {d})",
            f"chown -R $U:$U {d}/files",
            f"chmod -R 700 {d}/files",
            f"restorecon -R {d}/files 2>/dev/null",
            f"rm -f {tmp_conf} {tmp_pb}",
            # อนุญาตสร้าง VPN ล่วงหน้า (ไม่ต้องกดยืนยันบนจอ) - ยิงทั้งแบบมี --user และไม่มี กัน Android ไม่รับ format เดียว
            f"cmd appops set --user 0 {pkg} ACTIVATE_VPN allow 2>/dev/null",
            f"cmd appops set {pkg} ACTIVATE_VPN allow",
            # Android 12 ห้ามแอปเปิด VpnService จากเบื้องหลัง -> ใส่ไว้ในรายการยกเว้นประหยัดแบต
            f"cmd deviceidle whitelist +{pkg}",
            # บังคับให้ WireGuard เป็น always-on VPN กัน Android บล็อก service background
            f"settings put global always_on_vpn_app {pkg} 2>/dev/null",
            # kill-switch: tunnel down = ห้ามออกเน็ตเลย (กันบ้านไหล 27.130.*)
            f"settings put global always_on_vpn_lockdown {int(bool(int(config.get('wg_lockdown', 1) or 0)))} 2>/dev/null",
            # เปิด MainActivity ก่อน - app ต้อง initialize DataStore (อ่าน allow_remote_control_intents) ก่อน receiver จะยอมรับ broadcast
            # --activity-no-animation + ยิง HOME ทันที = ไม่โผล่ค้างบนจออีมู (ยังได้ initialize DataStore ในเบื้องหลังช่วง sleep)
            f"am start -W --activity-no-animation -n {pkg}/.activity.MainActivity >/dev/null 2>&1",
            f"input keyevent 3 >/dev/null 2>&1",
            f"sleep 1",
            # สั่งเปิด tunnel 3 ครั้ง (บาง MuMu รับ broadcast ครั้งแรกไม่ทัน app ยังไม่ bind receiver)
            f"am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_UP --es tunnel {name}",
            f"sleep 1",
            f"am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_UP --es tunnel {name}",
            f"sleep 1",
            f"am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_UP --es tunnel {name}",
            f"rm -f {tmp_sh}",
            "",
        ])
        with open(local_sh, "w", newline=chr(10)) as f:   # ไฟล์ sh ต้องเป็น LF
            f.write(script)
        self._wg_last_conf = conf
        for src, dst in ((self._wg_tuned_conf(conf), tmp_conf), (local_pb, tmp_pb), (local_sh, tmp_sh)):
            self.adb_run([self.adb_cmd, "-s", self.device_id, "push", src, dst], timeout=30)
        self.adb_shell(f"su -c 'sh {tmp_sh}'", timeout=30)   # ต้องครอบ quote: su ของ MuMu รับแค่คำถัดไปคำเดียว
        for _ in range(10):
            _real_sleep(1)
            if self._wg_is_up():
                self._wg_conf_applied = conf
                self._wg_conf_written = (conf, os.path.getmtime(conf))
                print(f"[{self.device_id}] [WG] ต่อ VPN แล้ว ({os.path.basename(conf)})")
                return
        print(f"[{self.device_id}] [WG] สั่งต่อแล้วแต่ยังไม่เห็น tunnel ภายใน 10 วิ ({os.path.basename(conf)})")

    def _clear_proxy_for_device(self):
        """Best-effort clean-up for proxy settings when disabled or restarting.
        (ถ้าอยู่ในโหมด Proxy Webshare หรือมี proxy_injector.py คุมอยู่ จะไม่ลบ proxy ทิ้ง)"""
        if _direct_game_only():
            return True
        if _webshare_mode():
            if not bool(int(config.get("proxy_game_uid_only", 0) if config.get("proxy_game_uid_only", 0) is not None else 0)):
                _webshare_apply_proxy(self.adb_cmd, self.device_id)
            return True
        if _iter_ws_bridge_control_ports(device_id=self.device_id):
            return True
        try:
            # ":0" = ล้าง proxy แบบที่ Android ยอมรับแน่นอน (ใส่ "" บางเวอร์ชันไม่ถือว่าล้าง) แล้วลบคีย์ทิ้ง
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "settings", "put", "global", "http_proxy", ":0"], timeout=12)
            for key in ("http_proxy", "global_http_proxy_host", "global_http_proxy_port", "proxy_exclusion_list"):
                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "settings", "delete", "global", key], timeout=12)
            return True
        except Exception:
            return False

    def _resolve_game_activity(self):
        """หา launcher activity จริงของเกมจากเครื่อง (ชื่อเปลี่ยนตามเวอร์ชันเกม) แล้ว cache ไว้
        - เดิม hardcode .LineRangersAdr ซึ่งบางเวอร์ชัน/บาง emu ไม่มี -> Activity class does not exist
        - ถาม pm/dumpsys หลายทาง + verify ด้วย pm dump ก่อน cache"""
        cached = getattr(self, "_game_activity", None)
        if cached:
            return cached

        pkg = "com.linecorp.LGRGS"
        candidates = []

        # 1) cmd package resolve-activity --brief
        try:
            r = self.adb_run([
                self.adb_cmd, "-s", self.device_id, "shell",
                "cmd", "package", "resolve-activity", "--brief", pkg
            ], timeout=8)
            out = (r.stdout or b"").decode("utf-8", "ignore")
            for line in out.splitlines():
                line = line.strip()
                if line.startswith(pkg + "/"):
                    candidates.append(line)
        except Exception:
            pass

        # 2) dumpsys package -> android.intent.action.MAIN filters
        if not candidates:
            try:
                r = self.adb_run([
                    self.adb_cmd, "-s", self.device_id, "shell",
                    "dumpsys", "package", pkg
                ], timeout=10)
                out = (r.stdout or b"").decode("utf-8", "ignore")
                in_main = False
                for raw in out.splitlines():
                    s = raw.strip()
                    if "android.intent.action.MAIN" in s:
                        in_main = True
                        continue
                    if in_main and s.startswith(pkg + "/"):
                        act = s.split()[0]
                        if act not in candidates:
                            candidates.append(act)
                        in_main = False
            except Exception:
                pass

        # 3) known fallbacks (เผื่อ dumpsys ตอบช้า/พัง)
        for fb in (f"{pkg}/.LineRangersAdr",
                   f"{pkg}/.LineRangers",
                   f"{pkg}/com.linecorp.common.activity.LineActivity"):
            if fb not in candidates:
                candidates.append(fb)

        # verify ด้วย pm dump: activity ต้องโผล่ใน output จริง ถึงจะใช้ได้
        try:
            r = self.adb_run([
                self.adb_cmd, "-s", self.device_id, "shell",
                "pm", "dump", pkg
            ], timeout=10)
            dump = (r.stdout or b"").decode("utf-8", "ignore")
        except Exception:
            dump = ""

        for cand in candidates:
            short = cand.split("/", 1)[1]
            full = short if short.startswith(".") is False else pkg + short
            if (short and short in dump) or (full and full in dump) or not dump:
                self._game_activity = cand
                print(f"[{self.device_id}] [APP] Launcher activity: {cand}")
                return cand

        self._game_activity = candidates[0]
        print(f"[{self.device_id}] [APP] Launcher activity (unverified): {self._game_activity}")
        return self._game_activity

    def _check_device_identity(self):
        """ตรวจสอบว่าเครื่องนี้มี fingerprint ซ้ำกับอีกรายหรือไม่ (MuMu clone)"""
        if not config.get("device_identity_check", 1):
            return True
        try:
            is_dup, dup_with, sig = _device_identity_duplicate_check(self.adb_cmd, self.device_id)
            if not sig:
                print(f"[{self.device_id}] [DEVICE-FP] ไม่ได้อ่าน fingerprint จากเครื่องได้ - ข้ามตรวจเช็คชั่วคราว")
                return True
            if is_dup:
                print(f"[{self.device_id}] [DEVICE-FP] DUPLICATE! fingerprint ซ้ำกับ {dup_with} -> ไม่ควร login ต่อ")
                if config.get("device_identity_block_on_duplicate", 1):
                    self.device_identity_issue = True
                    return False
            else:
                print(f"[{self.device_id}] [DEVICE-FP] OK: android_id/serial/mac unique in this session")
            return True
        except Exception as e:
            print(f"[{self.device_id}] [DEVICE-FP] check failed: {e}")
            return True

    def _maybe_rotate_on_net_popup(self, tag="fixnet"):
        """เจอป๊อปอัพเน็ต (fixnet / fixnet1 / fixnetv2 / fixnetv3) ระหว่างทาง — ใช้หลักการสลับเดียวกับ proxy_injector.py:
        - ทันทีที่เจอ (#1 เป็นต้นไป และเว้นอย่างน้อย 2.5 วิระหว่างการสลับ) -> ส่ง alert2-clear สลับ IP + ตัด socket ค้างทันที (drop_active=True)
        - ใช้หน้าต่าง 150 วิ กันกรณี spinner ค้างนานแล้ว counter รีเซ็ตจนไม่ยอมสลับ Proxy
        - ถ้าสลับ Proxy ครบ 3 รอบแล้วยังติดซ้ำ (หรือค้างครบ 8 ครั้ง) -> force-stop เปิดแอปใหม่ทันที"""
        if _direct_game_only():
            return False
        now = time.time()
        last_ts = getattr(self, "_net_popup_streak_ts", 0.0)
        streak = getattr(self, "_net_popup_streak", 0)
        streak = (streak + 1) if (now - last_ts <= 150.0) else 1
        self._net_popup_streak = streak
        self._net_popup_streak_ts = now

        has_ws_bridge = _webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))
        if has_ws_bridge:
            self._proxy_verified_ok = False
            self._proxy_had_fail = True
            last_rot = getattr(self, "_net_last_rot_ts", 0.0)
            rotated_now = False
            if streak == 1 or (now - last_rot >= 8.0):
                reason = f"alert2-clear {self.device_id}"
                rotated = _rotate_ws_bridge_http(reason, device_id=self.device_id)
                if not rotated:
                    _signal_host_vpn_rotate(reason, device_id=self.device_id)
                self._net_last_rot_ts = now
                hard_ts = getattr(self, "_net_hard_rotate_ts", 0.0)
                hard_cnt = getattr(self, "_net_hard_rotate_count", 0)
                hard_cnt = (hard_cnt + 1) if (now - hard_ts <= 180.0) else 1
                self._net_hard_rotate_count = hard_cnt
                self._net_hard_rotate_ts = now
                rotated_now = True
                print(f"[{self.device_id}] [NET] พบ {tag} (#{streak}) -> สลับ Proxy ทันที (alert2-clear, รอบสลับ #{hard_cnt})")
            else:
                hard_cnt = getattr(self, "_net_hard_rotate_count", 0)

            max_hard = 4 if getattr(self, "_wg_past_login", False) else 3
            if hard_cnt >= max_hard or streak >= 10:
                print(f"[{self.device_id}] [NET] สลับ Proxy แล้วยังติด {tag} วนซ้ำ ({hard_cnt} รอบ, #{streak}) -> force-stop เปิดแอปใหม่!")
                self._net_hard_rotate_count = 0
                self._net_popup_streak = 0
                self._need_restart = True
                self._need_tproxy_repair = True
                try:
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "shell",
                                  "am", "force-stop", "com.linecorp.LGRGS"])
                except Exception:
                    pass
                return True
            return rotated_now

        need = 6 if getattr(self, "_wg_past_login", False) else 5
        if streak > need:
            self._net_popup_streak = 0
            self._proxy_verified_ok = False
            self._proxy_had_fail = True
            _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)
            return True
        return False

    def open_app(self):
        self.last_activity_time = time.time()
        self._need_restart = False
        self._netpopup_count = 0
        self._fixnetv3_count = 0
        self._net_popup_streak = 0
        self._net_popup_streak_ts = 0.0
        self._net_hard_rotate_count = 0
        """เปิดแอป LINE Rangers ด้วยคำสั่ง am start / monkey (เร็วกว่าคลิก icon.png)"""
        if not _direct_game_only():
            self._pause_monitor_cap = True
            self._screen = None
            self._screen_ts = time.time()
            try:
                self._clear_proxy_for_device()
                if _webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id)):
                    if getattr(self, "_need_tproxy_repair", False):
                        self._need_tproxy_repair = False
                        try:
                            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                        except Exception:
                            pass
                        _rot_on_repair = ""
                        if getattr(self, "_proxy_had_fail", False) or int(config.get("proxy_rotate_every_reroll", 0) or 0):
                            self._proxy_had_fail = False
                            if (time.time() - getattr(self, "_net_last_rot_ts", 0.0)) >= 3.0:
                                self._net_last_rot_ts = time.time()
                                _rot_on_repair = f"alert2-clear {self.device_id}"
                        _webshare_reset_and_reinject_device(self.adb_cmd, self.device_id, rotate_reason=_rot_on_repair)
                    # Sticky Good Proxy: ถ้า Proxy ตัวปัจจุบันเพิ่งผ่าน warmup หรือเพิ่งเข้าเกมสำเร็จ ไม่ต้องทิ้ง IP ดีไปสุ่มเสี่ยงตัวใหม่
                    # จะหมุนเฉพาะเมื่อรอบก่อนมีปัญหา (_proxy_had_fail -> alert2-clear) หรือเปิด config proxy_rotate_every_reroll=1
                    elif int(config.get("proxy_rotate_every_reroll", 0) or 0) or getattr(self, "_proxy_had_fail", False):
                        _had_fail_rot = getattr(self, "_proxy_had_fail", False)
                        self._proxy_had_fail = False
                        if (time.time() - getattr(self, "_net_last_rot_ts", 0.0)) >= 4.0:
                            self._net_last_rot_ts = time.time()
                            _rot_reason = f"alert2-clear {self.device_id}" if _had_fail_rot else f"reroll {self.device_id}"
                            _signal_host_vpn_rotate(_rot_reason, device_id=self.device_id)
                # KILL_VPN mode: ฆ่า WG app + ลบ tunnel ค้างบน emulator (ใช้ ExpressVPN บน Windows แทน)
                if _no_proxy_mode():
                    self._force_kill_wg_on_emu()
                elif int(config.get("wg_after_login", 0) or 0):
                    self._wg_down()          # wg_after_login: ส่งไฟล์+ล็อกอินด้วยเน็ตปกติ แล้วค่อยต่อ VPN หลังเข้าเกม
                else:
                    self._wg_must_be_up()    # wg_enabled: ต่อ VPN แยกของจอนี้ (IP ไม่ซ้ำจออื่น) - ไม่ขึ้นห้ามเปิดเกม
                sleep(0.5)
            finally:
                self._screen = None
                self._screen_ts = time.time()
                self._pause_monitor_cap = False
        if not self._check_device_identity():
            print(f"[{self.device_id}] [DEVICE-FP] หยุด login: device identity ซ้ำ/clone -> ข้ามไฟล์นี้ไป")
            return False
        # เช็คว่าเกมติดตั้งอยู่ไหม - retry 3 รอบก่อนตัดสิน
        # (ตอน VM เพิ่งบูต pm อาจตอบว่างเปล่าทั้งที่แอปติดตั้งอยู่ -> อย่าเพิ่งฟันธงจากรอบเดียว)
        try:
            app_found = False
            pm_answered_absent = False
            for pm_attempt in range(3):
                pm_res = self.adb_run([
                    self.adb_cmd, "-s", self.device_id, "shell",
                    "pm", "path", "com.linecorp.LGRGS"
                ], timeout=8)
                pm_out = (pm_res.stdout or b"").decode("utf-8", "ignore").strip()
                pm_stderr = (pm_res.stderr or b"").decode("utf-8", "ignore").strip()
                if "package:" in pm_out or "com.linecorp.lgrgs" in pm_out.lower():
                    app_found = True
                    break
                if pm_res.returncode == 0 and not pm_stderr:
                    pm_answered_absent = True
                    break
                pm_err = (pm_stderr + " " + pm_out).strip()
                if "not found" in pm_err.lower() or "offline" in pm_err.lower():
                    # adb หลุดจอนี้ (ไม่ใช่แอปหาย) -> ต่อพอร์ตใหม่ก่อนลองรอบถัดไป
                    self.adb_run([self.adb_cmd, "connect", self.device_id], timeout=8)
                elif not pm_answered_absent:
                    # pm ตอบช้า/พังตอนเครื่องหนัก -> เช็คโฟลเดอร์ APK จริงใน /data/app (ไม่เช็ค /data/data เพราะ mkdir สร้างได้)
                    d = self.adb_shell("su -c 'ls -d /data/app/*/com.linecorp.LGRGS* /data/app/com.linecorp.LGRGS* 2>/dev/null | head -n 1'", timeout=10)
                    if b"com.linecorp.LGRGS" in (d.stdout or b""):
                        app_found = True
                        break
                print(f"[{self.device_id}] [WARN] pm ยังไม่เจอแอป (รอบ {pm_attempt+1}/3) "
                      f"[{pm_err[:80] or 'ว่าง'}] - รอ 2 วิแล้วเช็คใหม่...")
                sleep(2)
            if not app_found:
                print(f"[{self.device_id}] ⛔ ไม่พบแอป com.linecorp.LGRGS บนเครื่องนี้! (เช็คแล้ว 3 รอบ - ยังไม่ได้ติดตั้ง/ชื่อ package ไม่ตรง/เครื่อง ghost) - หยุด retry")
                # ปักธงไว้: เครื่องนี้ไม่มีแอป → ห้ามย้ายไฟล์ไปโฟลเดอร์ไหนทั้งนั้น
                # และให้ลูปหลักหยุดหยิบไฟล์ใหม่ (ไฟล์ค้างไว้ในคิวเหมือนเดิม)
                self.app_missing = True
                return False
            self.app_missing = False
        except Exception as e:
            print(f"[{self.device_id}] [WARN] เช็ค package ไม่ได้: {e} - ลองเปิดต่อ")

        attempt = 0
        while attempt < 5:
            attempt += 1
            try:
                # สลับวิธีเปิด: am start กับ monkey
                if attempt % 2 == 1:
                    res = self.adb_run([
                        self.adb_cmd, "-s", self.device_id, "shell",
                        "am", "start", "-S", "-n",
                        self._resolve_game_activity()
                    ], timeout=10)
                else:
                    res = self.adb_run([
                        self.adb_cmd, "-s", self.device_id, "shell",
                        "monkey", "-p", "com.linecorp.LGRGS",
                        "-c", "android.intent.category.LAUNCHER", "1"
                    ], timeout=10)

                # เก็บ output ของคำสั่งเปิดแอปไว้ดูสาเหตุจริงตอนเปิดไม่ติด
                launch_out = ""
                try:
                    launch_out = ((res.stdout or b"").decode("utf-8", "ignore") +
                                  (res.stderr or b"").decode("utf-8", "ignore")).strip().replace("\n", " | ")
                except Exception:
                    pass

                sleep(3)

                # ตรวจว่าแอปยังรันอยู่ด้วย pidof
                try:
                    pid_result = subprocess.run(
                        [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                        capture_output=True, text=True, timeout=5
                    )
                    pid = pid_result.stdout.strip()
                except Exception:
                    pid = ""

                if pid:
                    print(f"[{self.device_id}] ✓ App running (PID: {pid}) - attempt {attempt}")
                    return True
                else:
                    print(f"[{self.device_id}] ✗ App crashed/bounced! (attempt {attempt}) Retrying... | สาเหตุจาก launch: {launch_out[:250] or '(ไม่มี output)'}")
                    sleep(2)

            except Exception as e:
                print(f"[{self.device_id}] Error opening app (attempt {attempt}): {e}")
                sleep(2)

        print(f"[{self.device_id}] Failed to open app after 5 attempts!")
        return False

    def backup_game_data(self, hero_prefix=None):
        try:
            print(f"[{self.device_id}] กำลังสำรองข้อมูลเกม...")
            backup_dir = "backup-id"
            if not os.path.exists(backup_dir):
                os.makedirs(backup_dir)
            
            original_name = getattr(self, "current_original_filename", "unknown.xml")
            if not original_name.endswith(".xml"): original_name += ".xml"
            # เก็บไฟล์กลางทาง (เจอฮีโร่ตอนสุ่ม -> backup_complete) จบก่อนถึงขั้นเช็ค Ruby/ตั๋วตอนท้าย
            # ถ้ายังไม่ได้อ่านรอบนี้ -> อ่านก่อนเก็บ ชื่อไฟล์จะได้มี ruby[x]+ticket[y] ครบ
            self._ensure_ruby_ticket()
            original_name = self._ruby_ticket_filename(original_name)

            # Use hero_prefix if provided, else use config/default
            prefix = hero_prefix or config.get('filename_prefix', 'conyfly')
            dest_filename = f"{prefix}-{original_name}"
            dest_path = os.path.join(backup_dir, dest_filename)
            source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
            temp_path = f"/data/local/tmp/backup_{self.device_id.replace(':','_')}.xml"
            
            self.adb_shell(f"su -c 'cp {source_path} {temp_path}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_path}'")
            res = subprocess.run([self.adb_cmd, "-s", self.device_id, "pull", temp_path, dest_path], 
                                 capture_output=True, timeout=15)
            self.adb_shell(f"su -c 'rm {temp_path}'")
            if os.path.exists(dest_path):
                print(f"[{self.device_id}] สำรองข้อมูลสำเร็จ: {dest_path}")
                return True
            else:
                print(f"[{self.device_id}] สำรองข้อมูลล้มเหลว: {res.stderr.decode()}")
                return False
        except Exception as e:
            print(f"[{self.device_id}] เกิดข้อผิดพลาดในการสำรองข้อมูล: {e}")
            return False

    def backup_failed_game_data(self):
        try:
            print(f"[{self.device_id}] ตรวจไม่พบฮีโร่ - กำลังสำรองข้อมูลไปยัง not-found...")
            backup_dir = "not-found"
            if not os.path.exists(backup_dir):
                os.makedirs(backup_dir)
            
            original_name = getattr(self, "current_original_filename", "unknown.xml")
            if not original_name.endswith(".xml"): original_name += ".xml"
            
            dest_filename = f"FAIL-{original_name}"
            dest_path = os.path.join(backup_dir, dest_filename)
            source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
            temp_path = f"/data/local/tmp/fail_backup_{self.device_id.replace(':','_')}.xml"
            
            self.adb_shell(f"su -c 'cp {source_path} {temp_path}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_path}'")
            res = subprocess.run([self.adb_cmd, "-s", self.device_id, "pull", temp_path, dest_path], 
                                 capture_output=True, timeout=15)
            self.adb_shell(f"su -c 'rm {temp_path}'")
            if os.path.exists(dest_path):
                print(f"[{self.device_id}] สำรองข้อมูลล้มเหลวสำเร็จ: {dest_path}")
                return True
            return False
        except Exception as e:
            print(f"[{self.device_id}] Error backup failed data: {e}")
            return False

    def backup_failed_login(self):
        try:
            print(f"[{self.device_id}] ล็อกอินล้มเหลว/ติด apple - กำลังสำรองข้อมูลไปยัง login-fail...")
            filename_prefix = config.get('filename_prefix', 'conyfly')
            backup_dir = "login-fail"
            if not os.path.exists(backup_dir):
                os.makedirs(backup_dir)
            file_count = len([f for f in os.listdir(backup_dir) if f.startswith(filename_prefix)])
            next_num = file_count + 1
            source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
            dest_path = os.path.join(backup_dir, f"{filename_prefix}-loginfail{next_num}_LINE_COCOS_PREF_KEY_.xml")
            self.adb_shell("su -c 'chmod 777 /data/data/com.linecorp.LGRGS/shared_prefs'")
            self.adb_shell(f"su -c 'chmod 777 {source_path}'")
            subprocess.run([self.adb_cmd, "-s", self.device_id, "pull", source_path, dest_path], 
                           capture_output=True, timeout=15)
            if os.path.exists(dest_path):
                print(f"[{self.device_id}] ย้ายไฟล์ไป login-fail สำเร็จ: {dest_path}")
                return True
            return False
        except Exception as e:
            print(f"[{self.device_id}] Error backup failed login: {e}")
            return False

    def backup_to_backupxml(self):
        try:
            if not self.current_original_filename:
                return False
            current_dir = os.path.dirname(os.path.abspath(__file__))
            queue_dir = os.path.join(current_dir, queue_folder_names()[0])   # โฟลเดอร์คิวตัวแรกตาม config (input-id)
            print(f"[{self.device_id}] ย้ายไฟล์ {self.current_original_filename} กลับเข้าคิว ({os.path.basename(queue_dir)}/) เพื่อวนเข้าใหม่...")
            os.makedirs(queue_dir, exist_ok=True)
            source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
            dest_path = os.path.join(queue_dir, self.current_original_filename)
            self.adb_shell("su -c 'chmod 777 /data/data/com.linecorp.LGRGS/shared_prefs'")
            self.adb_shell(f"su -c 'chmod 777 {source_path}'")
            subprocess.run([self.adb_cmd, "-s", self.device_id, "pull", source_path, dest_path], 
                           capture_output=True, timeout=15)
            if os.path.exists(dest_path):
                print(f"[{self.device_id}] ย้ายไฟล์กลับเข้าคิวสำเร็จ: {dest_path}")
                return True
            return False
        except Exception as e:
            print(f"[{self.device_id}] Error backup back to backupxml: {e}")
            return False

    def auto_trade(self):
        try:
            trade_count_target = config.get('trade_count', 0)
            if trade_count_target <= 0: return "complete"
            print(f"[{self.device_id}] Starting Auto Trade ({trade_count_target} times)")
            current_trades = 0
            while current_trades < trade_count_target:
                self.capture_screen()
                img = self._screen_color
                critical = check_critical_errors(self, img, "auto_trade")
                if critical: return critical
                # First step: buy (272, 396)
                self.tap(272, 396)
                time.sleep(1)
                # Confirm step: buy_confirm (480, 420)
                self.tap(480, 420)
                time.sleep(1.2)
                # Success step: buy_ok (480, 420)
                self.tap(480, 420)
                current_trades += 1
                time.sleep(0.5)
                print(f"[{self.device_id}] Trade {current_trades}/{trade_count_target} complete")
            return "complete"
        except Exception as e:
            print(f"[{self.device_id}] Auto trade error: {e}")
            return "error"



    def _find_all_in_screen(self, template_path, similarity=0.85, min_dist=None):
        """หา 'ทุกตำแหน่ง' ของรูปบนจอล่าสุด (ไม่ใช่แค่จุดที่คะแนนสูงสุด) คืน list ของ (cx, cy, score)

        ใช้กับปุ่ม/การ์ดที่มีหลายใบเหมือนกันบนจอเดียว (เช่น การ์ดรับของ 7 วัน)
        เดิม _find_in_screen คืนแค่จุดเดียว = กดใบเดิมซ้ำแล้วซ้ำอีก ใบอื่นไม่เคยโดนกด
        """
        if self._screen is None:
            return []
        tmpl = self._get_template(template_path)
        if tmpl is None:
            return []
        th, tw = tmpl.shape[:2]
        if self._screen.shape[0] < th or self._screen.shape[1] < tw:
            return []
        res = cv2.matchTemplate(self._screen, tmpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= similarity)
        cands = sorted(((float(res[y, x]), int(x), int(y)) for y, x in zip(ys, xs)), reverse=True)
        if min_dist is None:
            min_dist = max(8, min(tw, th) // 2)
        picked = []
        for sc, x, y in cands:
            cx, cy = x + tw // 2, y + th // 2
            if all(abs(cx - px) >= min_dist or abs(cy - py) >= min_dist for px, py, _ in picked):
                picked.append((cx, cy, sc))
        picked.sort(key=lambda t: (t[1] // max(1, th), t[0]))     # เรียงบนลงล่าง ซ้ายไปขวา
        return picked

    # รูปเครื่องหมายถูกบนการ์ดรับของ 7 วัน - นับจำนวนตอนรับของเสร็จ (ดู count_check7day)
    CHECK7DAY_IMG = "img/check7day.bmp"
    CHECK7DAY_DIR = "7day-check"

    def count_check7day(self, samples=3, gap=0.6):
        """นับว่าบนหน้ารับของ 7 วันมีเครื่องหมายถูก (check7day) ทั้งหมดกี่อัน - คืนจำนวน (int)

        เรียกตอน "รับของครบแล้วแต่ยังไม่ปิดหน้าต่าง" เท่านั้น ไอคอนนี้อยู่บนการ์ดในหน้านั้น
        จำนวนที่ได้จะถูกเอาไปใส่หน้าชื่อไฟล์ตอนส่งออกไป 7day-check/ (ดู _export_7day_check)

        จับจอหลายเฟรมแล้วเอาค่ามากที่สุด เพราะบางเฟรมโดนอนิเมชัน/ป๊อปอัพบังไอคอนบางอัน
        min_dist กว้างกว่าค่าปกติ (80% ของขนาดรูป) กันนับไอคอน "อันเดียวกัน" ซ้ำจาก
        match ที่เหลื่อมกันไม่กี่พิกเซล - การ์ดแต่ละใบห่างกันราว 50px อยู่แล้ว
        """
        tmpl = self._get_template(self.CHECK7DAY_IMG)
        if tmpl is None:
            print(f"[{self.device_id}] [7DAY] [WARN] ไม่มีรูป {os.path.basename(self.CHECK7DAY_IMG)} ใน img/ "
                  f"- นับ check7day ไม่ได้ (นับเป็น 0)")
            return 0
        th, tw = tmpl.shape[:2]
        try:
            sim = float(config.get("check7day_similarity", 0.85))
        except Exception:
            sim = 0.85
        min_dist = max(8, int(min(tw, th) * 0.8))
        best = 0
        for i in range(1, max(1, samples) + 1):
            try:
                self.capture_screen()
                hits = self._find_all_in_screen(self.CHECK7DAY_IMG, similarity=sim, min_dist=min_dist)
            except Exception as e:
                print(f"[{self.device_id}] [7DAY] นับ check7day รอบที่ {i} ไม่สำเร็จ: {e}")
                continue
            print(f"[{self.device_id}] [7DAY] นับ check7day รอบที่ {i}/{samples}: เจอ {len(hits)} อัน")
            best = max(best, len(hits))
            if i < samples:
                sleep(gap)
        print(f"[{self.device_id}] [7DAY] สรุป: เจอ check7day ทั้งหมด {best} อัน "
              f"(จะส่งไฟล์ออกไป {self.CHECK7DAY_DIR}/ ตอนจบงานทั้งหมด)")
        return best

    def _export_7day_check(self, file_path, count):
        """ย้ายไฟล์บัญชีไป 7day-check/ ตั้งชื่อ "[7=จำนวนที่เจอ check7day]+ชื่อเดิม" - คืน True ถ้าย้ายสำเร็จ

        ถูกเรียกจาก handle_success ตอนจบไฟล์ = งาน box (ถ้าเปิดไว้) ทำจบไปแล้วแน่นอน
        """
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] ⛔ ไม่มีแอปบนเครื่องนี้ — ไม่ย้ายไฟล์ {os.path.basename(file_path)} ปล่อยไว้ที่เดิม")
            return True
        # adb หลุด/offline → ยังเชื่อผลไม่ได้ เก็บไฟล์คาคิวไว้ก่อน
        if not self.device_is_online():
            self._keep_file_in_queue(file_path, "adb offline/หลุดการเชื่อมต่อ")
            return True
        try:
            dst_dir = self.CHECK7DAY_DIR
            os.makedirs(dst_dir, exist_ok=True)
            base = self._ruby_ticket_filename(os.path.basename(file_path))
            stem, ext = os.path.splitext(base)
            # [7=จำนวน] ไว้ "ข้างหน้า" ชื่อเดิม - เรียงในโฟลเดอร์แล้วบัญชีที่ได้เท่ากันอยู่ติดกัน
            dst = os.path.join(dst_dir, f"[7={count}]+{base}")
            # ชื่อชนกับไฟล์เดิมในโฟลเดอร์ (บัญชีชื่อซ้ำ/เอากลับมารันอีกรอบ) - เติมลำดับต่อท้าย
            seq = 2
            while os.path.exists(dst):
                dst = os.path.join(dst_dir, f"[7={count}]+{stem}_{seq}{ext}")
                seq += 1
            shutil.move(file_path, dst)
            print(f"[{self.device_id}] [7DAY-CHECK] เจอ check7day {count} อัน -> ส่งไฟล์ออกที่ {dst}")
            return True
        except Exception as e:
            print(f"[{self.device_id}] [7DAY-CHECK] ส่งไฟล์ออกไม่สำเร็จ: {e} - ใช้ทางเดิม (login-success)")
            return False

    def process_7day(self):
        """7-Day login: เข้าหน้ารับของ แล้ววนกด 7day1.png จนกว่าจะไม่เจอ

        ลำดับตามที่ต้องการ:
          1. กด 7day.png "ซ้ำ ๆ" จนไอคอนหายไปจากจอ (= เข้าหน้ารับของแล้ว)
             กันกดรอบเดียวไม่ติดเพราะจอขยับ/ป๊อปอัพบัง/แตะไม่โดน
          2. รอ checkpoint-7day (.png/.bmp) ให้แน่ใจว่าเข้าหน้ารับของแล้วจริง
             ค่อยเริ่มหา 7day1 (ถ้ายังไม่มีไฟล์รูปนี้ จะข้ามขั้นนี้พร้อมเตือน)
          3. วนหา 7day1.png ตลอดเวลา เจอก็กดทันที (ป๊อปอัพยืนยันที่เด้งตามมา
             คือ fixok.png ก็กดปิดให้ในลูปเดียวกัน ไม่งั้นมันบัง 7day1
             ปุ่มถัดไปแล้วลูปเดินต่อไม่ได้)
          4. จบเมื่อ "ไม่เจอ 7day1 ครบ 10 วิ" หรือ "กดครบ 10 ครั้ง"
             -> กด 7day2.png (ปุ่ม X) ปิดหน้าต่าง (ไม่ใช้ BACK/ESC)
          5. จบแล้วไปทำงานอื่นตาม config ต่อ
        """
        print(f"[{self.device_id}] [7DAY] เริ่มขั้นตอนรับของ 7 วัน")

        # 1) เข้าหน้ารับของ - กด 7day.png ซ้ำจนไอคอนหายจากจอ ไม่ใช่กดรอบเดียวแล้วไปต่อ
        #    (กดไม่ติดบ่อยมาก: จอยังขยับ/ป๊อปอัพบัง/แตะพลาด) จบเมื่อไอคอนหาย
        #    หรือครบเพดานกันค้าง แล้วปล่อยให้ขั้น 2 (รอ checkpoint) ตามเก็บต่อ
        ENTER_MAX_CLICKS = 8
        ENTER_DEADLINE = time.time() + 25
        enter_clicks = 0
        while time.time() < ENTER_DEADLINE and enter_clicks < ENTER_MAX_CLICKS:
            self.capture_screen()
            self.check_floating_popups()
            if not self.exists_in_cache("img/7day.png"):
                if enter_clicks:
                    print(f"[{self.device_id}] [7DAY] ไอคอน 7day หายจากจอแล้ว (กดไป {enter_clicks} ครั้ง) - เข้าหน้ารับของแล้ว")
                break
            enter_clicks += 1
            print(f"[{self.device_id}] [7DAY] กด 7day.png เข้าหน้ารับของ (ครั้งที่ {enter_clicks})")
            self.click("img/7day.png")
            sleep(2)
        else:
            print(f"[{self.device_id}] [7DAY] [WARN] กด 7day.png ไป {enter_clicks} ครั้งแล้วไอคอนยังอยู่ - ไปขั้นรอ checkpoint ต่อ")

        # 2) รอ checkpoint-7day ยืนยันว่าเข้าหน้ารับของแล้วจริง ค่อยไปหา 7day1
        #    (รับได้ทั้ง .png และ .bmp ถ้ายังไม่มีไฟล์รูปเลย ให้ข้ามไปเลย
        #    ไม่งั้นจะนั่งรอรูปที่ไม่มีทาง match จนครบ timeout ทุกไฟล์)
        cp_path = None
        for cp_name in ("img/checkpoint-7day.png", "img/checkpoint-7day.bmp"):
            if os.path.exists(cp_name):
                cp_path = cp_name
                break
        if cp_path is None:
            print(f"[{self.device_id}] [7DAY] [WARN] ยังไม่มีรูป checkpoint-7day (.png/.bmp) ใน img/ - ข้ามขั้นรอ checkpoint")
        else:
            print(f"[{self.device_id}] [7DAY] รอ {os.path.basename(cp_path)} ก่อนเริ่มหา 7day1 (สูงสุด 20 วิ)")
            cp_deadline = time.time() + 20
            cp_found = False
            while time.time() < cp_deadline:
                self.capture_screen()
                self.check_floating_popups()
                if self.exists_in_cache(cp_path):
                    print(f"[{self.device_id}] [7DAY] เจอ {os.path.basename(cp_path)} - เข้าหน้ารับของแล้ว เริ่มหา 7day1")
                    cp_found = True
                    break
                # เผื่อกด 7day.png ไม่ติด (จอขยับ/ป๊อปอัพบัง) - เจอไอคอนก็กดใหม่
                if self.exists_in_cache("img/7day.png"):
                    print(f"[{self.device_id}] [7DAY] ยังไม่เข้าหน้ารับของ - กด 7day.png อีกครั้ง")
                    self.click("img/7day.png")
                    sleep(1.5)
                    continue
                sleep(0.5)
            if not cp_found:
                print(f"[{self.device_id}] [7DAY] [WARN] ไม่เจอ checkpoint-7day ใน 20 วิ - ลองหา 7day1 ต่อเลย")

        # 3) วนกด 7day1 จนไม่มีอะไรให้กด (หรือครบเพดาน)
        IDLE_SECS = 10     # ไม่เจอ 7day1 ครบ 10 วิ = ถือว่ารับครบแล้ว
        MAX_TOTAL = 120    # เพดานเวลารวม กันลูปค้าง
        MAX_CLICKS = 30    # เพดานรวม (การ์ดหลายใบ x หลายรอบ) กันลูปค้าง
        clicks = 0
        started = time.time()
        last_hit = time.time()

        while True:
            if time.time() - started > MAX_TOTAL:
                print(f"[{self.device_id}] [7DAY] ครบเพดานเวลา {MAX_TOTAL} วิ - ออกจากขั้นตอน")
                break
            if clicks >= MAX_CLICKS:
                print(f"[{self.device_id}] [7DAY] กด 7day1 ครบ {MAX_CLICKS} ครั้ง - จบเลย ไปกด 7day2 ปิดหน้าต่าง")
                break

            self.capture_screen()
            self.check_floating_popups()

            # ห้ามใส่ 7day2.png ในลูปนี้ - มันคือปุ่ม X ปิดหน้าต่าง ถ้าเผลอกดตอน
            # 7day1 แวบหายไประหว่างอนิเมชัน หน้าต่างจะปิดก่อนรับของครบ
            hit = None
            # fixok (ป๊อปอัพยืนยัน) มาก่อนเสมอ - มันบังการ์ด
            if self.exists_in_cache("img/fixok.png", similarity=0.85):
                hit = "fixok.png"
            else:
                # การ์ด 7day1 มีหลายใบเหมือนกันบนจอ - กด "ทุกใบ" ซ้ายไปขวา ไม่ใช่กดใบที่
                # คะแนนสูงสุดซ้ำ ๆ (เดิมกดใบเดิม 10 ครั้ง ใบอื่นไม่เคยได้)
                cards = self._find_all_in_screen("img/7day1.png", similarity=0.85)
                if cards:
                    hit = "7day1.png"
                    round_no = clicks + 1
                    print(f"[{self.device_id}] [7DAY] เจอการ์ด 7day1 {len(cards)} ใบ - กดให้ครบทุกใบ")
                    for idx, (cx, cy, sc) in enumerate(cards, 1):
                        clicks += 1
                        print(f"[{self.device_id}] [7DAY] กดการ์ดใบที่ {idx}/{len(cards)} ที่ ({cx}, {cy}) score {sc:.2f} (รวมครั้งที่ {clicks})")
                        self.tap(cx, cy)
                        last_hit = time.time()
                        sleep(1.0)
                        # การ์ดที่รับได้จะเด้ง fixok - ปิดให้ก่อนไปใบถัดไป ไม่งั้นบังการ์ดที่เหลือ
                        self.capture_screen()
                        if self.exists_in_cache("img/fixok.png", similarity=0.85):
                            print(f"[{self.device_id}] [7DAY]   -> เด้ง fixok หลังใบที่ {idx} - กดปิด")
                            self.click("img/fixok.png", similarity=0.85)
                            sleep(1.0)
                        if clicks >= MAX_CLICKS:
                            break
                    sleep(0.5)
                    continue

            if hit:
                clicks += 1
                print(f"[{self.device_id}] [7DAY] เจอ {hit} - กด (ครั้งที่ {clicks})")
                self.click(f"img/{hit}", similarity=0.85)
                last_hit = time.time()
                sleep(1.2)

                # หลังกด 7day1 -> แวะหา fixok (ป๊อปอัพยืนยันหลังรับของ) 3 วิ
                # เจอก็กดปิดให้ ไม่งั้นมันบัง 7day1 ปุ่มถัดไป แล้วรอบหน้าจะกด
                # 7day1 ซ้ำที่เดิมโดยไม่ได้ของเพิ่ม
                if hit == "7day1.png":
                    ok_deadline = time.time() + 3
                    while time.time() < ok_deadline:
                        self.capture_screen()
                        ok_hit = None
                        for ok_img in ("fixok.png",):
                            if self.exists_in_cache(f"img/{ok_img}"):
                                ok_hit = ok_img
                                break
                        if ok_hit:
                            print(f"[{self.device_id}] [7DAY] หลังกด 7day1 เจอ {ok_hit} - กดปิด")
                            self.click(f"img/{ok_hit}")
                            last_hit = time.time()
                            sleep(1.0)
                            break
                        sleep(0.4)
                    else:
                        print(f"[{self.device_id}] [7DAY] หลังกด 7day1 ไม่เจอ fixok ใน 3 วิ - วนหา 7day1 ต่อ")
                continue

            idle = time.time() - last_hit
            if idle >= IDLE_SECS:
                print(f"[{self.device_id}] [7DAY] ไม่เจอ 7day1 ครบ {IDLE_SECS} วิ - รับครบแล้ว ไปกด 7day2 ปิดหน้าต่าง")
                break
            sleep(0.5)

        # 4) นับ check7day "ตอนนี้" - ต้องนับก่อนกดปิดหน้าต่าง ไอคอนอยู่บนการ์ดในหน้านี้
        self._check7day_count = self.count_check7day()

        # 5) กด 7day2.png (ปุ่ม X) ปิดหน้าต่าง - ไม่ใช้ BACK แล้ว
        #    หาได้สูงสุด 10 วิ กดได้สูงสุด 3 ครั้งจนหน้าต่างปิดจริง
        closed = False
        close_clicks = 0
        close_deadline = time.time() + 10
        while time.time() < close_deadline and close_clicks < 3:
            self.capture_screen()
            self.check_floating_popups()
            if self.exists_in_cache("img/7day2.png"):
                close_clicks += 1
                print(f"[{self.device_id}] [7DAY] เจอ 7day2 - กดปิดหน้าต่าง (ครั้งที่ {close_clicks})")
                self.click("img/7day2.png")
                sleep(1.2)
                continue
            # ไม่เจอปุ่ม X แล้ว = หน้าต่างปิดไปแล้ว (เช็คว่ากลับถึง Lobby ด้วย)
            if close_clicks > 0 or (self.exists_in_cache("img/7day.png")
                                    or self.exists_in_cache("img/box1.png")
                                    or self.exists_in_cache("img/gacha.png")):
                closed = True
                break
            sleep(0.5)
        if closed:
            print(f"[{self.device_id}] [7DAY] ปิดหน้าต่างเรียบร้อย")
        else:
            print(f"[{self.device_id}] [7DAY] [WARN] ไม่เจอ 7day2 ใน 10 วิ - ไปทำงานต่อเลย")

        print(f"[{self.device_id}] [7DAY] จบขั้นตอน 7 วัน (กดไปทั้งหมด {clicks} ครั้ง) - ไปทำงานตาม config ต่อ")
        return "complete"

    def process_shopgacha(self):
        device = self  # map 'device' to 'self' for snippet compatibility
        shop_gacha_enabled = config.get('shopgacha', 0)
        if not shop_gacha_enabled: return "complete"
        network_monitor = NetworkMonitor()
        print(f"[{device.device_id}] เริ่มกระบวนการ shop gacha")

        # ถ้าเปิด swap_shop คู่กัน ห้าม clear app ตอน shopgacha จบ - ต้องไปทำ swap_shop ต่อ
        swap_shop_enabled = bool(config.get("swap_shop") or config.get("swap_shopevent"))

        # เกณฑ์ความเหมือนของ "ปุ่ม" ในร้าน - 0.95 เข้มไปจนกดไม่ติด
        # ใช้เฉพาะปุ่มที่ต้องกด ไม่แตะ shopgachastop/shopgachastop1 ซึ่งเป็นเงื่อนไข
        # จบงาน ถ้าลดด้วยแล้วเจอผิดจะพาไป SOLD OUT / random-Fail ทั้งที่ยังสุ่มได้
        # ประกาศไว้บนสุดเพราะ helper ข้างล่างใช้ และถูกเรียกตั้งแต่ขั้นหาทางเข้าร้าน
        BTN_TH = 0.8

        # เพดานรวมของการเคลียร์ป๊อปอัพเพชรตลอดทั้ง process_shopgacha ครั้งนี้
        # ปกติเด้งไม่กี่ครั้ง ถ้าถึงเพดานแปลว่ากดแล้วมันไม่ยอมปิด - เลิกสนใจมัน
        # แล้วปล่อยให้ตัวนับ/timeout ปกติทำงานแทน ไม่งั้นลูปจะเอาแต่กดป๊อปอัพ
        # จนไม่ได้นับ miss เลยสักครั้ง
        gems_state = {"clears": 0, "max": 15}

        def clear_fixgems():
            """ป๊อปอัพเพชรลอย ๆ - เจอที่ไหนก็เคลียร์ก่อน คืน True ถ้ากดไปจริง

            ใช้จอที่จับไว้ล่าสุด (ไม่จับใหม่เอง) ผู้เรียกต้อง capture_screen() มาก่อน
            ถ้ากดแล้วจะจับจอใหม่ให้ ผู้เรียกจึงอ่าน device._screen_color ต่อได้เลย
            """
            if gems_state["clears"] >= gems_state["max"]:
                return False
            img = device._screen_color
            if img is None:
                return False
            # จับป๊อปอัพด้วย 2 รูป: fixgems.png (คำว่า Gems.) หรือ fixnewgacha.png
            # (ไอคอนเพชรม่วงบนป๊อปอัพเดียวกัน) - fixgems.png เป็น crop ที่บนจอจริง
            # match ไม่ติด ส่วน fixnewgacha.png คือตัวที่ handler ใน swap_shop ใช้
            # จับป๊อปอัพนี้ได้จริงที่ default 0.95 มาตลอด
            hit = ImgSearchADB(img, 'img/fixgems.png', threshold=BTN_TH)
            if not hit:
                hit = ImgSearchADB(img, 'img/fixnewgacha.png')
            if not hit:
                return False
            g = ImgSearchADB(img, 'img/fixgems1.png', threshold=BTN_TH)
            if g and len(g) > 0:
                tap_x, tap_y = g[0][0], g[0][1]
            else:
                # หาปุ่ม OK จากรูปไม่เจอ - ใช้พิกัดปุ่ม OK ของป๊อปอัพนี้
                # พิกัดเดียวกับ handler ใน swap_shop (tap 476,394) ที่ใช้งานจริงมาแล้ว
                tap_x, tap_y = 476, 394
            gems_state["clears"] += 1
            print(f"[{device.device_id}] เจอป๊อปอัพเพชร (fixgems) - กด OK ที่ ({tap_x},{tap_y}) (ครั้งที่ {gems_state['clears']})")
            device.tap(tap_x, tap_y)
            sleep(1)
            device.capture_screen()
            if gems_state["clears"] >= gems_state["max"]:
                print(f"[{device.device_id}] [WARN] เคลียร์ fixgems ครบ {gems_state['max']} ครั้งแล้วยังไม่หาย - เลิกสนใจ")
            return True

        def find_btn(name, th=BTN_TH):
            """หาปุ่ม 2 ทางแบบเดียวกับตอนหาทางเข้าร้าน (gacha.png):
            ภาพสี (ImgSearchADB) ก่อน ไม่ติดค่อยลองภาพขาวดำ (_find_in_screen)
            บางเครื่องสีจอเพี้ยนจนภาพสีไม่ผ่านเกณฑ์ แต่ขาวดำยังหาเจอ
            ใช้จอที่ capture ไว้ล่าสุด คืน (x, y) หรือ None"""
            pos = ImgSearchADB(device._screen_color, f'img/{name}', threshold=th)
            if pos and len(pos) > 0:
                return pos[0]
            return device._find_in_screen(f'img/{name}', th)

        def stop_hit(name):
            """เงื่อนไขจบ (shopgachastop / shopgachastop1) - หาลอย ๆ ทั้งจอแบบ 2 ทาง
            ที่ 0.95 เข้มเท่าเดิม: ภาพสีก่อน ไม่ติดค่อยเช็คภาพขาวดำ
            กันเคสจอสีเพี้ยนแล้วมองไม่เห็นจอจบ ทำให้วนต่อทั้งที่ควรรัว BACK ออก"""
            pos = ImgSearchADB(device._screen_color, f'img/{name}')
            if pos and len(pos) > 0:
                return True
            return device.exists_in_cache(f'img/{name}')

        def finish_shopgacha():
            if swap_shop_enabled:
                # เปิด swap_shop คู่กัน - รัว BACK (KEYCODE_BACK) จนเจอ cancel เหมือน event แล้วไป swap_shop
                print(f"[{device.device_id}] เปิด swap_shop คู่กัน - รัว BACK จนเจอ cancel แล้วไป swap_shop")
                back_press_count = 0
                device.capture_screen()
                while True:
                    # เช็ค fixgems ก่อนกด BACK ทุกรอบ - เจอเมื่อไหร่ "หยุดกด BACK"
                    # ไปเคลียร์ป๊อปอัพก่อน ไม่งั้น BACK จะไปโดนป๊อปอัพแทนที่จะถอยออก
                    # (clear_fixgems มีเพดานรวมของตัวเองอยู่แล้ว จึงวนไม่จบไม่ได้)
                    if clear_fixgems():
                        continue          # เคลียร์แล้ววนใหม่ รอบนี้ไม่กด BACK

                    if device.exists_in_cache("img/cancel.png"):
                        print(f"[{device.device_id}] เจอ cancel - กด cancel แล้วหยุด")
                        device.click("img/cancel.png")
                        sleep(1)
                        break

                    if back_press_count >= 30:  # ป้องกันลูปค้าง (สูงสุด 30 ครั้ง)
                        print(f"[{device.device_id}] รัว BACK ครบ 30 ครั้ง ไม่เจอ cancel - ไปต่อ swap_shop")
                        break

                    # กด Back ทีเดียว 3 รอบ
                    device.adb_shell("input keyevent KEYCODE_BACK")
                    device.adb_shell("input keyevent KEYCODE_BACK")
                    device.adb_shell("input keyevent KEYCODE_BACK")
                    back_press_count += 3
                    print(f"[{device.device_id}] [SHOPGACHA] Triple Back spam! (Total: {back_press_count})")

                    sleep(0.3)  # ให้เวลา UI อัปเดตเล็กน้อย
                    device.capture_screen()
                return "complete"
            device.clear_and_restart()
            sleep(6)
            return "complete"

        # ขั้นตอนที่ 1: เข้าหน้าร้านให้ได้ก่อน
        # ปกติเข้าทาง event.png (ป๊อปอัพอีเวนต์) แต่ถ้าตอน login โดนปิดไปแล้ว
        # ป๊อปอัพจะไม่อยู่ ต้องกดไอคอน gacha.png ที่ Lobby เข้าแทน
        # ถ้าไม่กดอะไรเลย ลูปข้างล่างจะหา shopgacha1.png ในร้านที่ยังไม่ได้เปิด = ไม่มีทางเจอ
        def wait_gacha_then_gems():
            """หลังกด shopgacha1: รอจอสุ่ม -> เช็คป๊อปอัพเพชร -> ค่อยไปหา shopgacha2

            ลำดับตามที่ต้องการ:
              1. หา waitgacha.png กับ waitgacha1.png พร้อมกัน เจอตัวไหนก่อนก็ได้
                 (รอได้เรื่อย ๆ เหมือนขั้นรอ shopgacha2 - ถ้าค้างจริงมี 500s คุมอยู่)
              2. เจอแล้วหา fixgems.png ภายใน 8 วิ
                 - เจอ  -> กด fixgems1.png แล้วไปต่อ
                 - ไม่เจอ -> ข้ามไป shopgacha2 เลย
            คืน None = ไปต่อตามปกติ, คืน string = ผลลัพธ์ที่ต้องส่งกลับออกไปเลย
            """
            waits = ('waitgacha.png', 'waitgacha1.png')
            print(f"[{device.device_id}] รอจอสุ่ม (waitgacha / waitgacha1)...")
            rounds = 0
            seen = None
            wait_deadline = time.time() + 600
            while seen is None:
                if time.time() > wait_deadline:
                    # เพดานแข็งกันค้างถาวร - ปกติไม่ควรถึง เพราะจอสุ่มโผล่ในไม่กี่วิ
                    print(f"[{device.device_id}] รอจอสุ่มเกิน 600 วิ - เลิกรอ ไป swap_shop")
                    return finish_shopgacha()

                device.capture_screen()
                if clear_fixgems():          # ป๊อปอัพเพชรลอย ๆ เจอก็เคลียร์
                    continue
                img = device._screen_color

                # เน็ตหลุด / fixid / fixunkown / apple ต้องจัดการเหมือนลูปหลัก
                # ไม่งั้นถ้าโผล่มาบังจอ จะรอ waitgacha ที่ไม่มีวันมาจนครบ 500s
                # แล้วบัญชีถูกส่งไป login-failed แทนที่จะ backup + restart ให้ถูกทาง
                if network_monitor.check_network(device, img):
                    continue
                crit = check_critical_errors(device, img, "process_shopgacha:wait_gacha")
                if crit:
                    print(f"[{device.device_id}] เจอ {crit} ระหว่างรอจอสุ่ม - ออกตามทางของมัน")
                    return crit

                for w in waits:
                    if find_btn(w):
                        seen = w
                        break
                if seen:
                    break
                # จอจบ/ขายหมด อาจโผล่ระหว่างรอ - ต้องออกให้ถูกทาง ไม่ใช่รอค้าง
                if stop_hit('shopgachastop.png'):
                    if swap_shop_enabled:
                        print(f"[{device.device_id}] พบ shopgachastop.png ระหว่างรอจอสุ่ม - ไป swap_shop")
                        return finish_shopgacha()
                    print(f"[{device.device_id}] พบ shopgachastop.png ระหว่างรอจอสุ่ม - backup ไป not-found")
                    device.backup_failed_game_data()
                    device.clear_and_restart()
                    sleep(6)
                    return "random-Fail"
                if stop_hit('shopgachastop1.png'):
                    print(f"[{device.device_id}] พบ shopgachastop1.png ระหว่างรอจอสุ่ม - จบ shop gacha")
                    return finish_shopgacha()
                # ไปต่อไม่ได้เพราะบทพูด tutorial บัง -> กด Skip ไปเรื่อย ๆ จนกว่าจะไม่เจอ
                _sk = next((n for n in ('distskip.png', 'step3skip.png')
                            if device.exists_in_cache(f'img/{n}', similarity=0.85)), None)
                if _sk:
                    print(f"[{device.device_id}] เจอ {_sk} ระหว่างรอจอสุ่ม - กด Skip")
                    device.click(f'img/{_sk}', similarity=0.85)
                    sleep(1)
                    continue
                # เจอป้าย SPECIAL STAGE (fixstage1 = อยู่หน้า Lobby ไม่ใช่ในร้าน) -> รัว ESC จนเจอ cancel -> กด cancel
                # แล้วเข้าร้านใหม่ (เหมือนที่ play stage ทำตอนเจอ fixstage1)
                _fs = device._login_kaiby_img("img/login-kaiby/fixstage/fixstage1.bmp")
                _fs_pos = device._find_in_screen(_fs, 0.8) if rounds % 6 == 5 else None
                if _fs_pos is not None:
                    # กดเข้า SPECIAL STAGE ก่อน -> รอ outesc (ข้อความ "Special Stages," ของ tutorial) สูงสุด 10 วิ
                    # เจอ outesc ค่อยรัว ESC ; ไม่เจอ = ไม่ต้องรัว
                    print(f"[{device.device_id}] เจอ SPECIAL STAGE (fixstage1) ระหว่างรอจอสุ่ม - กดเข้าไป แล้วหา outesc")
                    device.tap(*_fs_pos)
                    _oe = device._login_kaiby_img("img/auto-play-stage/outesc.bmp")
                    # รอ outesc ไม่มี timeout (เจอเมื่อไหร่ค่อยรัว ESC)
                    _oe_hit = False
                    _oe_n = 0
                    while True:
                        _oe_n += 1
                        if _oe_n % 60 == 0:
                            print(f"[{device.device_id}] ยังรอ outesc ({_oe_n // 2} วิ)")
                        device.last_activity_time = time.time()
                        device.capture_screen()
                        if device._find_in_screen(_oe, 0.8) is not None:
                            _oe_hit = True
                            break
                        sleep(0.5)
                    if not _oe_hit:
                        print(f"[{device.device_id}] ไม่เจอ outesc ใน 10 วิ - ไม่รัว ESC")
                    else:
                        print(f"[{device.device_id}] เจอ outesc - รัว ESC จนเจอ cancel/stoplogin")
                        # รัว ESC ไม่จำกัดจนกว่าจะเจอ cancel (กด) หรือ stoplogin (หยุด)
                        _n = 0
                        while True:
                            device.last_activity_time = time.time()
                            device.adb_shell("input keyevent KEYCODE_ESCAPE")
                            _n += 1
                            sleep(0.5)
                            device.capture_screen()
                            if device.exists_in_cache("img/cancel.png"):
                                print(f"[{device.device_id}] ESC {_n} ครั้ง เจอ cancel - กด")
                                device.click("img/cancel.png")
                                sleep(1)
                                break
                            if device.exists_in_cache("img/stoplogin.png", similarity=0.8):
                                print(f"[{device.device_id}] ESC {_n} ครั้ง เจอ stoplogin - หยุด")
                                break
                            if _n % 20 == 0:
                                print(f"[{device.device_id}] รัว ESC แล้ว {_n} ครั้ง ยังไม่เจอ cancel/stoplogin")
                    device.capture_screen()
                if rounds % 6 == 5 and device.exists_in_cache('img/gacha.png', similarity=0.8):
                    print(f"[{device.device_id}] กลับมาหน้า Lobby ระหว่างรอจอสุ่ม - เข้าร้านใหม่ (gacha -> shopgacha1)")
                    device.click('img/gacha.png', similarity=0.8)
                    sleep(2)
                    for _ in range(10):
                        device.capture_screen()
                        if device.exists_in_cache('img/shopgacha1.png', similarity=0.8):
                            device.click('img/shopgacha1.png', similarity=0.8)
                            sleep(1)
                            break
                        sleep(1)
                rounds += 1
                if rounds % 20 == 0:
                    s0 = device._get_similarity_score('img/waitgacha.png')
                    s1 = device._get_similarity_score('img/waitgacha1.png')
                    print(f"[{device.device_id}] ยังรอจอสุ่มอยู่ ({rounds} รอบ, match ขาวดำ {s0:.2f}/{s1:.2f}) - รอต่อ")
                sleep(0.5)

            print(f"[{device.device_id}] เจอ {seen} - หา fixgems.png ภายใน 8 วิ")
            gems_deadline = time.time() + 8
            while time.time() < gems_deadline:
                device.capture_screen()
                if clear_fixgems():
                    return None
                sleep(0.5)

            print(f"[{device.device_id}] ไม่พบ fixgems ใน 8 วิ - ข้ามไป shopgacha2")
            return None

        # วนหา 8 วิเท่ากับ check_task_available ที่เพิ่งยืนยันว่า gacha.png อยู่บนจอ
        # ก่อนเรียกฟังก์ชันนี้ - ยิงครั้งเดียวแล้วพลาดได้ถ้าจอกำลังขยับ/โหลดอยู่
        # และหาด้วยทั้งภาพขาวดำ (แบบเดียวกับตัวเช็คนั้น) และภาพสีที่ 0.8
        print(f"[{device.device_id}] กำลังค้นหาทางเข้าร้าน (event.png / gacha.png)")
        entry_deadline = time.time() + 8
        entered = False
        while time.time() < entry_deadline:
            device.capture_screen()
            if clear_fixgems():     # ป๊อปอัพเพชรอาจค้างมาจากรอบก่อน
                continue
            adb_img = device._screen_color

            event_pos = ImgSearchADB(adb_img, 'img/event.png')
            if event_pos and len(event_pos) > 0:
                print(f"[{device.device_id}] พบและกด event.png")
                device.tap(event_pos[0][0], event_pos[0][1])
                entered = True
                break

            gacha_pt = device._find_in_screen("img/gacha.png", 0.8)
            if gacha_pt is None:
                gacha_pos = ImgSearchADB(adb_img, 'img/gacha.png', threshold=0.8)
                if gacha_pos and len(gacha_pos) > 0:
                    gacha_pt = gacha_pos[0]
            if gacha_pt:
                print(f"[{device.device_id}] ไม่พบ event.png - กด gacha.png เข้าร้านแทน ที่ {gacha_pt}")
                device.tap(gacha_pt[0], gacha_pt[1])
                entered = True
                break

            sleep(0.5)

        if entered:
            sleep(2)
        else:
            print(f"[{device.device_id}] ไม่พบทั้ง event.png และ gacha.png ใน 8 วิ - ลองหาปุ่มในร้านต่อ")

        # สถานะการทำงาน
        initial_sequence = ['shopgacha1.png', 'shopgacha2.png']
        loop_sequence = ['shopgacha3.png', 'shopgacha4.png', 'shopgacha5.png', 'shopgacha6.png']
        current_initial_step = 0
        in_loop = False

        # ตัวแปรสำหรับติดตามการกดซ้ำ
        repeat_counter = {}
        max_repeats = 2
        last_clicked_img = None

        # ตัวแปรสำหรับวนกลับไปเช็ค shopgacha2.png หลังจากกด shopgacha5.png
        shopgacha5_clicked = False
        check_shopgacha2_count = 0
        max_check_shopgacha2 = 8

        # ตัวแปรสำหรับ timeout
        not_found_count = 0
        max_not_found = 30
        loop_start_time = time.time()
        max_loop_time = 300
        # เพดานแข็งของ "ช่วงรอในร้าน" - taps รีเซ็ตไม่ได้ ต่างจาก 500s inactivity
        # เอาไว้กันเคสที่บอทเผลอกดป๊อปอัพ (fixnet ฯลฯ) วนไปเรื่อย ๆ จนตาข่าย 500s
        # ไม่มีวันทำงาน แล้ว thread ค้างคาไฟล์นั้นถาวร
        wait_in_shop_started = None
        max_wait_in_shop = 600

        while True:
            try:
                # ตรวจสอบ timeout - ยกเว้นตอนที่เข้าร้านได้แล้วและกำลังรอปุ่มถัดไป
                # (in_loop=False + กดปุ่มแรกไปแล้ว) ตรงนั้นให้รอได้เรื่อย ๆ ตามที่ต้องการ
                waiting_in_shop = (not in_loop) and current_initial_step > 0
                if not waiting_in_shop:
                    wait_in_shop_started = None
                    if time.time() - loop_start_time > max_loop_time:
                        print(f"[{device.device_id}] หมดเวลา {max_loop_time} วินาที - รัว BACK จนเจอ cancel แล้วไป swap_shop")
                        return finish_shopgacha()
                else:
                    if wait_in_shop_started is None:
                        wait_in_shop_started = time.time()
                    elif time.time() - wait_in_shop_started > max_wait_in_shop:
                        print(f"[{device.device_id}] รอในร้านเกิน {max_wait_in_shop} วินาที - เลิกรอ ไป swap_shop")
                        return finish_shopgacha()

                device.capture_screen()

                # fixgems ลอย ๆ - เช็คทุกรอบทั้งกระบวนการ เจอก็เคลียร์แล้ววนใหม่
                # ไม่เจอก็ไม่เป็นไร ทำงานต่อตามปกติ
                if clear_fixgems():
                    continue

                adb_img = device._screen_color

                if network_monitor.check_network(device, adb_img):
                    continue

                # ตรวจสอบ fixid, fixunkown, apple
                critical_error = check_critical_errors(device, adb_img, "process_shopgacha")
                if critical_error:
                    return critical_error

                # ตรวจสอบ shopgachastop.png (SOLD OUT) ก่อนเสมอ - หาลอย ๆ ทุกรอบ
                if stop_hit('shopgachastop.png'):
                    if swap_shop_enabled:
                        print(f"[{device.device_id}] พบ shopgachastop.png (SOLD OUT) - เปิด swap_shop คู่กัน ไป swap_shop ต่อ")
                        return finish_shopgacha()
                    print(f"[{device.device_id}] พบ shopgachastop.png (SOLD OUT) - backup ไป not-found")
                    device.backup_failed_game_data()
                    device.clear_and_restart()
                    sleep(6)
                    return "random-Fail"

                # ตรวจสอบ shopgachastop1.png - หาลอย ๆ ทุกรอบ เจอปุ๊บรัว BACK ออกเลย
                # ไม่ต้องรอเช็ค shopgacha2 ให้ครบ 8 รอบ
                if stop_hit('shopgachastop1.png'):
                    print(f"[{device.device_id}] พบ shopgachastop1.png - จบ shop gacha")
                    return finish_shopgacha()

                # ขั้นตอนแรก: ทำตามลำดับ shopgacha1.png -> shopgacha2.png
                if not in_loop:
                    if current_initial_step < len(initial_sequence):
                        current_img = initial_sequence[current_initial_step]
                        pt = find_btn(current_img)
                        if pt:
                            print(f"[{device.device_id}] พบและกด {current_img}")
                            if current_img == 'shopgacha2.png':
                                print(f"[{device.device_id}] รอ 5 วินาทีก่อนกด shopgacha2.png...")
                                sleep(5)
                            device.tap(pt[0], pt[1])
                            current_initial_step += 1
                            last_clicked_img = current_img
                            if current_img == 'shopgacha2.png':
                                sleep(3)
                            else:
                                sleep(1)

                            # ตรวจสอบ shopgachastop หลังจากกด
                            device.capture_screen()
                            check_img = device._screen_color
                            if stop_hit('shopgachastop.png'):
                                if swap_shop_enabled:
                                    print(f"[{device.device_id}] พบ shopgachastop.png (SOLD OUT) หลังกด {current_img} - เปิด swap_shop คู่กัน ไป swap_shop ต่อ")
                                    return finish_shopgacha()
                                print(f"[{device.device_id}] พบ shopgachastop.png (SOLD OUT) หลังกด {current_img} - backup ไป not-found")
                                device.backup_failed_game_data()
                                device.clear_and_restart()
                                sleep(6)
                                return "random-Fail"
                            if stop_hit('shopgachastop1.png'):
                                print(f"[{device.device_id}] พบ shopgachastop1.png หลังกด {current_img} - จบ shop gacha")
                                return finish_shopgacha()

                            # หลังกด shopgacha1: รอจอสุ่ม (waitgacha / waitgacha1)
                            # แล้วแวะเช็คป๊อปอัพเพชร (fixgems) ก่อนค่อยไปหา shopgacha2
                            if current_img == 'shopgacha1.png':
                                res_wait = wait_gacha_then_gems()
                                if res_wait:
                                    return res_wait

                            not_found_count = 0
                        else:
                            not_found_count += 1
                            if current_initial_step > 0:
                                # เข้าร้านได้แล้ว (กดปุ่มแรกไปแล้ว) - รอปุ่มถัดไปได้เรื่อย ๆ
                                # ไม่ตัดที่ max_not_found เพราะเกมอาจโหลด/เล่นอนิเมชันนาน
                                # ตาข่ายที่ยังคุมอยู่คือ 500s ไม่มีการกดเลย ซึ่งจะเด้งไป
                                # ไฟล์ถัดไปให้เอง ไม่มีทางค้างถาวร
                                if not_found_count % 20 == 0:
                                    score = device._get_similarity_score(f'img/{current_img}')
                                    print(f"[{device.device_id}] ยังรอ {current_img} อยู่ ({not_found_count} รอบ, match ขาวดำ {score:.2f}) - รอต่อ")
                            else:
                                # หา shopgacha1 ไม่เจอครบ 30 ครั้ง: ไม่ต้องรัว BACK ออกไป
                                # swap_shop - ข้ามไปขั้น shopgacha2 ต่อเลย (บางจอไม่มี
                                # shopgacha1 หรือเลยหน้านั้นมาแล้ว)
                                if not_found_count >= max_not_found:
                                    print(f"[{device.device_id}] ไม่พบ {current_img} ติดต่อกัน {max_not_found} ครั้ง - ข้ามไปหา shopgacha2 ต่อเลย")
                                    current_initial_step = 1
                                    not_found_count = 0
                                    continue
                                if not_found_count % 5 == 0:
                                    score = device._get_similarity_score(f'img/{current_img}')
                                    print(f"[{device.device_id}] ยังไม่พบ {current_img} - ครั้งที่ {not_found_count}/{max_not_found} (match ขาวดำ {score:.2f})")
                            sleep(0.5)
                        continue
                    else:
                        in_loop = True
                        last_clicked_img = None
                        # เริ่มจับเวลา 300 วิใหม่ตรงนี้ ไม่งั้นเวลาที่ใช้รอในร้าน
                        # (ซึ่งตั้งใจให้ไม่มี timeout) จะกินโควตาของลูป shopgacha3-6
                        # ไปหมด แล้วลูปได้วิ่งรอบเดียวก็โดนตัดจบ
                        loop_start_time = time.time()

                # ขั้นตอนที่สอง: วนลูปตามลำดับ
                if in_loop:
                    found_any = False

                    # ถ้ากด shopgacha5.png แล้ว ให้วนกลับไปเช็ค shopgacha2.png ก่อน
                    if shopgacha5_clicked and check_shopgacha2_count < max_check_shopgacha2:
                        print(f"[{device.device_id}] วนกลับไปเช็ค shopgacha2.png (รอบที่ {check_shopgacha2_count + 1}/{max_check_shopgacha2})")
                        pt = find_btn('shopgacha2.png')
                        if pt:
                            print(f"[{device.device_id}] พบและกด shopgacha2.png อีกครั้ง (รอ 5 วินาที)")
                            sleep(5)
                            device.tap(pt[0], pt[1])
                            sleep(3)
                            shopgacha5_clicked = False
                            check_shopgacha2_count = 0
                            found_any = True
                            not_found_count = 0
                        else:
                            check_shopgacha2_count += 1
                            if check_shopgacha2_count >= max_check_shopgacha2:
                                # ครบ 3 รอบแล้วยังไม่เจอ shopgacha2 = ไปต่อไม่ได้แล้ว
                                # รัว BACK จนเจอ cancel แล้วหยุด ค่อยไปทำ swap_shop ต่อ
                                print(f"[{device.device_id}] ไม่พบ shopgacha2.png หลังเช็ค {max_check_shopgacha2} รอบ - รัว BACK จนเจอ cancel แล้วไป swap_shop")
                                return finish_shopgacha()
                        if found_any:
                            sleep(0.5)
                            continue

                    # วนลูปตามปกติ
                    for img in loop_sequence:
                        pt = find_btn(img)
                        if pt:
                            # ตรวจสอบการกดซ้ำ
                            if img == last_clicked_img:
                                repeat_counter[img] = repeat_counter.get(img, 0) + 1
                                if repeat_counter[img] >= max_repeats:
                                    print(f"[{device.device_id}] พบ {img} ซ้ำเกิน {max_repeats} ครั้ง - ข้ามไปรูปถัดไป")
                                    continue
                            else:
                                repeat_counter[img] = 1

                            # ก่อนกด shopgacha4.png ให้เช็ค gachaout.png ก่อน 5 วินาที
                            if img == 'shopgacha4.png':
                                print(f"[{device.device_id}] พบ shopgacha4 - เช็ค gachaout.png ก่อนกด 5 วินาที")
                                gachaout_check_start = time.time()
                                gachaout_found = False
                                while time.time() - gachaout_check_start < 5:
                                    try:
                                        device.capture_screen()
                                        if ImgSearchADB(device._screen_color, 'img/gachaout.png'):
                                            print(f"[{device.device_id}] พบ gachaout.png ก่อนกด shopgacha4 - จบการทำงาน shopgacha")
                                            gachaout_found = True
                                            break
                                        sleep(0.5)
                                    except Exception as e:
                                        print(f"[{device.device_id}] Error เช็ค gachaout ก่อน shopgacha4: {e}")
                                        sleep(0.5)
                                if gachaout_found:
                                    return finish_shopgacha()
                                print(f"[{device.device_id}] ไม่พบ gachaout.png - กด shopgacha4.png ต่อ")

                            print(f"[{device.device_id}] พบและกด {img}")
                            device.tap(pt[0], pt[1])
                            last_clicked_img = img
                            found_any = True
                            not_found_count = 0

                            # ถ้ากด shopgacha5.png ให้เปิดสถานะวนกลับไปเช็ค shopgacha2.png
                            if img == 'shopgacha5.png':
                                shopgacha5_clicked = True
                                check_shopgacha2_count = 0

                            sleep(2)

                            # ตรวจสอบ shopgachastop หลังจากกดแต่ละปุ่ม
                            device.capture_screen()
                            check_img = device._screen_color
                            if stop_hit('shopgachastop.png'):
                                if swap_shop_enabled:
                                    print(f"[{device.device_id}] พบ shopgachastop.png (SOLD OUT) หลังกด {img} - เปิด swap_shop คู่กัน ไป swap_shop ต่อ")
                                    return finish_shopgacha()
                                print(f"[{device.device_id}] พบ shopgachastop.png (SOLD OUT) หลังกด {img} - backup ไป not-found")
                                device.backup_failed_game_data()
                                device.clear_and_restart()
                                sleep(6)
                                return "random-Fail"
                            if stop_hit('shopgachastop1.png'):
                                print(f"[{device.device_id}] พบ shopgachastop1.png หลังกด {img} - จบ shop gacha")
                                return finish_shopgacha()
                            break

                    if not found_any:
                        not_found_count += 1
                        if not_found_count >= max_not_found:
                            print(f"[{device.device_id}] ไม่พบปุ่มใดติดต่อกัน {max_not_found} ครั้ง - รัว BACK จนเจอ cancel แล้วไป swap_shop")
                            return finish_shopgacha()
                        if not_found_count % 5 == 0:
                            print(f"[{device.device_id}] ไม่พบปุ่มใดในลำดับการวนลูป - ครั้งที่ {not_found_count}/{max_not_found}")
                        last_clicked_img = None
                        repeat_counter.clear()
                        sleep(1)

                sleep(0.5)

            except Exception as e:
                print(f"[{device.device_id}] เกิดข้อผิดพลาดในกระบวนการ shop gacha: {e}")
                sleep(1)



    def process_swap_shopevent(self, continue_to_swap_shop=False):
        print(f"[{self.device_id}] เริ่ม swap shop event"
              + (" (จบแล้วไป swap_shop ต่อ)" if continue_to_swap_shop else ""))
        self._event_found_heroes = {}
        try:
            # โหลดรูป match-hero ทั้งหมดเพื่อตรวจจับก่อนกด gachaevent4 (เจอแล้วจำไว้ก่อน ห้ามจบการทำงาน):
            # 1) รูปตัว Event ใน img/ranger-gacha/ (เช่น All-midth.bmp, All-midthU.bmp) และ img/hero-event/ (threshold 0.85)
            # 2) รูปตัวหลัก gachahero1-4.png ใน img/ranger-gacha/ (threshold 0.90, ชื่อตาม HERO_MAPPING)
            # 3) รูปตัวรอง Hero_low ที่ตั้งไว้ (threshold 0.90)
            _hero_event_entries = []  # (display_name, path, tmpl_bgr, tmpl_mean, threshold)
            _seen_ev_paths = set()
            _low_entries = load_hero_low()
            _low_names_skip = {os.path.basename(p).lower() for p, _ in _low_entries}
            _hm = config.get("HERO_MAPPING") or {}

            def _add_hero_entry(path, disp_name, thr):
                _ap = os.path.abspath(path)
                if _ap in _seen_ev_paths or not os.path.isfile(path):
                    return
                _t = cv2.imread(path, cv2.IMREAD_COLOR)
                if _t is None:
                    return
                _seen_ev_paths.add(_ap)
                _hero_event_entries.append((disp_name, path, _t, float(_t.mean()) or 1.0, thr))

            def _ev_disp_and_enabled(stem):
                if stem in _hm:
                    return _parse_hero_mapping_entry(_hm[stem], stem)
                return stem, True

            if os.path.isdir("img/ranger-gacha"):
                for _fn in sorted(os.listdir("img/ranger-gacha")):
                    _fl = _fn.lower()
                    if not _fl.endswith((".png", ".bmp", ".jpg", ".jpeg")):
                        continue
                    _p = os.path.join("img/ranger-gacha", _fn)
                    if _fl.startswith("gachahero"):
                        if _is_hero_enabled(_fn):
                            _add_hero_entry(_p, _hero_display_name(_fn), 0.90)
                    elif _fl.startswith(("heroo", "low")) or _fl in _low_names_skip:
                        continue
                    else:
                        _stem = os.path.splitext(_fn)[0]
                        _disp, _en = _ev_disp_and_enabled(_stem)
                        if _en:
                            _add_hero_entry(_p, _disp, 0.85)
            for _lp, _ldisp in _low_entries:
                _rp = _resolve_hero_low_path(_lp)
                if _rp:
                    _add_hero_entry(_rp, _ldisp, 0.90)
            if os.path.isdir("img/hero-event"):
                for _fn in sorted(os.listdir("img/hero-event")):
                    if _fn.lower().endswith((".png", ".bmp", ".jpg", ".jpeg")):
                        _p = os.path.join("img/hero-event", _fn)
                        _stem = os.path.splitext(_fn)[0]
                        _disp, _en = _ev_disp_and_enabled(_stem)
                        if _en:
                            _add_hero_entry(_p, _disp, 0.85)
            for _pat in ("img/hero-event*.*",):
                for _p in sorted(glob.glob(_pat)):
                    if os.path.isfile(_p) and _p.lower().endswith((".png", ".bmp", ".jpg", ".jpeg")):
                        _stem = os.path.splitext(os.path.basename(_p))[0]
                        _disp, _en = _ev_disp_and_enabled(_stem)
                        if _en:
                            _add_hero_entry(_p, _disp, 0.85)

            if _hero_event_entries:
                print(f"[{self.device_id}] [EVENT-HERO] โหลดรูป match-hero {len(_hero_event_entries)} รูป: "
                      + ", ".join(n for n, _, _, _, _ in _hero_event_entries))

            _cur_roll_max = {}

            def _scan_event_heroes(screen_bgr):
                """หา match-hero ที่สว่างบนจอก่อนกด gachaevent4 - เจอแล้วจำ/นับไว้ก่อน ห้ามจบการทำงาน
                ถ้าตัวเดิมหายจากจอแล้ว (เปลี่ยนไปตัวถัดไปหลังกด gachaevent4) ให้สะสมยอดทันที"""
                if screen_bgr is None or not _hero_event_entries:
                    return
                sh, sw = screen_bgr.shape[:2]
                for _disp, _path, _t, _t_mean, _thr in _hero_event_entries:
                    th, tw = _t.shape[:2]
                    pts = ImgSearchADB(screen_bgr, _path, threshold=_thr)
                    bright_cnt = 0
                    for (cx, cy) in pts:
                        x0 = max(0, cx - tw // 2)
                        y0 = max(0, cy - th // 2)
                        roi = screen_bgr[y0:min(sh, y0 + th), x0:min(sw, x0 + tw)]
                        if roi.size > 0 and (float(roi.mean()) / _t_mean) >= 0.65:
                            bright_cnt += 1
                    prev = _cur_roll_max.get(_disp, 0)
                    if bright_cnt > prev:
                        _cur_roll_max[_disp] = bright_cnt
                        print(f"[{self.device_id}] [EVENT-HERO] พบ {_disp} x{bright_cnt} บนจอ (จำไว้ก่อน ไม่จบการทำงาน)")
                    elif bright_cnt == 0 and prev > 0:
                        self._event_found_heroes[_disp] = self._event_found_heroes.get(_disp, 0) + prev
                        _cur_roll_max[_disp] = 0
                        _tot_str = ", ".join(f"{k} x{v}" for k, v in self._event_found_heroes.items())
                        print(f"[{self.device_id}] [EVENT-HERO] สะสมยอด (เปลี่ยนตัว): +{_disp} x{prev} | รวม: {_tot_str}")

            def _commit_event_roll(reason=""):
                """รวมยอด hero-event ที่ค้างอยู่เข้า self._event_found_heroes แล้วเริ่มนับรอบใหม่"""
                pending = {k: v for k, v in _cur_roll_max.items() if v > 0}
                if not pending:
                    _cur_roll_max.clear()
                    return
                for _k, _v in pending.items():
                    self._event_found_heroes[_k] = self._event_found_heroes.get(_k, 0) + _v
                _cur_str = ", ".join(f"{k} x{v}" for k, v in pending.items())
                _tot_str = ", ".join(f"{k} x{v}" for k, v in self._event_found_heroes.items())
                print(f"[{self.device_id}] [EVENT-HERO] สะสมยอด ({reason}): +{_cur_str} | รวม: {_tot_str}")
                _cur_roll_max.clear()

            _ev_tmpl_cache = {}
            def _find_bright_event(screen_bgr, img_name, threshold=0.85, y_range=None, min_ratio=0.65):
                """หาปุ่มที่สว่างอยู่จริง (กันกดปุ่มที่มืดอยู่ด้านหลังป๊อปอัพ เช่น ONCE MORE ตอนป๊อปอัพ OK เปิดอยู่)"""
                if screen_bgr is None:
                    return None
                path = img_name if os.path.sep in img_name or "/" in img_name else f"img/{img_name}"
                t = _ev_tmpl_cache.get(path)
                if t is None:
                    t = cv2.imread(path, cv2.IMREAD_COLOR)
                    _ev_tmpl_cache[path] = t
                if t is None:
                    return None
                th, tw = t.shape[:2]
                t_mean = float(t.mean()) or 1.0
                pts = ImgSearchADB(screen_bgr, path, threshold=threshold)
                sh, sw = screen_bgr.shape[:2]
                for (cx, cy) in pts:
                    if y_range and not (y_range[0] <= cy <= y_range[1]):
                        continue
                    x0 = max(0, cx - tw // 2)
                    y0 = max(0, cy - th // 2)
                    roi = screen_bgr[y0:min(sh, y0 + th), x0:min(sw, x0 + tw)]
                    if roi.size == 0:
                        continue
                    if (float(roi.mean()) / t_mean) >= min_ratio:
                        return (cx, cy)
                return None

            def _tap_event4_until_event5(stage_label, retry_prev_img=None):
                """หา match-hero ก่อนทุกครั้งแล้วค่อยกด gachaevent4.png (แท่นตัว R) ไล่ทีละตัวจนกว่าจะเจอ gachaevent5.png
                เจอฮีโร่ห้ามจบการทำงาน - จำ/สะสมยอดไว้ก่อนแล้วไล่กดต่อจนจบ (ไม่มี timeout)"""
                print(f"[{self.device_id}] [EVENT] [{stage_label}] หา match-hero + ไล่กด gachaevent4.png ทีละตัวจนกว่าจะเจอ gachaevent5.png (ไม่มี timeout)...")
                tap_cnt = 0
                last_retry_t = time.time()
                while getattr(self, "_running", True):
                    self.capture_screen()
                    scr = self._screen_color
                    _scan_event_heroes(scr)
                    if self.exists_in_cache("img/stopstep2.png"):
                        return "stopstep2"
                    if _find_bright_event(scr, "gachaevent5.png", threshold=0.85):
                        print(f"[{self.device_id}] [EVENT] [{stage_label}] พบ gachaevent5.png -> หยุดค้นหา gachaevent4.png (กดไป {tap_cnt} ครั้ง)")
                        return "event5"
                    pos4 = _find_bright_event(scr, "gachaevent4.png", threshold=0.78)
                    if not pos4:
                        pos4 = self._find_img_in_any_screen(scr, "img/gachaevent4.png", similarity=0.80)
                    if pos4:
                        # รอให้หน้าตัวละครนิ่งแล้วสแกน match-hero ซ้ำอีกรอบก่อนกด gachaevent4 (กันกดข้ามก่อนหน้าตัวขึ้นเต็ม)
                        _real_sleep(0.25)
                        self.capture_screen()
                        _scan_event_heroes(self._screen_color)
                        if self.exists_in_cache("img/stopstep2.png"):
                            return "stopstep2"
                        if _find_bright_event(self._screen_color, "gachaevent5.png", threshold=0.85):
                            print(f"[{self.device_id}] [EVENT] [{stage_label}] พบ gachaevent5.png -> หยุดค้นหา gachaevent4.png (กดไป {tap_cnt} ครั้ง)")
                            return "event5"
                        tap_cnt += 1
                        print(f"[{self.device_id}] [EVENT] [{stage_label}] กด gachaevent4.png ครั้งที่ {tap_cnt} ที่ {pos4}")
                        self.tap(pos4[0], pos4[1])
                        _real_sleep(0.4)
                    else:
                        # ถ้ายังไม่ขึ้น gachaevent4 และปุ่ม OK ก่อนหน้ายังค้างอยู่ (กดไม่ติด) ให้กดซ้ำ
                        if tap_cnt == 0 and retry_prev_img and (time.time() - last_retry_t) >= 3.0:
                            prev_pos = _find_bright_event(scr, retry_prev_img, threshold=0.85, y_range=(320, 445))
                            if prev_pos:
                                print(f"[{self.device_id}] [EVENT] [{stage_label}] ปุ่ม {retry_prev_img} ยังค้าง -> กดซ้ำที่ {prev_pos}")
                                self.tap(prev_pos[0], prev_pos[1])
                                last_retry_t = time.time()
                                _real_sleep(0.6)
                                continue
                            last_retry_t = time.time()
                        _real_sleep(0.25)
                return "stopped"

            def _resolve_img(stem):
                for ext in (".bmp", ".png"):
                    p = f"img/{stem}{ext}"
                    if os.path.exists(p):
                        return p
                return f"img/{stem}.bmp"

            def _wait_and_tap_img(path, threshold=0.85, stop_if_img=None, retry_prev_path=None):
                last_retry_t = time.time()
                while getattr(self, "_running", True):
                    self.capture_screen()
                    if stop_if_img and self.exists_in_cache(stop_if_img):
                        return "stopped"
                    pts = ImgSearchADB(self._screen_color, path, threshold=threshold)
                    pos = pts[0] if pts else self._find_img_in_any_screen(self._screen_color, path, similarity=threshold)
                    if pos:
                        print(f"[{self.device_id}] [EVENT] พบและกด {os.path.basename(path)} ที่ {pos}")
                        self.tap(pos[0], pos[1])
                        return True
                    if retry_prev_path and (time.time() - last_retry_t) >= 3.0:
                        p_pts = ImgSearchADB(self._screen_color, retry_prev_path, threshold=threshold)
                        p_pos = p_pts[0] if p_pts else self._find_img_in_any_screen(self._screen_color, retry_prev_path, similarity=threshold)
                        if p_pos:
                            print(f"[{self.device_id}] [EVENT] {os.path.basename(retry_prev_path)} ยังค้าง -> กดซ้ำที่ {p_pos}")
                            self.tap(p_pos[0], p_pos[1])
                        last_retry_t = time.time()
                    _real_sleep(0.35)
                return False

            def _finish_event(reason="complete"):
                _commit_event_roll(reason)
                if self._event_found_heroes:
                    _sum = ", ".join(f"{k} x{v}" for k, v in self._event_found_heroes.items())
                    print(f"[{self.device_id}] [EVENT-HERO] สรุปตัว Event ที่นับได้ทั้งหมด: {_sum}")
                else:
                    print(f"[{self.device_id}] [EVENT-HERO] สรุป: ไม่เจอตัว Event ในรอบนี้")

                if continue_to_swap_shop:
                    # ปิดป๊อปอัพ stopstep2 (ถ้ายังเปิดอยู่) ก่อนกด backgacha1 -> backgacha2 กลับ Lobby ไปทำ swap_shop ต่อ
                    self.capture_screen()
                    if self.exists_in_cache("img/stopstep2.png"):
                        for _ok_name in ("step3ok.png", "gachaevent6.png", "gachaevent2.png"):
                            _ok_pos = _find_bright_event(self._screen_color, _ok_name, threshold=0.85, y_range=(300, 445))
                            if _ok_pos:
                                print(f"[{self.device_id}] [EVENT] ปิดป๊อปอัพ stopstep2 ด้วย {_ok_name} ที่ {_ok_pos}")
                                self.tap(_ok_pos[0], _ok_pos[1])
                                _real_sleep(0.7)
                                break
                    print(f"[{self.device_id}] [EVENT] จบ swap_shopevent -> กด backgacha1 -> backgacha2 เพื่อทำ swap_shop ต่อ (ไม่มี timeout)")
                    bg1_path = _resolve_img("backgacha1")
                    bg2_path = _resolve_img("backgacha2")
                    r1 = _wait_and_tap_img(bg1_path, stop_if_img="img/gacha.png")
                    if r1 is True:
                        _real_sleep(0.8)
                        r2 = _wait_and_tap_img(bg2_path, stop_if_img="img/gacha.png", retry_prev_path=bg1_path)
                        if r2 is True:
                            _real_sleep(1.0)
                    # รอหน้า Lobby (gacha.png) โหลดพร้อมก่อนเข้า swap_shop (ไม่มี timeout)
                    _last_bg_retry = time.time()
                    while getattr(self, "_running", True):
                        self.capture_screen()
                        if self.exists_in_cache("img/gacha.png"):
                            print(f"[{self.device_id}] [EVENT] กลับถึง Lobby (พบ gacha.png) -> เริ่ม swap_shop")
                            break
                        if (time.time() - _last_bg_retry) >= 3.0:
                            for _bgp in (bg2_path, bg1_path):
                                _bp = ImgSearchADB(self._screen_color, _bgp, threshold=0.85)
                                _bpos = _bp[0] if _bp else self._find_img_in_any_screen(self._screen_color, _bgp, similarity=0.85)
                                if _bpos:
                                    print(f"[{self.device_id}] [EVENT] รอ Lobby แต่ยังพบ {os.path.basename(_bgp)} -> กดซ้ำที่ {_bpos}")
                                    self.tap(_bpos[0], _bpos[1])
                                    break
                            _last_bg_retry = time.time()
                        _real_sleep(0.5)
                    return "continue_swap_shop"

                # โหมดทำเฉพาะ swap_shopevent อย่างเดียว (ไม่ได้เปิด swap_shop คู่)
                if self._event_found_heroes:
                    _ev_prefix = "+".join(f"{_normalize_hero_label(k)}x{v}" for k, v in self._event_found_heroes.items() if v > 0)
                    print(f"[{self.device_id}] [EVENT-HERO] เก็บไฟล์เข้า backup-id ด้วยชื่อนำหน้า: {_ev_prefix}")
                    if self.backup_game_data(_ev_prefix):
                        self._swap_shop_backed_up = True
                    ui_stats.update_hero(_ev_prefix)
                    self.clear_and_restart()
                    return "backup_complete"

                all_tiket = config.get('all-tiket', config.get('all_tiket', 0))
                if all_tiket == 0:
                    self.clear_and_restart()
                return "complete"

            # Stage 1
            self.capture_screen()
            if check_critical_errors(self, self._screen_color, "stage1"): return "restart"
            if self.exists_in_cache("img/stopstep2.png"):
                return _finish_event("stopstep2 stage1")

            def _wait_find_event(img_name, retry_prev_img=None):
                img_path = f"img/{img_name}"
                prev_path = f"img/{retry_prev_img}" if retry_prev_img else None
                last_retry_t = time.time()
                while getattr(self, "_running", True):
                    self.capture_screen()
                    if self.exists_in_cache("img/stopstep2.png"):
                        return "stopstep2"
                    pts = ImgSearchADB(self._screen_color, img_path, threshold=0.85)
                    if pts:
                        return pts[0]
                    pos = self._find_img_in_any_screen(self._screen_color, img_path, similarity=0.85)
                    if pos:
                        return pos
                    if prev_path and (time.time() - last_retry_t) >= 3.0:
                        p_pts = ImgSearchADB(self._screen_color, prev_path, threshold=0.85)
                        p_pos = p_pts[0] if p_pts else self._find_img_in_any_screen(self._screen_color, prev_path, similarity=0.85)
                        if p_pos:
                            print(f"[{self.device_id}] [EVENT] ระหว่างรอ {img_name} ยังพบ {retry_prev_img} -> กดซ้ำที่ {p_pos}")
                            self.tap(p_pos[0], p_pos[1])
                        last_retry_t = time.time()
                    _real_sleep(0.35)
                return None

            # Sequence for Stage 1: gachaevent1 (10 times) -> gachaevent2 (OK) (ไม่กด gachaevent3 Skip, ไม่มี timeout)
            prev_img = None
            for img in ('gachaevent1.png', 'gachaevent2.png'):
                res = _wait_find_event(img, retry_prev_img=prev_img)
                if res == "stopstep2":
                    print(f"[{self.device_id}] [EVENT] พบ stopstep2.png ระหว่างรอ {img} - จบ Stage 1")
                    return _finish_event(f"stopstep2 waiting {img}")
                if not res:
                    return "stopped"
                print(f"[{self.device_id}] [EVENT] พบและกด {img} ที่ {res}")
                self.tap(res[0], res[1])
                _real_sleep(0.6)
                if self.exists("img/stopstep2.png"):
                    return _finish_event(f"stopstep2 after {img}")
                prev_img = img

            # ไล่กด gachaevent4.png ทีละตัวจนกว่าจะเจอ gachaevent5.png (ONCE MORE) (ไม่มี timeout)
            ev4_res = _tap_event4_until_event5("Stage 1", retry_prev_img="gachaevent2.png")
            if ev4_res == "stopstep2":
                return _finish_event("stopstep2 gachaevent4")
            if ev4_res == "stopped":
                return "stopped"
            self.capture_screen()
            _scan_event_heroes(self._screen_color)
            if not continue_to_swap_shop and not _hero_event_entries and check_hero_images(self, self._screen_color):
                self.backup_game_data()

            # Stage 2 Loop (ไม่มี timeout - วนค้นหาและกดตามลำดับเรื่อยๆ จนเจอ stopstep2.png)
            print(f"[{self.device_id}] [EVENT] เริ่ม Stage 2 (สุ่มต่อจนเจอ stopstep2.png - ไม่มี timeout)")
            while getattr(self, "_running", True):
                self.capture_screen()
                img = self._screen_color
                _scan_event_heroes(img)
                if self.exists_in_cache("img/stopstep2.png"):
                    print(f"[{self.device_id}] [EVENT] Stage 2 พบ stopstep2.png -> ไป Stage 3")
                    _commit_event_roll("จบ Stage 2")
                    break
                
                # Random swap_shopgachaevent check
                if os.path.exists("img/swap_shopgachaevent.png") and random.random() < 0.2: # 20% chance per capture
                    pos_ev = self._find_img_in_any_screen(img, "img/swap_shopgachaevent.png")
                    if pos_ev: self.tap(pos_ev[0], pos_ev[1])

                # ลำดับ: ปุ่ม OK ในป๊อปอัพ (y=320..445) -> กดแล้วไล่ gachaevent4 จนเจอ gachaevent5
                # -> ถ้ายังไม่เปิดป๊อปอัพก็กด ONCE MORE (gachaevent5) ที่สว่างอยู่จริง
                pos_ok = _find_bright_event(img, 'gachaevent6.png', threshold=0.85, y_range=(320, 445))
                if pos_ok:
                    _commit_event_roll("ก่อนกด gachaevent6.png")
                    print(f"[{self.device_id}] [EVENT] Stage 2 พบและกด gachaevent6.png ที่ {pos_ok}")
                    self.tap(pos_ok[0], pos_ok[1])
                    _real_sleep(0.6)
                    ev4_r2 = _tap_event4_until_event5("Stage 2", retry_prev_img="gachaevent6.png")
                    if ev4_r2 == "stopstep2":
                        print(f"[{self.device_id}] [EVENT] Stage 2 พบ stopstep2.png -> ไป Stage 3")
                        _commit_event_roll("จบ Stage 2")
                        break
                    if ev4_r2 == "stopped":
                        return "stopped"
                    continue

                pos_more = _find_bright_event(img, 'gachaevent5.png', threshold=0.85)
                if pos_more:
                    print(f"[{self.device_id}] [EVENT] Stage 2 พบและกด gachaevent5.png ที่ {pos_more}")
                    self.tap(pos_more[0], pos_more[1])
                    _real_sleep(0.6)
                    continue

                pos_r = _find_bright_event(img, 'gachaevent4.png', threshold=0.78)
                if pos_r:
                    ev4_r2f = _tap_event4_until_event5("Stage 2")
                    if ev4_r2f == "stopstep2":
                        print(f"[{self.device_id}] [EVENT] Stage 2 พบ stopstep2.png -> ไป Stage 3")
                        _commit_event_roll("จบ Stage 2")
                        break
                    if ev4_r2f == "stopped":
                        return "stopped"
                    continue

                _real_sleep(0.25)

            if not getattr(self, "_running", True):
                return "stopped"
            
            # Stage 3
            print(f"[{self.device_id}] Stage 3 swap_shopevent (ไม่มี timeout)")
            self.capture_screen()
            _scan_event_heroes(self._screen_color)
            pos_s3 = _find_bright_event(self._screen_color, 'step3ok.png', threshold=0.85, y_range=(320, 445))
            if pos_s3:
                print(f"[{self.device_id}] [EVENT] Stage 3 กด step3ok.png ที่ {pos_s3}")
                self.tap(pos_s3[0], pos_s3[1])
                _real_sleep(0.6)
            
            # Step 3 Loop (ไม่กด step3skip - ใช้ gachaevent4 ไล่ทีละตัวจนเจอ gachaevent5, ไม่มี timeout)
            while getattr(self, "_running", True):
                self.capture_screen()
                _scan_event_heroes(self._screen_color)
                if self.exists_in_cache("img/stopstep2.png"):
                    _commit_event_roll("จบ Stage 3")
                    break
                pos_l2 = _find_bright_event(self._screen_color, 'step3loop2.png', threshold=0.85, y_range=(320, 445))
                if pos_l2:
                    _commit_event_roll("ก่อนกด step3loop2.png")
                    print(f"[{self.device_id}] [EVENT] Stage 3 กด step3loop2.png ที่ {pos_l2}")
                    self.tap(pos_l2[0], pos_l2[1])
                    _real_sleep(0.6)
                    ev4_r3 = _tap_event4_until_event5("Stage 3", retry_prev_img="step3loop2.png")
                    if ev4_r3 == "stopstep2":
                        _commit_event_roll("จบ Stage 3")
                        break
                    if ev4_r3 == "stopped":
                        return "stopped"
                    continue
                pos_l1 = _find_bright_event(self._screen_color, 'step3loop1.png', threshold=0.85)
                if pos_l1:
                    print(f"[{self.device_id}] [EVENT] Stage 3 กด step3loop1.png ที่ {pos_l1}")
                    self.tap(pos_l1[0], pos_l1[1])
                    _real_sleep(0.6)
                    continue
                pos_r3 = _find_bright_event(self._screen_color, 'gachaevent4.png', threshold=0.78)
                if pos_r3:
                    ev4_r3f = _tap_event4_until_event5("Stage 3")
                    if ev4_r3f == "stopstep2":
                        _commit_event_roll("จบ Stage 3")
                        break
                    if ev4_r3f == "stopped":
                        return "stopped"
                    continue
                _real_sleep(0.25)

            if not getattr(self, "_running", True):
                return "stopped"

            return _finish_event("complete")
        except Exception as e:
            print(f"[{self.device_id}] Swap shopevent error: {e}")
            try:
                _commit_event_roll("error")
            except Exception:
                pass
            if self._event_found_heroes and not getattr(self, "_swap_shop_backed_up", False):
                _ev_prefix = "+".join(f"{_normalize_hero_label(k)}x{v}" for k, v in self._event_found_heroes.items() if v > 0)
                if _ev_prefix:
                    print(f"[{self.device_id}] [EVENT-HERO] พบตัว Event ก่อนเกิด error -> เก็บเข้า backup-id: {_ev_prefix}")
                    if self.backup_game_data(_ev_prefix):
                        self._swap_shop_backed_up = True
                    ui_stats.update_hero(_ev_prefix)
                    self.clear_and_restart()
                    return "backup_complete"
            return "error"

    @classmethod
    def _find_img_in_any_screen(cls, screen_img, template_path, similarity=0.9):
        """Helper for ImgSearchADB to use the bot's template cache on arbitrary images"""
        if screen_img is None: return None
        if len(screen_img.shape) == 3:
            gray = cv2.cvtColor(screen_img, cv2.COLOR_BGR2GRAY)
        else:
            gray = screen_img
            
        tmpl = cls._get_template(template_path)
        if tmpl is None: return None
        try:
            result = cv2.matchTemplate(gray, tmpl, cv2.TM_CCOEFF_NORMED)
            loc = np.where(result >= similarity)
            if len(loc[0]) > 0:
                y, x = loc[0][0], loc[1][0]
                h, w = tmpl.shape
                return (x + w // 2, y + h // 2)
        except: pass
        return None

    def process_auto_cap(self):
        """Auto-Cap (config "auto_cap") - ทำหลังเจอ stoplogin แบ่งเป็น 3 รอบแล้วสรุปยอดรวม:
        รอบ 1:
          findranger -> findranger1 -> findranger2 -> okfinranger -> sort-by1 -> sort-by2
          -> new-sort1 -> เลื่อน 5 รอบ (254,392 -> 247,173) -> หา/กด new-sort2 -> okfinranger
          -> sort-by3 -> เลื่อนหาตัวที่ต้องการ (จำยอดรอบ 1 + แคปหน้าจอไว้)
        รอบ 2:
          new-sort1 -> resetfind -> เลื่อนลงเบา ๆ -> fit-drak -> fit-light -> okfinranger
          -> sort-by3 -> เลื่อนหาตัวที่ต้องการ (จำยอดรอบ 2 + แคปหน้าจอไว้)
        รอบ 3:
          new-sort1 -> resetfind -> เลื่อน 5 รอบ (254,392 -> 247,173) -> หา/กด new-sort3 -> okfinranger
          -> sort-by3 -> เลื่อนหาตัวที่ต้องการ (จำยอดรอบ 3 + แคปหน้าจอไว้)
        รวมรูปรอบที่ติ๊กได้ + สรุปยอดรวมทั้ง 3 รอบแล้วค่อยออก + เช็ค Ruby/ตั๋ว + เก็บลง math-ranger/
        คืน dict {ชื่อ: จำนวนที่เจอรวมทั้ง 3 รอบ} (เก็บที่ self.auto_cap_found ด้วย)"""
        d = str(config.get("auto_cap_dir", "img/auto-cap")).rstrip("/\\")
        sim = float(config.get("auto_cap_similarity", 0.85))
        found = {}
        self.auto_cap_found = found
        self.auto_cap_found_rounds = {}
        print(f"[{self.device_id}] [AUTO-CAP] เริ่ม (โหมด 3 รอบ)")

        # โหลดรายชื่อรูปตัวละครที่จะหา (auto_cap_heroes ว่าง = ใช้ทุกรูปในโฟลเดอร์ auto_cap_dir)
        heroes = [h for h in (config.get("auto_cap_heroes") or []) if h]
        if not heroes and os.path.isdir(d):
            heroes = sorted(f for f in os.listdir(d) if f.lower().endswith((".png", ".bmp", ".jpg"))
                            and os.path.splitext(f)[0].lower() not in ("cormfrim", "verify-math", "out"))   # รูปยืนยัน ไม่ใช่ตัวละคร
        if not heroes:
            print(f"[{self.device_id}] [AUTO-CAP] ไม่มีรูปตัวละครใน {d}/ - จบ")
            return found
        print(f"[{self.device_id}] [AUTO-CAP] หา {len(heroes)} ตัว: {', '.join(os.path.splitext(h)[0] for h in heroes)}")

        sw = config.get("auto_cap_swipe") or [257, 455, 3, 442, 5000]
        fsw = config.get("auto_cap_filter_swipe") or [254, 392, 247, 173, 300]
        fx1, fy1, fx2, fy2 = int(fsw[0]), int(fsw[1]), int(fsw[2]), int(fsw[3])
        fdur = int(fsw[4]) if len(fsw) > 4 else 300
        # รอบ 2 เลื่อนลงนิดเดียวแบบช้า ๆ ไม่ให้เหวี่ยงเลย Dark/Light (ปรับได้ผ่าน auto_cap_filter_swipe_r2)
        fsw2 = config.get("auto_cap_filter_swipe_r2") or [254, 392, 247, 292, 1200]
        f2x1, f2y1, f2x2, f2y2 = int(fsw2[0]), int(fsw2[1]), int(fsw2[2]), int(fsw2[3])
        f2dur = int(fsw2[4]) if len(fsw2) > 4 else 1200
        rounds = int(config.get("auto_cap_scroll_rounds", 40))
        rounds_r2 = int(config.get("auto_cap_scroll_rounds_r2", 15))
        rounds_r3 = int(config.get("auto_cap_scroll_rounds_r3", 3))

        def _click_img(name, pause=0.8):
            print(f"[{self.device_id}] [AUTO-CAP] รอกด {name} ...")
            self.wait_and_click_image(os.path.join("img", name), timeout=10 ** 9, similarity=sim)
            if pause:
                sleep(pause)

        def _filter_swipe(times, label="", gentle=False):
            x1, y1, x2, y2, dur = (f2x1, f2y1, f2x2, f2y2, f2dur) if gentle else (fx1, fy1, fx2, fy2, fdur)
            for i in range(1, times + 1):
                print(f"[{self.device_id}] [AUTO-CAP] {label}เลื่อนตัวกรอง ({x1},{y1} -> {x2},{y2}, {dur}ms) รอบ {i}/{times}")
                self.swipe(x1, y1, x2, y2, dur)
                _real_sleep(0.45)

        def _wait_filter_closed():
            _real_sleep(0.6)
            _t0 = time.time()
            while time.time() - _t0 < 3.0:
                self.capture_screen()
                if not self._find_in_screen(os.path.join("img", "okfinranger.png"), similarity=sim):
                    break
                _real_sleep(0.3)

        out_img = os.path.join(d, "out.png")

        def _ensure_sell_mode(pass_label):
            """เข้าหน้า SELL (sort-by3.png) - ถ้าอยู่ในหน้า SELL อยู่แล้ว (เห็น out.png) ห้ามกดซ้ำ (ปุ่ม SELL เป็นสีแดง = กดขาย)"""
            self.capture_screen()
            if os.path.exists(out_img) and self._find_in_screen(out_img, similarity=0.85):
                print(f"[{self.device_id}] [AUTO-CAP] [{pass_label}] อยู่ในโหมด SELL อยู่แล้ว (เจอ out.png) - ข้ามการกด sort-by3.png")
                return
            _click_img("sort-by3.png", pause=0.8)

        def _find_all(path):
            """ทุกตำแหน่งที่รูปนี้ตรงบนจอ (ตัดตำแหน่งซ้อนกันออก)"""
            tmpl = self._get_template(path)
            if tmpl is None or self._screen is None:
                return []
            # สแกนเฉพาะพื้นที่ลิสต์การ์ด (auto_cap_scan_area = x1,y1,x2,y2) ไม่ไปเจอของนอกลิสต์
            ax1, ay1, ax2, ay2 = [int(v) for v in (config.get("auto_cap_scan_area") or [12, 367, 774, 523])]
            area = self._screen[ay1:ay2, ax1:ax2]
            h, w = tmpl.shape[:2]
            if area.shape[0] < h or area.shape[1] < w:
                return []
            res = cv2.matchTemplate(area, tmpl, cv2.TM_CCOEFF_NORMED)
            pts = []
            for y, x in sorted(zip(*np.where(res >= sim)), key=lambda p: -res[p[0], p[1]]):
                cx, cy = int(x + w // 2 + ax1), int(y + h // 2 + ay1)
                if all(abs(cx - px) > w // 2 or abs(cy - py) > h // 2 for px, py in pts):
                    pts.append((cx, cy))
            return pts

        chk = config.get("auto_cap_check_offset") or [150, -74]   # ติ๊กมุมขวาบนการ์ด เทียบกับจุดกลางรูปหน้าตัว

        verify = str(config.get("auto_cap_verify", "") or "")
        if not verify:                       # รูปติ๊กแดงยืนยันว่าการ์ดถูกเลือกแล้ว: ของผู้ใช้ใน auto-cap ก่อน
            for _v in (os.path.join(d, "cormfrim.png"), os.path.join(d, "verify-math.png"), "img/verify-math.png"):
                if os.path.exists(_v):
                    verify = _v
                    break
        verify_t = cv2.imread(verify, cv2.IMREAD_COLOR) if os.path.exists(verify) else None

        def _already_selected(x, y):
            """การ์ดนี้ถูกเลือกไปแล้ว = เห็นรูป verify-math (ติ๊กแดง) ที่มุมการ์ด -> ห้ามกดซ้ำ (กดซ้ำ = ยกเลิก)
            การ์ดเลื่อนไปซ้ายหลังปัดจอ จึงเจอตัวเดิมซ้ำได้ - เช็คทีละใบ (ตัวชื่อเดียวกัน 2 ใบติดกันก็กดครบ)"""
            img_c = getattr(self, "_screen_color", None)
            if img_c is None:
                return False
            cx, cy = x + int(chk[0]), y + int(chk[1])
            hh, ww = img_c.shape[:2]
            roi = img_c[max(0, cy - 40):min(hh, cy + 40), max(0, cx - 40):min(ww, cx + 40)]
            if verify_t is not None and roi.shape[0] >= verify_t.shape[0] and roi.shape[1] >= verify_t.shape[1]:
                return float(cv2.matchTemplate(roi, verify_t, cv2.TM_CCOEFF_NORMED).max()) >= 0.8
            # ไม่มีรูป verify-math -> ดูสีแดงแทน
            roi = roi.astype(int)
            b, g, r = roi[..., 0], roi[..., 1], roi[..., 2]
            return int(((r > 170) & (g < 90) & (b < 90)).sum()) > 100

        def _scan_pass(pass_label, pass_rounds):
            """เลื่อนหา + กดทุกตัวที่ตรงในรอบนี้ (จำยอดแยกของรอบ + สะสมลง found รวม)"""
            pass_found = {}
            for rnd in range(1, pass_rounds + 1):
                sleep(0.8)
                self.capture_screen()
                for h in heroes:
                    pts = _find_all(os.path.join(d, h))
                    if not pts:
                        continue
                    name = os.path.splitext(os.path.basename(h))[0]
                    for (x, y) in pts:
                        if _already_selected(x, y):
                            continue
                        print(f"[{self.device_id}] [AUTO-CAP] [{pass_label}] รอบเลื่อน {rnd}: เจอ {name} ที่ ({x},{y}) -> กด")
                        self.tap(x, y)
                        sleep(0.6)
                        self.capture_screen()
                        if _already_selected(x, y):
                            pass_found[name] = pass_found.get(name, 0) + 1
                            found[name] = found.get(name, 0) + 1
                        else:
                            print(f"[{self.device_id}] [AUTO-CAP] [{pass_label}] กด {name} แล้วยังไม่เห็นรูปยืนยัน ({os.path.basename(verify)}) - ไม่นับ")
                if rnd < pass_rounds:
                    self.swipe(sw[0], sw[1], sw[2], sw[3], int(sw[4]))
                    _got_pass = sum(pass_found.values())
                    _got_all = sum(found.values())
                    print(f"[{self.device_id}] [AUTO-CAP] [{pass_label}] เลื่อนแล้ว {rnd}/{pass_rounds - 1} ครั้ง | รอบนี้ {_got_pass} ตัว | รวม {_got_all} ตัว"
                          + (f" ({', '.join(f'{k} x{v}' for k, v in found.items())})" if found else ""))
            if pass_found:
                print(f"[{self.device_id}] [AUTO-CAP] จบ [{pass_label}] จำไว้ได้: " + ", ".join(f"{k} x{v}" for k, v in pass_found.items()))
            else:
                print(f"[{self.device_id}] [AUTO-CAP] จบ [{pass_label}] เลื่อนครบ {pass_rounds} รอบ ไม่เจอตัวที่ต้องการในรอบนี้")
            return pass_found

        self._in_auto_cap = True
        try:
            # ===== รอบที่ 1: กรอง + เรียง -> new-sort1 -> เลื่อน 5 รอบ -> new-sort2 -> okfinranger -> sort-by3 -> สแกน =====
            print(f"[{self.device_id}] [AUTO-CAP] === เริ่มรอบที่ 1/3 (new-sort2) ===")
            for name in ("findranger.png", "findranger1.png", "findranger2.png", "okfinranger.png",
                         "sort-by1.png", "sort-by2.png"):
                _click_img(name, pause=0.8)

            _click_img("new-sort1.bmp", pause=0)
            _real_sleep(0.6)
            _filter_swipe(5, "[รอบ 1/3] ")
            while True:
                print(f"[{self.device_id}] [AUTO-CAP] [รอบ 1/3] หาและกด new-sort2.bmp ...")
                if self.wait_and_click_image(os.path.join("img", "new-sort2.bmp"), timeout=4, similarity=sim):
                    sleep(0.8)
                    break
                print(f"[{self.device_id}] [AUTO-CAP] [รอบ 1/3] ยังไม่เจอ new-sort2.bmp -> เลื่อนเพิ่ม 1 รอบ")
                _filter_swipe(1, "[รอบ 1/3] ")
            _click_img("okfinranger.png", pause=0)
            _wait_filter_closed()
            _ensure_sell_mode("รอบ 1/3")
            found_r1 = _scan_pass("รอบ 1/3", rounds)
            # แคปหน้าจอรอบ 1 เก็บไว้ก่อน (รอบถัดไปจะรีเซ็ตตัวที่เลือกในเกม)
            sleep(0.4)
            self.capture_screen()
            r1_screen = self._screen_color.copy() if getattr(self, "_screen_color", None) is not None else None
            print(f"[{self.device_id}] [AUTO-CAP] แคปหน้าจอรอบ 1 ไว้แล้ว")

            # ===== รอบที่ 2: new-sort1 -> resetfind -> เลื่อนลงนิดเดียวแบบนุ่มนวล -> fit-drak -> fit-light -> okfinranger -> sort-by3 -> สแกน =====
            print(f"[{self.device_id}] [AUTO-CAP] === เริ่มรอบที่ 2/3 (fit-drak + fit-light) ===")
            _click_img("new-sort1.bmp", pause=0)
            _real_sleep(0.6)
            _click_img("resetfind.png", pause=0)
            _real_sleep(0.6)
            _filter_swipe(1, "[รอบ 2/3] ", gentle=True)
            _r2_nudge = 0
            while True:
                print(f"[{self.device_id}] [AUTO-CAP] [รอบ 2/3] หาและกด fit-drak.bmp ...")
                if self.wait_and_click_image(os.path.join("img", "fit-drak.bmp"), timeout=3, similarity=sim):
                    sleep(0.8)
                    break
                _r2_nudge += 1
                if _r2_nudge <= 4:
                    print(f"[{self.device_id}] [AUTO-CAP] [รอบ 2/3] ยังไม่เจอ fit-drak.bmp -> ขยับลงเบา ๆ เพิ่ม ({_r2_nudge}/4)")
                    _filter_swipe(1, "[รอบ 2/3] ", gentle=True)
                else:
                    # กันกรณีเลื่อนเกินไปแล้ว -> กด resetfind แล้วเริ่มเลื่อนเบา ๆ ใหม่
                    print(f"[{self.device_id}] [AUTO-CAP] [รอบ 2/3] ไม่เจอ fit-drak.bmp -> กด resetfind แล้วเลื่อนเบา ๆ ใหม่")
                    _r2_nudge = 0
                    _click_img("resetfind.png", pause=0)
                    _real_sleep(0.6)
                    _filter_swipe(1, "[รอบ 2/3] ", gentle=True)
            _click_img("fit-light.bmp", pause=0.8)
            _click_img("okfinranger.png", pause=0)
            _wait_filter_closed()
            _ensure_sell_mode("รอบ 2/3")
            found_r2 = _scan_pass("รอบ 2/3", rounds_r2)
            sleep(0.4)
            self.capture_screen()
            r2_screen = self._screen_color.copy() if getattr(self, "_screen_color", None) is not None else None
            print(f"[{self.device_id}] [AUTO-CAP] แคปหน้าจอรอบ 2 ไว้แล้ว")

            # ===== รอบที่ 3: new-sort1 -> resetfind -> เลื่อน 5 รอบ -> new-sort3 -> okfinranger -> sort-by3 -> สแกน =====
            print(f"[{self.device_id}] [AUTO-CAP] === เริ่มรอบที่ 3/3 (new-sort3) ===")
            _click_img("new-sort1.bmp", pause=0)
            _real_sleep(0.6)
            _click_img("resetfind.png", pause=0)
            _real_sleep(0.6)
            _filter_swipe(5, "[รอบ 3/3] ")
            while True:
                print(f"[{self.device_id}] [AUTO-CAP] [รอบ 3/3] หาและกด new-sort3.bmp ...")
                if self.wait_and_click_image(os.path.join("img", "new-sort3.bmp"), timeout=4, similarity=sim):
                    sleep(0.8)
                    break
                print(f"[{self.device_id}] [AUTO-CAP] [รอบ 3/3] ยังไม่เจอ new-sort3.bmp -> เลื่อนเพิ่ม 1 รอบ")
                _filter_swipe(1, "[รอบ 3/3] ")
            _click_img("okfinranger.png", pause=0)
            _wait_filter_closed()
            _ensure_sell_mode("รอบ 3/3")
            found_r3 = _scan_pass("รอบ 3/3", rounds_r3)
            sleep(0.4)
            self.capture_screen()
            r3_screen = self._screen_color.copy() if getattr(self, "_screen_color", None) is not None else None
            print(f"[{self.device_id}] [AUTO-CAP] แคปหน้าจอรอบ 3 ไว้แล้ว")
        finally:
            self._in_auto_cap = False

        # รวมภาพเฉพาะรอบที่ติ๊กตัวได้ (รอบที่ไม่เจออะไรไม่แปะแถบว่างลงรูป)
        rx1, ry1, rx2, ry2 = [int(v) for v in (config.get("auto_cap_r2_crop") or [5, 233, 544, 301])]
        px, py = [int(v) for v in (config.get("auto_cap_r2_paste_xy") or [5, 301])]
        pasted_bottom = 0
        hit_rounds = [
            (lbl, scr) for lbl, scr, f in (
                ("รอบ 1", r1_screen, found_r1),
                ("รอบ 2", r2_screen, found_r2),
                ("รอบ 3", r3_screen, found_r3),
            ) if f and scr is not None
        ]
        if not hit_rounds:
            combined_screen = (r3_screen if r3_screen is not None
                               else (r2_screen if r2_screen is not None else r1_screen))
            if combined_screen is not None:
                combined_screen = combined_screen.copy()
        else:
            base_lbl, base_scr = hit_rounds[0]
            combined_screen = base_scr.copy()
            cur_y = py
            for extra_lbl, extra_scr in hit_rounds[1:]:
                h2, w2 = extra_scr.shape[:2]
                hb, wb = combined_screen.shape[:2]
                cx1, cx2 = max(0, min(rx1, w2)), max(0, min(rx2, w2))
                cy1, cy2 = max(0, min(ry1, h2)), max(0, min(ry2, h2))
                cw, ch = cx2 - cx1, cy2 - cy1
                if cw > 0 and ch > 0 and cur_y < hb and px < wb:
                    pw = min(cw, wb - px)
                    ph = min(ch, hb - cur_y)
                    combined_screen[cur_y:cur_y + ph, px:px + pw] = extra_scr[cy1:cy1 + ph, cx1:cx1 + pw]
                    pasted_bottom = max(pasted_bottom, cur_y + ph)
                    print(f"[{self.device_id}] [AUTO-CAP] รวมรูป {base_lbl} + แถบ{extra_lbl} ({cx1},{cy1}->{cx2},{cy2}) วางที่ ({px},{cur_y}) แล้ว")
                    cur_y += ph
            if len(hit_rounds) == 1:
                print(f"[{self.device_id}] [AUTO-CAP] ติ๊กได้เฉพาะ{base_lbl} - ใช้รูป{base_lbl} อย่างเดียว (ไม่แปะแถบว่างจากรอบอื่น)")

        # ===== สรุปยอดรวมทั้ง 3 รอบแล้วค่อยจบการทำงาน =====
        self.auto_cap_found_rounds = {"round1": found_r1, "round2": found_r2, "round3": found_r3}
        _fmt = lambda d_: ", ".join(f"{k} x{v}" for k, v in d_.items()) if d_ else "ไม่เจอ"
        print(f"[{self.device_id}] [AUTO-CAP] ===== สรุปยอดรวมทั้งหมด (3 รอบ) =====")
        print(f"[{self.device_id}] [AUTO-CAP]   รอบ 1 (new-sort2): {_fmt(found_r1)}")
        print(f"[{self.device_id}] [AUTO-CAP]   รอบ 2 (fit-drak+fit-light): {_fmt(found_r2)}")
        print(f"[{self.device_id}] [AUTO-CAP]   รอบ 3 (new-sort3): {_fmt(found_r3)}")
        if found:
            print(f"[{self.device_id}] [AUTO-CAP]   ยอดรวมทั้งหมด ({sum(found.values())} ตัว): {_fmt(found)}")
        else:
            print(f"[{self.device_id}] [AUTO-CAP]   ยอดรวมทั้งหมด: ไม่เจอตัวที่ต้องการเลยทั้ง 3 รอบ")
        self._auto_cap_out_and_ruby(found, combined_screen=combined_screen, min_crop_y2=pasted_bottom)
        return found

    def _auto_cap_out_and_ruby(self, found, combined_screen=None, min_crop_y2=0):
        """หลังเลื่อนหาเสร็จ:
        1) แคปพื้นที่ทีม (auto_cap_team_crop, default 1,250-994,352) ก่อนกด out
           (ถ้ารวมรูป 2 รอบส่งมาใน combined_screen จะใช้รูปนั้นเป็น team.png / merged.png)
        2) out: กด out.png (X) แล้วกดลูกศรกลับจนเห็น stoplogin (Lobby)
        3) เช็ค Ruby/ตั๋ว แล้วแคปแถบบน (auto_cap_crop, default 373,9-628,44)
        4) เก็บลง math-ranger/<ตัวที่เจอ>/<ชื่อไอดี>/ :
             ruby-check.png, team.png, ruby[x]+ticket[y]+kappax1+ชื่อเดิม.xml"""
        def _crop(box, src_img=None):
            img_c = src_img if src_img is not None else getattr(self, "_screen_color", None)
            if img_c is None:
                return None
            hh, ww = img_c.shape[:2]
            x1, y1, x2, y2 = [int(v) for v in box]
            x1, x2 = max(0, min(x1, ww)), max(0, min(x2, ww))
            y1, y2 = max(0, min(y1, hh)), max(0, min(y2, hh))
            return img_c[y1:y2, x1:x2].copy() if x2 > x1 and y2 > y1 else None

        def _write_png(path, img):
            if img is None:
                return False
            ok, buf = cv2.imencode(".png", img)
            if ok:
                with open(path, "wb") as f:   # ผ่าน buffer - ชื่อไฟล์ภาษาไทย/ยาว cv2.imwrite เขียนไม่ได้
                    f.write(buf.tobytes())
            return ok

        # 1) แคปทีมก่อนออก (cab-sell = 1 -> แคปทั้งหน้าจอ แล้วรวมกับรูป ruby-check ตอนท้าย)
        if combined_screen is None:
            self.capture_screen()
            src_team = getattr(self, "_screen_color", None)
        else:
            src_team = combined_screen
        cab_sell = int(config.get("cab-sell", 0) or 0)
        if cab_sell and src_team is not None:
            team_img = src_team.copy()
        else:
            box = list(config.get("auto_cap_team_crop") or [4, 191, 950, 304])
            if min_crop_y2 and int(box[3]) < int(min_crop_y2):
                box[3] = int(min_crop_y2)
            team_img = _crop(box, src_img=src_team)

        # 2) out
        d = str(config.get("auto_cap_dir", "img/auto-cap")).rstrip("/\\")
        out_img = os.path.join(d, "out.png")
        if os.path.exists(out_img):
            if self.wait_and_click_image(out_img, timeout=10, similarity=0.85):
                print(f"[{self.device_id}] [AUTO-CAP] กด out แล้ว")
                sleep(1.5)
        back = config.get("auto_cap_back_xy") or [33, 27]
        for _ in range(int(config.get("auto_cap_back_max", 6))):
            self.capture_screen()
            if self._at_lobby(similarity=0.8):
                break
            self.tap(back[0], back[1])
            sleep(1.5)
        # 3) เช็ค Ruby/ตั๋ว + แคปแถบบน (Auto-Cap ทำเสมอเพื่อเอา ruby/ticket ไปแปะ merged.png และตั้งชื่อ xml; ปิดได้ด้วย auto_cap_check_ruby=0)
        if int(config.get("auto_cap_check_ruby", 1) or 0):
            print(f"[{self.device_id}] [AUTO-CAP] ออกจากหน้าทีมแล้ว - เช็ค Ruby/ตั๋วต่อ")
            ruby, ticket = self.process_check_ruby_ticket(from_lobby=True)
            self._ruby_ticket = (ruby, ticket)
            self._auto_cap_rt = True              # อ่านแล้ว ไม่ต้องอ่านซ้ำตอนท้าย
        else:
            print(f"[{self.device_id}] [AUTO-CAP] ออกจากหน้าทีมแล้ว - ข้าม Ruby/ตั๋ว (ปิด auto_cap_check_ruby)")
            ruby, ticket = None, None
            self._auto_cap_rt = False
        self.capture_screen()
        ruby_img = _crop(config.get("auto_cap_crop") or [373, 9, 628, 44])

        # 4) เก็บ
        safe = lambda s: re.sub(r'[\\/:*?"<>|]', "_", s)
        tag_dir = "+".join(sorted(found)) if found else "none"
        base = os.path.splitext(self.current_original_filename or self.device_id.replace(":", "_"))[0]
        # ตัดหัวชื่อที่บอทเคยเติมไว้ (เช่น "Suzaku+-", "ruby[19]+ticket[3]+", "SuzakuUx1+Izukux1+Narumix2+", "none+") ไม่ให้ซ้ำซ้อน
        base = re.sub(r'^(?:[^+\[\]]*\+-)?(?:(?:ruby\[[^\]]*\]|ticket\[[^\]]*\]|none|[^+\[\]]+x\d+)\+)*', "", base) or base
        id_dir = os.path.join(str(config.get("auto_cap_shot_dir", "math-ranger")), safe(tag_dir), safe(base))
        # path ยาวเกิน 260 ตัว (ชื่อไอดียาว) Windows เขียนไฟล์ไม่ได้ -> ไฟล์ใช้ path แบบยาว (\\?\ นำหน้า)
        _bs = chr(92)
        lp = (lambda x: _bs * 2 + "?" + _bs + os.path.abspath(x)) if os.name == "nt" else (lambda x: x)
        try:
            os.makedirs(id_dir, exist_ok=True)
            _write_png(lp(os.path.join(id_dir, "ruby-check.png")), ruby_img)
            _write_png(lp(os.path.join(id_dir, "team.png")), team_img)
            if cab_sell and team_img is not None and ruby_img is not None:
                # รวมรูป: แปะแถบ ruby/ตั๋ว ทับแถบ ruby/ทอง มุมขวาบนของภาพทั้งหน้าจอ (auto_cap_merge_box)
                mx1, my1, mx2, my2 = [int(v) for v in (config.get("auto_cap_merge_box") or [605, 8, 895, 48])]
                merged = team_img.copy()
                merged[my1:my2, mx1:mx2] = cv2.resize(ruby_img, (mx2 - mx1, my2 - my1), interpolation=cv2.INTER_CUBIC)
                _write_png(lp(os.path.join(id_dir, "merged.png")), merged)
            tag = "+".join(f"{k}x{v}" for k, v in found.items()) or "none"
            xml_dst = lp(os.path.join(id_dir, safe(f"ruby[{ruby}]+ticket[{ticket}]+{tag}+{base}") + ".xml"))
            # ไฟล์ไอดี: ดึงจากในเกมตรง ๆ (ไฟล์ต้นฉบับในคิวอาจถูกย้าย/เปลี่ยนชื่อไปแล้ว -> เคยไม่มี xml)
            remote = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
            tmp_r = f"/data/local/tmp/autocap_{self.device_id.replace(':', '_')}.xml"
            tmp_l = os.path.join(tempfile.gettempdir(), f"autocap_{self.device_id.replace(':', '_')}.xml")
            self.adb_shell(f"su -c 'cp {remote} {tmp_r}; chmod 666 {tmp_r}'", timeout=15)
            self.adb_run([self.adb_cmd, "-s", self.device_id, "pull", tmp_r, tmp_l], timeout=20)
            self.adb_shell(f"su -c 'rm -f {tmp_r}'", timeout=10)
            src = getattr(self, "current_xml_path", None)
            if os.path.exists(tmp_l) and os.path.getsize(tmp_l) > 0:
                shutil.move(tmp_l, xml_dst)
            elif src and os.path.exists(src):
                shutil.copy2(src, xml_dst)
            else:
                print(f"[{self.device_id}] [AUTO-CAP] ดึงไฟล์ไอดีไม่ได้ (ทั้งจากเกมและไฟล์ต้นฉบับ)")
            print(f"[{self.device_id}] [AUTO-CAP] เก็บแล้วที่ {id_dir} (xml: {'มี' if os.path.exists(xml_dst) else 'ไม่มี'})")
        except Exception as e:
            print(f"[{self.device_id}] [AUTO-CAP] เก็บไม่สำเร็จ: {e}")

    def process_swap_shop(self, skip_event=False):
        """Standard process_swap_shop logic integrated from user snippet"""
        device = self # map 'device' to 'self' for snippet compatibility
        device._swap_shop_backed_up = False
        network_monitor = NetworkMonitor()

        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] เริ่ม swap shop - Device: {device.device_id}"
              + (" (หลัง swap_shopevent)" if skip_event else ""))
        
        # โหลด config สำหรับตรวจสอบ all-in mode และ max-gacha
        try:
            all_in_mode = config.get('all-in', 0)
            max_gacha = config.get('max-gacha', 0)
            swap_shopevent_enabled = 0 if skip_event else config.get('swap_shopevent', 0)
            
            if all_in_mode:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] โหมด All-In เปิดใช้งาน - ไม่ตรวจสอบ gachaout.png")
            else:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] โหมดปกติ - ตรวจสอบ gachaout.png")
            
            if max_gacha > 0:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] กำหนดจำนวนการสุ่มสูงสุด: {max_gacha} ครั้ง")
            else:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ไม่จำกัดจำนวนการสุ่ม")
        except Exception as e:
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Error loading config: {e} - ใช้โหมดปกติ")
            all_in_mode = 0
            max_gacha = 0
            swap_shopevent_enabled = 0
        
        found_initial_swap_shop = False
        channel_selected = False
        entry_miss_count = 0
        loop_beat = 0
        checked_waitgacha = False
        running = True
        first_sequence_position = 0
        second_sequence_position = 0
        gacha_count = 0

        # ยอด hero-event ที่นับสะสมไว้จากรอบ swap_shopevent ก่อนหน้า (เอามารวมลงชื่อไฟล์ตอนจบ)
        event_found_map = dict(getattr(device, "_event_found_heroes", None) or {})
        event_prefix_parts = [f"{_normalize_hero_label(k)}x{v}" for k, v in event_found_map.items() if v > 0]
        if event_prefix_parts:
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [EVENT-HERO] พกยอดจากรอบ Event มารวม: {'+'.join(event_prefix_parts)}")

        # Hero_low: ตัวรอง หาเสมอถ้าตั้งรูปไว้ ต่างกันแค่ "เจอแล้วทำอะไรต่อ"
        #   enabled = 1 -> จดชื่อไว้ แล้วสุ่มต่อ เผื่อได้ตัวหลัก
        #   enabled = 0 -> เจอแล้วจบเลย ส่งไฟล์ออกทันที
        found_low_names = []
        hero_low_entries = load_hero_low()
        hero_low_continue = hero_low_keeps_rolling()
        if hero_low_entries:
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Hero_low - "
                  f"หาเพิ่ม {len(hero_low_entries)} ตัว "
                  f"({', '.join(n for _, n in hero_low_entries)}) | "
                  f"เจอแล้ว: {'สุ่มต่อ' if hero_low_continue else 'จบเลย'}")

        def _is_swap_slot_on():
            """อ่านค่า swap_slot สดจาก configmain.json เสมอ (ปิดในหน้า Config แล้วมีผลทันทีไม่ต้องรีบอท)"""
            try:
                _cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json")
                if os.path.exists(_cfg_path):
                    with open(_cfg_path, "r", encoding="utf-8") as _f:
                        _live = json.load(_f)
                    if "swap_slot" in _live:
                        return bool(int(_live.get("swap_slot", 0) or 0))
            except Exception:
                pass
            return bool(int(config.get("swap_slot", 0) or 0))

        swap_slot_enabled = _is_swap_slot_on()
        slot_round = 1
        slot_max_rounds = 3
        slot_found_names = []

        def build_prefix(main_name=None):
            """ชื่อไฟล์ = ตัว Event ที่นับไว้ + ตัวรองที่เจอ + ตัวหลักจากทุกรอบ เช่น DekuU+bakugo (ไม่มี '+' ต่อท้ายเดี่ยว)"""
            raw_parts = list(event_prefix_parts) + list(found_low_names) + list(slot_found_names)
            if main_name:
                raw_parts.append(main_name)
            parts = [_normalize_hero_label(p) for p in raw_parts if _normalize_hero_label(p)]
            return "+".join(parts) if parts else None

        def keep_low_if_any(reason):
            """เงื่อนไขออกแบบไม่เจอตัวหลัก

            ถ้าระหว่างทางเจอ hero-event หรือตัวรอง หรือตัวหลักจากรอบ swap_slot ก่อนหน้า
            ให้เก็บไฟล์เข้า backup-id พร้อมชื่อที่รวมไว้แทนที่จะทิ้งไป random-Fail
            """
            if not found_low_names and not event_prefix_parts and not slot_found_names:
                return None
            low_prefix = build_prefix()
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] "
                  f"{reason} - ได้ตัวสะสม {low_prefix} เก็บเข้า backup-id")
            device.backup_game_data(low_prefix)
            ui_stats.update_hero(low_prefix)
            device._swap_shop_backed_up = True
            device.clear_and_restart()
            sleep(2)
            return "backup_complete"
        
        last_click_position = None
        last_image_hash = None
        last_image_time = time.time()
        
        stopgacha4_last_seen = None
        stopgacha4_last_position = None
        gachafix_last_seen = None
        
        stopgacha4_clicked = False
        stopgacha4_streak = 0      # เจอ stopgacha4 ซ้ำ ๆ ติดกันกี่รอบ (กดแล้วจอยังเป็นอันเดิม)
        stopgacha4_prev = False    # รอบก่อนหน้าเจอ stopgacha4 ไหม - รอบไหนเป็นจออื่น = นับใหม่
        gacha3_start_time = None
        gacha3_timeout = 1.5 
        
        last_gacha1_check = time.time()
        gacha1_check_interval = 15 
        current_image_start_time = time.time()
        sequence_timeout = 2.0 

        def color_score(path):
            """คะแนน match สูงสุดของภาพสี (เอาไว้ดูใน log ว่าใกล้เกณฑ์แค่ไหน)"""
            try:
                tmpl = cv2.imread(path, cv2.IMREAD_COLOR)
                if tmpl is None or device._screen_color is None:
                    return 0.0
                return float(np.max(cv2.matchTemplate(device._screen_color, tmpl, cv2.TM_CCOEFF_NORMED)))
            except Exception:
                return 0.0

        def find_btn2(path):
            """ปุ่มกด (กดตำแหน่งที่เจอ): ภาพสีล้วนแบบ ImgSearchADB เดิม
            เริ่ม 0.95 ไม่เจอค่อยลด 0.8 - ไม่ใช้ภาพขาวดำ"""
            pos = ImgSearchADB(device._screen_color, path, threshold=0.95)
            if pos and len(pos) > 0:
                return pos
            pos = ImgSearchADB(device._screen_color, path, threshold=0.8)
            if pos and len(pos) > 0:
                return pos
            return []

        def find_cond(path):
            """เงื่อนไขจบ + ปุ่มที่กดพิกัดตายตัว: ภาพสีที่ 0.95 เท่านั้น (แบบเดิมเป๊ะ)
            ห้ามลดเป็น 0.8 - เคยเจอ clear-ruby มั่วและกดพิกัดมั่วมาแล้ว"""
            pos = ImgSearchADB(device._screen_color, path, threshold=0.95)
            return pos if pos and len(pos) > 0 else []
        
        def check_gachaout_after_click(timeout=3):
            if all_in_mode: return False
            start_time = time.time()
            gachaout_found_time = None
            while time.time() - start_time < timeout:
                try:
                    device.capture_screen()
                    adb_img = device._screen_color
                    gachaout_pos = find_cond('img/gachaout.png')
                    if gachaout_pos:
                        if gachaout_found_time is None:
                            gachaout_found_time = time.time()
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] พบ gachaout.png หลังกดปุ่ม - เริ่มนับเวลา")
                        elapsed = time.time() - gachaout_found_time
                        if elapsed >= 3:
                            if keep_low_if_any("gachaout.png หลังกดปุ่ม"):
                                return True
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] gachaout.png ค้างครบ 3 วินาที - clear app")
                            device.clear_and_restart()
                            sleep(6)
                            return True
                    else:
                        if gachaout_found_time is not None:
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] gachaout.png หายไป - รีเซ็ต")
                            gachaout_found_time = None
                    sleep(0.8)
                except Exception as e:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Error check gachaout: {e}")
                    sleep(0.8)
            return False
        
        def priority_check_gachaout(action_name, timeout=8):
            nonlocal stopgacha4_clicked
            if all_in_mode or not stopgacha4_clicked: return False
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] 🔎 [PRIORITY CHECK] ก่อน {action_name} - เช็คลอยๆ {timeout} วิ...")
            check_start = time.time()
            check_count = 0
            while time.time() - check_start < timeout:
                try:
                    remaining = timeout - (time.time() - check_start)
                    check_count += 1
                    device.capture_screen()
                    img = device._screen_color
                    gachaout_pos = find_cond('img/gachaout.png') or find_cond('img/gachaout1.png')
                    if gachaout_pos:
                        if keep_low_if_any(f"gachaout.png ก่อน {action_name}"):
                            return True
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ❌ พบ gachaout.png ก่อน {action_name} - จบ swap_shop ทันที! (ไม่ใช้เพชร)")
                        ui_stats.update_hero("สุ่มไม่ได้")
                        device.clear_and_restart()
                        sleep(6)
                        return True
                except Exception as e:
                    pass
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ✅ [PRIORITY CHECK] ผ่าน - ไม่พบ gachaout.png ({timeout} วิ)")
            return False
        
        def safe_tap(x, y, image_name, delay_before=0, delay_after=0, check_gachaout_time=0.3):
            if delay_before > 0:
                sleep(delay_before)
            
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ⚡ กดปุ่ม: {image_name}")
            device.tap(x, y)
            
            if delay_after > 0:
                sleep(delay_after)
            
            if not all_in_mode and check_gachaout_time > 0:
                check_start = time.time()
                while time.time() - check_start < check_gachaout_time:
                    try:
                        device.capture_screen()
                        img = device._screen_color
                        gachaout_pos = find_cond('img/gachaout.png') or find_cond('img/gachaout1.png')
                        if gachaout_pos:
                            if keep_low_if_any(f"gachaout.png หลังกด {image_name}"):
                                return "gachaout_found"
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ❌ [SAFE TAP] พบ gachaout.png หลังกด {image_name}! จบ swap_shop ทันที!")
                            ui_stats.update_hero("สุ่มไม่ได้")
                            device.clear_and_restart()
                            sleep(6)
                            return "gachaout_found"
                        sleep(0.1)
                    except Exception as e:
                        sleep(0.1)

            return "ok"
        
        def check_and_count_swapgacha1(by_press=False):
            """นับรอบสุ่ม (max-gacha): นับ 1 ครั้งต่อการกดยืนยันสุ่ม (stopgacha6 = OK ของ "Play the gacha N times?")
            เดิมนับจากการเห็นรูป swapgacha1.png - รูปไม่ตรงจอแล้ว = นับไม่ขึ้น สุ่มไม่หยุด
            และรอ 3+3 วิทุกครั้งที่กดปุ่มใดๆ (ช้า) ; เรียกแบบไม่ใช่ by_press = ไม่นับ (กันนับซ้ำ)"""
            nonlocal gacha_count
            if max_gacha <= 0 or not by_press:
                return False
            gacha_count += 1
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] สุ่มรอบที่ {gacha_count}/{max_gacha}")
            if gacha_count >= max_gacha:
                return "complete_gacha"
            return False
        
        def check_gacha1(adb_img):
            try:
                gacha1_pos = find_btn2('img/gacha1.png')
                if gacha1_pos:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] กด gacha1")
                    device.tap(gacha1_pos[0][0], gacha1_pos[0][1])
                    sleep(1.5)
                    if check_gachaout_after_click(): return "random-Fail"
                    return True
                return False
            except Exception as e:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Error gacha1: {e}")
                return False
        
        def check_fixbuggacha(adb_img):
            try:
                fixbuggacha_pos = find_btn2('img/fixbuggacha.png')
                if fixbuggacha_pos:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] กด fixbuggacha")
                    device.tap(fixbuggacha_pos[0][0], fixbuggacha_pos[0][1])
                    sleep(1.5)
                    if check_gachaout_after_click(): return "random-Fail"
                    return True
                return False
            except Exception as e:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Error fixbuggacha: {e}")
                return False
        
        def check_hero_images(adb_img):
            # ห้ามจดฮีโร่เด็ดขาดถ้ายังไม่ได้เลือกตู้สุ่ม หรือกำลังอยู่หน้าเลือกตู้ (กันจับหน้าตัวละครบนแบนเนอร์ตู้มั่ว)
            if adb_img is None or not channel_selected or _is_gacha_banner_screen(adb_img):
                return None
            # ค้นหาจาก img/ranger-gacha/ แบบ 1:1 strict (threshold 0.93) + ต้องอยู่บนแท่นโชว์ตัวละครจริงเท่านั้น
            for idx in range(1, 9):
                key = f"gachahero{idx}"
                if not _is_hero_enabled(key):
                    continue
                for ext in (".png", ".jpg", ".bmp"):
                    fname = f"{key}{ext}"
                    fpath = f"img/ranger-gacha/{fname}"
                    if not os.path.exists(fpath):
                        continue
                    hero_pos = ImgSearchADB(adb_img, fpath, threshold=0.93)
                    hit_pt = _hero_in_reveal_roi(hero_pos)
                    if hit_pt:
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] พบ {fname} (ranger-gacha, strict 1:1 ที่ {hit_pt})")
                        return fname
            # Fallback: ค้นหาจาก img/ranger/ (heroo1-8.png)
            for idx in range(1, 9):
                fname = f"heroo{idx}.png"
                if not _is_hero_enabled(fname):
                    continue
                fpath = f"img/ranger/{fname}"
                if not os.path.exists(fpath):
                    continue
                hero_pos = ImgSearchADB(adb_img, fpath, threshold=0.93)
                hit_pt = _hero_in_reveal_roi(hero_pos)
                if hit_pt:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] พบ {fname} (ranger, strict 1:1 ที่ {hit_pt})")
                    return fname
            return None

        def handle_slot_hero_found(found_hero):
            nonlocal slot_round, stopgacha4_streak, gacha3_start_time, last_click_position
            hero_key = os.path.splitext(found_hero)[0].replace("heroo", "gachahero")
            display_name = _hero_display_name(found_hero)
            slot_found_names.append(display_name)

            if _is_swap_slot_on() and slot_round < slot_max_rounds and hero_key in ("gachahero1", "gachahero2", "gachahero5", "gachahero6"):
                target_slot = "img/gachaslotnew2.png" if hero_key in ("gachahero1", "gachahero2") else "img/gachaslotnew3.png"
                slot_round += 1
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] รอบ {slot_round}/{slot_max_rounds}: เจอ {hero_key} ({display_name}) -> จดชื่อไว้แล้วสลับไป {os.path.basename(target_slot)}")

                # 1) หา fixokk / fixokk1 / fixok ภายใน 10 วินาที แล้วกดทันที (ไม่แวะ backgachanew1/2)
                def _find_slot_btn(candidates, thr=0.75):
                    for _p in candidates:
                        if os.path.exists(_p):
                            _pts = ImgSearchADB(device._screen_color, _p, threshold=thr)
                            if _pts:
                                return _pts[0], os.path.basename(_p)
                    return None, None

                _ok_cands = ("img/fixokk.png", "img/fixokk1.png", "img/fixokk1.bmp", "img/fixok.png")

                t_ok = time.time()
                _clicked_ok = False
                while time.time() - t_ok < 10:
                    device.capture_screen()
                    _ok_pos, _ok_nm = _find_slot_btn(_ok_cands, thr=0.78)
                    if _ok_pos:
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] กด {_ok_nm} ที่ {_ok_pos}")
                        device._adb_tap(_ok_pos[0], _ok_pos[1])
                        _clicked_ok = True
                        sleep(1.3)
                        # เช็คซ้ำเผื่อจังหวะอนิเมชันยังปิดหน้าโชว์ตัวไม่สำเร็จ (หรือสุ่ม 6+1 มี OK อีกรอบ)
                        for _re_ok in range(3):
                            device.capture_screen()
                            _ok2, _nm2 = _find_slot_btn(_ok_cands, thr=0.80)
                            if not _ok2:
                                break
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] กด {_nm2} ซ้ำที่ {_ok2}")
                            device._adb_tap(_ok2[0], _ok2[1])
                            sleep(1.2)
                        break
                    sleep(0.4)
                if not _clicked_ok:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] ไม่พบ fixokk ภายใน 10s -> ไปเลื่อนหา {os.path.basename(target_slot)} ต่อเลย")

                # 2) เลื่อนหาตู้ gachaslotnew2 / gachaslotnew3 (ใช้ _adb_swipe แปลงพิกัดจริง + multi-scale match):
                #    เช็คหน้าปัจจุบัน -> ปัดขึ้น 7 รอบ (790,420 -> 790,180 เลื่อนรายการลงไปหาตู้ล่าง) -> ปัดลง 7 รอบ (790,180 -> 790,420 เลื่อนกลับขึ้นบนสุด)
                slot_pos = None
                _last_slot_score = 0.0

                def _find_target_slot_now():
                    nonlocal _last_slot_score
                    device.capture_screen()
                    if device._screen_color is None:
                        return None
                    # เคลียร์ป๊อปอัพเพชร/ตู้ใหม่ถ้าบังหน้าตู้
                    if (ImgSearchADB(device._screen_color, 'img/fixnewgacha.png', threshold=0.8)
                            or ImgSearchADB(device._screen_color, 'img/fixgems.png', threshold=0.8)):
                        _fg = ImgSearchADB(device._screen_color, 'img/fixgems1.png', threshold=0.8)
                        _fx, _fy = (_fg[0][0], _fg[0][1]) if _fg else (476, 394)
                        device._adb_tap(_fx, _fy)
                        sleep(0.9)
                        device.capture_screen()
                    _pts, _sc_val, _sc_fac = ImgSearchMultiScale(device._screen_color, target_slot, threshold=0.75)
                    _last_slot_score = _sc_val
                    if _pts:
                        print(f"[{device.device_id}] [SWAP-SLOT] พบ {os.path.basename(target_slot)} ที่ {_pts[0]} (score {_sc_val:.2f}, x{_sc_fac:.2f})")
                        return _pts[0]
                    return None

                slot_pos = _find_target_slot_now()
                if not slot_pos:
                    for _up_i in range(1, 8):
                        print(f"[{device.device_id}] [SWAP-SLOT] หา {os.path.basename(target_slot)} (best {_last_slot_score:.2f}) - เลื่อนขึ้นรอบ {_up_i}/7")
                        device._adb_swipe(790, 420, 790, 180, 650)
                        sleep(0.8)
                        slot_pos = _find_target_slot_now()
                        if slot_pos:
                            break
                if not slot_pos:
                    for _dn_i in range(1, 8):
                        print(f"[{device.device_id}] [SWAP-SLOT] หา {os.path.basename(target_slot)} (best {_last_slot_score:.2f}) - เลื่อนลงรอบ {_dn_i}/7")
                        device._adb_swipe(790, 180, 790, 420, 650)
                        sleep(0.8)
                        slot_pos = _find_target_slot_now()
                        if slot_pos:
                            break

                if slot_pos:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] กดเข้า {os.path.basename(target_slot)} ที่ {slot_pos}")
                    device._adb_tap(slot_pos[0], slot_pos[1])
                    sleep(1.5)
                    stopgacha4_streak = 0
                    gacha3_start_time = None
                    last_click_position = None
                    return "continue"

                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] ไม่พบ {os.path.basename(target_slot)} -> จบและบันทึก backup-id")

            prefix = build_prefix()
            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP-SLOT] จบงาน ({slot_round}/{slot_max_rounds}) บันทึกเข้า backup-id: {prefix}")
            if device.backup_game_data(prefix):
                device._swap_shop_backed_up = True
            ui_label = _normalize_hero_label(prefix or display_name) or display_name
            ui_stats.update_hero(ui_label)
            device.clear_and_restart()
            sleep(2)
            return "backup_complete"

        def get_image_hash(adb_img):
            return hashlib.md5(adb_img.tobytes()).hexdigest()

        def get_channel_position():
            try:
                if swap_shopevent_enabled:
                    ev_slot = 'img/gachaslot-event.png'
                    if not os.path.exists(ev_slot) and os.path.exists('img/gachaslot-event.bmp'):
                        ev_slot = 'img/gachaslot-event.bmp'
                    return search_gachaslot_image(device, ev_slot, until_found=True)
                channels_img_enabled = config.get('channels_img', 0)
                if channels_img_enabled == 1:
                    return search_gachaslot_image(device, ['img/gachaslot.png', 'img/gachaslotv2.png'], until_found=True)
                else:
                    selected_channel = config.get('channel', 'ch2')
                    if 'channels' not in config or selected_channel not in config['channels']: return None
                    channel_pos = config['channels'][selected_channel]
                    if not isinstance(channel_pos, list) or len(channel_pos) != 2: return None
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ช่อง: {selected_channel}")
                    if selected_channel in ['ch4', 'ch5']:
                        for _ in range(2):
                            device.swipe(852, 316, 855, 116, 2000)
                            sleep(0.2)
                    return channel_pos
            except Exception as e:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Error config: {e}")
                return None

        _ev_dl = time.time() + 3.0
        while time.time() < _ev_dl:
            device.capture_screen()
            adb_img = device._screen_color
            event_pos = find_btn2('img/event.png')
            if event_pos:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] กด event")
                device.tap(event_pos[0][0], event_pos[0][1])
                last_click_position = event_pos[0]
                sleep(2)
                if check_gachaout_after_click(): return "random-Fail"
                sleep(1)
                break
            if find_btn2('img/gacha.png'):
                break
            sleep(0.4)
        
        _no_img = 0
        swap_shop_deadline = time.time() + float(config.get("swap_shop_timeout_sec", 900) or 900)
        while running:
            try:
                if getattr(device, "_need_restart", False) or device._app_is_gone():
                    device._need_restart = False
                    kept = keep_low_if_any("เกมเด้งออกระหว่าง swap_shop")
                    if kept:
                        return kept
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [{device.device_id}] ⚠️ เกมเด้งออก/ถูกปิดระหว่าง swap_shop -> รีสตาร์ทใหม่")
                    device._need_restart = True
                    return "restart"
                if time.time() > swap_shop_deadline:
                    kept = keep_low_if_any("swap_shop หมดเวลา 900s")
                    if kept:
                        return kept
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [{device.device_id}] ⚠️ swap_shop ค้างเกินกำหนด -> รีสตาร์ทใหม่")
                    device._need_restart = True
                    return "restart"
                device.capture_screen()
                adb_img = device._screen_color
                if adb_img is None:
                    # แคปจอไม่ได้ (adb timeout/จอค้าง) - เดิมพังเป็น error tobytes วนไม่จบ จอค้างอยู่ในลูปนี้ตลอด
                    _no_img += 1
                    if _no_img == 15:
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP] แคปจอไม่ได้ 15 รอบ - รีสตาร์ทจอ MuMu")
                        try:
                            device._restart_hung_instance()
                        except Exception as _e:
                            print(f"[SWAP] รีสตาร์ทจอไม่สำเร็จ: {_e}")
                    if _no_img >= 45:
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [SWAP] แคปจอไม่ได้ต่อเนื่อง - ออกจาก swap_shop")
                        return "random-Fail"
                    sleep(1)
                    continue
                _no_img = 0
                current_time = time.time()
                loop_beat += 1
                if not stopgacha4_prev:
                    stopgacha4_streak = 0             # รอบก่อนเป็นจออื่น -> ไม่ใช่ซ้ำติดกัน นับใหม่
                stopgacha4_prev = False
                if loop_beat % 30 == 0:
                    hb = color_score('img/gacha.png')
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [HB] ลูป swap_shop รอบ {loop_beat} | เข้าห้องสุ่มแล้ว: {found_initial_swap_shop} | seq {first_sequence_position}/{second_sequence_position} | match gacha(สี) {hb:.2f}")

                # Hero_low: หาตัวรองทุกรอบเฉพาะหลังเข้าตู้สุ่มแล้วเท่านั้น (กันจับรูปบนหน้าเลือกตู้)
                if hero_low_entries and channel_selected:
                    new_lows = find_hero_low_images(device, adb_img, found_low_names)
                    if new_lows:
                        found_low_names.extend(new_lows)
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] "
                              f"ตัวรองสะสม: {''.join(found_low_names)}")

                        if not hero_low_continue:
                            # enabled = 0 -> เจอแล้วจบเลย ไม่สุ่มต่อ
                            # เช็คตัวหลักบนเฟรมเดียวกันก่อน เผื่อโผล่มาพร้อมกัน
                            # จะได้ไม่ทิ้งตัวหลักไปเพราะรีบจบ
                            main_hero = check_hero_images(adb_img)
                            main_name = _hero_display_name(main_hero) if main_hero else None
                            prefix = build_prefix(main_name)
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] "
                                  f"เจอตัวรอง -> จบเลย (Hero_low enabled=0) ส่งไฟล์ {prefix}")
                            if device.backup_game_data(prefix):
                                device._swap_shop_backed_up = True
                            _lbl = _normalize_hero_label(prefix or main_name) or (prefix or main_name)
                            ui_stats.update_hero(_lbl)
                            device.clear_and_restart()
                            sleep(2)
                            return "backup_complete"

                # ⭐ เช็ค fixrandom1 ลอยๆ ตลอดทั้งกระบวนการ - เจอเมื่อไหร่กด fixrandom2 ทันที
                if find_btn2('img/fixrandom1.bmp'):
                    fixrandom2_pos = find_btn2('img/fixrandom2.bmp')
                    if fixrandom2_pos:
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] 🎲 พบ fixrandom1 - กด fixrandom2")
                        device.tap(fixrandom2_pos[0][0], fixrandom2_pos[0][1])
                        sleep(1)
                        continue

                critical_error = check_critical_errors(device, adb_img, "process_swap_shop")
                if critical_error: return critical_error

                # Check for kaibyswap_shop.png
                kaibyswap_pos = find_cond('img/kaibyswap_shop.png')
                if kaibyswap_pos:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ⚠️ พบ kaibyswap_shop.png - ส่งไปห้องไก่บี้")
                    device.clear_and_restart()
                    sleep(6)
                    return "kaiby"

                # Check for clear-ruby -> clear app + ส่งไป random-fail + เริ่มไฟล์ใหม่
                clearruby_pos = find_cond('img/clear-ruby.bmp')
                if clearruby_pos:
                    kept = keep_low_if_any("พบ clear-ruby")
                    if kept: return kept
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ❌ พบ clear-ruby - clear app + ส่งไป random-fail")
                    ui_stats.update_hero("สุ่มไม่ได้")
                    device.clear_and_restart()
                    sleep(6)
                    return "random-Fail"

                if not all_in_mode:
                    gachaout_priority_pos = find_cond('img/gachaout.png') or find_cond('img/gachaout1.png')
                    if gachaout_priority_pos:
                        kept = keep_low_if_any("พบ gachaout.png")
                        if kept: return kept
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ❌ พบ gachaout.png - จบ swap_shop")
                        ui_stats.update_hero("สุ่มไม่ได้")
                        device.clear_and_restart()
                        sleep(6)
                        return "random-Fail"
                else:
                    # all-in: สุ่มด้วยเพชรไปเรื่อยๆ - หยุดเฉพาะเมื่อเจอ gachaout1 (ทับทิมหมดจริง) เท่านั้น
                    gachaout1_pos = find_cond('img/gachaout1.png')
                    if gachaout1_pos:
                        kept = keep_low_if_any("[ALL-IN] พบ gachaout1.png (ทับทิมหมด)")
                        if kept: return kept
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ❌ [ALL-IN] พบ gachaout1.png (ทับทิมหมด) - จบ swap_shop")
                        ui_stats.update_hero("สุ่มไม่ได้")
                        device.backup_failed_game_data()
                        device.clear_and_restart()
                        sleep(6)
                        return "random-Fail"
                
                # CONTINUOUS CHECK removed to let outer loop handle gachaout natively (0 delay)

                if network_monitor.check_network(device, adb_img): continue
                fixunkown_pos = find_cond('img/fixunkown.png')
                if fixunkown_pos:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] พบ fixunkown - กด (477,349)")
                    device.tap(477, 349)
                    sleep(1.5)
                    if check_gachaout_after_click(): return "random-Fail"
                    continue
                check_result = check_fixbuggacha(adb_img)
                if check_result == "restart": return "restart"
                elif check_result:
                    last_click_position = None
                    continue
                stopgacha7_pos = find_cond('img/stopgacha7.png')
                if stopgacha7_pos:
                    found_hero = check_hero_images(adb_img)
                    if not found_hero and all_in_mode:
                        # all-in: stopgacha7 = จอ "จ่าย 50 ทับทิม" (เหมือน gachaout) - ไม่ใช่จอจบ
                        # กด OK (stopgacha6) เพื่อจ่ายเพชรแล้วสุ่มต่อ แทนการ clear app
                        ok_pos = find_btn2('img/stopgacha6.png')
                        if ok_pos:
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] 💎 [ALL-IN] พบจอจ่ายทับทิม (stopgacha7) - กด OK สุ่มต่อด้วยเพชร")
                            safe_tap(ok_pos[0][0], ok_pos[0][1], "stopgacha6 (confirm spend - all-in)", 0, 0, 0)
                        continue
                    if not found_hero:
                        kept = keep_low_if_any("พบ stopgacha7 (จบการสุ่ม)")
                        if kept: return kept
                        device.backup_failed_game_data()
                        ui_stats.update_hero("สุ่มไม่ได้")
                        device.clear_and_restart()
                        sleep(2)
                        return "random-Fail"
                    else:
                        slot_res = handle_slot_hero_found(found_hero)
                        if slot_res == "continue":
                            continue
                        return slot_res
                gacha3_pos = find_cond('img/gacha3.png')
                if gacha3_pos:
                    stopgacha4_streak = 0
                    if gacha3_start_time is None: gacha3_start_time = current_time
                    else:
                        if current_time - gacha3_start_time >= 0.1:
                            stopgachaok_pos = find_cond('img/stopgachaok.png')
                            if stopgachaok_pos:
                                device.tap(480, 353)
                                if not all_in_mode:
                                    gachaout_check_start = time.time()
                                    found_gachaout = False
                                    while time.time() - gachaout_check_start < 5:
                                        try:
                                            device.capture_screen()
                                            if find_cond('img/gachaout.png'):
                                                found_gachaout = True
                                                break
                                            sleep(0.5)
                                        except RestartTimeoutError: raise
                                        except Exception: sleep(0.5)
                                    if found_gachaout:
                                        kept = keep_low_if_any("พบ gachaout หลัง stopgachaok")
                                        if kept: return kept
                                        device.clear_and_restart()
                                        sleep(6)
                                        return "random-Fail"
                            gacha3_start_time = None
                            continue
                else: gacha3_start_time = None
                if current_time - last_gacha1_check >= gacha1_check_interval:
                    check_result = check_gacha1(adb_img)
                    if check_result == "restart": return "restart"
                    last_gacha1_check = current_time
                found_hero = check_hero_images(adb_img)
                if found_hero:
                    slot_res = handle_slot_hero_found(found_hero)
                    if slot_res == "continue":
                        continue
                    return slot_res
                stopgachaok_pos = find_cond('img/stopgachaok.png')
                if stopgachaok_pos:
                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] พบ stopgachaok - กด (480,353)")
                    device.tap(480, 353)
                    sleep(2)
                    if check_gachaout_after_click(timeout=5): return "random-Fail"
                    continue
                stopgacha4_pos = find_btn2('img/stopgacha4.png') if channel_selected else None
                if stopgacha4_pos:
                    stopgacha4_prev = True
                    stopgacha4_streak += 1
                    if stopgacha4_streak > int(config.get("stopgacha4_max", 15)):
                        # กด stopgacha4 แล้วไม่ไปต่อเกิน 15 รอบ -> กด cancel แล้วเริ่มรอบสุ่มใหม่ (gacha3)
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] เจอ stopgacha4 ซ้ำติดกัน {stopgacha4_streak - 1} รอบ (จอไม่ไปไหน) - กด cancel แล้วเริ่ม gacha3 ใหม่")
                        stopgacha4_streak = 0
                        stopgacha4_prev = False
                        cancel_pos = find_btn2('img/cancel.png')
                        if cancel_pos:
                            device.tap(cancel_pos[0][0], cancel_pos[0][1])
                        else:
                            device.adb_run([device.adb_cmd, "-s", device.device_id, "shell", "input", "keyevent", "4"])
                        sleep(1.5)
                        first_sequence_position = 0
                        second_sequence_position = 0
                        gacha3_start_time = None
                        current_image_start_time = time.time()
                        continue
                    # เว้นระยะให้เอฟเฟกต์เปิดตัวฮีโร่หายก่อนเช็ค gachahero ซ้ำ (กันกด ONCE MORE ทับตัวที่เพิ่งออก)
                    if stopgacha4_streak == 1:
                        _hero_delay = float(config.get("gacha_hero_check_delay", 1.2) or 1.2)
                        if _hero_delay > 0:
                            _real_sleep(_hero_delay)
                        device.capture_screen()
                        adb_img = device._screen_color
                        if adb_img is not None:
                            if hero_low_entries:
                                new_lows = find_hero_low_images(device, adb_img, found_low_names)
                                if new_lows:
                                    found_low_names.extend(new_lows)
                                    print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ตัวรองสะสม (ก่อนกด ONCE MORE): {''.join(found_low_names)}")
                                    if not hero_low_continue:
                                        main_hero = check_hero_images(adb_img)
                                        main_name = _hero_display_name(main_hero) if main_hero else None
                                        prefix = build_prefix(main_name)
                                        if device.backup_game_data(prefix):
                                            device._swap_shop_backed_up = True
                                        ui_stats.update_hero(prefix or main_name)
                                        device.clear_and_restart()
                                        sleep(2)
                                        return "backup_complete"
                            found_hero = check_hero_images(adb_img)
                            if found_hero:
                                slot_res = handle_slot_hero_found(found_hero)
                                if slot_res == "continue":
                                    continue
                                return slot_res
                    stopgacha4_clicked = True
                    stopgacha4_last_position = stopgacha4_pos[0]
                    stopgacha4_last_seen = current_time
                    if safe_tap(stopgacha4_pos[0][0], stopgacha4_pos[0][1], "stopgacha4 (1)", 0, 0, 0) == "gachaout_found": return "random-Fail"
                    if safe_tap(stopgacha4_pos[0][0], stopgacha4_pos[0][1], "stopgacha4 (2)", 0, 0, 0.3) == "gachaout_found": return "random-Fail"
                    if check_and_count_swapgacha1() == "complete_gacha":
                        kept = keep_low_if_any("ครบจำนวนรอบ (stopgacha4)")
                        if kept: return kept
                        device.clear_and_restart()
                        sleep(2)
                        return "random-Fail"
                    continue
                gachafix_pos = find_btn2('img/gachafix.png') if channel_selected else None
                if gachafix_pos:
                    if priority_check_gachaout("stopgacha6", 0.1): return "random-Fail"
                    stopgacha6_pos = find_btn2('img/stopgacha6.png')
                    if stopgacha6_pos:
                        last_click_position = stopgacha6_pos[0]
                        # ครบ max-gacha แล้ว -> หยุดก่อนกดยืนยันรอบถัดไป (ผลรอบสุดท้ายถูกเช็คฮีโร่ไปแล้วในลูป) ไม่เสียเพชรเพิ่ม
                        if max_gacha > 0 and gacha_count >= max_gacha:
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] สุ่มครบ {gacha_count}/{max_gacha} รอบแล้ว ไม่เจอฮีโร่ - จบ swap_shop")
                            kept = keep_low_if_any("สุ่มครบ max-gacha")
                            if kept: return kept
                            ui_stats.update_hero("สุ่มไม่ได้")
                            device.backup_failed_game_data()
                            device.clear_and_restart()
                            sleep(2)
                            return "random-Fail"
                        if safe_tap(stopgacha6_pos[0][0], stopgacha6_pos[0][1], "stopgacha6 (1)", 0, 0, 0) == "gachaout_found": return "random-Fail"
                        if safe_tap(stopgacha6_pos[0][0], stopgacha6_pos[0][1], "stopgacha6 (2)", 0, 0, 0.3) == "gachaout_found": return "random-Fail"
                        check_and_count_swapgacha1(by_press=True)   # นับรอบ - หยุดตอนจะกดรอบถัดไป (ข้างบน)
                        stopgacha4_streak = 0                        # ไปต่อได้แล้ว
                current_hash = get_image_hash(adb_img)
                if current_hash == last_image_hash:
                    if current_time - last_image_time >= 1800:
                        if last_click_position:
                            device.tap(last_click_position[0], last_click_position[1])
                            if check_gachaout_after_click(): return "random-Fail"
                        last_image_time = current_time
                else:
                    last_image_hash = current_hash
                    last_image_time = current_time
                all_in_spent_ruby = False
                for stop_img in ['stopgacha5.png', 'stopgacha7.png', 'stopgacha8.png']:
                    if find_cond(f'img/{stop_img}'):
                        found_hero = check_hero_images(adb_img)
                        # all-in: จอทับทิม (stopgacha5/7/8) ไม่ใช่จอจบ - กด OK สุ่มต่อด้วยเพชร (ไม่ clear app)
                        # การหยุดจะถูกจัดการโดย gachaout1 (ทับทิมหมดจริง) ที่ priority check ด้านบนเท่านั้น
                        if not found_hero and all_in_mode:
                            ok_pos = find_btn2('img/stopgacha6.png')
                            if ok_pos:
                                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] 💎 [ALL-IN] พบจอจ่ายทับทิม ({stop_img}) - กด OK สุ่มต่อด้วยเพชร")
                                safe_tap(ok_pos[0][0], ok_pos[0][1], "stopgacha6 (confirm spend - all-in)", 0, 0, 0)
                            all_in_spent_ruby = True
                            break
                        if not found_hero:
                            kept = keep_low_if_any(f"พบ {stop_img} (จบการสุ่ม)")
                            if kept: return kept
                            device.backup_failed_game_data()
                            ui_stats.update_hero("สุ่มไม่ได้")
                            device.clear_and_restart()
                            sleep(2)
                            return "random-Fail"
                        else:
                            slot_res = handle_slot_hero_found(found_hero)
                            if slot_res == "continue":
                                all_in_spent_ruby = True
                                break
                            return slot_res
                if all_in_spent_ruby:
                    continue
                if not found_initial_swap_shop:
                    swap_shop_pos = find_btn2('img/gacha.png')
                    if not swap_shop_pos:
                        entry_miss_count += 1
                        if entry_miss_count % 20 == 0:
                            score = color_score('img/gacha.png')
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] ยังหา gacha.png เข้าห้องสุ่มไม่เจอ ({entry_miss_count} รอบ, match สี {score:.2f})")
                    if swap_shop_pos:
                        device.tap(swap_shop_pos[0][0], swap_shop_pos[0][1])
                        last_click_position = swap_shop_pos[0]
                        found_initial_swap_shop = True
                        sleep(2)
                        if check_gachaout_after_click(): return "random-Fail"
                        start_time = time.time()
                        found_waitgacha = False
                        while True:
                            try:
                                if getattr(device, "_need_restart", False) or device._app_is_gone():
                                    device._need_restart = True
                                    return "restart"
                                device.capture_screen()
                                # เช็คป๊อปอัพ fixgems / fixnewgacha ทันทีหลังกด gacha.png (ใช้ threshold 0.80 เหมือน shopgacha)
                                _bn = find_btn2('img/fixnewgacha.png') or find_btn2('img/fixgems.png')
                                if _bn:
                                    for _try in range(5):
                                        _ok = find_btn2('img/fixgems1.png')
                                        if _ok and len(_ok) > 0:
                                            _tx, _ty = _ok[0][0], _ok[0][1]
                                            print(f"[{device.device_id}] fixnewgacha/fixgems - กด fixgems1 ที่ ({_tx},{_ty}) [try {_try+1}/5]")
                                        else:
                                            _tx, _ty = 476, 394
                                            print(f"[{device.device_id}] fixnewgacha/fixgems - fallback tap ({_tx},{_ty}) [try {_try+1}/5]")
                                        device.tap(_tx, _ty)
                                        sleep(1)
                                        device.capture_screen()
                                        if not (find_btn2('img/fixnewgacha.png') or find_btn2('img/fixgems.png')):
                                            print(f"[{device.device_id}] fixnewgacha/fixgems - หายแล้วหลังกด {_try+1} ครั้ง")
                                            break
                                    sleep(0.8)
                                    checked_waitgacha = True
                                    if check_gachaout_after_click(): return "random-Fail"
                                    break
                                if not found_waitgacha:
                                    if find_btn2('img/waitgacha.png'):
                                        found_waitgacha = True
                                        start_time = time.time()
                                    elif time.time() - start_time > 60:
                                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] รอ waitgacha เกิน 60 วิ - ไปต่อขั้นเลือกช่อง")
                                        checked_waitgacha = True
                                        break
                                else:
                                    if time.time() - start_time > 10:
                                        checked_waitgacha = True
                                        break
                                sleep(0.5)
                            except RestartTimeoutError: raise
                            except Exception: continue
                        channel_pos = get_channel_position()
                        if channel_pos and len(channel_pos) == 2:
                            device.tap(channel_pos[0], channel_pos[1])
                            channel_selected = True
                            sleep(1.0)
                            if check_gachaout_after_click(): return "random-Fail"
                            if swap_shopevent_enabled:
                                _real_sleep(0.8)
                                return "swap_shopevent"
                        elif swap_shopevent_enabled:
                            return "stopped"
                        else:
                            print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [LOCK] ยังไม่ได้เลือก gachaslot -> ห้ามกดสุ่ม วนหาใหม่")
                            found_initial_swap_shop = False
                        continue
                # HARD LOCK: ถ้ายังไม่ได้กดเลือก gachaslot ห้ามกดปุ่มสุ่ม (stopgacha*) โดยเด็ดขาด!
                if not channel_selected:
                    if find_btn2('img/stopgacha.png') or find_btn2('img/waitgacha.png'):
                        print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] [LOCK] อยู่ในหน้า Gacha แต่ยังไม่กด gachaslot -> บังคับหา gachaslot ก่อน (ห้ามสุ่มตู้มั่ว)")
                        channel_pos = get_channel_position()
                        if channel_pos and len(channel_pos) == 2:
                            device.tap(channel_pos[0], channel_pos[1])
                            found_initial_swap_shop = True
                            checked_waitgacha = True
                            channel_selected = True
                            sleep(1.0)
                            if check_gachaout_after_click(): return "random-Fail"
                    sleep(0.5)
                    continue
                if not checked_waitgacha:
                    if find_btn2('img/waitgacha.png'):
                        checked_waitgacha = True
                        sleep(1.5)
                        continue
                if first_sequence_position < 3:
                    purchase_sequence = ['stopgacha.png', 'stopgacha1.png', 'stopgacha2.png']
                    current_img = purchase_sequence[first_sequence_position]
                    pos = find_btn2(f'img/{current_img}')
                    if pos:
                        last_click_position = pos[0]
                        first_sequence_position += 1
                        if safe_tap(pos[0][0], pos[0][1], f"{current_img}", 0, 0, 0.3) == "gachaout_found": return "random-Fail"
                        if check_and_count_swapgacha1() == "complete_gacha":
                            kept = keep_low_if_any("ครบจำนวนรอบ (first_sequence)")
                            if kept: return kept
                            ui_stats.update_hero("สุ่มไม่ได้")
                            device.clear_and_restart()
                            sleep(2)
                            return "random-Fail"
                        if current_img == 'stopgacha2.png': first_sequence_position = 3
                        continue
                if first_sequence_position >= 3:
                    second_sequence = ['stopgacha4.png', 'stopgacha6.png', 'stopgacha2.png']
                    current_img = second_sequence[second_sequence_position]
                    if current_time - current_image_start_time >= sequence_timeout:
                        second_sequence_position = (second_sequence_position + 1) % len(second_sequence)
                        current_image_start_time = current_time
                        continue
                    pos = find_btn2(f'img/{current_img}')
                    if pos:
                        if current_img == 'stopgacha4.png':
                            _hero_delay = float(config.get("gacha_hero_check_delay", 1.2) or 1.2)
                            if _hero_delay > 0:
                                _real_sleep(_hero_delay)
                            device.capture_screen()
                            adb_img = device._screen_color
                            if adb_img is not None:
                                if hero_low_entries:
                                    new_lows = find_hero_low_images(device, adb_img, found_low_names)
                                    if new_lows:
                                        found_low_names.extend(new_lows)
                                        if not hero_low_continue:
                                            main_hero = check_hero_images(adb_img)
                                            main_name = _hero_display_name(main_hero) if main_hero else None
                                            prefix = build_prefix(main_name)
                                            if device.backup_game_data(prefix):
                                                device._swap_shop_backed_up = True
                                            ui_stats.update_hero(prefix or main_name)
                                            device.clear_and_restart()
                                            sleep(2)
                                            return "backup_complete"
                                found_hero = check_hero_images(adb_img)
                                if found_hero:
                                    slot_res = handle_slot_hero_found(found_hero)
                                    if slot_res == "continue":
                                        continue
                                    return slot_res
                        last_click_position = pos[0]
                        second_sequence_position = (second_sequence_position + 1) % len(second_sequence)
                        current_image_start_time = current_time
                        if safe_tap(pos[0][0], pos[0][1], f"{current_img}", 0, 0, 0.3) == "gachaout_found": return "random-Fail"
                        if check_and_count_swapgacha1() == "complete_gacha":
                            kept = keep_low_if_any("ครบจำนวนรอบ (second_sequence)")
                            if kept: return kept
                            device.clear_and_restart()
                            sleep(2)
                            return "random-Fail"
                if time.time() % 300 < 1: gc.collect()
            except Exception as e:
                print(f"[{datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}] Error: {e}")
                sleep(2)
        kept = keep_low_if_any("จบ swap_shop")
        if kept: return kept
        return "complete"


    def _is_app_installed(self, tries=3):
        """เช็คว่าเครื่องนี้มีแอปติดตั้งอยู่จริงไหม (retry เผื่อ VM เพิ่งบูต pm ตอบว่าง)

        คืน True = มีแอป / False = pm ตอบมาแล้วว่า "ไม่มี" / None = เช็คไม่ได้เลย (adb ค้าง/timeout)
        เดิม timeout ถูกนับเป็น "ไม่มีแอป" -> ตอนเปิด 17 เครื่องพร้อมกัน adb ตอบไม่ทัน
        บอทเลยตัดสินว่าไม่มีแอปแล้วหยุดตัวเองถาวรทั้งแถวภายใน 40 วิ (ERROR แดงยกจอ)
        """
        answered = False
        for attempt in range(tries):
            try:
                pm_res = self.adb_run([
                    self.adb_cmd, "-s", self.device_id, "shell",
                    "pm", "path", "com.linecorp.LGRGS"
                ], timeout=12)
                out = (pm_res.stdout or b"").decode("utf-8", "ignore")
                err = (pm_res.stderr or b"").decode("utf-8", "ignore").lower()
                if "package:" in out or "com.linecorp.lgrgs" in out.lower():
                    return True
                if pm_res.returncode == 0 and not err:
                    answered = True      # pm ตอบจริง แต่ไม่มีแพ็กเกจนี้
                elif ":" in str(self.device_id) and ("not found" in err or "offline" in err or pm_res.returncode != 0):
                    try:
                        self.adb_run([self.adb_cmd, "connect", str(self.device_id)], timeout=6)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[{self.device_id}] [WARN] เช็ค package ไม่ได้ (ครั้งที่ {attempt + 1}/{tries}): {e}")
                if ":" in str(self.device_id):
                    try:
                        self.adb_run([self.adb_cmd, "connect", str(self.device_id)], timeout=6)
                    except Exception:
                        pass
            if attempt < tries - 1:
                sleep(2)
        if not answered:
            try:
                data_res = self.adb_shell(
                    "su -c 'ls -d /data/app/*/com.linecorp.LGRGS* /data/app/com.linecorp.LGRGS* 2>/dev/null | head -n 1'", timeout=10)
                if b"com.linecorp.LGRGS" in (data_res.stdout or b""):
                    print(f"[{self.device_id}] [APP-CHECK] pm ไม่ตอบชื่อเกม แต่พบ APK ใน /data/app - ถือว่าติดตั้งอยู่")
                    return True
            except Exception as e:
                print(f"[{self.device_id}] [WARN] เช็ค /data/app ไม่ได้: {e}")
        try:
            proc_res = self.adb_run([
                self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"
            ], timeout=8)
            if (proc_res.stdout or b"").strip():
                print(f"[{self.device_id}] [APP-CHECK] พบ process เกมที่กำลังทำงาน - ถือว่าติดตั้งอยู่")
                return True
        except Exception as e:
            print(f"[{self.device_id}] [WARN] เช็ค game process ไม่ได้: {e}")
        return False if answered else None

    def _signal_ready(self):
        """บอกตัวปล่อยบอทว่าเครื่องนี้พร้อมแล้ว เพื่อให้ปล่อยเครื่องถัดไปได้ทันที

        ใช้การจับจอรอบแรกเป็นตัววัด: ผ่านแล้วแปลว่า adb ต่อติดและงานหนักตอน
        สตาร์ต (import / ต่อ adb / จับจอ) จบจริง ไม่ใช่เดาเอาจากนาฬิกา
        """
        q = getattr(self, "_ready_q", None)
        if q is None:
            return
        self._ready_q = None          # ส่งครั้งเดียวพอ
        try:
            self.capture_screen()
        except Exception:
            pass
        try:
            q.put(self.device_id)
        except Exception:
            pass

    def run(self):
        """Supervisor: ล้อม _run_once() ใน loop - crash กี่ครั้งก็กลับมาทำงานต่อ
        เดิม try ครอบทั้งหมด -> crash 1 ครั้ง thread ตายถาวร เครื่องนั้นเงียบไป"""
        crash_count = 0
        while getattr(self, "_running", True):
            try:
                self._run_once()
                crash_count = 0   # จบปกติ (คิวหมด / app missing) - ไม่ restart
                return
            except Exception as e:
                crash_count += 1
                print(f"[{self.device_id}] Thread Crash #{crash_count}: {e} - recover", flush=True)
                try:
                    for line in traceback.format_exc().rstrip().splitlines():
                        print(f"[{self.device_id}] [TRACE] {line}", flush=True)
                except Exception:
                    pass
                try:
                    self._adb_recover_device()
                except Exception as rec_e:
                    print(f"[{self.device_id}] ADB recover failed: {rec_e}", flush=True)
                delay = min(60, 5 * (2 ** min(crash_count - 1, 4)))
                sleep(delay)

    def _adb_recover_device(self):
        """ปลุก ADB device ที่หลุด (หลัง VPN swap / emulator sleep)"""
        dev = self.device_id
        if ":" not in dev:
            return
        print(f"[{dev}] [RECOVER] adb reconnect...", flush=True)
        try:
            subprocess.run([adb_path, "disconnect", dev], capture_output=True, timeout=10)
        except Exception:
            pass
        try:
            r = subprocess.run([adb_path, "connect", dev], capture_output=True, text=True, timeout=10)
            print(f"[{dev}] [RECOVER] {(r.stdout or '').strip()[:80]}", flush=True)
        except Exception:
            pass
        try:
            r = subprocess.run([adb_path, "-s", dev, "get-state"], capture_output=True, text=True, timeout=10)
            if (r.stdout or "").strip() != "device":
                print(f"[{dev}] [RECOVER] device offline -> restart ADB server", flush=True)
                subprocess.run([adb_path, "kill-server"], capture_output=True, timeout=15)
                sleep(2)
                subprocess.run([adb_path, "start-server"], capture_output=True, timeout=15)
                sleep(2)
                subprocess.run([adb_path, "connect", dev], capture_output=True, timeout=10)
        except Exception:
            pass

    def _run_once(self):
        try:
            print(f"[{self.device_id}] RangerGear Bot Thread Started", flush=True)
            self._signal_ready()   # พร้อมแล้ว -> ปล่อยเครื่องถัดไปได้เลย

            # ── เช็คก่อนเริ่ม: ไม่มีแอปบนเครื่องนี้ = หยุดเลย "ก่อน" จะไปหยิบไฟล์ ──
            #    (ไม่ล็อกไฟล์ ไม่ inject ไม่ย้ายไฟล์ไปไหน — ไฟล์ค้างอยู่ในคิวครบเหมือนเดิม)
            installed = self._is_app_installed()
            if installed is False:
                self.app_missing = True
                print(f"[{self.device_id}] ⛔ เครื่องนี้ไม่มีแอป com.linecorp.LGRGS — หยุดบอทเครื่องนี้ "
                      f"ไม่หยิบ/ไม่ย้ายไฟล์ใดๆ (ไฟล์อยู่ครบในคิวเหมือนเดิม)", flush=True)
                self.update_gui_status("No app - stopped", "error")
                return
            if installed is True:
                self.app_missing = False
            if installed is None:
                # adb ตอบไม่ทัน (เปิดหลายเครื่องพร้อมกัน) - ไม่ใช่หลักฐานว่าไม่มีแอป เดินต่อ
                # ถ้าแอปหายจริงจะไปเจอตอน open_app ระหว่างรันแล้วหยุดตรงนั้นแทน
                print(f"[{self.device_id}] [WARN] เช็คแอปไม่ได้ (adb ช้า/ค้าง) - ไม่ถือว่าไม่มีแอป เดินต่อ", flush=True)
                self.update_gui_status("adb ช้า - เดินต่อ", "waiting")

            while True:
                # 0. Reload Config
                load_config()

                # อย่าหยุดถาวรจากธงเก่า: ยืนยัน package ใหม่ก่อนตัดเครื่องออกจากคิว
                if getattr(self, "app_missing", False):
                    installed = self._is_app_installed()
                    if installed is True:
                        self.app_missing = False
                        self._app_check_none_streak = 0
                        print(f"[{self.device_id}] [APP-CHECK] ยืนยันว่าเกมยังติดตั้งอยู่ - ล้างธง app_missing แล้วทำ ID ต่อ", flush=True)
                    elif installed is None:
                        self._app_check_none_streak = getattr(self, "_app_check_none_streak", 0) + 1
                        if self._app_check_none_streak >= 3:
                            self.app_missing = False
                            self._app_check_none_streak = 0
                            print(f"[{self.device_id}] [APP-CHECK] ADB ช้ายืนยันไม่ได้ครบ 3 รอบ -> ล้างธง app_missing และเดินหน้าต่อ", flush=True)
                        else:
                            print(f"[{self.device_id}] [APP-CHECK] ADB ยังยืนยันสถานะแอปไม่ได้ ({self._app_check_none_streak}/3) - รอแล้วตรวจใหม่ ไม่หยุดเครื่อง", flush=True)
                            self.update_gui_status("Checking app / ADB", "waiting")
                            sleep(5)
                            continue
                    else:
                        print(f"[{self.device_id}] ⛔ ยืนยันแล้วว่าไม่มีแอป com.linecorp.LGRGS — หยุดเครื่องนี้", flush=True)
                        self.update_gui_status("No app - stopped", "error")
                        break
                # Strict Toggles from configmain.json
                self.do_ranger = config.get("find_ranger", 0)
                self.do_gear = (config.get("check-gear", 0) or 
                                config.get("ruby-gear200", 0) or 
                                config.get("random-gear", 0))

                # 1. Look for next available file (Atomic Locking)
                xml_file = self._get_next_available_file()
                
                if not xml_file:
                    self.update_gui_status("Waiting for files", "waiting")
                    # Log only once every 60 seconds to avoid spam
                    if not hasattr(self, '_last_wait_log') or time.time() - self._last_wait_log > 60:
                        print(f"[{self.device_id}] File queue empty. Waiting for new files...")
                        self._last_wait_log = time.time()
                    # always_on: คิวว่าง -> บังคับรีไซเคิลไฟล์เสร็จกลับคิวทันที ไม่รอ cooldown ปกติ
                    # รัน 24/7 ไม่เสียเวลาเฉย ๆ: login-success/7day-check/login-failed -> queue
                    if _always_on_enabled():
                        try:
                            global _last_recycle_ts, _last_7day_recycle_ts
                            _last_recycle_ts = 0.0
                            _last_7day_recycle_ts = 0.0
                            if "recycle_failed_into_queue" in globals():
                                recycle_failed_into_queue()
                            if "recycle_7day_into_queue" in globals():
                                recycle_7day_into_queue()
                            if "recycle_success_into_queue" in globals():
                                recycle_success_into_queue()
                        except Exception as e:
                            print(f"[{self.device_id}] [ALWAYS-ON] recycle error: {e}")
                    sleep(10)
                    continue
                
                # Reset wait log once we get a file
                self._last_wait_log = 0

                try:
                    # Store original filename
                    self.current_original_filename = os.path.basename(xml_file)
                    self.current_xml_path = xml_file
                    
                    # 1. Check First Loop Process Toggle
                    current_first_loop_enabled = config.get("first_loop", True)
                    if current_first_loop_enabled and not self.first_loop_done:
                        self.update_gui_status("First Loop", "working")
                        res = self.first_loop_process()
                        if res == "complete":
                            self.first_loop_done = True
                        elif res == "restart":
                            # Cleanup lock if we need to restart the whole login
                            self._release_file_lock(xml_file)
                            sleep(2)
                            continue
                        elif res == "failed":
                            # Apple refresh limit reached -> move to login-failed and skip to next ID
                            print(f"[{self.device_id}] First loop FAILED (apple limit). Moving to login-failed and next ID...")
                            self.handle_failure(xml_file)
                            ui_stats.update(fail=ui_stats.fail_count + 1)
                            self.update_gui_status("Apple Failed", "error")
                            self._release_file_lock(xml_file)
                            self.first_loop_done = False
                            sleep(2)
                            continue
                    else:
                        self.first_loop_done = True
                    
                    self._wait_if_restarting()
                    print(f"[{self.device_id}] Processing file: {self.current_original_filename}")
                    self.update_gui_status(f"Injecting: {self.current_original_filename}")

                    # 2. Inject
                    injected_file = self.inject_file(xml_file)
                    
                    if injected_file:
                        # 3. Login
                        self.update_gui_status("Logging in...")
                        login_start_time = time.time()
                        self._fixid_fail = False
                        self._fixid_bad_file = False
                        self._in_main_login = True
                        try:
                            status = self.main_login(injected_file)
                        except WGNotUpError as _wg_e:
                            status = "wg_retry"
                            _reason = str(_wg_e) or "VPN ไม่ขึ้น"
                            print(f"[{self.device_id}] คืนไฟล์กลับคิว (ไม่ส่ง login-failed): {_reason}")
                            self.clear_and_restart()
                        except KaibyDetectedError as _ke:
                            status = "kaiby"
                            print(f"[{self.device_id}] ⚠️ {_ke} -> ปิดแอพ ส่งไป kaiby/ และเริ่ม ID ใหม่ทันที")
                            self.clear_and_restart()
                        except RestartTimeoutError:
                            status = "timeout"
                            print(f"[{self.device_id}] Caught 500s Timeout!")
                            self.clear_and_restart()
                        finally:
                            self._in_main_login = False
                        
                        if status == "wg_retry":
                            # ไฟล์ยังอยู่ที่เดิม ปล่อย lock ข้างล่าง แล้วพักก่อนลองใหม่ (รอใส่ไฟล์ .conf / VPN กลับมา)
                            self.update_gui_status("VPN not up - retry", "error")
                            self.first_loop_done = False
                            sleep(30)
                        elif status == "success":
                            ui_stats.record_login_time(time.time() - login_start_time)
                            self.handle_success(xml_file)
                            ui_stats.update(success=ui_stats.success_count + 1, processed=ui_stats.processed_files + 1)
                            self.update_gui_status("Completed", "idle")
                        elif status == "unkhow_requeue":
                            # เจอ unkhow -> ย้ายไฟล์กลับ input-id รอรอบถัดไป
                            try:
                                _dst_dir = "input-id"
                                os.makedirs(_dst_dir, exist_ok=True)
                                _dst = os.path.join(_dst_dir, os.path.basename(xml_file))
                                if os.path.abspath(xml_file) != os.path.abspath(_dst):
                                    shutil.move(xml_file, _dst)
                                print(f"[{self.device_id}] [UNKHOW] requeued -> {_dst}")
                            except Exception as _e:
                                print(f"[{self.device_id}] [UNKHOW] requeue error: {_e}")
                            self.update_gui_status("Unkhow - requeued", "error")
                            self.first_loop_done = False
                        elif status == "kaiby":
                            self.handle_kaiby(xml_file)
                            ui_stats.update_hero("❌ ไก่บี้")
                            self.update_gui_status("Kaiby Detected", "error")
                            self.first_loop_done = False
                        elif status == "no_kaiby":
                            self.handle_no_kaiby(xml_file)
                            ui_stats.update(processed=ui_stats.processed_files + 1)
                            self.update_gui_status("No kaiby", "idle")
                            self.first_loop_done = False
                        elif status == "lv_sorted":
                            self.handle_level_sorted(xml_file)
                            ui_stats.update(processed=ui_stats.processed_files + 1)
                            self.update_gui_status("Level sorted", "idle")
                        elif status == "random-Fail":
                            self.handle_random_fail(xml_file)
                            ui_stats.update(random_fail=ui_stats.random_fail_count + 1)
                            self.update_gui_status("Random/Gacha Failed", "error")
                            self.first_loop_done = False
                        elif status == "failed":
                            _rec = None
                            if (config.get("recover_failed", 1) and not getattr(self, "_recovering", False)
                                    and not getattr(self, "_fixid_bad_file", False)):
                                self._recovering = True
                                try:
                                    _rec = self._recover_failed_id(xml_file)
                                finally:
                                    self._recovering = False
                            if _rec == "success":
                                self.handle_success(xml_file)
                                ui_stats.update(success=ui_stats.success_count + 1, processed=ui_stats.processed_files + 1)
                                self.update_gui_status("Completed (recovered)", "idle")
                            elif _rec == "no_kaiby":
                                self.handle_no_kaiby(xml_file)
                                ui_stats.update(processed=ui_stats.processed_files + 1)
                                self.update_gui_status("No kaiby (recover)", "idle")
                                self.first_loop_done = False
                            elif _rec == "kaiby":
                                self.handle_kaiby(xml_file)
                                ui_stats.update_hero("❌ ไก่บี้")
                                self.update_gui_status("Kaiby (recover)", "error")
                                self.first_loop_done = False
                            elif _rec == "random-Fail":
                                self.handle_random_fail(xml_file)
                                ui_stats.update(random_fail=ui_stats.random_fail_count + 1)
                                self.update_gui_status("Random/Gacha (recover)", "error")
                                self.first_loop_done = False
                            elif not getattr(self, "_fixid_fail", False):
                                self._requeue_not_fixid(status)
                            else:
                                self.handle_failure(xml_file)
                                ui_stats.update(fail=ui_stats.fail_count + 1)
                                self.update_gui_status("Failed", "error")
                                self.first_loop_done = False
                        else:
                            if not getattr(self, "_fixid_fail", False):
                                self._requeue_not_fixid(status)
                            else:
                                print(f"[{self.device_id}] Status: {status}. Moving to next.")
                                self.handle_failure(xml_file)
                                ui_stats.update(fail=ui_stats.fail_count + 1)
                                self.update_gui_status(f"Error: {status}", "error")
                    else:
                        print(f"[{self.device_id}] Injection failed for {xml_file}")
                        _offline_or_restarting = getattr(self, "_hung_restarting", False) or (not self.device_is_online())
                        self.handle_dead_file(xml_file) # Move to failed if we can't even inject
                        if _offline_or_restarting:
                            self.update_gui_status("ADB Offline / Restarting", "error")
                            if not self._wait_if_restarting():
                                _real_sleep(5)
                        else:
                            ui_stats.update(fail=ui_stats.fail_count + 1)
                            self.update_gui_status("Inject Failed", "error")
                    
                    # Always ensure lock is removed after processing (handle_success/failure moves the file)
                    self._release_file_lock(xml_file)
                    
                except KaibyDetectedError as _ke:
                    print(f"[{self.device_id}] ⚠️ {_ke} -> ปิดแอพ ส่งไป kaiby/ และเริ่ม ID ใหม่ทันที")
                    try:
                        self.clear_and_restart()
                    except Exception:
                        pass
                    self.handle_kaiby(xml_file)
                    ui_stats.update_hero("❌ ไก่บี้")
                    self.update_gui_status("Kaiby Detected", "error")
                    self._release_file_lock(xml_file)
                    self.first_loop_done = False
                    sleep(1)
                except RestartTimeoutError:
                    # หมดเวลาที่จุดอื่นนอกเหนือจาก main_login (first_loop / inject / ฯลฯ)
                    # เก็บกวาดแล้วไปไฟล์ถัดไป ไม่ให้ thread ตายไปเงียบ ๆ
                    print(f"[{self.device_id}] 500s ไม่มีการกดอะไรเลย - เคลียร์แอพแล้วข้ามไฟล์นี้")
                    try:
                        self.clear_and_restart()
                    except Exception:
                        pass
                    self._release_file_lock(xml_file)
                    self.first_loop_done = False
                    sleep(2)
                except Exception as e:
                    print(f"[{self.device_id}] Critical Error with {xml_file}: {e}")
                    self._release_file_lock(xml_file)
                    # ถ้า timeout ติดๆ -> device ตายจริง ๆ recover ADB + รอนานขึ้น
                    # กันเสียคิวไฟล์เพราะ bot ลอง inject เรื่อย ๆ โดยที่ device ไม่ตอบ
                    emsg = str(e).lower()
                    if "timed out" in emsg or "timeout" in emsg:
                        self._timeout_streak = getattr(self, "_timeout_streak", 0) + 1
                        if self._timeout_streak >= 3:
                            print(f"[{self.device_id}] [DEAD-DEVICE] timeout 3 ครั้งติด -> recover ADB + รอ 30s")
                            try:
                                self._adb_recover_device()
                            except Exception as rec_e:
                                print(f"[{self.device_id}] [DEAD-DEVICE] recover error: {rec_e}")
                            sleep(30)
                            self._timeout_streak = 0
                            continue
                    else:
                        self._timeout_streak = 0
                    sleep(5)
        except RestartTimeoutError:
            # ตาข่ายชั้นสุดท้าย - ไม่ควรมาถึงตรงนี้ แต่ถ้ามา -> raise ให้ supervisor restart
            print(f"[{self.device_id}] Thread หลุดด้วย 500s Timeout - supervisor จะ restart", flush=True)
            raise
        except Exception as e:
            # ให้ supervisor run() catch เพื่อ ADB recover + restart loop
            print(f"[{self.device_id}] Thread Crash: {e} (supervisor จะกู้คืน)", flush=True)
            raise

    def _get_lock_path(self, xml_file):
        """Get lock file path in temp directory (ไม่รก backup folder)"""
        lock_dir = os.path.join(tempfile.gettempdir(), "ranger-locks")
        if not os.path.exists(lock_dir):
            os.makedirs(lock_dir, exist_ok=True)
        # ใช้ hash ของ full path กัน lock ชนกันกรณีไฟล์ชื่อซ้ำในคนละโฟลเดอร์ย่อย
        full = os.path.abspath(xml_file)
        lock_name = hashlib.md5(full.encode("utf-8")).hexdigest() + "_" + os.path.basename(xml_file) + ".lock"
        return os.path.join(lock_dir, lock_name)

    @staticmethod
    def _prune_if_empty(folder, root_folder):
        """ลบโฟลเดอร์ย่อยใน backup/ ที่ไม่เหลืออะไรแล้ว

        ใช้ os.rmdir เป็นตัวตัดสินเลย เพราะมันลบได้เฉพาะตอนที่โฟลเดอร์ว่างจริง ๆ
        และเป็น operation เดียวจบ - ถ้าอีกเครื่องเพิ่งหย่อนไฟล์เข้ามาพอดี rmdir
        จะ error แล้วเราข้ามไป ไม่มีทางลบไฟล์ของใครหาย
        โฟลเดอร์ backup/ ตัวแม่ไม่ลบ และโฟลเดอร์ที่ยังมีไฟล์อื่นค้าง (เช่น .txt)
        ก็ไม่ลบ เพื่อไม่ให้ข้อมูลใครหายโดยไม่ตั้งใจ
        """
        if os.path.abspath(folder) == os.path.abspath(root_folder):
            return False
        try:
            os.rmdir(folder)
        except OSError:
            return False
        try:
            rel = os.path.relpath(folder, root_folder)
        except ValueError:
            rel = folder
        print(f"[QUEUE] ใช้ไฟล์หมดแล้ว ลบโฟลเดอร์ว่าง: {os.path.basename(root_folder)}/{rel}")
        return True

    def _get_next_available_file(self):
        """หาไฟล์ .xml ตัวถัดไปแล้วจองแบบ atomic

        ดึงจาก 2 โฟลเดอร์: backup/ ก่อนเสมอ ถ้าในนั้นไม่เหลือไฟล์ที่จองได้แล้ว
        ค่อยไปหาต่อใน input-id/ (โฟลเดอร์ไหนไม่มีก็ข้าม)
        เดินเข้าทุกโฟลเดอร์ย่อย (ลากทั้งโฟลเดอร์มาวางได้เลย) และเก็บกวาด
        โฟลเดอร์ย่อยที่ใช้ไฟล์หมดแล้วทิ้งไปด้วย
        """
        script_dir = os.path.dirname(os.path.abspath(__file__))
        for folder_name in queue_folder_names():
            picked = self._pick_file_from(os.path.join(script_dir, folder_name))
            if picked:
                return picked

        # คิวหมดแล้ว -> เอา login-failed กลับมาวนใหม่ (ปิดได้ด้วย recycle_failed=0)
        if recycle_failed_into_queue():
            for folder_name in queue_folder_names():
                picked = self._pick_file_from(os.path.join(script_dir, folder_name))
                if picked:
                    return picked

        # ยังไม่มีอะไรให้ทำ -> ดึงไฟล์ใน 7day-check/ ที่ยังไม่ครบ 7/7 กลับมารับของต่อ
        if recycle_7day_into_queue():
            for folder_name in queue_folder_names():
                picked = self._pick_file_from(os.path.join(script_dir, folder_name))
                if picked:
                    return picked
        return None

    def _pick_file_from(self, source_folder):
        """หา+จองไฟล์ .xml จากโฟลเดอร์เดียว คืน path ที่จองได้ หรือ None"""
        if not os.path.exists(source_folder): return None

        files = []
        # topdown=False = เดินจากในสุดออกมา โฟลเดอร์ซ้อนหลายชั้นที่ว่างหมดแล้ว
        # จะถูกลบไล่จากชั้นในออกมาได้ครบในรอบเดียว
        for root, dirs, filenames in os.walk(source_folder, topdown=False):
            for f in filenames:
                if f.lower().endswith(".xml"):
                    files.append(os.path.join(root, f))
            self._prune_if_empty(root, source_folder)
        # Shuffle files so multiple processes don't hit the exact same order
        import random
        random.shuffle(files)
        
        for xml_file in files:
            lock_file = self._get_lock_path(xml_file)
            
            # 1. Clean stale locks (> 30 mins)
            if os.path.exists(lock_file):
                if time.time() - os.path.getmtime(lock_file) > 1800:
                    try: os.remove(lock_file)
                    except: pass
                else: continue
            
            # 2. Try Atomic Lock (O_CREAT | O_EXCL)
            try:
                fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, 'w') as f:
                    f.write(self.device_id)
                # ไฟล์อาจถูกอีกเครื่องหยิบไปย้ายเรียบร้อยแล้วตั้งแต่ตอนที่เราไล่ list
                # ถ้าหายไปแล้วก็คืน lock แล้วไปตัวถัดไป ดีกว่าเอา path ที่ไม่มีอยู่จริง
                # ไปให้ inject_file แล้วไปเด้ง error ทีหลัง
                if not os.path.exists(xml_file):
                    try: os.remove(lock_file)
                    except OSError: pass
                    continue
                return xml_file
            except FileExistsError:
                continue
            except Exception as e:
                print(f"[LOCK] Error creating lock for {xml_file}: {e}")
                continue
                
        return None

    def _release_file_lock(self, xml_file):
        lock_file = self._get_lock_path(xml_file)
        if os.path.exists(lock_file):
            try: os.remove(lock_file)
            except: pass

    def handle_dead_file(self, file_path):
        """Move file that failed injection or has other issues"""
        # แอปไม่มีบนเครื่องนี้ → ห้ามย้ายไฟล์ไปไหน ปล่อยไว้ในคิวเหมือนเดิม
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] ⛔ ไม่มีแอปบนเครื่องนี้ — ไม่ย้ายไฟล์ {os.path.basename(file_path)} ปล่อยไว้ที่เดิม")
            return
        # adb หลุด/offline → ผลที่อ่านได้เชื่อไม่ได้ ห้ามตัดสินว่าล็อกอินไม่ผ่าน
        if not self.device_is_online():
            self._keep_file_in_queue(file_path, "adb offline/หลุดการเชื่อมต่อ")
            return
        dst_dir = "login-failed"
        if not os.path.exists(dst_dir): os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        try: shutil.move(file_path, os.path.join(dst_dir, base))
        except: pass
        self._proxy_verified_ok = False
        self._proxy_had_fail = True
        _signal_host_vpn_rotate(f"login-failed {self.device_id} {base}")

    # =========================================================
    # File Handling
    # =========================================================
    def _requeue_not_fixid(self, status):
        """ล้มเหลวแต่ไม่ใช่ fixid ครบเงื่อนไข -> ไม่ส่ง login-failed, ไฟล์อยู่ที่เดิมให้ลองใหม่"""
        print(f"[{self.device_id}] Status: {status} (ไม่ใช่ fixid ครบ) - คืนไฟล์กลับคิว ไม่ส่ง login-failed")
        self.update_gui_status(f"Retry: {status}", "error")
        self.first_loop_done = False
        sleep(5)

    def handle_no_kaiby(self, file_path):
        """ไม่เจอ verify-kaiby ก่อนเริ่ม misson -> ส่งออก no-kaiby/ ชื่อเดิม"""
        if self._requeue_if_ruby_unavailable(file_path):
            return
        dst_dir = "no-kaiby"
        os.makedirs(dst_dir, exist_ok=True)
        dst = os.path.join(dst_dir, os.path.basename(file_path))
        try:
            shutil.move(file_path, dst)
            print(f"[{self.device_id}] Moved to {dst_dir}: {os.path.basename(file_path)}")
        except Exception as e:
            print(f"[{self.device_id}] Move error ({dst_dir}): {e}")

    def handle_success(self, file_path):
        # ใช้ snapshot ที่เก็บไว้ก่อน clear_and_restart (app ตายแล้ว - re-check ไม่ได้)
        if not self._ruby_ticket_has_values():
            _pend = getattr(self, "_pending_ruby_ticket", None)
            if _pend and any(value is not None for value in _pend):
                self._ruby_ticket = _pend
                self._pending_ruby_ticket = None
        if getattr(self, "_account_level", None) is None:
            _pl = getattr(self, "_pending_level", None)
            if _pl is not None:
                self._account_level = _pl
                self._pending_level = None

        # ถ้าเปิด check_ruby_ticket แต่อ่านไม่ได้ (gacha ไม่ขึ้น/เน็ตหลุด) -> ไม่ส่ง login-success
        # ย้ายกลับ input-id ให้วนมาเจอใหม่ (ไฟล์ใน login-success ต้องมี ruby[x]+ticket[y] tag เสมอ)
        if self._requeue_if_ruby_unavailable(file_path):
            return
        # เล่นด่าน 30/100/150 (play30/100/150) จบในรอบนี้ -> ส่งออก play-stage30-100-150/ ชื่อเดิม
        if getattr(self, "_play_stage_done", False):
            self._play_stage_done = False      # ใช้ครั้งเดียวต่อไฟล์
            dst_dir = "play-stage30-100-150"
            os.makedirs(dst_dir, exist_ok=True)
            dst = os.path.join(dst_dir, os.path.basename(file_path))
            try:
                shutil.move(file_path, dst)
                print(f"[{self.device_id}] Moved to {dst_dir}: {os.path.basename(file_path)}")
                return
            except Exception as e:
                print(f"[{self.device_id}] Move error ({dst_dir}): {e}")
        # อ่านเลเวลมาได้ในรอบนี้ -> คัดลงโฟลเดอร์ตามเลเวลแทน login-success
        # (งานตาม config ทั้งหมดทำจบไปก่อนหน้านี้แล้ว)
        if getattr(self, "_account_level", None) is not None:
            self.handle_level_sorted(file_path)
            return
        # ทำ 7 วันมาในรอบนี้ -> ส่งออกไป 7day-check/ ชื่อ "[7=จำนวน check7day]+เดิม" แทน login-success
        # ตรงนี้คือตอนจบไฟล์ งาน box ที่เปิดไว้ทำเสร็จไปก่อนหน้านี้แล้ว
        count7 = getattr(self, "_check7day_count", None)
        if count7 is not None:
            self._check7day_count = None      # ใช้ครั้งเดียวต่อไฟล์
            if self._export_7day_check(file_path, count7):
                return

        dst_dir = "login-success"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = self._ruby_ticket_filename(os.path.basename(file_path))
        dst = os.path.join(dst_dir, base)
        try:
            shutil.move(file_path, dst)
            print(f"[{self.device_id}] Moved to {dst_dir}: {base}")
        except Exception as e:
            print(f"[{self.device_id}] Move error: {e}")

    def _ensure_ruby_ticket(self):
        """เปิด check_ruby_ticket แต่ไอดีนี้ยังไม่ได้อ่าน -> อ่านตอนนี้ (ใช้ก่อนส่งไฟล์ออกกลางทาง)"""
        if not config.get("check_ruby_ticket", 0) or self._ruby_ticket_has_values():
            return
        try:
            self.update_gui_status("Ruby/Ticket Check", "working")
            self._ruby_ticket = self.process_check_ruby_ticket(from_lobby=False)
        except Exception as e:
            print(f"[{self.device_id}] [RUBY-TICKET] อ่านก่อนเก็บไฟล์ไม่สำเร็จ: {e}")

    def _ruby_ticket_has_values(self):
        values = getattr(self, "_ruby_ticket", None)
        return isinstance(values, (tuple, list)) and any(value is not None for value in values[:2])

    def _requeue_if_ruby_unavailable(self, file_path):
        if not config.get("check_ruby_ticket", 0) or self._ruby_ticket_has_values():
            return False
        base = os.path.basename(file_path)
        match = re.search(r'(?:^|\+)requeue(\d+)\+', base)
        count = int(match.group(1)) + 1 if match else 1
        count = min(count, max(1, int(config.get("ruby_requeue_max", 3))))
        base = re.sub(r'(^|\+)requeue\d+\+', r'\1', base)
        os.makedirs("input-id", exist_ok=True)
        stem, ext = os.path.splitext(base)
        while True:
            target_name = f"requeue{count}+{stem.lstrip('+')}{ext}"
            target = os.path.join("input-id", target_name)
            if os.path.abspath(file_path) == os.path.abspath(target):
                print(f"[{self.device_id}] [RUBY-REQUEUE] ยังอ่าน Ruby/Ticket ไม่ได้ - คงไฟล์ไว้ใน input-id: {target_name}")
                return True
            if not os.path.exists(target):
                break
            count += 1
        try:
            shutil.move(file_path, target)
            print(f"[{self.device_id}] [RUBY-REQUEUE] ยังอ่าน Ruby/Ticket ไม่ได้ - ย้ายกลับ input-id: {target_name}")
        except Exception as error:
            print(f"[{self.device_id}] [RUBY-REQUEUE] ย้ายกลับ input-id ไม่สำเร็จ; ไม่ส่งออกไฟล์: {error}")
        return True

    def _ruby_ticket_filename(self, filename):
        """ใส่ tag ruby/ตั๋วที่อ่านได้รอบนี้ไว้หน้าชื่อไฟล์ แบบเดียวกับ ranger-gear.py

        ruby[x]+ticket[y]+ชื่อเดิม.xml  (tag เดิมที่ติดมาถูกลอกออกก่อน กันซ้อน)
        ไม่ได้เช็ครอบนี้ = คืนชื่อเดิม ; เช็คแล้วอ่านไม่ได้ทั้งคู่ = ลอก tag เก่าออก (กันค่าเก่าค้าง)
        (ค่าถูกล้างทุกไอดีใหม่ใน main_login)
        """
        rt = getattr(self, "_ruby_ticket", None)
        if not rt:
            return filename
        ruby, ticket = rt
        stem, ext = os.path.splitext(filename)
        stem = re.sub(r'\+?ruby\[[^\]]*\]', '', stem)
        stem = re.sub(r'\+?ticket\[[^\]]*\]', '', stem)
        stem = re.sub(r'\+{2,}', '+', stem).strip('+')
        ext = ext or '.xml'
        if ruby is None and ticket is None:
            return f"{stem}{ext}"
        return f"ruby[{ruby or '0'}]+ticket[{ticket or '0'}]+{stem}{ext}"

    def _recover_failed_id(self, xml_file):
        """id ติด failed -> ล้าง shared_prefs หมด -> เข้าเกม 1 รอบ (state สะอาด) -> ล้างอีก -> ฉีดใหม่ -> login"""
        try:
            print(f"[{self.device_id}] [RECOVER] failed -> ล้างหมด -> เข้าเกม 1 รอบ -> ล้าง -> ฉีดใหม่ -> login", flush=True)
            self.clear_specific_shared_prefs()          # ล้าง shared_prefs + cache หมด
            self.open_app()                              # เข้าเกม 1 รอบ (สร้าง guest ใหม่ state สะอาด)
            sleep(float(config.get("recover_fresh_wait", 12)))
            self.clear_specific_shared_prefs()           # ล้างอีกรอบ
            # ปิดแอพให้สนิทก่อนฉีด (กันเกมยังรันแล้วเขียนทับไฟล์ที่เพิ่งฉีด)
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"], timeout=15)
            self.adb_shell("su -c 'killall -9 com.linecorp.LGRGS 2>/dev/null || true'", timeout=15)
            for _ in range(10):   # รอจน process ตายจริง (สูงสุด ~10 วิ)
                _pr = self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"], timeout=8)
                if not (_pr.stdout or b"").strip():
                    break
                sleep(1)
            injected = self.inject_file(xml_file)        # ฉีดไฟล์บัญชีใหม่
            if not injected:
                return "failed"
            self.first_loop_done = False
            self._in_main_login = True
            try:
                return self.main_login(injected)
            except KaibyDetectedError as _ke:
                print(f"[{self.device_id}] [RECOVER] ⚠️ {_ke} -> ปิดแอพ ส่งไป kaiby/")
                try:
                    self.clear_and_restart()
                except Exception:
                    pass
                return "kaiby"
            except RestartTimeoutError:
                try:
                    self.clear_and_restart()
                except Exception:
                    pass
                return "timeout"
            finally:
                self._in_main_login = False
        except Exception as e:
            print(f"[{self.device_id}] [RECOVER] error: {e}", flush=True)
            return "failed"

    def handle_failure(self, file_path):
        # แอปไม่มีบนเครื่องนี้ → ห้ามย้ายไฟล์ไปไหน ปล่อยไว้ในคิวเหมือนเดิม
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] ⛔ ไม่มีแอปบนเครื่องนี้ — ไม่ย้ายไฟล์ {os.path.basename(file_path)} ปล่อยไว้ที่เดิม")
            return
        # adb หลุด/offline → ผลที่อ่านได้เชื่อไม่ได้ ห้ามตัดสินว่าล็อกอินไม่ผ่าน
        if not self.device_is_online():
            self._keep_file_in_queue(file_path, "adb offline/หลุดการเชื่อมต่อ")
            return
        dst_dir = "login-failed"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        dst = os.path.join(dst_dir, base)
        self._proxy_verified_ok = False
        self._proxy_had_fail = True
        _signal_host_vpn_rotate(f"login-failed {self.device_id} {base}")

        print(f"[{self.device_id}] Login FAILED. Pulling file from device for debug...")
        
        # Pull the current file from the device to see its state
        src_remote = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
        temp_remote = f"/data/local/tmp/failed_pref_{self.device_id.replace(':','_')}.xml"
        
        try:
            self.adb_shell(f"su -c 'cp {src_remote} {temp_remote}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_remote}'")
            self.adb_run([self.adb_cmd, "-s", self.device_id, "pull", temp_remote, dst])
            print(f"[{self.device_id}] Saved failed session file to {dst}")
        except Exception as e:
            print(f"[{self.device_id}] Failed to pull remote file: {e}")
            # Fallback: move the original local file
            try:
                if os.path.exists(file_path):
                    shutil.move(file_path, dst)
            except: pass

        # Clean up local backup file if it still exists
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
        except: pass
        
        # Clear app and shared prefs to ensure device is clean
        print(f"[{self.device_id}] Clearing app data after failure...")
        self.clear_specific_shared_prefs()
        self.clear_and_restart()


    def handle_random_fail(self, file_path):
        # แอปไม่มีบนเครื่องนี้ → ห้ามย้ายไฟล์ไปไหน ปล่อยไว้ในคิวเหมือนเดิม
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] ⛔ ไม่มีแอปบนเครื่องนี้ — ไม่ย้ายไฟล์ {os.path.basename(file_path)} ปล่อยไว้ที่เดิม")
            return
        # adb หลุด/offline → ผลที่อ่านได้เชื่อไม่ได้ ห้ามตัดสินว่าล็อกอินไม่ผ่าน
        if not self.device_is_online():
            self._keep_file_in_queue(file_path, "adb offline/หลุดการเชื่อมต่อ")
            return
        """สุ่มไม่ได้ -> เก็บไว้ที่ random-fail/ ใช้ชื่อไฟล์เดิม

        ชื่อไฟล์คงเดิมทั้งดุ้น (ไม่เติม prefix อะไร) จะได้เอากลับไปใช้ต่อได้เลย
        """
        dst_dir = "random-fail"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        dst = os.path.join(dst_dir, base)

        print(f"[{self.device_id}] RANDOM/GACHA FAILED. Pulling file from device and moving to {dst_dir}/...")

        src_remote = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
        temp_remote = f"/data/local/tmp/random_fail_pref_{self.device_id.replace(':','_')}.xml"
        
        try:
            self.adb_shell(f"su -c 'cp {src_remote} {temp_remote}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_remote}'")
            self.adb_run([self.adb_cmd, "-s", self.device_id, "pull", temp_remote, dst])
            self.adb_shell(f"su -c 'rm -f {temp_remote}'")
        except Exception as e:
            print(f"[{self.device_id}] Failed to pull remote file for random-fail: {e}")

        # adb pull คืน exit code ไม่ raise ต่อให้ล้มเหลว เลยต้องเช็คว่าไฟล์โผล่จริงไหม
        # ก่อนจะไปลบต้นทาง ไม่งั้นดึงไม่สำเร็จ = บัญชีหายไปเฉย ๆ ทั้งใบ
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            print(f"[{self.device_id}] Saved random-fail file to {dst}")
            try:
                if os.path.exists(file_path):
                    os.remove(file_path)
            except Exception:
                pass
        else:
            # ดึงจากเครื่องไม่ได้ - ย้ายไฟล์ต้นฉบับไปแทน ดีกว่าปล่อยให้หาย
            print(f"[{self.device_id}] ดึงไฟล์จากเครื่องไม่สำเร็จ - ย้ายไฟล์ต้นฉบับไป {dst_dir}/ แทน")
            try:
                if os.path.exists(file_path):
                    shutil.move(file_path, dst)
            except Exception as e:
                print(f"[{self.device_id}] ย้ายไฟล์ต้นฉบับไม่สำเร็จ: {e} (ไฟล์ยังอยู่ที่เดิม)")

    def handle_kaiby(self, file_path):
        """Handle kaiby error by moving file to kaiby/ folder and clearing app"""
        # แอปไม่มีบนเครื่องนี้ → ห้ามย้ายไฟล์ไปไหน ปล่อยไว้ในคิวเหมือนเดิม
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] ⛔ ไม่มีแอปบนเครื่องนี้ — ไม่ย้ายไฟล์ {os.path.basename(file_path)} ปล่อยไว้ที่เดิม")
            return
        # adb หลุด/offline → ผลที่อ่านได้เชื่อไม่ได้ ห้ามตัดสินว่าล็อกอินไม่ผ่าน
        if not self.device_is_online():
            self._keep_file_in_queue(file_path, "adb offline/หลุดการเชื่อมต่อ")
            return
        dst_dir = "kaiby"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        dst = os.path.join(dst_dir, base)
        
        print(f"[{self.device_id}] KAIBY detected. Moving file to {dst_dir}/")
        
        # Clear app immediately
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(1)
        
        try:
            if os.path.exists(file_path):
                shutil.move(file_path, dst)
                print(f"[{self.device_id}] ✓ Moved to {dst_dir}: {base}")
        except Exception as e:
            print(f"[{self.device_id}] Kaiby move error: {e}")

    # =========================================================
    # Screen & Image Methods  
    # =========================================================
    @staticmethod
    def _tmpl_wants_color(template_path):
        # raid-boss ทั้งโฟลเดอร์ (raid-boss1-6, back, checkpoint-rainboss) และ fixkaibynew* โหลดดิบเป็นสี
        p = str(template_path).replace("\\", "/").lower()
        base = os.path.basename(p)
        return "/raid-boss/" in p or base.startswith("fixkaibynew")

    @classmethod
    def _get_template(cls, template_path):
        if not hasattr(cls, '_template_cache_cls'):
            cls._template_cache_cls = {}

        if template_path not in cls._template_cache_cls:
            # Ensure path is absolute relative to script dir
            if not os.path.isabs(template_path):
                script_dir = os.path.dirname(os.path.abspath(__file__))
                full_path = os.path.join(script_dir, template_path)
            else:
                full_path = template_path

            # Convert forward slashes to backward slashes for Windows compatibility
            full_path = os.path.normpath(full_path)

            if not os.path.exists(full_path):
                cls._template_cache_cls[template_path] = None
                return None

            flag = cv2.IMREAD_COLOR if cls._tmpl_wants_color(template_path) else 0
            tmpl = _imread_unicode(full_path, flag)
            if tmpl is None:
                print(f"[WARN] Failed to read image (integrity check): {full_path}")
            cls._template_cache_cls[template_path] = tmpl

        return cls._template_cache_cls[template_path]

    def _screen_for(self, tmpl):
        """คืน (screen, tmpl) ที่จำนวน channel ตรงกัน
        template สี -> ใช้ _screen_color (BGR). ถ้าไม่มี -> ยุบ tmpl เป็น gray ใช้ _screen"""
        if tmpl is None:
            return None, None
        if tmpl.ndim == 3:
            sc = getattr(self, "_screen_color", None)
            if sc is not None and sc.ndim == 3:
                return sc, tmpl
            # fallback: ยังไม่มีภาพสีเก็บไว้ -> ยุบ template ลง gray
            return self._screen, cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY)
        return self._screen, tmpl

    def adb_run(self, args, timeout=10, **kwargs):
        if 'creationflags' not in kwargs and os.name == 'nt':
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        return subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)

    def adb_shell(self, shell_cmd, timeout=20):
        # default 10 -> 20 วิ (หลายจอแย่ง adb บน host บางคำสั่งใช้ 12-15s)
        kwargs = {}
        if os.name == 'nt':
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        return subprocess.run(
            [self.adb_cmd, "-s", self.device_id, "shell", shell_cmd],
            capture_output=True, timeout=timeout, **kwargs)

    def device_is_online(self, retries=2):
        """เครื่องนี้ยังต่อ adb อยู่จริงไหม (get-state == device)

        กันเคส adb offline/หลุด แล้วบอทเข้าใจผิดว่า "ล็อกอินไม่ผ่าน"
        จนไฟล์ไหลไป login-failed ทั้งที่ไอดีไม่ได้พัง
        """
        for i in range(max(1, retries)):
            try:
                r = self.adb_run([self.adb_cmd, "-s", self.device_id, "get-state"], timeout=8)
                state = (r.stdout or b"").decode(errors="ignore").strip().lower()
                if state == "device":
                    return True
            except Exception:
                pass
            if i + 1 < retries:
                try:
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "reconnect"], timeout=8)
                except Exception:
                    pass
                time.sleep(1.5)
        return False

    def _keep_file_in_queue(self, file_path, reason):
        """ไม่ย้ายไฟล์ไปไหน ปล่อยคาคิวไว้ให้รอบหน้าหยิบใหม่"""
        print(f"[{self.device_id}] ⛔ {reason} — ไม่ย้ายไฟล์ {os.path.basename(file_path)} ปล่อยไว้ที่เดิม")
        if "offline" in str(reason):
            if self._wait_if_restarting():
                self._offline_n = 0
                return
            # จอ offline ติดกัน = adbd ในจอค้าง ต่อใหม่ไม่ช่วย -> สั่ง MuMu รีสตาร์ทจอนี้
            self._offline_n = getattr(self, "_offline_n", 0) + 1
            if self._offline_n >= 2:
                self._offline_n = 0
                try:
                    self._restart_hung_instance()
                except Exception as e:
                    print(f"[{self.device_id}] [HUNG] รีสตาร์ทจอไม่สำเร็จ: {e}")

    def _decode_raw_screencap(self, raw_data):
        """Decode a raw (un-encoded) screencap frame.

        `screencap` without -p returns width(4) + height(4) + pixel_format(4)
        followed by RGBA bytes. Skipping -p avoids a PNG encode on the device
        AND a decode here. Returns False if the data is not in that layout, so
        the caller can fall back to treating it as PNG.
        """
        try:
            if len(raw_data) < 16:
                return False
            w, h, _fmt = struct.unpack('<III', raw_data[:12])
            if w <= 0 or h <= 0 or w > 4096 or h > 4096:
                return False

            # Android 9+ appends a 4-byte colorSpace to the header. Pick the
            # offset from the payload size rather than assuming - MuMu (Android
            # 12) sends 16, and assuming 12 shifts the image by one pixel.
            body = w * h * 4
            if len(raw_data) >= 16 + body:
                offset = 16
            elif len(raw_data) >= 12 + body:
                offset = 12
            else:
                return False

            rgba = np.frombuffer(raw_data[offset:offset + body],
                                 dtype=np.uint8).reshape((h, w, 4))
            # cvtColor, not np.dot: np.dot builds a float64 intermediate and
            # measured 25x slower for an identical result.
            self._screen = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY)
            self._screen_rgba = rgba
            self._screen_raw_png = None
            # ถอดสีทันที (login.py หลายจุดอ่าน self._screen_color ตรง ๆ เช่นขั้นกาชา/swap - แบบ lazy จะได้ None)
            self._screen_color = cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)
            return True
        except Exception:
            return False

    def _save_debug_screen(self, reason):
        """เก็บภาพจอล่าสุดไว้ดูว่าไปค้างอยู่หน้าไหน

        ไม่มีภาพก็ไล่สาเหตุไม่ได้เลยว่าเป็นป๊อปอัพตัวใหม่ เน็ตหลุด หรือแอปเด้ง
        เก็บลง debug-timeout/ (อยู่ใน .gitignore ไม่ขึ้น GitHub)
        """
        if not int(config.get("debug_screens", 0) or 0):
            return None   # ปิดไว้: 15 จอเขียนภาพลงดิสก์บ่อยเกิน เปลืองดิสก์+เวลา (เปิดด้วย "debug_screens": 1)
        screen = getattr(self, "_screen_color", None)
        if screen is None:
            return None
        try:
            folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug-timeout")
            os.makedirs(folder, exist_ok=True)
            name = (f"{self.device_id.replace(':', '_')}_"
                    f"{time.strftime('%Y%m%d-%H%M%S')}_{reason}.png")
            path = os.path.join(folder, name)
            cv2.imwrite(path, screen)
            return os.path.join("debug-timeout", name)
        except Exception:
            return None

    def _close_mumu_ipc(self, retry_delay=30.0):
        ipc = getattr(self, "_mumu_ipc", None)
        if ipc is not None:
            try:
                ipc.disconnect()
            except Exception:
                pass
            self._mumu_ipc = None
        if retry_delay > 0:
            self._mumu_ipc_retry_at = time.time() + retry_delay

    def _try_mumu_ipc_capture(self):
        """พยายามจับภาพผ่าน MuMu 12 IPC (external_renderer_ipc.dll)
        คืน True ถ้าจับสำเร็จ, 'need_verify' ถ้าต่อได้แล้วรอเทียบ 1 เฟรมกับ ADB, False ถ้าให้ใช้ ADB"""
        if os.name != "nt" or getattr(self, "_mumu_ipc_disabled", False):
            return False
        if not int(config.get("mumu_ipc", 0) or 0):
            return False
        ipc = getattr(self, "_mumu_ipc", None)
        if ipc is None:
            if time.time() < getattr(self, "_mumu_ipc_retry_at", 0.0):
                return False
            client = _MuMuIPCClient(self.device_id)
            ok, reason = client.connect()
            if not ok:
                if reason in ("no_dll", "no_index"):
                    self._mumu_ipc_disabled = True
                else:
                    self._mumu_ipc_retry_at = time.time() + 60.0
                return False
            self._mumu_ipc = client
            return "need_verify"
        if not ipc.verified:
            return "need_verify"
        try:
            bgr, gray = ipc.grab_bgr_gray()
            if bgr is not None and gray is not None:
                self._screen = gray
                self._screen_color = bgr
                self._screen_rgba = None
                self._screen_raw_png = None
                return True
        except Exception:
            pass
        # ถ้า IPC หลุด (เช่น จอรีสตาร์ท/ค้าง) -> ปิดชั่วคราวแล้ว fallback กลับไป ADB ทันที
        self._close_mumu_ipc(retry_delay=30.0)
        return False

    def _verify_mumu_ipc_after_adb(self):
        """เทียบภาพ MuMu IPC 1 เฟรมกับภาพ ADB ที่เพิ่งจับได้ เพื่อยืนยัน 100% ว่าถูกจอ+ถูกทิศ+ถูกสี"""
        ipc = getattr(self, "_mumu_ipc", None)
        if ipc is None or ipc.verified or self._screen_color is None:
            return
        try:
            ok, diff = ipc.verify_against_adb(self._screen_color)
            if ok == "defer":
                return  # จอยังดำ/โหลดอยู่ -> รอเฟรมถัดไปที่มีภาพชัดค่อยเทียบ
            if ok:
                print(f"[{self.device_id}] [MuMu-IPC] เปิดโหมดจับภาพเร็วสำเร็จ "
                      f"(instance #{ipc.instance_id}, rgba={ipc.is_rgba}, flip={ipc.do_flip}, diff={diff:.1f})")
            else:
                print(f"[{self.device_id}] [MuMu-IPC] ภาพไม่ตรงกับ ADB (instance #{ipc.instance_id}, diff={diff:.1f}) "
                      f"-> ใช้ ADB ตามเดิมเพื่อความปลอดภัย")
                self._close_mumu_ipc(retry_delay=0)
                self._mumu_ipc_disabled = True
        except Exception as e:
            print(f"[{self.device_id}] [MuMu-IPC] verify error ({e}) -> ใช้ ADB ตามเดิม")
            self._close_mumu_ipc(retry_delay=0)
            self._mumu_ipc_disabled = True

    def capture_screen(self):
        """Capture screen and load into RAM (MuMu 12 IPC fast path + raw ADB screencap fallback)"""
        self._wait_if_restarting()
        self._pause_monitor_cap = False
        try:
            kwargs = {}
            if os.name == 'nt':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW

            # ไม่มี -p = ไม่ encode PNG บนเครื่อง Android และไม่ต้อง decode ฝั่งนี้
            # timeout 10 -> 20 วิ (หลายจอแย่ง adb บน host บางรอบใช้เวลา 12-15 วิ)
            _cap_lock = getattr(self, "_cap_lock", None)
            _ctx = _cap_lock if _cap_lock is not None else contextlib.nullcontext()
            with _ctx:
                _ipc_st = self._try_mumu_ipc_capture()
                if _ipc_st is not True:
                    result = subprocess.run(
                        [self.adb_cmd, "-s", self.device_id, "exec-out", "screencap"] + (["-p"] if int(config.get("screencap_png", 0) or 0) else []),
                        capture_output=True, timeout=20, **kwargs
                    )

                    if result.returncode == 0 and len(result.stdout) > 100:
                        if not self._decode_raw_screencap(result.stdout):
                            # Fallback: some emulators hand back PNG regardless
                            img_array = np.frombuffer(result.stdout, np.uint8)
                            self._screen = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)
                            self._screen_raw_png = result.stdout
                            self._screen_rgba = None
                            self._screen_color = cv2.imdecode(img_array, cv2.IMREAD_COLOR)
                    else:
                        with open(self.filename, "wb") as f:
                            f.write(result.stdout)
                        self._screen = cv2.imread(self.filename, 0)
                        self._screen_raw_png = None
                        self._screen_rgba = None
                        self._screen_color = cv2.imread(self.filename, cv2.IMREAD_COLOR)
                    if _ipc_st == "need_verify":
                        self._verify_mumu_ipc_after_adb()

                # New frame -> any popup-free verdict from the previous frame is stale.
                self._normalize_frame()   # ให้เฟรมเป็น 960x540 เสมอ (template ทุกรูปตัดจากขนาดนี้)
                self._screen_gen += 1
                self._cap_fail = 0
            # เช็คป๊อปอัพเน็ตหลายสเกลทุกเฟรม x 15 จอ กิน CPU หนัก -> เช็คทุก net_check_every ภาพ (default 3 แบบเดิม)
            self._net_cap_n = getattr(self, "_net_cap_n", 0) + 1
            if self._net_cap_n % max(1, int(config.get("net_check_every", 3) or 1)) == 0 and not getattr(self, "_in_net_check", False):
                self._in_net_check = True
                try:
                    _hit = self._dismiss_net_popup(self._screen)
                    if _hit:
                        self._clear_net_popup_loop(_hit)   # กดซ้ำจนกว่าป๊อปอัพจะหาย แล้วค่อยคืนภาพให้ผู้เรียก
                finally:
                    self._in_net_check = False

            # Popup check every 3rd capture to reduce CPU load (background thread also monitors)
            self._capture_count += 1
            if self._capture_count % 3 == 0:
                if not getattr(self, "_in_popup_check", False):
                    self._in_popup_check = True
                    try:
                        self.check_floating_popups()
                    except Exception as e:
                        print(f"[{self.device_id}] Popup check error: {e}")
                    finally:
                        self._in_popup_check = False
                
        except Exception as e:
            print(f"[{self.device_id}] Capture error: {e}")
            if "timed out" in str(e):
                self._adb_slow_until = time.time() + float(config.get("adb_backoff_sec", 60))
            # นับ screencap ที่ล้มติดกัน - ล้มแล้ว _screen ยังเป็นภาพเก่า บอทจะ 'มองไม่เห็น' ป๊อปอัพ/ปุ่มใด ๆ
            # (เคสจริง: 20 เครื่องแย่ง adb กัน screencap ค้างเกิน 10 วิ) บอกให้ชัดและลอง reconnect เครื่องนั้น
            self._cap_fail = getattr(self, "_cap_fail", 0) + 1
            if self._cap_fail in (3, 10) or self._cap_fail % 30 == 0:
                print(f"[{self.device_id}] [CAPTURE] screencap ล้มเหลวติดกัน {self._cap_fail} ครั้ง - บอทเห็นแต่ภาพเก่า จะหาอะไรไม่เจอทั้งนั้น (adb หรือเครื่องค้าง)")
            # ล้ม 5 ครั้งติด -> auto recover ADB (reconnect device)
            # กันเคส bot ติดอยู่บนภาพเก่าไม่เห็นหน้าใหม่ (เช่น popup You must accept)
            if self._cap_fail == 5:
                try:
                    print(f"[{self.device_id}] [CAPTURE] auto-recover ADB (fail 5 ติด)...")
                    self._adb_recover_device()
                except Exception as rec_e:
                    print(f"[{self.device_id}] [CAPTURE] recover error: {rec_e}")
            if hasattr(self, "_in_popup_check"):
                self._in_popup_check = False

    def get_screen_color(self):
        """คืน color screen ที่ decode ไว้แล้ว (eager decode ตอน capture)"""
        return self._screen_color

    def _find_in_screen(self, template_path, similarity=0.95):
        """Find template in cached screen image (no new capture).

        With pos_cache on, the first hit for a template is remembered and later
        lookups only re-check a small ROI around it; a miss there falls straight
        back to the full-screen scan below, so a moved button is still found.
        """
        if self._screen is None:
            return None
        tmpl = self._get_template(template_path)
        if tmpl is None:
            return None

        screen, tmpl = self._screen_for(tmpl)
        if screen is None:
            return None

        if self._pos_mem is not None:
            # Cache key includes the threshold: the same image searched at a
            # different similarity is a different question.
            return self._pos_mem.find(screen, tmpl,
                                      (template_path, similarity), similarity)

        try:
            result = cv2.matchTemplate(screen, tmpl, cv2.TM_CCOEFF_NORMED)
            loc = np.where(result >= similarity)
            if len(loc[0]) > 0:
                y, x = loc[0][0], loc[1][0]
                h, w = tmpl.shape[:2]
                return (x + w // 2, y + h // 2)
        except:
            pass
        return None

    def find(self, template_path, similarity=0.95):
        """Capture + find"""
        self.capture_screen()
        return self._find_in_screen(template_path, similarity)

    def exists(self, template_path, similarity=0.95):
        return self.find(template_path, similarity) is not None

    def exists_in_cache(self, template_path, similarity=0.95):
        """Check if template exists in already-captured screen"""
        return self._find_in_screen(template_path, similarity) is not None

    def _get_similarity_score(self, template_path):
        """Get max similarity score for template in cached screen"""
        if self._screen is None:
            return 0.0
        tmpl = self._get_template(template_path)
        if tmpl is None:
            return 0.0
        screen, tmpl = self._screen_for(tmpl)
        if screen is None:
            return 0.0
        try:
            result = cv2.matchTemplate(screen, tmpl, cv2.TM_CCOEFF_NORMED)
            return float(np.max(result))
        except:
            return 0.0

    def click(self, PSMRL, similarity=0.95):
        target = None
        if isinstance(PSMRL, str):
            if os.path.exists(PSMRL):
                target = self._find_in_screen(PSMRL, similarity)
                if target is None:
                    print(f"[{self.device_id}] Template not found: {PSMRL}")
        elif isinstance(PSMRL, tuple):
            target = PSMRL
            
        if target:
            x, y = target
            self.tap(x, y) # Use the improved tap method
            return True
        return False
    
    def _touch(self):
        """Return a live minitouch controller, or None to use ADB.

        Started lazily on the first tap and only attempted once - if the binary
        or the device says no, we quietly stay on ADB for the whole session.
        """
        if not config.get("minitouch", 0) or not TOUCH_HELPER_AVAILABLE:
            return None
        if self._minitouch is None and not self._minitouch_tried:
            with _minitouch_init_lock:
                if self._minitouch is None and not self._minitouch_tried:
                    self._minitouch_tried = True
                    self._minitouch = touch_helper.make_minitouch(
                        self.adb_cmd, self.device_id, log=print)
        ctrl = self._minitouch
        if ctrl is not None and ctrl.ok:
            # Taps are written in screenshot coordinates - keep minitouch scaled to them.
            if self._screen is not None:
                h, w = self._screen.shape[:2]
                ctrl.update_screen_size(w, h)
            return ctrl
        return None

    def tap(self, x, y):
        self.last_activity_time = time.time()
        """Direct tap without image search"""
        self._tap_count += 1   # lets check_floating_popups() tell "nothing fired" apart
        ctrl = self._touch()
        if ctrl is not None and ctrl.tap(int(x), int(y)):
            return
        dx, dy = self._dev_xy(x, y)
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "input", "tap",
                     str(dx), str(dy)])

    def type_text(self, text):
        self.last_activity_time = time.time()
        """Type text via ADB (for search box) - clears it first to avoid double typing"""
        # 1. Clear text (Move to end then send backspaces)
        self.adb_shell("input keyevent 123") # MOVE_END
        for _ in range(3):
            self.adb_shell("input keyevent 67 67 67 67 67 67 67 67 67 67") # 10 backspaces at once

        # 2. Type new text
        escaped = text.replace(" ", "%s").replace("'", "\\'").replace('"', '\\"')
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "input", "text", escaped])
        sleep(0.5) # Wait for UI to process text input

    # รูปไก่บี้ทุกแบบ - เพิ่มตัวใหม่ที่นี่ที่เดียว ทุกจุดที่เช็คใช้ลิสต์นี้ร่วมกัน
    KAIBY_IMAGES = ("img/kaiby.png", "img/kaiby1.png", "img/kaiby2.bmp")
    FIXKAIBYNEW_STEMS = ("img/fixkaibynew", "img/fixkaibynew1", "img/fixkaibynew2", "img/kaibyslowlv1")

    def _match_fixkaibynew_path(self, path, similarity=0.85):
        """เช็ครูป fixkaibynew* แบบสี (BGR); ถ้าตัว template มืด (mean < 25 เช่นหลอดไฟมืด)
        จะยืนยันความมืดของแพตช์บนจอ (mean <= 40) กันหลอนหลอดไฟสว่างหน้า Lobby ปกติ"""
        tmpl = self._get_template(path)
        if tmpl is None:
            return False
        screen, tmpl = self._screen_for(tmpl)
        if screen is None or screen.shape[0] < tmpl.shape[0] or screen.shape[1] < tmpl.shape[1]:
            return False
        sim = min(max(float(similarity), 0.85), 0.90)
        try:
            res = cv2.matchTemplate(screen, tmpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val < sim:
                return False
            if float(tmpl.mean()) < 25.0:
                h, w = tmpl.shape[:2]
                x, y = max_loc
                patch = screen[y:y + h, x:x + w]
                if float(patch.mean()) > 40.0:
                    return False
            return True
        except Exception:
            return False

    def _find_fixkaibynew(self, similarity=0.85):
        """เช็ค fixkaibynew / fixkaibynew1 / fixkaibynew2 (รองรับทั้ง .bmp และ .png) คืนชื่อไฟล์ที่เจอหรือ None"""
        for stem in self.FIXKAIBYNEW_STEMS:
            for ext in (".bmp", ".png"):
                path = stem + ext
                if self._get_template(path) is not None:
                    if self._match_fixkaibynew_path(path, similarity=similarity):
                        return os.path.basename(path)
                    break
        return None

    def find_kaiby(self, similarity=0.95):
        """คืนชื่อรูปไก่บี้ตัวแรกที่เจอบนจอที่จับไว้ (None = ไม่เจอ)

        คืนชื่อไฟล์กลับไปด้วย จะได้ log ได้ว่าเจอตัวไหน โดยไม่ต้องไล่เช็คซ้ำอีกรอบ
        """
        for path in self.KAIBY_IMAGES:
            if self.exists_in_cache(path, similarity=similarity):
                return os.path.basename(path)
        return self._find_fixkaibynew(similarity=similarity)

    def _log_pos_cache(self, every_sec=120):
        """Occasionally report how often the remembered positions are paying off."""
        if self._pos_mem is None or not self._pos_mem.enabled:
            return
        now = time.time()
        if now - getattr(self, "_pos_cache_logged_at", 0) < every_sec:
            return
        self._pos_cache_logged_at = now
        print(f"[{self.device_id}] {self._pos_mem.summary()}")

    # ป๊อปอัพเน็ตหลุดที่ต้องกดปิดให้ได้ ไม่ว่าบอทจะอยู่ลูปไหน
    # fixnet-tiket.png ถูกตัดออก: ไฟล์เดียวกับ fixnet.png เป๊ะ (md5 ตรงกัน) สแกนซ้ำเสียเวลาเปล่า
    NET_POPUPS = ("img/fixnet1.png", "img/fixnet.png")
    NET_POPUP_LIMIT = 10   # กดครบเท่านี้แล้วยังไม่หาย = เด้งแอปใหม่ ดีกว่าค้างรอเฉย ๆ

    def _match_score(self, template_path):
        """คะแนน match สูงสุดของรูปบนจอล่าสุด (0-1) - ไว้บอกใน log ว่า 'เกือบเจอ' หรือ 'ไม่เจอเลย'"""
        try:
            tmpl = self._get_template(template_path)
            if self._screen is None or tmpl is None:
                return 0.0
            screen, tmpl = self._screen_for(tmpl)
            if screen is None:
                return 0.0
            th, tw = tmpl.shape[:2]
            if screen.shape[0] < th or screen.shape[1] < tw:
                return 0.0
            res = cv2.matchTemplate(screen, tmpl, cv2.TM_CCOEFF_NORMED)
            return float(cv2.minMaxLoc(res)[1])
        except Exception:
            return 0.0

    # template ทุกรูปใน img/ ถูกตัดมาจากจอ 960x540 (เหมือน bot-tiket ที่บังคับ "ต้องเป็น 960x540")
    # เครื่องไหนตั้งความละเอียดอื่น ปุ่มบนจอจะใหญ่/เล็กกว่ารูป -> matchTemplate หาไม่เจอทั้งไฟล์
    BASE_W, BASE_H = 960, 540

    def _normalize_frame(self):
        """ย่อ/ขยายเฟรมให้เป็น 960x540 เสมอ แล้วจำอัตราส่วนไว้สเกลจุดกดกลับเป็นพิกัดจริง"""
        self._screen_ts = time.time()   # เวลาที่ได้เฟรมล่าสุด (monitor ใช้ดูว่าเฟรมค้างไหม)
        self._cap_timeouts = 0
        scr = self._screen
        if scr is None:
            self._tap_scale = (1.0, 1.0)
            return
        h, w = scr.shape[:2]
        if (w, h) == (self.BASE_W, self.BASE_H):
            self._tap_scale = (1.0, 1.0)
            return
        sx, sy = w / self.BASE_W, h / self.BASE_H
        if getattr(self, "_res_notice", None) != (w, h):
            self._res_notice = (w, h)
            print(f"[{self.device_id}] [SCREEN] จอ {w}x{h} ไม่ใช่ 960x540 -> ย่อภาพให้ตรง template "
                  f"และสเกลจุดกด x{sx:.2f}/x{sy:.2f} ให้อัตโนมัติ")
        self._screen = cv2.resize(scr, (self.BASE_W, self.BASE_H), interpolation=cv2.INTER_AREA)
        if getattr(self, "_screen_color", None) is not None:
            self._screen_color = cv2.resize(self._screen_color, (self.BASE_W, self.BASE_H), interpolation=cv2.INTER_AREA)
        self._tap_scale = (sx, sy)

    def _dev_xy(self, x, y):
        """พิกัดบนภาพ 960x540 -> พิกัดจริงบนเครื่อง (สำหรับ adb input tap/swipe)"""
        sx, sy = getattr(self, "_tap_scale", (1.0, 1.0))
        return int(round(x * sx)), int(round(y * sy))

    def _adb_tap(self, x, y):
        """กดด้วย adb shell input tap ตรง ๆ (ไม่ผ่าน minitouch) - เหมือน bot-tiket

        minitouch คืน True แค่ 'ส่งคำสั่งลง socket ได้' ไม่รู้ว่าสัมผัสถึงจอจริงไหม
        พอ minitouch ค้าง บอทจะคิดว่ากดแล้วทั้งที่ป๊อปอัพยังอยู่ (log: กดปิดให้แล้ว #3 แต่ไม่หาย)
        ป๊อปอัพเน็ตสำคัญเกินกว่าจะเสี่ยง จึงยิง input tap ตรง ๆ เสมอ
        """
        dx, dy = self._dev_xy(x, y)
        try:
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "input", "tap", str(dx), str(dy)], timeout=8)
            return True
        except Exception as e:
            print(f"[{self.device_id}] [NET] adb input tap ไม่สำเร็จ: {e}")
            return False

    def _adb_swipe(self, x1, y1, x2, y2, duration=650):
        """เลื่อนจอด้วย adb shell input swipe โดยแปลงพิกัด 960x540 -> ความละเอียดจริงของเครื่องเสมอ"""
        self.last_activity_time = time.time()
        dx1, dy1 = self._dev_xy(x1, y1)
        dx2, dy2 = self._dev_xy(x2, y2)
        try:
            self.adb_run([
                self.adb_cmd, "-s", self.device_id, "shell", "input", "swipe",
                str(dx1), str(dy1), str(dx2), str(dy2), str(int(duration)),
            ], timeout=10)
            return True
        except Exception as e:
            print(f"[{self.device_id}] adb input swipe ไม่สำเร็จ: {e}")
            return False

    # สเกลที่ monitor เบื้องหลังลองไล่ (เผื่อเกมวาด UI ใหญ่/เล็กกว่ารูปที่ตัดไว้ แม้จอจะ 960x540)
    NET_SCALES = (1.0, 1.33, 1.5, 0.75, 1.67, 0.67, 2.0, 0.5)
    # ป๊อปอัพที่ 'รูปตรวจจับ' กับ 'ปุ่มที่ต้องกด' เป็นคนละรูป: เจอตัวซ้าย -> หาแล้วกดตัวขวา
    NET_DETECT_THEN_TAP = (("img/fixnetv2.png", "img/fixnetv2ok.png"),)

    def _best_match(self, screen, path, similarity, scales):
        """คืน (score, cx, cy, scale) ที่ดีที่สุดของรูปบนจอ หรือ None ถ้าต่ำกว่า similarity"""
        tmpl0 = self._get_template(path)
        if tmpl0 is None:
            return None
        best = None
        for sc in scales:
            if sc == 1.0:
                tmpl = tmpl0
            else:
                tmpl = cv2.resize(tmpl0, None, fx=sc, fy=sc,
                                  interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_CUBIC)
            th, tw = tmpl.shape[:2]
            if screen.shape[0] < th or screen.shape[1] < tw:
                continue
            res = cv2.matchTemplate(screen, tmpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val >= similarity and (best is None or max_val > best[0]):
                best = (max_val, max_loc[0] + tw // 2, max_loc[1] + th // 2, sc)
        return best

    NET_RETRY_ROUNDS = 16   # เกิน 5 รอบจะสลับ Proxy (alert2-clear) และลองต่อสูงสุด 16 รอบก่อนเด้งแอป

    def _clear_net_popup_loop(self, first_hit, max_rounds=None):
        """กดป๊อปอัพเน็ตซ้ำ ๆ จนกว่าจะหายไปจากจอ (เน็ตสะดุด RETRY ครั้งเดียวมักไม่พอ)

        เรียกหลังจากกดครั้งแรกไปแล้ว: รอ -> จับจอใหม่ -> ยังเห็นอยู่ก็กดอีก วนจนหาย
        ถ้าเกิน 5 รอบ _maybe_rotate_on_net_popup จะสลับ Proxy (alert2-clear) ให้อัตโนมัติ"""
        rounds = 1
        limit = self.NET_RETRY_ROUNDS if max_rounds is None else max(1, int(max_rounds))
        while rounds < limit:
            if getattr(self, "_need_restart", False):
                return False
            sleep(2.0)
            if getattr(self, "_need_restart", False):
                return False
            try:
                self._raw_capture()
            except Exception:
                pass
            self._netpopup_last_click = 0          # ให้กดซ้ำได้ทันที ไม่ติด cooldown
            hit = self._dismiss_net_popup(self._screen, scales=(getattr(self, "_net_scale", 1.0),))
            if not hit:
                if not getattr(self, "_need_restart", False):
                    print(f"[{self.device_id}] [NET] {first_hit} หายแล้วหลังกด {rounds} ครั้ง")
                return not getattr(self, "_need_restart", False)
            rounds += 1
        print(f"[{self.device_id}] [NET] กด {first_hit} ไป {rounds} ครั้งแล้วยังไม่หาย - ปล่อยให้รอบถัดไป/monitor เก็บต่อ")
        return False

    def _dismiss_net_popup(self, screen, similarity=0.8, scales=None):
        """หาป๊อปอัพเน็ต (RETRY / PLAY / network-OK) บนจอที่ให้มาแล้วกดปิด - คืนชื่อรูปที่กด หรือ None

        กดด้วย adb input tap ตรง ๆ เสมอ (ไม่ผ่าน minitouch) เหมือน bot-tiket
        scales=None       -> ใช้สเกลที่เคยเจอ (เริ่ม 1.0) ราคาถูก เรียกได้ทุกครั้งที่จับจอ
        scales=NET_SCALES -> ไล่ทุกสเกล (monitor เบื้องหลังใช้) เจอสเกลไหนจำไว้ให้รอบต่อไป
        คะแนนไม่ถึง similarity แต่ >= NET_SIM_GREEN และกรอบนั้นเป็นปุ่มเขียวจริง -> นับว่าเจอ (ทนรูปเพี้ยนเล็กน้อย)
        """
        if screen is None:
            return None
        if scales is None:
            scales = (getattr(self, "_net_scale", 1.0),)
        hit = None    # (score, path_to_report, cx, cy, scale)
        for path in self._net_popup_paths():
            b = self._best_match_any(screen, path, scales)
            if not b:
                continue
            score, cx, cy, sc, tw, th = b
            if score >= similarity or (score >= self.NET_SIM_GREEN and self._is_green_button(cx, cy, tw, th)):
                if hit is None or score > hit[0]:
                    hit = (score, path, cx, cy, sc)
        if hit is None:
            for detect, target in self.NET_DETECT_THEN_TAP:
                d = self._best_match(screen, detect, similarity, scales)
                if not d:
                    continue
                t = self._best_match(screen, target, similarity, (d[3],))
                if t:
                    hit = (t[0], target, t[1], t[2], t[3])
                else:
                    print(f"[{self.device_id}] [NET] เจอ {os.path.basename(detect)} แต่ยังไม่เห็นปุ่ม {os.path.basename(target)} - รอเฟรมถัดไป")
                break
        if hit is None:
            return None
        score, path, cx, cy, sc = hit
        now = time.time()
        if now - getattr(self, "_netpopup_last_click", 0) < 1.0:
            return None          # เพิ่งกดไป รอป๊อปอัพหายก่อน ไม่กดรัว (cooldown 1 วิ)
        self._netpopup_last_click = now
        if sc != getattr(self, "_net_scale", None):
            if getattr(self, "_net_scale", None) is not None or sc != 1.0:
                print(f"[{self.device_id}] [NET] ป๊อปอัพเน็ตบนเครื่องนี้สเกล x{sc:.2f} ของรูป - จำไว้ใช้ทุกครั้ง")
            self._net_scale = sc   # จำเสมอ (รวม 1.0) monitor จะได้เลิกกวาดทุกสเกลทุกรอบ
        # fixnet1 บนจอที่ต่อ VPN -> ไม่กด RETRY: ปิดเกม + เปลี่ยน IP ทันที + เปิดเกมใหม่ (config "wg_fixnet1_switch")
        if (os.path.basename(path) in ("fixnet1.png", "fixnet.png") and int(config.get("wg_fixnet1_switch", 1) or 0)
                and self._wg_request_net_recover("fixnet1", switch_now=True)):
            return os.path.basename(path)
        # จงใจไม่ให้การกดนี้นับเป็น activity (เหมือน bot-tiket): ถ้าเน็ตหลุดวนไม่จบ
        # ตัวจับเวลากันค้าง 500 วิ จะได้ยังทำงานและเด้งไปไฟล์ถัดไปเอง
        # เรียกสลับ Proxy ก่อนกด RETRY เสมอ เพื่อไม่ให้ drop_active ไปฆ่า socket ที่ RETRY เพิ่งยิงออกไป!
        did_hard = self._maybe_rotate_on_net_popup("fixnet")
        if getattr(self, "_need_restart", False):
            return os.path.basename(path)
        if did_hard:
            time.sleep(0.35)
        self._adb_tap(cx, cy)
        print(f"[{self.device_id}] [NET] พบ {os.path.basename(path)} (score {score:.2f}, x{sc:.2f}) -> adb tap ทันที ({cx}, {cy})")
        return os.path.basename(path)

    def _popup_monitor_loop(self):
        """Background thread to monitor fixnetv3.png - reuses main thread's screen to save CPU"""
        while self._running:
            self._log_pos_cache()
            try:
                if getattr(self, "_hung_restarting", False) or getattr(self, "_pause_monitor_cap", False):
                    time.sleep(2)
                    continue
                # Reuse the main thread's last captured screen instead of doing a separate screencap
                # thread หลักตาย/ค้างในคำสั่งยาว -> เฟรมไม่ขยับ monitor จับจอเองจะได้ยังเห็นป๊อปอัพ
                if time.time() - getattr(self, "_screen_ts", 0) > 5 and not getattr(self, "_in_net_check", False):
                    self._in_net_check = True
                    try:
                        self._raw_capture()
                    except Exception:
                        pass
                    finally:
                        self._in_net_check = False
                mon_screen = self._screen
                if mon_screen is not None:
                    # fixnet1/fixnet/fixplay (NET_POPUPS): กดปิดจากตรงนี้ด้วย เพราะลูปรอส่วนใหญ่ไม่ได้
                    # เรียก check_floating_popups() เอง
                    # ถือ _in_net_check ไว้ระหว่างทำ - thread หลักกำลังเคลียร์อยู่ก็ข้ามรอบนี้
                    # (ไม่งั้นสองฝั่งกดซ้ำ/รอปุ่มต่อท้ายซ้อนกัน)
                    hit = None
                    skipped = getattr(self, "_in_net_check", False)
                    if not skipped:
                        self._in_net_check = True
                        try:
                            # ยังไม่เคยเจอ = กวาดทุกสเกลทุกรอบ / รู้สเกลของเครื่องแล้ว = เช็คสเกลนั้น
                            # และกวาดทุกสเกลซ้ำทุกรอบที่ 5 (~15 วิ) เผื่อเกมเปลี่ยนขนาด UI
                            self._mon_round = getattr(self, "_mon_round", 0) + 1
                            learned = getattr(self, "_net_scale", None)
                            sweep = self.NET_SCALES if (learned is None or self._mon_round % 5 == 0) else (learned,)
                            hit = self._dismiss_net_popup(mon_screen, scales=sweep)
                            if hit:
                                self._clear_net_popup_loop(hit)   # กดซ้ำจนหาย (แล้วรอกดปุ่มต่อท้ายถ้ามี)
                        finally:
                            self._in_net_check = False
                    if hit:
                        self._netpopup_count = getattr(self, "_netpopup_count", 0) + 1
                        self._netpopup_last_seen_ts = time.time()
                        print(f"[{self.device_id}] [MONITOR] {hit} เด้ง (#{self._netpopup_count}) - กดปิดให้แล้ว")
                        if self._netpopup_count >= self.NET_POPUP_LIMIT:
                            print(f"[{self.device_id}] [MONITOR] {hit} กดไป {self.NET_POPUP_LIMIT} ครั้งแล้วยังไม่หาย - เด้งแอปใหม่")
                            self._need_restart = True
                            self._need_tproxy_repair = True
                            self._proxy_had_fail = True
                            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell",
                                          "am", "force-stop", "com.linecorp.LGRGS"])
                            self._netpopup_count = 0
                        # กดปิดป๊อปอัพจากเฟรม mon_screen ไปแล้ว -> ข้ามเช็ค fixnetv3 บนภาพเก่านี้ (กันนับ streak เบิ้ล + กดซ้ำตอนป๊อปอัพหายแล้ว)
                        time.sleep(3)
                        continue
                    elif not skipped and getattr(self, "_netpopup_count", 0):
                        # รอให้เงียบเกิน 25 วิค่อยรีเซ็ตตัวนับ (ไม่งั้นตอนป๊อปอัพหาย 3 วิแล้วเด้งใหม่จะวน #1 ตลอดกาล)
                        if time.time() - getattr(self, "_netpopup_last_seen_ts", 0.0) > 25.0:
                            self._netpopup_count = 0

                    tmpl = self._get_template("img/fixnetv3.png")
                    if tmpl is not None:
                        res = cv2.matchTemplate(mon_screen, tmpl, cv2.TM_CCOEFF_NORMED)
                        _, max_val, _, _ = cv2.minMaxLoc(res)
                        
                        if max_val >= 0.8:
                            self._fixnetv3_count += 1
                            print(f"[{self.device_id}] [MONITOR] fixnetv3.png detected (#{self._fixnetv3_count})! Tapping (472, 361)...")
                            did_hard_v3 = self._maybe_rotate_on_net_popup("fixnetv3")
                            if not getattr(self, "_need_restart", False):
                                if did_hard_v3:
                                    time.sleep(0.15)
                                self._adb_tap(472, 361)   # ป๊อปอัพเน็ต: กดผ่าน adb ตรง ๆ เหมือน bot-tiket
                            
                            if self._fixnetv3_count >= 8:
                                print(f"[{self.device_id}] [MONITOR] fixnetv3.png persists after 8 clicks! Force-stopping app...")
                                self._need_restart = True
                                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                                self._fixnetv3_count = 0
                        else:
                            if self._fixnetv3_count > 0:
                                self._fixnetv3_count = 0
                
            except Exception:
                pass
            time.sleep(3)  # Check every 3 seconds (lighter than 2.5)

    def swipe(self, x1, y1, x2, y2, duration=300):
        self.last_activity_time = time.time()
        ctrl = self._touch()
        if ctrl is not None and ctrl.swipe(int(x1), int(y1), int(x2), int(y2), duration):
            return
        (x1, y1), (x2, y2) = self._dev_xy(x1, y1), self._dev_xy(x2, y2)
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "input", "swipe",
                     str(x1), str(y1), str(x2), str(y2), str(duration)])

    def check_black_screen(self):
        """Check if screen is mostly black (>80% black pixels) using persistence (15s)"""
        if self._screen is None:
            return False 
            
        try:
            # Thresholding to find black pixels (brightness < 50)
            _, thresh = cv2.threshold(self._screen, 50, 255, cv2.THRESH_BINARY_INV)
            num_black = cv2.countNonZero(thresh)
            total = self._screen.shape[0] * self._screen.shape[1]
            black_ratio = num_black / total
            is_black_now = black_ratio > 0.85
        except:
            is_black_now = False

        if not is_black_now:
            self._black_start_time = None
            return False
            
        if not hasattr(self, '_black_start_time') or self._black_start_time is None:
            self._black_start_time = time.time()
            return False
            
        duration = time.time() - self._black_start_time
        if duration >= 10:
            print(f"[{self.device_id}] STUCK/BLACK screen persisted for {duration:.1f}s. Triggering recovery...")
            self._black_start_time = None 
            return True
            
        return False

    def check_floating_popups(self):
        """
        Check and click floating popups (checkline / fixnetv2 / fixplay / fixnet1).
        เจอก็กด วนเช็คซ้ำจนกว่าจะไม่เจอ popup ใดๆ
        ทำงานทุกรอบ capture_screen() คลุมทั้งไฟล์

        เช็คซ้ำบนภาพเดิมไม่ได้อะไรเพิ่ม (matchTemplate ให้ผลเดิมเป๊ะ) — ปกติรอบนึง
        โดนเรียก 2 ครั้ง (ในลูป 1 + ใน check_error_images อีก 1) = สแกนทิ้งฟรี
        เลยจำไว้ว่าเฟรมไหนเช็คจนจบแล้วไม่เจออะไร แล้วข้ามรอบซ้ำของเฟรมนั้น
        """
        gen_at_entry = self._screen_gen
        if self._popups_clean_gen == gen_at_entry:
            return

        # Time throttle. These popups sit on screen until something dismisses them,
        # so sampling a few times a second is as good as sampling every frame - it
        # only delays the click by at most SCAN_INTERVAL. Set scan_interval to 0 in
        # the config to restore the old scan-every-frame behaviour.
        now = time.time()
        if self.SCAN_INTERVAL > 0 and (now - self._last_popup_scan) < self.SCAN_INTERVAL:
            return
        self._last_popup_scan = now
        taps_at_entry = self._tap_count

        # หลบไก่บี้ (kaibyskip=1): เจอ fixkaibynew / fixkaibynew1 / fixkaibynew2 จุดไหนก็ตามระหว่าง login/ทำงาน -> ปิดแอพ + ส่งไป kaiby/ + เริ่ม ID ใหม่ทันที
        if config.get("kaibyskip", 0) == 1 and getattr(self, "_in_main_login", False):
            _fk_hit = self._find_fixkaibynew(similarity=0.85)
            if _fk_hit:
                raise KaibyDetectedError(f"พบ {_fk_hit} (หลบไก่บี้)")

        # checkline.png: Full original flow (synced with ranger-gear.py)
        if self.exists_in_cache("img/checkline.png", similarity=0.8):
            now = time.time()
            if now < getattr(self, "_checkline_cooldown_until", 0):
                self._popups_clean_gen = gen_at_entry
                return

            print(f"[{self.device_id}] [POPUP] checkline.png detected! Running full sequence...")
            self.click("img/checkline.png", similarity=0.8)
            sleep(0.5)

            # 1. Wait + CLICK check-l1.png
            start_l1 = time.time()
            while time.time() - start_l1 < 60:
                self._raw_capture()
                if self.exists_in_cache("img/check-l1.png", similarity=0.85):
                    print(f"[{self.device_id}] [POPUP] Found + click check-l1.png")
                    self.click("img/check-l1.png", similarity=0.85)
                    break
                sleep(0.3)

            # 2. Tap 4 checkbox coords (y=133 เดิมโดน X ปิด, แก้เป็น 207)
            # ระยะ 72px: Agreement(207), Privacy(279), LINE_GAME(351), Note(423)
            print(f"[{self.device_id}] [POPUP] Tapping 4 checkboxes (932,207), (930,279), (928,351), (928,423)...")
            self.tap(932, 207)   # Agreement Regarding Use
            sleep(0.5)
            self.tap(930, 279)   # Privacy Policy
            sleep(0.5)
            self.tap(928, 351)   # LINE GAME Services
            sleep(0.5)
            self.tap(928, 423)   # Note
            sleep(0.5)

            # 3. Wait + CLICK check-l4.png
            start_l4 = time.time()
            clicked_l4 = False
            while time.time() - start_l4 < 30:
                self._raw_capture()
                if self.exists_in_cache("img/check-l4.png", similarity=0.8):
                    print(f"[{self.device_id}] [POPUP] Found + click check-l4.png")
                    self.click("img/check-l4.png", similarity=0.8)
                    clicked_l4 = True
                    break
                sleep(0.3)

            # 3b. Fallback: Agree button tap if check-l4 missing
            if not clicked_l4 and self.exists_in_cache("img/checkline.png", similarity=0.8):
                print(f"[{self.device_id}] [POPUP] check-l4 not found; tapping Agree at (430,475)...")
                self.tap(430, 475)
                sleep(0.5)

            # 4. Wait + CLICK check-ok1.png
            for _ in range(60):
                self._raw_capture()
                if self.exists_in_cache("img/check-ok1.png", similarity=0.8):
                    print(f"[{self.device_id}] [POPUP] Found + click check-ok1.png - DONE")
                    self.click("img/check-ok1.png", similarity=0.8)
                    sleep(0.3)
                    break
                sleep(0.3)

            # 5. Wait for popup to clear + cooldown
            settled_deadline = time.time() + 15
            settled = False
            while time.time() < settled_deadline:
                self._raw_capture()
                if not self.exists_in_cache("img/checkline.png", similarity=0.8):
                    settled = True
                    break
                sleep(0.3)

            self._checkline_cooldown_until = time.time() + (3 if settled else 15)
            print(f"[{self.device_id}] [POPUP] Checkline settled!" if settled
                  else f"[{self.device_id}] [POPUP] Checkline still visible; cooldown 15s")
            self._popups_clean_gen = gen_at_entry
            return

        # fixnew5.png: evolution/Special Stages tutorial banner - เจอที่ไหนกดที่นั้น
        # (lv80+ ค้าง lobby ตอนไหนก็ได้ ต้องสแกนตลอด ไม่ใช่แค่ใน tut-skip helper)
        # template เป็น text crop lowres -> multi-scale + similarity 0.65 กัน scale/aa variance
        if self._screen is not None and not getattr(self, "_in_auto_cap", False):
            _fn5 = self._best_match_any(self._screen, "img/fixnew5.png", self.NET_SCALES)
            if _fn5 is not None:
                _fs, _fx, _fy, _fsc, _, _ = _fn5
                if _fs >= 0.65:
                    print(f"[{self.device_id}] [POPUP] fixnew5.png (evolution) score {_fs:.2f} x{_fsc:.2f} -> adb tap ({_fx},{_fy})")
                    self._adb_tap(_fx, _fy)
                    sleep(0.5)
                    self._popups_clean_gen = gen_at_entry
                    return

        # fixnetv2.png: เจอก็กด แล้วรอกด fixnetv2ok.png - + trigger host rotator ให้สลับ IP
        if self.exists_in_cache("img/fixnetv2.png", similarity=0.8):
            print(f"[{self.device_id}] [POPUP] fixnetv2.png detected, clicking...")
            self._maybe_rotate_on_net_popup("fixnetv2")
            self.click("img/fixnetv2.png", similarity=0.8)
            sleep(0.5)
            self._raw_capture()
            if self.exists_in_cache("img/fixnetv2ok.png", similarity=0.8):
                self.click("img/fixnetv2ok.png", similarity=0.8)
                sleep(0.3)
            return

        # fixnet.png / fixnet1.png / fixplay.png: รวมส่งผ่าน path เดียว (_dismiss_net_popup + _clear_net_popup_loop)
        # ป้องกันคลิกซ้ำซ้อน/นับ streak เบิ้ลระหว่าง check_floating_popups กับ _raw_capture/_popup_monitor_loop
        if ((self.exists_in_cache("img/fixplay.png", similarity=0.8)
             or self.exists_in_cache("img/fixnet.png", similarity=0.8)
             or self.exists_in_cache("img/fixnet1.png", similarity=0.8))
                and not getattr(self, "_in_net_check", False)):
            self._in_net_check = True
            try:
                self._netpopup_last_click = 0
                _hit = self._dismiss_net_popup(self._screen)
                if _hit:
                    self._clear_net_popup_loop(_hit)
            finally:
                self._in_net_check = False

        # fixface.bmp: จอสแกนหน้า/ยืนยันตัวตน - กด BACK 1 ครั้งถอยออก (ห้ามกดบนจอ)
        if self.exists_in_cache("img/fixface.bmp", similarity=0.8):
            print(f"[{self.device_id}] [POPUP] fixface.bmp detected, pressing BACK once...")
            self.adb_shell("input keyevent 4")
            sleep(1.0)
            self._raw_capture()

        if self.exists_in_cache("img/fixaccep.png", similarity=0.78):
            print(f"[{self.device_id}] [POPUP] fixaccep.png detected, clicking...")
            self.click("img/fixaccep.png", similarity=0.78)
            sleep(0.4)
            self._raw_capture()
        elif self._screen_color is not None:
            _acc_pts = ImgSearchADB(self._screen_color, "img/fixaccep.png", threshold=0.8)
            if _acc_pts:
                print(f"[{self.device_id}] [POPUP] fixaccep.png detected (color) at {_acc_pts[0]}, clicking...")
                self.tap(_acc_pts[0][0], _acc_pts[0][1])
                sleep(0.4)
                self._raw_capture()

        # login-sos1 (SOS popup "Wait! An SOS signal..."): เจอทุกที่กดทันที แล้วรัน sequence
        # (login-sos2/sos3/ESC/sos4/new5/ESC) - popup อาจเด้งนอก _login_kaiby_flow
        # sim 0.7 (เดิม 0.8) - template เล็ก 56x22 กันตัวหนังสือซ้อนป๊อปอัพอื่นทำ false negative
        _sos_sim = float(config.get("login_kaiby_sos_sim", 0.7))
        if self.exists_in_cache(self._login_kaiby_img("img/login-kaiby/login-raid/login-sos1.bmp"), similarity=_sos_sim):
            print(f"[{self.device_id}] [POPUP] login-sos1 detected (sim>={_sos_sim}) - running SOS sequence...")
            try:
                self._login_kaiby_sos_sequence(tag="[POPUP-SOS]")
            except Exception as _e:
                print(f"[{self.device_id}] [POPUP] SOS sequence error: {_e}")
            self._raw_capture()

        # fixnewgacha / fixgems popup (ป๊อปอัพเพชรม่วง "Not enough gems"): เจอที่ไหนก็กด
        # หา fixgems1 (ปุ่ม OK) ก่อน - ไม่เจอค่อย fallback (476,394) - วนสูงสุด 5 รอบ
        if (self.exists_in_cache("img/fixnewgacha.png", similarity=0.8)
                or self.exists_in_cache("img/fixgems.png", similarity=0.8)):
            print(f"[{self.device_id}] [POPUP] fixnewgacha/fixgems detected - clearing...")
            for _try in range(5):
                _ok_pos = self._find_in_screen("img/fixgems1.png", 0.8)
                if _ok_pos:
                    print(f"[{self.device_id}] [POPUP] fixnewgacha - กด fixgems1 ({_ok_pos[0]},{_ok_pos[1]}) [try {_try+1}/5]")
                    self.tap(_ok_pos[0], _ok_pos[1])
                else:
                    print(f"[{self.device_id}] [POPUP] fixnewgacha - fallback tap (476,394) [try {_try+1}/5]")
                    self.tap(476, 394)
                sleep(1)
                self._raw_capture()
                if not (self.exists_in_cache("img/fixnewgacha.png", similarity=0.8)
                        or self.exists_in_cache("img/fixgems.png", similarity=0.8)):
                    print(f"[{self.device_id}] [POPUP] fixnewgacha - หายแล้วหลังกด {_try+1} ครั้ง")
                    break

        # fixlevel1.bmp (LEVEL UP): หาลอยตลอด — ถ้าเจอค้างเกิน 10 วิ ให้กด fixlevel2.bmp รัว ๆ จนกว่า fixlevel1.bmp จะหาย แล้วค่อยไปทำงานต่อ
        if os.path.exists("img/fixlevel1.bmp") and self.exists_in_cache("img/fixlevel1.bmp", similarity=0.8):
            _fl_t0 = getattr(self, "_popups_fixlevel1_start", None)
            _fl_wait = float(config.get("fixlevel1_timeout_sec", 10) or 10)
            if _fl_t0 is None:
                self._popups_fixlevel1_start = time.time()
                print(f"[{self.device_id}] [POPUP] พบ fixlevel1.bmp - จับเวลา {_fl_wait:.0f} วิ...")
            elif time.time() - _fl_t0 >= _fl_wait:
                print(f"[{self.device_id}] [POPUP] ⚠️ fixlevel1.bmp ค้างเกิน {_fl_wait:.0f} วิ! กด fixlevel2.bmp รัวๆ จนกว่าจะหาย...")
                _fl_clicks = 0
                _fl_last_pos = None
                _fl_deadline = time.time() + float(config.get("fixlevel2_spam_max_sec", 30) or 30)
                while getattr(self, "_running", True) and time.time() < _fl_deadline:
                    _fl2_pos = None
                    if self._screen_color is not None and os.path.exists("img/fixlevel2.bmp"):
                        _pts = ImgSearchADB(self._screen_color, "img/fixlevel2.bmp", threshold=0.80)
                        if _pts:
                            _fl2_pos = _pts[0]
                    if not _fl2_pos and os.path.exists("img/fixlevel2.bmp"):
                        _fl2_pos = self._find_in_screen("img/fixlevel2.bmp", 0.78)
                        if not _fl2_pos and self._screen is not None:
                            _bm = self._best_match_any(self._screen, "img/fixlevel2.bmp", self.NET_SCALES)
                            if _bm and _bm[0] >= 0.72:
                                _fl2_pos = (_bm[1], _bm[2])
                    if _fl2_pos:
                        _fl_last_pos = _fl2_pos
                    _tap_pos = _fl2_pos or _fl_last_pos
                    if _tap_pos:
                        _fl_clicks += 1
                        self.tap(_tap_pos[0], _tap_pos[1])
                    sleep(0.2)
                    self._raw_capture()
                    if not self.exists_in_cache("img/fixlevel1.bmp", similarity=0.8):
                        print(f"[{self.device_id}] [POPUP] fixlevel1.bmp หายแล้วหลังกด fixlevel2.bmp {_fl_clicks} ครั้ง -> ทำงานต่อ")
                        break
                self._popups_fixlevel1_start = None
        else:
            self._popups_fixlevel1_start = None

        # fixnetv3.png: Global Network Popup Check (Special coordinates 472, 361)
        if self.exists_in_cache("img/fixnetv3.png", similarity=0.8):
            self._fixnetv3_count += 1
            print(f"[{self.device_id}] [POPUP] fixnetv3.png detected (#{self._fixnetv3_count})! Tapping (472, 361)...")
            self._maybe_rotate_on_net_popup("fixnetv3")
            self._adb_tap(472, 361)   # ป๊อปอัพเน็ต: กดผ่าน adb ตรง ๆ เหมือน bot-tiket
            sleep(0.5)
            
            if self._fixnetv3_count >= 8:
                print(f"[{self.device_id}] [POPUP] fixnetv3.png persists after 8 clicks! Force-stopping app...")
                self._need_restart = True
                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                self._fixnetv3_count = 0
        else:
            # We don't reset here necessarily because multiple popups might be checked
            pass

        # Mark this frame popup-free ONLY if the pass did nothing at all: no new
        # frame AND no input sent. Every popup branch above taps or clicks, so a
        # tap counter is a reliable "something fired" signal - checking the frame
        # generation alone is not (some branches click without re-capturing).
        if self._screen_gen == gen_at_entry and self._tap_count == taps_at_entry:
            self._popups_clean_gen = gen_at_entry

    def _wait_if_restarting(self):
        """ถ้าจอกำลังถูกสั่งรีสตาร์ทจากอีก thread ให้หยุดรอจนบูตกลับมาพร้อมก่อน ไม่ยิง adb/inject ชน"""
        if not getattr(self, "_hung_restarting", False):
            return False
        ev = getattr(self, "_hung_done_event", None)
        if ev is not None:
            print(f"[{self.device_id}] [HUNG] จอกำลังรีสตาร์ท - รอให้บูตเสร็จก่อนทำงานต่อ...")
            ev.wait(timeout=float(config.get("hung_boot_wait", 120)) + 45)
        return True

    def _raw_capture(self):
        """Capture screen WITHOUT triggering popup checks (ป้องกันวนซ้อน)"""
        if getattr(self, "_hung_restarting", False):
            return
        try:
            kwargs = {}
            if os.name == 'nt':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            _cap_lock = getattr(self, "_cap_lock", None)
            _ctx = _cap_lock if _cap_lock is not None else contextlib.nullcontext()
            _sc_timeout = float(config.get("screencap_timeout", 20))
            with _ctx:
                if getattr(self, "_hung_restarting", False):
                    return
                _ipc_st = self._try_mumu_ipc_capture()
                if _ipc_st is not True:
                    result = subprocess.run(
                        [self.adb_cmd, "-s", self.device_id, "exec-out", "screencap"] + (["-p"] if int(config.get("screencap_png", 0) or 0) else []),
                        capture_output=True, timeout=_sc_timeout, **kwargs
                    )
                    if result.returncode == 0 and len(result.stdout) > 100:
                        if not self._decode_raw_screencap(result.stdout):
                            img_array = np.frombuffer(result.stdout, np.uint8)
                            self._screen = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)
                            self._screen_raw_png = result.stdout
                            self._screen_rgba = None
                            self._screen_color = cv2.imdecode(img_array, cv2.IMREAD_COLOR)
                    else:
                        with open(self.filename, "wb") as f:
                            f.write(result.stdout)
                        self._screen = cv2.imread(self.filename, 0)
                        self._screen_raw_png = None
                        self._screen_rgba = None
                        self._screen_color = cv2.imread(self.filename, cv2.IMREAD_COLOR)
                    if _ipc_st == "need_verify":
                        self._verify_mumu_ipc_after_adb()
                self._normalize_frame()   # ให้เฟรมเป็น 960x540 เสมอ (template ทุกรูปตัดจากขนาดนี้)
                self._screen_gen += 1
            # เช็คป๊อปอัพเน็ตทุก net_check_every ภาพ (default 3 แบบเดิม) - ทุกเฟรม x 15 จอ กิน CPU หนัก
            self._net_cap_n = getattr(self, "_net_cap_n", 0) + 1
            if self._net_cap_n % max(1, int(config.get("net_check_every", 3) or 1)) == 0 and not getattr(self, "_in_net_check", False):
                self._in_net_check = True
                try:
                    _hit = self._dismiss_net_popup(self._screen)
                    if _hit:
                        self._clear_net_popup_loop(_hit)   # กดซ้ำจนกว่าป๊อปอัพจะหาย แล้วค่อยคืนภาพให้ผู้เรียก
                finally:
                    self._in_net_check = False
        except Exception as e:
            if getattr(self, "_hung_restarting", False):
                return
            print(f"[{self.device_id}] Raw capture error: {e}")
            if "timed out" in str(e):
                self._adb_slow_until = time.time() + float(config.get("adb_backoff_sec", 60))
                _hung_timeout_seen[self.device_id] = time.time()
                self._cap_timeouts = getattr(self, "_cap_timeouts", 0) + 1
                if self._cap_timeouts >= int(config.get("hung_restart_after", 6)):
                    self._cap_timeouts = 0
                    self._restart_hung_instance()

    def _restart_hung_instance(self):
        """จอค้าง (adb screencap/push timeout ติดกัน) -> สั่ง MuMu รีสตาร์ทจอนี้ แล้วรอบูตกลับมา
        เดิมบอทวนรอ timeout ไม่จบ จอนั้นทำงานไม่ได้จนกว่าจะปิดเปิดเอง (config hung_restart_after=0 ปิด)"""
        if not int(config.get("hung_restart_after", 6) or 0):
            return
        if getattr(self, "_hung_restarting", False):
            self._wait_if_restarting()
            return
        global _hung_last_restart
        now = time.time()
        if now - getattr(self, "_hung_restart_t", 0) < float(config.get("hung_device_cooldown", 600)):
            return                                # จอนี้เพิ่งรีไป (รวมช่วงกำลังบูต) - ยังไม่รีซ้ำ
        # หลายจอ timeout พร้อมกัน = เครื่องโหลดหนัก/adb แย่งกัน ไม่ใช่จอค้าง -> รีสตาร์ทยิ่งทำให้หนักขึ้น ไม่รี
        _busy = sum(1 for t in list(_hung_timeout_seen.values()) if now - t < 60)
        if _busy >= int(config.get("hung_overload_devices", 3)):
            print(f"[{self.device_id}] [HUNG] {_busy} จอ timeout พร้อมกัน = เครื่องโหลดหนัก ไม่รีสตาร์ทจอ")
            return
        # ทั้งเครื่องรีสตาร์ทได้ทีละจอ และเว้นระยะ hung_global_gap (default 180s)
        with _hung_lock:
            if now - _hung_last_restart < float(config.get("hung_global_gap", 180)):
                print(f"[{self.device_id}] [HUNG] เพิ่งรีสตาร์ทจออื่นไป - รอคิวก่อน")
                return
            _hung_last_restart = now
        self._hung_restart_t = now
        self._close_mumu_ipc(retry_delay=30.0)
        idx = None
        try:
            if self.device_id.startswith("emulator-"):
                idx = (int(self.device_id.split("-")[1]) - 5554) // 2
            else:
                port = int(self.device_id.rsplit(":", 1)[1])
                if port >= 16384:
                    idx = (port - 16384) // 32
                elif 5555 <= port <= 5755:   # ชื่อจอแบบ PES 127.0.0.1:55xx -> จอ #(port-5555)/2 (เท่ากับ emulator-(port-1))
                    idx = (port - 5555) // 2
        except Exception:
            idx = None
        mgr = find_mumu_manager()
        if idx is None or idx < 0 or not mgr:
            print(f"[{self.device_id}] [HUNG] จอค้าง แต่หาเลขจอ/MuMuManager ไม่ได้ - รีสตาร์ทเองไม่ได้")
            return
        ev = getattr(self, "_hung_done_event", None)
        if ev is None:
            ev = threading.Event()
            self._hung_done_event = ev
        self._hung_restarting = True
        self._pause_monitor_cap = True
        ev.clear()
        try:
            print(f"[{self.device_id}] [HUNG] จอค้าง (adb timeout ติดกัน) - สั่ง MuMu รีสตาร์ทจอ #{idx}...")
            try:
                _mumu_run_v(mgr, "control", idx, "restart", timeout=120)
            except Exception as e:
                print(f"[{self.device_id}] [HUNG] สั่งรีสตาร์ทไม่สำเร็จ: {e}")
                return
            self.last_activity_time = time.time()
            deadline = time.time() + float(config.get("hung_boot_wait", 120))
            while time.time() < deadline:
                _real_sleep(5)
                try:
                    if not self.device_id.startswith("emulator-"):
                        self.adb_run([self.adb_cmd, "connect", self.device_id], timeout=8)
                    r = self.adb_shell("getprop sys.boot_completed", timeout=8)
                    if b"1" in (r.stdout or b""):
                        print(f"[{self.device_id}] [HUNG] จอบูตเสร็จแล้ว - รอระบบจอ (screencap) พร้อม...")
                        _real_sleep(5)
                        for _ in range(4):
                            try:
                                _sc = self.adb_run(
                                    [self.adb_cmd, "-s", self.device_id, "exec-out", "screencap"],
                                    timeout=12
                                )
                                if _sc.returncode == 0 and len(_sc.stdout or b"") > 100:
                                    break
                            except Exception:
                                pass
                            _real_sleep(3)
                        print(f"[{self.device_id}] [HUNG] จอกลับมาแล้ว - ทำงานต่อ")
                        self._wg_conf_applied = None      # VPN หายไปกับการรีสตาร์ท -> open_app ต่อใหม่
                        self._wg_conf_written = None
                        self._cap_timeouts = 0
                        self._cap_fail = 0
                        self._screen_ts = time.time()
                        _PUT_FAIL_STREAK[self.device_id] = 0
                        self.last_activity_time = time.time()
                        return
                except Exception:
                    pass
            print(f"[{self.device_id}] [HUNG] รอจอบูตเกิน {config.get('hung_boot_wait', 120)} วิ - ไปต่อ")
        finally:
            self._hung_restarting = False
            ev.set()

    def _app_is_gone(self):
        """True when the game process is not running.

        Uses `pidof`, which needs a fresh adb process, so it is rate-limited to
        one call per PIDOF_INTERVAL seconds. Between calls it reports the last
        known answer rather than guessing, so a crash is spotted within one
        interval instead of on every single frame.
        """
        now = time.time()
        if (now - self._last_pidof_check) < self.PIDOF_INTERVAL:
            return self._app_gone_cached
        self._last_pidof_check = now
        try:
            kwargs = {}
            if os.name == 'nt':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            pid_result = subprocess.run(
                [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                capture_output=True, text=True, timeout=5, **kwargs
            )
            _gone_now = not pid_result.stdout.strip()
        except Exception:
            _gone_now = False   # can't tell -> assume alive
        # ยืนยัน 2 รอบติดกัน ก่อนปล่อย True (กัน adb hiccup false positive)
        if _gone_now:
            self._app_gone_streak = getattr(self, "_app_gone_streak", 0) + 1
            if self._app_gone_streak >= 2:
                self._app_gone_cached = True
            else:
                self._app_gone_cached = False
        else:
            self._app_gone_streak = 0
            self._app_gone_cached = False
        return self._app_gone_cached

    def check_error_images(self, skip_fixcak=False, skip_icon=False):
        """Check error images using cached screen"""

        # ===== FLOATING POPUP CHECKS (กดแล้วทำงานต่อ ไม่ return error) =====
        self.check_floating_popups()

        # Same throttle as the popup pass. check_critical_errors() below is the most
        # expensive thing in the whole loop (5 colour matches, ~250ms) and none of
        # these errors are transient, so a few sweeps a second is enough. Returning
        # None just means "nothing wrong right now" - what callers already expect.
        #
        # The app-alive check runs BEFORE the throttle: if the app died, every
        # scan below is pointless anyway, and delaying the relaunch is the one
        # thing here that really costs wall-clock. It has its own PIDOF_INTERVAL.
        if not skip_icon and self._app_is_gone():
            return "icon"

        now = time.time()
        if self.SCAN_INTERVAL > 0 and (now - self._last_error_scan) < self.SCAN_INTERVAL:
            return None
        self._last_error_scan = now

        # ===== CRITICAL ERROR CHECKS (ย้ายไฟล์กลับ/สำรองล้ว restart) =====
        critical = check_critical_errors(self, self.get_screen_color(), "check_error_images")
        if critical: return critical
        
        # Check for Black/Stuck screen
        if self.check_black_screen():
            return "fixcak"

        # fixcak.png: restart process if found
        if not skip_fixcak:
            fixcak_path = "img/fixcak.png"
            if os.path.exists(fixcak_path) and self.exists_in_cache(fixcak_path):
                return "fixcak"
        
        # stopcheck.png: complete/stop process if found.
        # เดิมวน [0.95, 0.9, 0.85, 0.8] = matchTemplate ภาพเดิม 4 รอบ ได้ผลเท่ากันทุกรอบ
        # ต่างแค่ค่าที่เอาไปเทียบ ซึ่งเทียบเท่ากับเช็คที่ค่าหลวมสุดครั้งเดียวเป๊ะ ๆ
        if self.exists_in_cache("img/stopcheck.png", similarity=0.8):
            return "stopcheck"

        # Common login errors
        if self.exists_in_cache("img/fixbuglogin.png"):
            return "fixbug"

        if self.exists_in_cache("img/unkhow.png"):
            return "unkhow"

        if config.get("kaibyskip", 0) == 1 and self.find_kaiby():
            return "kaiby"

        error_images = ["img/failed1.png", "img/fixalerterror1.png"]
        for err in error_images:
            if self.exists_in_cache(err):
                return "error_img"
                
        return None

    # =========================================================
    # OCR Methods - For Gear Mode
    # =========================================================
    def ocr_read_region(self, x, y, w, h):
        """Read text from a specific region of the cached color screen using EasyOCR."""
        if self._screen_color is None or not self.do_gear:
            return []
        
        # Crop region from color image
        img = self._screen_color[y:y+h, x:x+w]
        
        if img is None or img.size == 0:
            print(f"[{self.device_id}] OCR crop region empty!")
            return []
        
        reader = get_ocr_reader()
        results = reader.readtext(img, detail=1)
        
        text_results = []
        for (bbox, text, conf) in results:
            if conf > 0.3:
                text_results.append((text, conf))
        
        return text_results

    def ocr_read_full_screen(self):
        """Read all text from the full cached color screen."""
        if self._screen_color is None or not self.do_gear:
            return []
        
        region = self.ocr_region
        return self.ocr_read_region(region["x"], region["y"], region["w"], region["h"])

    def check_gears_on_screen(self):
        """Check for specific gear names using OCR on target region"""
        if not self.do_gear:
            return set()
            
        print(f"[{self.device_id}] Reading screen text with OCR...")
        
        # Capture fresh screen
        self.capture_screen()
        
        # Read text from OCR region
        ocr_results = self.ocr_read_full_screen()
        
        if not ocr_results:
            print(f"[{self.device_id}] OCR returned no results")
            return set()
            
        # Combine all OCR text into one string (lowercase for matching)
        all_text = " ".join([text for text, conf in ocr_results]).lower()
        print(f"[{self.device_id}] OCR Text: {all_text}")
        
        # Match against gear names from config
        found_gears = set()
        for gear_key, gear_data in self.gear_names.items():
            # Support new format: {"ocr": "search text", "name": "custom name"}
            if isinstance(gear_data, dict):
                ocr_text = gear_data.get("ocr", gear_key)
                gear_name = gear_data.get("name", gear_key)
            else:
                ocr_text = gear_data
                gear_name = gear_data
            
            if ocr_text.lower() in all_text:
                found_gears.add(gear_name)
                print(f"[{self.device_id}] Found gear: {gear_name}")
                
        return found_gears

    def handle_post_login_tasks(self):
        """Perform additional tasks after reaching the lobby (Boxes, 7-Day, etc.)"""
        print(f"[{self.device_id}] Starting Post-Login Tasks...")
        # เริ่มไฟล์/รอบใหม่ -> ล้างจำนวน check7day ของรอบก่อน ไม่งั้นไฟล์นี้จะถูกส่งออก
        # ด้วยจำนวนของบัญชีก่อนหน้า (process_7day จะตั้งค่าใหม่ให้เองถ้าได้ทำงาน)
        self._check7day_count = None
        try:
            load_config() # Reload global config (consolidated)
            self.cfg = config 
        except:
            pass
        
        # Helper to check first image with timeout
        def check_task_available(img_name, timeout=8):
            start = time.time()
            while time.time() - start < timeout:
                if getattr(self, "_need_restart", False) or self._app_is_gone():
                    return "restart"
                self.capture_screen()
                if self.exists_in_cache(img_name): return True
                sleep(1)
            return False

        # --- เพิ่มการรอหน้า Lobby ให้ชัวร์ก่อนเริ่ม (รอสูงสุด 20 วินาที) ---
        print(f"[{self.device_id}] Waiting for Lobby icons to load (up to 20s)...")
        lobby_ready = False
        lobby_start = time.time()
        while time.time() - lobby_start < 20:
            if getattr(self, "_need_restart", False) or self._app_is_gone():
                print(f"[{self.device_id}] ⚠️ เกมเด้งออกระหว่างรอ Lobby -> รีสตาร์ทใหม่")
                self._need_restart = True
                return "restart"
            self.capture_screen()
            # เช็คว่าเจอไอคอนหลักๆ ในหน้า Lobby หรือยัง (เช่น กล่อง หรือ กาชา หรือ 7วัน)
            if self.exists_in_cache("img/box1.png") or self.exists_in_cache("img/gacha.png") or self.exists_in_cache("img/7day.png"):
                print(f"[{self.device_id}] Lobby ready! Icons detected.")
                lobby_ready = True
                break
            sleep(1.5)
        
        if not lobby_ready:
            if self._app_is_gone():
                self._need_restart = True
                return "restart"
            print(f"[{self.device_id}] [WARN] Lobby icons not found after 20s wait. Proceeding anyway...")
        # -----------------------------------------------------------

        # 1. Check 7-Day Login
        if self.cfg.get("7day"):
            print(f"[{self.device_id}] Task Check: 7-Day Login...")
            if check_task_available("img/7day.png"):
                self.process_7day()
                sleep(2)
            else:
                print(f"[{self.device_id}] 7-Day icon not found, skipping.")

        # 2. Open Gift Boxes (Round 1)
        box_cfg = self.cfg.get("box_settings", {})
        if box_cfg.get("first_round"):
            print(f"[{self.device_id}] Task Check: Opening Boxes (Round 1)...")
            # Usually box icon is always there or we can just try once
            if check_task_available("img/box1.png"):
                self.process_sequence(self.box_seq)
            else:
                print(f"[{self.device_id}] Box icon not found, skipping.")

        # 3. LEONARD Gacha Shop
        if self.cfg.get("shopgacha"):
            print(f"[{self.device_id}] Task Check: Leonard Gacha Shop...")
            if check_task_available("img/gacha.png"):
                res = self.process_shopgacha()
                if res in ["restart", "fixid", "fixunkown", "apple"]: return "restart"
                if res == "random-Fail": return "random-Fail"
                sleep(2)
            else:
                print(f"[{self.device_id}] Gacha icon not found, skipping.")

        # 4. Swap Shop (Auto Trade)
        if self.cfg.get("swap_shop") or self.cfg.get("swap_shopevent"):   # Auto Trade อย่างเดียวไม่เข้าลูปสุ่มร้าน (เดิมเปิด Auto Trade แล้ว swap_shop ทำงานเองทั้งที่ปิดไว้)
            print(f"[{self.device_id}] Task Check: Auto Trade / Swap Shop...")
            self._event_found_heroes = {}
            self._swap_shop_backed_up = False
            # We check for gacha.png as entry point for the new process_swap_shop
            # รอนานขึ้น (15 วิ) เผื่อเพิ่งกลับจาก shopgacha (back→cancel) แล้ว Lobby ยังโหลดไม่เสร็จ
            _gacha_avail = check_task_available("img/gacha.png", timeout=15)
            if _gacha_avail == "restart":
                self._need_restart = True
                return "restart"
            if _gacha_avail:
                res = self.process_swap_shop()
                if res == "random-Fail" and getattr(self, "_swap_shop_backed_up", False):
                    res = "backup_complete"
                if res in ["restart", "fixid", "fixunkown", "apple"]: return "restart"
                if res == "random-Fail": return "random-Fail"
                if res == "backup_complete": return "backup_complete"
                if res == "kaiby": return "kaiby"
                if res == "swap_shopevent":
                    has_swap_shop = bool(self.cfg.get("swap_shop"))
                    ev_res = self.process_swap_shopevent(continue_to_swap_shop=has_swap_shop)

                    def _ensure_event_backup_id(tag):
                        if getattr(self, "_swap_shop_backed_up", False):
                            return False
                        ev_map = getattr(self, "_event_found_heroes", None) or {}
                        ev_prefix = "+".join(f"{_normalize_hero_label(k)}x{v}" for k, v in ev_map.items() if v > 0)
                        if not ev_prefix:
                            return False
                        print(f"[{self.device_id}] [EVENT-HERO] ({tag}) เจอตัว Event {ev_prefix} -> เก็บเข้า backup-id")
                        if self.backup_game_data(ev_prefix):
                            self._swap_shop_backed_up = True
                        ui_stats.update_hero(ev_prefix)
                        self.clear_and_restart()
                        return True

                    if ev_res == "continue_swap_shop":
                        res2 = self.process_swap_shop(skip_event=True)
                        if res2 == "random-Fail" and getattr(self, "_swap_shop_backed_up", False):
                            res2 = "backup_complete"
                        if res2 != "backup_complete" and _ensure_event_backup_id(f"หลัง swap_shop:{res2}"):
                            return "backup_complete"
                        if res2 in ["restart", "fixid", "fixunkown", "apple"]: return "restart"
                        if res2 == "random-Fail": return "random-Fail"
                        if res2 == "backup_complete": return "backup_complete"
                        if res2 == "kaiby": return "kaiby"
                    else:
                        if ev_res != "backup_complete" and _ensure_event_backup_id(f"จบ event:{ev_res}"):
                            return "backup_complete"
                        if ev_res in ["restart", "fixid", "fixunkown", "apple"]: return "restart"
                        if ev_res == "backup_complete": return "backup_complete"
                        if ev_res == "random-Fail": return "random-Fail"
                
                # Check for individual auto_trade counts from config
                auto_trade_cfg = self.cfg.get("auto_trade", {})
                if auto_trade_cfg.get("enabled"):
                    self.auto_trade()
                
                sleep(2)
            else:
                print(f"[{self.device_id}] Gacha icon (for Swap Shop) not found, skipping.")
            
        # 5. Open Gift Boxes (Round 2)
        if box_cfg.get("second_round"):
            print(f"[{self.device_id}] Task Check: Opening Boxes (Round 2)...")
            if check_task_available("img/box1.png"):
                self.process_sequence(self.box_seq)
            else:
                print(f"[{self.device_id}] Box icon (Round 2) not found, skipping.")
            
        # 6. Gear / Ruby Gacha / Check Gear (Placeholders)
        if self.cfg.get("ruby-gear200") or self.cfg.get("random-gear") or self.cfg.get("check-gear"):
            print(f"[{self.device_id}] Task Check: Gear Functions (In development)...")

        # 7. Channel Switching (Placeholder)
        if self.cfg.get("channels_img"):
            print(f"[{self.device_id}] Task Check: Channel Switch to {self.cfg.get('channel', 'ch2')}...")

        if self._check7day_count is not None:
            print(f"[{self.device_id}] [7DAY-CHECK] งานทั้งหมด (รวม box ถ้าเปิดไว้) เสร็จแล้ว - "
                  f"รอส่งไฟล์ออกไป {self.CHECK7DAY_DIR}/ พร้อมจำนวน {self._check7day_count}")

        print(f"[{self.device_id}] Post-Login Tasks Completed.")

    # =========================================================
    # FIND RANGER PROCESS (Unified from ranger-gear.py)
    # =========================================================
    def process_find_ranger(self, current_file):
        """Process find-ranger sequence - Returns results dict"""
        # Check both global and UI config
        is_enabled = self.do_ranger or config.get("find_ranger", 0)
        if not is_enabled:
            return {}
        
        print(f"\n[{self.device_id}] === Starting FIND-RANGER Process ===\n")
        results = {}
        
        # Step 1 & 2: Navigation to search screen
        # เพดาน nav_timeout วิ - เดิมลูปนี้ไม่มีเพดานเลย ถ้า sec1/sec2 ไม่โผล่
        # (เน็ตหลุด/จอค้าง/แอปเด้ง) thread จะวนตรงนี้ตลอดกาลทั้งที่ยังถือ lock ไฟล์อยู่
        nav_timeout = config.get("nav_timeout", 180)
        print(f"[{self.device_id}] Starting persistent navigation (Searching for sec1/sec2, เพดาน {nav_timeout} วิ)...")
        sec1_clicked = False
        nav_deadline = time.time() + nav_timeout
        while True:
            if time.time() > nav_deadline:
                print(f"[{self.device_id}] [NAVI] หา sec1/sec2 ไม่เจอใน {nav_timeout} วิ - ยกเลิก find-ranger รอบนี้")
                return results
            self.capture_screen()
            self.check_floating_popups()
            
            # Check for crash while waiting
            try:
                pid_result = subprocess.run(
                    [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                    capture_output=True, text=True, timeout=5
                )
                if not pid_result.stdout.strip():
                    print(f"[{self.device_id}] App crashed, relaunching...")
                    self.open_app()
                    sleep(5)
                    sec1_clicked = False
            except: pass

            if self.exists_in_cache("img/sec2.png"):
                print(f"[{self.device_id}] Reached search screen (sec2), clicking to confirm...")
                self.click("img/sec2.png")
                break
                
            if not sec1_clicked and self.exists_in_cache("img/sec1.png"):
                print(f"[{self.device_id}] Found sec1, clicking once then waiting for sec2...")
                self.click("img/sec1.png")
                sec1_clicked = True
                sleep(3)
            sleep(1.5)
            
        print(f"[{self.device_id}] Reached search screen successfully.")
        
        for i, character in enumerate(self.characters):
            print(f"\n[{self.device_id}] --- Character {i+1}/{len(self.characters)}: {character} ---")
            self.tap(388, 288) # Search box
            sleep(0.3)
            self.type_text(character)
            sleep(0.5)
            
            if not self.wait_and_click_image("sec3.png", timeout=15, similarity=0.95): continue
            if not self.wait_and_click_image("sec4.png", timeout=15, similarity=0.95): continue
            
            sleep(2.0) # Wait for results
            
            current_found = False
            matching_files = self.ranger_files
            for attempt in range(2):
                if attempt > 0: sleep(1.0)
                self.capture_screen()
                self.check_floating_popups()
                for ranger_img in matching_files:
                    if self.exists_in_cache(f"img/{ranger_img}", similarity=0.95):
                        file_base = os.path.splitext(ranger_img.split('/')[-1])[0]
                        found_hero_name = file_base
                        if isinstance(self.ranger_image_mapping, dict) and ranger_img in self.ranger_image_mapping:
                            data = self.ranger_image_mapping[ranger_img]
                            if isinstance(data, dict):
                                hero_name = data.get("hero", found_hero_name)
                                folder_name = data.get("folder", hero_name)
                            else:
                                hero_name = found_hero_name
                                folder_name = str(data)
                        else:
                            hero_name = found_hero_name
                            folder_name = hero_name
                        
                        results[hero_name] = folder_name
                        current_found = True
                        print(f"[{self.device_id}] Found ranger: {ranger_img} -> hero: {hero_name}, folder: {folder_name}")
                if current_found: break
            
            if not self.wait_and_click_image("sec5.png", timeout=15): pass
            if i < len(self.characters) - 1:
                if not self.wait_and_click_image("sec2.png", timeout=15): break
        
        print(f"[{self.device_id}] Find-Ranger complete.")
        return results

    def run_fixbylv_sequence(self):
        """[FIXBYLV] วนกดตัวที่เจอ (fixbylv1-5, 7-9) จนกว่าจะไม่เจอ
        - ตัดข้าม fixbylv6 (เป็นปุ่ม OK กดแล้วออกจาก flow ทันที)
        - กันกดซ้ำ: รูปเดิมกดได้สูงสุด 3 ครั้ง ครบแล้วข้ามรูปนั้นเลย (เช่นปุ่ม SKIP ที่อยู่บนจอตลอด)"""
        print(f"[{self.device_id}] [FIXBYLV] Clicking fixbylv1-5,7-9 until gone (max 3 clicks each; skip 6)...")
        fixbylv_start = time.time()
        fixbylv_click_counts = {}
        while True:
            if time.time() - fixbylv_start > 120:
                print(f"[{self.device_id}] [FIXBYLV] Timeout (120s). Stopping.")
                break
            self.capture_screen()
            if self.check_error_images() == "icon": self.open_app()
            clicked_any = False
            for i in (1, 2, 3, 4, 5, 7, 8, 9):
                if fixbylv_click_counts.get(i, 0) >= 3:
                    continue  # กดครบ 3 ครั้งแล้ว ข้ามรูปนี้
                fixbylv_img = f"img/fixbylv{i}.bmp"
                # fixbylv1 เป็นข้อความ ใช้ 0.7 (0.8 จับไม่ติด) / ปุ่ม 2-9 คง 0.8 กัน false match
                sim = 0.7 if i == 1 else 0.8
                if self.exists_in_cache(fixbylv_img, similarity=sim):
                    self.click(fixbylv_img, similarity=sim)
                    fixbylv_click_counts[i] = fixbylv_click_counts.get(i, 0) + 1
                    print(f"[{self.device_id}] [FIXBYLV] Clicked fixbylv{i}.bmp ({fixbylv_click_counts[i]}/3)")
                    clicked_any = True
                    sleep(1.2)
                    break
            if not clicked_any:
                print(f"[{self.device_id}] [FIXBYLV] No fixbylv left to click - sequence complete.")
                break

    def backup_ranger_results(self, results, gear_results=None):
        """Save backup based on results"""
        if config.get("check_ruby_ticket", 0) and not self._ruby_ticket_has_values():
            print(f"[{self.device_id}] [BACKUP] ข้าม pull backup จนกว่าจะอ่าน Ruby/Ticket ได้")
            return
        # ชื่อเดียวกับที่ handle_success จะย้ายไป (มี tag ruby/ticket) - กันไฟล์ซ้ำ 2 ชื่อ
        filename = self._ruby_ticket_filename(self.current_original_filename or "unknown.xml")
        source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
        safe_dev = self.device_id.replace(":", "_")
        temp_remote = f"/data/local/tmp/backup_{safe_dev}.xml"
        
        try:
            self.adb_shell(f"su -c 'cp {source_path} {temp_remote}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_remote}'")
            
            # Combine all names for folder
            all_names = []
            if results: all_names.extend(results.values())
            if gear_results: all_names.extend(list(gear_results))
            
            if all_names:
                folder_name = "+".join(sorted(set(all_names)))
                backup_dir = os.path.join("backup-id", folder_name)
                if not os.path.exists(backup_dir): os.makedirs(backup_dir)
                dst = os.path.join(backup_dir, filename)
                self.adb_run([self.adb_cmd, '-s', self.device_id, 'pull', temp_remote, dst])
                print(f"[{self.device_id}] Backed up to: {dst}")
            else:
                # ล็อกอินสำเร็จแต่ไม่เจอ hero/gear -> เก็บเข้า login-success (ไม่ใช่ not-found)
                # กัน: เปิด check_ruby_ticket แต่อ่าน ruby ไม่ได้ -> ไม่ pull เข้า login-success
                # (handle_success จะ requeue ไฟล์ input กลับ input-id แทน)
                if config.get("check_ruby_ticket", 0) and not getattr(self, "_ruby_ticket", None):
                    print(f"[{self.device_id}] [BACKUP] เปิด check_ruby_ticket แต่ยังไม่มี _ruby_ticket "
                          f"- skip pull เข้า login-success (handle_success จะ requeue)")
                else:
                    success_dir = "login-success"
                    if not os.path.exists(success_dir): os.makedirs(success_dir)
                    dst = os.path.join(success_dir, filename)
                    self.adb_run([self.adb_cmd, '-s', self.device_id, 'pull', temp_remote, dst])
                    print(f"[{self.device_id}] Backed up to login-success: {dst}")
            
            self.adb_shell(f"rm -f {temp_remote}")
        except Exception as e:
            print(f"[{self.device_id}] Backup error: {e}")

    # =========================================================
    # CHECK GEAR PROCESS (Unified from ranger-gear.py)
    # =========================================================
    def process_check_gear(self, current_file, ranger_results=None, skip_findgear1=False):
        """Process check-gear sequence"""
        # Check all possible gear toggles from both configs
        is_enabled = (self.do_gear or 
                      config.get("check-gear", 0) or 
                      config.get("ruby-gear200", 0) or 
                      config.get("random-gear", 0))
        
        if not is_enabled:
            return set()
        
        print(f"\n[{self.device_id}] === Starting CHECK-GEAR Process ===\n")
        if not skip_findgear1:
            if not self.wait_and_click_image("findgear1.png"): return set()
        
        if not self.wait_and_click_image("findgear2.png"): return set()
        if not self.wait_and_click_image("findgear3.png"): return set()
        
        all_found_gears = set()
        # Attempt 1
        if self.wait_and_click_image("checkgear2.png") and self.wait_and_click_image("checkgear3.png", timeout=15):
            all_found_gears.update(self.check_gears_on_screen())
            sleep(1)
            # Tabs
            for tab in ["weapons1.png", "weapons2.png"]:
                self.capture_screen()
                if self.exists_in_cache(f"img/{tab}"):
                    self.click(f"img/{tab}")
                    sleep(2)
                    all_found_gears.update(self.check_gears_on_screen())
        else:
            # Fallback
            for tab in ["weapons1.png", "weapons2.png"]:
                self.capture_screen()
                if self.exists_in_cache(f"img/{tab}"):
                    self.click(f"img/{tab}")
                    sleep(2)
                    all_found_gears.update(self.check_gears_on_screen())
        
        return all_found_gears


    # =========================================================
    # ADB & Interaction
    # =========================================================
    def clear_specific_shared_prefs(self):
        """Soft reset only: keep the game's saved data intact while clearing stale runtime state.

        We intentionally avoid deleting /data/data/com.linecorp.LGRGS/* because that is the
        game's real saved state and user data. We only stop the app, clear proxy settings,
        and reset the transient runtime state needed to stop stale login/session loops.
        """
        app_pkg = "com.linecorp.LGRGS"

        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", app_pkg])
        self.adb_shell(f"su -c 'killall -9 {app_pkg} 2>/dev/null || true'")
        self._clear_proxy_for_device()
        sleep(1)

        print(f"[{self.device_id}] Soft reset only: force-stopped app and cleared proxy/runtime state (no game data deletion)")

    def _remote_size(self, remote_path):
        """ขนาดไฟล์บนเครื่อง (ไบต์) หรือ None ถ้าไม่มีไฟล์/อ่านไม่ได้"""
        try:
            r = self.adb_shell(f"su -c 'stat -c %s {remote_path} 2>/dev/null || wc -c < {remote_path}'", timeout=15)
            txt = (r.stdout or b"").decode("utf-8", "ignore").strip()
            for tok in txt.split():
                if tok.isdigit():
                    return int(tok)
        except Exception:
            pass
        return None

    # ---------------------------------------------------------
    # ส่งไฟล์เข้าเครื่อง (โหมด "คัดลอก-วาง" ไม่ใช้ adb push)
    # ---------------------------------------------------------
    def _remote_md5(self, remote_path):
        """md5 ของไฟล์บนเครื่อง หรือ None ถ้าอ่านไม่ได้"""
        try:
            r = self.adb_shell(f"su -c 'md5sum {remote_path} 2>/dev/null'", timeout=20)
            txt = ((r.stdout or b"") + b" ").decode("utf-8", "ignore").strip()
            tok = txt.split()[0].lower() if txt.split() else ""
            if len(tok) == 32 and all(c in "0123456789abcdef" for c in tok):
                return tok
        except Exception:
            pass
        return None

    def _write_remote_b64(self, data, remote_path, chunk=1200):
        """เขียนไฟล์ลงเครื่องด้วย echo base64 ทีละท่อน แล้ว decode บนเครื่อง

        ทำไมไม่ใช้ adb push: push ใช้ sync service ของ adb ซึ่งพอเปิดหลายจอพร้อมกัน
        จะแย่งคิวกันจนค้าง/หลุดกลางทาง = "ไฟล์เข้าไม่ได้เลย" ทั้งที่ไฟล์ไม่ได้พัง
        วิธีนี้ส่งผ่าน adb shell ธรรมดา (ไฟล์ pref แค่ ~1 KB) เหมือนพิมพ์วางเอง
        คืน True ถ้าเขียนครบและ md5 ตรงกับต้นทาง
        """
        b64 = base64.b64encode(data).decode("ascii")
        want_md5 = hashlib.md5(data).hexdigest()
        b64_path = remote_path + ".b64"
        try:
            r = self.adb_shell(f"rm -f {b64_path} {remote_path}", timeout=20)
            for i in range(0, len(b64), chunk):
                part = b64[i:i + chunk]
                # base64 มีแค่ A-Za-z0-9+/= จึงไม่มีอักขระที่ทำให้ quote พัง
                r = self.adb_shell(f"echo -n '{part}' >> {b64_path}", timeout=25)
                if r.returncode != 0:
                    err = ((r.stderr or b"")).decode("utf-8", "ignore").strip()
                    print(f"[{self.device_id}] [PUT] เขียนท่อนที่ {i // chunk + 1} ไม่ผ่าน: {err[:120]}")
                    return False
            # decode บนเครื่อง (toybox base64 ก่อน ไม่มีค่อย busybox)
            dec = self.adb_shell(
                f"base64 -d {b64_path} > {remote_path} 2>/dev/null || "
                f"busybox base64 -d {b64_path} > {remote_path}", timeout=30)
            got = self._remote_md5(remote_path)
            if got != want_md5:
                out = (((dec.stdout or b"") + (dec.stderr or b"")).decode("utf-8", "ignore")).strip()
                print(f"[{self.device_id}] [PUT] decode แล้ว md5 ไม่ตรง ({got} != {want_md5})"
                      + (f" | {out[:120]}" if out else ""))
                return False
            return True
        except Exception as e:
            print(f"[{self.device_id}] [PUT] ส่งแบบ base64 ไม่สำเร็จ: {e}")
            return False
        finally:
            try: self.adb_shell(f"rm -f {b64_path}", timeout=15)
            except Exception: pass

    def _put_remote_file(self, src, remote_path):
        """เอาไฟล์ local ไปวางที่ remote_path ให้ได้ - คืน (ok, ขนาดไฟล์ต้นทาง)

        ลำดับ: base64-over-shell (ปลอดภัยสุด ไม่แย่ง sync service) -> ถ้าไม่ได้ค่อย adb push
        สลับลำดับได้ด้วย config "inject_method": "shell" (บังคับ) / "push" (แบบเดิม) / "auto"
        """
        try:
            with open(src, "rb") as f:
                data = f.read()
        except OSError as e:
            print(f"[{self.device_id}] อ่านไฟล์ต้นทางไม่ได้: {e}")
            return False, 0
        if not data:
            print(f"[{self.device_id}] ไฟล์ต้นทางว่างเปล่า ({src}) - ไม่ inject")
            return False, 0

        method = str(config.get("inject_method", "auto")).lower()
        limit = int(config.get("inject_shell_max_bytes", 262144))
        use_shell = method == "shell" or (method == "auto" and len(data) <= limit)

        with _inject_gate():
            if use_shell and self._write_remote_b64(data, remote_path):
                return True, len(data)

            # สำรอง: adb push แบบเดิม (ไฟล์ใหญ่ หรือเครื่องไม่มี base64)
            try:
                result = self.adb_run([self.adb_cmd, "-s", self.device_id, "push", src, remote_path], timeout=60)
                if result.returncode != 0:
                    err = result.stderr.decode("utf-8", errors="ignore") if result.stderr else "Unknown Error"
                    print(f"[{self.device_id}] [PUT] push ไม่ผ่าน: {err.strip()[:200]}")
                    return False, len(data)
            except Exception as e:
                print(f"[{self.device_id}] [PUT] push error: {e}")
                return False, len(data)
        if self._remote_size(remote_path) != len(data):
            print(f"[{self.device_id}] [PUT] push แล้วขนาดไม่ตรง")
            return False, len(data)
        return True, len(data)

    def inject_file(self, local_xml_path):
        self._wait_if_restarting()
        self._pause_monitor_cap = True   # พัก monitor screencap ช่วง inject / force-stop / WG-CLEAR / เปิดเกม (capture_screen จะเปิดคืนเอง)
        print(f"[{self.device_id}] Injecting file (Robust Mode)...")
        # VPN เปิดค้างไว้ตลอด ไม่ปิดตอนส่งไฟล์ (เปลี่ยนเฉพาะตอน IP โดนบล็อก)

        # ขั้นเตรียมทั้งหมดเป็น best-effort: timeout/พัง = เตือนแล้วไปต่อ ไม่ให้ล้มทั้ง inject
        # (เดิมคำสั่ง mount ค้างเกิน 10 วิ -> TimeoutExpired เด้งออกเป็น Critical Error ทั้งที่เป็นแค่ขั้นเตรียม)
        # ปลดล็อก Read-only (ถ้ามี)
        try:
            self.adb_shell("su -c 'mount -o remount,rw / 2>/dev/null || mount -o remount,rw /data 2>/dev/null'", timeout=15)
        except Exception as e:
            print(f"[{self.device_id}] [WARN] remount ข้ามไป (ไม่ critical): {e}")

        try:
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"], timeout=15)
        except Exception as e:
            print(f"[{self.device_id}] [WARN] force-stop ข้ามไป (ไม่ critical): {e}")
        sleep(2)

        try:
            self.adb_shell("su -c 'killall -9 com.linecorp.LGRGS 2>/dev/null || true'", timeout=15)
        except Exception as e:
            print(f"[{self.device_id}] [WARN] killall ข้ามไป (ไม่ critical): {e}")
        sleep(1)

        src = os.path.abspath(local_xml_path)

        tmp = f"/data/local/tmp/temp_pref_{self.device_id.replace(':','_')}.xml"
        pkg_dir = "/data/data/com.linecorp.LGRGS"
        final_dir = f"{pkg_dir}/shared_prefs"
        final = f"{final_dir}/_LINE_COCOS_PREF_KEY.xml"

        max_retries = 3
        for attempt in range(1, max_retries + 1):
            if self._wait_if_restarting():
                pass
            try:
                # 1) วางไฟล์ลง /data/local/tmp ก่อน (base64 ผ่าน shell, สำรองด้วย adb push)
                ok, local_size = self._put_remote_file(src, tmp)
                if not local_size:
                    return None                    # ไฟล์ต้นทางพัง/ว่าง - ไม่ต้องลองซ้ำ
                if not ok:
                    if self._wait_if_restarting():
                        continue
                    print(f"[{self.device_id}] Put attempt {attempt}: ส่งไฟล์เข้าเครื่องไม่สำเร็จ - ต่อ adb ใหม่แล้วลองอีกครั้ง")
                    try:
                        self.adb_run([self.adb_cmd, "connect", self.device_id], timeout=8)   # หลุด "device not found"
                    except Exception:
                        pass
                    _real_sleep(2)
                    continue

                # 2) แอปที่เพิ่งลง/เพิ่งถูกล้างจะยังไม่มีโฟลเดอร์ shared_prefs -> cp ล้มเงียบ ๆ
                #    (เคสนี้แหละที่ทำให้ "ไฟล์ไม่เข้า" ทั้งที่ไฟล์ไม่เสีย) สร้างให้ก่อนพร้อมตั้งเจ้าของ
                self.adb_shell(
                    f"su -c 'mkdir -p {final_dir} && "
                    f"chown $(stat -c %u:%g {pkg_dir} 2>/dev/null || echo 1000:1000) {final_dir} && "
                    f"chmod 771 {final_dir}'", timeout=20)

                # 3) ลบไฟล์ .bak ที่อาจค้าง + copy เข้าที่จริง + ตั้งสิทธิ์/เจ้าของ + restorecon SELinux MCS label ให้แอปอ่านได้ 100%
                shell_cmd = (
                    f"su -c '"
                    f"rm -f {final}.bak {final_dir}/*.bak && "
                    f"cp -f {tmp} {final} && "
                    f"chmod 666 {final} && "
                    f"chown $(stat -c %u:%g {pkg_dir} 2>/dev/null || stat -c %u:%g {final_dir} 2>/dev/null || echo 1000:1000) {final_dir} {final} && "
                    f"(restorecon -RF {final_dir} 2>/dev/null || chcon --reference={pkg_dir} {final_dir} {final} 2>/dev/null || true)"
                    f"'"
                )
                res = self.adb_shell(shell_cmd, timeout=20)
                out = ((res.stdout or b"") + (res.stderr or b"")).decode("utf-8", "ignore").strip()

                # 4) ยืนยันว่าไฟล์เข้าจริงและครบ - คำสั่งชุดบนคืน rc=0 ได้ทั้งที่ cp ล้มเหลว
                #    (su สำเร็จ ไม่ได้แปลว่า cp สำเร็จ) ของเดิมไม่เช็คเลย เลยรายงานว่า
                #    "Injection successful" ทั้งที่ไฟล์ไม่เข้า แล้วไปล็อกอินเป็นไอดีใหม่
                final_size = self._remote_size(final)
                if final_size != local_size:
                    print(f"[{self.device_id}] Inject attempt {attempt}: ไฟล์ไม่เข้า/ไม่ครบ "
                          f"(บนเครื่อง {final_size} ไบต์, ต้นทาง {local_size} ไบต์)"
                          + (f" | {out[:200]}" if out else ""))
                    sleep(2)
                    continue

                # 5) ขนาดเท่ากันแต่ไฟล์เพี้ยนก็เป็นไปได้ - ตรวจ md5 ซ้ำอีกชั้น (เครื่องไหนไม่มี md5sum = ข้าม)
                remote_md5 = self._remote_md5(final)
                if remote_md5 is not None:
                    try:
                        with open(src, "rb") as _f:
                            local_md5 = hashlib.md5(_f.read()).hexdigest()
                    except OSError:
                        local_md5 = None
                    if local_md5 and remote_md5 != local_md5:
                        print(f"[{self.device_id}] Inject attempt {attempt}: md5 ไม่ตรง "
                              f"({remote_md5} != {local_md5}) - ลองใหม่")
                        sleep(2)
                        continue

                self.adb_shell(f"su -c 'rm -f {tmp}'", timeout=15)
                print(f"[{self.device_id}] Injection successful on attempt {attempt} ({local_size} ไบต์)")
                _PUT_FAIL_STREAK[self.device_id] = 0   # success - reset streak
                return local_xml_path

            except Exception as e:
                print(f"[{self.device_id}] Attempt {attempt} error: {e}")
                _real_sleep(2)

        print(f"[{self.device_id}] Injection FAILED after {max_retries} attempts!")
        if getattr(self, "_hung_restarting", False):
            # กำลังรีสตาร์ท MuMu อยู่แล้ว - ไม่สั่ง disconnect/reboot ชนกัน รอให้บูตเสร็จ
            self._wait_if_restarting()
            return None
        # auto-recover: push ล้มเหลวติดต่อกัน -> emu/adb เน่า (md5 mismatch, ADB protocol corrupt)
        # 3 ไฟล์ติด -> reconnect adb ; 5 ไฟล์ติด -> adb reboot เฉพาะจอนี้
        _PUT_FAIL_STREAK[self.device_id] = _PUT_FAIL_STREAK.get(self.device_id, 0) + 1
        streak = _PUT_FAIL_STREAK[self.device_id]
        try:
            if streak >= 5:
                print(f"[{self.device_id}] [RECOVER] push ล้ม {streak} ไฟล์ติด - สั่ง reboot emu")
                subprocess.run([self.adb_cmd, "-s", self.device_id, "reboot"],
                               capture_output=True, timeout=15)
                _PUT_FAIL_STREAK[self.device_id] = 0
            elif streak == 3:
                print(f"[{self.device_id}] [RECOVER] push ล้ม 3 ไฟล์ติด - ต่อ adb ใหม่")
                subprocess.run([self.adb_cmd, "disconnect", self.device_id],
                               capture_output=True, timeout=10)
                _real_sleep(1)
                subprocess.run([self.adb_cmd, "connect", self.device_id],
                               capture_output=True, timeout=10)
        except Exception as _e:
            print(f"[{self.device_id}] [RECOVER] error: {_e}")
        return None

    def first_loop_process(self):
        try:
            print(f"[{self.device_id}] Starting First Loop Process (Turbo Mode)...")
            self.clear_specific_shared_prefs()
            sleep(1.5)
            
            # 1. Ensure we are at Home screen
            self.adb_shell("input keyevent 3")
            sleep(0.5)

            # 2. Sequence 1
            print(f"[{self.device_id}] Processing SEQ 1...")
            res1 = self.process_sequence(self.seq1)
            if res1 == "restart": return "restart"
            if res1 == "complete": return "complete"
            if res1 == "failed": return "failed"
            
            # 3. Back logic - Speed Mode (Triple Back)
            print(f"[{self.device_id}] Back Speed Mode: Executing Triple Back...")
            sleep(1) # Reduced from 4s
            for _ in range(3):
                self.adb_shell("input keyevent 4")
                sleep(0.2)
            sleep(0.5)
            
            # 4. Sequence 2
            print(f"[{self.device_id}] Processing SEQ 2...")
            res2 = self.process_sequence(self.seq2)
            if res2 == "restart": return "restart"
            if res2 == "complete": return "complete"
            if res2 == "failed": return "failed"
            
            # 5. End and Close App
            print(f"[{self.device_id}] First Loop Finished. Clearing app...")
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
            sleep(0.5)
            return "complete"
            
        except Exception as e:
            print(f"[{self.device_id}] First Loop Error: {e}")
            return "error"

    def process_sequence(self, sequence):
        idx = 0
        for item in sequence:
            idx += 1
            # Check for global triggers before each item
            self.capture_screen()
            # Skip icon check if we are currently looking for icon.png in sequence 
            # OR if we are at the very beginning of the sequence (app still launching)
            skip_icon = (item == 'icon.png' or idx <= 3)
            err = self.check_error_images(skip_icon=skip_icon)
            if err == "fixcak": return "restart"
            if err == "icon":
                print(f"[{self.device_id}] App closed/crashed! Relaunching with am start...")
                self.open_app()
                return "restart"
            if err == "stopcheck": return "complete"

            if isinstance(item, tuple):
                print(f"[{self.device_id}] Tapping: {item}")
                self.tap(item[0], item[1])
                sleep(3.5) # Increased to 3.5s for coordinate taps (checkboxes)
                continue
            
            if isinstance(item, str) and item.startswith('@'):
                checkpoint_img = item[1:]
                if not checkpoint_img.startswith('img'):
                    checkpoint_img = f"img/{checkpoint_img}"
                print(f"[{self.device_id}] Checkpoint: waiting for {checkpoint_img} (no click)")
                start_wait = time.time()
                while True:
                    if time.time() - start_wait > 480: # 8 minutes timeout
                        print(f"[{self.device_id}] TIMEOUT waiting for checkpoint {checkpoint_img}. Restarting first_loop...")
                        return "restart"

                    self.capture_screen()
                    if self.exists_in_cache(checkpoint_img, similarity=0.95):   # ถึงแล้วไปต่อทันที
                        print(f"[{self.device_id}] Checkpoint reached: {checkpoint_img}")
                        break

                    # ---- Check floating popups on every iteration ----
                    self.check_floating_popups()
                    # --------------------------------------------------
                    
                    err = self.check_error_images(skip_icon=skip_icon)
                    if err == "fixcak": return "restart"
                    if err == "fixbug":
                        self.click("img/fixbuglogin.png")
                        return "restart"
                    if err == "unkhow":
                        self.click("img/unkhow.png")
                        return "restart"
                    if err == "icon":
                        print(f"[{self.device_id}] App closed/crashed! Relaunching with am start...")
                        self.open_app()
                        return "restart"
                    if err == "stopcheck": return "complete"
                    
                    if self.exists_in_cache(checkpoint_img, similarity=0.95):
                        print(f"[{self.device_id}] Checkpoint reached: {checkpoint_img}")
                        break
                    sleep(self.loop_delay(1.5))   # was 1.5
                sleep(1.0)
                continue
                
            img_path = f"img/{item}" if isinstance(item, str) and not item.startswith('img') else item
            
            if item == 'icon.png':
                print(f"[{self.device_id}] Opening app via am start (instead of icon click)...")
                self.open_app()
                print(f"[{self.device_id}] App launched, waiting 4s...")
                sleep(4)
                continue

            # === SPECIAL CASE: apple.png ===
            # เจอ apple.png ให้กดด้วย และทำลูป fixid ต่อ
            # เจอ fixid ก่อน -> กด fixok -> refresh -> check -> วนเช็ค fixid ไปเรื่อยๆ
            # ถ้าเจอ fixid ครบ 15 รอบ -> return "failed" ส่งไป login-failed
            # ถ้าไม่เจอ fixid -> ผ่านไปต่อ step ถัดไป
            if item == 'apple.png':
                print(f"[{self.device_id}] Apple step: clicking apple.png (if found) and checking for fixid loop...")
                if not self._auth_take_turn("auth"):
                    sleep(1)
                    continue
                fixid_count = 0
                max_fixid_retries = 15
                apple_start_wait = time.time()
                try:
                    while True:
                        self.capture_screen()
                        
                        # ---- Check floating popups on every iteration ----
                        self.check_floating_popups()
                        # --------------------------------------------------
                        
                        # Check errors first
                        err = self.check_error_images()
                        if err == "fixcak": return "restart"
                        if err == "fixbug":
                            self.click("img/fixbuglogin.png")
                            return "restart"
                        if err == "unkhow":
                            self.click("img/unkhow.png")
                            return "restart"
                        if err == "icon":
                            print(f"[{self.device_id}] App closed/crashed! Relaunching with am start...")
                            self.open_app()
                            return "restart"
                        if err == "stopcheck": return "complete"
                        
                        # === คลิก apple.png ถ้าเจอ ===
                        if self.exists_in_cache("img/apple.png"):
                            print(f"[{self.device_id}] Found apple.png! Clicking...")
                            self.click("img/apple.png")
                            sleep(2)
                            # ไม่ break นะครับ เพราะต้องเช็ค fixid ต่อ
                        
                        # === fixid1.png → failed ทันที ===
                        if self.exists_in_cache("img/fixid1.png", similarity=0.95):
                            print(f"[{self.device_id}] Found fixid1.png! -> login-failed immediately")
                            self._fixid_fail = True   # ครบเงื่อนไข fixid -> ส่ง login-failed ได้
                            return "failed"

                        # === เจอ fixid.png -> เริ่ม loop: fixok -> refresh -> check ===
                        if self.exists_in_cache("img/fixid.png", similarity=0.95):
                            fixid_count += 1
                            print(f"[{self.device_id}] Found fixid.png ({fixid_count}/{max_fixid_retries})")
                            
                            if fixid_count >= max_fixid_retries:
                                print(f"[{self.device_id}] fixid limit reached ({max_fixid_retries} times)! Sending to login-failed...")
                                self._fixid_fail = True   # ครบเงื่อนไข fixid -> ส่ง login-failed ได้
                                self._wg_strike("fixid ครบ")
                                return "failed"
                            
                            # 1) กด OK (fixokk) ทันที แล้วไปหา refresh ต่อเลย
                            self._click_fixid_ok()
                            
                            # 2) กด refresh
                            print(f"[{self.device_id}] Step 2: clicking refresh.png...")
                            for _ in range(10): # Timeout 10s
                                self.capture_screen()
                                if self.exists_in_cache("img/refresh.png", similarity=0.8):
                                    self.click("img/refresh.png", similarity=0.8)
                                    print(f"[{self.device_id}] Clicked refresh.png")
                                    self._wg_after_refresh()
                                    sleep(3)
                                    break
                                sleep(1)
                            
                            else:
                                # ครบเวลาแล้วไม่เจอ refresh.png - เดิมเงียบไปเฉย ๆ ไล่ไม่ได้ว่ารูปไม่แมตช์หรือจอไม่มา
                                _sc = self._match_score("img/refresh.png")
                                _shot = self._save_debug_screen("refresh-miss")
                                print(f"[{self.device_id}] [REFRESH] ไม่เจอ refresh.png (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))
                            # 3) รอ check.png แล้วกด (timeout 20 วิ)
                            print(f"[{self.device_id}] Step 3: waiting for check.png...")
                            check_wait_start = time.time()
                            while time.time() - check_wait_start < 20:
                                self.capture_screen()
                                
                                err2 = self.check_error_images()
                                if err2 == "fixcak": return "restart"
                                if err2 == "fixbug":
                                    self.click("img/fixbuglogin.png")
                                    return "restart"
                                if err2 == "icon":
                                    self.click("img/icon.png")
                                    return "restart"
                                if err2 == "stopcheck": return "complete"
                                
                                if self.exists_in_cache("img/check.png"):
                                    print(f"[{self.device_id}] Found check.png! Clicking...")
                                    self.click("img/check.png")
                                    sleep(2)
                                    # หลังกด check -> รอดู fixid ก่อน 2 วิ
                                    found_fixid_after_check = False
                                    for _ in range(2):
                                        self.capture_screen()
                                        if self.exists_in_cache("img/fixid.png"):
                                            print(f"[{self.device_id}] Found fixid.png right after check! Re-routing...")
                                            found_fixid_after_check = True
                                            break
                                        sleep(1)
                                    
                                    if found_fixid_after_check:
                                        break

                                    if self.exists_in_cache("img/fikcheck.png", similarity=0.8):
                                        print(f"[{self.device_id}] Found fikcheck.png after check! Clicking...")
                                        self.click("img/fikcheck.png", similarity=0.8)
                                        sleep(1)
                                    break
                                
                                sleep(1)
                            
                            # วนกลับไปเช็ค fixid อีกรอบ
                            continue
                        
                        # === ไม่เจอ fixid และถ้าคลิก apple ไปแล้ว หรือรอสักพักแล้วไม่เจอ fixid -> ผ่านไปได้เลย ===
                        # ตรวจสอบเพิ่มเติมว่าเราข้ามขั้นตอน apple ได้เมื่อไหร่
                        if time.time() - apple_start_wait > 15:
                            print(f"[{self.device_id}] Apple step finished (waited 15s or check passed).")
                            break
                        
                        sleep(1)

                finally:
                    self._auth_done("apple-fixid")
                    self._clear_proxy_for_device()

                continue  # ไปต่อ item ถัดไปใน sequence

            print(f"[{self.device_id}] Waiting for {item}...")
            start_wait = time.time()
            # ขั้นเปิดกล่อง: ไม่พักเลย (กดตามรูปที่เห็นอยู่แล้ว ไม่มีทางกดผิด) - จังหวะมาจากเวลาจับจออย่างเดียว
            _nodelay = isinstance(item, str) and item.startswith(("box", "end_box"))
            
            # Custom timeout for specific images
            item_timeout = 180
            if item in ['box6.png', 'end_box.png']:
                item_timeout = 5

            while True:
                if time.time() - start_wait > item_timeout:
                    if item in ['box6.png', 'end_box.png']:
                        print(f"[{self.device_id}] Timeout 5s for {item}, skipping to next step.")
                        break # Continue to next item in sequence
                    print(f"[{self.device_id}] TIMEOUT waiting for {item}. Restarting first_loop...")
                    return "restart"

                # Check fixcak/stopcheck/blackscreen/fixbug/unkhow
                self.capture_screen() # Ensure screen is captured before checking errors

                # หาปุ่มของขั้นนี้ก่อน เจอแล้วกดทันที (เร็วแบบ fixnet1) - ไม่ต้องไล่เช็คป๊อปอัพ/error หลายสิบรูปก่อน
                pos = self._find_in_screen(img_path)
                if not pos:
                    # ยังไม่เจอ -> เคลียร์ป๊อปอัพลอยทุก 3 รอบ + เช็ค error ทุกรอบ (ของเดิม)
                    self._seq_round = getattr(self, "_seq_round", 0) + 1
                    if self._seq_round % 3 == 1:
                        self.check_floating_popups()
                    err = self.check_error_images()
                else:
                    err = None
                if err == "fixcak":
                    print(f"[{self.device_id}] Found fixcak.png! Restarting first loop...")
                    return "restart"
                if err == "fixbug":
                    print(f"[{self.device_id}] Found fixbuglogin.png! Clicking and restarting...")
                    self.click("img/fixbuglogin.png")
                    return "restart"
                if err == "unkhow":
                    print(f"[{self.device_id}] Found unkhow.png! Clicking and restarting...")
                    self.click("img/unkhow.png")
                    return "restart"
                if err == "icon":
                    print(f"[{self.device_id}] App closed/crashed! Clicking icon to relaunch...")
                    self.click("img/icon.png")
                    return "restart"
                if err == "stopcheck":
                    print(f"[{self.device_id}] Found stopcheck.png! Skipping to complete.")
                    return "complete"
                if err == "kaiby":
                    print(f"[{self.device_id}] ⚠️ พบไก่บี้! (เด้งต้อนรับ) ยกเลิกการ Login ทันที...")
                    self.clear_and_restart()
                    sleep(2)
                    return "kaiby"

                if pos:
                    print(f"[{self.device_id}] Found {item}, clicking...")
                    self.click(pos)
                    if not _nodelay:
                        sleep(0.8) # Fast transition for images

                    # === SPECIAL CASE: box1.png logic ===
                    if item == 'box1.png':
                        print(f"[{self.device_id}] [BOX] box1 clicked. Waiting 20s for box2.png or end_box.png...")
                        found_cont = False
                        wait_box_started = time.time()
                        while time.time() - wait_box_started < 20:
                            self._raw_capture()
                            if self.exists_in_cache("img/box2.png"):
                                print(f"[{self.device_id}] [BOX] box2.png detected. Proceeding...")
                                found_cont = True
                                break
                            if self.exists_in_cache("img/end_box.png"):
                                print(f"[{self.device_id}] [BOX] end_box.png detected. Stopping box sequence.")
                                # We don't set found_cont=True because we want to jump to box5
                                break
                        
                        if not found_cont:
                            print(f"[{self.device_id}] [BOX] Box2 not found or end reached. Clicking box5.png and finishing.")
                            # Try to click box5.png to close
                            _b5_end = time.time() + 10      # รอ box5 ได้ 10 วิจริง (ไม่นับรอบ - ไม่พักระหว่างจับจอ)
                            while time.time() < _b5_end:
                                self._raw_capture()
                                if self.exists_in_cache("img/box5.png"):
                                    self.click("img/box5.png")
                                    print(f"[{self.device_id}] [BOX] Clicked box5.png")
                                    break
                            return "success" # Exit this sequence early

                    break
                if not _nodelay:
                    sleep(self.loop_delay(0.5)) # Fast loop search (was 0.5)

        return "success"

    def wait_and_click_image(self, img_name, timeout=30, similarity=0.95):
        """Wait for image and click it, return True if found (timeout in seconds)"""
        if not img_name.startswith('img'):
            img_path = f"img/{img_name}"
        else:
            img_path = img_name
        
        start = time.time()
        while time.time() - start < timeout:
            try:
                self.capture_screen()
                # ---- Check floating popups on every iteration ----
                self.check_floating_popups()
                # --------------------------------------------------
                # Match once and click the position we just got (the old code
                # searched, then made click() search the very same screen again).
                pos = self._find_in_screen(img_path, similarity)
                if pos:
                    print(f"[{self.device_id}] Found {img_name} (sim={similarity})! Clicking...")
                    self.click(pos)
                    return True
            except Exception as e:
                print(f"[{self.device_id}] Error while waiting for {img_name}: {e}")
            sleep(self.loop_delay(0.2))

        print(f"[{self.device_id}] Timeout waiting for {img_name} ({timeout}s)")
        return False

    # =========================================================
    # LOGIN SUCCESS BACKUP
    # =========================================================
    def backup_to_success(self, filename, source_path):
        # Disabled moving to login-success folder
        pass

    def _reset_per_id_state(self):
        """NUCLEAR RESET: ลบทุก per-ID state attr ใน __dict__ ก่อนเริ่มไอดีใหม่
        - ล้าง pos_mem / template cache
        - ลบทุก attr ที่ขึ้นต้นด้วย _ps_ _misson _popups_ _event_back_ _dist_back_
          _backmisson_ _play_stage_ _watch_loop_ _login_idle_ _wg_past_ _misson_tap_
          _last_ _cached_ _screen_cache _auto_cap_ (ยกเว้น whitelist)
        - ลบ _screen, _account_level, _ruby_ticket*
        - attr ที่เป็น method (bound ที่ class) ไม่โดนแตะเพราะไม่อยู่ใน self.__dict__
        """
        # 1) data-structure clears
        try:
            if getattr(self, "_pos_mem", None) is not None and hasattr(self._pos_mem, "clear"):
                self._pos_mem.clear()
        except Exception:
            pass
        try:
            self._template_cache = {}
        except Exception:
            pass

        # 2) pattern-based nuclear delete จาก __dict__
        #    (methods อยู่ที่ class ไม่ใช่ __dict__ instance - ไม่โดนลบ)
        #    ห้ามใส่ _last_ - throttle timer ที่ init ใน __init__ โค้ดเรียกตรง ๆ ไม่ใช้ getattr -> ลบแล้ว AttributeError
        _prefixes = (
            "_ps_", "_misson", "_popups_",
            "_event_back_", "_dist_back_", "_backmisson_",
            "_play_stage_", "_watch_loop_", "_login_idle_",
            "_wg_past_", "_misson_tap_",
            "_cached_", "_screen_cache",
            "_auto_cap_",
        )
        _whitelist = {
            "_ps_active",   # เดี๋ยว process_auto_play_stage set ใหม่
        }
        _nuked = 0
        try:
            _keys = list(self.__dict__.keys())
        except Exception:
            _keys = []
        for _k in _keys:
            if _k in _whitelist:
                continue
            if any(_k.startswith(_p) for _p in _prefixes):
                try:
                    del self.__dict__[_k]
                    _nuked += 1
                except Exception:
                    pass

        # 3) exact-name deletes (ไม่เข้า prefix list)
        for _k in ("_screen", "_account_level", "_ruby_ticket",
                   "_ruby_ticket_filename", "_play_stage_done",
                   "_checkhero1_since"):
            try:
                if _k in self.__dict__:
                    del self.__dict__[_k]
                    _nuked += 1
            except Exception:
                pass

        # 4) restart counters เริ่มที่ 0 (ไม่ใช่ None - ถ้าโค้ดอ่าน int จะ error)
        for attr in ("_event_back_total", "_dist_back_total", "_backmisson_streak",
                     "_misson_tap_count", "_watch_loop_count", "_login_idle_loops",
                     "_ps_claim_restarts", "_misson1_streak", "_popups_clean_gen"):
            try:
                setattr(self, attr, 0)
            except Exception:
                pass
        # 5) throttle timers (เรียกตรงไม่ใช้ getattr) - force re-init 0.0 กัน AttributeError
        #    (เผื่อกรณี __init__ ไม่ได้รันหรือมีจุดไหนแอบลบ)
        for attr in ("_last_popup_scan", "_last_error_scan", "_last_pidof_check",
                     "_last_folder_scan", "_last_launch", "_last_wait_log"):
            if attr not in self.__dict__:
                try:
                    setattr(self, attr, 0.0)
                except Exception:
                    pass
        print(f"[{self.device_id}] [RESET] per-ID NUCLEAR reset: ลบ {_nuked} attrs + reset counters/timers")

    def clear_and_restart(self):
        """Soft restart for the next file without deleting the game's saved data."""
        self._auth_done("clear_and_restart")
        _auth_cleanup_stale()
        self.clear_specific_shared_prefs()
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(2)
        # snapshot ruby/ticket + level ก่อน _reset_per_id_state() ลบทิ้ง
        # handle_success / handle_level_sorted เรียกหลัง clear - ถ้าไม่ snapshot ไฟล์ไม่มี tag
        try:
            _rt = getattr(self, "_ruby_ticket", None)
            if _rt:
                self._pending_ruby_ticket = _rt
            _lv = getattr(self, "_account_level", None)
            if _lv is not None:
                self._pending_level = _lv
        except Exception:
            pass
        self._reset_per_id_state()

    # =========================================================
    # Mission Sequence (ported from misson.py)
    # =========================================================
    def process_mission_sequence(self):
        """ทำ mission sequence - มีการตรวจสอบ fixnet.png อย่างต่อเนื่อง (ผ่าน check_floating_popups)"""
        MISSION_SIM = 0.95
        try:
            print(f"[{self.device_id}] Starting mission sequence")

            # ขั้นตอนที่ 1: หา misson.png
            mission_found = False
            timeout = 30
            start_time = time.time()

            print(f"[{self.device_id}] Looking for misson.png...")
            while time.time() - start_time < timeout:
                try:
                    self.capture_screen()
                    self.check_floating_popups()  # ⭐ ตรวจสอบ fixnet.png ก่อนเสมอ

                    mission_pos = self._find_in_screen('img/misson.png', MISSION_SIM)
                    if mission_pos:
                        self.tap(mission_pos[0], mission_pos[1])
                        mission_found = True
                        print(f"[{self.device_id}] Found misson.png!")
                        sleep(2)
                        break

                    sleep(1)
                except Exception:
                    continue

            if not mission_found:
                print(f"[{self.device_id}] misson.png not found")
                return False

            # วนลูปทำ mission จนกว่าจะหา misson2.png ไม่เจอ
            mission_cycle = 1
            MISSON1_TIMEOUT = float(config.get("misson1_stuck_timeout", 40))
            while True:
                print(f"[{self.device_id}] Mission cycle {mission_cycle}")

                # ขั้นตอนที่ 2: หา misson1.png
                print(f"[{self.device_id}] Looking for misson1.png...")
                misson1_click_count = 0
                misson1_ever_found = False
                misson1_start = time.time()

                while True:
                    try:
                        # timeout: ค้างใน misson1 loop เกิน MISSON1_TIMEOUT (40s) -> break ไป step ถัดไป
                        if time.time() - misson1_start > MISSON1_TIMEOUT:
                            print(f"[{self.device_id}] misson1 ค้างเกิน {MISSON1_TIMEOUT:.0f}s "
                                  f"(click={misson1_click_count}) - ข้าม ไปทำ step ต่อ")
                            break
                        self.capture_screen()
                        self.check_floating_popups()  # ⭐ ตรวจสอบ fixnet.png ก่อนเสมอ

                        mission1_pos = self._find_in_screen('img/misson1.png', MISSION_SIM)
                        if mission1_pos:
                            self.tap(mission1_pos[0], mission1_pos[1])
                            misson1_click_count += 1
                            misson1_ever_found = True
                            print(f"[{self.device_id}] Clicked misson1.png #{misson1_click_count}")
                            sleep(1)
                        else:
                            if misson1_ever_found:
                                print(f"[{self.device_id}] misson1.png gone after {misson1_click_count} clicks")
                                break
                            sleep(1)
                    except Exception as e:
                        print(f"[{self.device_id}] Error: {str(e)}")
                        continue

                # ขั้นตอนที่ 3: หา missonnew1.png และกดตำแหน่งเดิม 25 รอบ
                missonnew1_found = False
                saved_position = None
                timeout = 5
                start_time = time.time()

                print(f"[{self.device_id}] Looking for missonnew1.png...")
                while time.time() - start_time < timeout:
                    try:
                        self.capture_screen()
                        self.check_floating_popups()  # ⭐ ตรวจสอบ fixnet.png ก่อนเสมอ

                        missonnew1_pos = self._find_in_screen('img/missonnew1.png', MISSION_SIM)
                        if missonnew1_pos:
                            saved_position = (missonnew1_pos[0], missonnew1_pos[1])
                            self.tap(saved_position[0], saved_position[1])
                            missonnew1_found = True
                            print(f"[{self.device_id}] Found missonnew1.png!")
                            sleep(1)
                            break

                        sleep(1)
                    except Exception:
                        continue

                # กดตำแหน่งเดิม 25 รอบ (พร้อมเช็ค fixnet)
                if missonnew1_found and saved_position:
                    print(f"[{self.device_id}] Tapping saved position 25 times...")
                    for i in range(25):
                        # ⭐ เช็ค fixnet.png ทุกๆ 5 ครั้ง
                        if i % 5 == 0:
                            try:
                                self.capture_screen()
                                self.check_floating_popups()
                            except Exception:
                                pass

                        self.tap(saved_position[0], saved_position[1])
                        print(f"[{self.device_id}] Tap {i+1}/25")
                        sleep(0.5)

                # ขั้นตอนที่ 4: หา misson2.png
                mission2_found = False
                timeout = 5
                start_time = time.time()

                print(f"[{self.device_id}] Looking for misson2.png...")
                while time.time() - start_time < timeout:
                    try:
                        self.capture_screen()
                        self.check_floating_popups()  # ⭐ ตรวจสอบ fixnet.png ก่อนเสมอ

                        mission2_pos = self._find_in_screen('img/misson2.png', MISSION_SIM)
                        if mission2_pos:
                            self.tap(mission2_pos[0], mission2_pos[1])
                            mission2_found = True
                            print(f"[{self.device_id}] Found misson2.png!")
                            sleep(2)
                            break

                        sleep(1)
                    except Exception:
                        continue

                if not mission2_found:
                    print(f"[{self.device_id}] misson2.png not found - mission complete!")
                    print(f"[{self.device_id}] Clearing app...")
                    self.clear_and_restart()
                    sleep(2)
                    return True

                # ขั้นตอนที่ 5-6: วนหา misson3.png และ missonnew4.png
                mission3_cycle = 1
                while True:
                    print(f"[{self.device_id}] Mission3 cycle {mission3_cycle}")

                    # ขั้นตอนที่ 5: หา misson3.png
                    mission3_found = False
                    timeout = 15
                    start_time = time.time()

                    print(f"[{self.device_id}] Looking for misson3.png (15s timeout)...")
                    while time.time() - start_time < timeout:
                        try:
                            self.capture_screen()
                            self.check_floating_popups()  # ⭐ ตรวจสอบ fixnet.png ก่อนเสมอ

                            mission3_pos = self._find_in_screen('img/misson3.png', 0.95)
                            if mission3_pos:
                                self.tap(mission3_pos[0], mission3_pos[1])
                                print(f"[{self.device_id}] Found misson3.png!")
                                mission3_found = True
                                sleep(3)
                                break

                            elapsed = time.time() - start_time
                            print(f"[{self.device_id}] Searching... ({elapsed:.1f}s / 15s)")
                            sleep(1)
                        except Exception:
                            continue

                    if not mission3_found:
                        print(f"[{self.device_id}] misson3.png timeout - completing")
                        self.clear_and_restart()
                        sleep(2)
                        return True

                    print(f"[{self.device_id}] Looking for missonnew4.png...")

                    # ขั้นตอนที่ 6: หา missonnew4.png
                    missonnew4_found = False
                    timeout = 5
                    start_time = time.time()

                    while time.time() - start_time < timeout:
                        try:
                            self.capture_screen()
                            self.check_floating_popups()  # ⭐ ตรวจสอบ fixnet.png ก่อนเสมอ

                            missonnew4_pos = self._find_in_screen('img/missonnew4.png', MISSION_SIM)
                            if missonnew4_pos:
                                self.tap(missonnew4_pos[0], missonnew4_pos[1])
                                missonnew4_found = True
                                print(f"[{self.device_id}] Found missonnew4.png!")
                                sleep(2)
                                break

                            sleep(1)
                        except Exception:
                            continue

                    if not missonnew4_found:
                        print(f"[{self.device_id}] missonnew4.png not found")
                    else:
                        print(f"[{self.device_id}] Mission3 cycle completed!")

                    mission3_cycle += 1

                    if mission3_cycle > 20:
                        print(f"[{self.device_id}] Mission3 limit reached")
                        self.clear_and_restart()
                        sleep(2)
                        return True

                mission_cycle += 1

                if mission_cycle > 10:
                    print(f"[{self.device_id}] Mission cycle limit reached")
                    self.clear_and_restart()
                    sleep(2)
                    return True

        except Exception as e:
            print(f"[{self.device_id}] Error: {str(e)}")
            self.clear_and_restart()
            sleep(2)
            return False

    # =========================================================
    # Main Login
    # =========================================================
    # ---------- คิว auth (ดูคำอธิบายที่ _auth_acquire ด้านบนไฟล์) ----------
    def _auth_take_turn(self, what="auth"):
        """ขอคิวก่อนกด refresh/auth - คืน True ถ้าถึงตาเรา (ถือคิวอยู่แล้วก็ True)"""
        if getattr(self, "_auth_slot", None) is not None:
            _auth_touch(self._auth_slot)
            return True

        _auth_cleanup_stale()

        backoff_until = float(getattr(self, "_auth_backoff_until", 0.0) or 0.0)
        if backoff_until > time.time():
            remaining = max(0.0, backoff_until - time.time())
            if time.time() - getattr(self, "_auth_wait_logged", 0) > 15:
                self._auth_wait_logged = time.time()
                print(f"[{self.device_id}] [AUTH-Q] cooldown {what} เหลืออีก {remaining:.0f}s ก่อนลองใหม่...")
            sleep(min(1.0, max(0.5, remaining)))
            return False

        slot = _auth_acquire(self.device_id)
        if slot is None:
            _auth_cleanup_stale()
            slot = _auth_acquire(self.device_id)
        if slot is None:
            blocked_retries = int(getattr(self, "_auth_blocked_retries", 0) or 0) + 1
            self._auth_blocked_retries = blocked_retries
            delay = _auth_backoff_delay(blocked_retries)
            self._auth_backoff_until = time.time() + delay
            if time.time() - getattr(self, "_auth_wait_logged", 0) > 15:
                self._auth_wait_logged = time.time()
                print(f"[{self.device_id}] [AUTH-Q] รอคิว {what} (จออื่นกำลังยืนยันตัวตนอยู่) - cooldown {delay:.0f}s")
            return False

        self._auth_blocked_retries = 0
        self._auth_backoff_until = 0.0
        self._auth_slot = slot
        if slot >= 0:
            print(f"[{self.device_id}] [AUTH-Q] ได้คิวแล้ว (สล็อต {slot}) - เริ่ม {what}")
        return True

    def _auth_done(self, why=""):
        """ปล่อยคิวให้จอถัดไป - เรียกซ้ำได้ ไม่พัง"""
        slot = getattr(self, "_auth_slot", None)
        if slot is None:
            return
        self._auth_slot = None
        self._auth_blocked_retries = 0
        self._auth_backoff_until = 0.0
        _auth_release(slot)
        if slot >= 0:
            print(f"[{self.device_id}] [AUTH-Q] ปล่อยคิวให้จอถัดไป" + (f" ({why})" if why else ""))

    # =========================================================
    # เช็คเลเวลบัญชี (พอร์ตมาจาก checkstage.py ของ play150)
    # เจอ checkpont-lv.png -> OCR อ่านเลขเลเวล -> แยกไฟล์ตามเลเวล
    #   เลเวล <= lv_threshold (4)  -> โฟลเดอร์ lv_low_dir
    #   เลเวล >  lv_threshold      -> โฟลเดอร์ lv_high_dir
    # อ่านครั้งเดียวต่อบัญชีทันทีหลังล็อกอิน (เล่นไปเลเวลจะขึ้น อ่านทีหลังไม่มีความหมาย)
    # =========================================================
    LV_IMAGES = ("img/checkpont-lv.png", "img/checkpoint-lv.png")   # รับทั้ง 2 ชื่อ
    LV_REGION = (25, 17, 81, 74)     # x, y, w, h ของป้ายเลเวลบนจอ 960x540

    def _lv_image(self):
        """ชื่อไฟล์รูปป้ายเลเวลที่มีอยู่จริง (None = ไม่มีรูปเลย)"""
        for p in self.LV_IMAGES:
            if os.path.exists(p):
                return p
        return None

    def _ocr_level_digits(self):
        """OCR เลขเลเวลจากจอที่จับไว้ - คืน (เลเวล, ความมั่นใจ, วิธีที่อ่านได้) หรือ (None, 0, "")

        ลองหลายวิธีเตรียมภาพ (otsu / otsu-inv / adaptive / gray x3 x5) เพราะป้ายเลเวล
        บางพื้นหลังสว่าง บางพื้นหลังเข้ม วิธีเดียวอ่านไม่ได้ทุกแบบ
        """
        if self._screen_color is None:
            return None, 0.0, ""
        rx, ry, rw, rh = self.LV_REGION
        src_h, src_w = self._screen_color.shape[:2]
        crops = []
        for pad in (0, 12):
            x0, y0 = max(0, rx - pad), max(0, ry - pad)
            x1, y1 = min(src_w, rx + rw + pad), min(src_h, ry + rh + pad)
            c = self._screen_color[y0:y1, x0:x1]
            if c.size > 0:
                crops.append((pad, c))

        def _variants(img_crop):
            gray = cv2.cvtColor(img_crop, cv2.COLOR_BGR2GRAY)
            for scale in (3.0, 5.0):
                resized = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
                blurred = cv2.GaussianBlur(resized, (3, 3), 0)
                _, t_inv = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
                yield (f"otsu-inv@{scale:g}x", t_inv)
                _, t_bin = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                yield (f"otsu@{scale:g}x", t_bin)
                yield (f"adaptive@{scale:g}x", cv2.adaptiveThreshold(
                    blurred, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 21, 6))
                yield (f"gray@{scale:g}x", resized)

        try:
            reader = get_ocr_reader()
        except Exception as e:
            print(f"[{self.device_id}] [CHECK-LV] โหลด OCR ไม่ได้: {e}")
            return None, 0.0, ""

        found, best_conf, best_tag = None, 0.0, ""
        for pad, crop in crops:
            for tag, prepped in _variants(crop):
                try:
                    results = reader.readtext(prepped, allowlist="0123456789")
                except Exception as e:
                    print(f"[{self.device_id}] [CHECK-LV] OCR error ({tag}): {e}")
                    continue
                for (_bbox, text, conf) in results:
                    digits = re.findall(r"\d+", text or "")
                    if not digits:
                        continue
                    val = int(digits[0])
                    if not (1 <= val <= 99):      # เลเวลจริงอยู่ในช่วงนี้ - กันอ่านมั่ว
                        continue
                    if conf > best_conf:
                        found, best_conf, best_tag = val, float(conf), f"pad{pad}/{tag}"
                if best_conf >= 0.50:
                    break
            if best_conf >= 0.50:
                break
        if best_conf < 0.15:
            return None, best_conf, best_tag
        return found, best_conf, best_tag

    def _close_lobby_popups(self, max_rounds=8):
        """ปิดป๊อปอัพที่ซ้อนอยู่บน Lobby (ATTENDANCE / Bug Compensation / Login Event ...)
        กดปุ่ม X (event.png) หรือ OK (fixok/fixokk) ทีละอัน จนไม่เหลือ - ใช้ตอนเพิ่งเข้า Lobby ก่อนทำงานตาม config"""
        _ev_sim = float(config.get("event_similarity", 0.9))
        closed = 0
        for _ in range(max_rounds):
            self._raw_capture()   # จับจอแบบเบา (ไม่แทรกเช็คป๊อปอัพลอยทั้งชุด)
            if self.exists_in_cache("img/event.png", similarity=_ev_sim):
                self.click("img/event.png", similarity=_ev_sim)
            elif self.exists_in_cache("img/fixok.png", similarity=0.85):
                self.click("img/fixok.png", similarity=0.85)
            elif self.exists_in_cache("img/fixokk.png", similarity=0.85):
                self.click("img/fixokk.png", similarity=0.85)
            elif self.exists_in_cache("img/cancel.png", similarity=0.8):
                self.click("img/cancel.png", similarity=0.8)
            else:
                break
            closed += 1
            sleep(1.0)
        if closed:
            print(f"[{self.device_id}] [LOBBY] ปิดป๊อปอัพบน Lobby ไป {closed} อัน")
        return closed

    def _clear_screen_for_lv(self, max_rounds=None):
        """เคลียร์จอให้โล่งก่อนอ่านเลเวล - กด BACK รัว ๆ แล้วปิดป๊อปอัพที่ขวางอยู่

        ทำไมต้องมี: หลังล็อกอินมักมีป๊อปอัพ (Received rewards / อีเวนต์) ค้างอยู่ ซึ่ง
        **หรี่จอทั้งหน้า** ป้ายเลเวลมุมซ้ายบนเลยมืดจน matchTemplate ได้คะแนนต่ำกว่าเกณฑ์
        (วัดจริงบนเครื่อง: 0.795 ขณะมีป๊อปอัพ) = ไม่เริ่มอ่านเลเวลเลย
        เคลียร์ก่อนแล้วค่อยสแกน ทั้งแม่นกว่าและเร็วกว่ารอให้ป๊อปอัพหายเอง
        """
        if not config.get("lv_clear_popups", 1):
            return
        if max_rounds is None:
            max_rounds = int(config.get("lv_back_rounds", 10))
        img = self._lv_image()
        sim = float(config.get("lv_similarity", 0.7))
        print(f"[{self.device_id}] [CHECK-LV] เคลียร์ป๊อปอัพก่อนอ่านเลเวล (กด BACK/cancel สูงสุด {max_rounds} รอบ)...")
        for i in range(1, max_rounds + 1):
            # จับจอแบบเบาก่อน แล้วเช็ค Lobby ทันที - เห็น Lobby = จบเลย ไม่ต้องไล่เช็คป๊อปอัพหลายสิบรูป (เดิมกิน ~3 วิ)
            self._raw_capture()

            # อยู่หน้า Lobby เต็มจอแล้ว (ไม่มีป๊อปอัพหรี่จอ) -> ไม่ต้องกด BACK (BACK ที่ Lobby = เด้งถามออกเกม เสียเวลาเปล่า)
            if self._at_lobby():
                print(f"[{self.device_id}] [CHECK-LV] อยู่ Lobby แล้ว - ไม่ต้องกด BACK อ่านเลเวลเลย")
                return
            self.check_floating_popups()      # ไม่ใช่ Lobby -> ค่อยเคลียร์ป๊อปอัพลอย

            # cancel = ปุ่มปิดหน้าต่างอีเวนต์ เจอเมื่อไหร่กดแล้วพอ (ตามที่ใช้ในลูป event/bingo)
            if self.exists_in_cache("img/cancel.png", similarity=0.8):
                print(f"[{self.device_id}] [CHECK-LV] เจอ cancel - กดปิดแล้วไปสแกนเลเวล")
                self.click("img/cancel.png", similarity=0.8)
                sleep(1.2)
                self.capture_screen()
                return

            # ป๊อปอัพรับของ (OK) - กดปิดให้ก่อน
            for ok_img in ("img/fixok.png", "img/fixokk.png"):
                if self.exists_in_cache(ok_img, similarity=0.85):
                    print(f"[{self.device_id}] [CHECK-LV] ปิดป๊อปอัพ {os.path.basename(ok_img)}")
                    self.click(ok_img, similarity=0.85)
                    sleep(1.0)
                    break
            else:
                # จอโล่งพอจนเห็นป้ายเลเวลแล้ว -> ไม่ต้องกดอะไรอีก
                if img and self.exists_in_cache(img, similarity=sim):
                    print(f"[{self.device_id}] [CHECK-LV] จอโล่งแล้ว (เห็นป้ายเลเวล) - เริ่มสแกน")
                    return
                self.adb_shell("input keyevent KEYCODE_BACK")
                self.adb_shell("input keyevent KEYCODE_BACK")
                sleep(0.6)
        print(f"[{self.device_id}] [CHECK-LV] เคลียร์ครบ {max_rounds} รอบแล้ว - ลองสแกนเลเวลเลย")

    def read_account_level(self, timeout=None):
        """รอป้ายเลเวลโผล่แล้วอ่านให้ได้ครั้งเดียว - คืนเลเวล (int) หรือ None ถ้าอ่านไม่ได้"""
        img = self._lv_image()
        if img is None:
            print(f"[{self.device_id}] [CHECK-LV] [WARN] ไม่มีรูป checkpont-lv.png ใน img/ - ข้ามการเช็คเลเวล")
            return None
        self._clear_screen_for_lv()
        if timeout is None:
            timeout = float(config.get("lv_timeout", 8))
        # อ่านตรงตำแหน่งป้ายทันทีก่อน (ไม่ต้องรอรูปป้ายแมตช์) - อยู่ Lobby แล้วป้ายอยู่ที่เดิมเสมอ ได้เลขเลยไม่ต้องรอ
        self.capture_screen()
        lv, conf, tag = self._ocr_level_digits()
        if lv is not None and conf >= float(config.get("lv_fast_conf", 0.5)):
            print(f"[{self.device_id}] [CHECK-LV] อ่านได้เลเวล {lv} ทันที (conf {conf:.2f}, {tag})")
            return lv
        print(f"[{self.device_id}] [CHECK-LV] รอป้ายเลเวล ({os.path.basename(img)}) แล้วอ่านเลข (สูงสุด {timeout:.0f} วิ)...")
        deadline = time.time() + timeout
        seen = False
        while time.time() < deadline:
            self.capture_screen()
            self.check_floating_popups()
            if not self.exists_in_cache(img, similarity=float(config.get("lv_similarity", 0.7))):
                sleep(0.3)
                continue
            seen = True
            lv, conf, tag = self._ocr_level_digits()
            if lv is not None:
                print(f"[{self.device_id}] [CHECK-LV] อ่านได้เลเวล {lv} (conf {conf:.2f}, {tag})")
                return lv
            print(f"[{self.device_id}] [CHECK-LV] เจอป้ายแล้วแต่อ่านเลขไม่ชัด (conf {conf:.2f}) - ลองเฟรมถัดไป")
            sleep(0.3)
        if seen:
            print(f"[{self.device_id}] [CHECK-LV] อ่านเลเวลไม่สำเร็จใน {timeout:.0f} วิ")
        else:
            _sc = self._match_score(img)
            shot = self._save_debug_screen("checklv-miss")
            print(f"[{self.device_id}] [CHECK-LV] ไม่เจอป้ายเลเวลใน {timeout:.0f} วิ (คะแนนสูงสุด {_sc:.2f})"
                  + (f" - เก็บภาพไว้ที่ {shot}" if shot else ""))
        return None

    def handle_level_sorted(self, file_path):
        """ย้ายไฟล์เข้าโฟลเดอร์ตามเลเวลที่อ่านได้ (ตั้งชื่อโฟลเดอร์ใน config)

        ชื่อโฟลเดอร์ห้ามมี < > : " / \ | ? *  — Windows สร้างไม่ได้
        จึง default เป็น lv-under5 / lv5+ (เปลี่ยนได้ที่ lv_low_dir / lv_high_dir)
        """
        # ใช้ snapshot ก่อน clear_and_restart (app ตายแล้ว - re-check ไม่ได้)
        if not self._ruby_ticket_has_values():
            _pend = getattr(self, "_pending_ruby_ticket", None)
            if _pend and any(value is not None for value in _pend):
                self._ruby_ticket = _pend
                self._pending_ruby_ticket = None
        if self._requeue_if_ruby_unavailable(file_path):
            return
        lv = getattr(self, "_account_level", None)
        if lv is None:
            self.handle_success(file_path)           # อ่านไม่ได้ = ทำเหมือนสำเร็จปกติ
            return
        self._account_level = None                  # ใช้ครั้งเดียวต่อไฟล์
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] no app on this device - keep file in queue: {os.path.basename(file_path)}")
            return
        if not self.device_is_online():
            self._keep_file_in_queue(file_path, "adb offline/หลุดการเชื่อมต่อ")
            return
        thr = int(config.get("lv_threshold", 4))
        dst_dir = str(config.get("lv_low_dir", "lv-under5") if lv <= thr
                      else config.get("lv_high_dir", "lv5+"))
        try:
            os.makedirs(dst_dir, exist_ok=True)
            base = self._ruby_ticket_filename(os.path.basename(file_path))
            stem, ext = os.path.splitext(base)
            dst = os.path.join(dst_dir, base)
            seq = 2
            while os.path.exists(dst):
                dst = os.path.join(dst_dir, f"{stem}_{seq}{ext}")
                seq += 1
            shutil.move(file_path, dst)
            print(f"[{self.device_id}] [CHECK-LV] เลเวล {lv} -> ย้ายไป {dst}")
        except Exception as e:
            print(f"[{self.device_id}] [CHECK-LV] ย้ายไฟล์ไม่สำเร็จ: {e} - ใช้ทางเดิม (login-success)")
            self.handle_success(file_path)

    # =========================================================
    # เช็ค Ruby / ตั๋ว (พอร์ตจาก ranger-gear.py - check-rubyandtiket.py)
    # เข้าหน้ากาชา -> รอ waitgacha.png -> OCR อ่านเลข ruby / ตั๋ว มุมบน
    # ผลเก็บไว้ที่ self._ruby_ticket แล้วตอนส่งไฟล์ออกจะใส่ ruby[x]+ticket[y]+ หน้าชื่อ
    # =========================================================
    def find_template_ocr(self, img, template_path, threshold=0.7):
        """Find template in image and return position (for OCR regions)"""
        try:
            template = cv2.imread(template_path)
            if template is None:
                return None
            img_gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            template_gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
            result = cv2.matchTemplate(img_gray, template_gray, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(result)
            if max_val >= threshold:
                h, w = template_gray.shape
                return {'x': max_loc[0], 'y': max_loc[1], 'width': w, 'height': h, 'confidence': max_val}
            return None
        except Exception:
            return None

    def read_number_from_region(self, img, x, y, width, height, label="OCR"):
        """Read number from specified region using EasyOCR"""
        try:
            h, w = img.shape[:2]
            is_rt = ("RUBY" in label or "TICKET" in label)
            # RUBY/TICKET ใช้ pad น้อย กันขยายกรอบไปจับไอคอนข้างๆ (ไอคอนทำ OCR สับสน)
            PAD = 2 if is_rt else 10
            x1 = max(0, int(x) - PAD)
            y1 = max(0, int(y) - PAD)
            x2 = min(w, int(x + width) + PAD)
            y2 = min(h, int(y + height) + PAD)
            cropped = img[y1:y2, x1:x2]
            if cropped is None or cropped.size == 0:
                return None

            # --- Visual Debug Save (Red Rectangle) ---
            if config.get("debug_ocr", 0) == 1:
                debug_dir = "debug_ocr"
                os.makedirs(debug_dir, exist_ok=True)
                debug_img = img.copy()
                cv2.rectangle(debug_img, (int(x), int(y)), (int(x + width), int(y + height)), (0, 0, 255), 2)
                cv2.putText(debug_img, label, (int(x), int(y) - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                safe_dev = self.device_id.replace(":", "_")
                cv2.imwrite(os.path.join(debug_dir, f"debug_ocr_{safe_dev}_{label}.png"), debug_img)

            # RUBY/TICKET เป็นตัวเลขสีขาวล้วนบนพื้นเข้ม: ใช้ min(B,G,R) ตัดปุ่ม '+' สีเหลือง (B≈0) ออกได้ขาด
            if is_rt and cropped.ndim == 3:
                src_1ch = np.min(cropped, axis=2)
                thr = 165
            else:
                src_1ch = cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY) if cropped.ndim == 3 else cropped
                thr = 180
            scale = 6 if height < 30 else 3
            v_scaled = cv2.resize(src_1ch, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            _, v_bin = cv2.threshold(v_scaled, thr, 255, cv2.THRESH_BINARY_INV)
            # เติมขอบขาวรอบภาพ ช่วยให้ EasyOCR ตรวจเลขหลักเดียวโดดๆ (เช่น "4") ได้
            v_bin = cv2.copyMakeBorder(v_bin, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)

            reader = get_ocr_reader()
            with _ocr_run_lock:  # OCR ทีละเครื่อง กัน CPU ตัน
                results = reader.readtext(v_bin, allowlist='0123456789,', detail=0,
                                          text_threshold=0.5, low_text=0.3)
            if results:
                print(f"[{self.device_id}] [STRICT-OCR] {label} raw={results}")
                final_digits = "".join(c for c in "".join(results) if c.isdigit())
                # แก้ฟอนต์ LINE Rangers ที่เลข '1' มีหัวตัดบนซ้ายจน EasyOCR มักอ่านผิดเป็น '7':
                # เลข '1' แคบ (w/h ≈ 0.44) และก้านล่างตรงอยู่ฝั่งขวา (bot_cx ≈ 0.71)
                # ส่วนเลข '7' กว้าง (w/h ≈ 0.73) และหางเอียงซ้าย (bot_cx ≈ 0.46)
                if is_rt and "7" in final_digits:
                    ink = (v_bin == 0).astype(np.uint8)
                    _n, _, _stats, _ = cv2.connectedComponentsWithStats(ink)
                    _comps = []
                    _max_h = max((int(_stats[i][cv2.CC_STAT_HEIGHT]) for i in range(1, _n)), default=0)
                    for i in range(1, _n):
                        cx, cy, cw, ch = (int(_stats[i][cv2.CC_STAT_LEFT]), int(_stats[i][cv2.CC_STAT_TOP]),
                                          int(_stats[i][cv2.CC_STAT_WIDTH]), int(_stats[i][cv2.CC_STAT_HEIGHT]))
                        if _max_h > 0 and ch >= int(_max_h * 0.6):   # กรองลูกน้ำ/จุดรบกวนออก เหลือเฉพาะหลักตัวเลข
                            _comps.append((cx, cy, cw, ch))
                    _comps.sort(key=lambda c: c[0])
                    if len(_comps) == len(final_digits):
                        fixed = list(final_digits)
                        for idx_d, ch_d in enumerate(fixed):
                            if ch_d != "7":
                                continue
                            cx, cy, cw, ch = _comps[idx_d]
                            sub = ink[cy:cy + ch, cx:cx + cw]
                            bot_x = np.where(sub[ch // 2:, :] > 0)[1]
                            bot_cx = float(bot_x.mean()) / cw if len(bot_x) else 0.0
                            wh = cw / max(1, ch)
                            if wh < 0.58 and bot_cx >= 0.58:
                                fixed[idx_d] = "1"
                                print(f"[{self.device_id}] [STRICT-OCR] {label} fix 7->1 (w/h={wh:.2f}, bot_cx={bot_cx:.2f})")
                        final_digits = "".join(fixed)
                if final_digits:
                    print(f"[{self.device_id}] [STRICT-OCR] {label} Final: {final_digits}")
                    return final_digits
            return None
        except Exception as e:
            print(f"[{self.device_id}] [STRICT-OCR ERROR] {label} failed: {e}")
            return None

    def read_ticket_and_ruby(self):
        """Read Ticket and Ruby counts from screen using OCR - คืน (ticket, ruby)"""
        img = self.get_screen_color()
        if img is None:
            return None, None

        # --- HYBRID PRECISION ROI (จอ 960x540) ---
        ruby_value = self.read_number_from_region(img, 427, 20, 47, 16, label="RUBY")
        ticket_value = self.read_number_from_region(img, 558, 20, 56, 16, label="TICKET")

        # Backup: Template search แยกอิสระต่อค่า (เจอตัวไหน None ก็ backup ตัวนั้น)
        if ruby_value is None:
            print(f"[{self.device_id}] [RESOURCE] RUBY fixed ROI failed, trying Template backup...")
            m = self.find_template_ocr(img, 'img/checkruby.png', threshold=0.7)
            if m:
                ruby_value = self.read_number_from_region(
                    img, m['x'] + int(m['width'] * 0.45), m['y'] + 2,
                    int(m['width'] * 0.50), m['height'] - 4, label="RUBY_B")
        if ticket_value is None:
            print(f"[{self.device_id}] [RESOURCE] TICKET fixed ROI failed, trying Template backup...")
            m = self.find_template_ocr(img, 'img/checktiket.png', threshold=0.65)
            if m:
                ticket_value = self.read_number_from_region(
                    img, m['x'] + int(m['width'] * 0.45), m['y'] + 2,
                    int(m['width'] * 0.50), m['height'] - 4, label="TICKET_B")
        return ticket_value, ruby_value

    def process_check_ruby_ticket(self, from_lobby=True):
        """เข้าหน้ากาชาแล้วอ่าน ruby/ตั๋ว - คืน (ruby, ticket) (อ่านไม่ได้ = None)

        from_lobby=True  : เพิ่งล็อกอิน อยู่ Lobby -> กด gacha.png (ranger-gear โหมด resource อย่างเดียว)
        from_lobby=False : หลังสแกน/ทำงานอื่น -> gotogacha1 -> gotogacha2 (ranger-gear โหมด mixed)
        ทางแรกไม่เจอจะลองอีกทางให้
        """
        print(f"[{self.device_id}] [RUBY-TICKET] Starting Ruby and Ticket check...")
        self._close_lobby_popups()   # ป๊อปอัพทับ Lobby = หาปุ่มกาชาไม่เจอ -> ปิดก่อน

        def _via_gacha():
            return self.wait_and_click_image("gacha.png", timeout=6)

        def _via_goto():
            if not self.wait_and_click_image("gotogacha1.png", timeout=15):
                return False
            sleep(0.3)
            return self.wait_and_click_image("gotogacha2.png", timeout=15)

        first, second = (_via_gacha, _via_goto) if from_lobby else (_via_goto, _via_gacha)
        if not first():
            print(f"[{self.device_id}] [RUBY-TICKET] ทางแรกเข้าหน้ากาชาไม่ได้ - ลองอีกทาง")
            second()
        retried = False

        # รอ waitgacha.png (จอนิ่ง) ก่อนสแกน ระหว่างรอเจอ fixgems กดปิด ; เพดาน 90 วิ กันค้างตอนเน็ตหลุด
        WAITGACHA_SIM = 0.95
        FIXGEMS_SIM = 0.85
        print(f"[{self.device_id}] [RESOURCE-WAIT] Waiting for waitgacha.png (stable screen)...")
        wait_deadline = time.time() + 90
        while True:
            if time.time() > wait_deadline:
                if not retried:
                    # ยังไม่เข้าหน้ากาชา (ป๊อปอัพ/จอค้างหน้าอื่น) -> ลองกดเข้าใหม่อีกรอบทั้งสองทาง
                    retried = True
                    print(f"[{self.device_id}] [RESOURCE-WAIT] waitgacha ไม่มา - ลองกดเข้าหน้ากาชาใหม่อีกรอบ")
                    if not _via_gacha():
                        _via_goto()
                    wait_deadline = time.time() + 45
                    continue
                print(f"[{self.device_id}] [RESOURCE-WAIT] waitgacha ไม่มา (เน็ตหลุด/จอไม่มา) - ข้ามการเช็ค Ruby/Ticket")
                return None, None
            self.capture_screen()
            if self.exists_in_cache("img/fixgems.png", similarity=FIXGEMS_SIM):
                print(f"[{self.device_id}] [RESOURCE-WAIT] fixgems found -> clicking fixgems1.")
                self.click("img/fixgems1.png", similarity=FIXGEMS_SIM)
                sleep(0.5)
                continue
            if self.exists_in_cache("img/waitgacha.png", similarity=WAITGACHA_SIM):
                print(f"[{self.device_id}] [RESOURCE-WAIT] Screen confirmed stable (waitgacha found). Scanning now.")
                break
            self.check_floating_popups()
            sleep(0.2)

        sleep(0.3)   # settle
        ruby = ticket = None
        for attempt in range(3):
            if attempt > 0:
                print(f"[{self.device_id}] OCR returned None, retrying (Attempt {attempt+1}/3)...")
                sleep(0.4)
            self.capture_screen()
            ticket, ruby = self.read_ticket_and_ruby()
            if ruby is not None and ticket is not None:
                break
        print(f"[{self.device_id}] [RUBY-TICKET] Result -> Ruby: {ruby}, Ticket: {ticket}")
        return ruby, ticket

    # รูปหลักที่ลูป login รอดูอยู่ - ใช้ตอนรายงานว่า "เห็นอะไรบ้าง"
    LOGIN_WATCH_IMAGES = ("img/event.png", "img/stoplogin.png", "img/fixok.png",
                          "img/fixokk.png", "img/fixid.png", "img/refresh.png",
                          "img/check.png", "img/cancel.png", "img/alert2.png",
                          "img/gacha.png", "img/misson.png", "img/box1.png")

    def _report_login_screen(self, idle_n):
        """บอกว่าตอนนี้จอมีอะไร - คะแนนแมตช์ของรูปที่ลูป login รออยู่ เรียงมากไปน้อย

        เอาไว้ตอบคำถาม "ทำไมมันไม่กดอะไรเลย": ถ้าคะแนนสูงแต่ไม่ถึงเกณฑ์ = ต้องลดเกณฑ์
        ถ้าคะแนนต่ำหมด = บอทมองเห็นคนละจอกับที่เราเห็น (จอค้าง/จับจอไม่ได้)
        """
        try:
            scores = []
            for path in self.LOGIN_WATCH_IMAGES:
                if os.path.exists(path):
                    scores.append((self._match_score(path), os.path.basename(path)))
            if not scores:
                print(f"[{self.device_id}] [WATCH] ⚠️ ไม่พบโฟลเดอร์ img/ (เช่น img/event.png หายไป) -> สั่งกู้คืนอัตโนมัติ!")
                if _ensure_img_assets_present():
                    try:
                        self._tmpl_cache.clear()
                    except Exception:
                        pass
                    for path in self.LOGIN_WATCH_IMAGES:
                        if os.path.exists(path):
                            scores.append((self._match_score(path), os.path.basename(path)))
            scores.sort(reverse=True)
            top = "  ".join(f"{n}={sc:.2f}" for sc, n in scores[:5])
            print(f"[{self.device_id}] [WATCH] วน {idle_n} รอบแล้วไม่มีอะไรให้กด | {top}")
            if idle_n >= 10 and scores and scores[0][0] < 0.5:
                shot = self._save_debug_screen("login-idle")
                if shot:
                    print(f"[{self.device_id}] [WATCH] เก็บภาพจอที่บอทเห็นไว้ที่ {shot}")
        except Exception as e:
            print(f"[{self.device_id}] [WATCH] รายงานจอไม่สำเร็จ: {e}")

    # ไอคอนที่อยู่บนหน้า Lobby (MAIN STAGE) - เจออันใดอันหนึ่ง = เข้าเกมได้แล้ว
    # วัดจริงบนจอ: stoplogin 0.99 / gacha 0.99 / misson 0.98 / box1 0.95
    LOBBY_IMAGES = ("img/stoplogin.png", "img/gacha.png", "img/misson.png", "img/box1.png")

    def _at_lobby(self, similarity=0.85):
        """อยู่หน้า Lobby แล้วหรือยัง - คืนชื่อไอคอนที่เจอ หรือ None

        เดิมลูปกด BACK ดูแค่ stoplogin.png กับ cancel.png ถ้าสองตัวนี้โดนป๊อปอัพบัง
        (หรือ cancel ไม่มีอยู่จริงบนจอนั้น - วัดได้แค่ 0.43) บอทจะกด BACK ต่อจนครบ 30 ครั้ง
        = เสียเวลา ~10 วินาทีทุกครั้ง และเสี่ยงกด BACK เกินจนเด้งหน้าออกจากเกม
        """
        for path in self.LOBBY_IMAGES:
            if os.path.exists(path) and self.exists_in_cache(path, similarity=similarity):
                return os.path.basename(path)
        return None

    def _open_app_or_abort(self, where=""):
        """Launch app and return None on success, or a requeue/abort status string on failure."""
        if self.open_app():
            return None
        if getattr(self, "app_missing", False):
            print(f"[{self.device_id}] [APP] {where or 'open_app'}: ไม่พบแอปบนเครื่องนี้ - หยุดรอบนี้ทันที")
            return "app_missing"
        if getattr(self, "device_identity_issue", False):
            print(f"[{self.device_id}] [DEVICE-FP] {where or 'open_app'}: device identity ซ้ำ - หยุดรอบนี้ทันที")
            return "device_identity_skip"
        print(f"[{self.device_id}] [APP] {where or 'open_app'}: เปิดเกมไม่สำเร็จ - กู้ ADB แล้วลองใหม่ 1 ครั้ง")
        try:
            self._adb_recover_device()
        except Exception:
            pass
        if self.open_app():
            return None
        return "open_app_failed"

    def main_login(self, current_filename):
        print(f"[{self.device_id}] Starting Main Login...")
        windscribe_count_account()   # ครบ N ไอดี -> สลับ IP Windscribe (windscribe_rotate_every)
        self._login_fixid_count = 0  # Reset fixid counter for each new ID
        self._login_refresh_count = 0  # Reset refresh(no fixid) counter for each new ID
        self._fixid_seen = False
        self._wg_net_hits = 0
        self._wg_recover_n = 0       # โควตาเคลียร์แอป+ปิด/เปิด VPN เมื่อเจอ Unstable network (ต่อไอดี)
        self._fixid_switch_n = 0     # Authentication failed กี่ครั้งแล้วในไอดีนี้ (เกิน 10 = ไฟล์เสีย)
        self._ruby_ticket = None     # ค่า ruby/ตั๋วของไอดีก่อน ห้ามติดมาไอดีนี้
        self._account_level = None   # เลเวลของไอดีก่อน (ถ้าไอดีก่อนจบแบบ fail/timeout) ห้ามใช้คัดไอดีนี้

        # Clear app
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(0.8)
        
        # เปิดแอปด้วย am start (เร็วกว่าและเสถียรกว่าคลิก icon.png)
        _abort = self._open_app_or_abort("start")
        if _abort:
            return _abort
        sleep(1.5)
        
        # === Black Screen Check หลังเปิดแอพ (8 วิ ถ้ายังดำ/เทา > 75% → clear + restart) ===
        for black_attempt in range(3):  # ลองได้ 3 ครั้ง
            black_start = time.time()
            is_stuck = False
            while time.time() - black_start < 8:
                self.capture_screen()
                if self._screen is not None:
                    try:
                        _, thresh = cv2.threshold(self._screen, 50, 255, cv2.THRESH_BINARY_INV)
                        num_black = cv2.countNonZero(thresh)
                        total = self._screen.shape[0] * self._screen.shape[1]
                        black_ratio = num_black / total
                        if black_ratio < 0.85:
                            # จอสว่างแล้ว (>15% pixels not black)
                            print(f"[{self.device_id}] [BLACK] Screen OK! (app loaded)")
                            is_stuck = False
                            break
                        else:
                            is_stuck = True
                    except:
                        is_stuck = True
                else:
                    is_stuck = True
                sleep(0.5)
            
            if is_stuck:
                print(f"[{self.device_id}] [BLACK] Dark screen 8s after launch! (attempt {black_attempt+1}/3) Clearing...")
                self._wg_strike("จอดำหลังเปิดเกม")
                self.clear_and_restart()
                _abort = self._open_app_or_abort("black-screen")
                if _abort:
                    return _abort
                sleep(3)
            else:
                break  # แอพโหลดสำเร็จ ออกจาก loop
            
        loop_count = 0
        status = "unknown"
        event_passed = False  # หลังเจอ event.png แล้วหยุดเช็ค fixok
        self._wg_past_login = False   # ไอดีใหม่ -> กลับมาสลับ IP ได้จนกว่าจะผ่าน stoplogin
        self._play_stage_done = False  # ไอดีใหม่ -> ยังไม่ได้เล่นด่าน
        login_idle_loops = 0
        self._login_loop_start = time.time()       # จับเวลาเป็นวินาที (ไม่นับรอบ - บอทเร็วขึ้นแล้วรอบสั้นมาก)
        self._login_ui_seen_ts = time.time()

        
        while True:
            # 0. Check if background monitor triggered a restart
            if self._need_restart:
                print(f"[{self.device_id}] Main loop detected restart request from monitor.")
                self._need_restart = False
                # On restart, we continue the loop which will naturally restart the login flow
                self.clear_and_restart()
                if getattr(self, "_need_vpn_cycle", False):
                    self._need_vpn_cycle = False
                _abort = self._open_app_or_abort("need_restart")
                if _abort:
                    return _abort
                sleep(5)
                continue

            loop_count += 1
            if loop_count % 5 == 0:
                print(f"[{self.device_id}] Login loop iteration {loop_count}")

            self.capture_screen()

            # === fixaccep.png (ป๊อปอัพสีเทา DECLINE / ACCEPT) มักเด้งซ้อนทับทั้ง fixid และหน้า Event -> กดก่อนเสมอ ===
            if self.exists_in_cache("img/fixaccep.png", similarity=0.78):
                print(f"[{self.device_id}] [LOGIN] พบ fixaccep.png (ACCEPT) -> กดทันที")
                self.click("img/fixaccep.png", similarity=0.78)
                sleep(0.5)
                continue

            # === fixid (Authentication failed) มาแล้ว → ข้ามเช็คอื่นทั้งรอบ ไปจัดการ fixid ทันที ===
            #     (เดิมต้องผ่าน popup ลอย / เช็คแอพตาย / รอ fixokk ค้าง 5 วิ ก่อนถึงตา fixid เลยช้า)
            fixid_now = self.exists_in_cache("img/fixid.png", similarity=0.9)

            # login-kaiby may show login-sos2 as a floating popup without sos1/event.
            if not fixid_now and int(config.get("login-kaiby", 0) or 0) == 1 and self._screen is not None:
                _sos2_path = self._login_kaiby_img("img/login-kaiby/login-raid/login-sos2.bmp")
                _sos2_sim = float(config.get("login_kaiby_sos2_sim", 0.6))
                _sos2_match = self._best_match_any(self._screen, _sos2_path, self.NET_SCALES)
                if _sos2_match and _sos2_match[0] >= _sos2_sim:
                    _sos2_pos = (_sos2_match[1], _sos2_match[2])
                    print(f"[{self.device_id}] [LOGIN-KAIBY] เจอ login-sos2 ลอย (score {_sos2_match[0]:.2f}, x{_sos2_match[3]:.2f}) -> เริ่ม flow จาก SOS2 ที่ {_sos2_pos}")
                    self._login_kaiby_sos_sequence(tag="[LOGIN-KAIBY-FLOAT-SOS2]", sos2_pos=_sos2_pos)
                    continue

            # === เช็คว่าเกมยังรันอยู่จริงไหม (เช็คทุกๆ 15 รอบ ป้องกันหน่วง) ===
            if loop_count % 15 == 0 and not fixid_now:
                try:
                    pid_result = subprocess.run(
                        [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                        capture_output=True, text=True, timeout=5
                    )
                    if not pid_result.stdout.strip():
                        print(f"[{self.device_id}] [CRASH] App not running! Relaunching...")
                        _abort = self._open_app_or_abort("crash-loop-15")
                        if _abort:
                            return _abort
                        sleep(5)
                        continue
                except:
                    pass

            # ===== FLOATING POPUP CHECKS (กดแล้วทำงานต่อ) =====
            if not fixid_now:
                self.check_floating_popups()

            # (ลบ LOGIN-RECOVER ออก - ให้เหมือน ranger-gear.py ที่ไม่เคลียร์แอปเองตอนไม่เห็นหน้าล็อกอิน)

            # fixnetv3.png Check in login loop
            if self.exists_in_cache("img/fixnetv3.png", similarity=0.8) and self._wg_request_net_recover("login loop"):
                continue                      # ด้านบนของลูป (_need_restart) จะเคลียร์แอป + ปิด/เปิด VPN ให้
            if self.exists_in_cache("img/fixnetv3.png", similarity=0.8):
                print(f"[{self.device_id}] [POPUP] fixnetv3.png detected in login loop! Tapping (472, 361)...")
                self._maybe_rotate_on_net_popup("fixnetv3")
                self._adb_tap(472, 361)   # ป๊อปอัพเน็ต: กดผ่าน adb ตรง ๆ เหมือน bot-tiket
                sleep(0.5)
                continue

            # === fixokk.png Persistence Check (รอค้างครบ 5 วิ ถึงจะกด) — ยกเว้น popup fixid (กดทันทีด้านล่าง) ===
            if not fixid_now and self.exists_in_cache("img/fixokk.png", similarity=0.8):
                if not hasattr(self, '_fixokk_start_time') or self._fixokk_start_time is None:
                    self._fixokk_start_time = time.time()
                    if getattr(self, '_fixid_seen', False):
                        # เคยเจอ fixid ในไอดีนี้แล้ว -> ไม่ต้องรอ 5 วิ กด fixokk เลย
                        print(f"[{self.device_id}] เจอ fixokk.png (เคยเจอ fixid แล้ว) -> กดเลย")
                        self.click("img/fixokk.png", similarity=0.8)
                        self._fixokk_start_time = None
                        sleep(2)
                    else:
                        print(f"[{self.device_id}] Detected fixokk.png... waiting 5s")
                elif getattr(self, '_fixid_seen', False) or time.time() - self._fixokk_start_time >= 5:
                    print(f"[{self.device_id}] ⚠️ fixokk.png ค้างอยู่ครบ 5 วินาที! ทำการกด...")
                    self.click("img/fixokk.png", similarity=0.8)
                    self._fixokk_start_time = None
                    sleep(2)
            else:
                self._fixokk_start_time = None

            # === alert2.png Persistence Check (รอ LINE GAME WebView โหลด; 12s soft-rotate, 25s clear app) ===
            if self.exists_in_cache("img/alert2.png", similarity=0.8):
                _a2_timeout = float(config.get("alert2_timeout_sec", 25) or 25)
                if not hasattr(self, '_alert2_start_time') or self._alert2_start_time is None:
                    self._alert2_start_time = time.time()
                    self._alert2_soft_rotated = False
                    print(f"[{self.device_id}] Detected alert2.png... waiting {_a2_timeout:.0f}s to clear app")
                else:
                    _a2_elapsed = time.time() - self._alert2_start_time
                    if _a2_elapsed >= _a2_timeout:
                        print(f"[{self.device_id}] ⚠️ alert2.png ค้างอยู่ครบ {_a2_timeout:.0f} วินาที! เคลียร์แอพและเข้าใหม่...")
                        if not _direct_game_only() and (_webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))):
                            self._proxy_verified_ok = False
                            self._proxy_had_fail = True
                            self._need_tproxy_repair = True
                        self._wg_strike("LINE GAME ค้าง")
                        self.clear_and_restart()
                        _abort = self._open_app_or_abort("alert2")
                        if _abort:
                            return _abort
                        self._alert2_start_time = None
                        self._alert2_soft_rotated = False
                        sleep(3)
                        continue
                    elif _a2_elapsed >= max(8.0, _a2_timeout * 0.48) and not getattr(self, "_alert2_soft_rotated", False):
                        self._alert2_soft_rotated = True
                        if not _direct_game_only() and (_webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))):
                            self._net_last_rot_ts = time.time()
                            _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)
            else:
                self._alert2_start_time = None
                self._alert2_soft_rotated = False

            # === White WebView Error Check ("Webpage not available / net::ERR_TIMED_OUT") ===
            # หน้า WebView โหลดไม่ขึ้นจะเป็นพื้นขาวล้วน >= 88% (ไม่ใช่ alert2.png และไม่ใช่ checkline.png)
            # เดิมไม่มีตัวจับ -> ค้างหน้าขาวรอจนครบ 500 วิ!
            # แก้: ค้างครบ 3 วิ -> สลับ Proxy + กด BACK 1 ครั้ง ; ค้างครบ 8 วิ -> สลับ Proxy + ปิดเปิดเกมใหม่ทันที (ไม่ลบ XML)
            _is_white_err = False
            if self._screen is not None and self._alert2_start_time is None:
                try:
                    _w_ratio = float(np.count_nonzero(self._screen >= 235)) / float(self._screen.size or 1)
                    if _w_ratio >= 0.88 and not self.exists_in_cache("img/checkline.png", similarity=0.75):
                        _is_white_err = True
                except Exception:
                    _is_white_err = False
            if _is_white_err:
                _w_now = time.time()
                if not getattr(self, "_white_webview_start", None):
                    self._white_webview_start = _w_now
                    self._white_webview_backed = False
                    print(f"[{self.device_id}] [WEBVIEW] พบหน้าขาว (Webpage not available / โหลดไม่ขึ้น) - จับเวลา 8 วิ...")
                else:
                    _w_dur = _w_now - self._white_webview_start
                    if _w_dur >= 3.0 and not getattr(self, "_white_webview_backed", False):
                        self._white_webview_backed = True
                        if _webshare_mode():
                            self._proxy_verified_ok = False
                            self._proxy_had_fail = True
                            _signal_host_vpn_rotate(f"alert2-clear-webview {self.device_id}")
                        print(f"[{self.device_id}] [WEBVIEW] หน้าขาวค้าง 3 วิ -> สลับ Proxy + กด BACK เพื่อโหลดใหม่")
                        self.adb_shell("input keyevent 4")
                        sleep(1.0)
                    elif _w_dur >= 8.0:
                        print(f"[{self.device_id}] ⚠️ [WEBVIEW] หน้าขาว (Webpage not available) ค้างครบ 8 วิ -> สลับ Proxy + ปิดเปิดเกมใหม่!")
                        if _webshare_mode():
                            self._proxy_verified_ok = False
                            self._proxy_had_fail = True
                            _signal_host_vpn_rotate(f"alert2-clear-webview {self.device_id}")
                        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                        sleep(1.5)
                        _abort = self._open_app_or_abort("webview-white")
                        if _abort:
                            return _abort
                        self._white_webview_start = None
                        self._white_webview_backed = False
                        sleep(3)
                        continue
            else:
                self._white_webview_start = None
                self._white_webview_backed = False


            # === fixid1.png → failed ทันที ===
            if self.exists_in_cache("img/fixid1.png", similarity=0.95):
                print(f"[{self.device_id}] Found fixid1.png! -> login-failed immediately")
                self._fixid_fail = True   # ครบเงื่อนไข fixid -> ส่ง login-failed ได้
                self._login_fixid_count = 0
                return "failed"

            # === fixid.png Check (เช็คทุกรอบ) -> fixokk ทันที -> refresh -> check ===
            if fixid_now:
                self._fixid_seen = True   # จำไว้: ต่อจากนี้เจอ fixokk กดทันที
                self._fixokk_start_time = None
                # กด OK ปิด popup ก่อนเลย (ไม่ต้องรอคิว auth) แล้วค่อยไปหา refresh
                self._click_fixid_ok()
                # Authentication failed ซ้ำเกิน wg_fixid_max_switch (10) ครั้งในไอดีนี้ (เปลี่ยน IP แล้วก็ยังโดน)
                # = ไฟล์เสีย -> ข้ามไฟล์นี้ ส่ง login-failed
                self._fixid_switch_n = getattr(self, "_fixid_switch_n", 0) + 1
                if self._fixid_switch_n > int(config.get("wg_fixid_max_switch", 10)):
                    print(f"[{self.device_id}] Authentication failed เกิน {self._fixid_switch_n - 1} ครั้ง (เปลี่ยน IP แล้วยังโดน) "
                          f"- นับว่าไฟล์เสีย ส่ง login-failed")
                    self._fixid_fail = True
                    self._fixid_bad_file = True   # ข้ามขั้นกู้ไฟล์ (recover) ส่ง login-failed เลย
                    self._login_fixid_count = 0
                    return "failed"
                # Authentication failed ตอนต่อ VPN = IP นี้โดนบล็อก -> ปิดเกม + เปลี่ยน IP ทันที + เปิดเกมใหม่ (วนไปเรื่อย ๆ)
                if (int(config.get("wg_fixid_switch", 1) or 0)
                        and self._wg_request_net_recover("Authentication failed", switch_now=True)):
                    self._login_fixid_count = 0
                    sleep(2)
                    continue
                if not self._auth_take_turn("auth"):
                    sleep(1)
                    continue
                try:
                    self._login_fixid_count += 1
                    print(f"[{self.device_id}] Found fixid.png ({self._login_fixid_count}/15), fixok -> refresh -> check...")
                    if (_webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))) and self._login_fixid_count in (2, 4, 6, 8, 10, 12):
                        self._proxy_verified_ok = False
                        self._proxy_had_fail = True
                        self._net_last_rot_ts = time.time()
                        _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)
                    
                    if self._login_fixid_count >= 15:
                        print(f"[{self.device_id}] fixid limit reached (15 times)! Failing...")
                        if _webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id)):
                            self._proxy_verified_ok = False
                            self._proxy_had_fail = True
                            self._net_last_rot_ts = time.time()
                            print(f"[{self.device_id}] [WEBSHARE] ติด fixid ครบ 15 รอบ -> สลับ Proxy ทันที!")
                            _signal_host_vpn_rotate(f"alert2-clear fixid-15 {self.device_id}", device_id=self.device_id)
                        self._fixid_fail = True   # ครบเงื่อนไข fixid -> ส่ง login-failed ได้
                        self._wg_auth_failed()
                        self._wg_strike("fixid ครบ 15")
                        self._login_fixid_count = 0
                        return "failed"
                    
                    # 1) กด OK ไปแล้วตอนเจอ fixid (ด้านบน) -> ไปกด refresh ต่อเลย
                    
                    # 2) กด refresh
                    print(f"[{self.device_id}] Step 2: clicking refresh.png (10s timeout)...")
                    for _ in range(10): # Timeout 10s
                        self.capture_screen()
                        if self.exists_in_cache("img/refresh.png", similarity=0.8):
                            self.click("img/refresh.png", similarity=0.8)
                            print(f"[{self.device_id}] Clicked refresh.png")
                            self._wg_after_refresh()
                            sleep(0.5)
                            break
                        sleep(0.4)
                    
                    else:
                        # ครบเวลาแล้วไม่เจอ refresh.png - เดิมเงียบไปเฉย ๆ ไล่ไม่ได้ว่ารูปไม่แมตช์หรือจอไม่มา
                        _sc = self._match_score("img/refresh.png")
                        _shot = self._save_debug_screen("refresh-miss")
                        print(f"[{self.device_id}] [REFRESH] ไม่เจอ refresh.png (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                              + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))
                    # 3) รอ check.png (หรือ fixok/fixokk) แล้วกด
                    print(f"[{self.device_id}] Step 3: waiting for check.png (20s timeout)...")
                    check_wait_start = time.time()
                    while time.time() - check_wait_start < 20:
                        self.capture_screen()
                        _early_ok = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                        if _early_ok:
                            print(f"[{self.device_id}] Found {os.path.basename(_early_ok)}! Clicking...")
                            self.click(_early_ok, similarity=0.8)
                            sleep(0.3)
                            break
                        if self.exists_in_cache("img/check.png"):
                            print(f"[{self.device_id}] Found check.png! Clicking...")
                            self.click("img/check.png")
                            sleep(0.3)
                            # หลังกด check -> เช็ค fixid / fixok / fixokk / fikcheck ทันที
                            for _ in range(4):
                                self.capture_screen()
                                if self.exists_in_cache("img/fixid.png"):
                                    print(f"[{self.device_id}] Found fixid.png right after check! Re-routing...")
                                    break
                                _ok_hit = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                                if _ok_hit:
                                    print(f"[{self.device_id}] Found {os.path.basename(_ok_hit)} after check! Clicking...")
                                    self.click(_ok_hit, similarity=0.8)
                                    sleep(0.3)
                                    break
                                if self.exists_in_cache("img/fikcheck.png", similarity=0.8):
                                    print(f"[{self.device_id}] Found fikcheck.png after check! Clicking...")
                                    self.click("img/fikcheck.png", similarity=0.8)
                                    sleep(0.3)
                                    break
                                sleep(0.25)
                            break
                        sleep(0.25)
                    
                    continue
                finally:
                    self._auth_done("fixid")
                    self._clear_proxy_for_device()

            # === เจอ refresh.png (ไม่มี fixid) -> กด refresh -> check ===
            if self.exists_in_cache("img/refresh.png", similarity=0.8):
                if not self._auth_take_turn("refresh"):
                    sleep(0.4)
                    continue
                try:
                    self._login_refresh_count = getattr(self, "_login_refresh_count", 0) + 1
                    print(f"[{self.device_id}] Found refresh.png (no fixid, {self._login_refresh_count}/15), clicking refresh -> check...")
                    if _webshare_mode() and self._login_refresh_count in (3, 6, 9, 12):
                        self._proxy_verified_ok = False
                        self._proxy_had_fail = True
                        _signal_host_vpn_rotate(f"alert2-clear-refresh-{self._login_refresh_count} {self.device_id}")
                        sleep(0.2)
                    if self._login_refresh_count >= 15:
                        print(f"[{self.device_id}] refresh(no fixid) limit reached (15 times)! Failing...")
                        if _webshare_mode():
                            self._proxy_verified_ok = False
                            self._proxy_had_fail = True
                            _signal_host_vpn_rotate(f"fixid-15 {self.device_id}")
                        self._fixid_fail = True
                        self._wg_auth_failed()
                        self._wg_strike("refresh ครบ 15")
                        self._login_refresh_count = 0
                        self._login_fixid_count = 0
                        return "failed"
                    self.click("img/refresh.png", similarity=0.8)
                    self._wg_after_refresh()
                    sleep(0.5)
                    
                    check_wait_start = time.time()
                    while time.time() - check_wait_start < 60:
                        self.capture_screen()
                        _early_ok = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                        if _early_ok:
                            print(f"[{self.device_id}] Found {os.path.basename(_early_ok)}! Clicking...")
                            self.click(_early_ok, similarity=0.8)
                            sleep(0.3)
                            break
                        if self.exists_in_cache("img/check.png"):
                            print(f"[{self.device_id}] Found check.png! Clicking...")
                            self.click("img/check.png")
                            sleep(0.3)
                            # หลังกด check -> เช็ค fixid / fixok / fixokk ทันที
                            for _ in range(4):
                                self.capture_screen()
                                if self.exists_in_cache("img/fixid.png"):
                                    print(f"[{self.device_id}] Found fixid.png right after check! Re-routing...")
                                    break
                                _ok_hit = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                                if _ok_hit:
                                    print(f"[{self.device_id}] Found {os.path.basename(_ok_hit)} after check! Clicking...")
                                    self.click(_ok_hit, similarity=0.8)
                                    sleep(0.3)
                                    break
                                sleep(0.25)
                            break
                        sleep(0.25)
                    
                    continue
                finally:
                    self._auth_done("refresh")
                    self._clear_proxy_for_device()
            # ====================================================

            # Crash Check: ใช้ open_app แทนคลิก icon.png
            # ข้ามเมื่อเห็น stoplogin แล้ว (ไม่ต้องรอ pidof ~0.5 วิ ทุกรอบ) และเช็คแค่ทุก 3 รอบ
            _see_stop = self.exists_in_cache("img/stoplogin.png", similarity=0.8)
            if not _see_stop and loop_count % 3 == 0:
              try:
                pid_result = subprocess.run(
                    [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                    capture_output=True, text=True, timeout=5
                )
                if not pid_result.stdout.strip():
                    print(f"[{self.device_id}] App crashed during login. Relaunching...")
                    _abort = self._open_app_or_abort("crash-loop-3")
                    if _abort:
                        return _abort
                    sleep(5)
                    loop_count = 0
                    continue
              except:
                pass
            
            # fixalerterror1 Check
            if self.exists_in_cache("img/fixalerterror1.png"):
                print(f"[{self.device_id}] Alert error detected. Dimissing...")
                self.click("img/fixalerterror1.png")
                sleep(1)
                loop_count = 0
                continue

            # fixcak.png Check
            if self.exists_in_cache("img/fixcak.png"):
                print(f"[{self.device_id}] Fixcak detected (fix bug login). Dismissing...")
                self.click("img/fixcak.png")
                sleep(1)
                loop_count = 0
                continue
                
            # ไก่บี้ทุกแบบ (เฉพาะเมื่อเปิด kaibyskip)
            if config.get("kaibyskip", 0) == 1:
                kaiby_hit = self.find_kaiby(similarity=0.8)
                if kaiby_hit:
                    print(f"[{self.device_id}] ⚠️ พบ {kaiby_hit}! (ไก่บี้เด้งระหว่าง Login) เคลียร์แอพและส่งเข้าโฟลเดอร์ kaiby...")
                    self.clear_and_restart()
                    sleep(1)
                    return "kaiby"
                
            # *** SUCCESS -> Just Login and Backup ***
            lobby_marker = self._at_lobby(similarity=0.8)
            if lobby_marker:
                print(f"[{self.device_id}] [LOBBY] พบ {lobby_marker} - ยืนยันว่าเข้าเกมแล้ว")
                # [BINGO] ป๊อปอัพบิงโกที่เด้งหลัง login - เคลียร์ก่อนขั้นอื่นทั้งหมด
                # เจอ bingo.bmp -> กด bingo1.bmp -> รัว ESC จนเจอ cancel -> กด cancel
                # แล้วหยุด (จากนั้นไปทำงานตาม config ตามปกติ)
                # หา 3 วิ เผื่อป๊อปอัพยังเด้งไม่ทันตอนเจอ stoplogin พอดี
                bingo_deadline = time.time() + float(config.get("bingo_check_sec", 0.6))
                while time.time() < bingo_deadline:
                    if self.exists_in_cache("img/bingo.bmp", similarity=0.8):
                        print(f"[{self.device_id}] [BINGO] เจอ bingo.bmp - กด bingo1.bmp")
                        if self.exists_in_cache("img/bingo1.bmp", similarity=0.8):
                            self.click("img/bingo1.bmp", similarity=0.8)
                        else:
                            print(f"[{self.device_id}] [BINGO] [WARN] ไม่เจอปุ่ม bingo1.bmp - ข้ามไปรัว ESC เลย")
                        sleep(0.8)

                        # รัว ESC ไปเรื่อย ๆ ไม่มีเพดาน จนกว่าจะเจอ cancel
                        # (ตาข่ายกันค้างถาวรคือ 500s inactivity ใน capture_screen
                        #  ซึ่งจะโยน RestartTimeoutError ให้ลูปใหญ่จัดการเอง)
                        esc_i = 0
                        while True:
                            esc_i += 1
                            self.adb_shell("input keyevent 4")
                            sleep(0.6)
                            self.capture_screen()
                            if self.exists_in_cache("img/cancel.png"):
                                print(f"[{self.device_id}] [BINGO] ESC ครั้งที่ {esc_i} เจอ cancel - กด cancel แล้วหยุด")
                                self.click("img/cancel.png")
                                sleep(0.4)
                                break
                            if esc_i % 10 == 0:
                                print(f"[{self.device_id}] [BINGO] รัว ESC ไปแล้ว {esc_i} ครั้ง - ยังไม่เจอ cancel รัวต่อ")
                        self.capture_screen()
                        break
                    sleep(0.25)
                    self.capture_screen()

                # DIST handling is part of the optional login-kaiby flow.
                _login_kaiby_enabled = int(config.get("login-kaiby", 0) or 0) == 1
                if _login_kaiby_enabled:
                    print(f"[{self.device_id}] stoplogin found, checking for fixbylv/distcheck/distskip...")
                else:
                    print(f"[{self.device_id}] stoplogin found, login-kaiby is off - skipping DIST and continuing configured tasks")
                found_distcheck = False
                found_distskip_early = False
                found_fixbylv = False
                _dist_deadline = time.time() + float(config.get("stoplogin_check_sec", 2.5))
                while _login_kaiby_enabled and time.time() < _dist_deadline:
                    # เช็ค fixbylv ก่อน โดยใช้ fixbylv1.bmp ("for you") เป็นตัวจับสัญญาณ (anchor) เท่านั้น
                    # -> จะเข้าขั้นตอน fixbylv ก็ต่อเมื่อเจอ fixbylv1.bmp เท่านั้น (กัน fixbylv2-9 ปุ่มต่างๆ ทำงานเองโดยผิด)
                    # -> similarity 0.7: fixbylv1 เป็นข้อความ ค่าจริงมักได้ ~0.75 (0.8 สูงไปเลยจับไม่ติด)
                    #    วัดจริงบนจอที่ไม่มีข้อความนี้ได้แค่ ~0.35 จึงมี margin เหลือเยอะ ไม่เสี่ยง false match
                    if self.exists_in_cache("img/fixbylv1.bmp", similarity=0.7):
                        found_fixbylv = True
                        break
                    if self.exists_in_cache("img/distcheck.png"):
                        found_distcheck = True
                        break
                    if self.exists_in_cache("img/distskip.png"):
                        found_distskip_early = True
                        break
                    sleep(0.2)  # เช็คถี่ขึ้น เจอแล้วไปขั้น dist ทันที
                    self.capture_screen()
                
                if found_distskip_early:
                    print(f"[{self.device_id}] [DIST] distskip.png found early! Handling sequence...")
                    self.click("img/distskip.png", similarity=0.8)
                    sleep(0.4)
                    
                    print(f"[{self.device_id}] [DIST] Waiting for stagespecal.png...")
                    while not self.exists("img/stagespecal.png", similarity=0.8):
                        sleep(0.4)
                    self.click("img/stagespecal.png", similarity=0.8)
                    sleep(0.4)

                    print(f"[{self.device_id}] [DIST] Waiting and clicking backdist.png until gone...")
                    # Wait for it to appear first
                    while not self.exists("img/backdist.png", similarity=0.8):
                        sleep(0.4)
                    # Click until it disappears
                    while True:
                        self.capture_screen()
                        if self.exists_in_cache("img/backdist.png", similarity=0.8):
                            self.click("img/backdist.png", similarity=0.8)
                            sleep(0.6)
                        else:
                            break

                    print(f"[{self.device_id}] [DIST] Waiting and clicking backdist1.png until gone...")
                    # Wait for it to appear first
                    while not self.exists("img/backdist1.png", similarity=0.8):
                        sleep(0.4)
                    # Click until it disappears
                    while True:
                        self.capture_screen()
                        if self.exists_in_cache("img/backdist1.png", similarity=0.8):
                            self.click("img/backdist1.png", similarity=0.8)
                            sleep(0.6)
                        else:
                            break
                    
                    print(f"[{self.device_id}] [DIST] dist sequence complete.")

                elif found_distcheck:
                    print(f"[{self.device_id}] [DIST] distcheck.png found! Entering full dist sequence...")
                    
                    # === Check for kaibyswap_shop.png before proceeding (if configured) ===
                    kaibyskip_enabled = config.get("kaibyskip", 0)
                    kaibycheck_enabled = config.get("kaibycheck", 0)
                    
                    if kaibycheck_enabled == 1:
                        print(f"[{self.device_id}] config kaibycheck=1: Skipping kaibyswap_shop check, proceeding normally...")
                    elif kaibyskip_enabled == 1:
                        print(f"[{self.device_id}] config kaibyskip=1: Checking for kaibyswap_shop.png (3s)...")
                        kaibyswap_found = False
                        kaiby_start = time.time()
                        while time.time() - kaiby_start < 3:
                            self.capture_screen()
                            if self.exists_in_cache("img/kaibyswap_shop.png"):
                                kaibyswap_found = True
                                break
                            sleep(0.3)
                        
                        if kaibyswap_found:
                            print(f"[{self.device_id}] ⚠️ Found kaibyswap_shop.png before DIST! Returning kaiby...")
                            self.clear_and_restart()
                            return "kaiby"
                    # ====================================================================

                    # 1. รอเจอ dist1.png แล้วกดซ้ำๆ จนกว่าจะเจอ waitdist.png ค่อยหยุด
                    print(f"[{self.device_id}] [DIST] Waiting for dist1.png (click repeatedly until waitdist appears)...")
                    dist_pos = None
                    dist1_start = time.time()
                    while dist_pos is None:
                        if time.time() - dist1_start > 120:
                            print(f"[{self.device_id}] [DIST] Timeout waiting for waitdist.png (120s). Skipping.")
                            break
                        self.capture_screen()
                        if self.check_error_images() == "icon": self.open_app()
                        # เจอ waitdist ค่อยหยุด
                        dist_pos = self._find_in_screen("img/waitdist.png", similarity=0.8)
                        if dist_pos:
                            print(f"[{self.device_id}] [DIST] Found waitdist at {dist_pos} - stop clicking dist1")
                            break
                        # ยังไม่เจอ waitdist -> กด dist1.png ซ้ำๆ
                        if self.exists_in_cache("img/dist1.png", similarity=0.8):
                            self.click("img/dist1.png", similarity=0.8)
                            print(f"[{self.device_id}] [DIST] Clicked dist1.png")
                        sleep(0.4)

                    # 2. หลังเจอ waitdist -> กด BACK รัวๆ จนเจอ cancel.png แล้วกด cancel -> ไปขั้นตอน distskip เลย
                    if dist_pos:
                        print(f"[{self.device_id}] [DIST] waitdist found - spamming BACK until cancel.png appears...")
                        back_press_count = 0
                        while True:
                            self.adb_shell("input keyevent 4 4 4")
                            back_press_count += 3
                            print(f"[{self.device_id}] [DIST] Triple Back spam! (Total: {back_press_count})")
                            sleep(0.1)
                            self.capture_screen()
                            if self.exists_in_cache("img/cancel.png", similarity=0.8):
                                print(f"[{self.device_id}] [DIST] cancel.png appeared - clicking cancel, stop back spam")
                                self.click("img/cancel.png", similarity=0.8)
                                sleep(0.4)
                                break
                            # BACK รัว ๆ อาจกดเกมเด้งออก -> เช็ค pidof ทุกครั้ง
                            if self._app_is_gone():
                                print(f"[{self.device_id}] [DIST] เกมเด้งออก (pidof ไม่เจอ LGRGS) หลัง BACK spam - "
                                      f"restart ตั้งแต่ start แอพ")
                                raise RestartTimeoutError("DIST: game crashed during BACK spam")
                            if back_press_count >= 30:
                                print(f"[{self.device_id}] [DIST] BACK spam reached 30 - proceeding to distskip step")
                                break

                    # 2.5 แวะหา fixbylv1.bmp อีก 3 วิ - เจอค่อยเข้าลูป fixbylv / ไม่เจอข้ามไป distskip เลย
                    print(f"[{self.device_id}] [DIST] Checking for fixbylv1.bmp (3s)...")
                    fixbylv_found_mid = False
                    fixbylv_check_start = time.time()
                    while time.time() - fixbylv_check_start < 3:
                        self.capture_screen()
                        if self.exists_in_cache("img/fixbylv1.bmp", similarity=0.7):
                            fixbylv_found_mid = True
                            break
                        sleep(0.3)
                    if fixbylv_found_mid:
                        print(f"[{self.device_id}] [DIST] fixbylv1 found! Running fixbylv sequence...")
                        self.run_fixbylv_sequence()
                    else:
                        print(f"[{self.device_id}] [DIST] fixbylv1 not found in 3s - skipping to distskip step")

                    # 6. distskip -> stagespecal.png -> backdist -> กด ESC
                    # ระหว่างรอทุก wait loop: เช็ค pidof เกมทุก 5s - ถ้าเกมเด้งออก restart ตั้งแต่ start แอพ
                    def _dist_app_guard(_tag):
                        if self._app_is_gone():
                            print(f"[{self.device_id}] [DIST] เกมเด้งออก (pidof ไม่เจอ LGRGS) ระหว่าง {_tag} - "
                                  f"restart ตั้งแต่ start แอพ")
                            raise RestartTimeoutError(f"DIST: game crashed during {_tag}")

                    # timeout สั้น (10s) + exit เร็วถ้า template file หาย - กันค้างยาวแล้วไม่ไปต่อ config tasks (ruby/ticket/รับของ)
                    _dist_wait_sec = float(config.get("dist_step_wait_sec", 10))

                    def _dist_wait(name, path):
                        if not os.path.exists(path):
                            print(f"[{self.device_id}] [DIST] {name} file ไม่มี ({path}) - ข้าม")
                            return False
                        print(f"[{self.device_id}] [DIST] Waiting for {name} (max {_dist_wait_sec:.0f}s)...")
                        _t0 = time.time()
                        while not self.exists(path, similarity=0.8):
                            if time.time() - _t0 > _dist_wait_sec:
                                print(f"[{self.device_id}] [DIST] {name} ไม่โผล่ใน {_dist_wait_sec:.0f}s - ข้าม")
                                return False
                            _dist_app_guard(f"wait {name}")
                            sleep(0.4)
                        return True

                    if _dist_wait("distskip", "img/distskip.png"):
                        self.click("img/distskip.png", similarity=0.8)
                        sleep(0.4)

                    if _dist_wait("stagespecal", "img/stagespecal.png"):
                        self.click("img/stagespecal.png", similarity=0.8)
                        sleep(0.4)

                    if _dist_wait("backdist", "img/backdist.png"):
                        while True:
                            self.capture_screen()
                            if self.exists_in_cache("img/backdist.png", similarity=0.8):
                                self.click("img/backdist.png", similarity=0.8)
                                sleep(0.6)
                            else:
                                break

                    if _dist_wait("backdist1", "img/backdist1.png"):
                        while True:
                            self.capture_screen()
                            if self.exists_in_cache("img/backdist1.png", similarity=0.8):
                                self.click("img/backdist1.png", similarity=0.8)
                                sleep(0.6)
                            else:
                                break

                    print(f"[{self.device_id}] [DIST] dist sequence complete.")

                elif found_fixbylv:
                    # [FIXBYLV] เจอ fixbylv1 -> เข้าลูปกด fixbylv1-9
                    print(f"[{self.device_id}] [FIXBYLV] fixbylv detected!")
                    self.run_fixbylv_sequence()


                print(f"[{self.device_id}] Login successful! (stoplogin detected)")
                self._wg_past_login = True   # ผ่าน stoplogin แล้ว ไม่สลับ IP อีก
                self._proxy_verified_ok = True
                self._proxy_had_fail = False
                self._net_popup_streak = 0
                self._wg_ok()
                self._wg_auth_fail = 0
                self._close_lobby_popups()    # ปิดป๊อปอัพอีเวนต์ที่ทับ Lobby ก่อนทำงานตาม config (check-lv / ruby / ฯลฯ)
                if int(config.get("wg_after_login", 0) or 0):
                    self._ensure_wireguard()   # ล็อกอินผ่านแล้ว -> ค่อยต่อ VPN (เซิร์ฟ LINE ไม่ยอมให้ล็อกอินผ่าน VPN)
                self._auto_cap_rt = False
                if int(config.get("auto_cap", 0) or 0):
                    try:
                        self.process_auto_cap()   # ผลอยู่ที่ self.auto_cap_found
                    except RestartTimeoutError:
                        raise
                    except Exception as _e:
                        print(f"[{self.device_id}] [AUTO-CAP] error: {_e}")
                if any(int(config.get(k, 0) or 0) for k in ("play30", "play100", "play150")):
                    # ยืนยันก่อนเริ่ม misson: ต้องเจอ verify-kaiby ใน play_stage_verify_sec (default 10s)
                    # ไม่เจอ -> จบไอดีนี้เลย ส่งไฟล์ไป no-kaiby/ ชื่อเดิม แล้วเริ่มไอดีใหม่
                    self.capture_screen()
                    if not self._login_kaiby_wait_click(
                            "img/auto-play-stage/verify-kaiby.png",
                            float(config.get("play_stage_verify_sec", 10)), 0.8, tap=False):
                        print(f"[{self.device_id}] [PLAY-STAGE] ไม่เจอ verify-kaiby - จบไอดีนี้ ส่งไป no-kaiby/")
                        self.clear_and_restart()
                        return "no_kaiby"
                    print(f"[{self.device_id}] [PLAY-STAGE] เจอ verify-kaiby - ยืนยันแล้ว เริ่ม misson")
                    # เคลียร์ tutorial popup (gacha intro / "You've seen this place...") ก่อน
                    try:
                        self._ps_dismiss_tutorial_then_fixstage()
                    except Exception as _e:
                        print(f"[{self.device_id}] [TUT-SKIP] error: {_e}")
                    try:
                        # ส่งออก play-stage30-100-150/ เฉพาะเล่นได้จริงอย่างน้อย 1 ด่าน (ไม่เจอด่านเลย = ไฟล์ไปทางปกติ)
                        self._play_stage_done = bool(self.process_auto_play_stage())
                    except RestartTimeoutError:
                        raise
                    except self._PSNoKaiby:
                        print(f"[{self.device_id}] [PLAY-STAGE] ด่าน 30 เกิน "
                              f"{config.get('play_stage30_timeout', 60)}s - clear app ส่งไป no-kaiby/")
                        self.clear_and_restart()
                        return "no_kaiby"
                    except self._PSLockStage:
                        print(f"[{self.device_id}] [PLAY-STAGE] lockstage ค้างครบ "
                              f"{config.get('play_stage_lockstage_sec', 20)}s - clear app + ไอดีใหม่")
                        self.clear_and_restart()
                        return "lockstage"
                    except Exception as _e:
                        print(f"[{self.device_id}] [PLAY-STAGE] error: {_e}")

                # --- เช็คเลเวลบัญชี (config "check_lv") - อ่านครั้งเดียวตรงนี้ ---
                #     จำเลเวลไว้เฉย ๆ แล้ว "ทำงานตาม config ต่อตามปกติ" (event/กล่อง/สุ่ม/7วัน)
                #     ตอนจบไฟล์ handle_success จะเอาเลเวลนี้ไปคัดลงโฟลเดอร์ให้เอง
                #     อยากให้จบทันทีหลังอ่านเลเวล (ไม่ทำงานอื่นเลย) -> ตั้ง config "lv_only": 1
                _lv = None
                if config.get("check_lv", 0):
                    _lv = self.read_account_level()
                    if _lv is not None:
                        self._account_level = _lv
                        self.update_gui_status(f"Level {_lv}", "working")

                # --- เช็ค Ruby/ตั๋ว (config "check_ruby_ticket") - ทำหลังอ่านเลเวลเสมอ ---
                #     ผลไปอยู่หน้าชื่อไฟล์ตอนส่งออก: ruby[x]+ticket[y]+ชื่อเดิม (แบบ ranger-gear.py)
                #     โหมดคัดเลเวลอย่างเดียว (lv_only) = อ่านตรงนี้เลยแล้วจบ
                #     โหมดทำงานต่อ = ไปอ่านตอนท้ายหลังกล่อง/สุ่ม/สแกน (ค่าจะได้เป็นยอดสุดท้าย เหมือน ranger-gear)
                #     เลเวลเกินเกณฑ์ (กลุ่ม lv5+) = ไม่ต้องเช็ค ruby/ตั๋ว เคลียร์แล้วคัดไฟล์เลย
                _rt_done = False
                if _lv is not None and _lv > int(config.get("lv_threshold", 4)):
                    if config.get("check_ruby_ticket", 0):
                        self._ensure_ruby_ticket()
                        print(f"[{self.device_id}] [CHECK-LV] เลเวล {_lv} เกินเกณฑ์ - จัดไฟล์หลังเช็ก Ruby/Ticket แล้ว")
                    self.clear_and_restart()
                    return "lv_sorted"
                if config.get("check_ruby_ticket", 0) and config.get("check_lv", 0) and config.get("lv_only", 1):
                    self.update_gui_status("Ruby/Ticket Check", "working")
                    _ruby, _ticket = self.process_check_ruby_ticket()
                    self._ruby_ticket = (_ruby, _ticket)
                    _rt_done = True

                if config.get("check_lv", 0):
                    if _lv is not None:
                        # เปิดเช็คเลเวล = จบที่การคัดไอดี: เคลียร์/ปิดแอปทันที ไม่ทำงานตาม config ต่อ
                        # (อยากให้ทำ กล่อง/สุ่ม/7วัน ต่อหลังอ่านเลเวล -> ตั้ง "lv_only": 0)
                        if config.get("lv_only", 1):
                            print(f"[{self.device_id}] [CHECK-LV] เลเวล {_lv} - เคลียร์แอปแล้วคัดไฟล์เลย ไม่ทำงานอื่นต่อ")
                            self.clear_and_restart()
                            return "lv_sorted"
                        print(f"[{self.device_id}] [CHECK-LV] จดเลเวล {_lv} ไว้แล้ว - ทำงานตาม config ต่อตามปกติ")
                    elif config.get("lv_only", 1):
                        # อ่านไม่ได้ก็ไม่ต้องไปทำงานอื่น - ส่งเข้า login-success ตามเดิมแล้วไปไอดีถัดไป
                        print(f"[{self.device_id}] [CHECK-LV] อ่านเลเวลไม่ได้ - เคลียร์แอปแล้วไปไอดีถัดไป")
                        self.clear_and_restart()
                        return "success"
                    else:
                        print(f"[{self.device_id}] [CHECK-LV] อ่านเลเวลไม่ได้ - ไปทำงานตามปกติต่อ")

                # --- Mission Sequence (config misson=1) ---
                if config.get("misson", 0) == 1:
                    print(f"[{self.device_id}] config misson=1: Running mission sequence...")
                    self.update_gui_status("Mission Sequence")
                    self.process_mission_sequence()

                # --- NEW: Perform tasks and scans according to config ---
                ranger_results = {}
                gear_results = set()

                # 1. Post-Login Tasks (Boxes, 7-Day, etc.)
                self.update_gui_status("Post-Login Tasks")
                post_status = self.handle_post_login_tasks()
                if post_status == "restart":
                    print(f"[{self.device_id}] Post-login task requested restart.")
                    continue
                if post_status == "random-Fail":
                    print(f"[{self.device_id}] Post-login task failed (random/gacha).")
                    return "random-Fail"
                if post_status == "backup_complete":
                     print(f"[{self.device_id}] Backup complete during post-login. Success.")
                     return "success"
                if post_status == "kaiby":
                     print(f"[{self.device_id}] Kaiby detected during post-login tasks.")
                     return "kaiby"
                
                # 2. Ranger Scan (Strict check)
                if self.do_ranger == 1 or self.cfg.get("find_ranger") == 1:
                    self.update_gui_status("Ranger Scan")
                    ranger_results = self.process_find_ranger(current_filename)
                
                # 3. Gear Scan (Strict check for any gear toggle)
                if (self.do_gear == 1 or 
                    self.cfg.get("check-gear") == 1 or 
                    self.cfg.get("ruby-gear200") == 1 or 
                    self.cfg.get("random-gear") == 1):
                    self.update_gui_status("Gear Scan")
                    gear_results = self.process_check_gear(current_filename, ranger_results)

                # 3.5 เช็ค Ruby/ตั๋ว ตอนท้าย (หลังงานที่ใช้/ได้ ruby-ตั๋ว จบหมดแล้ว)
                if config.get("check_ruby_ticket", 0) and not _rt_done and not getattr(self, "_auto_cap_rt", False):
                    self.update_gui_status("Ruby/Ticket Check", "working")
                    self._ruby_ticket = self.process_check_ruby_ticket(from_lobby=False)

                # 4. Backup Results
                self.update_gui_status("Backing up")
                self.backup_ranger_results(ranger_results, gear_results)

                # Update stats for display
                if ranger_results or gear_results:
                    all_found = list(ranger_results.keys()) + list(gear_results)
                    ui_stats.update_hero(f"Found: {len(all_found)} items")
                else:
                    ui_stats.update_hero("Success")
                
                msg = f"[{self.device_id}] 🏆 Success Login & Tasks!"
                if GUI_INSTANCE:
                    GUI_INSTANCE.log("SUCCESS", msg)
                else:
                    print(msg)

                # Clear app and restart for next ID (Wait 8s as requested by user)
                print(f"[{self.device_id}] Success! Waiting 8s before clearing...")
                self.update_gui_status("Cleaning up")
                sleep(8.0)
                self.clear_and_restart()
                return "success"
                
            # ไก่บี้ทุกแบบ (High Priority) — เฉพาะเมื่อเปิด kaibyskip
            if config.get("kaibyskip", 0) == 1:
                reason = self.find_kaiby()
                if reason:
                    print(f"[{self.device_id}] ⚠️ {reason} detected! ปิดแอพและส่งเข้าโฟลเดอร์ kaiby...")
                    self.clear_and_restart()
                    return "kaiby"

            # Failed
            if self.exists_in_cache("img/login-failed.png"):
                print(f"[{self.device_id}] Login failed (login-failed.png detected)")
                self._wg_strike("login failed")
                self._login_fixid_count = 0
                return "failed"
                
            # Error/Reset
            error_found = self.check_error_images()
            
            if error_found:
                print(f"[{self.device_id}] Error image found: {error_found}. Resetting...")
                if error_found == "unkhow":
                    # เจอ unkhow -> ไม่เอาไฟล์นี้ไป login-success, requeue กลับ input-id
                    print(f"[{self.device_id}] [UNKHOW] กด unkhow + ส่งไฟล์กลับ input-id (ไม่เข้า login-success)")
                    self.click("img/unkhow.png")
                    sleep(2)
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                    sleep(2)
                    return "unkhow_requeue"
                if error_found == "fixbug":
                    self.click("img/fixbuglogin.png")
                    sleep(2)
                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                sleep(3)
                _abort = self._open_app_or_abort("error-reset")
                if _abort:
                    return _abort
                sleep(5)
                loop_count = 0
                continue
            
            # === fixok.png Check (เช็คตลอด แต่หยุดหลัง event) ===
            if not event_passed and self.exists_in_cache("img/fixok.png", similarity=0.8):
                print(f"[{self.device_id}] Found fixok.png! Clicking...")
                self.click("img/fixok.png", similarity=0.8)
                sleep(1)
                continue

            # Event / Popups -> กด event แล้วรัว BACK จนเจอ cancel.png หรือ stoplogin.png (Triple Back Mode)
            if self.exists_in_cache("img/event.png"):
                event_passed = True
                self._event_back_spam()

                # เช็ค event ซ้ำ - เจออีกก็รัว BACK อีก จนกว่าจะไม่เจอ event ติดกัน event_clear_sec (default 5s)
                clear_sec = float(config.get("event_clear_sec", 5))
                quiet_since = time.time()
                while time.time() - quiet_since < clear_sec:
                    self.capture_screen()
                    if self.exists_in_cache("img/event.png"):
                        self._event_back_spam()
                        quiet_since = time.time()
                        continue
                    if self.exists_in_cache("img/cancel.png"):
                        print(f"[{self.device_id}] [EVENT] เจอ cancel.png ระหว่างรอ - กด cancel")
                        self.click("img/cancel.png")
                        sleep(1)
                        quiet_since = time.time()
                        continue
                    sleep(0.5)
                print(f"[{self.device_id}] [EVENT] ไม่เจอ event {clear_sec:.0f}s แล้ว - จบขั้น event")

                # login-kaiby = 1 -> หลังรัว BACK ของ event แล้ว เคลียร์หน้า wheel / raid-boss ที่เด้งขึ้นมา
                if config.get("login-kaiby", 0) == 1:
                    self._login_kaiby_flow()

                continue

            
            # ไม่เข้าเงื่อนไขไหนเลยในรอบนี้ = "เห็นจอแต่ไม่มีอะไรให้กด"
            login_idle_loops += 1
            if login_idle_loops in (3, 10) or login_idle_loops % 30 == 0:
                self._report_login_screen(login_idle_loops)
            sleep(max(float(config.get("login_loop_delay", 0.6)), self._adb_backoff()))
            if time.time() - self._login_loop_start > float(config.get("login_timeout_sec", 900)):
                print(f"[{self.device_id}] Login timeout after {config.get('login_timeout_sec', 900)}s")
                status = "timeout"
                return status
        
        return status

    # ===== Auto play stage 30/100/150 (พอร์ตจาก mumu-login-kaiby/auto-playstage30-100-150.py) =====
    # config: play30 / play100 / play150 = 1 -> เข้าภารกิจแล้วเล่นด่านนั้น 1 รอบ (รูปอยู่ img/auto-play-stage/)

    class _PSRestart(Exception):
        """เจอ fixstage ระหว่างเล่นด่าน -> เคลียร์แล้วกลับไปวนหา misson ใหม่"""

    class _PSNoKaiby(Exception):
        """ด่าน 30 เริ่มรบไม่ได้ใน play_stage30_timeout (60s) -> เลเวลไม่ถึง: clear app + ส่ง no-kaiby/"""

    class _PSLockStage(Exception):
        """เจอ lockstage.png ค้างครบ play_stage_lockstage_sec (20s) -> จบไอดีนี้ clear + ไอดีใหม่"""

    def _ps_check_deadline(self):
        dl = getattr(self, "_ps_deadline", None)
        if dl and time.time() > dl:
            self._ps_deadline = None
            raise self._PSNoKaiby()

    def _ps_flow100(self, sim, tag, gated=True):
        """flow100: gated=True -> รอ checkpoint-flow100 ก่อน / gated=False -> กดเลยไม่ต้องรอ
        เจอ checkpoint (หรือ gated=False) -> กด _tap_xy รัว _taps ครั้ง (ทะลุ tutorial)
        คืน True = flow100 ทำงานจริง / False = gated แต่หา checkpoint ไม่เจอ"""
        if gated:
            _cp_to = float(config.get("play_flow100_checkpoint_timeout", 30))
            _deadline = time.time() + _cp_to
            _hit_name = None
            while time.time() < _deadline:
                self.capture_screen()
                self._ps_check_fixstage()
                _hit_name = self._ps_flow100_cp_hit(sim)
                if _hit_name is not None:
                    break
                sleep(0.5)
            if _hit_name is None:
                print(f"[{self.device_id}] [PLAY-STAGE] {tag}: ไม่เจอ checkpoint-flow100 (v/v2/v3) ใน {_cp_to:.0f}s - ข้าม flow100")
                return False
            print(f"[{self.device_id}] [PLAY-STAGE] {tag}: เจอ {_hit_name} - เริ่ม flow100")
        else:
            print(f"[{self.device_id}] [PLAY-STAGE] {tag}: เริ่ม flow100 (ไม่รอ checkpoint)")
        _fallback_xy = tuple(config.get("play_flow100_tap", [777, 475]))
        _step_sim = float(config.get("play_flow100_step_sim", 0.8))
        _step_wait = float(config.get("play_flow100_step_wait", 10))   # ค้างครบกี่วินาที = re-tap
        _step_max_retry = int(config.get("play_flow100_step_max_retry", 5))   # กันลูปไม่จบ 1 ภาพ
        _initial_scan = float(config.get("play_flow100_step_scan_sec", 5))   # รอดูภาพโผล่ครั้งแรกกี่วิ ไม่โผล่ = ข้าม
        _use_img_pos = bool(config.get("play_flow100_tap_image", True))   # กดที่พิกัดรูป (True) หรือพิกัดคงที่ (False)
        _priority_ids = list(config.get("play_flow100_priority_ids", [1, 4]))   # ภาพเน้นพิเศษ - เจอตรงไหนบี้ก่อน
        _priority_imgs = {_pi: self._login_kaiby_img(f"img/auto-play-stage/fix-stage100-{_pi}.bmp") for _pi in _priority_ids}

        def _bash_priority():
            """เจอ fix-stage100-{priority_ids} บนจอ -> กดก่อนเสมอ จนกว่าจะหายทุกตัว
            ติดกัน _stuck_threshold ครั้งบน -id เดียวกัน -> ลองกด cancel / next (fallback) เพื่อปลดล็อก"""
            _bashed = 0
            _max = int(config.get("play_flow100_priority_max", 40))
            _gap = float(config.get("play_flow100_priority_gap", 1.5))
            _stuck_threshold = int(config.get("play_flow100_priority_stuck", 5))
            _same_streak = {}   # {priority_id: ติดกันกี่ครั้ง}
            while _bashed < _max:
                self.capture_screen()
                _hit_pi = None
                _hit_pos = None
                for _pi in _priority_ids:
                    _p = self._find_in_screen(_priority_imgs[_pi], _step_sim)
                    if _p is not None:
                        _hit_pi = _pi
                        _hit_pos = _p
                        break
                if _hit_pi is None:
                    if _bashed:
                        print(f"[{self.device_id}] [PLAY-STAGE] {tag}: priority ({','.join(f'-{p}' for p in _priority_ids)}) หายหมดแล้ว (bash {_bashed} ครั้ง) - ไปต่อ")
                    return
                _same_streak[_hit_pi] = _same_streak.get(_hit_pi, 0) + 1
                # streak คงที่ครบ threshold -> ลอง fallback (cancel/next) หนึ่งรอบ แล้ว reset streak
                if _same_streak[_hit_pi] >= _stuck_threshold:
                    print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fix-stage100-{_hit_pi} ค้างกด {_stuck_threshold} ครั้งไม่หาย - ลอง fallback cancel/next")
                    _fb_hit = False
                    for _fb_name in ("cancel", "fix-nextstage30", "fix-nextstage30ok", "stageNext"):
                        for _ext in (".png", ".bmp"):
                            _fp = self._find_in_screen(self._login_kaiby_img(f"img/auto-play-stage/{_fb_name}{_ext}"), _step_sim)
                            if _fp is None:
                                _fp = self._find_in_screen(f"img/{_fb_name}{_ext}", _step_sim)
                            if _fp is not None:
                                print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fallback - เจอ {_fb_name}{_ext} - กด {_fp}")
                                self.tap(*_fp)
                                _fb_hit = True
                                break
                        if _fb_hit:
                            break
                    if not _fb_hit:
                        _nx = tuple(config.get("play_flow100_next_tap", [714, 679]))
                        print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fallback - ไม่เจอ cancel/next รูป -> กดพิกัดปุ่ม NEXT ตายตัว {_nx}")
                        self.tap(*_nx)
                    _same_streak[_hit_pi] = 0
                    _bashed += 1
                    sleep(_gap)
                    continue
                _xy = _hit_pos if _use_img_pos else _fallback_xy
                print(f"[{self.device_id}] [PLAY-STAGE] {tag}: PRIORITY - เจอ fix-stage100-{_hit_pi} ค้าง - กด {_xy} ({_bashed + 1}/{_max}, streak {_same_streak[_hit_pi]}/{_stuck_threshold})")
                self.tap(*_xy)
                _bashed += 1
                sleep(_gap)
            print(f"[{self.device_id}] [PLAY-STAGE] {tag}: priority ({','.join(f'-{p}' for p in _priority_ids)}) ยังค้างครบ {_max} รอบ bash - ยอมไปต่อ")

        _cancel_next_tap = tuple(config.get("play_flow100_next_tap", [714, 679]))
        _cancel_sim = float(config.get("play_flow100_cancel_sim", 0.8))

        def _try_cancel_shortcut():
            """หลัง fix-stage100-1 หาย -> ถ้าเจอ cancel บนจอ: กด cancel -> กด NEXT -> สั่งข้ามเหลือทั้งหมดไปทำ buyhelp"""
            self.capture_screen()
            _cp = self._find_in_screen(self._login_kaiby_img("img/cancel.png"), _cancel_sim)
            if _cp is None:
                _cp = self._find_in_screen("img/cancel.png", _cancel_sim)
            if _cp is None:
                return False
            print(f"[{self.device_id}] [PLAY-STAGE] {tag}: หลัง fix-stage100-1 - เจอ cancel {_cp} - กด cancel + NEXT -> ข้ามไป buyhelp")
            self.tap(*_cp)
            sleep(1.0)
            self.tap(*_cancel_next_tap)
            sleep(1.0)
            return True

        for i in range(1, 6):
            # ก่อนทำ step ไหนก็ตาม - เจอ priority บนจอ ให้บี้มันก่อน
            _bash_priority()
            # หลังบี้ -1 หาย -> เจอ cancel ขึ้นมา = ข้าม flow100 ที่เหลือ ไปทำ buyhelp เลย
            if _try_cancel_shortcut():
                return True
            _img = self._login_kaiby_img(f"img/auto-play-stage/fix-stage100-{i}.bmp")
            # รอให้ภาพโผล่ก่อน (เผื่อ animation ค่อย ๆ เข้า) - ไม่โผล่ใน _initial_scan วิ = ข้ามไป i+1
            _scan_deadline = time.time() + _initial_scan
            _pos = None
            while time.time() < _scan_deadline:
                self.capture_screen()
                _pos = self._find_in_screen(_img, _step_sim)
                if _pos is not None:
                    break
                sleep(0.5)
            if _pos is None:
                print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fix-stage100-{i} ไม่โผล่ใน {_initial_scan:.0f}s - ข้าม")
                continue
            _tap_xy = _pos if _use_img_pos else _fallback_xy
            print(f"[{self.device_id}] [PLAY-STAGE] {tag}: เจอ fix-stage100-{i} - กด {_tap_xy}")
            self.tap(*_tap_xy)
            for _retry in range(_step_max_retry):
                _hold_start = time.time()
                _still = True
                # นับถอยหลัง _step_wait วิ - log ทุก 2 วิ, ระหว่างนั้นถ้าภาพหาย = ไปต่อ
                while time.time() - _hold_start < _step_wait:
                    _remain = _step_wait - (time.time() - _hold_start)
                    print(f"[{self.device_id}] [PLAY-STAGE] {tag}: รอ fix-stage100-{i} หาย ({_remain:.0f}s)")
                    sleep(2)
                    self.capture_screen()
                    # ระหว่างรอ i ให้เช็ค priority (ไม่รวม i ปัจจุบัน) เสมอ - เจอ = หยุดรอแล้วบี้ priority ก่อน
                    _pri_hit = None
                    for _pi in _priority_ids:
                        if _pi == i:
                            continue
                        if self._find_in_screen(_priority_imgs[_pi], _step_sim) is not None:
                            _pri_hit = _pi
                            break
                    if _pri_hit is not None:
                        print(f"[{self.device_id}] [PLAY-STAGE] {tag}: PRIORITY - fix-stage100-{_pri_hit} โผล่ระหว่างรอ -{i} - กลับไปบี้ก่อน")
                        _bash_priority()
                        _still = False
                        break
                    _pos = self._find_in_screen(_img, _step_sim)
                    if _pos is None:
                        _still = False
                        break
                if not _still:
                    print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fix-stage100-{i} หายแล้ว - ไปต่อ")
                    break
                _tap_xy = _pos if _use_img_pos and _pos is not None else _fallback_xy
                print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fix-stage100-{i} ยังค้างครบ {_step_wait:.0f}s - กดซ้ำ {_tap_xy} (retry {_retry + 1}/{_step_max_retry})")
                self.tap(*_tap_xy)
            else:
                print(f"[{self.device_id}] [PLAY-STAGE] {tag}: fix-stage100-{i} ไม่หายครบ {_step_max_retry} รอบ - ข้ามไปต่อ")
        return True

    _FLOW100_CP_STEMS = ("checkpoint-flow100", "checkpoint-flow100v2", "checkpoint-flow100v3")

    def _ps_flow100_cp_hit(self, sim):
        """สแกน checkpoint-flow100 ทุก variant (v/v2/v3) ทั้ง .bmp และ .png + ลดเกณฑ์เป็น play_flow100_cp_sim (default 0.75)
        เจอตัวใดตัวหนึ่งคืนชื่อ, ไม่เจอคืน None"""
        _cp_sim = float(config.get("play_flow100_cp_sim", 0.75))
        _use = min(sim, _cp_sim)
        for _stem in self._FLOW100_CP_STEMS:
            for _ext in (".bmp", ".png"):
                if self._find_in_screen(self._login_kaiby_img(f"img/auto-play-stage/{_stem}{_ext}"), _use) is not None:
                    return f"{_stem}{_ext}"
        return None

    def _ps_float_flow100_check(self):
        """ขั้น play_stage: เจอ checkpoint-flow100 (v/v2/v3) ลอยที่ไหนก็ตาม -> break ทุกอย่าง เริ่ม flow100 ทันที
        ใช้ _ps_in_flow100 กันซ้อน (ไม่ให้ flow100 เรียกตัวเอง)
        เรียกจากทุก tick ของ _login_kaiby_wait_click + loop ที่รอ fix-backstage147/stage150"""
        if not getattr(self, "_ps_active", False):
            return
        if getattr(self, "_ps_in_flow100", False):
            return
        _sim = float(config.get("play_stage_similarity", 0.9))
        _hit = self._ps_flow100_cp_hit(_sim)
        if _hit is None:
            return
        print(f"[{self.device_id}] [PLAY-STAGE] เจอ {_hit} ลอยกลางงาน - break มาทำ flow100 เลย")
        self._ps_in_flow100 = True
        try:
            self._ps_flow100(_sim, "float", gated=False)
        finally:
            self._ps_in_flow100 = False

    def _raid_float_check(self):
        """ขั้น raid-boss: เจอ raid-boss3/raid-boss5 ลอยอยู่บนจอต่อเนื่องครบ retry_sec
        -> นัดกบ tutorial ก่อน (nudge) -> กด raid-boss ซ้ำ _n_taps ครั้ง (กันกดไม่ติด)
        เรียกจากทุก tick ของ _login_kaiby_wait_click ตอน _raid_float_active=True"""
        if not getattr(self, "_raid_float_active", False):
            return
        _retry_sec = float(config.get("login_kaiby_raid_boss_retry_sec", 7))
        _base = getattr(self, "_raid_float_base", "img/login-kaiby")
        _sim = float(config.get("login_kaiby_raid_float_sim", 0.8))
        _nd = tuple(config.get("login_kaiby_raid_nudge", [550, 190]))
        _n_taps = int(config.get("login_kaiby_raid_boss_retry_taps", 3))
        _tap_gap = float(config.get("login_kaiby_raid_boss_retry_gap", 0.25))
        _cool = float(config.get("login_kaiby_raid_boss_retry_cool", 2.0))
        _seen = getattr(self, "_raid_float_seen", None)
        if _seen is None:
            _seen = {}
            self._raid_float_seen = _seen
        _now = time.time()
        for i in (3, 5):
            _img = self._login_kaiby_img(f"{_base}/raid-boss/raid-boss{i}.bmp")
            _pos = self._find_in_screen(_img, _sim)
            if _pos is None:
                _seen.pop(i, None)
                continue
            _first = _seen.get(i)
            if _first is None:
                _seen[i] = _now
                continue
            if _now - _first >= _retry_sec:
                print(f"[{self.device_id}] [LOGIN-KAIBY] raid-boss{i} ลอยค้างครบ {_retry_sec:.0f}s - nudge {_nd} + tap พิกัดรูป {_pos} x{_n_taps}")
                # กดกบ tutorial ก่อนกันบัง
                self.tap(*_nd)
                sleep(0.3)
                for _t in range(_n_taps):
                    self.tap(*_pos)
                    sleep(_tap_gap)
                _seen[i] = _now + _cool   # cool-down กันกดถี่

    def _run_checkline_flow(self):
        """Ranger-gear checkline flow (clone of check_floating_popups L9747-9822)
        เรียกได้จากที่ไหนก็ได้ที่เจอ checkline.png - ยิง full sequence แบบ idempotent
        (click checkline -> check-l1 -> 4 checkboxes -> check-l4 -> check-ok1 -> รอ settle)
        return True ถ้า settle ก่อน 15s / False ถ้า popup ยังอยู่"""
        now = time.time()
        if now < getattr(self, "_checkline_cooldown_until", 0):
            return True   # cooldown active -> ถือว่าเคลียร์แล้ว
        print(f"[{self.device_id}] [CHECKLINE] running full sequence...")
        try:
            self.click("img/checkline.png", similarity=0.8)
        except Exception:
            pass
        sleep(0.5)

        # 1) wait + click check-l1 (<=60s)
        _t = time.time()
        while time.time() - _t < 60:
            try:
                self._raw_capture()
            except Exception:
                self.capture_screen()
            if self.exists_in_cache("img/check-l1.png", similarity=0.85):
                print(f"[{self.device_id}] [CHECKLINE] found + click check-l1")
                try: self.click("img/check-l1.png", similarity=0.85)
                except Exception: pass
                break
            sleep(0.3)

        # 2) tap 4 checkboxes (932,207) (930,279) (928,351) (928,423) - 72px spacing
        print(f"[{self.device_id}] [CHECKLINE] tap 4 checkboxes")
        for _x, _y in ((932, 207), (930, 279), (928, 351), (928, 423)):
            try: self.tap(_x, _y)
            except Exception: pass
            sleep(0.5)

        # 3) wait + click check-l4 (<=30s)
        _t = time.time()
        _l4_clicked = False
        while time.time() - _t < 30:
            try:
                self._raw_capture()
            except Exception:
                self.capture_screen()
            if self.exists_in_cache("img/check-l4.png", similarity=0.8):
                print(f"[{self.device_id}] [CHECKLINE] found + click check-l4")
                try: self.click("img/check-l4.png", similarity=0.8)
                except Exception: pass
                _l4_clicked = True
                break
            sleep(0.3)

        # 3b) fallback: ไม่เจอ check-l4 + popup ยังอยู่ -> tap Agree (430,475)
        if not _l4_clicked and self.exists_in_cache("img/checkline.png", similarity=0.8):
            print(f"[{self.device_id}] [CHECKLINE] check-l4 miss - tap Agree (430,475)")
            try: self.tap(430, 475)
            except Exception: pass
            sleep(0.5)

        # 4) wait + click check-ok1 (<=18s)
        for _ in range(60):
            try:
                self._raw_capture()
            except Exception:
                self.capture_screen()
            if self.exists_in_cache("img/check-ok1.png", similarity=0.8):
                print(f"[{self.device_id}] [CHECKLINE] found + click check-ok1 - DONE")
                try: self.click("img/check-ok1.png", similarity=0.8)
                except Exception: pass
                sleep(0.3)
                break
            sleep(0.3)

        # 5) wait popup clear + cooldown
        _deadline = time.time() + 15
        _settled = False
        while time.time() < _deadline:
            try:
                self._raw_capture()
            except Exception:
                self.capture_screen()
            if not self.exists_in_cache("img/checkline.png", similarity=0.8):
                _settled = True
                break
            sleep(0.3)
        self._checkline_cooldown_until = time.time() + (3 if _settled else 15)
        print(f"[{self.device_id}] [CHECKLINE] settled" if _settled
              else f"[{self.device_id}] [CHECKLINE] still visible; cooldown 15s")
        return _settled

    def _tut_scan_backmisson_or_timeout(self):
        """หา backmisson1.png / backmisson.png สูงสุด tut_backmisson_scan (default 50s)
        - backmisson1 = หน้าภารกิจแล้ว -> tap -> return (success)
        - backmisson = ยังในด่าน -> tap -> วนต่อจน backmisson1 โผล่
        - TIMEOUT -> log แล้ว return (ให้ caller ไปทำ step ต่อ)
        - countdown ทุก 5s"""
        _bm_scan = float(config.get("tut_backmisson_scan", 50))
        _bm_sim = float(config.get("play_stage_similarity", 0.9))
        _back_wait = float(config.get("play_stage_back_wait", 2.5))
        _bm1_templates = ("img/auto-play-stage/backmisson1.png", "img/auto-play-stage/backmisson1.bmp")
        _bm_templates = ("img/auto-play-stage/backmisson.png", "img/auto-play-stage/backmisson.bmp")
        print(f"[{self.device_id}] [TUT-SKIP] หา backmisson {_bm_scan:.0f}s (countdown ทุก 5s)...")
        _bm_start = time.time()
        _bm_next_log = 5.0
        _bm_tapped = 0
        while True:
            _elapsed = time.time() - _bm_start
            _remain = _bm_scan - _elapsed
            if _remain <= 0:
                break
            if _elapsed >= _bm_next_log:
                print(f"[{self.device_id}] [TUT-SKIP] backmisson scan: {_elapsed:.0f}s/{_bm_scan:.0f}s "
                      f"(เหลือ {_remain:.0f}s, tapped backmisson {_bm_tapped} ครั้ง)")
                _bm_next_log += 5.0
            self.last_activity_time = time.time()
            self.capture_screen()
            # priority: backmisson1 = หน้าภารกิจ -> tap แล้วจบ
            for _bm in _bm1_templates:
                _bm_pos = self._find_in_screen(_bm, _bm_sim)
                if _bm_pos is not None:
                    print(f"[{self.device_id}] [TUT-SKIP] เจอ backmisson1 ที่ {_elapsed:.0f}s -> กด = หน้าภารกิจแล้ว")
                    self.tap(_bm_pos[0], _bm_pos[1])
                    sleep(_back_wait)
                    return
            # fallback: backmisson = ยังในด่าน -> tap แล้ววนต่อ
            for _bm in _bm_templates:
                _bm_pos = self._find_in_screen(_bm, _bm_sim)
                if _bm_pos is not None:
                    _bm_tapped += 1
                    print(f"[{self.device_id}] [TUT-SKIP] เจอ backmisson ที่ {_elapsed:.0f}s -> กด ({_bm_tapped}) รอ backmisson1")
                    self.tap(_bm_pos[0], _bm_pos[1])
                    sleep(_back_wait)
                    break
            else:
                sleep(0.8)
        print(f"[{self.device_id}] [TUT-SKIP] TIMEOUT: ไม่เจอ backmisson1 ใน {_bm_scan:.0f}s (tapped backmisson {_bm_tapped} ครั้ง)")

    def _ps_dismiss_tutorial_then_fixstage(self, scan_sec=8):
        """ขั้นตอน: เจอ new4.png -> รอ new5.png -> รัว ESC จนเจอ cancel -> กด cancel -> หยุด
        ใช้เคลียร์หน้า 'You've seen this place...' tutorial ที่บล็อก acc lv80+"""
        sim = float(config.get("play_stage_similarity", 0.9)) - 0.1

        # 0) scan popup 'Collect evolution materials in Special Stages' (lv80+) ด้วย fixnew5.png
        #    ก่อน new4 flow - เจอกดปิดก่อน (บล็อก lobby ทำให้หา new4 ไม่เจอ)
        self.capture_screen()
        try:
            if self.exists_in_cache("img/fixnew5.png", similarity=sim):
                print(f"[{self.device_id}] [TUT-SKIP] เจอ fixnew5.png (evolution popup บล็อก lobby) - กด")
                try:
                    self.click("img/fixnew5.png", similarity=sim)
                except Exception:
                    pass
                sleep(1.0)
        except Exception:
            pass

        # 0.5) checkline popup (LINE terms/agreement sheet) - บล็อก lobby เหมือนกัน
        #      ยิง full flow จาก ranger-gear (check-l1 -> 4 checkboxes -> check-l4 -> check-ok1)
        try:
            self.capture_screen()
            if self.exists_in_cache("img/checkline.png", similarity=0.8):
                print(f"[{self.device_id}] [TUT-SKIP] เจอ checkline.png - run ranger-gear flow")
                self._run_checkline_flow()
        except Exception as _e:
            print(f"[{self.device_id}] [TUT-SKIP] checkline flow error: {_e}")

        # 1) สแกน new4 สูงสุด scan_sec วินาที
        self.capture_screen()
        found4 = False
        t0 = time.time()
        while time.time() - t0 < scan_sec:
            self.last_activity_time = time.time()
            self.capture_screen()
            if self.exists_in_cache("img/new4.png", similarity=sim):
                found4 = True
                break
            sleep(0.5)
        if not found4:
            return   # ไม่มี tutorial - ข้าม
        print(f"[{self.device_id}] [TUT-SKIP] เจอ new4.png - กด + รอ new5.png")
        try:
            self.click("img/new4.png", similarity=sim)
        except Exception:
            pass
        sleep(1.0)

        # 2) รอ new5 โผล่ สูงสุด scan_sec วิ
        found5 = False
        t0 = time.time()
        while time.time() - t0 < scan_sec:
            self.last_activity_time = time.time()
            self.capture_screen()
            if self.exists_in_cache("img/new5.png", similarity=sim):
                found5 = True
                break
            sleep(0.5)
        if found5:
            print(f"[{self.device_id}] [TUT-SKIP] เจอ new5.png (skip) - กด")
            try:
                self.click("img/new5.png", similarity=sim)
            except Exception:
                pass
            sleep(1.0)

            # 2.1) หลัง new5 -> หา fixnew5.png (confirm skip popup) สูงสุด scan_sec วิ
            #       เจอ -> กด -> ถ้าค้างครบ scan_sec อีกรอบ -> กดซ้ำ (float scan ตลอด cap 60s)
            #       หายแล้ว -> return ไป backmisson + mission_loop (หา stage 30/100/150)
            print(f"[{self.device_id}] [TUT-SKIP] หา fixnew5.png {scan_sec}s (float)...")
            t0 = time.time()
            _first_hit = False
            while time.time() - t0 < scan_sec:
                self.last_activity_time = time.time()
                self.capture_screen()
                if self.exists_in_cache("img/fixnew5.png", similarity=sim):
                    _first_hit = True
                    break
                sleep(0.5)

            if _first_hit:
                # เจอ fixnew5 -> กดซ้ำจนหาย (รัวทุก scan_sec วิ cap 60s)
                # ระหว่าง retry: เช็ค fixnew5v2 ด้วย - เจอ -> ไป backmisson ทันที
                # fixnew5 ค้างเกิน tut_fixnew5_v2_timeout (30s) -> เข้า fixnew5v2 continuous scan (ไม่หยุด)
                _max_wait = float(config.get("tut_fixnew5_max_wait", 60))
                _v2_timeout = float(config.get("tut_fixnew5_v2_timeout", 30))
                _retry_start = time.time()
                _retries = 0
                _cleared = False
                _v2_hit = False
                while time.time() - _retry_start < _max_wait:
                    self.last_activity_time = time.time()
                    self.capture_screen()
                    # เช็ค fixnew5v2 ก่อน - เจอ -> ไป backmisson
                    if self.exists_in_cache("img/fixnew5v2.png", similarity=sim):
                        print(f"[{self.device_id}] [TUT-SKIP] เจอ fixnew5v2.png (retry {_retries}) - ไป backmisson")
                        _v2_hit = True
                        break
                    if not self.exists_in_cache("img/fixnew5.png", similarity=sim):
                        print(f"[{self.device_id}] [TUT-SKIP] fixnew5.png หายแล้ว (retry {_retries}) - หา backmisson ก่อน")
                        sleep(1.0)
                        _cleared = True
                        break
                    # fixnew5 ค้างเกิน 30s -> หา fixnew5v2 ตลอดไม่หยุด
                    if time.time() - _retry_start > _v2_timeout:
                        print(f"[{self.device_id}] [TUT-SKIP] fixnew5 ค้างเกิน {_v2_timeout:.0f}s - สแกน fixnew5v2 ตลอด (ไม่หยุด)")
                        _v2_scan_start = time.time()
                        _v2_next_log = 5.0
                        while True:
                            _v2_elapsed = time.time() - _v2_scan_start
                            if _v2_elapsed >= _v2_next_log:
                                print(f"[{self.device_id}] [TUT-SKIP] fixnew5v2 continuous scan: {_v2_elapsed:.0f}s")
                                _v2_next_log += 5.0
                            self.last_activity_time = time.time()
                            self.capture_screen()
                            if self.exists_in_cache("img/fixnew5v2.png", similarity=sim):
                                print(f"[{self.device_id}] [TUT-SKIP] เจอ fixnew5v2.png ที่ {_v2_elapsed:.0f}s - ไป backmisson")
                                _v2_hit = True
                                break
                            # ระหว่างรอ fixnew5v2 - ถ้า fixnew5 หายเองก็ถือว่า clear
                            if not self.exists_in_cache("img/fixnew5.png", similarity=sim):
                                print(f"[{self.device_id}] [TUT-SKIP] fixnew5 หายเองระหว่างรอ v2 - ไป backmisson")
                                _cleared = True
                                break
                            sleep(0.8)
                        break   # ออกจาก outer retry loop
                    _retries += 1
                    print(f"[{self.device_id}] [TUT-SKIP] กด fixnew5.png (retry #{_retries})")
                    try:
                        self.click("img/fixnew5.png", similarity=sim)
                    except Exception:
                        pass
                    # หลังกด -> float scan ทุก 0.5s ครบ scan_sec วิ ไม่หายกดใหม่
                    _wait_t = time.time()
                    while time.time() - _wait_t < scan_sec:
                        self.last_activity_time = time.time()
                        self.capture_screen()
                        if not self.exists_in_cache("img/fixnew5.png", similarity=sim):
                            break
                        sleep(0.5)
                if not (_cleared or _v2_hit):
                    print(f"[{self.device_id}] [TUT-SKIP] fixnew5.png ยังอยู่หลัง retry {_retries} ครั้ง ({_max_wait:.0f}s) - ปล่อย")
                    return
                # fixnew5 เคลียร์แล้ว หรือ เจอ v2 -> fall through ไปหา backmisson ต่อ
            else:
                print(f"[{self.device_id}] [TUT-SKIP] ไม่เจอ fixnew5.png ใน {scan_sec}s - หา backmisson ต่อ")

            # 2.2) หา backmisson.png / backmisson1.png สูงสุด tut_backmisson_scan (50s)
            #       รันทั้ง 3 path: fixnew5 clear / fixnew5v2 hit / fixnew5 ไม่เจอ
            #       countdown ทุก 5s ให้ user เห็น
            self._tut_scan_backmisson_or_timeout()
            return
        else:
            print(f"[{self.device_id}] [TUT-SKIP] ไม่เจอ new5.png ใน {scan_sec}s - ข้ามไป OK scan")

        # 2.5) หลัง skip -> หา OK popup 10s (tut_ok / tut_okwhite / tut_okgust / tut_gachaok / tut_stageok)
        #       เจอตัวไหนกดตัวนั้น ไม่เจอครบ 10s = ข้าม
        ok_templates = (
            "img/tut_ok.png",
            "img/tut_okwhite.png",
            "img/tut_okgust.png",
            "img/tut_gachaok.png",
            "img/tut_stageok.png",
        )
        print(f"[{self.device_id}] [TUT-SKIP] หา OK popup 10s...")
        t0 = time.time()
        ok_found = False
        while time.time() - t0 < 10:
            self.last_activity_time = time.time()
            self.capture_screen()
            for tpl in ok_templates:
                try:
                    if self.exists_in_cache(tpl, similarity=sim):
                        print(f"[{self.device_id}] [TUT-SKIP] เจอ {tpl} - กด")
                        self.click(tpl, similarity=sim)
                        sleep(0.8)
                        ok_found = True
                        break
                except Exception:
                    pass
            if ok_found:
                break
            sleep(0.5)
        if not ok_found:
            print(f"[{self.device_id}] [TUT-SKIP] ไม่เจอ OK popup ใน 10s - ข้าม")

        # 3) รัว ESC จนเจอ cancel.png แล้วกด cancel - หยุด
        print(f"[{self.device_id}] [TUT-SKIP] รัว ESC จนเจอ cancel")
        n = 0
        max_esc = 40
        while n < max_esc:
            self.last_activity_time = time.time()
            try:
                self.adb_shell("input keyevent KEYCODE_ESCAPE")
            except Exception:
                pass
            n += 1
            sleep(float(config.get("event_back_wait", 0.8)))
            self.capture_screen()
            if self.exists_in_cache("img/cancel.png", similarity=sim):
                print(f"[{self.device_id}] [TUT-SKIP] ESC {n} ครั้ง เจอ cancel - กด แล้วหยุด")
                try:
                    self.click("img/cancel.png", similarity=sim)
                except Exception:
                    pass
                sleep(1.0)
                return
        print(f"[{self.device_id}] [TUT-SKIP] ESC {max_esc} ครั้ง ไม่เจอ cancel - ปล่อย")

    def _ps_check_fixstage(self):
        """เจอ img/login-kaiby/fixstage/fixstage1 -> รัว ESC จนเจอ cancel -> กด cancel -> โยน _PSRestart
        (ใช้จอที่ capture ไว้แล้ว ไม่ capture ใหม่)
        บวก float-scan fixnew5.png (evolution popup) - เจอกด ไม่ restart ไม่ blocking
        บวก float-scan lockstage.png - ค้างครบ play_stage_lockstage_sec (20s) -> โยน _PSLockStage"""
        if not getattr(self, "_ps_active", False):
            return
        # fixnew5 float-scan: multi-scale + sim 0.65 (เหมือน check_floating_popups)
        # เจอ -> adb tap ไม่โยน restart ไม่ wait ไม่ retry (fire-and-forget)
        if self._screen is not None:
            try:
                _fn5 = self._best_match_any(self._screen, "img/fixnew5.png", self.NET_SCALES)
                if _fn5 is not None and _fn5[0] >= 0.65:
                    _fs, _fx, _fy, _fsc, _, _ = _fn5
                    print(f"[{self.device_id}] [PLAY-STAGE] fixnew5 float-hit score {_fs:.2f} x{_fsc:.2f} -> tap ({_fx},{_fy})")
                    self._adb_tap(_fx, _fy)
            except Exception:
                pass
        # fixnew5v2 float-scan: เจอ -> tap -> _ps_back_to_mission -> raise _PSRestart
        #   sim >= 0.85 (sim ต่ำ false positive "MAIN STAGE"/"SPECIAL STAGE" ฟอนต์คล้ายกัน)
        #   cooldown 30s กันทริกเกอร์ซ้ำระหว่าง flow 147->150 ที่ _ps_check_fixstage ถูกเรียกทุก iter
        if self._screen is not None:
            try:
                _v2_cd = float(config.get("fixnew5v2_cooldown", 30))
                _v2_last = getattr(self, "_ps_fixnew5v2_last", 0.0)
                if time.time() - _v2_last >= _v2_cd:
                    _v2_sim = float(config.get("fixnew5v2_similarity", 0.85))
                    _fn5v2 = self._best_match_any(self._screen, "img/fixnew5v2.png", self.NET_SCALES)
                    if _fn5v2 is not None and _fn5v2[0] >= _v2_sim:
                        _fs, _fx, _fy, _fsc, _, _ = _fn5v2
                        print(f"[{self.device_id}] [PLAY-STAGE] fixnew5v2 HIT score {_fs:.2f} x{_fsc:.2f} (sim>={_v2_sim}) -> tap ({_fx},{_fy}) + back_to_mission + restart")
                        self._ps_fixnew5v2_last = time.time()
                        self._adb_tap(_fx, _fy)
                        sleep(1.0)
                        try:
                            self._ps_back_to_mission()
                        except Exception as _e:
                            print(f"[{self.device_id}] [PLAY-STAGE] fixnew5v2 back_to_mission error: {_e}")
                        print(f"[{self.device_id}] [PLAY-STAGE] fixnew5v2 flow เสร็จ - raise _PSRestart")
                        raise self._PSRestart()
            except self._PSRestart:
                raise
            except Exception:
                pass
        # lockstage float-scan: เจอครั้งแรกเริ่มจับเวลา, ค้างครบ play_stage_lockstage_sec -> _PSLockStage
        # หายไป -> reset timer
        # grace หลัง WIN: ข้าม lockstage check ช่วง _ps_lockstage_grace_until (ให้ รับของ/backmisson ทำงาน)
        if self._screen is not None and time.time() >= getattr(self, "_ps_lockstage_grace_until", 0):
            try:
                _lock_hit = False
                _ls = self._best_match_any(self._screen, "img/lockstage.png", self.NET_SCALES)
                if _ls is not None and _ls[0] >= 0.75:
                    _lock_hit = True
                if _lock_hit:
                    _since = getattr(self, "_ps_lockstage_since", None)
                    if _since is None:
                        self._ps_lockstage_since = time.time()
                        print(f"[{self.device_id}] [PLAY-STAGE] lockstage detected - start timer")
                    else:
                        _elapsed = time.time() - _since
                        _limit = float(config.get("play_stage_lockstage_sec", 20))
                        if _elapsed >= _limit:
                            print(f"[{self.device_id}] [PLAY-STAGE] lockstage ค้างครบ {_elapsed:.1f}s -> จบไอดีนี้ เริ่มใหม่")
                            self._ps_lockstage_since = None
                            raise self._PSLockStage()
                else:
                    if getattr(self, "_ps_lockstage_since", None) is not None:
                        self._ps_lockstage_since = None
            except self._PSLockStage:
                raise
            except Exception:
                pass
        if self._find_in_screen(self._login_kaiby_img("img/login-kaiby/fixstage/fixstage1.bmp"), 0.8) is None:
            return
        print(f"[{self.device_id}] [PLAY-STAGE] เจอ fixstage1 - รัว ESC จนเจอ cancel")
        n = 0
        while True:
            self.last_activity_time = time.time()
            self.adb_shell("input keyevent KEYCODE_ESCAPE")
            n += 1
            sleep(float(config.get("event_back_wait", 0.8)))
            self.capture_screen()
            if self.exists_in_cache("img/cancel.png"):
                print(f"[{self.device_id}] [PLAY-STAGE] ESC {n} ครั้ง เจอ cancel - กด แล้ววนหา misson ใหม่")
                self.click("img/cancel.png")
                sleep(1)
                break
        raise self._PSRestart()

    def _ps_find(self, name):
        sim = float(config.get("play_stage_similarity", 0.9))
        # ลองหลายไฟล์: name.png, name.bmp, name2.bmp/png, name3.bmp/png (ปุ่มเดียวกันหลายธีม/สีเช่น stageget เขียว/เหลือง)
        for _ext in (".png", ".bmp"):
            _pos = self._find_in_screen(f"img/auto-play-stage/{name}{_ext}", sim)
            if _pos is not None:
                return _pos
        for _n in (2, 3, 4):
            for _ext in (".bmp", ".png"):
                _pos = self._find_in_screen(f"img/auto-play-stage/{name}{_n}{_ext}", sim)
                if _pos is not None:
                    return _pos
        return None

    def _ps_after_stageget(self):
        """กด stageget แล้ว -> แวะหา okreward.bmp สูงสุด play_stage_getok_sec วิ (10) เจอกด ไม่เจอก็ไปต่อ"""
        path = "img/auto-play-stage/okreward.bmp"
        sim = float(config.get("play_stage_similarity", 0.9))
        end = time.time() + float(config.get("play_stage_getok_sec", 10))
        while time.time() < end:
            self.last_activity_time = time.time()
            self.capture_screen()
            pos = self._find_in_screen(path, sim)
            if pos is not None:
                print(f"[{self.device_id}] [PLAY-STAGE] กด okreward")
                self.tap(*pos)
                sleep(1)
                return True
            sleep(0.5)
        print(f"[{self.device_id}] [PLAY-STAGE] ไม่เจอ okreward หลังกด stageget - ไปต่อ")
        return False

    def _ps_cancel_first(self):
        """ระหว่างเล่น stage: เจอ cancel.png -> กด cancel ก่อนเสมอ (กดผิดเปิดป๊อปอัพอื่น) แล้วค่อยทำ step ต่อ
        คืน True = กด cancel ไปแล้ว (ควร capture ใหม่ก่อนหาอย่างอื่น)"""
        if not getattr(self, "_ps_active", False):
            return False
        # ป๊อปอัพ "You've got a reward!" ค้าง (กด stageget ไปแล้วแต่ OK ขึ้นช้า/หลุดรอบ) -> กด okreward ทุก step
        _ok = self._find_in_screen("img/auto-play-stage/okreward.bmp", float(config.get("play_stage_similarity", 0.9)))
        if _ok is not None:
            print(f"[{self.device_id}] [PLAY-STAGE] กด okreward")
            self.tap(*_ok)
            sleep(1)
            return True
        if not self.exists_in_cache("img/cancel.png"):
            return False
        print(f"[{self.device_id}] [PLAY-STAGE] เจอ cancel - กด cancel ก่อน แล้วทำ step ต่อ")
        self.click("img/cancel.png")
        sleep(1)
        return True

    def _cancel_stuck(self):
        """จุดที่ไม่กด cancel ทันที (login-kaiby / ระหว่างรบ): cancel ค้างอยู่ครบ cancel_stuck_sec (15) วิ -> กดเลย"""
        if not self.exists_in_cache("img/cancel.png"):
            self._cancel_seen = None
            return False
        if getattr(self, "_cancel_seen", None) is None:
            self._cancel_seen = time.time()
            return False
        if time.time() - self._cancel_seen < float(config.get("cancel_stuck_sec", 15)):
            return False
        print(f"[{self.device_id}] เจอ cancel ค้างนาน - กด cancel")
        self.click("img/cancel.png")
        self._cancel_seen = None
        sleep(1)
        return True

    def _ps_back_wait(self):
        """backmisson กดเร็วไปเกมยังเปลี่ยนหน้าไม่ทัน -> กดพลาด : รอหลังกด play_stage_back_wait วิ (default 2.5)"""
        return float(config.get("play_stage_back_wait", 2.5))

    def _ps_tap_if(self, name, wait=1.0):
        pos = self._ps_find(name)
        if pos is None:
            return False
        print(f"[{self.device_id}] [PLAY-STAGE] กด {name}")
        self.tap(*pos)
        sleep(wait)
        return True

    def _ps_play_stage(self):
        """หลังกดด่านแล้ว: กดเริ่ม/auto/x2/เคลียร์/รับของ วนไปจนเจอ backmisson1 (กลับหน้าภารกิจ) = จบ 1 ด่าน"""
        groups = ["stagefree1", "stagecancel",
                  "stageNext", "stageStart", "auto", "x2",
                  *[f"stageclear{i}" for i in range(1, 10)],
                  "fixstage", "fixstage1", "fixstage2", "stageok",
                  "item1", "item2", "item3", "item4"]
        back_streak = 0   # กด backmisson ติดกันกี่ครั้งแล้ว
        self._ps_dismiss_tutorial_then_fixstage()   # เคลียร์ tutorial popup ก่อนเข้า loop
        while True:
            self.last_activity_time = time.time()   # ด่านเล่นนาน ไม่ให้ safety 500s รีสตาร์ท
            self.capture_screen()
            self._ps_check_fixstage()
            if self._ps_cancel_first():
                continue
            if self._ps_tap_if("stageget"):
                self._ps_after_stageget()
                continue
            hits = [p for p in (self._ps_find(n) for n in groups) if p is not None]
            if hits:
                back_streak = 0
                for p in hits:
                    self.tap(*p)
                    sleep(0.5)
                sleep(1)
                continue
            if self.exists_in_cache("img/event.png"):
                # event มาบังทำให้ backmisson ไปต่อไม่ได้ -> รัว BACK ปิด event ก่อน แล้วค่อยกลับมากด backmisson ใหม่
                self._event_back_spam()
                back_streak = 0
                continue
            if self._ps_tap_if("backmisson", self._ps_back_wait()):
                back_streak += 1
                if back_streak >= int(config.get("play_stage_back_stuck", 3)):
                    # กด backmisson ซ้ำแล้วไม่ไปไหน -> แวะหา event/cancel 5 วิ
                    print(f"[{self.device_id}] [PLAY-STAGE] กด backmisson {back_streak} ครั้งไม่ไปต่อ - แวะหา event")
                    end = time.time() + 5
                    while time.time() < end:
                        self.capture_screen()
                        if self.exists_in_cache("img/event.png"):
                            self._event_back_spam()
                            break
                        if self.exists_in_cache("img/cancel.png"):
                            self.click("img/cancel.png")
                            sleep(1)
                            break
                        sleep(0.5)
                    back_streak = 0
                continue
            if self._ps_tap_if("backmisson1", self._ps_back_wait()):
                print(f"[{self.device_id}] [PLAY-STAGE] จบด่าน กลับหน้าภารกิจ")
                return
            sleep(2)

    def _ps_back_to_mission(self):
        """flow backmisson แบบจำกัดเวลา: กด backmisson ไปเรื่อย ๆ จนเจอ backmisson1 (หน้าภารกิจ)
        ไม่เจออะไรเลยติดกัน play_stage_back_idle วิ (default 10) = อยู่หน้าภารกิจอยู่แล้ว -> ไปต่อ
        กด backmisson เกิน backmisson_stuck_timeout (50s) โดยไม่ถึง backmisson1 -> ลองใหม่ (reset timer + restart loop)"""
        idle = float(config.get("play_stage_back_idle", 10))
        stuck_to = float(config.get("backmisson_stuck_timeout", 50))
        max_restarts = int(config.get("backmisson_stuck_restarts", 2))
        restarts = 0
        print(f"[{self.device_id}] [PLAY-STAGE] กลับหน้าภารกิจ (backmisson) เพื่อรับของ")
        while True:
            quiet_since = time.time()
            loop_start = time.time()
            while time.time() - quiet_since < idle:
                self.last_activity_time = time.time()
                if time.time() - loop_start > stuck_to:
                    break   # hit 50s hard timeout - จัดการนอก inner loop
                self.capture_screen()
                if self._ps_cancel_first():
                    quiet_since = time.time()
                    continue
                if self.exists_in_cache("img/event.png"):
                    self._event_back_spam()
                    quiet_since = time.time()
                    continue
                if self._ps_tap_if("backmisson1", self._ps_back_wait()):
                    return
                if self._ps_tap_if("backmisson", self._ps_back_wait()):
                    quiet_since = time.time()
                    continue
                sleep(0.5)
            if time.time() - loop_start > stuck_to:
                restarts += 1
                if restarts > max_restarts:
                    print(f"[{self.device_id}] [PLAY-STAGE] backmisson ค้าง {max_restarts} ครั้ง - ยอม return")
                    return
                print(f"[{self.device_id}] [PLAY-STAGE] backmisson ค้างเกิน {stuck_to:.0f}s - ลองใหม่ #{restarts}/{max_restarts}")
                continue
            return

    def _ps_not_myteam(self):
        """กันกด misson1 ตอนค้างหน้า My Team: เจอ myteam -> กด BACK ออกก่อน ; คืน False = ยังไม่พร้อมกด"""
        if self._ps_find("myteam") is not None:
            print(f"[{self.device_id}] [PLAY-STAGE] อยู่หน้า My Team - กด BACK ออกก่อนกด misson1")
            self.adb_shell("input keyevent KEYCODE_BACK")
            sleep(1.5)
            return False
        return True

    def _ps_wait_tap(self, name, loop=True, max_clicks=5, timeout=None):
        """รอจนเจอรูปแล้วกด - ถ้าไม่เจอใน timeout (default play_stage_wait_tap_sec=30s)
        -> raise _PSRestart ให้ mission_loop วนกลับไปหา misson ใหม่ (ไม่ fallback tap พิกัด)
        loop=True = กดซ้ำจนรูปหาย (สูงสุด max_clicks)"""
        if timeout is None:
            timeout = float(config.get("play_stage_wait_tap_sec", 30))
        path = f"img/auto-play-stage/{name}.png"
        result = self._login_kaiby_wait_click(path, timeout, 0.8)
        if result is None:
            print(f"[{self.device_id}] [PLAY-STAGE] หา {name}.png ไม่เจอใน {timeout:.0f}s - "
                  f"ไปหา misson ใหม่ (raise _PSRestart)")
            raise self._PSRestart()
        clicks = 1
        while loop and clicks < max_clicks:
            sleep(0.6)
            self.capture_screen()
            if self._ps_cancel_first():
                break
            pos = self._find_in_screen(path, 0.8)
            if pos is None:
                break
            self.tap(*pos)
            clicks += 1

    def _ps_buyhelp_battle(self):
        """flow buyhelp (พอร์ตจาก play150/checkstage.py handle_battle_31 + handle_finish_31):
        side -> buyhelp -> startnew -> รัว tap ตัวละคร + ใช้ item จนเจอ win -> กดรับของจนกลับแผนที่"""
        self._ps_wait_tap("next")
        self._ps_wait_tap("side")
        self._ps_wait_tap("buyhelp", loop=False)
        self._ps_wait_tap("startnew")
        self._ps_deadline = None   # เริ่มรบได้แล้ว - เลิกจับเวลาด่าน 30

        print(f"[{self.device_id}] [PLAY-STAGE] เริ่มรบ - tap รัว")
        hero_coords = [(278, 521), (384, 514), (483, 508), (582, 515), (683, 517), (146, 483)]
        chain = " & ".join(f"input tap {x} {y}" for x, y in hero_coords) + " & wait"
        for _ in range(6):
            self.adb_shell(chain)
            sleep(0.1)
        for _ in range(5):
            self.tap(50, 43)
            sleep(0.1)

        stop = threading.Event()
        burst = " & ".join(f"input tap {x} {y}" for x, y in [(50, 43)] * 3 + hero_coords) + " & wait"

        def _spam():
            while not stop.is_set():
                try:
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", burst], timeout=10)
                except Exception:
                    pass
                stop.wait(0.15)

        t = threading.Thread(target=_spam, daemon=True)
        t.start()
        try:
            while True:
                self.last_activity_time = time.time()
                self.capture_screen()
                self._ps_check_fixstage()
                for i in range(1, 5):
                    pos = self._find_in_screen(f"img/auto-play-stage/useitem{i}.png", 0.8)
                    if pos is not None:
                        self.tap(*pos)
                        sleep(1)
                self.capture_screen()
                self._cancel_stuck()
                if self._find_in_screen("img/auto-play-stage/win.png", 0.8) is not None:
                    print(f"[{self.device_id}] [PLAY-STAGE] WIN!")
                    # หลัง WIN: ปิดการเช็ค lockstage ชั่วคราว - ให้ รับของ + backmisson ทำงานก่อน
                    # (ไม่งั้น reward screen อาจ match lockstage.png เป็น false positive แล้วตัดก่อน backmisson)
                    _grace = float(config.get("play_stage_lockstage_win_grace", 90))
                    self._ps_lockstage_grace_until = time.time() + _grace
                    self._ps_lockstage_since = None
                    print(f"[{self.device_id}] [PLAY-STAGE] lockstage check ปิดชั่วคราว {_grace:.0f}s "
                          f"- ให้ รับของ/backmisson ทำงานก่อน")
                    break
                sleep(0.5)
        finally:
            stop.set()
            t.join(timeout=5)

        # รับของหลังชนะ - กดไปเรื่อย ๆ จนกลับมาเห็นแผนที่ (side / buyhelp) หรือครบ 60 วิ
        rewards = ["clear1", "clear2", "clear3", "clearok", "clear lv", "clearstop", "okpuzzle", "itemstage",
                   "nextstage", "nextnew"]
        end = time.time() + 60
        while time.time() < end:
            self.last_activity_time = time.time()
            self.capture_screen()
            self._ps_check_fixstage()
            if self._ps_cancel_first():
                continue
            hit = False
            for n in rewards:
                pos = self._find_in_screen(f"img/auto-play-stage/{n}.png", 0.8)
                if pos is not None:
                    self.tap(*pos)
                    hit = True
                    sleep(0.4)
                    break
            if not hit:
                if any(self._find_in_screen(f"img/auto-play-stage/{n}.png", 0.8) is not None
                       for n in ("side", "buyhelp")):
                    break
                sleep(0.5)
        print(f"[{self.device_id}] [PLAY-STAGE] รับของจบ")

    def process_auto_play_stage(self):
        """เล่นด่าน 30/100/150 ตาม config - เจอ fixstage1 ตรงไหนก็ตาม -> ESC จนเจอ cancel แล้ววนหา misson ใหม่
        (ด่านที่เล่นจบแล้วไม่เล่นซ้ำ)"""
        wanted = [s for s in ("30", "100", "150") if int(config.get(f"play{s}", 0) or 0)]
        done = set()
        print(f"[{self.device_id}] [PLAY-STAGE] เริ่ม - ด่านที่จะเล่น: {', '.join(wanted)}")
        self._ps_active = True
        self._ps_deadline = None
        self._ps_fix100_done = False   # flow ด่าน 100 ทำได้ครั้งเดียวต่อไอดี
        self._ps_skip_track = {}   # หา verify-stage{s} ไม่เจอครบ skip_sec -> ข้ามด่าน
        self._ps_in_flow100 = False   # กันซ้อน: flow100 กำลังทำอยู่ -> float check ข้าม
        self._ps_claim_restarts = 0   # นับครั้งที่ claim โยนกลับไปหาด่านใหม่ (cap 3)
        self._ps_lockstage_since = None   # timer lockstage.png - ค้างครบ 20s -> _PSLockStage
        self._ps_lockstage_grace_until = 0   # หลัง WIN ปิด lockstage check ชั่วคราว (ให้ รับของ/backmisson ทำงาน)
        try:
            while True:
                try:
                    self._ps_mission_loop(wanted, done)
                    # หาด่านไม่เจอ/เล่นครบ -> กลับหน้าภารกิจด้วย backmisson เสมอ แล้วรับของ
                    self._ps_back_to_mission()
                    self._ps_claim_rewards(wanted, done)
                    break
                except self._PSRestart:
                    self._ps_deadline = None   # วนหา misson ใหม่ -> เริ่มจับเวลาด่าน 30 ใหม่ตอนกด missonstage30
                    continue
        finally:
            self._ps_active = False
            self._ps_deadline = None
        print(f"[{self.device_id}] [PLAY-STAGE] จบ - เล่นแล้ว: {', '.join(sorted(done, key=int)) or '-'}")
        return done

    def _ps_claim_rewards(self, wanted=None, done=None):
        """รับรางวัล: (backmisson มาแล้ว) -> misson1 -> misson2 -> misson3 -> stageget -> OK (stageok/stageokk)
        จบได้ทางเดียว: กด misson3 แล้ว ไม่เจอ stageget ติดกัน play_stage_claim_idle วิ (default 10)
        ยังไม่ถึง misson3 แล้วไม่เจออะไรเลย -> ทำ backmisson ใหม่แล้ววนต่อ (ไม่จบ)

        wanted/done: ถ้ายังมีด่านค้างไม่ได้เล่น -> รัน tutorial-dismiss (new4/new5) แล้วโยน _PSRestart
        กลับไป mission_loop หา stage30/100/150 อีกรอบ (cap 3 ครั้งต่อไอดี)"""
        idle = float(config.get("play_stage_claim_idle", 10))
        print(f"[{self.device_id}] [PLAY-STAGE] กลับไป misson3 รับรางวัล (stageget)")
        quiet_since = time.time()
        tapped = set()
        while True:
            self.last_activity_time = time.time()
            self.capture_screen()
            try:
                self._ps_check_fixstage()
            except self._PSRestart:
                tapped.clear()
                quiet_since = time.time()
                continue
            if self._ps_cancel_first():
                quiet_since = time.time()
                continue
            # ป๊อปอัพ "You've got a reward!" -> กด OK ทุกรอบที่เห็น (เดิมเช็คแค่ทันทีหลัง stageget เลยค้าง)
            if self._ps_tap_if("stageok") or self._ps_tap_if("stageokk"):
                quiet_since = time.time()
                continue
            if self._ps_tap_if("stageget"):
                self._ps_after_stageget()
                quiet_since = time.time()
                continue
            # misson แต่ละปุ่มกดได้ครั้งเดียว (กันปุ่มที่ค้างโชว์อยู่ทำให้วนไม่จบ)
            hit = False
            for m in ("misson1", "misson2", "misson3"):
                if m == "misson1" and m not in tapped and not self._ps_not_myteam():
                    hit = True
                    break
                if m not in tapped and self._ps_tap_if(m, 2):
                    tapped.add(m)
                    hit = True
                    break
            if hit:
                quiet_since = time.time()
                continue
            if time.time() - quiet_since >= idle:
                if "misson3" in tapped:
                    break   # กด misson3 แล้วไม่มี stageget เหลือ = รับครบ
                # ยังไปไม่ถึง misson3 -> กลับหน้าภารกิจด้วย backmisson ใหม่
                print(f"[{self.device_id}] [PLAY-STAGE] ยังไม่ถึง misson3 - ทำ backmisson ใหม่")
                self._ps_back_to_mission()
                # ยังมีด่านค้าง (เล่นไม่ครบ) -> โยน restart ตรงไปหาด่านใหม่
                # กลับไปหาด่าน 30/100/150 อีกรอบ (cap 3 ครั้ง)
                # หมายเหตุ: ไม่รัน tutorial-dismiss (new4/new5) เพราะจะกดสุ่มออกจากหน้าภารกิจ
                #           ทำให้ mission_loop restart แล้วไม่เจอ stage
                if wanted and done is not None and len(done) < len(wanted):
                    self._ps_claim_restarts = getattr(self, "_ps_claim_restarts", 0) + 1
                    if self._ps_claim_restarts <= 3:
                        _left = [s for s in wanted if s not in done]
                        print(f"[{self.device_id}] [PLAY-STAGE] ด่านค้าง: {','.join(_left)} - restart หาใหม่ (#{self._ps_claim_restarts}/3)")
                        raise self._PSRestart()
                    print(f"[{self.device_id}] [PLAY-STAGE] restart ครบ 3 ครั้ง - เลิกหาด่าน เอาเท่าที่เล่นได้")
                tapped.clear()
                quiet_since = time.time()
                continue
            sleep(0.5)
        print(f"[{self.device_id}] [PLAY-STAGE] รับรางวัลจบ (หลัง misson3 ไม่เจอ stageget แล้ว)")

    def _ps_mission_loop(self, wanted, done):
        """misson1 -> misson2 -> misson3 -> หา missonstageXX (ไม่เลื่อนหน้าจอ) -> stageXX -> เล่นด่าน
        เล่นครบทุกด่านที่เปิดไว้ใน config แล้วจบ / ไม่เจอด่านที่เหลือติดกัน play_stage_idle_sec (default 45) -> จบ
        hard cap: วนทั้งหมด play_stage_hard_sec (default 300) โดยไม่เพิ่ม done -> จบ (ปิดแอพข้างนอก)"""
        idle_sec = float(config.get("play_stage_idle_sec", 45))
        focus_sec = float(config.get("play_stage_focus_sec", 15))
        hard_sec = float(config.get("play_stage_hard_sec", 300))
        idle_since = time.time()
        focus_since = None   # กด misson3 แล้ว -> โฟกัสกดแค่ verify-stageXX เท่านั้น
        _progress_since = time.time()
        _done_mark = len(done)
        _sim_float = float(config.get("play_stage_similarity", 0.9))
        while len(done) < len(wanted):
            # หา hard cap: ไม่มี done เพิ่มใน hard_sec วิ -> จบลูป
            if len(done) > _done_mark:
                _done_mark = len(done)
                _progress_since = time.time()
            if time.time() - _progress_since >= hard_sec:
                print(f"[{self.device_id}] [PLAY-STAGE] ไม่มีด่านเล่นเพิ่ม {hard_sec:.0f}s - จบ (เหลือ: {','.join(s for s in wanted if s not in done)})")
                break
            # float: เจอ checkpoint-flow100 (v/v2/v3) ที่ไหนในขั้น mission -> ยิง flow100 taps เลย
            _mf_hit = self._ps_flow100_cp_hit(_sim_float)
            if _mf_hit is not None:
                print(f"[{self.device_id}] [PLAY-STAGE] เจอ {_mf_hit} ลอย - ยิง flow100 ทันที")
                self._ps_flow100(_sim_float, "float", gated=False)
                idle_since = time.time()
                continue
            self.last_activity_time = time.time()
            self.capture_screen()
            self._ps_check_fixstage()
            if self._ps_cancel_first():
                continue

            # TOP PRIORITY: เจอ stageget ที่ไหนก็กดก่อน + ทำ _ps_after_stageget ทันที (ก่อนทุกอย่าง รวมถึง focus)
            if self._ps_tap_if("stageget"):
                self._ps_after_stageget()
                idle_since = time.time()
                continue

            # โฟกัสหลัง misson3: ไม่กด stageget/misson อื่นเลย ยกเว้นไม่เจอด่านติดกัน focus_sec -> เลิกโฟกัส
            if focus_since is not None and time.time() - focus_since >= focus_sec:
                focus_since = None
            if focus_since is None:
                if not self._ps_not_myteam():
                    continue
                if self._ps_tap_if("misson1", 2):
                    # กันค้างกด misson1 ซ้ำ ๆ ไม่มีด่านโผล่ (bug acc หลอน)
                    self._misson1_streak = getattr(self, "_misson1_streak", 0) + 1
                    if self._misson1_streak >= 20:
                        print(f"[{self.device_id}] [PLAY-STAGE] กด misson1 ซ้ำ 20 ครั้งไม่มีด่าน - ESC เคลียร์ popup")
                        for _ in range(5):
                            try: self.adb_shell("input keyevent KEYCODE_ESCAPE")
                            except Exception: pass
                            sleep(0.6)
                        self._misson1_streak = 0
                    idle_since = time.time()
                    continue
                self._misson1_streak = 0
                if self._ps_tap_if("misson2", 2):
                    idle_since = time.time()
                    continue
                if self._ps_tap_if("misson3", 2):
                    idle_since = focus_since = time.time()
                    continue

            played = False
            sim = float(config.get("play_stage_similarity", 0.9))
            # go-stage = ปุ่ม GO เช็คพอยท์: เจอ -> ตรวจ verify-stage{s} จริงจัง -> เจอตรงกับ wanted ค่อยกด go-stage
            _go_sim = float(config.get("play_stage_go_sim", 0.85))
            _ver_sim = float(config.get("play_stage_verify_sim", 0.75))
            _row_tol = int(config.get("play_stage_verify_row_tol", 60))   # verify อยู่แถวเดียวกับ go-stage (ต่าง y ไม่เกินนี้)
            _go_list = self._find_all_in_screen(
                self._login_kaiby_img("img/auto-play-stage/go-stage.bmp"), _go_sim)
            for s in wanted:
                if s in done:
                    continue
                _vpos = None
                if _go_list:
                    # มี go-stage บนจอ -> จับคู่กับ verify-stage{s} ที่อยู่แถวเดียวกัน
                    _vraw = self._find_all_in_screen(
                        self._login_kaiby_img(f"img/auto-play-stage/verify-stage{s}.bmp"), _ver_sim)
                    for _vx, _vy, _vsc in _vraw:
                        for _gx, _gy, _gsc in _go_list:
                            if abs(_vy - _gy) <= _row_tol:
                                print(f"[{self.device_id}] [PLAY-STAGE] go-stage จับคู่ verify-stage{s} (verify score {_vsc:.2f}) - กด GO ({_gx},{_gy})")
                                _vpos = (_gx, _gy)
                                break
                        if _vpos is not None:
                            break
                if _vpos is None:
                    # fallback เดิม: ไม่มี go-stage บนจอ หา verify-stage{s} ตรง ๆ แล้วกดตรงนั้น
                    _vpos = self._find_in_screen(
                        self._login_kaiby_img(f"img/auto-play-stage/verify-stage{s}.bmp"), sim)
                if _vpos is None:
                    continue
                print(f"[{self.device_id}] [PLAY-STAGE] เจอ verify-stage{s} - กดด่าน {s}")
                self.tap(*_vpos)
                sleep(3)
                focus_since = None
                if s == "30":
                    # ด่าน 30 ต้องเริ่มรบได้ภายใน 60s ไม่งั้นถือว่าเลเวลไม่ถึง -> no-kaiby
                    self._ps_deadline = time.time() + float(config.get("play_stage30_timeout", 60))
                # อยู่หน้าแผนที่แล้ว - ห้ามปัดจอ รอจนเจอปุ่มด่าน (ไม่มี timeout)
                if s == "150":
                    # ด่าน 150: กด num147 -> flow100 (gated by checkpoint-flow100) -> fix-backstage147 -> หาด่าน 150
                    self._login_kaiby_wait_click("img/auto-play-stage/num147.bmp", 0, sim)
                    sleep(2)
                    # หลัง num147: gated flow100 - เจอ checkpoint-flow100 ยิง taps / ไม่เจอใน timeout -> กด BACK ไปหาด่าน 150 ต่อ
                    if not self._ps_flow100(sim, "ด่าน 147", gated=True):
                        print(f"[{self.device_id}] [PLAY-STAGE] ด่าน 147: ไม่มี flow100 - กด BACK ออก ไปหาด่าน 150")
                        self.adb_shell("input keyevent KEYCODE_BACK")
                        sleep(2)
                    print(f"[{self.device_id}] [PLAY-STAGE] กด num147 แล้ว - หา fix-backstage147")
                    # รอ stage150 - ระหว่างนั้นเจอ fix-backstage147 กดแค่ครั้งเดียว แล้วไปหาด่าน 150 ต่อเลย
                    _fb = self._login_kaiby_img("img/auto-play-stage/fix-backstage147.bmp")
                    _s150 = self._login_kaiby_img("img/auto-play-stage/stage150.png")
                    # กดแล้วยังไม่เจอ stage150 ครบ 15 วิ -> กด fix-backstage147 อีกรอบ
                    _retry = float(config.get("play_stage_fixback_retry", 15))
                    _last_fb = None
                    while True:
                        self.last_activity_time = time.time()
                        self.capture_screen()
                        self._ps_check_fixstage()
                        if self._find_in_screen(_s150, sim) is not None:
                            break
                        # มีป๊อปอัพบังทำให้กด fix-backstage147 ไม่ได้ -> เจอ cancel กดเลย
                        if self.exists_in_cache("img/cancel.png"):
                            print(f"[{self.device_id}] [PLAY-STAGE] เจอ cancel ระหว่างหา fix-backstage147 - กด cancel")
                            self.click("img/cancel.png")
                            sleep(1)
                            continue
                        if _last_fb is None or time.time() - _last_fb >= _retry:
                            _pos = self._find_in_screen(_fb, sim)
                            if _pos is not None:
                                _again = "" if _last_fb is None else f" (อีกรอบ - ไม่เจอด่าน 150 ครบ {_retry:.0f}s)"
                                print(f"[{self.device_id}] [PLAY-STAGE] กด fix-backstage147{_again} - ไปหาด่าน 150")
                                self.tap(*_pos)
                                _last_fb = time.time()
                                sleep(2)
                                continue
                        sleep(0.5)
                # กดปุ่มด่าน -> next -> buyhelp -> startnew -> ยิงรัว
                # ค้างหา stage{s}.png เกิน play_stage_stage_timeout (40s) -> fallback:
                # scan verify-stage{30/100/150} บนจอ กดอันแรกที่เจอ (เผื่อเด้งกลับมาหน้าเลือกด่าน)
                # แล้วรอใหม่อีกรอบ - ยังไม่เจออีก -> ข้ามด่านนี้ไปต่อ
                _stage_timeout = float(config.get("play_stage_stage_timeout", 40))
                _stage_pos = self._login_kaiby_wait_click(
                    f"img/auto-play-stage/stage{s}.png", _stage_timeout, sim)
                if _stage_pos is None:
                    print(f"[{self.device_id}] [PLAY-STAGE] stage{s}.png ไม่เจอครบ "
                          f"{_stage_timeout:.0f}s - scan verify-stage fallback")
                    _ver_sim_fb = float(config.get("play_stage_verify_sim", 0.75))
                    _vpos_fb = None
                    for _vs in ("30", "100", "150"):
                        _vp = self._find_in_screen(
                            self._login_kaiby_img(f"img/auto-play-stage/verify-stage{_vs}.bmp"),
                            _ver_sim_fb)
                        if _vp is not None:
                            print(f"[{self.device_id}] [PLAY-STAGE] fallback - "
                                  f"เจอ verify-stage{_vs} - กด ({_vp[0]},{_vp[1]})")
                            self.tap(*_vp)
                            _vpos_fb = _vp
                            break
                    if _vpos_fb is None:
                        print(f"[{self.device_id}] [PLAY-STAGE] fallback - "
                              f"ไม่เจอ verify-stage ใด ๆ บนจอ - ข้ามด่าน {s}")
                        continue
                    sleep(2)
                    _stage_pos = self._login_kaiby_wait_click(
                        f"img/auto-play-stage/stage{s}.png", _stage_timeout, sim)
                    if _stage_pos is None:
                        print(f"[{self.device_id}] [PLAY-STAGE] stage{s}.png "
                              f"ยังไม่เจอหลัง fallback - ข้ามด่าน {s}")
                        continue
                sleep(1)
                print(f"[{self.device_id}] [PLAY-STAGE] เล่นด่าน {s}")
                if s == "100" and not getattr(self, "_ps_fix100_done", False):
                    # ด่าน 100: flow100 - รอ checkpoint-flow100 ก่อน เจอแล้วค่อยกด fix-stage100-1..5
                    # ทำ flow นี้ครั้งเดียวต่อไอดี (วนกลับมาด่าน 100 อีกไม่ทำซ้ำ - กันกดซ้ำไม่หยุด)
                    self._ps_fix100_done = True
                    self._ps_flow100(sim, "ด่าน 100")
                self._ps_buyhelp_battle()
                if s == "30":
                    # ด่าน 30 จบ -> แวะหา fix-nextstage30 -> fix-nextstage30ok (เจอกด / ไม่เจอใน 10 วิข้าม)
                    # -> กลับหน้าภารกิจด้วย flow เดิม
                    _fx_sec = float(config.get("play_stage_fixnext_sec", 10))
                    if self._login_kaiby_wait_click("img/auto-play-stage/fix-nextstage30.png", _fx_sec, sim):
                        sleep(1)
                        if self._login_kaiby_wait_click("img/auto-play-stage/fix-nextstage30ok.png", _fx_sec, sim):
                            sleep(1)
                self._ps_play_stage()   # เก็บของที่เหลือ แล้วกลับหน้าภารกิจ (backmisson1)
                done.add(s)   # นับว่าเสร็จเมื่อเล่นจบจริงเท่านั้น
                self._ps_skip_track = {}   # เล่นด่านจบ 1 ด่าน -> รีเซ็ตตัวจับเวลา skip สำหรับด่านถัดไป
                played = True
                break
            if played or len(done) >= len(wanted):
                idle_since = time.time()
                continue

            # ไม่เจอด่านที่เหลือติดกัน play_stage_idle_sec -> ก่อนจบ ลอง fallback:
            # หา go-stage.bmp ทั้งหมดบนจอ (ลด sim) - เจอ -> กดอันแรก (เล่นด่านที่เห็นก่อน)
            # ถ้ายังไม่เจออะไร -> จบจริง ๆ
            if time.time() - idle_since >= idle_sec:
                _go_fb_sim = float(config.get("play_stage_go_fallback_sim", 0.75))
                _go_fb = self._find_all_in_screen(
                    self._login_kaiby_img("img/auto-play-stage/go-stage.bmp"), _go_fb_sim)
                if _go_fb:
                    _gx, _gy, _gsc = sorted(_go_fb, key=lambda t: t[1])[0]
                    print(f"[{self.device_id}] [PLAY-STAGE] idle {idle_sec:.0f}s - fallback: "
                          f"เจอ go-stage {len(_go_fb)} ปุ่ม (sim {_gsc:.2f}) - กดแถวบนสุด ({_gx},{_gy})")
                    self.tap(_gx, _gy)
                    sleep(3)
                    focus_since = None
                    idle_since = time.time()
                    # ลองเล่นด่านแรกใน wanted ที่ยังไม่ done (ไม่รู้ว่ากด GO ไหน แต่สมมติด่านแรก)
                    _s_fb = next((_s for _s in wanted if _s not in done), None)
                    if _s_fb is not None:
                        _stage_timeout_fb = float(config.get("play_stage_stage_timeout", 40))
                        _stage_pos_fb = self._login_kaiby_wait_click(
                            f"img/auto-play-stage/stage{_s_fb}.png", _stage_timeout_fb, sim)
                        if _stage_pos_fb is not None:
                            sleep(1)
                            print(f"[{self.device_id}] [PLAY-STAGE] fallback - เล่นด่าน {_s_fb}")
                            if _s_fb == "100" and not getattr(self, "_ps_fix100_done", False):
                                self._ps_fix100_done = True
                                self._ps_flow100(sim, "ด่าน 100")
                            self._ps_buyhelp_battle()
                            if _s_fb == "30":
                                _fx_sec = float(config.get("play_stage_fixnext_sec", 10))
                                if self._login_kaiby_wait_click("img/auto-play-stage/fix-nextstage30.png", _fx_sec, sim):
                                    sleep(1)
                                    if self._login_kaiby_wait_click("img/auto-play-stage/fix-nextstage30ok.png", _fx_sec, sim):
                                        sleep(1)
                            self._ps_play_stage()
                            done.add(_s_fb)
                            self._ps_skip_track = {}
                            continue
                    print(f"[{self.device_id}] [PLAY-STAGE] fallback - กด go-stage แล้ว แต่หา stage{_s_fb}.png ไม่เจอ - จบ")
                    break
                print(f"[{self.device_id}] [PLAY-STAGE] ไม่เจอด่านที่เหลือ {idle_sec:.0f}s - จบ")
                break
            sleep(1)

    def _event_back_spam(self):
        """กด event.png แล้วรัว BACK จนเจอ cancel.png (กด) หรือ stoplogin.png (Triple Back Mode)"""
        print(f"[{self.device_id}] [EVENT] Detected event.png, clicking and starting Triple Back spam...")
        self.click("img/event.png")
        sleep(1)

        back_press_count = 0
        while True:
            # BACK ทีละ event_back_step ครั้ง (default 1) แล้วรอ event_back_wait วิ (default 0.8) ให้เกมปิดป๊อปอัพทัน
            # (เดิมรัว 3 ครั้ง/0.3 วิ - กดเลยไปเจอหน้า "ออกจากเกม?" แล้ววน event -> back -> cancel ไม่จบ)
            _step = max(1, int(config.get("event_back_step", 1) or 1))
            for _ in range(_step):
                self.adb_shell("input keyevent KEYCODE_BACK")
            back_press_count += _step
            print(f"[{self.device_id}] [EVENT] Back x{_step} (Total: {back_press_count})")

            sleep(float(config.get("event_back_wait", 0.8)))
            self.capture_screen()

            # ถ้าเจอ cancel.png หรือ stoplogin.png ให้หยุด
            if self.exists_in_cache("img/cancel.png"):
                print(f"[{self.device_id}] [EVENT] Found cancel.png, clicking...")
                self.click("img/cancel.png")
                sleep(float(config.get("event_after_cancel_wait", 2.0)))   # รอป๊อปอัพถัดไปขึ้นก่อน ไม่งั้นกด event ไม่ทัน
                break

            if self.exists_in_cache("img/stoplogin.png"):
                print(f"[{self.device_id}] [EVENT] Found stoplogin.png, breaking loop.")
                break

            if back_press_count >= 30: # ป้องกันลูปค้าง (สูงสุด 30 ครั้ง)
                print(f"[{self.device_id}] [EVENT] Max BACK presses reached (30), continuing...")
                break

    @staticmethod
    def _login_kaiby_img(path):
        """img/login-kaiby/<โฟลเดอร์>/<ชื่อ>.bmp -> ใช้ไฟล์ที่มีจริงในโฟลเดอร์ (.bmp / .png / .jpg)"""
        stem = os.path.splitext(path)[0]
        for ext in (".bmp", ".png", ".jpg"):
            if os.path.exists(stem + ext):
                return stem + ext
        return path

    def _login_kaiby_wait_click(self, path, timeout=0, similarity=0.8, tap=True, nudge=None, escape=None, retap=None):
        """รอจนเจอรูปแล้วกด - คืนตำแหน่งที่กด หรือ None ถ้าหมดเวลา (timeout <= 0 = รอจนเจอ ไม่มี timeout)
        tap=False = รอดูเฉย ๆ ไม่กด
        escape=(path, sec) = รูปนี้ค้างต่อเนื่องครบ sec วิ -> กดแล้วคืน "escape" (เลิกรอ)
        retap = รูปของ step ก่อนหน้า: ตอน nudge ถ้ายังเห็นอยู่ (กดแล้วไม่ติดเพราะ tutorial บัง) -> กดซ้ำ
        nudge=(x, y) = ไม่เจอนานทุก login_kaiby_nudge_sec วิ -> แตะจุดนี้ 1 ครั้ง (ข้ามกล่องข้อความ tutorial ที่บังอยู่)"""
        path = self._login_kaiby_img(path)
        start = time.time()
        next_log = start + 30
        _nudge_every = float(config.get("login_kaiby_nudge_sec", 8))
        next_nudge = start + _nudge_every
        while timeout <= 0 or time.time() < start + timeout:
            self.last_activity_time = time.time()   # กำลังรอขั้นถัดไป - ไม่ให้ safety 500s รีสตาร์ท
            # dead-game guard: pidof LGRGS หาย -> ไม่มีทางเจอรูป - โยน restart ให้ handler ข้างบน
            if self._app_is_gone():
                print(f"[{self.device_id}] [LOGIN-KAIBY] เกมเด้งออก (pidof ไม่เจอ) ขณะรอ {os.path.basename(path)} - raise RestartTimeoutError")
                raise RestartTimeoutError(f"wait_click: game gone while waiting for {os.path.basename(path)}")
            self.capture_screen()
            self._ps_check_fixstage()
            self._ps_float_flow100_check()
            self._raid_float_check()
            self._ps_check_deadline()
            if self._ps_cancel_first() or self._cancel_stuck():
                continue
            pos = self._find_in_screen(path, similarity)
            if pos is not None:
                if tap:
                    self.tap(*pos)
                return pos
            if escape:
                # นับต่อเนื่องข้าม step (self._esc_seen) - ล้างตอนรูปหายเท่านั้น
                _epos = self._find_in_screen(self._login_kaiby_img(escape[0]), similarity)
                if _epos is None:
                    self._esc_seen = None
                elif getattr(self, "_esc_seen", None) is None:
                    self._esc_seen = time.time()
                elif time.time() - self._esc_seen >= escape[1]:
                    self._esc_seen = None
                    print(f"[{self.device_id}] [LOGIN-KAIBY] {os.path.basename(escape[0])} ค้าง {escape[1]:.0f}s - กดแล้วเลิกรอ")
                    self.tap(*_epos)
                    return "escape"
            if nudge and time.time() >= next_nudge:
                print(f"[{self.device_id}] [LOGIN-KAIBY] ไม่เจอ {os.path.basename(path)} - แตะข้าม tutorial {nudge}")
                self.tap(*nudge)
                if retap:
                    sleep(1)
                    self.capture_screen()
                    _rp = self._find_in_screen(self._login_kaiby_img(retap), similarity)
                    if _rp is not None:
                        print(f"[{self.device_id}] [LOGIN-KAIBY] กด {os.path.basename(retap)} ซ้ำ (ครั้งก่อนไม่ติด)")
                        self.tap(*_rp)
                next_nudge = time.time() + _nudge_every
            if time.time() >= next_log:
                print(f"[{self.device_id}] [LOGIN-KAIBY] ยังรอ {path} ({time.time() - start:.0f}s)")
                next_log += 30
            sleep(0.5)
        print(f"[{self.device_id}] [LOGIN-KAIBY] หมดเวลา {timeout:.0f}s ไม่เจอ {path}")
        return None

    def _login_kaiby_flow(self):
        """img/login-kaiby: เจอทางเลือกไหนทำทางนั้น (wheel / raid-boss)
        ทำซ้ำได้เรื่อย ๆ จนกว่าจะไม่เจออะไรเลยติดกัน login_kaiby_idle_sec (default 15s) -> กลับไปทำตาม config"""
        base = "img/login-kaiby"
        idle_sec = float(config.get("login_kaiby_idle_sec", 15))
        step_timeout = float(config.get("login_kaiby_step_timeout", 0))   # 0 = รอจนเจอ
        deadline = time.time() + idle_sec
        # checkpoint: ต้องเจอ stoplogin ค้างต่อเนื่อง login_kaiby_stoplogin_sec (default 5s) ก่อน ห้ามลัด
        hold_sec = float(config.get("login_kaiby_stoplogin_sec", 5))
        _gate_timeout = float(config.get("login_kaiby_stoplogin_timeout", 0))   # 0 = รอจนเจอ ไม่มี timeout
        wait_until = time.time() + _gate_timeout if _gate_timeout > 0 else float("inf")
        seen_since = None

        def _try_floating_sos2():
            if int(config.get("login-kaiby", 0) or 0) != 1 or self._screen is None:
                return False
            _sos2_path = self._login_kaiby_img("img/login-kaiby/login-raid/login-sos2.bmp")
            _sos2_sim = float(config.get("login_kaiby_sos2_sim", 0.6))
            _match = self._best_match_any(self._screen, _sos2_path, self.NET_SCALES)
            if not _match or _match[0] < _sos2_sim:
                return False
            _pos = (_match[1], _match[2])
            print(f"[{self.device_id}] [LOGIN-KAIBY] เจอ login-sos2 ลอย (score {_match[0]:.2f}, x{_match[3]:.2f}) -> เริ่ม flow จาก SOS2 ที่ {_pos}")
            self._login_kaiby_sos_sequence(tag="[LOGIN-KAIBY-FLOAT-SOS2]", sos2_pos=_pos)
            return True

        while True:
            self.last_activity_time = time.time()   # กำลังรอ checkpoint อยู่ - ไม่ให้ safety 500s รีสตาร์ท
            self.capture_screen()
            if _try_floating_sos2():
                seen_since = None
                continue
            if self.exists_in_cache("img/event.png"):
                # event เด้งมาบัง stoplogin -> รัว BACK ปิดก่อน แล้วนับ 5 วิใหม่
                self._event_back_spam()
                seen_since = None
                continue
            if self.exists_in_cache("img/stoplogin.png", similarity=0.8):
                seen_since = seen_since or time.time()
                if time.time() - seen_since >= hold_sec:
                    print(f"[{self.device_id}] [LOGIN-KAIBY] stoplogin ค้าง {hold_sec:.0f}s แล้ว - เริ่มหา wheel/raid-boss")
                    break
            else:
                seen_since = None
            if time.time() > wait_until:
                print(f"[{self.device_id}] [LOGIN-KAIBY] ไม่เจอ stoplogin ค้าง {hold_sec:.0f}s - ข้าม login-kaiby")
                return
            sleep(0.5)

        # เริ่มได้เฉพาะขั้นแรก (wheel1 หรือ raid-boss1 - อันไหนขึ้นก่อนก็ได้) แล้วไล่ตามลำดับ ห้ามข้ามขั้น
        deadline = time.time() + idle_sec
        _rb_back = self._login_kaiby_img(f"{base}/raid-boss/back.bmp")
        _rb_sec = float(config.get("login_kaiby_raid_back_sec", 5))
        _rb_since = None
        while time.time() < deadline or _rb_since is not None:
            self.last_activity_time = time.time()
            self.capture_screen()
            if _try_floating_sos2():
                deadline = time.time() + idle_sec
                continue

            # 0) ค้างหน้า Event Raid (back.bmp ค้างครบ 20s) ไม่ว่าจะมาจากขั้นไหน -> กด back ออก
            #    ยังเห็น back อยู่ตอนหมดเวลา idle -> รอให้ครบ 20s ก่อน ไม่ปล่อยไปทำงานอื่นทั้งที่ค้างหน้านี้
            _bp = self._find_in_screen(_rb_back, 0.8)
            if _bp is None:
                _rb_since = None
            elif _rb_since is None:
                _rb_since = time.time()
            elif time.time() - _rb_since >= _rb_sec:
                print(f"[{self.device_id}] [LOGIN-KAIBY] back.bmp (Event Raid) ค้าง {_rb_sec:.0f}s - กด back")
                self.tap(*_bp)
                _rb_since = None
                sleep(2)
                deadline = time.time() + idle_sec
                continue

            # 1) wheel1 -> wheel2 -> wheel3 -> กดตำแหน่ง wheel3 รัว ๆ -> back
            if self.exists_in_cache(self._login_kaiby_img(f"{base}/wheel/wheel1.bmp"), similarity=0.8):
                print(f"[{self.device_id}] [LOGIN-KAIBY] เจอ wheel1 - เริ่มทำ wheel")
                self._login_kaiby_wait_click(f"{base}/wheel/wheel1.bmp", step_timeout)
                sleep(1)
                if self._login_kaiby_wait_click(f"{base}/wheel/wheel2.bmp", step_timeout):
                    sleep(1)
                    pos = self._login_kaiby_wait_click(f"{base}/wheel/wheel3.bmp", step_timeout)
                    if pos:
                        taps = int(config.get("login_kaiby_wheel_taps", 20))
                        for _ in range(taps):
                            self.tap(*pos)
                            sleep(0.3)
                        print(f"[{self.device_id}] [LOGIN-KAIBY] กด wheel3 รัว {taps} ครั้งแล้ว - กด back")
                        self._login_kaiby_wait_click(f"{base}/wheel/back.bmp", step_timeout)
                        sleep(1)
                deadline = time.time() + idle_sec
                continue

            # 2) เจอ checkpoint-rainboss ก่อน -> raid-boss1 -> ... -> raid-boss6
            if self.exists_in_cache(self._login_kaiby_img(f"{base}/raid-boss/checkpoint-rainboss.bmp"), similarity=0.8):
                print(f"[{self.device_id}] [LOGIN-KAIBY] เจอ checkpoint-rainboss - เริ่มทำ raid-boss")
                _back = f"{base}/raid-boss/back.bmp"
                _back_sec = float(config.get("login_kaiby_raid_back_sec", 5))
                self._esc_seen = None
                _escaped = False
                # raid-boss3/5 ถูก tutorial บัง matchTemplate ไม่ติด -> ข้ามไป ใช้พิกัดคงที่หลัง raid-boss2/4 แทน
                # ลำดับ: raid-boss1 -> raid-boss2 -> delay+tap(689,363) -> raid-boss4 -> delay+tap(757,232) -> raid-boss6
                _rb2_delay = float(config.get("login_kaiby_raid_boss2_delay", 8))
                _rb2_xy = tuple(config.get("login_kaiby_raid_boss2_xy", [689, 363]))
                _rb4_delay = float(config.get("login_kaiby_raid_boss4_delay", 8))
                _rb4_xy = tuple(config.get("login_kaiby_raid_boss4_xy", [757, 232]))
                self._raid_float_active = False
                self._raid_float_seen = {}
                try:
                    for i in (1, 2, 4, 6):
                        # หน้า Event Raid มีกบ tutorial บัง (Win the competition...) -> แตะกล่องข้อความให้ไปต่อ
                        _nd = tuple(config.get("login_kaiby_raid_nudge", [550, 190]))
                        # ทุก step ไม่มี timeout - กดตามลำดับ ห้ามข้าม จนกว่าจะเจอ (ออกได้ทางเดียวคือ back.bmp ค้างครบ -> escape)
                        _r = self._login_kaiby_wait_click(f"{base}/raid-boss/raid-boss{i}.bmp", 0, 0.8, nudge=_nd,
                                                          escape=(_back, _back_sec))
                        if _r is None:
                            break
                        if _r == "escape":
                            print(f"[{self.device_id}] [LOGIN-KAIBY] จบ raid-boss (กด back)")
                            _escaped = True
                            break
                        # หลัง raid-boss2 -> รอ 8s แล้วยิงพิกัด raid-boss3 ตรง ๆ (ไม่ scan เพราะโดนบัง)
                        if i == 2:
                            print(f"[{self.device_id}] [LOGIN-KAIBY] raid-boss2 ติด - รอ {_rb2_delay:.0f}s แล้วแตะพิกัด raid-boss3 {_rb2_xy}")
                            sleep(_rb2_delay)
                            self.tap(*_rb2_xy)
                        # หลัง raid-boss4 -> รอ 8s แล้วยิงพิกัด raid-boss5 ตรง ๆ
                        elif i == 4:
                            print(f"[{self.device_id}] [LOGIN-KAIBY] raid-boss4 ติด - รอ {_rb4_delay:.0f}s แล้วแตะพิกัด raid-boss5 {_rb4_xy}")
                            sleep(_rb4_delay)
                            self.tap(*_rb4_xy)
                        sleep(1)
                finally:
                    self._raid_float_active = False
                    self._raid_float_seen = {}
                if not _escaped:
                    # ทำครบ raid-boss6 แล้ว -> กด back.bmp ออกจากหน้า Event Raid ทันที (เจอเมื่อไหร่กดเลย รอสูงสุด 20s)
                    print(f"[{self.device_id}] [LOGIN-KAIBY] raid-boss ครบแล้ว - กด back")
                    if self._login_kaiby_wait_click(_back, _back_sec):
                        sleep(2)
                deadline = time.time() + idle_sec
                continue

            # 3) login-raid (SOS): login-sos1 -> sos2 -> sos3 -> รัว ESC จนเจอ cancel
            #    -> login-sos4 -> new5 -> รัว ESC จนเจอ cancel
            if self.exists_in_cache(self._login_kaiby_img(f"{base}/login-raid/login-sos1.bmp"), similarity=0.8):
                self._login_kaiby_sos_sequence(tag="[LOGIN-KAIBY]")
                deadline = time.time() + idle_sec
                continue

            sleep(0.5)
        print(f"[{self.device_id}] [LOGIN-KAIBY] ไม่เจอ wheel/raid-boss/login-raid {idle_sec:.0f}s - ทำงานตาม config ต่อ")

    def _multi_scale_wait_click(self, path, timeout, sim, nudge=None, tag="[SCAN]"):
        """รอจนเจอรูปที่สเกลไหนก็ได้ (NET_SCALES) แล้วแตะกลางกรอบ - คืน (x,y) หรือ None
        timeout <= 0 = รอตลอดกาล. nudge=(x,y) = แตะพิกัดนี้ทุก login_kaiby_nudge_sec (8s) ที่ยังไม่เจอ
        ใช้ _best_match_any ที่ same scaler ของ NET popup - ทนรูปเพี้ยน + เครื่องสเกลต่าง"""
        start = time.time()
        _nudge_every = float(config.get("login_kaiby_nudge_sec", 8))
        next_nudge = start + _nudge_every
        next_log = start + 30
        while timeout <= 0 or time.time() < start + timeout:
            self.last_activity_time = time.time()
            # dead-game guard
            if self._app_is_gone():
                print(f"[{self.device_id}] {tag} เกมเด้งออก (pidof ไม่เจอ) - raise RestartTimeoutError")
                raise RestartTimeoutError(f"multi_scale_wait_click: game gone while waiting for {os.path.basename(path)}")
            self.capture_screen()
            if self._screen is not None:
                _b = self._best_match_any(self._screen, path, self.NET_SCALES)
                if _b is not None:
                    _score, _cx, _cy, _sc = _b[0], _b[1], _b[2], _b[3]
                    if _score >= sim:
                        print(f"[{self.device_id}] {tag} เจอ {os.path.basename(path)} "
                              f"(score {_score:.2f}, x{_sc:.2f}) -> tap ({_cx},{_cy})")
                        self.tap(_cx, _cy)
                        return (_cx, _cy)
            if nudge and time.time() >= next_nudge:
                print(f"[{self.device_id}] {tag} ยังไม่เจอ {os.path.basename(path)} - nudge tap {nudge}")
                try: self.tap(*nudge)
                except Exception: pass
                next_nudge = time.time() + _nudge_every
            if time.time() >= next_log:
                print(f"[{self.device_id}] {tag} ยังรอ {os.path.basename(path)} ({time.time() - start:.0f}s)")
                next_log += 30
            sleep(0.5)
        print(f"[{self.device_id}] {tag} หมดเวลา {timeout:.0f}s ไม่เจอ {os.path.basename(path)}")
        return None

    def _login_kaiby_sos_sequence(self, tag="[SOS]", sos2_pos=None):
        """SOS popup flow: sos1 -> sos2 -> sos3 (รอนาน, story screen ก่อน) -> ESC-until-cancel
        -> sos4 -> new5 -> ESC-until-cancel

        gate: ESC-until-cancel ยิงได้เฉพาะ step ก่อนหน้า tap สำเร็จ (ไม่เจอ sos3 -> ไม่ ESC
        กัน ESC ไปสุ่มปิดจออื่น)
        sos3 รอ login_kaiby_sos3_sec (default 60s) - หลัง sos2 มี story screen 'To save the Space Station...' คั่น
        sos1/2/4/new5 รอ login_kaiby_sos_step_sec (default 15s)"""
        base = "img/login-kaiby"
        step_timeout = float(config.get("login_kaiby_sos_step_sec", 15))
        sos3_timeout = float(config.get("login_kaiby_sos3_sec", 0))   # 0 = รอจนเจอ ไม่มี timeout
        sos4_timeout = float(config.get("login_kaiby_sos4_sec", 60))
        _max_esc = int(config.get("login_kaiby_sos_max_esc", 40))
        _esc_wait = float(config.get("event_back_wait", 0.8))

        def _esc_until_cancel(label):
            # คัดลอกวิธีจาก test_esc.py ที่ user confirmed ทำงาน - ยิง ESCAPE/BACK/MENU/tap/swipe วนรอบ
            # ใช้ subprocess ตรง (ไม่ผ่าน self.adb_shell wrapper) เหมือน test_esc.py
            _nxy = tuple(config.get("login_kaiby_sos3_nudge", [480, 460]))
            print(f"[{self.device_id}] {tag} {label} - ใช้ลำดับ test_esc.py: ESCAPE/BACK/MENU/tap({_nxy[0]},{_nxy[1]})/swipe วนจนเจอ cancel")

            def _raw(cmd_parts):
                try:
                    subprocess.run([self.adb_cmd, "-s", self.device_id, "shell"] + cmd_parts,
                                   capture_output=True, timeout=5)
                except Exception: pass

            _n = 0
            _esc_max = int(config.get("login_kaiby_sos_max_esc", 40))
            while _n < _esc_max:
                self.last_activity_time = time.time()
                # dead-game guard
                if self._app_is_gone():
                    print(f"[{self.device_id}] {tag} {label} - เกมเด้งออก (pidof ไม่เจอ) ขณะ ESC - raise RestartTimeoutError")
                    raise RestartTimeoutError(f"esc_until_cancel: game gone during {label}")
                # 1) ESCAPE x3
                for _ in range(3): _raw(["input", "keyevent", "KEYCODE_ESCAPE"]); time.sleep(0.2)
                # 2) BACK x3
                for _ in range(3): _raw(["input", "keyevent", "KEYCODE_BACK"]); time.sleep(0.2)
                # 3) MENU
                _raw(["input", "keyevent", "KEYCODE_MENU"]); time.sleep(0.2)
                # 4) tap TOUCH SCREEN x3
                for _ in range(3): _raw(["input", "tap", str(_nxy[0]), str(_nxy[1])]); time.sleep(0.2)
                # 5) swipe ตรงกลางจอ
                _raw(["input", "swipe", "480", "540", "480", "300", "200"])
                _n += 1
                sleep(float(config.get("event_back_wait", 0.8)))
                self.capture_screen()
                if self.exists_in_cache("img/cancel.png"):
                    print(f"[{self.device_id}] {tag} รอบ {_n} เจอ cancel - กด แล้วหยุด")
                    self.click("img/cancel.png")
                    sleep(1)
                    return
                if _n >= _max_esc:
                    print(f"[{self.device_id}] {tag} รอบ {_n} ยังไม่เจอ cancel - เลิก")
                    return

        if sos2_pos is None:
            print(f"[{self.device_id}] {tag} เจอ login-sos1 - เริ่มทำ login-raid (step {step_timeout:.0f}s, sos3 {sos3_timeout:.0f}s)")
        _nudge_xy = tuple(config.get("login_kaiby_sos3_nudge", [480, 460]))
        # ถ้าถูกเรียกจาก float-scan (POPUP tag) = sos1 ถูกยืนยันบนจอแล้ว - กดตรงที่เจอเลย
        # ไม่ต้อง wait_click ซ้ำ (เสียเวลา + nudge อาจทำ sos1 หลุดก่อนกด)
        _popup_sos_sim = float(config.get("login_kaiby_sos_sim", 0.7))
        if sos2_pos is not None:
            print(f"[{self.device_id}] {tag} เริ่มจาก login-sos2 ที่ {sos2_pos}")
        elif "POPUP" in tag:
            self.capture_screen()
            _p1 = self._find_in_screen(f"{base}/login-raid/login-sos1.bmp", _popup_sos_sim)
            if _p1:
                print(f"[{self.device_id}] {tag} sos1 - กดตรง ({_p1[0]},{_p1[1]}) (POPUP shortcut)")
                self.tap(*_p1)
            else:
                print(f"[{self.device_id}] {tag} sos1 (POPUP) match หลุด - ข้าม ไป sos2 เลย")
        else:
            _p1 = self._login_kaiby_wait_click(f"{base}/login-raid/login-sos1.bmp", step_timeout)
            print(f"[{self.device_id}] {tag} sos1 -> {_p1}")
        if sos2_pos is None:
            sleep(1)
        # sos2: ค้นและกด login-sos2.bmp ทันที; verify-lab และ blind-tap เป็น fallback
        # retry after each check while login-sos1 remains; keep the existing ESC/BACK recovery
        _sos2_sim = float(config.get("login_kaiby_sos2_sim", 0.6))
        _sos2_path = self._login_kaiby_img(f"{base}/login-raid/login-sos2.bmp")
        _sos2_fallback = tuple(config.get("login_kaiby_sos2_blind_tap", [722, 165]))
        _sos2_retry_sec = float(config.get("login_kaiby_sos2_retry_sec", 10))
        _lab_path = self._login_kaiby_img(f"{base}/login-raid/verify-lab.bmp")
        _lab_sim = float(config.get("login_kaiby_verify_lab_sim", 0.7))
        _lab_tap = tuple(config.get("login_kaiby_sos2_lab_tap", [777, 198]))
        _lab_wait = float(config.get("login_kaiby_verify_lab_wait", 15))

        def _popup_still_up():
            self.capture_screen()
            _match = self._best_match_any(self._screen, _sos2_path, self.NET_SCALES) if self._screen is not None else None
            return bool(_match and _match[0] >= _sos2_sim)

        _p2 = None
        _retry = 0
        while True:
            if sos2_pos is not None and _retry == 0:
                _p2 = sos2_pos
                self.tap(*_p2)
            else:
                _p2 = self._multi_scale_wait_click(
                    _sos2_path, step_timeout, _sos2_sim,
                    nudge=_nudge_xy, tag=f"{tag} sos2-ms try {_retry+1}")
            print(f"[{self.device_id}] {tag} sos2 image-first (try {_retry+1}) -> {_p2}")
            if not _p2:
                _lab_deadline = time.time() + _lab_wait
                _lab_hit = False
                while time.time() < _lab_deadline:
                    self.capture_screen()
                    if self.exists_in_cache(_lab_path, similarity=_lab_sim):
                        print(f"[{self.device_id}] {tag} sos2 fallback - เจอ verify-lab -> tap {_lab_tap}")
                        try: self.tap(*_lab_tap)
                        except Exception: pass
                        _lab_hit = True
                        _p2 = _lab_tap
                        break
                    sleep(0.5)
                if not _lab_hit:
                    print(f"[{self.device_id}] {tag} sos2 ไม่เจอทั้งภาพและ verify-lab - blind tap {_sos2_fallback}")
                    try:
                        for _i in range(3):
                            self.tap(*_sos2_fallback)
                            sleep(0.5)
                        _p2 = _sos2_fallback
                    except Exception: pass
            # รอ sos2_retry_sec แล้วเช็ค popup ยังอยู่ไหม
            sleep(_sos2_retry_sec)
            if not _popup_still_up():
                print(f"[{self.device_id}] {tag} sos2 - popup ไปแล้วหลัง try {_retry+1}")
                break
            print(f"[{self.device_id}] {tag} sos2 - popup ยังอยู่ครบ {_sos2_retry_sec:.0f}s - ESC+BACK ก่อนลองใหม่")
            try:
                for _k in ("KEYCODE_ESCAPE", "KEYCODE_BACK"):
                    for _ in range(3):
                        self.adb_shell(f"input keyevent {_k}")
                        sleep(0.2)
            except Exception: pass
            sleep(1)
            if not _popup_still_up():
                print(f"[{self.device_id}] {tag} sos2 - popup ไปแล้วหลัง ESC/BACK")
                break
            _retry += 1
            print(f"[{self.device_id}] {tag} sos2 - ลองใหม่ ({_retry+1})")
        if _p2:
            sleep(1)
            _sos3_path = self._login_kaiby_img(f"{base}/login-raid/login-sos3.bmp")
            _sos3_sim = float(config.get("login_kaiby_sos3_sim", 0.6))
            _p3 = self._multi_scale_wait_click(
                _sos3_path, sos3_timeout, _sos3_sim,
                nudge=_nudge_xy, tag=f"{tag} sos3-multiscale")
            print(f"[{self.device_id}] {tag} sos3 -> {_p3}")
            if _p3:
                sleep(1)
                _esc_until_cancel("หลัง sos3")
                _p4 = self._login_kaiby_wait_click(
                    f"{base}/login-raid/login-sos4.bmp", sos4_timeout,
                    nudge=_nudge_xy)
                print(f"[{self.device_id}] {tag} sos4 -> {_p4}")
                if _p4:
                    sleep(1)
                    _pn = self._login_kaiby_wait_click("img/new5.png", step_timeout)
                    print(f"[{self.device_id}] {tag} new5 -> {_pn}")
                    if _pn:
                        sleep(1)
                        _esc_until_cancel("หลัง new5")
                    else:
                        print(f"[{self.device_id}] {tag} ไม่เจอ new5 ใน {step_timeout:.0f}s - จบ SOS flow (ไม่ ESC)")
                else:
                    print(f"[{self.device_id}] {tag} ไม่เจอ sos4 ใน {sos4_timeout:.0f}s - จบ SOS flow")
            else:
                print(f"[{self.device_id}] {tag} sos3 ไม่เจอ - ไม่ยิง ESC/BACK เพื่อกันกดผิดหน้า")
        else:
            print(f"[{self.device_id}] {tag} ไม่มีการกด SOS2 สำเร็จ - จบ SOS flow โดยไม่ยิง ESC")

    # ===== ported from ranger-gear.py (core screen/click/popup helpers) =====

    NET_SIM_GREEN = 0.65   # ปุ่มใน NET_POPUPS เป็นปุ่มเขียวสดทั้งหมด: จุดที่เจอเป็นสีเขียวจริง (เช็คจากภาพสี) ยอมรับคะแนนต่ำลงได้

    def _is_green_button(self, cx, cy, tw, th):
        """กรอบที่ match เป็นปุ่มสีเขียวจริงไหม - ดูจากภาพสีล่าสุดตรงขอบซ้าย/ขวา/บน/ล่าง (เลี่ยงตัวหนังสือขาวตรงกลาง)

        ปุ่ม RETRY / PLAY / OK ของเกมพื้นเขียวสด (B,G,R ราว 49,194,8) ต้องเขียวอย่างน้อย 3 ใน 4 จุด
        ไม่มีภาพสี (เฟรมเก่า/decode ไม่ได้) -> False = ใช้เกณฑ์ปกติ
        """
        color = getattr(self, "_screen_color", None)
        if color is None or getattr(color, "ndim", 0) != 3:
            return False
        H, W = color.shape[:2]
        x0, y0 = cx - tw // 2, cy - th // 2
        mx, my = max(1, int(tw * 0.05)), max(1, int(th * 0.12))
        pts = ((x0 + mx, cy), (x0 + tw - 1 - mx, cy), (cx, y0 + my), (cx, y0 + th - 1 - my))
        ok = 0
        for x, y in pts:
            if 0 <= x < W and 0 <= y < H:
                b, g, r = (int(v) for v in color[y, x])
                if g >= 120 and g > r + 60 and g > b + 60:
                    ok += 1
        return ok >= 3

    def _net_popup_paths(self):
        """NET_POPUPS ที่ตัดรูปซ้ำออก (เนื้อหาเหมือนกันเป๊ะ เช่น fixnet.png กับ fixnet-tiket.png) - ประหยัด matchTemplate"""
        cached = getattr(self, "_net_paths_cache", None)
        if cached is not None:
            return cached
        out, seen = [], []
        for p in self.NET_POPUPS:
            t = self._get_template(p)
            if t is None:
                continue
            if any(t.shape == s.shape and np.array_equal(t, s) for s in seen):
                continue
            seen.append(t)
            out.append(p)
        self._net_paths_cache = tuple(out)
        return self._net_paths_cache


    def _best_match_any(self, screen, path, scales):
        """เหมือน _best_match แต่คืนตัวที่ดีที่สุดเสมอไม่มีเกณฑ์: (score, cx, cy, scale, tw, th) หรือ None"""
        tmpl0 = self._get_template(path)
        if tmpl0 is None:
            return None
        best = None
        for sc in scales:
            if sc == 1.0:
                tmpl = tmpl0
            else:
                tmpl = cv2.resize(tmpl0, None, fx=sc, fy=sc,
                                  interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_CUBIC)
            th, tw = tmpl.shape[:2]
            if screen.shape[0] < th or screen.shape[1] < tw:
                continue
            res = cv2.matchTemplate(screen, tmpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if best is None or max_val > best[0]:
                best = (float(max_val), max_loc[0] + tw // 2, max_loc[1] + th // 2, sc, tw, th)
        return best

class _ProcessLogTee:
    """Per-process log tee: ทุก print ใน child process จดลง logs/<device>.txt
    (multiprocessing spawn ไม่ inherit DeviceLogTee จาก parent -> ต้องตั้งใน child เอง)"""
    MAX_BYTES = 20 * 1024 * 1024
    def __init__(self, real, device_id):
        self.real = real
        self.dev = str(device_id).replace(":", "_")
        self.dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
        self.path = os.path.join(self.dir, f"{self.dev}.txt")
        self.buf = ""
        try: os.makedirs(self.dir, exist_ok=True)
        except Exception: pass
    def write(self, text):
        try: self.real.write(text)
        except Exception: pass
        try:
            self.buf += str(text)
            while "\n" in self.buf:
                line, self.buf = self.buf.split("\n", 1)
                line = line.rstrip("\r")
                if not line.strip(): continue
                try:
                    if os.path.getsize(self.path) > self.MAX_BYTES:
                        old = self.path[:-4] + ".old.txt"
                        if os.path.exists(old): os.remove(old)
                        os.rename(self.path, old)
                except OSError: pass
                try:
                    with open(self.path, "a", encoding="utf-8") as f:
                        f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")
                except Exception: pass
        except Exception: pass
        return len(text) if isinstance(text, str) else 0
    def flush(self):
        try: self.real.flush()
        except Exception: pass
    def isatty(self):
        try: return self.real.isatty()
        except Exception: return False


def run_bot_process(device_id, cli_args_dict, ready_q=None):
    """แต่ละ process จะรัน bot สำหรับ 1 device (แยก CPU core กัน)
    ต้องอยู่นอก if __name__ == '__main__' เพื่อให้ Windows multiprocessing (spawn) หาเจอ
    """
    try:
        # per-device log file (logs/<device>.txt) - ทุก print ใน child ลงไฟล์นี้ด้วย
        try:
            sys.stdout = _ProcessLogTee(sys.stdout, device_id)
            sys.stderr = _ProcessLogTee(sys.stderr, device_id)
        except Exception:
            pass
        # Re-initialize everything in the new process
        load_config()
        find_adb_executable()
        
        # Recreate args namespace from dict
        class Args:
            pass
        _args = Args()
        for k, v in cli_args_dict.items():
            setattr(_args, k, v)
        
        bot = RangerGearBot(device_id, _args)
        bot._ready_q = ready_q   # แจ้ง GUI ว่าพร้อมแล้ว -> ปล่อยเครื่องถัดไปทันที
        bot.run()  # Call run() directly (not start() since we're already in a separate process)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        print(f"[{device_id}] Process crashed: {e}", flush=True)
        for line in traceback.format_exc().rstrip().splitlines():
            print(f"[{device_id}] [TRACE] {line}", flush=True)
        raise


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()  # จำเป็นสำหรับ Windows multiprocessing

    # เก็บ log ทุกบรรทัดลงไฟล์ .txt แยกราย device ในโฟลเดอร์ logs/
    # (คอนโซล/GUI แสดงผลเหมือนเดิม แค่จดลงไฟล์เพิ่ม)
    sys.stdout = DeviceLogTee(sys.stdout)
    sys.stderr = DeviceLogTee(sys.stderr)

    parser = argparse.ArgumentParser(description=f"Auto Ranger+Gear Script v{BOT_VERSION}")
    parser.add_argument("--device", type=str, help="Specific device ID/address to run (e.g. 127.0.0.1:5557)")
    parser.add_argument("--no-start", action="store_true", help="Don't auto-start bot threads in GUI")
    parser.add_argument("--no-reset-adb", action="store_true", help="Don't kill/start ADB server")
    parser.add_argument("--cli", action="store_true", help="Launch in Command Line mode (no GUI)")
    parser.add_argument("--minimized", action="store_true", help="Minimize window")
    parser.add_argument("--skip-warp", action="store_true", help="Skip Cloudflare WARP bootstrap")
    parser.add_argument("--skip-pip", action="store_true", help="Skip Python dependency check/install")
    parser.add_argument("--net-mode", type=str, choices=["1", "2", "3"], help="1 = ExpressVPN, 2 = Proxy Webshare, 3 = WireGuard")
    args = parser.parse_args()

    print_startup_banner()
    _ensure_img_assets_present()
    load_config()

    # === สลับโหมดอัตโนมัติตามไฟล์ proxy (pc_proxy1..99 หรือ proxy.txt): เจอ = Webshare (2), ไม่เจอ = ExpressVPN (1) ===
    _net_mode = (args.net_mode or os.environ.get("LGR_NET_MODE", "")).strip()
    _detected_proxy_path = None if _direct_game_only() else resolve_proxy_file()
    _detected_proxy_name = os.path.basename(_detected_proxy_path) if _detected_proxy_path else "proxy.txt"
    if _direct_game_only():
        _net_mode = "0"
        os.environ["LGR_NET_MODE"] = "0"
        print("[NET-MODE] direct_game_only=1 -> ไม่ใช้ Proxy / ไม่ใช้ VPN เด็ดขาด (เข้าเกมตรง ๆ ไม่ตั้งค่าเครือข่ายใด ๆ)")
    else:
        if _net_mode not in ("1", "2", "3"):
            _auto_pool = load_proxy_pool(_detected_proxy_path)
            _net_mode = "2" if _auto_pool else "1"
            if _auto_pool:
                print(f"[NET-MODE] พบ {_detected_proxy_name} ({len(_auto_pool)} รายการ) -> ใช้โหมด 2 = Proxy Webshare")
            else:
                print("[NET-MODE] ไม่พบ pc_proxy1..99 / proxy.txt (หรือไฟล์ว่าง) -> สลับกลับไปใช้โหมด 1 = ExpressVPN")
        os.environ["LGR_NET_MODE"] = _net_mode
        if _net_mode == "1":
            print("[NET-MODE] โหมด 1 = ExpressVPN (กำลังตรวจสอบ/เปิด swap_bot.py)")
            _ensure_swap_bot_running()
            _wait_for_host_vpn_ready(timeout_sec=35)
        elif _net_mode == "2":
            print(f"[NET-MODE] โหมด 2 = Proxy Webshare (ข้าม swap_bot.py, ใช้ {_detected_proxy_name} ล้วน)")
            # ปิด swap_bot.py / swap_bot.exe ที่อาจเปิดค้างอยู่จากรอบก่อน
            if os.name == "nt":
                try:
                    _kw = {"creationflags": subprocess.CREATE_NO_WINDOW}
                    subprocess.run(["taskkill", "/F", "/IM", "swap_bot.exe"], capture_output=True, timeout=4, check=False, **_kw)
                    subprocess.run(
                        ["powershell", "-NoProfile", "-Command",
                         "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*swap_bot.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                        capture_output=True, timeout=6, check=False, **_kw
                    )
                except Exception:
                    pass
        else:
            print("[NET-MODE] เลือก 3 = WireGuard (เปิดใช้ WireGuard .conf ในอีมูฯ)")
        if not args.skip_warp:
            ensure_warp_bootstrap()
    if not args.skip_pip:
        ensure_python_requirements()

    if args.minimized:
        try:
            import ctypes
            # SW_MINIMIZE = 6 or SW_HIDE = 0. Using 2 (SW_SHOWMINIMIZED) or 6.
            # 2 is show minimized, 0 is hide. Let's use 2 as requested "minimized".
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 2)
        except: pass

    print(f"=== Auto Ranger+Gear Script v{BOT_VERSION} ===")
    print(f"[VERSION] v{BOT_VERSION} | ไฟล์แก้ล่าสุด {time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(os.path.abspath(__file__))))}")
    
    # ลบไฟล์ .lock ทั้งหมดตอนเริ่มรัน (ทั้ง backup/ และ temp/)
    cleanup_count = 0
    # 1. ลบ lock เก่าที่อาจค้างในโฟลเดอร์คิว (backup/ + input-id/)
    for _qf in queue_folder_names():
        queue_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), _qf)
        if os.path.exists(queue_folder):
            for lf in glob.glob(os.path.join(queue_folder, "*.lock")):
                try: os.remove(lf); cleanup_count += 1
                except: pass
    # 2. ลบ lock ใน temp/ranger-locks/
    temp_lock_dir = os.path.join(tempfile.gettempdir(), "ranger-locks")
    if os.path.exists(temp_lock_dir):
        for lf in glob.glob(os.path.join(temp_lock_dir, "*.lock")):
            try: os.remove(lf); cleanup_count += 1
            except: pass
    # 2b. ล้างรายชื่อ IP ที่จดว่าโดนบล็อก/พักไว้จากรอบก่อน (wg_reset_blocked_on_start, default 1)
    #     กันรายชื่อที่จดผิดสะสมจนไม่มี IP ให้ใช้/สร้างใหม่ไม่ได้ - ตัวที่โดนจริงบอทจะทดสอบเจอใหม่เอง
    if int(config.get("wg_reset_blocked_on_start", 1) or 0):
        for _bf in (".blocked.json", ".cooldown.json"):
            try: os.remove(os.path.join(str(config.get("wg_dir", "wg")), _bf)); cleanup_count += 1
            except OSError: pass
    # 3. ล้างการจองไฟล์ WireGuard ของรอบก่อน (แต่ละจอจะจองใหม่ไม่ซ้ำกัน)
    for lf in glob.glob(os.path.join(str(config.get("wg_dir", "wg")), ".claims", "*.lock")):
        try: os.remove(lf); cleanup_count += 1
        except: pass
    if cleanup_count > 0:
        print(f"[CLEANUP] Removed {cleanup_count} stale .lock file(s)")

    # 3. ลบไฟล์ shared_stats.json เพื่อล้างค่าจากรอบเก่า
    shared_stats_file = ui_stats._get_shared_file()
    if os.path.exists(shared_stats_file):
        try:
            os.remove(shared_stats_file)
            print("[CLEANUP] Removed old shared_stats.json")
        except: pass
    
    # รีเซ็ตค่าในหน่วยความจำด้วย
    ui_stats.success_count = 0
    ui_stats.fail_count = 0
    ui_stats.hero_found_list = {}
    ui_stats.device_statuses = {}
    ui_stats.save_shared()
    
    if not find_adb_executable():
        print("ADB Not Found.")
        sys.exit(1)
    
    # Reset ADB and execute port scan (Skip if requested)
    if not args.no_reset_adb:
        print("[INFO] Connecting to all MuMu ports (ADB Restart inside)...")
        connect_known_ports()
        kill_host_vpn()
        warn_host_vpn()
        revive_dead_screens()
        
    devices = []
    if args.device:
        devices = [args.device]
    else:
        running_vms = 0
        try:
            running_vms = len([x for x in mumu_list_instances() if x.get("running")])
        except Exception:
            running_vms = 0
        for attempt in range(5):
            raw_devs = get_connected_devices()
            emulator_devices = [d for d in raw_devs if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
            if emulator_devices:
                devices = emulator_devices
                if not running_vms or len(devices) >= running_vms:
                    break
                print(f"[DEV] เจอแล้ว {len(devices)}/{running_vms} จอ - รอจอที่เหลืออีก 2s...")
                sleep(2)
                connect_known_ports(restart_server=False)
                continue
            if attempt < 4:
                print(f"[DEV] Attempt {attempt+1}: No devices found yet, waiting 3s...")
                sleep(3)
                connect_known_ports(restart_server=False)
    
    if not devices:
        print("[ERROR] No devices connected. Make sure your emulator is running.")
        sys.exit(1)

    print(f"[INFO] Connected Devices ({len(devices)}): {', '.join(devices)}")

    # === ตั้งค่า Proxy Webshare หรือล้าง Proxy เก่า (ถ้าเลือก ExpressVPN) ===
    _ws_manager = None
    if _webshare_mode():
        _ws_pool = load_proxy_pool()
        if not _ws_pool:
            print("[WEBSHARE] ❌ ไม่พบ proxy ใน proxy.txt (หรือไฟล์ว่าง) - รันต่อโดยไม่ตั้ง proxy")
        else:
            if os.name == "nt":
                _base_dir = os.path.dirname(os.path.abspath(__file__))
                _env_clean = os.environ.copy()
                if adb_path:
                    _env_clean["ADB_OVERRIDE"] = adb_path
                for _bat_name in ("DISABLE-ALL-VPN.bat", "clear-proxy.bat"):
                    _bat_fp = os.path.join(_base_dir, _bat_name)
                    if os.path.isfile(_bat_fp):
                        print(f"[WEBSHARE] รัน {_bat_name} อัตโนมัติก่อนตั้งค่า Proxy...")
                        try:
                            subprocess.run(
                                ["cmd", "/c", _bat_fp, "--nopause"],
                                cwd=_base_dir,
                                env=_env_clean,
                                timeout=90,
                                check=False,
                            )
                        except Exception as _be:
                            print(f"[WEBSHARE] WARN: รัน {_bat_name} ไม่สำเร็จ: {_be}")
                config["no_proxy_mode"] = 1
                config["wg_enabled"] = 0
                config["use_host_vpn"] = 0
            _ws_cfg_u = _clean_webshare_base_user(config.get("webshare_username", ""))
            _ws_cfg_p = str(config.get("webshare_password", "") or "").strip()
            if _ws_cfg_u and _ws_cfg_p:
                _ws_st = max(1, int(config.get("webshare_ip_start", 1) or 1))
                _ws_cnt = len(_ws_pool)
                _ws_end = _ws_st + _ws_cnt - 1
                print(f"[WEBSHARE] ใช้รหัส Webshare จาก configmain.json (user={_ws_cfg_u}, จำกัดช่วง IP #{_ws_st}..#{_ws_end} = {_ws_cnt} IP, รูปแบบเดียวกับ proxy.txt)")
            else:
                print(f"[WEBSHARE] โหลด {_detected_proxy_name} สำเร็จ: {len(_ws_pool)} รายการ")
            _ws_manager = _create_webshare_manager(devices, _ws_pool)
            import atexit as _atexit
            _atexit.register(_ws_manager.stop)
            # ติดตั้ง iptables transparent proxy แบบเดียวกับ proxy_injector.py ทุกจอพร้อมกัน
            import threading as _ws_thr
            _ws_threads = []
            for _d in devices:
                _p = _webshare_port_for_device(_d)
                if _p:
                    _t = _ws_thr.Thread(target=_webshare_setup_tproxy, args=(adb_path, _d, _p), daemon=True)
                    _t.start()
                    _ws_threads.append(_t)
            for _t in _ws_threads:
                _t.join(timeout=60)
    elif _direct_game_only():
        # ล้างเฉพาะ Proxy/Bridge/iptables ที่บอทเคยฉีดไว้แบบคลีน ๆ (ไม่แตะ VPN ของผู้ใช้) และปิดเกมก่อนเริ่มใหม่
        _cleanup_bot_injected_proxies(adb_path, devices, stop_game=True)
    else:
        for _d in devices:
            _webshare_clear_tproxy(adb_path, _d)
            _emu_clear_proxy(adb_path, _d)

    # === ล้างเน็ตทุกจอก่อนเริ่ม: ปิด VPN (WireGuard) ที่ค้าง + ล้าง proxy ค้าง แล้วเช็คว่าออกเน็ตได้ ===
    if not _direct_game_only():
        reset_network_all(devices)

    # === ไฟล์ WireGuard ไม่พอจำนวนจอ -> สร้างเพิ่มอัตโนมัติจาก Key Pair ที่มี (wg_gen.py) ===
    # use_host_vpn=1: VPN อยู่บน Windows host - ข้าม auto-gen ทั้งหมด (ไม่แตะโฟลเดอร์ wg/)
    if int(config.get("wg_enabled", 1) or 0) and int(config.get("wg_auto_gen", 1) or 0) and not int(config.get("use_host_vpn", 0) or 0):
        try:
            import wg_gen
            _wgd = str(config.get("wg_dir", "wg"))
            # pool mode (wg_profile เป็น list -> wg_dir='wg/.pool'): ล้าง pool = ล้างกุญแจของ sub ทิ้งหมด -> rebuild จาก sub แทน
            _is_pool = os.path.basename(_wgd.rstrip("/\\")) == ".pool"
            _wg_machine_no(_wgd)   # จำเลขเครื่องจาก server (.managed) ก่อนล้าง wg/
            if _is_pool:
                _wg_resolve_profile()
                _wgd = str(config.get("wg_dir", "wg"))
                _n_pool = len(glob.glob(os.path.join(_wgd, "*.conf")))
                print(f"[WG-GEN] pool mode - rebuild pool จาก sub ของ wg_profile: {_n_pool} ไฟล์")
            if int(config.get("wg_clear_on_start", 1) or 0) and not _is_pool:
                # เริ่มบอททุกครั้ง: ล้างไฟล์ IP ใน wg/ ทิ้งหมด (รวม .managed ที่ทำให้ไม่ยอมสร้างเอง) แล้วสร้างใหม่
                # เก็บกุญแจไว้ก่อนลบ (keypair.txt) -> ไฟล์จาก server ก็ยังสร้างใหม่ได้ด้วยกุญแจเดิมของเครื่อง
                os.makedirs(_wgd, exist_ok=True)
                _old = glob.glob(os.path.join(_wgd, "*.conf"))
                _kp = os.path.join(_wgd, "keypair.txt")
                # server (RemoteFileManager) เพิ่งส่งไฟล์มา (.managed) -> ใช้กุญแจจาก server เป็นกุญแจของเครื่องนี้ (ทับของเก่า)
                if _old and (os.path.exists(os.path.join(_wgd, ".managed")) or not os.path.exists(_kp)):
                    try:
                        shutil.copyfile(_old[0], _kp)
                        print(f"[WG-GEN] เก็บกุญแจของเครื่องจาก {os.path.basename(_old[0])} -> keypair.txt")
                    except OSError:
                        pass
                for _f in (_old + glob.glob(os.path.join(_wgd, ".claims", "*")) + glob.glob(os.path.join(_wgd, ".split", "*"))
                           + [os.path.join(_wgd, ".managed")]):
                    try: os.remove(_f)
                    except OSError: pass
                # wg.txt (config แบบวางรวมไฟล์เดียว) ค้างอยู่ -> ทุกจอได้ไฟล์เดิมซ้ำ ๆ ; เก็บสำรองไว้ ไม่ใช้
                if os.path.exists(os.path.join(_wgd, "wg.txt")):
                    try:
                        os.replace(os.path.join(_wgd, "wg.txt"), os.path.join(_wgd, "wg.txt.bak"))
                        print("[WG-GEN] ย้าย wg/wg.txt -> wg.txt.bak (ไม่ใช้แล้ว)")
                    except OSError:
                        pass
                print(f"[WG-GEN] ล้างไฟล์ IP ใน wg/ ทิ้ง {len(_old)} ไฟล์ - สร้างใหม่")
            if not glob.glob(os.path.join(_wgd, "*.conf")):
                # ครั้งแรก/ไฟล์หมด: wg/ ว่าง -> สร้าง IP ก่อนเริ่มงานเสมอ (.managed ค้างจาก remote ทำให้ wg_gen ไม่ยอมสร้าง)
                os.makedirs(_wgd, exist_ok=True)
                try: os.remove(os.path.join(_wgd, ".managed"))
                except OSError: pass
                print("[WG-GEN] wg/ ยังไม่มีไฟล์ IP - สร้างให้ก่อนเริ่มบอท...")
            _mach = _wg_machine_no(_wgd)   # เลขเครื่องจาก server (ไม่มี -> wg_machine ใน config) 0 = ปิด
            _per = max(int(config.get("wg_per_machine", 0) or 0), len(devices) + int(config.get("wg_gen_spare", 2)))
            if os.path.exists(os.path.join(_wgd, "keypair.txt")):
                # มีกุญแจของเครื่องเอง (จาก server) -> ใช้กุญแจนี้ ไม่ใช้กุญแจรวมใน wg_accounts/ (ซ้ำกับเครื่องอื่น)
                wg_gen.generate(_per, config.get("wg_gen_countries") or None, _wgd, _mach, "", 0)
            else:
                wg_gen.generate(_per, config.get("wg_gen_countries") or None, _wgd, _mach,
                                str(config.get("wg_account", "") or "").strip() or None,   # เลือกบัญชี: wg_accounts/<ชื่อ>/
                                int(config.get("wg_total_machines", 30) or 30))
        except Exception as e:
            print(f"[WG-GEN] สร้างไฟล์อัตโนมัติไม่สำเร็จ: {e}")

    # === สร้าง IP ใหม่ทุก ๆ wg_regen_every_min นาที (default 60): ลบไฟล์ .conf เก่าใน wg/ ทิ้ง แล้วสร้างชุดใหม่ตามที่ตั้งไว้ ===
    #     จอที่ต่อ VPN อยู่แล้วไม่โดนตัด (tunnel อยู่ในเครื่องแล้ว) - ชุดใหม่ใช้ตอนจอต้องเปลี่ยน IP ครั้งถัดไป ; 0 = ปิด
    def _wg_regen_loop(_per_default):
        import glob as _glob
        while True:
            mins = float(config.get("wg_regen_every_min", 0) or 0)
            if mins <= 0:
                return
            if os.path.exists(os.path.join(str(config.get("wg_dir", "wg")), ".managed")):
                print("[WG-GEN] ไฟล์ IP มาจาก server (.managed) - ไม่สร้าง/ลบเองตามรอบ")
                return
            time.sleep(mins * 60)
            try:
                import wg_gen, shutil as _sh, tempfile as _tf
                wg_dir = str(config.get("wg_dir", "wg"))
                per = int(config.get("wg_per_machine", 0) or 0) or _per_default
                # สร้างชุดใหม่ในโฟลเดอร์ชั่วคราวก่อน - ได้ไฟล์จริงแล้วค่อยสลับ ; สร้างไม่ได้ = เก็บชุดเดิมไว้ (เคยลบก่อนแล้ว wg/ ว่างทั้งเครื่อง)
                tmp = os.path.join(os.path.dirname(os.path.abspath(wg_dir)), "wg_new")   # ต้องอยู่ข้าง wg/ - wg_gen หา wg_accounts/ จากโฟลเดอร์แม่
                _sh.rmtree(tmp, ignore_errors=True)
                os.makedirs(tmp, exist_ok=True)
                for kf in _glob.glob(os.path.join(wg_dir, "*.txt")) + _glob.glob(os.path.join(wg_dir, "*.json")):
                    _sh.copy2(kf, tmp)
                print(f"[WG-GEN] ครบ {mins:.0f} นาที - สร้าง IP ชุดใหม่ {per} ไฟล์...")
                wg_gen.generate(per, config.get("wg_gen_countries") or None, tmp,
                                _wg_machine_no(),
                                str(config.get("wg_account", "") or "").strip() or None,
                                int(config.get("wg_total_machines", 30) or 30))
                fresh = _glob.glob(os.path.join(tmp, "*.conf"))
                if not fresh:
                    print("[WG-GEN] สร้างชุดใหม่ไม่ได้ - เก็บ IP ชุดเดิมไว้ใช้ต่อ")
                else:
                    old = _glob.glob(os.path.join(wg_dir, "*.conf"))
                    for p in old:
                        try: os.remove(p)
                        except OSError: pass
                    for p in fresh:
                        _sh.copy2(p, wg_dir)
                    for p in _glob.glob(os.path.join(wg_dir, ".claims", "*.lock")) + [os.path.join(wg_dir, ".cooldown.json"), os.path.join(wg_dir, ".blocked.json")]:
                        try: os.remove(p)
                        except OSError: pass
                    print(f"[WG-GEN] เปลี่ยน IP ชุดใหม่แล้ว: เก่า {len(old)} -> ใหม่ {len(fresh)} ไฟล์")
                _sh.rmtree(tmp, ignore_errors=True)
            except Exception as e:
                print(f"[WG-GEN] สร้าง IP ใหม่ตามรอบไม่สำเร็จ: {e}")

    # === ตัวเฝ้า: wg/ ไม่มีไฟล์ IP เลย -> รัน wg_gen สร้างใหม่ทันที (เช็คทุก 30 วิ) ตามบัญชีใน wg_account ===
    def _wg_empty_watch(_per_default):
        import glob as _glob
        while True:
            try:
                wg_dir = str(config.get("wg_dir", "wg"))
                _have = _glob.glob(os.path.join(wg_dir, "*.conf"))
                _bk = os.path.join(os.path.dirname(os.path.abspath(wg_dir)), "wg_accounts", "_backup", "key.conf")
                if _have and not os.path.exists(_bk):
                    # เก็บกุญแจสำรองไว้นอก wg/ ตั้งแต่ตอนยังมีไฟล์ (ไฟล์จาก remote ก็มีกุญแจ) -> หมดเมื่อไหร่สร้างเองได้ ไม่ต้องกด
                    os.makedirs(os.path.dirname(_bk), exist_ok=True)
                    import shutil as _sh
                    _sh.copy2(_have[0], _bk)
                    print(f"[WG-GEN] เก็บกุญแจสำรองไว้แล้ว ({os.path.basename(_have[0])}) - IP หมดเมื่อไหร่บอทสร้างใหม่เอง")
                if not _have:
                    import wg_gen
                    os.makedirs(wg_dir, exist_ok=True)
                    try:
                        os.remove(os.path.join(wg_dir, ".managed"))   # ไฟล์ server หมดแล้ว -> ให้ wg_gen สร้างเองได้
                    except OSError:
                        pass
                    per = int(config.get("wg_per_machine", 0) or 0) or _per_default
                    acc = str(config.get("wg_account", "") or "").strip() or None
                    print(f"[WG-GEN] wg/ ไม่มีไฟล์ IP เลย - รัน wg_gen สร้างใหม่ {per} ไฟล์ (บัญชี {acc or '-'})...")
                    wg_gen.generate(per, config.get("wg_gen_countries") or None, wg_dir,
                                    _wg_machine_no(), acc,
                                    int(config.get("wg_total_machines", 30) or 30))
                    print(f"[WG-GEN] ตอนนี้มี {len(_glob.glob(os.path.join(wg_dir, '*.conf')))} ไฟล์ใน wg/")
            except Exception as e:
                print(f"[WG-GEN] สร้าง IP ใหม่ไม่สำเร็จ: {e}")
            time.sleep(30)

    # use_host_vpn=1: VPN อยู่บน Windows host - ไม่ต้องสร้าง/regen .conf ในโฟลเดอร์ wg/
    _host_vpn = int(config.get("use_host_vpn", 0) or 0)
    if int(config.get("wg_enabled", 1) or 0) and not _host_vpn:
        threading.Thread(target=_wg_empty_watch, args=(len(devices) + int(config.get("wg_gen_spare", 2)),),
                         daemon=True).start()

    if int(config.get("wg_enabled", 1) or 0) and not _host_vpn and float(config.get("wg_regen_every_min", 0) or 0) > 0:
        threading.Thread(target=_wg_regen_loop, args=(len(devices) + int(config.get("wg_gen_spare", 2)),),
                         daemon=True).start()

    # === ตั้งค่าจอ MuMu ให้ตรง config ก่อนเริ่ม (ความละเอียด/FPS/CPU/RAM/root/renderer/App running) ===
    # ค่าไม่ตรง -> ตั้งผ่าน MuMuManager -> รีเฉพาะจอที่เปิดอยู่ -> รอบูต -> รันโปรแกรมใหม่
    try:
        if ensure_screen_resolution(devices):
            if relaunch_self("ตั้งค่าจอใหม่แล้ว"):
                sys.exit(0)
            # ไม่ได้รันใหม่ -> อ่านรายชื่อเครื่องรอบสอง (พอร์ตอาจเปลี่ยนหลังรีจอ)
            redetect = [d for d in get_connected_devices()
                        if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
            if redetect:
                devices = redetect
                print(f"[INFO] Devices after screen fix ({len(devices)}): {', '.join(devices)}")
    except Exception as e:
        print(f"[SCREEN] ตั้งค่าจอไม่สำเร็จ: {e} - ไปต่อตามปกติ")

    # Prepare OCR (โหลดเฉพาะเมื่อเปิด use_ocr=1 ใน configmain.json เพื่อลดเวลาเปิดบอทและไม่ขึ้น error c10.dll)
    use_ocr_cfg = bool(int(config.get("use_ocr", 0) or 0))
    find_ranger = config.get("find_ranger", 0)
    find_gear = config.get("find_gear", 0)
    find_all = config.get("find_all", 1)
    if use_ocr_cfg and (find_gear or find_all):
        print("[INFO] Pre-loading OCR model...")
        try:
            get_ocr_reader()
            print("[OK] OCR model loaded.")
        except Exception as e:
            print(f"[WARN] Failed to load OCR: {e}")
    
    # Setup Queue (Still needed for GUI but threads will use directory scanning)
    files = []
    for _qf in queue_folder_names():
        source_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), _qf)
        if not os.path.exists(source_folder):
            continue
        folder_files = []
        for _root, _dirs, _fs in os.walk(source_folder):
            folder_files += [f for f in _fs if f.lower().endswith(".xml")]
        files += folder_files
        print(f"[FILE] Found {len(folder_files)} files in {source_folder} (รวมโฟลเดอร์ย่อย)")
    if files:
        ui_stats.update(total=len(files))
        print(f"[FILE] คิวรวมทั้งหมด {len(files)} ไฟล์ (backup + input-id)")
    
    # Selection
    if not args.cli and GUI_AVAILABLE:
        print(f"{Fore.GREEN}[START] Launching GUI Mode...{Style.RESET_ALL}")
        try:
            ctk.set_appearance_mode("Dark")
            ctk.set_default_color_theme("blue")
            gui = ModernBotGUI(devices, args)
            GUI_INSTANCE = gui
            gui.mainloop()
            sys.exit(0)
        except Exception as e:
            print(f"{Fore.RED}[ERROR] GUI Failed: {e}{Style.RESET_ALL}")
            args.cli = True

    # CLI Mode - ใช้ Multiprocessing (แยก process เหมือนในรูป Task Manager)
    print(f"\n{Fore.CYAN}Starting bot in CLI Mode (Multiprocessing)...{Style.RESET_ALL}")
    
    import multiprocessing
    # If device is specified, only run that one (useful for multi-window mode)
    targets = [args.device] if args.device else devices
    
    # Convert args to dict for pickling across processes
    args_dict = vars(args)
    
    # ปล่อยพร้อมกัน start_batch ตัว แล้วเติมตัวถัดไปทันทีที่ตัวก่อนหน้าส่งสัญญาณพร้อม
    delay = float(config.get("thread_delay", 5))
    batch = max(1, int(config.get("start_batch", 4)))
    start_timeout = float(config.get("start_timeout", delay * 4))
    print(f"[INFO] Starting {len(targets)} processes (1 per device): ปล่อยพร้อมกัน {batch} ตัว "
          f"แล้วต่อคิวทันทีที่แต่ละตัวพร้อม (เพดาน {start_timeout:.0f}s/ตัว)")
    ready_q = multiprocessing.Queue()
    inflight = 0
    for dev in targets:
        while inflight >= batch:
            try:
                print(f"[INFO] {ready_q.get(timeout=start_timeout)} พร้อมแล้ว")
            except queue.Empty:
                print(f"[WARN] ไม่มีสัญญาณพร้อมใน {start_timeout:.0f}s - ปล่อยตัวถัดไปเลย")
            inflight -= 1
        p = multiprocessing.Process(
            target=run_bot_process, 
            args=(dev, args_dict, ready_q),
            name=f"Bot-{dev}"
        )
        p.daemon = True
        p.start()
        processes.append(p)
        print(f"[INFO] Started process for {dev} (PID: {p.pid})")
        inflight += 1
        # stagger: หน่วงก่อนปล่อยจอถัดไป กัน burst detection ของเกม (30 จอ login พร้อมกัน = flagged)
        _stagger = float(config.get("stagger_login_sec", 0) or 0)
        if _stagger > 0 and dev != targets[-1]:
            print(f"[STAGGER] รอ {_stagger:.1f}s ก่อนปล่อยจอถัดไป")
            time.sleep(_stagger)
        
    try:
        for p in processes:
            p.join()
    except KeyboardInterrupt:
        print("\n[STOP] Keyboard Interrupt. Stopping all processes...")
        for p in processes:
            if p.is_alive():
                p.terminate()
    print("\n[DONE] All tasks completed.")
