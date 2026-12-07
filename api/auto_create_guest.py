#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_create_guest.py — orchestrator สร้าง "Guest ID ใหม่" ผ่านตัวเกมจริง (ADB) แล้วจับ credential
                        ที่ไคลเอนต์ยิงออกมา (udid+LF_AC+guestCookie) เก็บลง creds.json แบบ atomic

reuse โมดูลเดิม (ไม่ทำซ้ำ):
  - capture_newid : ฟังก์ชัน routing/CA/mitm/backup (subprocess ล้วน)  -> redirect 443 + bind CA
  - capture_credential : mitmproxy addon ที่ "เขียน creds.json" จากทราฟฟิก /login จริง
  - lgr_api       : load/save creds (atomic), MIN_COOKIE_LEN, LGRClient
  - account_workflow : verify บัญชีแบบ read-only (ยืนยันด้วย rsn/mid จากเซิร์ฟ)

เส้นแบ่งที่พิสูจน์แล้ว (LGR-API-NOTES §14): การ mint guest ต้องให้ "ตัวเกม" ทำ เพราะ
  auth/v3.8/authentication/GUEST ต้องลายเซ็น native (si=) + ยอมรับ ToS ; signup/guest ต้อง X-Guest-Signature
  และ "guestCookie" (credential ถาวร) ไหลผ่านตอน GET /login เท่านั้น (ไม่ใช่ตอน signup)
  -> orchestrator นี้จึง "ขับเกม + จับ" ไม่ปลอมลายเซ็น/ไม่ reuse session บัญชีอื่น/ไม่ข้าม ToS

ความปลอดภัย (บังคับ):
  - ระบุเครื่องเป้าหมายชัดเจน ; ไม่ pm clear / ไม่ลบบัญชี เว้นแต่ยืนยัน (--yes-clear) และสำรองแล้ว
  - ถ้าบัญชีบนเครื่อง "ยังไม่ถูก backup" (ไม่มีใน creds พร้อม guestCookie) -> หยุด ไม่ทำอะไรทั้งนั้น
  - --dry-run : ตรวจ/วางแผนอย่างเดียว ไม่แตะ mitm/clear/launch
  - --max N : เพดานจำนวนบัญชีต่อรอบ (กันสร้างรัว ๆ โดยอุบัติเหตุ) ; ไม่ retry สร้างไม่รู้จบ
  - ปิดเฉพาะโปรเซส/พอร์ตที่ตัวเองเปิด

ใช้ (ยังไม่สร้างจริงจนกว่าจะยืนยัน):
  python auto_create_guest.py --dry-run                    # ตรวจเครื่อง+แผน (ปลอดภัย)
  python auto_create_guest.py --serial 127.0.0.1:5563 --yes-clear --max 1
  python auto_create_guest.py --serial 127.0.0.1:5563 --yes-clear --max 1 \
      --target-level 3 --tutorial-timeout 900              # สร้าง + เล่น tutorial จนถึง lv.3

ทริกเตอร์ --target-level > 1: หลังจับ credential ได้จะขับ UI ต่อ (tap ปุ่ม skip/start/attack/next)
  + เช็ค player.level จาก /home ทุก 20 วิ. หยุดเมื่อถึง target หรือ tutorial_timeout หมด (ยังเซฟ cred)
  NOTE: Unity UI dump อาจไม่เจอ element — fallback = tap กลางจอ (จับ 'tap to continue')
"""
import argparse
import glob
import logging
import os
import random
import re
import socket
import subprocess
import sys
import time

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import capture_newid as cap                     # subprocess-only helpers (ปลอดภัยที่จะ import)
from lgr_api import load_creds, save_creds, MIN_COOKIE_LEN, CREDS_FILE
import account_workflow as wf

log = logging.getLogger("lgr.autocreate")
PKG = "com.linecorp.LGRGS"

# สถานะผลลัพธ์
CREATED = "CREATED"             # ได้บัญชีใหม่ครบ + เซฟแล้ว
DRY_RUN = "DRY_RUN"             # โหมดวางแผน
NEEDS_CONFIRM = "NEEDS_CONFIRM"  # ต้องยืนยัน --yes-clear (บัญชีบนเครื่องยังไม่ถูก backup)
NEEDS_MANUAL = "NEEDS_MANUAL"   # ต้องกดผ่าน UI/ToS เอง (ขับอัตโนมัติไม่ครบ) — ยังไม่ได้บัญชี
TIMEOUT = "TIMEOUT"             # จับ credential ใหม่ไม่ทันในเวลาที่กำหนด
DEVICE_ERROR = "DEVICE_ERROR"   # เครื่องกำกวม/หลุด/ไม่มีเกม


def mask(secret):
    if not secret:
        return "-"
    s = str(secret)
    return f"{s[:6]}..(len={len(s)})"


# --------------------------------------------------------------------- ADB (inject ได้ -> เทสต์ offline)
class Adb:
    """ครอบ adb เป็น object เดียว เพื่อให้เทสต์ fake ได้ (ไม่แตะ subprocess จริง)"""
    def __init__(self, binary=None):
        self.binary = binary or cap.ADB

    def raw(self, *args, timeout=20):
        return subprocess.run([self.binary, *args], capture_output=True, text=True, timeout=timeout)

    def connect(self, hostport):
        return self.raw("connect", hostport, timeout=5)

    def shell(self, serial, cmd, timeout=20):
        return self.raw("-s", serial, "shell", cmd, timeout=timeout)

    def su(self, serial, cmd, timeout=20):
        return self.shell(serial, "su -c '" + cmd.replace("'", "'\\''") + "'", timeout=timeout)

    def devices(self):
        out = self.raw("devices", timeout=10).stdout or ""
        return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]

    def android_id(self, serial):
        return (self.shell(serial, "settings get secure android_id", timeout=10).stdout or "").strip()


COMMON_PORTS = [7555, 5555, 5557, 5563] + [16384 + 32 * i for i in range(8)]


def list_devices(adb):
    """คืน list ของ serial 'หนึ่งต่อหนึ่งเครื่องจริง' (ยุบ alias ที่ android_id ซ้ำ)"""
    devs = adb.devices()
    if not devs:
        for p in COMMON_PORTS:
            adb.connect(f"127.0.0.1:{p}")
        devs = adb.devices()
    seen, uniq = {}, []
    for d in devs:
        aid = adb.android_id(d)
        key = aid or d                         # ถ้าอ่าน android_id ไม่ได้ อย่ายุบรวมมั่ว
        if key not in seen:
            seen[key] = d
            uniq.append(d)
    return uniq


class AmbiguousDevice(Exception):
    pass


def select_device(adb, serial=None):
    """เลือกเครื่องเป้าหมายให้ชัด: ระบุ serial ตรง ๆ, หรือมีเครื่องเดียว; ไม่งั้น error (ไม่เดา)"""
    devs = list_devices(adb)
    if serial:
        if serial in devs:
            return serial
        # ผู้ใช้อาจระบุ host:port ที่ยังไม่ connect
        adb.connect(serial)
        if serial in adb.devices():
            return serial
        raise AmbiguousDevice(f"ไม่พบเครื่อง {serial} (เห็น: {devs})")
    if len(devs) == 1:
        return devs[0]
    raise AmbiguousDevice(f"เห็น {len(devs)} เครื่อง {devs} -> ระบุ --serial ให้ชัด")


# --------------------------------------------------------------------- preflight
def preflight(adb, serial):
    """ตรวจพร้อมใช้งาน: ออนไลน์ / ติดตั้งเกม / root"""
    online = serial in adb.devices()
    game = bool((adb.shell(serial, f"pm path {PKG}", timeout=10).stdout or "").strip().startswith("package:"))
    root = (adb.su(serial, "id", timeout=10).stdout or "").find("uid=0") >= 0
    return {"online": online, "game_installed": game, "root": root}


def current_udid(adb, serial):
    """อ่าน _DEVICE_UUID_KEY ของบัญชีที่โหลดอยู่ (ไม่ pull ไฟล์). คืน None ถ้าไม่มีบัญชี/อ่านไม่ได้"""
    pref = f"/data/data/{PKG}/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
    for getter in (lambda: adb.su(serial, f"cat {pref}", timeout=10),
                   lambda: adb.shell(serial, f"cat {pref}", timeout=10)):
        m = re.search(r'_DEVICE_UUID_KEY">([^<]+)<', getter().stdout or "")
        if m:
            return m.group(1).strip()
    return None


# --------------------------------------------------------------------- credential validation
def validate_credential(entry):
    """ตรวจว่า credential ครบใช้งานได้จริงตามสคีมา creds.json. คืน (ok, reasons[])"""
    reasons = []
    if not isinstance(entry, dict):
        return False, ["ไม่ใช่ record"]
    if not entry.get("udid"):
        reasons.append("ไม่มี udid")
    if not (entry.get("LF_AC") and len(str(entry["LF_AC"])) >= MIN_COOKIE_LEN):
        reasons.append("LF_AC สั้น/หาย (ยังล็อกอินไม่เสร็จ)")
    if not (entry.get("guestCookie") and len(str(entry["guestCookie"])) >= MIN_COOKIE_LEN):
        reasons.append("ไม่มี guestCookie (เกมยังไม่ยิง /login หลัง signup)")
    return (not reasons), reasons


def is_backed_up(creds, udid):
    """บัญชี udid นี้ถูกเซฟใน creds พร้อม guestCookie แล้วหรือยัง (clear ได้อย่างปลอดภัย)"""
    if not udid:
        return False
    for v in creds.values():
        if isinstance(v, dict) and v.get("udid") == udid:
            ok, _ = validate_credential(v)
            if ok:
                return True
    return False


def account_udids(creds):
    return {v["udid"] for v in creds.values() if isinstance(v, dict) and v.get("udid")}


def find_new_accounts(before_udids, creds):
    """คืน list (key, entry) ของบัญชีที่ udid 'ใหม่' (ไม่อยู่ใน before) และ credential ครบ"""
    out = []
    for k, v in creds.items():
        if isinstance(v, dict) and v.get("udid") and v["udid"] not in before_udids:
            ok, _ = validate_credential(v)
            if ok:
                out.append((k, v))
    return out


def wait_for_new_credential(creds_file, before_udids, timeout=240, interval=3.0,
                            clock=time.time, sleep=time.sleep, loader=load_creds):
    """poll creds.json จนเจอบัญชีใหม่ครบ (capture_credential เป็นคนเขียนไฟล์). คืน (key, entry) หรือ None
    clock/sleep/loader inject ได้สำหรับเทสต์"""
    deadline = clock() + timeout
    while clock() < deadline:
        # อ่านอย่างเดียว: addon เขียนลง creds_file ตรง ๆ (ไม่ผ่าน part) -> ไม่ต้อง merge
        # (เดิม auto_merge=True จะไปรวม+ลบ creds.part*.json ของ capture_auto ที่อาจกำลังรันอยู่)
        found = find_new_accounts(before_udids, loader(creds_file))
        if found:
            return found[0]
        sleep(interval)
    return None


# --------------------------------------------------------------------- UI driver (หา ปุ่มจาก text, ไม่ hardcode พิกัด)
_BOUNDS = re.compile(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"')


def find_button(ui_xml, want_texts):
    """หา node แรกที่ text/resource-id/content-desc ตรงกับคำใด ๆ ใน want_texts (case-insensitive)
    คืน (cx, cy) จุดกึ่งกลาง หรือ None. รับ uiautomator dump XML"""
    if not ui_xml:
        return None
    wants = [w.lower() for w in want_texts]
    for node in re.findall(r'<node\b[^>]*/?>', ui_xml):
        hay = node.lower()
        if any(w in hay for w in wants):
            m = _BOUNDS.search(node)
            if m:
                x1, y1, x2, y2 = map(int, m.groups())
                return (x1 + x2) // 2, (y1 + y2) // 2
    return None


def dump_ui(adb, serial):
    """uiautomator dump -> ดึง XML (ใช้หา ปุ่ม Guest/Agree/Confirm โดยไม่พึ่งพิกัดตายตัว)"""
    adb.shell(serial, "uiautomator dump /sdcard/lgr_ui.xml", timeout=15)
    return (adb.shell(serial, "cat /sdcard/lgr_ui.xml", timeout=10).stdout or "")


# --------------------------------------------------------------------- WireGuard (inject IP ก่อนเริ่มเกม)
WG_EXE = os.path.join(HERE, "tools", "wireproxy.exe")
WG_CONF_OUT = os.path.join(HERE, "tools", "wireproxy.conf")
WG_SOCKS_PORT = 1080
WG_HTTP_PORT = 1081
WG_PROBE_URL = "https://rangers-api.line-apps.com/v12.4/__probe"     # 404 = OK, 403 = IP โดนบล็อก


def _port_open(port, host="127.0.0.1"):
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _find_wg_confs(wg_dir):
    """หาไฟล์ .conf ของ WG ทั้งหมด (recursive) ใน wg_dir; ไม่รวม wireproxy.conf ที่เราสร้างเอง"""
    confs = []
    for p in glob.glob(os.path.join(wg_dir, "**", "*.conf"), recursive=True):
        base = os.path.basename(p).lower()
        if base == "wireproxy.conf":
            continue
        confs.append(p)
    return confs


def _wg_build_conf(wg_conf_src):
    """รวม WG peer จากไฟล์ wg conf + ต่อ Socks5/HTTP/TCPTunnel ท้ายไฟล์ -> เขียน wireproxy.conf"""
    body = open(wg_conf_src, encoding="utf-8-sig").read()
    body += (
        f"\n[Socks5]\nBindAddress = 127.0.0.1:{WG_SOCKS_PORT}\n"
        f"\n[http]\nBindAddress = 127.0.0.1:{WG_HTTP_PORT}\n"
        f"\n[TCPClientTunnel]\nBindAddress = 127.0.0.1:9443\nTarget = rangers-api.line-apps.com:443\n"
    )
    os.makedirs(os.path.dirname(WG_CONF_OUT), exist_ok=True)
    with open(WG_CONF_OUT, "w", encoding="utf-8") as f:
        f.write(body)


def _wg_endpoint(wg_conf_src):
    try:
        for ln in open(wg_conf_src, encoding="utf-8-sig"):
            if ln.strip().lower().startswith("endpoint"):
                return ln.split("=", 1)[1].strip().rsplit(":", 1)[0]
    except Exception:
        pass
    return "?"


def _wg_probe_ip():
    """ยิง https://api.ipify.org ผ่าน SOCKS5 -> คืน IP หรือ None"""
    try:
        import requests
        px = f"socks5h://127.0.0.1:{WG_SOCKS_PORT}"
        return requests.get("https://api.ipify.org", timeout=10,
                            proxies={"http": px, "https": px}).text.strip()
    except Exception:
        return None


def _wg_probe_game():
    """ยิง game API ผ่าน SOCKS5 -> 404=OK (IP ไม่โดนบล็อก), 403=โดนบล็อก, 0=ต่อไม่ติด"""
    try:
        import requests
        px = f"socks5h://127.0.0.1:{WG_SOCKS_PORT}"
        return requests.get(WG_PROBE_URL, timeout=12,
                            proxies={"http": px, "https": px}).status_code
    except Exception:
        return 0


def _kill_stale_wireproxy():
    """kill wireproxy.exe ที่อาจค้างจากรอบก่อน (ที่ --force-cleanup ไม่ได้ยิง)"""
    try:
        subprocess.run(["taskkill", "/F", "/IM", "wireproxy.exe"],
                       capture_output=True, text=True, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(1.0)
    except Exception:
        pass


def wg_start(wg_dir, specific_conf=None):
    """เลือก WG conf -> launch wireproxy -> probe. คืน (proc, conf_name, ip) หรือ (None, "", "")"""
    if not os.path.exists(WG_EXE):
        log.error("[wg] ไม่พบ %s — ติดตั้ง wireproxy.exe ก่อน", WG_EXE)
        return None, "", ""
    if _port_open(WG_SOCKS_PORT):
        log.warning("[wg] พอร์ต %d ใช้อยู่ — ลอง kill wireproxy.exe ค้าง", WG_SOCKS_PORT)
        _kill_stale_wireproxy()
    if _port_open(WG_SOCKS_PORT):
        log.error("[wg] พอร์ต %d ยังถูกใช้อยู่ — ปิด wg-proxy.bat/web_app ตัวอื่นก่อน", WG_SOCKS_PORT)
        return None, "", ""
    confs = [specific_conf] if specific_conf else _find_wg_confs(wg_dir)
    if not confs:
        log.error("[wg] ไม่พบไฟล์ .conf ใน %s", wg_dir)
        return None, "", ""
    random.shuffle(confs)
    for conf in confs[:8]:                          # ลองไม่เกิน 8 ตัว
        if not os.path.exists(conf):
            continue
        try:
            _wg_build_conf(conf)
        except Exception as e:
            log.warning("[wg] อ่าน %s ไม่ได้: %s", os.path.basename(conf), e)
            continue
        proc = subprocess.Popen(
            [WG_EXE, "-s", "-c", WG_CONF_OUT],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # รอ SOCKS ขึ้น
        for _ in range(30):
            if _port_open(WG_SOCKS_PORT):
                break
            time.sleep(0.2)
        time.sleep(2)                               # รอ WG handshake
        code = _wg_probe_game()
        ip = _wg_probe_ip() or "?"
        ep = _wg_endpoint(conf)
        log.info("[wg] %s (endpoint %s) -> game=%s, IP=%s",
                 os.path.basename(conf), ep, code, ip)
        if code == 404:                             # IP ไม่โดนบล็อก = ใช้ได้
            return proc, conf, ip
        # ไม่ผ่าน -> kill + ลองตัวต่อไป
        try:
            proc.terminate(); proc.wait(5)
        except Exception:
            try: proc.kill()
            except Exception: pass
    log.error("[wg] ลองหมดแล้ว ไม่เจอ WG ที่ IP ไม่โดนบล็อก")
    return None, "", ""


def wg_stop(proc):
    if not proc:
        return
    try:
        if proc.poll() is None:
            proc.terminate(); proc.wait(5)
    except Exception:
        try: proc.kill()
        except Exception: pass


# --------------------------------------------------------------------- config + orchestrator
class Config:
    def __init__(self, serial=None, dry_run=False, allow_clear=False, max_accounts=1,
                 timeout=300, do_verify=True, creds_file=None,
                 target_level=1, tutorial_timeout=600,
                 use_wg=False, wg_dir=None, wg_conf=None, force_cleanup=False,
                 capture_only=False):
        self.serial = serial
        self.dry_run = dry_run
        self.allow_clear = allow_clear           # --yes-clear (ยืนยันลบบัญชีบนเครื่องเพื่อ mint ใหม่)
        self.max_accounts = max(1, int(max_accounts))
        self.timeout = int(timeout)
        self.do_verify = do_verify
        self.creds_file = creds_file or os.environ.get("LGR_CREDS_FILE") or CREDS_FILE
        self.target_level = int(target_level)             # เล่น tutorial จนถึง level นี้ (1 = ปิดฟีเจอร์)
        self.tutorial_timeout = int(tutorial_timeout)     # เพดานเวลา drive_to_level
        self.use_wg = bool(use_wg)                        # --wg : เปิด wireproxy ก่อนเริ่ม
        self.wg_dir = wg_dir or os.path.join(os.path.dirname(HERE), "wg")
        self.wg_conf = wg_conf                            # ระบุ .conf ตรงๆ หรือให้สุ่มเลือก
        self.force_cleanup = bool(force_cleanup)          # --force-cleanup : เคลียร์ adb reverse ค้างก่อนเริ่ม
        self.capture_only = bool(capture_only)            # --capture-only : แค่จับ cred บัญชีที่มีอยู่ ไม่ pm clear


class Orchestrator:
    """คุมลำดับงานทั้งหมด. adb inject ได้ -> dry-run/needs-confirm เทสต์ได้โดยไม่แตะ subprocess จริง"""
    def __init__(self, adb, cfg, creds_loader=load_creds):
        self.adb = adb
        self.cfg = cfg
        self._load = creds_loader

    def _plan(self, serial, pf, cur_udid, backed):
        return {
            "serial": serial, "preflight": pf,
            "current_account_loaded": bool(cur_udid),
            "current_backed_up": backed,
            "will_clear": bool(cur_udid) and not backed,   # ต้อง clear เพื่อ mint ใหม่ (ถ้ามีบัญชีค้าง)
        }

    def run(self):
        res = {"status": DEVICE_ERROR, "created": [], "plan": None, "errors": []}
        try:
            serial = select_device(self.adb, self.cfg.serial)
        except AmbiguousDevice as e:
            res["errors"].append(str(e))
            log.error("%s", e)
            return res
        res["serial"] = serial

        pf = preflight(self.adb, serial)
        log.info("[%s] preflight online=%s game=%s root=%s",
                 serial, pf["online"], pf["game_installed"], pf["root"])
        if not pf["online"] or not pf["game_installed"]:
            res["errors"].append("เครื่องไม่ออนไลน์ หรือไม่ได้ติดตั้งเกม")
            return res

        creds = self._load(self.cfg.creds_file)
        before = account_udids(creds)
        cur = current_udid(self.adb, serial)
        backed = is_backed_up(creds, cur)
        plan = self._plan(serial, pf, cur, backed)
        res["plan"] = plan
        log.info("[%s] บัญชีบนเครื่อง=%s backed_up=%s | creds มี %d บัญชี",
                 serial, mask(cur) if cur else "ไม่มี", backed, len(creds))

        # ---- โหมด capture-only: ข้าม pm clear ทั้งหมด แค่จับ cred บัญชีที่มีอยู่ ----
        if self.cfg.capture_only:
            plan["will_clear"] = False
            log.info("[%s] capture-only: ไม่ pm clear, แค่จับ cred บัญชี %s",
                     serial, mask(cur) if cur else "ปัจจุบัน")

        # ---- gate ความปลอดภัย: มีบัญชีค้างและยังไม่ backup -> ต้องยืนยันก่อนจะ clear ----
        if plan["will_clear"] and not self.cfg.allow_clear:
            res["status"] = NEEDS_CONFIRM
            res["errors"].append(
                f"บัญชีบนเครื่อง (udid {mask(cur)}) ยังไม่อยู่ใน creds.json พร้อม guestCookie — "
                "การ mint guest ใหม่ต้อง pm clear ซึ่งจะลบบัญชีนี้ถาวร. "
                "สำรองก่อน (เปิดเกมให้ยิง /login ผ่าน capture_credential) แล้วสั่งซ้ำด้วย --yes-clear")
            log.warning("[%s] หยุด: ต้องยืนยัน --yes-clear (บัญชียังไม่ถูก backup)", serial)
            return res

        if self.cfg.dry_run:
            res["status"] = DRY_RUN
            log.info("[%s] DRY-RUN: ไม่แตะ mitm/clear/launch. แผน=%s", serial, plan)
            return res

        # ---- โหมดจริง: start capture -> (clear) -> launch -> drive UI -> poll creds ----
        # หมายเหตุ: ส่วนนี้แตะ subprocess/อีมูเลเตอร์จริง จึงไม่ถูกเรียกในยูนิตเทสต์
        return self._run_live(serial, before, cur, backed, res)

    def _run_live(self, serial, before, cur, backed, res):
        wgp = mitm = None
        stamp = time.strftime("%Y%m%d_%H%M%S")
        env = dict(os.environ, LGR_CREDS_FILE=self.cfg.creds_file,
                   LGR_NEWID_LOG=os.path.join(cap.LOG_DIR, f"autocreate_{stamp}.jsonl"))
        try:
            os.makedirs(cap.LOG_DIR, exist_ok=True)

            # ---- WireGuard: เปิดก่อน mitm เพื่อเลี่ยง IP โดนบล็อก (401 ที่ /auth/GUEST) ----
            if self.cfg.use_wg:
                log.info("[wg] กำลังเปิด wireproxy (dir=%s)", self.cfg.wg_dir)
                wgp, conf, ip = wg_start(self.cfg.wg_dir, self.cfg.wg_conf)
                if wgp is None:
                    res["status"] = DEVICE_ERROR
                    res["errors"].append("เปิด WG ไม่สำเร็จ — เช็ค wg dir + wireproxy.exe + พอร์ต 1080")
                    return res
                res["wg"] = {"conf": os.path.basename(conf), "ip": ip}
                log.info("[wg] ✓ ใช้งานได้ — WG IP = %s (conf: %s)", ip, os.path.basename(conf))
                # ให้ mitmproxy ส่ง outbound ผ่าน SOCKS5/HTTP ของ wireproxy
                env["HTTPS_PROXY"] = f"http://127.0.0.1:{WG_HTTP_PORT}"
                env["HTTP_PROXY"]  = f"http://127.0.0.1:{WG_HTTP_PORT}"
                env["ALL_PROXY"]   = f"socks5h://127.0.0.1:{WG_SOCKS_PORT}"
                env["NO_PROXY"]    = "127.0.0.1,localhost"

            # ---- เคลียร์ routing/CA ค้างจากรอบก่อน ----
            if self.cfg.force_cleanup:
                log.info("[cleanup] ถอด adb reverse + iptables + lgr_cacerts บน %s", serial)
                self.adb.raw("-s", serial, "reverse", "--remove-all", timeout=10)
                # ลบกฎ DNAT/REDIRECT ค้างใน iptables (รันซ้ำจนกฎหมด; -D ไม่มีกฎ = exit != 0)
                rules = [
                    f"OUTPUT -p tcp ! -d 127.0.0.1 --dport 443 -j DNAT --to-destination 127.0.0.1:{cap.PORT}",
                    f"OUTPUT -p tcp -d 127.0.0.1 --dport 443 -j REDIRECT --to-ports {cap.PORT}",
                ]
                for rule in rules:
                    for _ in range(5):
                        r = self.adb.su(serial, "iptables -t nat -D " + rule, timeout=10)
                        if r.returncode != 0:
                            break
                        log.info("[cleanup] ลบ iptables rule ค้าง: %s", rule)
                # umount cacerts (ถ้า bind อยู่) + ลบ lgr_cacerts dir
                self.adb.su(serial, f"umount {cap.CACERTS}", timeout=10)
                self.adb.su(serial, f"rm -rf {cap.CA_DIR} {cap.CA_DIR}.*", timeout=10)

            # start mitmdump ด้วย addon 2 ตัว: capture_newid (dump) + capture_credential (เขียน creds)
            mitm = subprocess.Popen(
                [cap.find_mitmdump(), "--mode", "reverse:https://rangers-api.line-apps.com",
                 "--listen-port", str(cap.PORT), "--set", "connection_strategy=lazy",
                 "--set", "keep_host_header=true", "--ssl-insecure",
                 "-s", os.path.join(HERE, "capture_newid.py"),
                 "-s", os.path.join(HERE, "capture_credential.py"), "-q"],
                env=env)
            time.sleep(4)
            if not cap.setup(serial):              # เจอ routing ค้าง/ตั้งไม่ครบ -> หยุด (finally ถอนเฉพาะที่ตั้ง)
                res["status"] = DEVICE_ERROR
                res["errors"].append("ตั้ง routing ไม่ครบ หรือมี routing ของสคริปต์อื่นค้างอยู่ — ดู log [routing]")
                return res
            cap.install_ca(serial)

            if self.cfg.allow_clear and cur and not backed and not self.cfg.capture_only:
                log.warning("[%s] pm clear (ยืนยันแล้ว) -> สำรอง prefs ไป logs/prefs_backup_%s", serial, stamp)
                if not cap.backup_and_clear(serial, stamp, confirm=True):
                    res["status"] = DEVICE_ERROR
                    res["errors"].append("สำรอง prefs ไม่สำเร็จ -> ไม่ได้ pm clear")
                    return res

            self.adb.shell(serial, f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1", timeout=20)
            log.info("[%s] เปิดเกมแล้ว — ขับ UI หา Guest/Agree + รอจับ credential (timeout %ds)",
                     serial, self.cfg.timeout)

            # ขับ UI ตลอดช่วง poll (background thread) — Guest/ToS popup อาจโผล่ช้าหลายวิ
            import threading
            stop_drive = threading.Event()

            def _drive_bg():
                while not stop_drive.is_set():
                    try:
                        self._drive_ui(serial, rounds=1)
                    except Exception as e:
                        log.debug("drive_ui err %s", e)
                    stop_drive.wait(1.5)

            drv = threading.Thread(target=_drive_bg, daemon=True)
            drv.start()
            try:
                found = wait_for_new_credential(self.cfg.creds_file, before, timeout=self.cfg.timeout,
                                                loader=self._load)
            finally:
                stop_drive.set()
                drv.join(timeout=5)
            if not found:
                res["status"] = NEEDS_MANUAL
                res["errors"].append("ยังไม่เจอบัญชีใหม่ครบ (udid+LF_AC+guestCookie) ในเวลาที่กำหนด — "
                                     "อาจต้องกด Guest/ToS/tutorial เอง หรือเปิด-ปิดเกมให้ยิง /login")
                log.warning("[%s] %s", serial, res["errors"][-1])
                return res

            key, entry = found
            ok, reasons = validate_credential(entry)
            rec = {"key": mask(key), "udid": mask(entry.get("udid")),
                   "LF_AC": mask(entry.get("LF_AC")), "guestCookie": mask(entry.get("guestCookie")),
                   "valid": ok}
            if self.cfg.do_verify and ok:
                rec["verified"] = self._verify(key, entry)
            # เล่น tutorial ให้ถึง target_level (ถ้าตั้งไว้ > 1)
            if ok and self.cfg.target_level > 1:
                lv, reached = self._drive_to_level(serial, key, entry)
                rec["final_level"] = lv
                rec["reached_target"] = reached
                if not reached:
                    res["errors"].append(f"tutorial ไปได้ถึง lv.{lv} (target {self.cfg.target_level}) — ลองเพิ่ม --tutorial-timeout หรือกดเองต่อ")
            res["created"].append(rec)
            res["status"] = CREATED if ok else NEEDS_MANUAL
            log.info("[%s] บัญชีใหม่ key=%s valid=%s verified=%s",
                     serial, mask(key), ok, rec.get("verified"))
            return res
        except Exception as e:
            res["status"] = DEVICE_ERROR
            res["errors"].append(f"{type(e).__name__}: {e}")
            log.exception("[%s] ล้มเหลวระหว่างรันจริง", serial)
            return res
        finally:
            try:
                left = cap.teardown(serial)
                if left:
                    res["errors"].append(f"routing ยังค้าง ต้องถอนเอง: {left}")
            except Exception as e:
                res["errors"].append(f"teardown error: {type(e).__name__}: {e}")
            if mitm:
                try:
                    mitm.terminate()
                except Exception:
                    pass
            if wgp:
                wg_stop(wgp)

    _MISS_STREAK = 0           # นับว่าหา keyword ไม่เจอกี่รอบติด — ตัดสินใจ fallback

    def _drive_ui(self, serial, rounds=6):
        """กดปุ่มตามลำดับ onboarding โดยหาจาก text (Guest/Log in/Agree/Confirm/OK/notice/update)
        Unity UI มักไม่คาย text -> fallback tap พิกัดที่เป็นไปได้ (center-bottom)"""
        wants = [
            ["guest", "เกมรับเชิญ", "게스트"],
            ["log in", "login", "ล็อกอิน", "로그인", "ยืนยัน", "ตกลง"],
            ["agree", "ยอมรับ", "accept", "동의"],
            ["confirm", "ok", "ถัดไป", "next", "ต่อไป", "다음", "확인"],
            ["close", "ปิด", "닫기"],
            ["update", "อัปเดต", "download", "ดาวน์โหลด", "업데이트"],
            ["notice", "แจ้งเตือน", "공지"],
        ]
        w, h = self._screen_size(serial)
        for _ in range(rounds):
            xml = dump_ui(self.adb, serial)
            tapped = False
            for group in wants:
                pt = find_button(xml, group)
                if pt:
                    self.adb.shell(serial, f"input tap {pt[0]} {pt[1]}", timeout=10)
                    log.debug("[%s] UI tap %s @ %s", serial, group[0], pt)
                    tapped = True
                    time.sleep(2.0)
                    break
            if tapped:
                self._MISS_STREAK = 0
            else:
                self._MISS_STREAK += 1
                # หา keyword ไม่เจอหลายรอบ -> Unity UI; ลอง tap พิกัดที่น่าจะเป็นปุ่ม (รอบ: center-bottom, popup-OK)
                if self._MISS_STREAK >= 3:
                    # สลับระหว่าง "ตรงกลางค่อนล่าง" (guest/start button)
                    #                "ขวาล่าง" (OK/next popup)
                    #                "กลาง" (tap to continue)
                    targets = [(w // 2, int(h * 0.85)), (int(w * 0.75), int(h * 0.75)), (w // 2, h // 2)]
                    x, y = targets[self._MISS_STREAK % len(targets)]
                    self.adb.shell(serial, f"input tap {x} {y}", timeout=10)
                    log.debug("[%s] UI blind-tap @ (%d,%d)", serial, x, y)
                    time.sleep(1.2)
                else:
                    time.sleep(1.5)

    # ปุ่มที่โผล่ระหว่าง tutorial: start/attack/skip/continue + ภาษาไทย/เกาหลี
    _TUTORIAL_WANTS = [
        ["skip", "ข้าม", "건너뛰기"],                    # ข้าม cutscene ก่อนเสมอ
        ["start", "เริ่ม", "시작"],                       # เริ่มด่าน
        ["battle", "สู้", "โจมตี", "attack", "fight", "전투"],
        ["ok", "ตกลง", "confirm", "ยืนยัน", "확인"],
        ["next", "ถัดไป", "continue", "ต่อ", "다음"],
        ["close", "ปิด", "닫기"],
        ["receive", "รับ", "claim", "받기"],              # รับรางวัลปลายด่าน
        ["yes", "ใช่", "예"],
    ]

    def _screen_size(self, serial):
        """อ่าน resolution ปัจจุบัน -> (w, h) ; default 1280x720"""
        try:
            out = (self.adb.shell(serial, "wm size", timeout=10).stdout or "")
            m = re.search(r"(\d+)x(\d+)", out)
            if m:
                return int(m.group(1)), int(m.group(2))
        except Exception:
            pass
        return 1280, 720

    def _read_level(self, key, entry):
        """อ่าน player.level จาก /home (รีเฟรช LF_AC หลังสุด) ; คืน int หรือ 0"""
        try:
            # account_workflow.process_account โหมด verify_only คืน {'level': N}
            cfg = wf.Config(creds_file=self.cfg.creds_file, verify_only=True, dry_run=True, retry=1)
            r = wf.process_account(key, entry, cfg)
            return int(r.get("level") or 0)
        except Exception as e:
            log.debug("read_level error %s", e)
            return 0

    def _drive_to_level(self, serial, key, entry):
        """เล่น tutorial โดยกดปุ่มที่เจอ + tap กลางจอ (รับ 'tap to continue')
        คืน (level_สุดท้าย, reached_target)"""
        target = self.cfg.target_level
        deadline = time.time() + self.cfg.tutorial_timeout
        w, h = self._screen_size(serial)
        cx, cy = w // 2, int(h * 0.55)             # กลางค่อนล่าง (กัน notch บน)
        log.info("[%s] tutorial drive -> target lv.%d (timeout %ds, screen %dx%d)",
                 serial, target, self.cfg.tutorial_timeout, w, h)
        poll_every = 20                            # วินาที ระหว่างเช็ค level ผ่าน /home
        next_poll = time.time() + poll_every
        lv = self._read_level(key, entry)
        log.info("[%s] level ก่อนเริ่ม tutorial = %d", serial, lv)
        if lv >= target:
            return lv, True

        taps_since_dump = 0
        while time.time() < deadline:
            # ลอง dump UI + หา keyword ก่อน
            xml = dump_ui(self.adb, serial)
            tapped = False
            for group in self._TUTORIAL_WANTS:
                pt = find_button(xml, group)
                if pt:
                    self.adb.shell(serial, f"input tap {pt[0]} {pt[1]}", timeout=10)
                    log.debug("[%s] tap %s @ %s", serial, group[0], pt)
                    tapped = True
                    taps_since_dump = 0
                    time.sleep(1.8)
                    break

            # ไม่เจอปุ่ม -> tap กลางจอ (รับหน้าจอ 'tap anywhere / cutscene')
            if not tapped:
                self.adb.shell(serial, f"input tap {cx} {cy}", timeout=10)
                taps_since_dump += 1
                time.sleep(1.2)

            # เช็ค level เป็นระยะ (ไม่บ่อยเกิน — กัน rate limit)
            if time.time() >= next_poll:
                lv = self._read_level(key, entry)
                log.info("[%s] level ปัจจุบัน = %d/%d", serial, lv, target)
                if lv >= target:
                    return lv, True
                next_poll = time.time() + poll_every

            # กันค้าง: ถ้า tap กลางจอรัวเกินไป ลอง back ปิด popup
            if taps_since_dump >= 10:
                self.adb.shell(serial, "input keyevent 4", timeout=10)      # KEYCODE_BACK
                taps_since_dump = 0
                time.sleep(1.5)

        lv = self._read_level(key, entry)
        return lv, lv >= target

    def _verify(self, key, entry):
        """ยืนยันบัญชีใหม่แบบ read-only (GET /home) ด้วย account_workflow — คืน bool"""
        try:
            cfg = wf.Config(creds_file=self.cfg.creds_file, verify_only=True, dry_run=True, retry=1)
            r = wf.process_account(key, entry, cfg)
            return bool(r.get("verified"))
        except Exception as e:
            log.debug("verify error %s", e)
            return False


def build_report(res):
    """สรุปผลแบบปกปิดค่า (ไม่โชว์ token/cookie เต็ม)"""
    lines = [f"status = {res['status']}", f"device = {res.get('serial', '-')}"]
    if res.get("wg"):
        lines.append(f"wg     = conf:{res['wg'].get('conf')} ip:{res['wg'].get('ip')}")
    if res.get("plan"):
        p = res["plan"]
        lines.append(f"plan   = online:{p['preflight']['online']} game:{p['preflight']['game_installed']} "
                     f"root:{p['preflight']['root']} will_clear:{p['will_clear']}")
    for c in res.get("created", []):
        line = (f"new    = key:{c['key']} udid:{c['udid']} LF_AC:{c['LF_AC']} "
                f"guestCookie:{c['guestCookie']} valid:{c['valid']} verified:{c.get('verified')}")
        if "final_level" in c:
            line += f" level:{c['final_level']} reached:{c.get('reached_target')}"
        lines.append(line)
    for e in res.get("errors", []):
        lines.append(f"note   = {e}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="สร้าง Guest ใหม่ผ่านเกมจริง + จับ credential (ปลอดภัย)")
    ap.add_argument("--serial", help="เครื่องเป้าหมาย เช่น 127.0.0.1:5563 (ไม่ใส่=ต้องมีเครื่องเดียว)")
    ap.add_argument("--dry-run", action="store_true", help="ตรวจ+วางแผนอย่างเดียว ไม่แตะอีมูฯ")
    ap.add_argument("--yes-clear", action="store_true",
                    help="ยืนยันให้ pm clear บัญชีบนเครื่องเพื่อ mint guest ใหม่ (ลบถาวร!)")
    ap.add_argument("--max", type=int, default=1, help="เพดานจำนวนบัญชีต่อรอบ (ดีฟอลต์ 1)")
    ap.add_argument("--timeout", type=int, default=300, help="วินาทีที่รอจับ credential ใหม่")
    ap.add_argument("--no-verify", action="store_true", help="ไม่ verify บัญชีใหม่ผ่าน API")
    ap.add_argument("--target-level", type=int, default=1,
                    help="เล่น tutorial ให้ถึง level นี้ (1 = ปิด, 3 = เล่นถึง lv.3)")
    ap.add_argument("--tutorial-timeout", type=int, default=600,
                    help="วินาทีที่ให้ขับ tutorial (ดีฟอลต์ 600 = 10 นาที)")
    ap.add_argument("--wg", action="store_true",
                    help="เปิด WireGuard (wireproxy) ก่อนเริ่ม — เลี่ยง IP โดนบล็อก/geo-restrict")
    ap.add_argument("--wg-dir", default=None,
                    help="โฟลเดอร์ที่มีไฟล์ .conf ของ WG (ดีฟอลต์ ../wg ใต้ api/ ; หา recursive)")
    ap.add_argument("--wg-conf", default=None,
                    help="path เต็มของไฟล์ .conf ตรง ๆ (ข้าม auto-pick)")
    ap.add_argument("--force-cleanup", action="store_true",
                    help="ถอด adb reverse ทั้งหมดบนเครื่องก่อนเริ่ม (ล้างของค้างจากรอบก่อน)")
    ap.add_argument("--capture-only", action="store_true",
                    help="แค่จับ cred บัญชีที่มีอยู่แล้วบนเครื่อง ไม่ pm clear ไม่ลบข้อมูลเกม")
    ap.add_argument("--log-level", default="INFO")
    a = ap.parse_args(argv)

    wf.setup_logging(a.log_level)
    cfg = Config(serial=a.serial, dry_run=a.dry_run, allow_clear=a.yes_clear,
                 max_accounts=a.max, timeout=a.timeout, do_verify=not a.no_verify,
                 target_level=a.target_level, tutorial_timeout=a.tutorial_timeout,
                 use_wg=a.wg, wg_dir=a.wg_dir, wg_conf=a.wg_conf,
                 force_cleanup=a.force_cleanup, capture_only=a.capture_only)
    res = Orchestrator(Adb(), cfg).run()
    print(build_report(res))
    return 0 if res["status"] in (CREATED, DRY_RUN) else 2


if __name__ == "__main__":
    sys.exit(main())
