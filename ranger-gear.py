import cv2
import numpy as np
import subprocess
import os
# ทำงานในโฟลเดอร์ของไฟล์นี้เสมอ - เปิดจากโฟลเดอร์อื่น (เช่น VS Code ที่โฟลเดอร์แม่) แล้วหา img/... ไม่เจอ
try:
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
except Exception:
    pass
import struct
import hashlib
import gc
import time
from time import sleep
import sys
# บังคับ stdout/stderr เป็น UTF-8 บน Windows - แก้ 'charmap' codec can't encode เวลา print ภาษาไทย
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
import shutil
import glob
import tempfile
import json
import re
import random
import threading
import base64
import contextlib
import traceback
import queue
import concurrent.futures

# เลขเวอร์ชัน - ขึ้นทุกครั้งที่ commit ranger-gear.py
BOT_VERSION = "3.5.27"
import argparse
import colorama
from colorama import Fore, Style
import ssl
from datetime import datetime
import tkinter as tk
from tkinter import messagebox
from PIL import Image, ImageTk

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

def _disable_console_quick_edit():
    """ปิด Windows Console QuickEdit Mode กันเผลอคลิกหน้าต่างดำแล้วบอทค้างทั้งแผง"""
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


# =========================================================
# Statistics and GUI Tracking
# =========================================================
# ----- Simplified UI Stats Class -----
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
        # hero found list with counts
        self.hero_found_list = {}  # {hero_combo: count} e.g. {'Yor': 1, 'Yor+Anya': 2}
        # --- Disk sync throttling (กัน UI ค้างตอนรันหลายเครื่องพร้อมกัน) ---
        self._last_save = 0.0
        self._save_interval = 2.0   # เขียน shared_stats.json อย่างมากทุก 2 วิ
        self._last_load = 0.0
        self._load_interval = 1.0   # อ่าน shared_stats.json อย่างมากทุก 1 วิ
        self._dirty = False

    def _get_shared_file(self):
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "shared_stats.json")

    def save_shared(self, force=False):
        """Save stats to shared file (debounced + disk I/O นอก lock กัน UI ค้าง)"""
        now = time.time()
        # snapshot ข้อมูลใต้ lock อย่างเร็ว แล้วค่อยเขียนดิสก์ข้างนอก
        with self.lock:
            if not force and (now - self._last_save) < self._save_interval:
                self._dirty = True   # ยังไม่ถึงเวลาเขียน ค่อยเขียนรอบถัดไป
                return
            self._last_save = now
            self._dirty = False
            data = {
                "success_count": self.success_count,
                "fail_count": self.fail_count,
                "hero_found_list": dict(self.hero_found_list),
                "device_statuses": dict(self.device_statuses),
                "last_update": now
            }
        # ---- disk I/O อยู่นอก lock: ไม่บล็อก worker อื่น/GUI ----
        try:
            path = self._get_shared_file()
            tmp_path = f"{path}.{os.getpid()}.tmp"  # tmp แยกต่อ process กันชนกัน
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            for _ in range(5):
                try:
                    os.replace(tmp_path, path)
                    break
                except OSError:
                    time.sleep(0.05)
            else:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
        except Exception as e:
            print(f"[DEBUG] save_shared error: {e}")

    def load_shared(self, force=False):
        """Load stats from shared file (throttled + parse นอก lock กัน UI ค้าง)"""
        now = time.time()
        with self.lock:
            if not force and (now - self._last_load) < self._load_interval:
                return
            self._last_load = now

        shared_file = self._get_shared_file()
        if not os.path.exists(shared_file):
            return

        data = None
        for _ in range(3):  # อ่านดิสก์นอก lock
            try:
                with open(shared_file, "r", encoding="utf-8") as f:
                    content = f.read()
                if not content:
                    time.sleep(0.02); continue
                data = json.loads(content)
                break
            except Exception:
                time.sleep(0.02)
        if data is None:
            return

        with self.lock:  # merge ใต้ lock (เร็ว ไม่มี disk I/O)
            self.success_count = max(self.success_count, data.get("success_count", 0))
            self.fail_count = max(self.fail_count, data.get("fail_count", 0))
            for h, count in data.get("hero_found_list", {}).items():
                self.hero_found_list[h] = max(self.hero_found_list.get(h, 0), count)
            self.device_statuses.update(data.get("device_statuses", {}))

    def update(self, total=None, processed=None, success=None, fail=None, devices=None, hero_found=None, hero_not_found=None):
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

ui_stats = SimpleUIStats()
GUI_INSTANCE = None
_PUT_FAIL_STREAK = {}   # device_id -> consecutive Injection FAILED count (auto-recover stuck emu)

if GUI_AVAILABLE:
    class CollabConfigWindow(ctk.CTkToplevel):
        def __init__(self, parent):
            super().__init__(parent)
            self.parent = parent
            self.title("⚙ Config Settings")
            self.geometry("460x720")
            self.resizable(False, True)
            self.transient(parent)
            self.grab_set()
            
            ctk.CTkLabel(self, text="Application Settings", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=(10, 5))

            scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
            scroll.pack(fill="both", expand=True, padx=10, pady=(0, 6))
            self._scroll = scroll
            
            # Use switches for main modes
            self.vars = {}
            self.add_switch("Find Ranger", "find_ranger")
            self.add_switch("Find Gear", "find_gear")
            self.add_switch("Find Both (All)", "find_all")
            self.add_switch("First Loop Process", "first_loop")
            self.add_switch("Custom Mode", "custommode")
            self.add_switch("Check Ruby/Ticket", "check_ruby_ticket")
            self.add_switch("OCR Scans Debug (Images)", "debug_ocr")
            self.add_switch("Skip Kaiby Shop (3s)", "kaibyskip")
            self.add_switch("Force Kaiby Check (Proceed)", "kaibycheck")
            self.add_switch("⚡ Minitouch (กดเร็ว)", "minitouch")
            self.add_switch("🧠 จำตำแหน่งปุ่ม (Pos Cache)", "pos_cache")
            self.add_switch("⚡ เข้าเกมตรง ๆ (ไม่ใช้ Proxy/VPN/Spoof)", "direct_game_only")

            # Thread delay entry
            delay_frame = ctk.CTkFrame(scroll, fg_color="transparent")
            delay_frame.pack(fill="x", padx=12, pady=4)
            ctk.CTkLabel(delay_frame, text="Thread Delay (sec):").pack(side="left")
            self.ent_delay = ctk.CTkEntry(delay_frame, width=60)
            self.ent_delay.insert(0, str(config.get("thread_delay", 5)))
            self.ent_delay.pack(side="right")

            scan_frame = ctk.CTkFrame(scroll, fg_color="transparent")
            scan_frame.pack(fill="x", padx=12, pady=4)
            ctk.CTkLabel(scan_frame, text="ตรวจหา error ทุกกี่วินาที (0=ทุกเฟรม):").pack(side="left")
            self.ent_scan = ctk.CTkEntry(scan_frame, width=60)
            self.ent_scan.insert(0, str(config.get("scan_interval", 1.0)))
            self.ent_scan.pack(side="right")

            loop_frame = ctk.CTkFrame(scroll, fg_color="transparent")
            loop_frame.pack(fill="x", padx=12, pady=4)
            ctk.CTkLabel(loop_frame, text="หน่วงการค้นหาปุ่ม (เว้นว่าง=ใช้ค่าเดิม):").pack(side="left")
            self.ent_loop = ctk.CTkEntry(loop_frame, width=60)
            if config.get("loop_delay") is not None:
                self.ent_loop.insert(0, str(config.get("loop_delay")))
            self.ent_loop.pack(side="right")

            stagger_frame = ctk.CTkFrame(scroll, fg_color="transparent")
            stagger_frame.pack(fill="x", padx=12, pady=4)
            ctk.CTkLabel(stagger_frame, text="หน่วงก่อนเริ่มจอถัดไปกี่วินาที:").pack(side="left")
            self.ent_stagger = ctk.CTkEntry(stagger_frame, width=60)
            self.ent_stagger.insert(0, str(config.get("start_stagger", 5.0)))
            self.ent_stagger.pack(side="right")

            # === Webshare Proxy (Username / Password Backbone) — เหมือน login.py เป๊ะ ===
            ws_box = ctk.CTkFrame(scroll, fg_color="#232730", corner_radius=8)
            ws_box.pack(fill="x", padx=10, pady=(10, 6))
            ctk.CTkLabel(ws_box, text="🌐 Webshare Proxy (Username / Password)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#38bdf8").pack(anchor="w", padx=12, pady=(8, 4))

            ws_r1 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r1.pack(fill="x", padx=12, pady=3)
            ctk.CTkLabel(ws_r1, text="Username:", width=75, anchor="w").pack(side="left")
            self.ws_user_entry = ctk.CTkEntry(ws_r1, placeholder_text="เช่น leonardxz (ว่างไว้ = ใช้ proxy.txt)")
            self.ws_user_entry.insert(0, str(config.get("webshare_username", "") or ""))
            self.ws_user_entry.pack(side="left", fill="x", expand=True, padx=(4, 0))

            ws_r2 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r2.pack(fill="x", padx=12, pady=3)
            ctk.CTkLabel(ws_r2, text="Password:", width=75, anchor="w").pack(side="left")
            self.ws_pass_entry = ctk.CTkEntry(ws_r2, placeholder_text="password", show="*")
            self.ws_pass_entry.insert(0, str(config.get("webshare_password", "") or ""))
            self.ws_pass_entry.pack(side="left", fill="x", expand=True, padx=(4, 6))
            self._ws_show_pw = False
            def _toggle_ws_pw():
                self._ws_show_pw = not self._ws_show_pw
                self.ws_pass_entry.configure(show="" if self._ws_show_pw else "*")
            ctk.CTkButton(ws_r2, text="👁", width=34, fg_color="#334155", command=_toggle_ws_pw).pack(side="left")

            ws_r3 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r3.pack(fill="x", padx=12, pady=3)
            ctk.CTkLabel(ws_r3, text="ช่วง IP:", width=75, anchor="w").pack(side="left")
            ctk.CTkLabel(ws_r3, text="เริ่ม").pack(side="left", padx=(4, 4))
            self.ws_ip_start_entry = ctk.CTkEntry(ws_r3, width=60)
            self.ws_ip_start_entry.insert(0, str(config.get("webshare_ip_start", 1) or 1))
            self.ws_ip_start_entry.pack(side="left", padx=(0, 8))
            ctk.CTkLabel(ws_r3, text="จำนวน").pack(side="left", padx=(0, 4))
            self.ws_ip_count_entry = ctk.CTkEntry(ws_r3, width=68)
            self.ws_ip_count_entry.insert(0, str(config.get("webshare_ip_count", 1000) or 1000))
            self.ws_ip_count_entry.pack(side="left")
            ctk.CTkLabel(ws_r3, text="IP (p.webshare.io:3128)", font=ctk.CTkFont(size=10), text_color="gray").pack(side="left", padx=6)

            self.ws_uid_only_var = ctk.BooleanVar(value=bool(int(config.get("proxy_game_uid_only", 0) if config.get("proxy_game_uid_only", 0) is not None else 0)))
            ctk.CTkSwitch(
                ws_box,
                text="ประหยัด GB (ฉีด Proxy เฉพาะแอปเกม LGRGS)",
                variable=self.ws_uid_only_var,
            ).pack(anchor="w", padx=12, pady=(4, 4))

            ws_r4 = ctk.CTkFrame(ws_box, fg_color="transparent")
            ws_r4.pack(fill="x", padx=12, pady=(2, 10))
            self.ws_test_status = ctk.CTkLabel(ws_r4, text="ทดสอบจาก PC ใช้เน็ต proxy ~1 KB", font=ctk.CTkFont(size=10), text_color="gray")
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
                        self.after(0, lambda: self.ws_test_status.configure(text=f"✓ ผ่าน! IP: {info} ({ms}ms)", text_color="#22c55e"))
                    else:
                        self.after(0, lambda: self.ws_test_status.configure(text=f"✗ {info}", text_color="#ef4444"))
                threading.Thread(target=_bg, daemon=True).start()
            ctk.CTkButton(ws_r4, text="🔍 ทดสอบ Proxy", width=115, height=26, fg_color="#0284c7", hover_color="#0369a1", command=_run_ws_test).pack(side="left", padx=(0, 8))
            self.ws_test_status.pack(side="left", fill="x", expand=True)

            ctk.CTkButton(self, text="💾 Save Changes", command=self.save_config, fg_color="#2cc985", hover_color="#229f69", height=32).pack(pady=(6, 12))
            
        def add_switch(self, label, key):
            var = tk.IntVar(value=config.get(key, 0))
            self.vars[key] = var
            chk = ctk.CTkSwitch(self._scroll, text=label, variable=var)
            chk.pack(pady=4, padx=16, anchor="w")

        def save_config(self):
            _prev_direct = int(config.get("direct_game_only", 0) or 0)
            # Update global config and save to file
            for key, var in self.vars.items():
                config[key] = var.get()
            
            try:
                config["thread_delay"] = int(self.ent_delay.get())
            except:
                pass

            try:
                config["scan_interval"] = float(self.ent_scan.get())
            except:
                pass

            # blank = ไม่ override ปล่อยให้แต่ละลูปใช้ค่าเดิมของมัน
            loop_txt = self.ent_loop.get().strip()
            if not loop_txt:
                config["loop_delay"] = None
            else:
                try:
                    config["loop_delay"] = float(loop_txt)
                except:
                    pass

            try:
                config["start_stagger"] = max(0.0, float(self.ent_stagger.get()))
            except:
                pass

            # Save Webshare / Proxy / Direct settings (sync ลง configmain.json ด้วยเพื่อให้ใช้ร่วมกับ login.py ได้ทันที)
            config["webshare_username"] = _clean_webshare_base_user(self.ws_user_entry.get())
            config["webshare_password"] = self.ws_pass_entry.get().strip()
            try:
                config["webshare_ip_start"] = max(1, int(self.ws_ip_start_entry.get().strip() or 1))
            except Exception:
                config["webshare_ip_start"] = 1
            try:
                config["webshare_ip_count"] = max(1, min(5000, int(self.ws_ip_count_entry.get().strip() or 1000)))
            except Exception:
                config["webshare_ip_count"] = 1000
            config["proxy_game_uid_only"] = 1 if self.ws_uid_only_var.get() else 0

            _base_dir = os.path.dirname(os.path.abspath(__file__))
            main_config_file = os.path.join(_base_dir, "ranger-gear_config.json")
            try:
                with open(main_config_file, 'w', encoding='utf-8') as f:
                    json.dump(config, f, indent=4, ensure_ascii=False)
                print(f"[CONFIG] Saved updated settings to {main_config_file}")
            except Exception as e:
                print(f"[ERR] Failed to save config: {e}")

            ui_config_file = os.path.join(_base_dir, "configmain.json")
            try:
                _cm = {}
                if os.path.isfile(ui_config_file):
                    with open(ui_config_file, 'r', encoding='utf-8', errors='replace') as f:
                        _cm = json.load(f) or {}
                for _k in ("webshare_username", "webshare_password", "webshare_ip_start",
                           "webshare_ip_count", "proxy_game_uid_only", "direct_game_only"):
                    _cm[_k] = config.get(_k)
                with open(ui_config_file, 'w', encoding='utf-8') as f:
                    json.dump(_cm, f, indent=4, ensure_ascii=False)
            except Exception as e:
                print(f"[WARN] Failed to sync proxy settings to configmain.json: {e}")

            try:
                load_config()
                if not _direct_game_only():
                    ensure_webshare_backbone_file()
            except Exception as ex:
                print(ex)

            _new_direct = int(config.get("direct_game_only", 0) or 0)
            if _new_direct != _prev_direct:
                print("[CONFIG] 🔄 เปลี่ยนโหมด Proxy/Direct -> ล้าง proxy ที่บอทฉีด + ปิดเกม + รีสตาร์ทโปรแกรมใหม่ทันที")
                try:
                    self.destroy()
                except Exception:
                    pass
                _relaunch_on_config_toggle(self.parent)
                return
            self.destroy()

    class HeroFoldersWindow(ctk.CTkToplevel):
        def __init__(self, parent):
            super().__init__(parent)
            self.title("🦸 Hero Folders")
            self.geometry("320x400")
            self.parent = parent
            self.resizable(False, False)
            self.transient(parent)
            self.grab_set()
            self.focus_force()
            
            ctk.CTkLabel(self, text="Hero Folders", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=(8, 5))
            self.scroll_frame = ctk.CTkScrollableFrame(self, width=280, height=300)
            self.scroll_frame.pack(fill="both", expand=True, padx=10, pady=5)
            self.load_hero_folders()
            
        def load_hero_folders(self):
            # Show "no-find" and categories if they exist
            base_dir = os.path.join(os.getcwd(), "backup-id")
            if os.path.exists(base_dir):
                for folder in os.listdir(base_dir):
                    btn = ctk.CTkButton(self.scroll_frame, text=f"📁 {folder}", fg_color="#2a3a5c", height=28, anchor="w",
                                        command=lambda f=folder: subprocess.Popen(f'explorer "{os.path.join(base_dir, f)}"'))
                    btn.pack(fill="x", pady=1)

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
                txt = status.upper()
                if getattr(self, "_last_status_txt", None) == txt:
                    return
                self._last_status_txt = txt
                color_map = {'working': "#4caf50", 'waiting': "#ff9800", 'error': "#e53935", 'idle': "#888"}
                self.lbl_status.configure(text=txt, text_color=color_map.get(status, "#888"))

    class ConsoleRedirector:
        """Redirect print() output to both console AND GUI log area"""
        def __init__(self, original_stdout, log_queue):
            self.original_stdout = original_stdout
            self.log_queue = log_queue
        
        def write(self, message):
            if self.original_stdout:
                self.original_stdout.write(message)
            # Only queue non-empty, non-newline messages (bounded queue prevents RAM bloat)
            if message and message.strip():
                try:
                    if self.log_queue.full():
                        try:
                            self.log_queue.get_nowait()
                        except Exception:
                            pass
                    self.log_queue.put_nowait(message.strip())
                except Exception:
                    pass
        
        def flush(self):
            if self.original_stdout:
                self.original_stdout.flush()

    class ModernBotGUI(ctk.CTk):
        def __init__(self, devices, args):
            super().__init__()
            global GUI_INSTANCE
            GUI_INSTANCE = self
            
            self.title("Ranger+Gear")
            self.geometry("620x530")
            self.devices = devices
            self.args = args
            self.bot_threads = []
            self.device_monitors = {}
            self.hero_stats_labels = {}
            self.hero_rows = {}
            self._hero_last_counts = {}
            self._ui_last_vals = {}
            self._hero_filter_dirty = False
            self.hero_filter_text = ""
            self.is_started = False
            
            self.setup_ui()
            
            # Setup console redirect to GUI log
            # ครอบ sys.stdout "ตัวปัจจุบัน" (DeviceLogTee) ไม่ใช่ sys.__stdout__
            # ไม่งั้นตัวเก็บ log ราย device จะโดนถอดออกทันทีที่ GUI เปิด
            self._log_queue = queue.Queue(maxsize=500)
            sys.stdout = ConsoleRedirector(sys.stdout, self._log_queue)
            
            # Handle window close
            self.protocol("WM_DELETE_WINDOW", self.on_closing)
            
            # Use after to start the stats loop without blocking the constructor
            self.after(100, self.update_realtime_stats)
            self.after(100, self.process_log_queue)
            self._auto_scan_busy = False
            self.after(8000, self._schedule_auto_connect_missing)
            
            # Ensure window is visible
            self.deiconify()
            self.focus_force()
            print("[GUI] Launched Successfully. Waiting for manual start.")
            
            if getattr(self.args, 'no_start', False):
                print("[GUI] Monitor mode active (No internal threads).")
                self.lbl_auto_start.configure(text="[ DASHBOARD MODE ]", text_color="#ffae42")
            else:
                self.lbl_auto_start.configure(text="[ WAITING FOR START ]", text_color="#aaaaaa")
                # auto_start ใน config = 1 -> กด START ให้เองหลัง GUI ขึ้น 2 วิ
                # (ตั้งใน ranger-gear_config.json, ค่าเริ่มต้น 0 = รอกดเอง)
                if config.get("auto_start", 0):
                    print("[GUI] auto_start=1 - จะเริ่มบอทอัตโนมัติใน 2 วินาที")
                    self.lbl_auto_start.configure(text="[ AUTO-START IN 2s ]", text_color="#ff9800")
                    self.after(2000, self.start_bot)

            # Initialize cached stats and start background thread to offload disk I/O from Main Thread
            self.qsize = 0
            self.bg_stats_thread = threading.Thread(target=self._bg_stats_counter_loop, daemon=True)
            self.bg_stats_thread.start()

        def _bg_stats_counter_loop(self):
            while True:
                try:
                    # นับทุกโฟลเดอร์คิว + โฟลเดอร์ย่อย ให้ตรงกับที่ _get_next_available_file() หยิบได้จริง
                    qsize = 0
                    for source_folder in queue_folder_paths():
                        if not os.path.exists(source_folder):
                            continue
                        for _root, _dirs, _files in os.walk(source_folder):
                            qsize += len([f for f in _files if f.lower().endswith(".xml")])
                    self.qsize = qsize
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
            counter_frame.pack(side="right", padx=8)
            
            self.lbl_succ_count = ctk.CTkLabel(counter_frame, text="✅ 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#4caf50")
            self.lbl_succ_count.pack(side="right", padx=6)
            
            self.lbl_fail_count = ctk.CTkLabel(counter_frame, text="❌ 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff5555")
            self.lbl_fail_count.pack(side="right", padx=6)
            
            self.lbl_file_count = ctk.CTkLabel(counter_frame, text="📁 0", font=ctk.CTkFont(size=12, weight="bold"), text_color="#aaaaaa")
            self.lbl_file_count.pack(side="right", padx=6)
            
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
            _init_ptxt, _init_pcol = self._get_proxy_status_display()
            self.lbl_proxy_status = ctk.CTkLabel(dev_header, text=_init_ptxt, font=ctk.CTkFont(size=10, weight="bold"), text_color=_init_pcol, anchor="e")
            self.lbl_proxy_status.pack(side="right", padx=8)
            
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
            backup_folder = queue_folder_paths()[0]   # ปุ่ม Backup เปิดโฟลเดอร์คิว
            heroes_folder = os.path.join(base_path, "backup-id")
            
            ctk.CTkButton(bottom_bar, text="🔌 Connect Missing", width=85, height=22, font=ctk.CTkFont(size=10), fg_color="#4caf50", command=self.connect_missing_devices).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="⚙ Config", width=70, height=22, font=ctk.CTkFont(size=10), fg_color="#555555", command=self.open_config).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="📁 Backup", width=70, height=22, font=ctk.CTkFont(size=10), fg_color="#555555", command=lambda: subprocess.Popen(f'explorer "{backup_folder}"')).pack(side="left", padx=3, pady=4)
            ctk.CTkButton(bottom_bar, text="🦸 Heroes", width=70, height=22, font=ctk.CTkFont(size=10), fg_color="#555555", command=lambda: subprocess.Popen(f'explorer "{heroes_folder}"')).pack(side="left", padx=3, pady=4)
            ctk.CTkLabel(bottom_bar, text=f"v{BOT_VERSION}", font=ctk.CTkFont(size=10), text_color="#888888").pack(side="right", padx=8)

        def _register_new_devices(self, emulator_devices):
            existing_ports = {p for p in (_device_adb_port(d) for d in self.devices) if p is not None}
            existing_boots = set()
            if self.devices:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, len(self.devices))) as ex:
                    for bid in ex.map(_read_vm_boot_id, self.devices):
                        if bid:
                            existing_boots.add(bid)
            new_devs = []
            for dev in emulator_devices:
                if dev in self.devices:
                    continue
                dp = _device_adb_port(dev)
                if dp is not None and dp in existing_ports:
                    continue
                bid = _read_vm_boot_id(dev)
                if bid and bid in existing_boots:
                    continue
                self.devices.append(dev)
                if dp is not None:
                    existing_ports.add(dp)
                if bid:
                    existing_boots.add(bid)
                m = DeviceMonitorWidget(self.dev_scroll, dev, len(self.devices))
                m.pack(fill="x", pady=1)
                self.device_monitors[dev] = m
                if getattr(self, 'is_started', False) and not getattr(self.args, 'no_start', False):
                    bot = RangerGearBot(dev, self.args)
                    bot._ready_q = getattr(self, "_ready_q", None)
                    bot.start()
                    self.bot_threads.append(bot)
                self.log("SUCCESS", f"Connected new device: {dev}")
                new_devs.append(dev)
            if new_devs:
                self.lbl_status.configure(text=f"   ● ONLINE ({len(self.devices)})")
            return len(new_devs)

        def _schedule_auto_connect_missing(self):
            """สแกนหาจอที่เพิ่งบูตเสร็จ/ยังไม่ได้ต่อ ADB อัตโนมัติเป็นระยะ (ไม่ฆ่า ADB server)"""
            if getattr(self, "_auto_scan_busy", False):
                self.after(20000, self._schedule_auto_connect_missing)
                return
            self._auto_scan_busy = True
            def _bg():
                try:
                    cur = get_connected_devices()
                    emu_devs = [d for d in cur if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
                    missing_in_adb = False
                    try:
                        running_vms = len([x for x in mumu_list_instances() if x.get("running")])
                        if running_vms and len(emu_devs) < running_vms:
                            missing_in_adb = True
                    except Exception:
                        running_vms = 0
                    if missing_in_adb or not emu_devs:
                        connect_known_ports(restart_server=False)
                        cur = get_connected_devices()
                        emu_devs = [d for d in cur if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
                    if any(d not in self.devices for d in emu_devs):
                        self.after(0, lambda devs=emu_devs: self._register_new_devices(devs))
                except Exception:
                    pass
                finally:
                    self._auto_scan_busy = False
                    try:
                        self.after(20000, self._schedule_auto_connect_missing)
                    except Exception:
                        pass
            threading.Thread(target=_bg, daemon=True).start()

        def connect_missing_devices(self):
            """Scan for missing adb connections and start them dynamically"""
            if getattr(self, "_auto_scan_busy", False):
                self.log("INFO", "Already scanning for missing emulators...")
                return
            self.log("INFO", "Scanning for missing emulators...")
            self._auto_scan_busy = True
            def _bg():
                try:
                    connect_known_ports(restart_server=False)
                    current_devices = get_connected_devices()
                    emulator_devices = [d for d in current_devices if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
                    def _apply():
                        n = self._register_new_devices(emulator_devices)
                        if n == 0:
                            self.log("INFO", "No new devices found.")
                    self.after(0, _apply)
                finally:
                    self._auto_scan_busy = False
            threading.Thread(target=_bg, daemon=True).start()

        def log(self, level, message): 
            ts = datetime.now().strftime("%H:%M:%S")
            self.log_text.configure(state="normal")
            self.log_text.insert("end", f"[{ts}] {message}\n")
            # Keep log area from growing too large (max 500 lines)
            line_count = int(self.log_text.index('end-1c').split('.')[0])
            if line_count > 500:
                self.log_text.delete('1.0', f'{line_count - 400}.0')
            self.log_text.see("end")
            self.log_text.configure(state="disabled")

        def process_log_queue(self):
            """Process pending log messages from bot threads in a single textbox batch"""
            try:
                batch = []
                ts = datetime.now().strftime("%H:%M:%S")
                while len(batch) < 100:
                    try:
                        msg = self._log_queue.get_nowait()
                    except queue.Empty:
                        break
                    batch.append(f"[{ts}] {msg}")
                if batch:
                    self.log_text.configure(state="normal")
                    self.log_text.insert("end", "\n".join(batch) + "\n")
                    line_count = int(self.log_text.index('end-1c').split('.')[0])
                    if line_count > 500:
                        self.log_text.delete('1.0', f'{line_count - 400}.0')
                    self.log_text.see("end")
                    self.log_text.configure(state="disabled")
            except Exception:
                pass
            self.after(250, self.process_log_queue)

        def _start_single_bot(self, device_id):
            bot = RangerGearBot(device_id, self.args)
            bot._ready_q = getattr(self, "_ready_q", None)
            bot.start()
            self.bot_threads.append(bot)
            self.log("INFO", f"🚀 Started bot on {device_id}")

        def _ramp_tick(self):
            """ปล่อยบอทตัวถัดไปทันทีที่ตัวก่อนหน้าพร้อม - ไม่นอนรอเวลาเปล่า ๆ

            เดิมจองเวลาไว้ล่วงหน้าตายตัว (i // batch * delay) เครื่องที่พร้อมเร็ว
            ก็ยังต้องรอจนครบเวลาอยู่ดี ตอนนี้ delay เหลือเป็นแค่เพดานกันค้าง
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
            # 3) ปล่อยตัวถัดไป: ต้องมีสล็อตว่าง + ผ่านเวลาหน่วงขั้นต่ำ (กันหลายจอยิงเน็ตพร้อมกัน)
            while self._pending and len(self._starting) < self._slots:
                now = time.time()
                if getattr(self, "_stagger", 0) > 0 and (now - self._last_start_ts) < self._stagger:
                    break   # ยังไม่ถึงเวลา รอ tick ถัดไป (poll ทุก 200ms)
                dev = self._pending.pop(0)
                self._starting[dev] = now
                self._last_start_ts = now
                self._start_single_bot(dev)
                self.log("INFO", f"▶ เริ่มจอ {dev} (เหลือคิว {len(self._pending)})")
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
            
            # ปล่อยพร้อมกัน start_batch ตัว แล้วเติมตัวถัดไป "ทันทีที่ตัวก่อนหน้าพร้อม"
            # ไม่หน่วงตามนาฬิกาอีก - thread_delay เหลือเป็นฐานของเพดานกันค้างเท่านั้น
            self._ready_q = queue.Queue()
            self._pending = list(self.devices)
            self._starting = {}
            self._slots = max(1, int(config.get("start_batch", 1)))
            self._stagger = max(0.0, float(config.get("start_stagger", 5.0)))
            self._last_start_ts = 0.0   # 0 = จอแรกเริ่มได้ทันที
            self._start_timeout = float(config.get("start_timeout", float(config.get("thread_delay", 5)) * 4))
            self._ramp_started = time.time()
            self.log("INFO", f"Starting {len(self._pending)} Bot Threads: เริ่มทีละ {self._slots} จอ "
                             f"หน่วง {self._stagger:.0f}s/จอ กันเน็ตดึง (เพดาน {self._start_timeout:.0f}s/จอ)")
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
                    # Kill ADB and Python processes on Windows
                    if os.name == 'nt':
                        subprocess.run("taskkill /F /IM adb.exe /T", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        subprocess.run("taskkill /F /IM python.exe /T", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except:
                    pass
                sys.exit(0)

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
                if hasattr(self, "lbl_proxy_status"):
                    _ptxt, _pcol = self._get_proxy_status_display()
                    if self._ui_last_vals.get("proxy") != (_ptxt, _pcol):
                        self._ui_last_vals["proxy"] = (_ptxt, _pcol)
                        self.lbl_proxy_status.configure(text=_ptxt, text_color=_pcol)
                
                with ui_stats.lock:
                    # Get cached file count from background thread
                    qsize = getattr(self, "qsize", 0)
                    _fc_txt = f"📁 {qsize}"
                    _sc_txt = f"✅ {ui_stats.success_count}"
                    _fl_txt = f"❌ {ui_stats.fail_count}"
                    if self._ui_last_vals.get("file") != _fc_txt:
                        self._ui_last_vals["file"] = _fc_txt
                        self.lbl_file_count.configure(text=_fc_txt)
                    if self._ui_last_vals.get("succ") != _sc_txt:
                        self._ui_last_vals["succ"] = _sc_txt
                        self.lbl_succ_count.configure(text=_sc_txt)
                    if self._ui_last_vals.get("fail") != _fl_txt:
                        self._ui_last_vals["fail"] = _fl_txt
                        self.lbl_fail_count.configure(text=_fl_txt)
                    
                    for dev, stat in ui_stats.device_statuses.items():
                        if dev in self.device_monitors:
                            self.device_monitors[dev].update_state(status=stat.get('status'))
                    
                    hero_raw_data = ui_stats.get_hero_combo_stats()
                    hero_data = hero_raw_data.copy()
                    
                    # 1. Handle Login Failures separately from Scan Failures
                    login_fail_count = ui_stats.fail_count
                    if login_fail_count > 0:
                        hero_data["❌ เข้าไม่ได้ (Login Failed)"] = login_fail_count
                    
                    # 2. Handle "Success but No Hero/Gear Found"
                    not_found_success = hero_data.pop("ไม่เจอ", 0)
                    if not_found_success > 0:
                        hero_data["🔍 สแกนไม่เจอ (Not Found)"] = not_found_success
                    
                    rows_changed = False
                    counts_changed = False
                    for hero, count in hero_data.items():
                        if hero not in self.hero_stats_labels:
                            # Color coding: Red for failures/not found, Green for success
                            is_error_row = any(x in hero for x in ["เข้าไม่ได้", "สแกนไม่เจอ"])
                            self.add_hero_row(hero, is_error_row)
                            rows_changed = True
                        
                        _c_str = str(count)
                        if self._hero_last_counts.get(hero) != _c_str:
                            self._hero_last_counts[hero] = _c_str
                            self.hero_stats_labels[hero].configure(text=_c_str)
                            counts_changed = True
                    
                    # Explicitly hide old "ไม่เจอ" or "❌ ไม่เจอ" rows if they exist from previous versions
                    for old_key in ["ไม่เจอ", "❌ ไม่เจอ"]:
                        if old_key in self.hero_rows:
                            self.hero_rows[old_key].pack_forget()
                    
                    # Update Filter only when rows/counts or filter text changed (avoid repacking 100 widgets every tick)
                    if rows_changed or getattr(self, "_hero_filter_dirty", False):
                        self._hero_filter_dirty = False
                        self.filter_heroes()
                    elif counts_changed:
                        self._update_filtered_total()
            except Exception as e:
                print(f"[GUI] Update error: {e}")
            
            self.after(1000, self.update_realtime_stats)

        def _update_filtered_total(self):
            total_filtered = 0
            for hero in self.hero_rows:
                if not self.hero_filter_text or self.hero_filter_text in hero.lower():
                    try:
                        total_filtered += int(self._hero_last_counts.get(hero, "0"))
                    except Exception:
                        pass
            if hasattr(self, 'lbl_filter_count'):
                _ftxt = f"Filtered: {total_filtered}"
                if self._ui_last_vals.get("filtered") != _ftxt:
                    self._ui_last_vals["filtered"] = _ftxt
                    self.lbl_filter_count.configure(text=_ftxt)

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

        def open_config(self): CollabConfigWindow(self)
        def open_heroes(self): HeroFoldersWindow(self)

# =============================================================
# Global Config
# =============================================================
# Default config (will be overridden by config files)
config = {
    "first_loop": True,
    "thread_delay": 5,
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
    "check_ruby_ticket": 0,
    # Speed options (see touch_helper.py)
    "minitouch": 0,          # 1 = tap via minitouch socket instead of `adb shell input tap`
    "pos_cache": 1,          # 1 = remember where each button was found, re-check only that spot
    "pos_cache_margin": 12,  # px of slack around the remembered spot
    "scan_interval": 1.0,    # sec between full popup/error sweeps (0 = every frame, old behaviour)
    "loop_delay": None,      # override the wait-loop poll delay; None = each loop's own default
    "screen_check": 1,
    "screen_auto_apply_all": 1,
    "screen_restart_mumu": 1,
    "screen_auto_relaunch": 1,
    "screen_clear_wm_override": 1,
    "screen_width": 960,
    "screen_height": 540,
    "screen_dpi": 160,
    "screen_boot_wait": 180,
    "screen_max_relaunch": 2
}

adb_path = "adb"

# EasyOCR reader - loaded once globally
_ocr_reader = None
_ocr_lock = threading.Lock()      # Thread-safe OCR init
_ocr_run_lock = threading.Lock()  # Serialize readtext กัน CPU ตันตอนรันหลายเครื่องพร้อมกัน

# Guards the one-time minitouch startup. Module-level on purpose: bot instances
# must stay picklable for the multiprocessing variant of this bot family.
_minitouch_init_lock = threading.Lock()

def get_ocr_reader():
    """Get or create EasyOCR reader (singleton, thread-safe)"""
    global _ocr_reader
    if _ocr_reader is None:
        with _ocr_lock:
            if _ocr_reader is None:
                import easyocr
                # จำกัด PyTorch ให้ใช้ 1 thread/การอ่าน กัน CPU oversubscribe ตอนรันหลายเครื่อง
                try:
                    import torch
                    torch.set_num_threads(1)
                except Exception:
                    pass
                print("[INFO] Loading EasyOCR model (first time only)...")
                _ocr_reader = easyocr.Reader(['en'], gpu=False)
                print("[OK] EasyOCR model loaded!")
    return _ocr_reader


_config_sig = None


def queue_folder_paths():
    """โฟลเดอร์คิวทั้งหมดตาม config - ให้ตัวนับบนจอกับที่บอทหยิบจริงตรงกันเสมอ"""
    folders = config.get("queue_folders") or ["backup"]
    if isinstance(folders, str):
        folders = [folders]
    script_dir = os.path.dirname(os.path.abspath(__file__))
    return [os.path.join(script_dir, str(f)) for f in folders]


# จำกัดจำนวนจอที่ส่งไฟล์เข้าเครื่องพร้อมกัน - หลายจอยิงพร้อมกันคือต้นเหตุ "ไฟล์เข้าไม่ได้"
_inject_sem = None
_inject_sem_lock = threading.Lock()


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

_configmain_sig = None


def load_config(quiet=False):
    """quiet=True -> พิมพ์เฉพาะตอนไฟล์ config เปลี่ยนจริง

    run() เรียกฟังก์ชันนี้ทุกวินาที เดิมพิมพ์ทุกครั้งจน log กลายเป็น
    [CONFIG] Base Loaded ไล่ยาว กลบบรรทัดที่บอกสาเหตุจริงจนไล่ปัญหาไม่ได้
    """
    global config, _config_sig
    
    # Load ONLY main config from ranger-gear_config.json
    main_config_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ranger-gear_config.json")
    if os.path.exists(main_config_file):
        try:
            with open(main_config_file, 'r', encoding='utf-8') as f:
                raw = f.read()
            loaded = json.loads(raw)
            config.update(loaded)
            sig = hashlib.md5(raw.encode("utf-8")).hexdigest()
            if not quiet or sig != _config_sig:
                print(f"[CONFIG] Base Loaded: {main_config_file}")
            _config_sig = sig
        except Exception as e:
            print(f"[WARN] Error loading config: {e}")
    else:
        print(f"[WARN] Config not found: {main_config_file}")

    # ค่า WireGuard (wg_*) อยู่ใน configmain.json เหมือน login.py (login.py โหลดไฟล์นี้ทับ ranger-gear_config.json)
    # ดึงมาเฉพาะคีย์ VPN/เน็ต - ไม่เอาสวิตช์โหมดอื่นของ login.py มาทับการทำงานของ ranger-gear
    global _configmain_sig
    ui_config_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configmain.json")
    if os.path.exists(ui_config_file):
        try:
            with open(ui_config_file, 'r', encoding='utf-8') as f:
                raw = f.read()
            loaded = json.loads(raw)
            config.update({k: v for k, v in loaded.items()
                           if k.startswith("wg_")
                           or k.startswith("ip_meter")
                           or k.startswith("webshare_")
                           or k.startswith("proxy_")
                           or k in ("reset_network_on_start", "net_reset_wait", "block_log",
                                    "no_proxy_mode", "login_min_gap_sec", "direct_game_only")})
            sig = hashlib.md5(raw.encode("utf-8")).hexdigest()
            if not quiet or sig != _configmain_sig:
                print(f"[CONFIG] WG/Proxy Settings Loaded: {ui_config_file}")
            _configmain_sig = sig
        except Exception as e:
            print(f"[WARN] Error loading configmain.json (wg_*/proxy): {e}")

    # wg_profile: สลับโฟลเดอร์ IP - ข้ามถ้า wg_enabled=0 (ไม่เสียเวลา startup ฟรี)
    # KILL_VPN_HARDCODED=True -> ปิด VPN ถาวรทั่วทั้งฝูง (อ่านไม่เอาค่าจาก config remote)
    # no_proxy_mode=1 -> kill switch ชนะทุก flag อื่น (รวม wg_enabled=1 ที่ค้างจากรอบเก่า)
    # use_host_vpn=1 -> ข้ามทั้งหมด (VPN อยู่บน Windows host)
    if _direct_game_only():
        config["wg_enabled"] = 0
        config["use_host_vpn"] = 0
        config["windscribe_autostart"] = 0
        config["warp_autostart"] = 0
        config["wg_auto_gen"] = 0
        if not quiet:
            print("[CONFIG] direct_game_only=1 - ปิด Proxy/VPN ทั้งหมด (เข้าเกมตรง ๆ ไม่ตั้งค่าเครือข่ายใด ๆ)")
    elif os.environ.get("LGR_NET_MODE", "").strip() == "3":
        config["no_proxy_mode"] = 0
        config["use_host_vpn"] = 0
        config["wg_enabled"] = 1
    elif _no_proxy_mode():
        if not quiet:
            print("[CONFIG] no_proxy_mode / KILL_VPN=on - ข้าม wg_profile/FORCE Proton/wg_gen ทุกอย่าง (ใช้ IP เครื่องตรง ๆ)")
    elif int(config.get("use_host_vpn", 0) or 0):
        print("[CONFIG] use_host_vpn=1 - ข้าม wg_profile resolve + wg_gen (VPN อยู่บน Windows host)")
    elif int(config.get("wg_enabled", 1) or 0):
        _wg_resolve_profile()
    else:
        print("[CONFIG] wg_enabled=0 - ข้าม wg_profile resolve + wg_gen (ใช้ IP ของ PC ตรง ๆ)")


def _wg_resolve_profile():
    """อ่าน config['wg_profile'] -> ตั้ง config['wg_dir']  (sync กับ login.py เป๊ะ ๆ)
    - string เดียว: "ip-chan/main-1" -> wg_dir='wg/ip-chan/main-1'
    - list / comma: ["ip-chan/main-1","ip-chan/main-2"] -> รวม .conf ทุกโฟลเดอร์เข้า wg/.pool/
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

    # Auto-promote keypair.txt -> key.conf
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
    if int(config.get("wg_profile_clear_on_start", 1) or 0):
        total_deleted = 0
        for d in resolved:
            d_abs = os.path.join(script_dir, d)
            try:
                for f in os.listdir(d_abs):
                    low = f.lower()
                    if not low.endswith(".conf"):
                        continue
                    if low.startswith("key") or low == "template.conf":
                        continue
                    try:
                        os.remove(os.path.join(d_abs, f))
                        total_deleted += 1
                    except OSError:
                        pass
            except OSError:
                pass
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
    # wg_auto_gen=0 (Proton mode) -> ข้าม pre-generate (wg_gen ใช้ไม่ได้กับ Proton + ไม่ต้องเติม)
    if int(config.get("wg_auto_gen", 1) or 0):
        try:
            import wg_gen
            _per = int(config.get("wg_per_machine", 15) or 15)
            for d in resolved:
                d_abs = os.path.join(script_dir, d)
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


# =========================================================
# WireGuard (VPN แยกต่อจอ) - พอร์ตมาจาก login.py ให้ทำงานเหมือนกัน
# =========================================================
_real_sleep = time.sleep   # พักจริง (ไม่ผ่านตัวปรับความเร็ว) ให้เหมือน login.py


# ============================================================
# IP-METER / NO-PROXY / LOGIN-PACE  - sync 100% กับ login.py
# configmain.json:
#   no_proxy_mode        1 = ใช้ IP เครื่องตรง ๆ (ปิด VPN) + เปิด ip_meter + login_pace
#   ip_meter_endpoint    URL ดึง public IP (default https://api.ipify.org, "" = ใช้คีย์ 'local')
#   ip_meter_force       1 = เปิด ip_meter แม้ไม่ no_proxy_mode (ใช้ตอน VPN เพื่อตัด cap ต่อ IP ขาออก)
#   login_min_gap_sec    เว้นระยะระหว่าง login ของบอตเดียวกัน (default 45s, jitter 0-30%)
# ============================================================
import json as _json_ipm
import random as _random_ipm
import threading as _threading_ipm

_IP_METER_PATH = "ip_meter.json"
_IP_METER_LOCK = _threading_ipm.Lock()
_IP_WINDOWS = [(3600, 3), (6 * 3600, 8), (24 * 3600, 20)]


# === HARDCODED KILL SWITCH: ปิด VPN ถาวรทั่วทั้งฝูงบอต (ไม่ต้องแก้ config ราย remote) ===
# เหตุผล: configmain.json ถูก untrack แล้ว บอต remote config ต่างกัน -> code-level ชัวร์กว่า
# ถ้าอยากเปิด VPN กลับ: เปลี่ยน True -> False แล้ว git push
KILL_VPN_HARDCODED = True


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
    - กันเปิดซ้ำด้วย: (0) Windows Named Mutex (1) global file-lock (2) PID file (3) CIM/wmic scan"""
    try:
        import os as _os
        import sys as _sys
        import tempfile as _tmp
        import subprocess as _sp
        import time as _time
        _CREATE_NO_WINDOW = getattr(_sp, "CREATE_NO_WINDOW", 0x08000000)

        if _is_swap_bot_mutex_open():
            print("[SWAP_BOT] already running (mutex) - ไม่เปิดซ้ำ")
            return

        _lock_path = _os.path.join(_tmp.gettempdir(), "swap_bot_launch.lock")
        _lock_fh = None
        try:
            import msvcrt as _mv
            _lock_fh = open(_lock_path, "a+b")
            _mv.locking(_lock_fh.fileno(), _mv.LK_LOCK, 1)
        except Exception:
            pass

        try:
            if _is_swap_bot_mutex_open():
                print("[SWAP_BOT] already running (mutex) - ไม่เปิดซ้ำ")
                return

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
                    pass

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
                    print("[SWAP_BOT] already running (CIM) - ไม่เปิดซ้ำ")
                    return
            except Exception:
                try:
                    r = _sp.run(["wmic", "process", "where", "name='python.exe' or name='pythonw.exe' or name='swap_bot.exe'",
                                 "get", "CommandLine", "/FORMAT:LIST"],
                                capture_output=True, text=True, timeout=15,
                                creationflags=_CREATE_NO_WINDOW)
                    _out = (r.stdout or "").lower()
                    if "swap_bot.py" in _out or "swap_bot.exe" in _out:
                        print("[SWAP_BOT] already running (wmic) - ไม่เปิดซ้ำ")
                        return
                except Exception:
                    pass

            _script_dir = _os.path.dirname(_os.path.abspath(__file__))
            candidates = [
                _os.path.join(_script_dir, "swap_bot", "swap_bot.py"),
                _os.path.join(_script_dir, "swap_bot.py"),
            ]
            py = next((p for p in candidates if _os.path.isfile(p)), None)
            if not py:
                print("[SWAP_BOT] ไม่พบ swap_bot.py (จะข้าม - trigger เขียนทิ้งเฉยๆ)")
                return
            exe_dir = _os.path.dirname(_sys.executable)
            pyw = _os.path.join(exe_dir, "pythonw.exe")
            interp = pyw if _os.path.isfile(pyw) else _sys.executable
            print(f"[SWAP_BOT] launching: {interp} {py}")
            _p = _sp.Popen([interp, py], cwd=_os.path.dirname(py),
                           creationflags=0x00000008 | 0x00000200,
                           close_fds=True, stdin=_sp.DEVNULL,
                           stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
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
                except Exception:
                    pass
                try:
                    _lock_fh.close()
                except Exception:
                    pass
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


# ============================================================
# WEBSHARE PROXY POOL + LOCAL AUTH-FORWARDER BRIDGE (ported from login.py)
#   โหลด proxy.txt (ip:port:user:pass) -> local proxy forwarder ต่อ 1 จอ
#   อีมู Android ไม่รองรับ user:pass -> ต้องมี bridge เติม Proxy-Authorization ให้
#   สลับ Proxy อัตโนมัติผ่าน .webshare_rotate_trigger (เขียนโดย _signal_host_vpn_rotate)
# ============================================================
_json = globals().get("_json_ipm") or json
_random = globals().get("_random_ipm")
if _random is None:
    import random as _random


def _adb_prefix(adb_cmd, device_id=None):
    """[adb_exe, '-s', device_id] ไม่ว่า adb_cmd จะเป็น str หรือ list"""
    if isinstance(adb_cmd, (list, tuple)):
        cmd = [str(x) for x in adb_cmd]
    else:
        cmd = [str(adb_cmd)]
    if device_id and "-s" not in cmd:
        cmd.extend(["-s", str(device_id)])
    return cmd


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

    def mark_bad(self, raw, ttl_sec=86400.0):
        import time as _t
        eff_ttl = max(float(ttl_sec or 0.0), 86400.0)
        now = _t.time()
        with self._in_use_lock:
            in_use_keys = set(self._in_use.keys())
        in_use_n = len(in_use_keys)
        tot = len(self._pool)
        cleared = 0
        with self._bad_lock:
            for _k in [k for k, exp in self._bad_proxies.items() if exp <= now or k in in_use_keys]:
                del self._bad_proxies[_k]
            if raw not in in_use_keys:
                self._bad_proxies[raw] = now + eff_ttl
            spare = max(0, tot - in_use_n - len(self._bad_proxies))
            if self._bad_proxies and tot > in_use_n and spare == 0:
                cleared = len(self._bad_proxies)
                self._bad_proxies.clear()
        if cleared > 0:
            print(f"[WEBSHARE] [POOL-RESET] ใช้ครบทั้งพูล {tot} IP แล้ว (สำรองเหลือ 0) -> ดึง Proxy ทั้งหมด ({cleared} IP) กลับมาเวียนใช้ใหม่ทันที!")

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
            self.mark_bad(old_raw, ttl_sec=max(float(mark_current_bad_ttl or 0.0), 86400.0))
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
        bad_ttl = max(float(mark_bad_ttl or 0.0), 86400.0)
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
        cleared = 0
        with self.bad_lock:
            for _k in [k for k, exp in self.bad_proxies.items() if exp <= now or k in in_use_keys]:
                del self.bad_proxies[_k]
            if self.bad_proxies and total > used and max(0, total - used - len(self.bad_proxies)) == 0:
                cleared = len(self.bad_proxies)
                self.bad_proxies.clear()
            bad = len(self.bad_proxies)
        if cleared > 0:
            print(f"[WEBSHARE] [POOL-RESET] ใช้ครบทั้งพูล {total} IP แล้ว (สำรองเหลือ 0) -> ดึง Proxy ทั้งหมด ({cleared} IP) กลับมาเวียนใช้ใหม่ทันที!")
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

    MIN_BRIDGE_VERSION = 9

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
                    if total > used and bad > 0 and max(0, total - used - bad) == 0:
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


_WEBSHARE_DEVICE_ENDPOINTS = {}


def _webshare_apply_proxy(adb_cmd, device_id):
    if not _webshare_mode():
        return
    ep = _WEBSHARE_DEVICE_ENDPOINTS.get(device_id)
    if ep:
        prefix = _adb_prefix(adb_cmd, device_id)
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        for k in ("http_proxy", "https_proxy"):
            try:
                subprocess.run([*prefix, "shell", "settings", "put", "global", k, ep],
                               capture_output=True, timeout=6, check=False, **kw)
            except Exception:
                pass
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
        _WEBSHARE_DEVICE_ENDPOINTS[device_id] = endpoint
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


# หมายเหตุ: _ensure_swap_bot_running() ย้ายไปเรียกใน __main__ หลังเลือกโหมด
# (mode 1 = ExpressVPN -> เปิด / mode 2 = Proxy Webshare -> ข้าม + ฆ่าที่ค้างอยู่)


def _ip_meter_load():
    try:
        with open(_IP_METER_PATH, "r", encoding="utf-8") as f:
            return _json_ipm.load(f)
    except Exception:
        return {}


def _ip_meter_save(d):
    tmp = _IP_METER_PATH + f".{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            _json_ipm.dump(d, f)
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
    with _IP_METER_LOCK:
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
    with _IP_METER_LOCK:
        d = _ip_meter_load()
        hist = [t for t in d.get(ip, []) if t > time.time() - 48 * 3600]
        hist.append(time.time())
        d[ip] = hist
        _ip_meter_save(d)


def _ip_meter_gate():
    """เรียกก่อน login ทุกครั้ง: ถ้าชน cap -> ยิง trigger ให้ swap_bot สลับ IP แล้วรอหลุด"""
    if _webshare_mode():
        return
    if not _no_proxy_mode() and not int(globals().get("config", {}).get("ip_meter_force", 0) or 0):
        return
    ip = _current_public_ip()
    wait = _ip_meter_cap_wait(ip)
    if wait > 0:
        mins = wait / 60.0
        # ยิง trigger ให้ swap_bot สลับ IP ทันที (ดีกว่ารอ 59 นาที)
        _signal_host_vpn_rotate(f"ip-meter-cap {ip} wait={int(wait)}s")
        print(f"[IP-METER] IP {ip} ชน cap - signal swap_bot rotate + รอ {mins:.1f} นาที (หรือจน IP เปลี่ยน)")
        # รอสั้นลง: ให้โอกาส swap_bot สลับก่อน แล้วค่อยลองใหม่
        # เดิมรอทั้ง window (= 59 นาที) ตอนนี้รอแค่ 90s แล้วออก - รอบหน้า gate จะเช็ค IP ใหม่
        _real_sleep(min(wait + 5, 90))
    _ip_meter_mark(ip)


_LAST_LOGIN_T = [0.0]
def _login_pace():
    """เว้นช่วงระหว่าง login ของบอตเดียวกัน - IP เดียวยิงถี่ = เซิร์ฟมองเป็น bot แน่นอน"""
    if _webshare_mode() or not _no_proxy_mode():
        return
    try:
        gap = float(globals().get("config", {}).get("login_min_gap_sec", 45) or 0)
    except Exception:
        gap = 45.0
    wait = (_LAST_LOGIN_T[0] + gap + _random_ipm.uniform(0, gap * 0.3)) - time.time()
    if wait > 0:
        _real_sleep(wait)
    _LAST_LOGIN_T[0] = time.time()


def _pool_pick_ip(wg_dir="wg"):
    """เลือก IP จาก wg/ pool ที่ 'ใกล้ว่างสุด' (รอน้อยสุด)
    คืน (conf_path, endpoint_ip, wait_seconds). ว่างทันที wait=0.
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


class RestartTimeoutError(Exception):
    """wg_required: ต่อ VPN ไม่ขึ้น -> เด้งออกจากไฟล์นี้ (_main_loop จับแล้วปล่อยล็อก หยิบไฟล์ใหม่)
    ใช้ Exception (ไม่ใช่ BaseException แบบ login.py) เพื่อให้ except ของ _main_loop จับได้ ไม่ให้ thread ตาย"""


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
        if managed:
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir, 0, "", 0, managed_ok=True)
        else:
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir,
                            int(config.get("wg_machine", 0) or 0),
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
        if managed:
            # เครื่องที่รับไฟล์จาก server: ใช้กุญแจเดิมของเครื่อง (keypair.txt) สร้างเซิร์ฟเวอร์ใหม่ที่ยังไม่มีในเครื่อง
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir, 0, "", 0, managed_ok=True)
        else:
            wg_gen.generate(want, config.get("wg_gen_countries") or None, wg_dir,
                            int(config.get("wg_machine", 0) or 0),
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
    """ไฟล์ติดตั้งแอป WireGuard (Android) - sync กับ login.py: หาจาก central ก่อน
    ลำดับ: script_dir/wg/wireguard.apk, wg/wireguard.apk, <wg_dir>/wireguard.apk
    ไม่เจอ -> โหลดลง wg/wireguard.apk (central) ทุก sub ใช้ร่วม"""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    wg_dir = str(config.get("wg_dir", "wg"))
    candidates = [
        os.path.join(script_dir, "wg", "wireguard.apk"),
        os.path.join("wg", "wireguard.apk"),
        os.path.join(wg_dir, "wireguard.apk"),
    ]
    with _wg_apk_lock:
        for p in candidates:
            if os.path.exists(p) and os.path.getsize(p) > 1_000_000:
                return p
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
        if int(config.get("host_vpn_purge_emu_wg", 1) or 0):
            pkg = "com.wireguard.android"
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            def _purge(dev):
                try:
                    subprocess.run([adb_path, "-s", dev, "shell",
                                    f"su -c 'am broadcast -f 0x20 -p {pkg} -a {pkg}.action.SET_TUNNEL_DOWN --es tunnel wg0'"],
                                   capture_output=True, timeout=10, **kw)
                    subprocess.run([adb_path, "-s", dev, "shell", f"am force-stop {pkg}"],
                                   capture_output=True, timeout=10, **kw)
                    if int(config.get("host_vpn_uninstall_emu_wg", 1) or 0):
                        r = subprocess.run([adb_path, "-s", dev, "uninstall", pkg],
                                           capture_output=True, text=True, timeout=30, **kw)
                        out = (r.stdout or "") + (r.stderr or "")
                        if "Success" in out:
                            print(f"[NET-RESET] {dev}: ถอนแอป WireGuard ออกจากอีมูแล้ว ✓")
                except Exception:
                    pass
            _threads = []
            for d in devices:
                t = threading.Thread(target=_purge, args=(d,), daemon=True)
                t.start()
                _threads.append(t)
            for t in _threads:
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
        """ติดตั้งแอป WireGuard ลงอีมูฯ ถ้ายังไม่มี (sync กับ login.py)
        เช็ค 2 ชั้น: pm path (เร็ว ไม่พึ่ง su) -> fallback su test -d"""
        if not int(config.get("wg_enabled", 1) or 0):
            return
        got = sh(dev, f"pm path {pkg}", timeout=8)
        if "package:" in (got or "").lower():
            print(f"[WG-INSTALL] {dev}: มีแอป WireGuard อยู่แล้ว ✓")
            return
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
        """hard reset VPN state (sync กับ login.py) - ไม่ pm clear เพราะจะทำให้ apk หาย -> reinstall timeout
        รวมทุกคำสั่งเป็น script เดียว timeout 15s - ปลอดภัยถ้า adb/emulator เน่า"""
        print(f"[NET-RESET-HARD] {dev}: hard reset VPN state (keep app)...")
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
        if int(config.get("wg_hard_reset_on_start", 1) or 0):
            hard_reset_vpn(dev)
        ensure_wg_installed(dev)
        had = bool(sh(dev, "ip -o link show 2>/dev/null | grep -E ' tun[0-9]+:' || true").strip())
        if int(config.get("wg_enabled", 1) or 0) and int(config.get("wg_once", 1) or 0):
            # wg_once: VPN ต้องเปิดแช่ไว้ - ตอนเริ่มห้ามปิด tunnel ที่เปิดอยู่ ล้างแค่ proxy ค้าง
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


_MUMU_VFLAGS = ("-v", "--vmindex")
_mumu_vflag = {"ok": None}
_MUMU_MANAGER_CACHE = None


def _run_hidden(args, timeout=30):
    kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    r = subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)
    out = (r.stdout or b"").decode("utf-8", "ignore")
    if not out.strip():
        out = (r.stderr or b"").decode("utf-8", "ignore")
    return out, r.returncode


def find_mumu_manager():
    """หา path ของ MuMuManager.exe"""
    global _MUMU_MANAGER_CACHE
    if _MUMU_MANAGER_CACHE and os.path.exists(_MUMU_MANAGER_CACHE):
        return _MUMU_MANAGER_CACHE
    candidates = []
    try:
        if adb_path and str(adb_path).lower().endswith("adb.exe"):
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
    try:
        q_out, _ = _run_hidden(["wmic", "process", "where", "name like 'MuMu%'", "get", "ExecutablePath"], timeout=8)
        for line in (q_out or "").splitlines():
            line = line.strip()
            if line.lower().endswith(".exe") and os.path.exists(line):
                d = os.path.dirname(line)
                for r0 in (d, os.path.dirname(d)):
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
    return None


def mumu_list_instances():
    """รายชื่อ MuMu instance ทั้งหมด คืน list ของ {"index", "name", "running", "adb_port"}"""
    mgr = find_mumu_manager()
    if not mgr:
        return []
    data = None
    ok = _mumu_vflag.get("ok")
    flags = ((ok,) + tuple(f for f in _MUMU_VFLAGS if f != ok)) if ok else _MUMU_VFLAGS
    for flag in flags:
        try:
            out, _rc = _run_hidden([mgr, "info", flag, "all"], timeout=20)
            if "OVERVIEW:" in (out or "") and "USAGE:" in (out or ""):
                continue
            s = (out or "").strip()
            if s.startswith("{") or s.startswith("["):
                data = json.loads(s)
                _mumu_vflag["ok"] = flag
                break
        except Exception:
            continue
    if data is None:
        return []
    if isinstance(data, dict) and ("index" in data or "name" in data) and not any(k.isdigit() for k in data.keys()):
        items = {str(data.get("index", 0)): data}
    elif isinstance(data, dict):
        items = data
    elif isinstance(data, list):
        items = {str(i): v for i, v in enumerate(data) if isinstance(v, dict)}
    else:
        return []
    out_list = []
    for k, v in items.items():
        if not isinstance(v, dict):
            continue
        idx = v.get("index", k)
        try:
            idx = int(idx)
        except Exception:
            pass
        running = bool(v.get("is_process_started") or v.get("is_android_started")
                       or str(v.get("player_state", "")).lower() in ("start_finished", "starting", "running"))
        adb_p = None
        try:
            if v.get("adb_port"):
                adb_p = int(v.get("adb_port"))
        except Exception:
            adb_p = None
        out_list.append({"index": idx, "name": v.get("name") or f"MuMu-{idx}", "running": running, "adb_port": adb_p})
    return out_list


# =========================================================
# ตรวจ/ตั้งค่าความละเอียดหน้าจออีมูเลเตอร์ (default 960x540 dpi 160) - พอร์ตจาก login.py
# =========================================================
MUMU_KEEPALIVE_KEY = "app_keptlive"


def _adb_out(dev, args, timeout=15):
    kwargs = {'creationflags': 0x08000000} if os.name == 'nt' else {}
    try:
        r = subprocess.run([adb_path, "-s", dev] + args, capture_output=True,
                           text=True, timeout=timeout, **kwargs)
        return (r.stdout or "") + (r.stderr or "")
    except Exception:
        return ""


def get_device_screen(dev):
    """อ่านขนาดจอ+dpi ของเครื่องนี้ คืน dict หรือ None ถ้าอ่านไม่ได้"""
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
    """ล้าง wm size/density ที่ถูกสั่งทับไว้ ให้กลับไปใช้ค่าของ MuMu เอง"""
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


def _mumu_is_help(out):
    t = out or ""
    return ("OVERVIEW:" in t and "USAGE:" in t) or "error !!!" in t


def _mumu_vflag_order():
    ok = _mumu_vflag.get("ok")
    if ok:
        return (ok,) + tuple(f for f in _MUMU_VFLAGS if f != ok)
    return _MUMU_VFLAGS


def _mumu_run_v(mgr, subcmd, vvalue, *rest, timeout=60):
    last_out, last_rc = "", -1
    for flag in _mumu_vflag_order():
        out, rc = _run_hidden([mgr, subcmd, flag, str(vvalue), *rest], timeout=timeout)
        if not _mumu_is_help(out):
            _mumu_vflag["ok"] = flag
            return out, rc, flag
        last_out, last_rc = out, rc
    return last_out, last_rc, None


def _mumu_json(out):
    if not out:
        return None
    text = out.strip().lstrip("\ufeff").strip("\x00")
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


def _mumu_apply_kv(mgr, targets, kv, timeout=180):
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
    t = str(v if v is not None else "").strip().lower()
    if t == "":
        return None
    if t in ("1", "true", "yes", "on", "เปิด"):
        return True
    if t in ("0", "false", "no", "off", "ปิด"):
        return False
    return None


def _as_int(v):
    try:
        t = str(v if v is not None else "").strip()
        return int(float(t)) if t else None
    except Exception:
        return None


def _as_renderer(v):
    t = str(v or "").strip().lower()
    if t in ("dx", "directx", "d3d"):
        return "dx"
    if t in ("vk", "vulkan"):
        return "vk"
    return None


def mumu_display_config():
    return {
        "width": _as_int(config.get("screen_width", 960)),
        "height": _as_int(config.get("screen_height", 540)),
        "dpi": _as_int(config.get("screen_dpi", 160)),
        "fps": _as_int(config.get("mumu_fps", "")),
        "cpu": _as_int(config.get("mumu_cpu", "")),
        "ram": _as_int(config.get("mumu_ram", "")),
        "root": _as_bool(config.get("mumu_root", "")),
        "renderer": _as_renderer(config.get("mumu_renderer", "")),
        "keepalive": _as_bool(config.get("mumu_app_running", "")),
    }


def _mumu_wanted_kv(c):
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
    a, b = str(cur).strip(), str(want).strip()
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return a.lower() == b.lower()


def mumu_set_display(targets=None, restart=True):
    """ตั้งค่าจอ MuMu ตาม config (default 960x540 dpi 160)"""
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
        return res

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

    if renderer and todo_renderer:
        rdone, rerrs = _mumu_apply_kv(mgr, todo_renderer, ["-k", "renderer_mode", "-val", renderer])
        res["errors"] += ["renderer: " + e for e in rerrs]
        if rdone:
            res["changed"] += [i for i in rdone if i not in res["changed"]]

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


def _report_screen_mismatch(devices):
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


def ensure_screen_resolution(devices):
    """ตั้งค่าจอ MuMu ให้ตรง config ก่อนเริ่มงาน คืน True ถ้ามีการรีจอ"""
    if not config.get("screen_check", 1):
        return False

    if bool(config.get("screen_auto_apply_all", 1)):
        apply_display_to_all_devices(devices)

    if config.get("screen_clear_wm_override", 1):
        for dev in devices:
            cur = get_device_screen(dev)
            if cur and cur["override"]:
                reset_wm_override(dev)

    restarted = []
    try:
        r = mumu_set_display(restart=bool(config.get("screen_restart_mumu", 1)))
        restarted = r["restarted"]
    except Exception as e:
        print(f"[SCREEN] ตั้งค่า MuMu ไม่สำเร็จ: {e}")
        return False

    if not restarted:
        _report_screen_mismatch(devices)
        return False

    print(f"[SCREEN] รอจอที่รีสตาร์ท {len(restarted)} จอ บูตกลับมา...")
    time.sleep(8)
    connect_known_ports()
    wait_devices_boot(devices, timeout=int(config.get("screen_boot_wait", 180)))
    return True


def relaunch_self(reason=""):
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
            subprocess.run([adb_path, "kill-server"], capture_output=True, timeout=3)
            time.sleep(0.1)
            subprocess.run([adb_path, "start-server"], capture_output=True, timeout=3)
            time.sleep(0.5)

        # สแกนพอร์ตคี่ 5555-5755 + พอร์ต MuMu 12 (16384+32*i) + adb_port จริงจาก MuMuManager
        ports_set = set(range(5555, 5756, 2))
        for i in range(32):
            ports_set.add(16384 + 32 * i)
        try:
            for inst in mumu_list_instances():
                if inst.get("running") and inst.get("adb_port"):
                    ports_set.add(int(inst["adb_port"]))
        except Exception:
            pass
        ports = sorted(ports_set)

        print(f"\n--- [ADB] Auto-scanning {len(ports)} ports (5555-5755 odd + MuMu12) ---")
        
        connected = []
        
        def try_connect_port(port):
            """ยิงเชื่อมต่อทีละพอร์ต"""
            try:
                addr = f"127.0.0.1:{port}"
                result = subprocess.run(
                    [adb_path, "connect", addr],
                    capture_output=True, timeout=2.5, text=True
                )
                out = result.stdout.lower()
                if ("connected" in out or "already connected" in out) and "cannot" not in out:
                    return addr
            except Exception:
                pass
            return None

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
        
        needle_w = find_img.shape[1]
        needle_h = find_img.shape[0]
        result = cv2.matchTemplate(adb_img, find_img, method)
        locations = np.where(result >= threshold)
        locations = list(zip(*locations[::-1]))
        rectangles = []
        for loc in locations:
            rect = [int(loc[0]), int(loc[1]), needle_w, needle_h]
            rectangles.append(rect)
            rectangles.append(rect)
        if len(rectangles):
            rectangles, _ = cv2.groupRectangles(rectangles, groupThreshold=1, eps=1)
        points = []
        if len(rectangles):
            for (x, y, w, h) in rectangles:
                center_x = x + int(w / 2)
                center_y = y + int(h / 2)
                points.append((center_x, center_y))
        return points
    except Exception as e:
        return []

class NetworkMonitor:
    def __init__(self):
        self.last_check = time.time()
        self.check_interval = 10
        
    def check_network(self, bot, adb_img):
        current_time = time.time()
        if current_time - self.last_check >= self.check_interval:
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
            if hasattr(bot, "_handle_fixnet1_recover"):
                print(f"[{bot.device_id}] 📶 พบ fixnet1/fixnet ใน {context} -> ปิดแอพ + backup กลับ input-id + ลบ shared_prefs + ฉีด IP ใหม่ + start เกม")
                bot._handle_fixnet1_recover(f"fixnet1-{context}")
                return "fixnet1_requeue"
            print(f"[{bot.device_id}] 📶 พบปัญหาการเชื่อมต่อ (fixnet1/fixnet) ใน {context} - กำลังกด OK...")
            if hasattr(bot, "_maybe_rotate_on_net_popup"):
                bot._maybe_rotate_on_net_popup(f"fixnet-{context}")
            bot.tap(fixnet_pos[0][0], fixnet_pos[0][1])
            time.sleep(1)
        
        return None
    except Exception as e:
        print(f"[ERROR] check_critical_errors: {e}")
        return None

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
        """เร็วสุดแต่ไม่ให้ offline: แคปจอ timeout -> ชะลอ adb_backoff_delay วิ นาน adb_backoff_sec วิ แล้วกลับมาเร็วเอง"""
        t = getattr(self, "_adb_slow_until", 0)
        return float(config.get("adb_backoff_delay", 1.0)) if time.time() < t else 0.0

    def __init__(self, device_id, args=None):
        threading.Thread.__init__(self)
        self.device_id = device_id
        self.args = args # Store command line args
        self.daemon = True
        
        def update_gui_status(self, step, status="working"):
            ui_stats.update_device(self.device_id, {'step': step, 'status': status})
        self.update_gui_status = update_gui_status.__get__(self, RangerGearBot)
        
        # 1. Initialize attributes with defaults (CRITICAL Fix: prevents missing attribute errors)
        self.characters = []
        self.ranger_files = []
        self.ranger_image_mapping = {}
        self.gear_names = {}
        self.weapon_names = {}
        self.ocr_region = {"x": 463, "y": 153, "w": 397, "h": 321}
        self.current_original_filename = None
        
        # 2. Determine initial modes and load values
        self.do_ranger = config.get("find_ranger", 0) or config.get("find_all", 1)
        self.do_gear = config.get("find_gear", 0) or config.get("find_all", 1)
        print(f"[{self.device_id}] Mode - Ranger: {self.do_ranger}, Gear: {self.do_gear}")
        
        # Unique filename for this thread
        safe_dev = device_id.replace(":", "_")
        self.filename = os.path.join(tempfile.gettempdir(), f"screen-{safe_dev}.png")
        self.first_loop_done = not config.get("first_loop", True)
        
        # Load values from config regardless of current mode to allow switching
        if config.get("custommode") == 1:
            custom_data = config.get("custom", {})
            self.characters = custom_data.get("characters", [])
        else:
            self.characters = config.get("characters", [])
        
        self.ranger_image_mapping = config.get("ranger_images", {})
        ranger_folder = os.path.normpath(os.path.join("img", "ranger"))
        if os.path.exists(ranger_folder):
            for f in sorted(os.listdir(ranger_folder)):
                if f.lower().endswith((".png", ".bmp")):
                    self.ranger_files.append(f"ranger/{f}")
        
        self.gear_names = config.get("gearname", {})
        self.weapon_names = config.get("weaponname", {})
        self.ocr_region = config.get("ocr_region", self.ocr_region)
        
        # Checkpoint and confirmation images; popup branch handles missing LG templates with fixed taps.
        self.seq1 = ['icon.png', 'apple.png', '@check-l1.png', 'check-l4.png', 'check-ok1.png']
        self.seq2 = ['check-gusetid.png', 'check-gusetid1.png', '@check-l1.png', 'check-l4.png', 'check-ok1.png', 'check-ok2.png', 'check-ok3.png', 'check-ok4.png']
        
        self.adb_cmd = adb_path
        self._screen = None
        self._screen_color = None
        self._screen_raw_png = None  # raw PNG bytes for lazy color decode (fallback path)
        self._screen_rgba = None     # raw RGBA frame for lazy color decode (fast path)
        self._template_cache = {}
        self._black_start_time = None
        self._fixnetv3_count = 0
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
        self._cap_lock = threading.Lock()
        self._hung_restarting = False
        self._cap_timeouts = 0

        # Start background monitor thread
        self.monitor_thread = threading.Thread(target=self._popup_monitor_loop, daemon=True)
        self.monitor_thread.start()

    # รูปไก่บี้ทุกแบบ - เพิ่มตัวใหม่ที่นี่ที่เดียว ทุกจุดที่เช็คใช้ลิสต์นี้ร่วมกัน
    KAIBY_IMAGES = ("img/kaiby.png", "img/kaiby1.png", "img/kaiby2.bmp")

    def find_kaiby(self, similarity=0.95):
        """คืนชื่อรูปไก่บี้ตัวแรกที่เจอบนจอที่จับไว้ (None = ไม่เจอ)"""
        for path in self.KAIBY_IMAGES:
            if self.exists_in_cache(path, similarity=similarity):
                return os.path.basename(path)
        return None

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
    NET_POPUPS = ("img/fixnet-tiket.png", "img/fixnet1.png", "img/fixnet.png",   # ตัวแรก = รูปจาก bot-tiket
                  "img/fixplay.png")   # PLAY: เช็คตลอดเหมือน fixnet (ทุกครั้งที่จับจอ + monitor เบื้องหลัง กดซ้ำจนหาย)
    NET_POPUP_LIMIT = 10   # กดครบเท่านี้แล้วยังไม่หาย = เด้งแอปใหม่ ดีกว่าค้างรอเฉย ๆ
    # ป๊อปอัพเน็ตที่กดปิดแล้วมีหน้าต่างต่อท้ายให้กดอีกที: ชื่อรูปที่กด -> (รูปปุ่มต่อท้าย, รอสูงสุดกี่วิ)
    NET_FOLLOWUP = {"fixplay.png": ("img/check-ok1.png", 120)}   # กด PLAY แล้วต้องรอกด OK ต่อ

    def _match_score(self, template_path):
        """คะแนน match สูงสุดของรูปบนจอล่าสุด (0-1) - ไว้บอกใน log ว่า 'เกือบเจอ' หรือ 'ไม่เจอเลย'"""
        try:
            tmpl = self._get_template(template_path)
            if self._screen is None or tmpl is None:
                return 0.0
            th, tw = tmpl.shape[:2]
            if self._screen.shape[0] < th or self._screen.shape[1] < tw:
                return 0.0
            res = cv2.matchTemplate(self._screen, tmpl, cv2.TM_CCOEFF_NORMED)
            return float(cv2.minMaxLoc(res)[1])
        except Exception:
            return 0.0

    def _save_debug_screen(self, reason):
        """เก็บภาพจอล่าสุดไว้ดูว่าค้าง/หาไม่เจออยู่หน้าไหน (โฟลเดอร์ debug-timeout/)"""
        if not int(config.get("debug_screens", 0) or 0):
            return None   # ปิดไว้: 15 จอเขียนภาพลงดิสก์บ่อยเกิน เปลืองดิสก์+เวลา (เปิดด้วย "debug_screens": 1)
        screen = getattr(self, "_screen_color", None)
        if screen is None:
            return None
        try:
            folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "debug-timeout")
            os.makedirs(folder, exist_ok=True)
            name = f"{self.device_id.replace(':', '_')}_{time.strftime('%Y%m%d-%H%M%S')}_{reason}.png"
            cv2.imwrite(os.path.join(folder, name), screen)
            return os.path.join("debug-timeout", name)
        except Exception:
            return None

    # template ทุกรูปใน img/ ถูกตัดมาจากจอ 960x540 (เหมือน bot-tiket ที่บังคับ "ต้องเป็น 960x540")
    # เครื่องไหนตั้งความละเอียดอื่น ปุ่มบนจอจะใหญ่/เล็กกว่ารูป -> matchTemplate หาไม่เจอทั้งไฟล์
    BASE_W, BASE_H = 960, 540

    def _normalize_frame(self):
        """ย่อ/ขยายเฟรมให้เป็น 960x540 เสมอ แล้วจำอัตราส่วนไว้สเกลจุดกดกลับเป็นพิกัดจริง"""
        self._screen_ts = time.time()   # เวลาที่ได้เฟรมล่าสุด (monitor ใช้ดูว่าเฟรมค้างไหม)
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

    # สเกลที่ monitor เบื้องหลังลองไล่ (เผื่อเกมวาด UI ใหญ่/เล็กกว่ารูปที่ตัดไว้ แม้จอจะ 960x540)
    # ไล่ถี่ขึ้น: เอารูป RETRY 3 เวอร์ชันมา match กันเอง สเกลเพี้ยนแค่ 5% คะแนนก็ตกเหลือ ~0.80 พอดีเกณฑ์แล้ว
    # ชุดเดิมกระโดดจาก 1.0 ไป 1.33 เลย เครื่องที่วาด UI ใหญ่กว่ารูป 10-25% จึงพลาดทุกสเกลแบบเงียบ ๆ (fixnet ไม่กด)
    NET_SCALES = (1.0, 1.1, 0.9, 1.2, 1.25, 0.8, 1.33, 1.4, 0.75, 1.5, 0.67, 0.6, 1.67, 2.0, 0.5)
    NET_SIM_GREEN = 0.65   # ปุ่มใน NET_POPUPS เป็นปุ่มเขียวสดทั้งหมด: จุดที่เจอเป็นสีเขียวจริง (เช็คจากภาพสี) ยอมรับคะแนนต่ำลงได้
    NET_NEAR_MISS = 0.68   # คะแนนตั้งแต่นี้แต่ไม่ถึงเกณฑ์ = "เกือบเจอ" -> log + เก็บภาพไว้ให้ดู (ไม่กด)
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

    NET_RETRY_ROUNDS = 25   # กดซ้ำสูงสุดต่อรอบ (ห่างกัน ~1.2 วิ = ราว 30 วิ) ก่อนปล่อยให้รอบถัดไปลองต่อ

    def _clear_net_popup_loop(self, first_hit):
        """กดป๊อปอัพเน็ตซ้ำ ๆ จนกว่าจะหายไปจากจอ (เน็ตสะดุด RETRY ครั้งเดียวมักไม่พอ)

        เรียกหลังจากกดครั้งแรกไปแล้ว: รอ -> จับจอใหม่ -> ยังเห็นอยู่ก็กดอีก วนจนหาย
        หรือครบ NET_RETRY_ROUNDS แล้วปล่อย (monitor เบื้องหลังจะเก็บต่อ / เกิน limit จะเด้งแอป)
        """
        rounds = 1
        while rounds < self.NET_RETRY_ROUNDS:
            if getattr(self, "_need_restart", False) or getattr(self, "_fixnet1_requeued", False):
                return False
            sleep(2.0)
            if getattr(self, "_need_restart", False) or getattr(self, "_fixnet1_requeued", False):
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
                    self._net_followup(first_hit)   # เช่น PLAY หายแล้วต้องรอกด OK ต่อ (NET_FOLLOWUP)
                return not getattr(self, "_need_restart", False)
            rounds += 1
        print(f"[{self.device_id}] [NET] กด {first_hit} ไป {rounds} ครั้งแล้วยังไม่หาย (เน็ตยังไม่กลับมา) - ปล่อยให้รอบถัดไปลองต่อ")
        return False

    def _net_followup(self, first_hit):
        """ป๊อปอัพเน็ตบางตัวกดปิดแล้วมีหน้าต่างต่อท้ายให้กดอีกที (PLAY -> OK) ดู NET_FOLLOWUP

        เรียกหลังจาก _clear_net_popup_loop เห็นว่าป๊อปอัพหายแล้ว: จับจอวนรอจนเจอปุ่มต่อท้าย
        แล้วกดผ่าน adb ตรง ๆ (เหมือนป๊อปอัพเน็ตตัวอื่น) ระหว่างรอถ้าป๊อปอัพเน็ตเด้งกลับมา
        (PLAY อีกรอบ / RETRY) ก็กดให้เลย รอจนหมดเวลาแล้วยังไม่เจอก็ปล่อยผ่านให้บอททำงานต่อ
        ผู้เรียกทุกทางถือ _in_net_check อยู่แล้ว _raw_capture ข้างในจึงไม่วนกลับมาเช็คเน็ตซ้อน
        """
        spec = self.NET_FOLLOWUP.get(first_hit)
        if not spec:
            return False
        target, wait_sec = spec
        name = os.path.basename(target)
        print(f"[{self.device_id}] [NET] {first_hit} หายแล้ว -> รอกด {name} ต่อ (สูงสุด {wait_sec} วิ)")
        deadline = time.time() + wait_sec
        while time.time() < deadline and getattr(self, "_running", True):
            try:
                self._raw_capture()
            except Exception:
                pass
            scr = self._screen
            if scr is not None:
                b = self._best_match(scr, target, 0.8, (getattr(self, "_net_scale", 1.0),))
                if b:
                    score, cx, cy, _ = b
                    self._adb_tap(cx, cy)
                    print(f"[{self.device_id}] [NET] พบ {name} หลัง {first_hit} (score {score:.2f}) -> adb tap ({cx}, {cy})")
                    sleep(1)
                    try:
                        self._raw_capture()   # คืนภาพล่าสุดให้ผู้เรียก
                    except Exception:
                        pass
                    return True
                # ป๊อปอัพเน็ตเด้งกลับมาระหว่างรอ (PLAY อีกรอบ / RETRY) -> กดให้เลย ไม่ต้องรอรอบถัดไป
                self._netpopup_last_click = 0
                self._dismiss_net_popup(scr)
            sleep(1)
        print(f"[{self.device_id}] [NET] รอ {name} หลัง {first_hit} จนหมดเวลา {wait_sec} วิ แล้วไม่เจอ - ทำงานต่อ")
        return False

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

    def _log_net_near_miss(self, score, path, sc):
        """เห็นป๊อปอัพเน็ตแบบ "เกือบเจอ" (คะแนนไม่ถึงเกณฑ์) - บอกใน log ทุก 30 วิ + เก็บภาพทุก 5 นาที

        ไว้ไล่จาก log ได้เลยว่ารูปตัดไม่ตรง/สเกลไม่ตรงกับเครื่องนั้น โดยไม่ต้องไปนั่งเฝ้าหน้าจอ
        """
        now = time.time()
        if now - getattr(self, "_net_near_logged", 0) < 30:
            return
        self._net_near_logged = now
        shot = None
        if now - getattr(self, "_net_near_shot", 0) > 300:
            self._net_near_shot = now
            shot = self._save_debug_screen("net-nearmiss")
        print(f"[{self.device_id}] [NET] เกือบเจอ {os.path.basename(path)} (score {score:.2f} ที่สเกล x{sc:.2f} / "
              f"ต้องการ 0.80 หรือ {self.NET_SIM_GREEN:.2f}+ปุ่มเขียว) ไม่กด - รูปอาจตัดไม่ตรงกับเครื่องนี้"
              + (f" เก็บภาพไว้ที่ {shot}" if shot else ""))

    def _dismiss_net_popup(self, screen, similarity=0.8, scales=None):
        """หาป๊อปอัพเน็ต (RETRY / PLAY / network-OK) บนจอที่ให้มาแล้วกดปิด - คืนชื่อรูปที่กด หรือ None

        กดด้วย adb input tap ตรง ๆ เสมอ (ไม่ผ่าน minitouch) เหมือน bot-tiket
        scales=None       -> ใช้สเกลที่เคยเจอ (เริ่ม 1.0) ราคาถูก เรียกได้ทุกครั้งที่จับจอ
        scales=NET_SCALES -> ไล่ทุกสเกล (monitor เบื้องหลังใช้) เจอสเกลไหนจำไว้ให้รอบต่อไป
        คะแนนไม่ถึง similarity แต่ >= NET_SIM_GREEN และกรอบนั้นเป็นปุ่มเขียวจริง -> นับว่าเจอ (ทนรูปเพี้ยนเล็กน้อย)
        ไม่ถึงทั้งคู่แต่ >= NET_NEAR_MISS ตอนไล่หลายสเกล -> log "เกือบเจอ" + เก็บภาพ ให้ไล่สาเหตุจาก log ได้
        """
        if screen is None:
            return None
        if scales is None:
            scales = (getattr(self, "_net_scale", 1.0),)
        hit = None    # (score, path_to_report, cx, cy, scale)
        near = None   # (score, path, scale) ดีสุดที่ยังไม่ถึงเกณฑ์
        for path in self._net_popup_paths():
            b = self._best_match_any(screen, path, scales)
            if not b:
                continue
            score, cx, cy, sc, tw, th = b
            if score >= similarity or (score >= self.NET_SIM_GREEN and self._is_green_button(cx, cy, tw, th)):
                if hit is None or score > hit[0]:
                    hit = (score, path, cx, cy, sc)
            elif score >= self.NET_NEAR_MISS and (near is None or score > near[0]):
                near = (score, path, sc)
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
            if near is not None and len(scales) > 1:   # log เฉพาะตอนกวาดหลายสเกล (monitor) ไม่ให้ท่วมทุกเฟรม
                self._log_net_near_miss(*near)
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
        # fixnet1 / fixnet / fixnet-tiket: ปิดแอพ -> backup กลับ input-id -> ลบ shared_prefs ทั้งโฟลเดอร์ -> ฉีด IP ใหม่ -> start เกม
        if os.path.basename(path) in ("fixnet1.png", "fixnet.png", "fixnet-tiket.png"):
            if self._handle_fixnet1_recover(os.path.basename(path)):
                return os.path.basename(path)
        # fixnet1 บนจอที่ต่อ VPN -> ไม่กด RETRY: ปิดเกม + เปลี่ยน IP ทันที + เปิดเกมใหม่ (config "wg_fixnet1_switch")
        if (os.path.basename(path) in ("fixnet1.png", "fixnet.png") and int(config.get("wg_fixnet1_switch", 1) or 0)
                and self._wg_request_net_recover("fixnet1", switch_now=True)):
            return os.path.basename(path)
        # จงใจไม่ให้การกดนี้นับเป็น activity (เหมือน bot-tiket): ถ้าเน็ตหลุดวนไม่จบ
        # ตัวจับเวลากันค้าง 500 วิ จะได้ยังทำงานและเด้งไปไฟล์ถัดไปเอง
        if self._maybe_rotate_on_net_popup("fixnet"):
            if getattr(self, "_need_restart", False):
                return os.path.basename(path)
            sleep(0.25)
        self._adb_tap(cx, cy)
        print(f"[{self.device_id}] [NET] พบ {os.path.basename(path)} (score {score:.2f}, x{sc:.2f}) -> adb tap ทันที ({cx}, {cy})")
        return os.path.basename(path)
    def _popup_monitor_loop(self):
        """Background thread to monitor fixnetv3.png - reuses main thread's screen to save CPU"""
        while self._running:
            self._log_pos_cache()
            try:
                if getattr(self, "_pause_monitor_cap", False):
                    time.sleep(1.5)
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
                                if hit in ("fixnet1.png", "fixnet.png", "fixnet-tiket.png") or getattr(self, "_fixnet1_requeued", False):
                                    hit = None
                                else:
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
                        time.sleep(3)
                        continue
                    elif not skipped and getattr(self, "_netpopup_count", 0):
                        if time.time() - getattr(self, "_netpopup_last_seen_ts", 0.0) > 25.0:
                            self._netpopup_count = 0

                    tmpl = self._get_template("img/fixnetv3.png")
                    if tmpl is not None:
                        res = cv2.matchTemplate(mon_screen, tmpl, cv2.TM_CCOEFF_NORMED)
                        _, max_val, _, _ = cv2.minMaxLoc(res)
                        
                        if max_val >= 0.8:
                            self._fixnetv3_count += 1
                            print(f"[{self.device_id}] [MONITOR] fixnetv3.png detected (#{self._fixnetv3_count})! Tapping (472, 361)...")
                            if self._maybe_rotate_on_net_popup("fixnetv3"):
                                if getattr(self, "_need_restart", False):
                                    continue
                                time.sleep(0.25)
                            self._adb_tap(472, 361)   # ป๊อปอัพเน็ต: กดผ่าน adb ตรง ๆ เหมือน bot-tiket
                            
                            if self._fixnetv3_count >= 8:
                                print(f"[{self.device_id}] [MONITOR] fixnetv3.png persists after 8 clicks! Force-stopping app...")
                                self._need_restart = True
                                self._need_tproxy_repair = True
                                self._proxy_had_fail = True
                                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                                self._fixnetv3_count = 0
                        else:
                            if self._fixnetv3_count > 0:
                                self._fixnetv3_count = 0
                
            except Exception:
                pass
            time.sleep(3)  # Check every 3 seconds (lighter than 2.5)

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

        # Sub-folder round-robin: sync กับ login.py - ล็อก sub เดียวต่อรอบ
        # fixnet1 -> _wg_failover ขยับ _wg_sub_idx -> รอบหน้าไป sub ถัดไป
        if int(config.get("wg_sub_round_robin", 1) or 0) and confs:
            subs = []
            for c in confs:
                bn = os.path.basename(c)
                parts = bn.split("__")
                if len(parts) >= 4 and parts[0] == "wg":
                    sub = "__".join(parts[:3])
                    if sub not in subs:
                        subs.append(sub)
            if len(subs) >= 2:
                subs.sort()
                cur_idx = getattr(self, "_wg_sub_idx", None)
                if cur_idx is None:
                    try:
                        port = int(self.device_id.rsplit(":", 1)[1])
                        cur_idx = ((port - 16384) // 32) % len(subs) if port >= 16384 else 0
                    except Exception:
                        cur_idx = sum(map(ord, self.device_id)) % len(subs)
                    self._wg_sub_idx = cur_idx
                cur_sub = subs[cur_idx % len(subs)]
                filtered = [c for c in confs if os.path.basename(c).startswith(cur_sub + "__")]
                if filtered:
                    confs = filtered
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

    def _wg_after_refresh(self):
        """wg_after_login: กด refresh แล้ว -> ต่อ VPN ตรงนี้เลย (ส่งไฟล์/เปิดเกมไปด้วยเน็ตปกติแล้ว)"""
        if int(config.get("use_host_vpn", 0) or 0):
            return   # host VPN mode: VPN อยู่นอกอีมูฯ ไม่แตะ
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

    # cache: จอไหน clear WG ไปแล้วรอบนี้ - ไม่ต้องทำซ้ำทุกไฟล์ (รีสตาร์ท process ค่อยทำใหม่)
    _WG_CLEARED_DEVICES = set()

    def _force_kill_wg_on_emu(self):
        """KILL_VPN mode: clear WireGuard บน emulator เด็ดขาด ครั้งเดียวต่อ process
        - ฆ่าแอป WireGuard (force-stop)
        - disable tunnel ทั้งหมด (set-tunnel-down ทุก tunnel)
        - clear app data (ลบ tunnel config หมด)
        - ใช้ตอน user ย้ายไป ExpressVPN บน Windows แทน -> ไม่ต้องมี VPN บน emulator"""
        dev = self.device_id
        if dev in self._WG_CLEARED_DEVICES:
            return   # ทำครบแล้ว ไม่ต้องทำซ้ำ
        try:
            print(f"[{dev}] [WG-CLEAR] kill WireGuard + clear all tunnels (KILL_VPN mode)")
            # 1) kill WG app
            try:
                self.adb_shell(f"su -c 'am force-stop {self.WG_PKG}'", timeout=10)
                self.adb_shell(f"am force-stop {self.WG_PKG}", timeout=10)
            except Exception:
                pass
            # 2) set all possible tunnels down (broadcast)
            for tun in (self.WG_TUNNEL, "lgr", "default"):
                try:
                    self.adb_shell(f"su -c 'am broadcast -f 0x20 -p {self.WG_PKG} "
                                   f"-a {self.WG_PKG}.action.SET_TUNNEL_DOWN --es tunnel {tun}'",
                                   timeout=10)
                except Exception:
                    pass
            # 3) clear WG app data - ลบ tunnel config หมด (ต้อง login ใหม่ถ้ากลับมาใช้)
            try:
                self.adb_shell(f"pm clear {self.WG_PKG}", timeout=15)
            except Exception:
                pass
            self._WG_CLEARED_DEVICES.add(dev)
            print(f"[{dev}] [WG-CLEAR] done - ExpressVPN บน Windows จะคุม IP แทน")
        except Exception as e:
            print(f"[{dev}] [WG-CLEAR] error (non-fatal): {e}")

    def _wg_down(self):
        """ปิด VPN ของจอนี้ "สนิท" ก่อนส่งไฟล์/เปิดเกม ให้ออกเน็ตด้วย IP ปกติ

        ทำทุกครั้ง (ไม่ใช่เฉพาะตอนเห็น tun): สั่งปิด tunnel -> ฆ่าแอป WireGuard ->
        รอจน Android ไม่มี VPN ค้าง -> รอจนออกเน็ตได้จริง (ping) -> พักให้เน็ตนิ่ง แล้วค่อยไปต่อ
        """
        if int(config.get("use_host_vpn", 0) or 0):
            return None   # host VPN mode: VPN อยู่นอกอีมูฯ ไม่แตะ
        if int(config.get("wg_lock", 1) or 0):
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

    def _wg_request_net_recover(self, where, switch_now=False):
        """เจอ Unstable network (fixnetv3) บนจอที่ต่อ VPN อยู่ -> ทำทันทีตรงนี้ (ไม่ต้องรอลูปล็อกอิน):
        ปิดเกม -> ปิด VPN สนิท -> เปิด VPN ใหม่ -> เปิดเกมใหม่
        ไม่ล้าง shared_prefs (ไฟล์บัญชีที่ส่งเข้าไปยังอยู่ เปิดเกมแล้วเป็นไอดีเดิม)
        คืน True = จัดการแล้ว (ไม่ต้องกด RETRY) ; จอที่ไม่ได้ต่อ VPN / ครบโควตา -> False (กด RETRY แบบเดิม)"""
        if int(config.get("wg_lock", 1) or 0):
            return False   # wg_lock: ไม่ปิด/สลับ VPN ตอนเน็ตหลุด -> กด RETRY แบบเดิม
        if not int(config.get("wg_enabled", 1) or 0):
            return False
        if int(config.get("wg_once", 1) or 0):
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
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "start", "-n", "com.linecorp.LGRGS/com.linecorp.common.activity.LineActivity"], timeout=15)
                    self.last_activity_time = time.time()
                    _real_sleep(3)
                    return True
                except Exception as e:
                    print(f"[{self.device_id}] [WG] ปิดแอปเข้าใหม่ไม่สำเร็จ: {e}")
                    return False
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
            print(f"[{self.device_id}] [WG] เจอ Unstable network ({where}) - ปิดเกม + ปิด/เปิด VPN ใหม่ + เปิดเกมใหม่ "
                  f"(ครั้งที่ {n + 1})")
            self.last_activity_time = time.time()
            self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
            self._wg_down()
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
                          "com.linecorp.LGRGS/com.linecorp.common.activity.LineActivity"], timeout=15)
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

    def _wg_strike(self, reason, now_switch=False):
        """จอนี้เข้าเกมไม่ได้บนเซิร์ฟเวอร์ VPN ปัจจุบัน 1 ครั้ง (Unstable network / fixid ครบ / LINE GAME ค้าง /
        จอดำ / login failed) - ครบ wg_failover_after (2) ครั้งบนเซิร์ฟเวอร์เดิม -> เลิกใช้ แล้วจองเซิร์ฟเวอร์อื่น
        (มีผลตอนเปิดเกมครั้งถัดไป: open_app จะต่อ VPN ตัวใหม่ให้เอง) ; คืน True = สลับแล้ว"""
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
        self._block_evidence(reason, cur)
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
        api = HTTP code จากเซิร์ฟเวอร์เกมผ่านเน็ตของจอนี้: 401 = IP ใช้ได้ปกติ / 403,429,000 = IP โดน block หรือเน็ตไม่ออก"""
        if not int(config.get("block_log", 1) or 0):
            return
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
        except Exception as e:
            print(f"[{self.device_id}] [BLOCK] เก็บหลักฐานไม่ได้: {e}")

    def _wg_ok(self):
        """ล็อกอินผ่านบนเซิร์ฟเวอร์นี้ -> ล้างตัวนับ (นับเฉพาะครั้งที่ล้มติดกัน) + ยึด IP ไว้ถาวร"""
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
        if _no_proxy_mode():
            return None   # KILL_VPN: ไม่มี WG ให้ failover
        if int(config.get("wg_lock", 1) or 0):
            return None   # wg_lock: ไม่สลับเซิร์ฟเวอร์
        # clear sticky lock - IP ที่เคยยึดไว้ตอน login success ตอนนี้ fail -> ปล่อยให้สลับได้
        if getattr(self, "_wg_stuck_conf", None) == conf:
            print(f"[{self.device_id}] [WG] ปลดล็อก IP ({os.path.basename(conf)}) - จะหาใหม่")
            self._wg_stuck_conf = None
        # sub-folder round-robin: ขยับ sub -> รอบหน้าไป sub ถัดไป (sync กับ login.py)
        if int(config.get("wg_sub_round_robin", 1) or 0):
            cur_idx = getattr(self, "_wg_sub_idx", 0)
            self._wg_sub_idx = cur_idx + 1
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
        low = [l.strip().lower() for l in lines]
        out = []
        section = ""
        for l in lines:
            s = l.strip().lower()
            if s.startswith("[") and section == "[interface]" and apps and not any(x.startswith("includedapplications") for x in low):
                out.append(f"IncludedApplications = {apps}")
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
        if _no_proxy_mode():
            self._wg_off = True
            return   # KILL_VPN_HARDCODED / no_proxy_mode: ใช้เน็ตเครื่อง/exness VPN - ไม่ต่อ WG ในอีมูฯ
        if int(config.get("use_host_vpn", 0) or 0):
            self._wg_off = True
            return   # host VPN mode: VPN อยู่นอกอีมูฯ ไม่ต่อใน
        if not int(config.get("wg_enabled", 1) or 0) or getattr(self, "_wg_off", False):
            return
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
        if _no_proxy_mode():
            # KILL_VPN / no_proxy_mode: ใช้ IP เครื่องตรง ๆ - ip_meter_gate กัน cap + login_pace jitter
            _ip_meter_gate()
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
                self.__dict__.setdefault("_wg_bad", set()).add(_c)
                self._wg_rand_conf = None
                # sub-round-robin: VPN ไม่ขึ้น 2 รอบ -> ขยับ sub-pool
                if int(config.get("wg_sub_round_robin", 1) or 0) and n >= 2:
                    cur_idx = getattr(self, "_wg_sub_idx", 0)
                    self._wg_sub_idx = cur_idx + 1
                    print(f"[{self.device_id}] [WG] VPN ไม่ขึ้น {n} รอบ -> สลับ sub-pool (idx {self._wg_sub_idx})")
            else:
                self._wg_bad = set()        # ให้วนกลับไปลองทุกเซิร์ฟเวอร์ได้อีก
            _real_sleep(5)
        print(f"[{self.device_id}] [WG] ต่อ VPN ไม่ขึ้น {tries} รอบ - รีสตาร์ทไฟล์นี้แทนการเข้าเกมด้วยเน็ตบ้าน")
        raise RestartTimeoutError("wg_required: VPN not up")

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
            # อนุญาตสร้าง VPN ล่วงหน้า (ไม่ต้องกดยืนยันบนจอ)
            f"cmd appops set {pkg} ACTIVATE_VPN allow",
            # Android 12 ห้ามแอปเปิด VpnService จากเบื้องหลัง -> ใส่ไว้ในรายการยกเว้นประหยัดแบต (ทดสอบบน MuMu แล้วผ่าน)
            f"cmd deviceidle whitelist +{pkg}",
            # สั่งเปิด tunnel เป็น root (ผ่านสิทธิ์ CONTROL_TUNNELS) ; -f 0x20 = ส่งถึงแอปที่ถูก force-stop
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

    def _handle_fixnet1_recover(self, where="fixnet1"):
        """เมื่อติด fixnet1:
        1. ปิดแอพ (force-stop + killall)
        2. backup _LINE_COCOS_PREF_KEY.xml กลับไปใส่ input-id/<ชื่อเดิม> ก่อนลบ
        3. ลบโฟลเดอร์ /data/data/com.linecorp.LGRGS/shared_prefs ทั้งโฟลเดอร์
        4. ฉีด IP ใหม่เข้าไป (Webshare / Host VPN / WG VPN)
        5. start เกมใหม่ และตั้ง flag _fixnet1_requeued เพื่อคืนไฟล์เข้าคิว
        """
        lock = self.__dict__.setdefault("_fixnet1_recover_lock", threading.Lock())
        if not lock.acquire(blocking=False):
            return True
        if getattr(self, "_fixnet1_requeued", False):
            lock.release()
            return True

        prev_pause = getattr(self, "_pause_monitor_cap", False)
        self._pause_monitor_cap = True
        try:
            print(f"[{self.device_id}] [FIXNET1] พบ {where} -> เริ่มขั้นตอนกู้คืน (ปิดแอพ -> backup -> ลบ shared_prefs -> ฉีด IP ใหม่ -> start เกม)")
            self.last_activity_time = time.time()

            # 1. ปิดแอพก่อน
            try:
                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"], timeout=10)
            except Exception as e:
                print(f"[{self.device_id}] [FIXNET1] force-stop warn: {e}")
            try:
                self.adb_shell("su -c 'killall -9 com.linecorp.LGRGS 2>/dev/null || true'", timeout=10)
            except Exception:
                pass
            _real_sleep(0.5)

            # 2. Backup _LINE_COCOS_PREF_KEY.xml กลับ input-id ชื่อเดิมก่อนลบ
            orig_name = getattr(self, "current_original_filename", None)
            orig_xml_path = getattr(self, "current_xml_path", None)
            if orig_name:
                try:
                    script_dir = os.path.dirname(os.path.abspath(__file__))
                    input_dir = os.path.join(script_dir, "input-id")
                    os.makedirs(input_dir, exist_ok=True)
                    dest_path = os.path.join(input_dir, orig_name)
                    source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
                    temp_path = f"/data/local/tmp/fixnet1_bak_{self.device_id.replace(':', '_')}.xml"
                    self.adb_shell(f"su -c 'cp {source_path} {temp_path} && chmod 666 {temp_path}'", timeout=15)
                    subprocess.run([self.adb_cmd, "-s", self.device_id, "pull", temp_path, dest_path],
                                   capture_output=True, timeout=15)
                    self.adb_shell(f"su -c 'rm -f {temp_path}'", timeout=10)
                    if os.path.exists(dest_path) and os.path.getsize(dest_path) > 0:
                        print(f"[{self.device_id}] [FIXNET1] 💾 Backup กลับ input-id สำเร็จ: {dest_path}")
                        if orig_xml_path and os.path.abspath(orig_xml_path) != os.path.abspath(dest_path) and os.path.exists(orig_xml_path):
                            try:
                                os.remove(orig_xml_path)
                            except OSError:
                                pass
                    else:
                        print(f"[{self.device_id}] [FIXNET1] ⚠️ Backup กลับ input-id ไม่พบไฟล์ต้นทางบนเครื่อง (คงไฟล์เดิมในคิวไว้)")
                except Exception as e:
                    print(f"[{self.device_id}] [FIXNET1] ⚠️ Backup error: {e}")

            # 3. ลบทั้งโฟลเดอร์ /data/data/com.linecorp.LGRGS/shared_prefs + ยืนยันผลจริง
            try:
                _sp = "/data/data/com.linecorp.LGRGS/shared_prefs"
                self.adb_shell(f"su -c 'rm -rf {_sp}'", timeout=15)
                _chk = self.adb_shell(f"su -c '[ -d {_sp} ] && echo EXISTS || echo DELETED'", timeout=10)
                _chk_txt = (_chk.stdout or b"").decode("utf-8", "ignore").strip()
                if "EXISTS" in _chk_txt:
                    self.adb_shell(f"su -c 'rm -rf {_sp}/* {_sp}/.* 2>/dev/null; rmdir {_sp} 2>/dev/null || rm -rf {_sp}'", timeout=15)
                    _chk2 = self.adb_shell(f"su -c '[ -d {_sp} ] && echo EXISTS || echo DELETED'", timeout=10)
                    _chk_txt = (_chk2.stdout or b"").decode("utf-8", "ignore").strip()
                print(f"[{self.device_id}] [FIXNET1] 🗑️ ลบโฟลเดอร์ {_sp} แล้ว (status={_chk_txt or 'OK'})")
            except Exception as e:
                print(f"[{self.device_id}] [FIXNET1] ⚠️ ลบ shared_prefs error: {e}")

            # 4. ฉีด IP ใหม่เข้าไป
            try:
                _emu_clear_proxy(self.adb_cmd, self.device_id)
            except Exception:
                pass
            if not _direct_game_only():
                has_ws = _webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))
                if has_ws:
                    self._proxy_verified_ok = False
                    self._proxy_had_fail = False
                    self._net_last_rot_ts = time.time()
                    _webshare_reset_and_reinject_device(
                        self.adb_cmd, self.device_id,
                        rotate_reason=f"alert2-clear {self.device_id}",
                        clear_app_cache=True,
                    )
                elif int(config.get("use_host_vpn", 0) or 0):
                    _signal_host_vpn_rotate(f"fixnet1 {self.device_id}", device_id=self.device_id)
                    _real_sleep(2.0)
                elif not _no_proxy_mode() and int(config.get("wg_enabled", 0) or 0) and getattr(self, "_wg_conf_applied", None):
                    try:
                        self._wg_down(force=True)
                        cur = getattr(self, "_wg_last_conf", None)
                        if cur:
                            self.__dict__.setdefault("_wg_bad", set()).add(cur)
                            self._wg_conf_written = None
                        self._wg_must_be_up()
                    except Exception as e:
                        print(f"[{self.device_id}] [FIXNET1] ⚠️ สลับ WG VPN ไม่สำเร็จ: {e}")
                else:
                    _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)

            # 5. Start เกมใหม่
            try:
                self.adb_run([
                    self.adb_cmd, "-s", self.device_id, "shell",
                    "am", "start", "-S", "-n",
                    "com.linecorp.LGRGS/com.linecorp.common.activity.LineActivity"
                ], timeout=15)
                self.last_activity_time = time.time()
                print(f"[{self.device_id}] [FIXNET1] 🚀 Start เกมใหม่เรียบร้อย")
                _real_sleep(2.0)
            except Exception as e:
                print(f"[{self.device_id}] [FIXNET1] ⚠️ Start เกมไม่สำเร็จ: {e}")

            self._fixnet1_requeued = True
            self._need_restart = False
            self._net_popup_streak = 0
            self._net_hard_rotate_count = 0
            self._screen = None
            self._screen_ts = time.time()
            return True
        finally:
            self._pause_monitor_cap = prev_pause
            lock.release()

    def _maybe_rotate_on_net_popup(self, tag="fixnet"):
        """เจอป๊อปอัพเน็ต (fixnet / fixnet1 / fixnetv2 / fixnetv3) ระหว่างทาง (Fast Recovery):
        - ทันทีที่เจอ (#1 เป็นต้นไป และเว้นอย่างน้อย 2.5 วิระหว่างการสลับ) -> ส่ง alert2-clear สลับ IP + ตัด socket ค้างทันที (drop_active=True)
        - ใช้หน้าต่าง 150 วิ (แทน 45 วิ) กันกรณี spinner ค้างนานแล้ว counter รีเซ็ตจนไม่ยอมสลับ Proxy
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

        need = 4 if getattr(self, "_wg_past_login", False) else 3
        if streak > need:
            self._net_popup_streak = 0
            self._proxy_verified_ok = False
            self._proxy_had_fail = True
            _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)
            return True
        return False

    def open_app(self):
        """เปิดแอป LINE Rangers ด้วยคำสั่ง am start / monkey (เร็วกว่าคลิก icon.png)"""
        self.last_activity_time = time.time()
        self._need_restart = False
        self._netpopup_count = 0
        self._fixnetv3_count = 0
        self._net_popup_streak = 0
        self._net_popup_streak_ts = 0.0
        self._net_hard_rotate_count = 0
        self._wg_past_login = False
        if not _direct_game_only():
            self._pause_monitor_cap = True
            self._screen = None
            self._screen_ts = time.time()
            try:
                # โหมด Proxy Webshare -> ชี้อีมูไป bridge (ถ้าไม่ได้ใช้โหมด UID-only) + คง IP ดีไว้เว้นแต่รอบก่อนมีปัญหา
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
                    else:
                        _uid_only_mode = bool(int(config.get("proxy_game_uid_only", 0) if config.get("proxy_game_uid_only", 0) is not None else 0))
                        if not _uid_only_mode and _webshare_mode():
                            _webshare_apply_proxy(self.adb_cmd, self.device_id)
                        if int(config.get("proxy_rotate_every_reroll", 0) or 0) or getattr(self, "_proxy_had_fail", False):
                            _had_fail_rot = getattr(self, "_proxy_had_fail", False)
                            self._proxy_had_fail = False
                            if (time.time() - getattr(self, "_net_last_rot_ts", 0.0)) >= 4.0:
                                self._net_last_rot_ts = time.time()
                                _rot_reason = f"alert2-clear {self.device_id}" if _had_fail_rot else f"reroll {self.device_id}"
                                _signal_host_vpn_rotate(_rot_reason, device_id=self.device_id)
                # KILL_VPN mode: ปิด WireGuard app + ลบ tunnel config บน emulator ก่อน
                if _no_proxy_mode():
                    self._force_kill_wg_on_emu()
                elif int(config.get("wg_after_login", 0) or 0):
                    self._wg_down()
                else:
                    self._wg_must_be_up()
            finally:
                self._screen = None
                self._screen_ts = time.time()
                self._pause_monitor_cap = False
        attempt = 0
        while attempt < 5:
            attempt += 1
            try:
                if attempt % 2 == 1:
                    self.adb_run([
                        self.adb_cmd, "-s", self.device_id, "shell",
                        "am", "start", "-S", "-n",
                        "com.linecorp.LGRGS/com.linecorp.common.activity.LineActivity"
                    ], timeout=10)
                else:
                    self.adb_run([
                        self.adb_cmd, "-s", self.device_id, "shell",
                        "monkey", "-p", "com.linecorp.LGRGS",
                        "-c", "android.intent.category.LAUNCHER", "1"
                    ], timeout=10)
                
                sleep(1)
                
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
                    print(f"[{self.device_id}] ✗ App crashed/bounced! (attempt {attempt}) Retrying...")
                    sleep(0.5)
                    
            except Exception as e:
                sleep(0.5)
        
        print(f"[{self.device_id}] Failed to open app after 5 attempts!")
        return False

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
        print(f"[{self.device_id}] RangerGear Bot Thread Started", flush=True)
        self._signal_ready()   # พร้อมแล้ว -> ปล่อยเครื่องถัดไปได้เลย
        # เดิม try ครอบ while True ไว้ทั้งก้อน = พังครั้งเดียว thread ตายถาวร
        # เครื่องนั้นเงียบไปเลยทั้งที่โปรแกรมยังเปิดอยู่ ตอนนี้แยกลูปออกมาแล้ว
        # supervise ให้กลับมาเดินต่อเองได้
        crash_count = 0
        while getattr(self, "_running", True):
            try:
                self._main_loop()
                crash_count = 0   # loop จบเอง (เช่น คิวหมด) - reset
            except Exception as e:
                crash_count += 1
                print(f"[{self.device_id}] Thread Crash #{crash_count}: {e} - recover", flush=True)
                traceback.print_exc()
                # recover: reconnect ADB + ตรวจสอบ device ก่อนเข้า loop ใหม่
                # (เคสหลัง VPN swap: ADB/MuMu อาจค้าง thread ตาย ต้องปลุก device ก่อน)
                try:
                    self._adb_recover_device()
                except Exception as rec_e:
                    print(f"[{self.device_id}] ADB recover failed: {rec_e}", flush=True)
                # exponential backoff ถ้า crash ซ้ำ ๆ (กัน loop พังตลอด)
                delay = min(60, 5 * (2 ** min(crash_count - 1, 4)))   # 5, 10, 20, 40, 60, 60...
                sleep(delay)

    def _adb_recover_device(self):
        """ปลุก ADB device ที่หลุด/offline (หลัง VPN swap / emulator sleep / timeout)
        - adb disconnect + reconnect
        - restart-server ถ้า device status 'offline'"""
        dev = self.device_id
        # ไม่ใช่ TCP device (emulator-xxxx) -> ไม่มีอะไรให้ reconnect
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
        except Exception as e:
            print(f"[{dev}] [RECOVER] connect error: {e}", flush=True)
        # เช็ค device state - ถ้ายัง offline ลอง restart ADB server
        try:
            r = subprocess.run([adb_path, "-s", dev, "get-state"], capture_output=True, text=True, timeout=10)
            state = (r.stdout or "").strip()
            if state != "device":
                print(f"[{dev}] [RECOVER] state={state} -> restart ADB server", flush=True)
                subprocess.run([adb_path, "kill-server"], capture_output=True, timeout=15)
                sleep(2)
                subprocess.run([adb_path, "start-server"], capture_output=True, timeout=15)
                sleep(2)
                subprocess.run([adb_path, "connect", dev], capture_output=True, timeout=10)
        except Exception as e:
            print(f"[{dev}] [RECOVER] state check error: {e}", flush=True)

    # โฟลเดอร์คิวที่ยอมหยิบไฟล์มาทำ = backup/ เท่านั้น (ตั้งทับได้ใน config "queue_folders"
    # แต่ค่าเริ่มต้นจงใจไม่แตะ input-id/ ที่ loginสะสมใช้ กันสองโปรแกรมแย่งไฟล์กัน)
    # เผื่ออยากให้ดึงจาก input-id/ ที่ loginสะสม (login.py) ใช้ร่วมด้วย
    QUEUE_FOLDERS_DEFAULT = ["backup"]
    # โฟลเดอร์ที่ไม่ใช่คิว แต่มักมีไฟล์ค้าง - ใช้บอกใน log ตอนว่างงานว่าไฟล์ไปกองอยู่ไหน
    OTHER_FOLDERS = ["backup", "input-id", "input", "backup-xml", "login-success", "login-failed"]

    def _queue_folders(self):
        folders = config.get("queue_folders") or self.QUEUE_FOLDERS_DEFAULT
        if isinstance(folders, str):
            folders = [folders]
        return [str(f) for f in folders]

    @staticmethod
    def _count_xml(folder):
        n = 0
        if os.path.isdir(folder):
            for _r, _d, _fs in os.walk(folder):
                n += sum(1 for f in _fs if f.lower().endswith(".xml"))
        return n

    def _report_idle_queue(self, every_sec=30):
        """บอกสาเหตุที่ไม่มีงานทำ

        เดิมตอนคิวว่าง log มีแต่ [CONFIG] Base Loaded วินาทีละบรรทัด แยกไม่ออกว่า
        คิวหมดจริง ไฟล์ติด lock ค้าง หรือไฟล์ไปกองอยู่โฟลเดอร์ที่สคริปต์นี้ไม่ได้อ่าน
        """
        now = time.time()
        if now - getattr(self, "_idle_logged_at", 0) < every_sec:
            return
        self._idle_logged_at = now
        total, locked = getattr(self, "_queue_stats", (0, 0))
        qnames = " + ".join(f + "/" for f in self._queue_folders())
        if total:
            print(f"[{self.device_id}] [QUEUE] ว่างงาน: เจอ {total} ไฟล์ใน {qnames} "
                  f"แต่ติด lock อยู่ {locked} ไฟล์ (เครื่องอื่นถืออยู่ หรือ lock ค้าง)")
            return
        # คิวหมดจริง - บอกด้วยว่าไฟล์ที่ยังเหลือในเครื่องไปกองอยู่โฟลเดอร์ไหน
        script_dir = os.path.dirname(os.path.abspath(__file__))
        queue_set = set(self._queue_folders())
        elsewhere = []
        for name in self.OTHER_FOLDERS:
            if name in queue_set:
                continue
            n = self._count_xml(os.path.join(script_dir, name))
            if n:
                elsewhere.append(f"{name}/={n}")
        msg = f"[{self.device_id}] [QUEUE] ว่างงาน: ไม่มีไฟล์ .xml เหลือใน {qnames}"
        if elsewhere:
            msg += (f" | ไฟล์ที่ยังเหลือไปกองอยู่ที่ {', '.join(elsewhere)}"
                    f" - ถ้าอยากให้ดึงมาทำด้วย ใส่ชื่อโฟลเดอร์ใน config \"queue_folders\"")
        print(msg)


    def _main_loop(self):
            while True:
                # 0. Check if background monitor triggered a restart
                if self._need_restart:
                    print(f"[{self.device_id}] Main loop detected restart request from monitor.")
                    self._need_restart = False
                    # No need to release lock yet if we haven't started processing, 
                    # but if we have a file, we should probably keep it and just restart the logic.
                    # For simplicity, we just continue which will pick up next or same file.

                # 0. Reload Config (เงียบ - พิมพ์เฉพาะตอนค่าเปลี่ยนจริง)
                load_config(quiet=True)
                self.do_ranger = config.get("find_ranger", 0) or config.get("find_all", 1)
                self.do_gear = config.get("find_gear", 0) or config.get("find_all", 1)
                self.do_ruby_ticket = config.get("check_ruby_ticket", 0) or config.get("find_all", 1) # Support 'All' mode too

                # 1. Look for next available file (Atomic Locking)
                xml_file = self._get_next_available_file()
                
                if not xml_file:
                    self.update_gui_status("Waiting for files", "waiting")
                    self._report_idle_queue()
                    sleep(1)
                    continue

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
                    
                    print(f"[{self.device_id}] Processing file: {self.current_original_filename}")
                    self.update_gui_status(f"Injecting: {self.current_original_filename}")

                    # 2. Inject
                    injected_file = self.inject_file(xml_file)
                    
                    if injected_file:
                        # 3. Login
                        self.update_gui_status("Logging in...")
                        status = self.main_login(injected_file)
                        
                        if status == "success":
                            self.handle_success(xml_file)
                            ui_stats.update(success=ui_stats.success_count + 1, processed=ui_stats.processed_files + 1)
                            self.update_gui_status("Completed", "idle")
                        elif status == "fixnet1_requeue":
                            self.update_gui_status("Fixnet1 - requeued", "error")
                            self.first_loop_done = False
                        elif status == "kaiby":
                            self.handle_kaiby(xml_file)
                            ui_stats.update(fail=ui_stats.fail_count + 1)
                            self.update_gui_status("Kaiby Detected", "error")
                            self.first_loop_done = False
                        elif status == "failed":
                            self.handle_failure(xml_file)
                            ui_stats.update(fail=ui_stats.fail_count + 1)
                            self.update_gui_status("Failed", "error")
                            self.first_loop_done = False
                        else:
                            print(f"[{self.device_id}] Status: {status}. Moving to next.")
                            self.handle_failure(xml_file)
                            ui_stats.update(fail=ui_stats.fail_count + 1)
                            self.update_gui_status(f"Error: {status}", "error")
                    else:
                        print(f"[{self.device_id}] Injection failed for {xml_file}")
                        self.handle_dead_file(xml_file) # Move to failed if we can't even inject
                        ui_stats.update(fail=ui_stats.fail_count + 1)
                        self.update_gui_status("Inject Failed", "error")
                    
                    # Always ensure lock is removed after processing (handle_success/failure moves the file)
                    self._release_file_lock(xml_file)
                    self._screen = None
                    self._screen_color = None
                    self._screen_raw_png = None
                    self._screen_rgba = None
                    _now_gc = time.time()
                    if _now_gc - getattr(RangerGearBot, "_last_global_gc_ts", 0.0) >= 180.0:
                        RangerGearBot._last_global_gc_ts = _now_gc
                        gc.collect()
                    
                except Exception as e:
                    print(f"[{self.device_id}] Critical Error with {xml_file}: {e}")
                    self._release_file_lock(xml_file)
                    sleep(1)

    _QUEUE_CLAIM_LOCK = threading.Lock()
    _ACTIVE_CLAIMED_FILES = set()

    def _get_lock_path(self, xml_file):
        """สร้างไฟล์ .lock ข้างไฟล์ .xml โดยตรง (ป้องกันทุกจอ/ทุกโปรเซสหยิบไฟล์ซ้ำ)"""
        return os.path.abspath(xml_file) + ".lock"

    # lock ที่ค้างเกินเวลานี้ถือว่าเจ้าของตายไปแล้ว (กันไฟล์ค้างถาวร)
    _STALE_LOCK_SEC = 1800

    @staticmethod
    def _pid_alive(pid):
        """เจ้าของ lock ยังรันอยู่ไหม - ถ้าตายแล้วยึด lock คืนได้เลย ไม่ต้องรอครบ 30 นาที"""
        if pid <= 0:
            return True
        try:
            if sys.platform == "win32":
                import ctypes
                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                STILL_ACTIVE = 259
                h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if not h:
                    return False
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
                ctypes.windll.kernel32.CloseHandle(h)
                return (not ok) or code.value == STILL_ACTIVE
            os.kill(pid, 0)   # POSIX เท่านั้น - บน Windows os.kill ฆ่าโปรเซสจริง
            return True
        except OSError:
            return False
        except Exception:
            return True   # เช็คไม่ได้ = ถือว่ายังอยู่ ปล่อยให้กฎ 30 นาทีจัดการแทน

    @staticmethod
    def _lock_owner(lock_file):
        """คืน (pid, device) ของเจ้าของ lock - lock รูปแบบเก่าเก็บแค่ device จะได้ pid = 0"""
        try:
            with open(lock_file, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read().strip()
        except OSError:
            return 0, ""
        pid, sep, dev = raw.partition("|")
        if not sep:
            return 0, raw
        try:
            return int(pid), dev
        except ValueError:
            return 0, raw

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
        print(f"[QUEUE] ใช้ไฟล์หมดแล้ว ลบโฟลเดอร์ว่าง: backup/{rel}")
        return True

    def _get_next_available_file(self):
        """หาไฟล์ .xml ตัวถัดไปจากโฟลเดอร์คิวแล้วจองแบบ atomic

        ไล่ตามลำดับใน queue_folders โฟลเดอร์แรกที่จองได้ก็คืนเลย
        """
        script_dir = os.path.dirname(os.path.abspath(__file__))
        total = locked = 0
        for name in self._queue_folders():
            picked, n_files, n_locked = self._pick_file_from(os.path.join(script_dir, name))
            total += n_files
            locked += n_locked
            if picked:
                return picked
        # เก็บสถิติไว้ให้ _report_idle_queue() บอกได้ว่าว่างงานเพราะอะไร
        self._queue_stats = (total, locked)
        return None

    def _pick_file_from(self, source_folder):
        """หา+จองไฟล์ .xml จากโฟลเดอร์เดียว

        คืน (path ที่จองได้ หรือ None, จำนวนไฟล์ที่เจอ, จำนวนที่ติด lock)
        เดินเข้าทุกโฟลเดอร์ย่อย (ลากทั้งโฟลเดอร์มาวางได้เลย) และเก็บกวาด
        โฟลเดอร์ย่อยที่ใช้ไฟล์หมดแล้วทิ้งไปด้วย
        """
        if not os.path.exists(source_folder):
            return None, 0, 0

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

        locked_count = 0
        for xml_file in files:
            full_xml = os.path.abspath(xml_file)
            lock_file = self._get_lock_path(xml_file)

            with self._QUEUE_CLAIM_LOCK:
                if full_xml in self._ACTIVE_CLAIMED_FILES:
                    locked_count += 1
                    continue

                # 1. Clean stale locks: เจ้าของตายไปแล้ว หรือค้างเกิน 30 นาที
                if os.path.exists(lock_file):
                    try:
                        age = time.time() - os.path.getmtime(lock_file)
                    except OSError:
                        age = None
                    owner_pid, owner_dev = self._lock_owner(lock_file)
                    dead_owner = owner_pid > 0 and not self._pid_alive(owner_pid)
                    if age is None or dead_owner or age > self._STALE_LOCK_SEC:
                        if dead_owner:
                            print(f"[{self.device_id}] [LOCK] เจ้าของ lock (pid {owner_pid} / {owner_dev}) ไม่อยู่แล้ว - ยึดคืน: {os.path.basename(xml_file)}")
                        try:
                            os.remove(lock_file)
                        except OSError:
                            pass
                    else:
                        locked_count += 1
                        continue

                # 2. Try Atomic Lock (O_CREAT | O_EXCL) + เขียนลงดิสก์ทันทีใน lock เดียว
                try:
                    fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    try:
                        os.write(fd, f"{os.getpid()}|{self.device_id}".encode("utf-8"))
                    finally:
                        os.close(fd)
                    if not os.path.exists(xml_file):
                        try:
                            os.remove(lock_file)
                        except OSError:
                            pass
                        continue
                    self._ACTIVE_CLAIMED_FILES.add(full_xml)
                    return xml_file, len(files), locked_count
                except FileExistsError:
                    locked_count += 1
                    continue
                except Exception as e:
                    print(f"[LOCK] Error creating lock for {xml_file}: {e}")
                    continue

        return None, len(files), locked_count

    def _release_file_lock(self, xml_file):
        if not xml_file:
            return
        full_xml = os.path.abspath(xml_file)
        lock_file = self._get_lock_path(xml_file)
        with self._QUEUE_CLAIM_LOCK:
            self._ACTIVE_CLAIMED_FILES.discard(full_xml)
            if os.path.exists(lock_file):
                try:
                    os.remove(lock_file)
                except OSError:
                    pass

    def handle_dead_file(self, file_path):
        """Move file that failed injection or has other issues"""
        dst_dir = "login-failed"
        if not os.path.exists(dst_dir): os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        try: shutil.move(file_path, os.path.join(dst_dir, base))
        except: pass

    # =========================================================
    # File Handling
    # =========================================================
    def handle_success(self, file_path):
        dst_dir = "login-success"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        dst = os.path.join(dst_dir, base)
        try:
            shutil.move(file_path, dst)
            print(f"[{self.device_id}] Moved to {dst_dir}: {base}")
        except Exception as e:
            print(f"[{self.device_id}] Move error: {e}")

    def clear_specific_shared_prefs(self):
        """Delete ALL shared_prefs and clear app cache"""
        base = "/data/data/com.linecorp.LGRGS/shared_prefs"
        cache_dir = "/data/data/com.linecorp.LGRGS/cache"
        
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(1)
        
        # Total clear including cache (Restore to Full Clear)
        self.adb_shell(f"su -c 'rm -rf {base}/* && rm -rf {cache_dir}/*'")
        print(f"[{self.device_id}] Cleared shared_prefs + cache (Full)")

    def handle_failure(self, file_path):
        dst_dir = "login-failed"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        dst = os.path.join(dst_dir, base)
        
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

    def backup_to_backupxml(self):
        try:
            if not self.current_original_filename:
                return False
            current_dir = os.path.dirname(os.path.abspath(__file__))
            queue_dir = queue_folder_paths()[0]   # โฟลเดอร์คิวตัวแรกตาม config (input-id)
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

    def backup_failed_login(self):
        try:
            print(f"[{self.device_id}] ล็อกอินล้มเหลว/ติด apple - กำลังสำรองข้อมูลไปยัง login-failed...")
            filename_prefix = config.get('filename_prefix', 'conyfly')
            backup_dir = "login-failed"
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
                print(f"[{self.device_id}] ย้ายไฟล์ไป login-failed สำเร็จ: {dest_path}")
                return True
            return False
        except Exception as e:
            print(f"[{self.device_id}] Error backup failed login: {e}")
            return False

    def clear_and_restart(self):
        """Clear app and prepare for next file"""
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"], timeout=10)
        self._screen = None
        self._screen_color = None
        self._screen_raw_png = None
        self._screen_rgba = None
        sleep(0.5)

    def _click_fixid_ok(self, max_wait=3.0):
        """เจอ fixid (Authentication failed) -> กดปุ่ม OK (fixokk/fikcheck/fixok) ทันที"""
        deadline = time.time() + max_wait
        first = True
        while True:
            if not first:
                self.capture_screen()
            first = False
            for ok_img in ("img/fixokk.png", "img/fikcheck.png", "img/fixok.png"):
                if self.exists_in_cache(ok_img, similarity=0.8):
                    self.click(ok_img, similarity=0.8)
                    print(f"[{self.device_id}] [FIXID] กด {ok_img[4:]} ทันที -> ไปหา refresh ต่อ")
                    sleep(0.8)
                    return True
            if time.time() >= deadline:
                for ok_img in ("img/fixokk.png", "img/fikcheck.png", "img/fixok.png"):
                    m = self._best_match_any(self._screen, ok_img, self.NET_SCALES) if self._screen is not None else None
                    if m and m[0] >= 0.78:
                        self.tap(m[1], m[2])
                        print(f"[{self.device_id}] [FIXID] กด {ok_img[4:]} (scale x{m[3]:.2f}, {m[0]:.2f}) -> ไปหา refresh ต่อ")
                        sleep(0.8)
                        return True
                print(f"[{self.device_id}] [FIXID] ไม่เจอปุ่ม OK ใน {max_wait:.0f}s -> ไปหา refresh เลย")
                return False
            sleep(0.25)

    def handle_kaiby(self, file_path):
        """Handle kaiby error by moving file to kaiby/ folder and clearing app"""
        dst_dir = "kaiby"
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        base = os.path.basename(file_path)
        dst = os.path.join(dst_dir, base)
        
        print(f"[{self.device_id}] KAIBY detected. Moving file to {dst_dir}/")
        
        # Clear app immediately
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(0.5)
        
        try:
            if os.path.exists(file_path):
                shutil.move(file_path, dst)
                print(f"[{self.device_id}] ✓ Moved to {dst_dir}: {base}")
        except Exception as e:
            print(f"[{self.device_id}] Kaiby move error: {e}")

    # =========================================================
    # Screen & Image Methods  
    # =========================================================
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
                _root, _ext = os.path.splitext(full_path)
                _alt = _root + (".bmp" if _ext.lower() == ".png" else ".png")
                if os.path.exists(_alt):
                    full_path = _alt
                else:
                    print(f"[WARN] Image file not found: {full_path}")
                    cls._template_cache_cls[template_path] = None
                    return None
                
            tmpl = _imread_unicode(full_path, 0)
            if tmpl is None:
                print(f"[WARN] Failed to read image (integrity check): {full_path}")
            cls._template_cache_cls[template_path] = tmpl
            
        return cls._template_cache_cls[template_path]

    def adb_run(self, args, timeout=30, **kwargs):
        if os.name == "nt" and "creationflags" not in kwargs:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        return subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)

    def adb_shell(self, shell_cmd, timeout=30):
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        return subprocess.run(
            [self.adb_cmd, "-s", self.device_id, "shell", shell_cmd],
            capture_output=True, timeout=timeout, **kw)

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
            self._screen_rgba = rgba      # colour stays lazy - see get_screen_color()
            self._screen_raw_png = None
            self._screen_color = None
            return True
        except Exception:
            return False

    def capture_screen(self):
        """Capture screen and load into RAM (raw screencap + lazy color decode)"""
        if getattr(self, "_hung_restarting", False):
            return
        try:
            kwargs = {}
            if os.name == 'nt':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW

            # ไม่มี -p = ไม่ encode PNG บนเครื่อง Android และไม่ต้อง decode ฝั่งนี้
            # serialize ต่อ device ด้วย _cap_lock กัน monitor กับ main thread ยิง screencap ชนกัน
            with self._cap_lock:
                result = subprocess.run(
                    [self.adb_cmd, "-s", self.device_id, "exec-out", "screencap"] + (["-p"] if int(config.get("screencap_png", 0) or 0) else []),
                    capture_output=True, timeout=25, **kwargs
                )

            if result.returncode == 0 and len(result.stdout) > 100:
                if not self._decode_raw_screencap(result.stdout):
                    # Fallback: some emulators hand back PNG regardless
                    img_array = np.frombuffer(result.stdout, np.uint8)
                    self._screen = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)
                    self._screen_raw_png = result.stdout  # for lazy color decode
                    self._screen_rgba = None
                    self._screen_color = None
            else:
                with open(self.filename, "wb") as f:
                    f.write(result.stdout)
                self._screen = cv2.imread(self.filename, 0)
                self._screen_raw_png = None
                self._screen_rgba = None
                self._screen_color = cv2.imread(self.filename, cv2.IMREAD_COLOR)

            # New frame -> any popup-free verdict from the previous frame is stale.
            self._normalize_frame()   # ให้เฟรมเป็น 960x540 เสมอ (template ทุกรูปตัดจากขนาดนี้)
            self._screen_gen += 1
            self._cap_fail = 0
            self._cap_timeouts = 0
            # === fixnet1/fixnet/fixplay (NET_POPUPS): เช็คก่อนทุกอย่าง ทุกครั้งที่จับจอ (แบบ bot-tiket) ===
            # ป๊อปอัพเน็ตหลุดบังทุกอย่าง จึงเคลียร์ตรงนี้ก่อนคืนภาพให้ใครใช้ - ครอบคลุม
            # ทุกลูป/ทุกฟังก์ชันในไฟล์อัตโนมัติ เจอก็กด รอให้หาย แล้วจับใหม่ให้ผู้เรียก
            if not getattr(self, "_in_net_check", False):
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
                    self._in_popup_check = False
                
        except Exception as e:
            print(f"[{self.device_id}] Capture error: {e}")
            if "timed out" in str(e):
                self._adb_slow_until = time.time() + float(config.get("adb_backoff_sec", 60))
                self._cap_timeouts = getattr(self, "_cap_timeouts", 0) + 1
                if self._cap_timeouts >= int(config.get("hung_restart_after", 6) or 0) > 0:
                    self._cap_timeouts = 0
                    self._restart_hung_instance()
            # นับ screencap ที่ล้มติดกัน - ล้มแล้ว _screen ยังเป็นภาพเก่า บอทจะ 'มองไม่เห็น' ป๊อปอัพ/ปุ่มใด ๆ
            # (เคสจริง: 20 เครื่องแย่ง adb กัน screencap ค้างเกิน 10 วิ) บอกให้ชัดและลอง reconnect เครื่องนั้น
            self._cap_fail = getattr(self, "_cap_fail", 0) + 1
            if self._cap_fail in (3, 10) or self._cap_fail % 30 == 0:
                print(f"[{self.device_id}] [CAPTURE] screencap ล้มเหลวติดกัน {self._cap_fail} ครั้ง - บอทเห็นแต่ภาพเก่า จะหาอะไรไม่เจอทั้งนั้น (adb หรือเครื่องค้าง)")
            if self._cap_fail % 5 == 0:
                try:
                    self.adb_run([self.adb_cmd, "-s", self.device_id, "reconnect"], timeout=10)
                    print(f"[{self.device_id}] [CAPTURE] สั่ง adb reconnect {self.device_id} แล้ว")
                except Exception:
                    pass
            if hasattr(self, "_in_popup_check"):
                self._in_popup_check = False

    def get_screen_color(self):
        """Lazy-load color screen (only decode when actually needed)"""
        if self._screen_color is None:
            if getattr(self, "_screen_rgba", None) is not None:
                self._screen_color = cv2.cvtColor(self._screen_rgba, cv2.COLOR_RGBA2BGR)
            elif self._screen_raw_png is not None:
                img_array = np.frombuffer(self._screen_raw_png, np.uint8)
                self._screen_color = cv2.imdecode(img_array, cv2.IMREAD_COLOR)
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

        if self._pos_mem is not None:
            # Cache key includes the threshold: the same image searched at a
            # different similarity is a different question.
            return self._pos_mem.find(self._screen, tmpl,
                                      (template_path, similarity), similarity)

        try:
            result = cv2.matchTemplate(self._screen, tmpl, cv2.TM_CCOEFF_NORMED)
            loc = np.where(result >= similarity)
            if len(loc[0]) > 0:
                y, x = loc[0][0], loc[1][0]
                h, w = tmpl.shape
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
        try:
            result = cv2.matchTemplate(self._screen, tmpl, cv2.TM_CCOEFF_NORMED)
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
        """Direct tap without image search"""
        self._tap_count += 1   # lets check_floating_popups() tell "nothing fired" apart
        ctrl = self._touch()
        if ctrl is not None and ctrl.tap(int(x), int(y)):
            return
        dx, dy = self._dev_xy(x, y)
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "input", "tap",
                     str(dx), str(dy)])

    def type_text(self, text):
        """Type text via ADB (for search box) - clears it first to avoid double typing"""
        # 1. Clear text (Move to end then send backspaces)
        self.adb_shell("input keyevent 123") # MOVE_END
        for _ in range(3):
            self.adb_shell("input keyevent 67 67 67 67 67 67 67 67 67 67") # 10 backspaces at once
        
        # 2. Type new text
        escaped = text.replace(" ", "%s").replace("'", "\\'").replace('"', '\\"')
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "input", "text", escaped])
        sleep(0.2) # Brief wait for UI to process text input

    def swipe(self, x1, y1, x2, y2, duration=300):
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

        # checkline.png: Full original flow (click check-l1 + taps + click check-l4 + click check-ok1)
        # ของเดิมที่เคยทำงาน (user: "แต่ก่อนไม่เป็น")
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

            # 2. Tap 4 checkbox coords (user screenshot: y=133 โดน X ปิด, แก้เป็น 207)
            # ระยะห่างระหว่าง rows = 72px: Agreement(207), Privacy(279), LINE_GAME(351), Note(423)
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

            # 3b. Fallback: if check-l4 not found + popup still visible -> tap Agree button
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

        # fixnetv2.png: เจอก็กด แล้วรอกด fixnetv2ok.png
            now = time.time()
            if now < getattr(self, "_checkline_cooldown_until", 0):
                self._popups_clean_gen = gen_at_entry
                return

            print(f"[{self.device_id}] [POPUP] checkline.png detected! Running stable coordinate sequence...")

            # 1. Wait for the checkline screen, then tap the checkbox positions used by the prior working flow.
            start_l1 = time.time()
            while time.time() - start_l1 < 60:
                self._raw_capture()
                if self.exists_in_cache("img/check-l1.png", similarity=0.85):
                    print(f"[{self.device_id}] [POPUP] Found check-l1.png")
                    break
                sleep(0.3)

            print(f"[{self.device_id}] [POPUP] Tapping checkbox positions (932,133), (930,267), (928,351)...")
            self.tap(932, 133)
            sleep(0.5)
            self.tap(930, 267)
            sleep(0.5)
            self.tap(928, 351)
            sleep(0.5)

            # 2. Tap Agree only if the checkline popup remains visible after the checkboxes settle.
            checkline_deadline = time.time() + 5
            checkline_still_visible = False
            while time.time() < checkline_deadline:
                self._raw_capture()
                checkline_still_visible = self.exists_in_cache("img/checkline.png", similarity=0.8)
                if not checkline_still_visible:
                    break
                sleep(0.3)

            if checkline_still_visible:
                print(f"[{self.device_id}] [POPUP] checkline.png still visible after 5s; tapping Agree at (429,431)...")
                self.tap(429, 431)
                sleep(0.5)

            # 3. Wait for the Close/OK follow-up and keep a cooldown to prevent immediate repeated runs.
            settled_deadline = time.time() + 30
            settled = False
            while time.time() < settled_deadline:
                self._raw_capture()
                if not self.exists_in_cache("img/checkline.png", similarity=0.8):
                    settled = True
                    break
                sleep(0.3)

            self._checkline_cooldown_until = time.time() + (3 if settled else 15)
            if settled:
                print(f"[{self.device_id}] [POPUP] Checkline sequence settled!")
            else:
                print(f"[{self.device_id}] [POPUP] Checkline still visible; sequence cooldown 15s")
            self._popups_clean_gen = gen_at_entry
            return
            print(f"[{self.device_id}] [POPUP] checkline.png detected! Running LG sequence...")

            # Fixed points in normalized 960x540 coordinates.
            lg_sequence = (
                ("check-lg1.png", 932, 133),
                ("check-lg4.png", 930, 253),
                ("check-ook.png", 480, 427),
            )

            for template_name, fallback_x, fallback_y in lg_sequence:
                template_path = f"img/{template_name}"
                print(f"[{self.device_id}] [POPUP] Waiting for {template_name}...")
                deadline = time.time() + 60
                clicked = False

                while time.time() < deadline:
                    self._raw_capture()
                    if os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), template_path)):
                        if self.exists_in_cache(template_path, similarity=0.8):
                            clicked = self.click(template_path, similarity=0.8)
                    else:
                        self.tap(fallback_x, fallback_y)
                        clicked = True

                    if clicked:
                        print(f"[{self.device_id}] [POPUP] Clicked {template_name} at/fallback ({fallback_x},{fallback_y})")
                        sleep(0.3)
                        break
                    sleep(0.3)

                if not clicked:
                    _sc = self._match_score(template_path)
                    _shot = self._save_debug_screen("check-lg-miss")
                    print(f"[{self.device_id}] [CHECKLINE] รอ {template_name} ไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                          + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else "") +
                          f" - fallback ({fallback_x},{fallback_y})")

            print(f"[{self.device_id}] [POPUP] Checkline LG sequence complete!")
            return
            print(f"[{self.device_id}] [POPUP] checkline.png detected! Running LG sequence...")

            for template_name in ("check-lg1.png", "check-lg4.png", "check-ook.png"):
                template_path = f"img/{template_name}"
                print(f"[{self.device_id}] [POPUP] Waiting for {template_name}...")
                deadline = time.time() + 60
                clicked = False

                while time.time() < deadline:
                    self._raw_capture()
                    if self.exists_in_cache(template_path, similarity=0.8):
                        clicked = self.click(template_path, similarity=0.8)
                        if clicked:
                            print(f"[{self.device_id}] [POPUP] Clicked {template_name}")
                            sleep(0.3)
                            break
                    sleep(0.3)

                if not clicked:
                    _sc = self._match_score(template_path)
                    _shot = self._save_debug_screen("check-lg-miss")
                    print(f"[{self.device_id}] [CHECKLINE] รอ {template_name} ไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                          + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))

            print(f"[{self.device_id}] [POPUP] Checkline LG sequence complete!")
            return
            # Check-LG sequence: lg1 -> lg4 -> ook
            print(f"[{self.device_id}] [POPUP] Waiting for check-lg1.png...")
            lg1_deadline = time.time() + 60
            lg1_clicked = False
            while time.time() < lg1_deadline:
                self._raw_capture()
                if self.exists_in_cache("img/check-lg1.png", similarity=0.8):
                    lg1_clicked = self.click("img/check-lg1.png", similarity=0.8)
                    if lg1_clicked:
                        print(f"[{self.device_id}] [POPUP] Clicked check-lg1.png")
                        break
                sleep(0.3)

            if not lg1_clicked:
                _sc = self._match_score("img/check-lg1.png")
                _shot = self._save_debug_screen("check-lg1-miss")
                print(f"[{self.device_id}] [CHECKLINE] รอ check-lg1.png ไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))

            print(f"[{self.device_id}] [POPUP] Waiting for check-lg4.png...")
            lg4_deadline = time.time() + 60
            lg4_clicked = False
            while time.time() < lg4_deadline:
                self._raw_capture()
                if self.exists_in_cache("img/check-lg4.png", similarity=0.8):
                    lg4_clicked = self.click("img/check-lg4.png", similarity=0.8)
                    if lg4_clicked:
                        print(f"[{self.device_id}] [POPUP] Clicked check-lg4.png")
                        break
                sleep(0.3)

            if not lg4_clicked:
                _sc = self._match_score("img/check-lg4.png")
                _shot = self._save_debug_screen("check-lg4-miss")
                print(f"[{self.device_id}] [CHECKLINE] รอ check-lg4.png ไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))

            print(f"[{self.device_id}] [POPUP] Waiting for check-ook.png...")
            ook_deadline = time.time() + 60
            while time.time() < ook_deadline:
                self._raw_capture()
                if self.exists_in_cache("img/check-ook.png", similarity=0.8):
                    self.click("img/check-ook.png", similarity=0.8)
                    print(f"[{self.device_id}] [POPUP] Clicked check-ook.png")
                    sleep(0.3)
                    break
                sleep(0.3)
            else:
                _sc = self._match_score("img/check-ook.png")
                _shot = self._save_debug_screen("check-ook-miss")
                print(f"[{self.device_id}] [CHECKLINE] รอ check-ook.png ไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))
            print(f"[{self.device_id}] [POPUP] Checkline sequence complete!")
            print(f"[{self.device_id}] [POPUP] checkline.png detected! Running special sequence...")
            self.click("img/checkline.png", similarity=0.8)
            sleep(0.5)

            # Wait for @check-l1.png
            start_l1 = time.time()
            while time.time() - start_l1 < 60:
                self._raw_capture()
                if self.exists_in_cache("img/check-l1.png", similarity=0.85):
                    print(f"[{self.device_id}] [POPUP] Found check-l1.png")
                    break
                sleep(0.3)

            else:
                _sc = self._match_score("img/check-l1.png")
                _shot = self._save_debug_screen("checkline-miss")
                print(f"[{self.device_id}] [CHECKLINE] รอ check-l1.png จนหมดเวลาแล้วไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.85)"
                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))
            # Wait for and click the final checkbox after check-l1.
            print(f"[{self.device_id}] [POPUP] Waiting for check-l4.png...")
            check_l4_deadline = time.time() + 60
            while time.time() < check_l4_deadline:
                self._raw_capture()
                if self.exists_in_cache("img/check-l4.png", similarity=0.8):
                    print(f"[{self.device_id}] [POPUP] Found and clicking check-l4.png")
                    self.click("img/check-l4.png", similarity=0.8)
                    break
                sleep(0.3)
            else:
                _sc = self._match_score("img/check-l4.png")
                _shot = self._save_debug_screen("checkline-miss")
                print(f"[{self.device_id}] [CHECKLINE] รอ check-l4.png จนหมดเวลาแล้วไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))

            # 3. Wait for the confirmation button
            print(f"[{self.device_id}] [POPUP] Waiting for check-ok1.png to finish...")
            for _ in range(60):
                self._raw_capture()
                if self.exists_in_cache("img/check-ok1.png", similarity=0.8):
                    self.click("img/check-ok1.png", similarity=0.8)
                    print(f"[{self.device_id}] [POPUP] Checkline sequence complete!")
                    sleep(0.3)
                    break
                sleep(0.3)
            else:
                _sc = self._match_score("img/check-ok1.png")
                _shot = self._save_debug_screen("checkline-miss")
                print(f"[{self.device_id}] [CHECKLINE] รอ check-ok1.png จนหมดเวลาแล้วไม่เจอ (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                      + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))
            return

        # fixnetv2.png: เจอก็กด แล้วรอกด fixnetv2ok.png
        if self.exists_in_cache("img/fixnetv2.png", similarity=0.8):
            print(f"[{self.device_id}] [POPUP] fixnetv2.png detected, clicking...")
            self.click("img/fixnetv2.png", similarity=0.8)
            sleep(0.5)
            self._raw_capture()
            if self.exists_in_cache("img/fixnetv2ok.png", similarity=0.8):
                self.click("img/fixnetv2ok.png", similarity=0.8)
                sleep(0.3)
            return

        # fixplay.png (PLAY): เช็คตลอดเหมือน fixnet - อยู่ใน NET_POPUPS แล้ว (ทุกครั้งที่จับจอ + monitor
        # เบื้องหลัง กดผ่าน adb ซ้ำจนหาย แล้วรอกด check-ok1.png ต่อ ตาม NET_FOLLOWUP)
        # ตรงนี้เผื่อหลุดมาถึง (ติด cooldown / เช็คซ้อน): ส่งเข้าทางเดียวกัน ไม่กด/รอ OK ซ้ำสองชั้น
        if self.exists_in_cache("img/fixplay.png", similarity=0.8) and not getattr(self, "_in_net_check", False):
            print(f"[{self.device_id}] [POPUP] fixplay.png detected, clearing via net-popup path...")
            self._in_net_check = True
            try:
                self._netpopup_last_click = 0
                _hit = self._dismiss_net_popup(self._screen)
                if _hit:
                    self._clear_net_popup_loop(_hit)
            finally:
                self._in_net_check = False

        # fixnet.png / fixnet1.png / fixplay.png: รวมส่งผ่าน path เดียว (_dismiss_net_popup + _clear_net_popup_loop)
        if ((self.exists_in_cache("img/fixplay.png", similarity=0.8)
             or self.exists_in_cache("img/fixnet.png", similarity=0.8)
             or self.exists_in_cache("img/fixnet1.png", similarity=0.8))
                and not getattr(self, "_in_net_check", False)):
            self._in_net_check = True
            try:
                self._netpopup_last_click = 0
                _hit = self._dismiss_net_popup(self._screen, scales=self.NET_SCALES)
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

        if self.exists_in_cache("img/fixaccep.png"):
            print(f"[{self.device_id}] [POPUP] fixaccep.png detected, clicking...")
            self.click("img/fixaccep.png")
            sleep(0.3)

        # fixnetv3.png: Global Network Popup Check (Special coordinates 472, 361)
        if self.exists_in_cache("img/fixnetv3.png", similarity=0.8):
            self._fixnetv3_count += 1
            print(f"[{self.device_id}] [POPUP] fixnetv3.png detected (#{self._fixnetv3_count})! Tapping (472, 361)...")
            if self._maybe_rotate_on_net_popup("fixnetv3"):
                if getattr(self, "_need_restart", False):
                    return
                sleep(0.25)
            self._adb_tap(472, 361)   # ป๊อปอัพเน็ต: กดผ่าน adb ตรง ๆ เหมือน bot-tiket
            sleep(0.5)
            
            if self._fixnetv3_count >= 8:
                print(f"[{self.device_id}] [POPUP] fixnetv3.png persists after 8 clicks! Force-stopping app...")
                self._need_restart = True
                self._need_tproxy_repair = True
                self._proxy_had_fail = True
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

    def _raw_capture(self):
        """Capture screen WITHOUT triggering popup checks (ป้องกันวนซ้อน)"""
        if getattr(self, "_hung_restarting", False):
            return
        try:
            kwargs = {}
            if os.name == 'nt':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            with self._cap_lock:
                result = subprocess.run(
                    [self.adb_cmd, "-s", self.device_id, "exec-out", "screencap"] + (["-p"] if int(config.get("screencap_png", 0) or 0) else []),
                    capture_output=True, timeout=25, **kwargs
                )
            if result.returncode == 0 and len(result.stdout) > 100:
                if not self._decode_raw_screencap(result.stdout):
                    img_array = np.frombuffer(result.stdout, np.uint8)
                    self._screen = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)
                    self._screen_raw_png = result.stdout
                    self._screen_rgba = None
                    self._screen_color = None  # lazy decode
            else:
                with open(self.filename, "wb") as f:
                    f.write(result.stdout)
                self._screen = cv2.imread(self.filename, 0)
                self._screen_raw_png = None
                self._screen_rgba = None
                self._screen_color = cv2.imread(self.filename, cv2.IMREAD_COLOR)
            self._normalize_frame()   # ให้เฟรมเป็น 960x540 เสมอ (template ทุกรูปตัดจากขนาดนี้)
            self._screen_gen += 1
            self._cap_timeouts = 0
            # === fixnet1/fixnet/fixplay (NET_POPUPS): เช็คก่อนทุกอย่าง ทุกครั้งที่จับจอ (แบบ bot-tiket) ===
            # ป๊อปอัพเน็ตหลุดบังทุกอย่าง จึงเคลียร์ตรงนี้ก่อนคืนภาพให้ใครใช้ - ครอบคลุม
            # ทุกลูป/ทุกฟังก์ชันในไฟล์อัตโนมัติ เจอก็กด รอให้หาย แล้วจับใหม่ให้ผู้เรียก
            if not getattr(self, "_in_net_check", False):
                self._in_net_check = True
                try:
                    _hit = self._dismiss_net_popup(self._screen)
                    if _hit:
                        self._clear_net_popup_loop(_hit)   # กดซ้ำจนกว่าป๊อปอัพจะหาย แล้วค่อยคืนภาพให้ผู้เรียก
                finally:
                    self._in_net_check = False
        except Exception as e:
            print(f"[{self.device_id}] Raw capture error: {e}")
            if "timed out" in str(e):
                self._adb_slow_until = time.time() + float(config.get("adb_backoff_sec", 60))
                self._cap_timeouts = getattr(self, "_cap_timeouts", 0) + 1
                if self._cap_timeouts >= int(config.get("hung_restart_after", 6) or 0) > 0:
                    self._cap_timeouts = 0
                    self._restart_hung_instance()

    def _restart_hung_instance(self):
        """จอค้าง (adb screencap timeout ติดกัน) -> สั่ง MuMu รีสตาร์ทจอนี้"""
        if getattr(self, "_hung_restarting", False):
            return
        now = time.time()
        if now - getattr(self, "_hung_restart_t", 0) < float(config.get("hung_device_cooldown", 600)):
            return
        mgr = find_mumu_manager()
        idx = None
        try:
            if self.device_id.startswith("emulator-"):
                idx = (int(self.device_id.split("-")[1]) - 5554) // 2
            else:
                port = int(self.device_id.rsplit(":", 1)[1])
                if port >= 16384:
                    idx = (port - 16384) // 32
                elif 5555 <= port <= 5755:
                    idx = (port - 5555) // 2
        except Exception:
            idx = None
        if idx is None or idx < 0 or not mgr:
            return
        self._hung_restart_t = now
        self._hung_restarting = True
        self._pause_monitor_cap = True
        try:
            print(f"[{self.device_id}] [HUNG] จอค้าง (screencap timeout ติดกัน) - สั่ง MuMu รีสตาร์ทจอ #{idx}...")
            _mumu_run_v(mgr, "control", idx, "restart", timeout=120)
            deadline = time.time() + 120
            while time.time() < deadline:
                _real_sleep(5)
                try:
                    if not self.device_id.startswith("emulator-"):
                        self.adb_run([self.adb_cmd, "connect", self.device_id], timeout=8)
                    r = self.adb_shell("getprop sys.boot_completed", timeout=8)
                    if b"1" in (r.stdout or b""):
                        _real_sleep(5)
                        print(f"[{self.device_id}] [HUNG] จอ #{idx} กลับมาพร้อมแล้ว")
                        break
                except Exception:
                    pass
        except Exception as e:
            print(f"[{self.device_id}] [HUNG] รีสตาร์ทจอไม่สำเร็จ: {e}")
        finally:
            self._hung_restarting = False
            self._pause_monitor_cap = False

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
            self._app_gone_cached = not pid_result.stdout.strip()
        except Exception:
            self._app_gone_cached = False   # can't tell -> assume alive, as before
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

        if self.find_kaiby():
            return "kaiby"

        error_images = ["img/failed1.png", "img/fixalerterror1.png"]
        for err in error_images:
            if self.exists_in_cache(err):
                return "error_img"
                
        return None

    # =========================================================
    # Ruby and Ticket OCR - Derived from check-rubyandtiket.py
    # =========================================================
    def find_template_ocr(self, img, template_path, threshold=0.7):
        """Find template in image and return position (for OCR regions)"""
        try:
            if not os.path.exists(template_path):
                _root, _ext = os.path.splitext(template_path)
                _alt = _root + (".bmp" if _ext.lower() == ".png" else ".png")
                if os.path.exists(_alt):
                    template_path = _alt
            template = cv2.imread(template_path)
            if template is None:
                return None
            
            img_gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            template_gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
            
            result = cv2.matchTemplate(img_gray, template_gray, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(result)
            
            if max_val >= threshold:
                h, w = template_gray.shape
                return {
                    'x': max_loc[0], 'y': max_loc[1],
                    'width': w, 'height': h,
                    'confidence': max_val
                }
            return None
        except Exception:
            return None

    def read_number_from_region(self, img, x, y, width, height, label="OCR"):
        """Read number from specified region using EasyOCR"""
        try:
            h, w = img.shape[:2]
            
            # --- Padding Selection ---
            # RUBY/TICKET ใช้ pad น้อย กันขยายกรอบไปจับไอคอนข้างๆ (ไอคอนทำ OCR สับสน)
            PAD = 2 if ("RUBY" in label or "TICKET" in label) else 10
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
                if not os.path.exists(debug_dir):
                    os.makedirs(debug_dir)
                
                debug_img = img.copy()
                cv2.rectangle(debug_img, (int(x), int(y)), (int(x + width), int(y + height)), (0, 0, 255), 2)
                cv2.putText(debug_img, label, (int(x), int(y) - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                safe_dev = self.device_id.replace(":", "_")
                save_path = os.path.join(debug_dir, f"debug_ocr_{safe_dev}_{label}.png")
                cv2.imwrite(save_path, debug_img)
            # ------------------------------------------

            # Pre-processing
            gray = cv2.cvtColor(cropped, cv2.COLOR_BGR2GRAY)
            
            # Scale based on height like test_ocr.py (6x for small, 3x for others)
            scale = 6 if height < 30 else 3
            v_scaled = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
            
            # --- Preprocessing Selection (All use manual_180 threshold for precision) ---
            # manual_180 is very reliable for white text on dark background
            _, v_bin = cv2.threshold(v_scaled, 180, 255, cv2.THRESH_BINARY_INV)

            # เติมขอบขาวรอบภาพ ช่วยให้ EasyOCR ตรวจเลขหลักเดียวโดดๆ (เช่น "4") ได้ (BINARY_INV -> พื้นหลังขาว=255)
            v_bin = cv2.copyMakeBorder(v_bin, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=255)

            reader = get_ocr_reader()
            with _ocr_run_lock:  # OCR ทีละเครื่อง กัน CPU ตัน
                # text_threshold/low_text ต่ำลง = detect เลขหลักเดียวเล็กๆ ได้ไวขึ้น
                results = reader.readtext(v_bin, allowlist='0123456789,', detail=0,
                                          text_threshold=0.5, low_text=0.3)
            
            if results:
                print(f"[{self.device_id}] [STRICT-OCR] {label} raw={results}")
                combined = "".join(results)
                final_digits = "".join([c for c in combined if c.isdigit()])
                if final_digits:
                    print(f"[{self.device_id}] [STRICT-OCR] {label} Final: {final_digits}")
                    return final_digits
                
            return None
        except Exception as e:
            print(f"[{self.device_id}] [STRICT-OCR ERROR] {label} failed: {e}")
            return None

    def read_ticket_and_ruby(self):
        """Read Ticket and Ruby counts from screen using OCR"""
        color = self.get_screen_color()
        if color is None: return None, None
            
        img = color
        ticket_value = None
        ruby_value = None
        
        # --- HYBRID PRECISION ROI ---
        # Ruby area (New Expanded for Thousands)
        rx, ry, rw, rh = 427, 20, 51, 16
        ruby_value = self.read_number_from_region(img, rx, ry, rw, rh, label="RUBY")
        
        # Ticket area (Reverted to Classic)
        tx, ty, tw, th = 558, 20, 56, 16
        ticket_value = self.read_number_from_region(img, tx, ty, tw, th, label="TICKET")
        
        # Backup: Template search แยกอิสระต่อค่า (เจอตัวไหน None ก็ backup ตัวนั้น)
        if ruby_value is None:
            print(f"[{self.device_id}] [RESOURCE] RUBY fixed ROI failed, trying Template backup...")
            ruby_match = self.find_template_ocr(img, 'img/checkruby.png', threshold=0.7)
            if ruby_match:
                rx_b, ry_b, rw_b, rh_b = ruby_match['x'], ruby_match['y'], ruby_match['width'], ruby_match['height']
                ruby_value = self.read_number_from_region(img, rx_b + int(rw_b * 0.45), ry_b + 2, int(rw_b * 0.50), rh_b - 4, label="RUBY_B")

        if ticket_value is None:
            print(f"[{self.device_id}] [RESOURCE] TICKET fixed ROI failed, trying Template backup...")
            ticket_match = self.find_template_ocr(img, 'img/checktiket.png', threshold=0.65)
            if ticket_match:
                tx_b, ty_b, tw_b, th_b = ticket_match['x'], ticket_match['y'], ticket_match['width'], ticket_match['height']
                ticket_value = self.read_number_from_region(img, tx_b + int(tw_b * 0.45), ty_b + 2, int(tw_b * 0.50), th_b - 4, label="TICKET_B")

        return ticket_value, ruby_value


    def process_check_ruby_ticket(self):
        """Navigate to gacha screen and check rubies/tickets"""
        print(f"[{self.device_id}] Starting Ruby and Ticket check...")

        # Mode Check: Pure Resource Scan (do_ranger=0, do_gear=0) or Mixed Scan
        is_pure_resource_check = (not self.do_ranger and not self.do_gear)
        
        if is_pure_resource_check:
            # === Pure Resource Mode ===
            print(f"[{self.device_id}] [NAVI-RUBY] Resource check only -> Searching for gacha.png...")
            self.wait_and_click_image("gacha.png", timeout=15)
        else:
            # === Mixed Mode ===
            print(f"[{self.device_id}] [NAVI-RUBY] Mixed mode -> Navigating to Gacha screen...")
            if not self.wait_and_click_image("gotogacha1.png", timeout=15):
                 print(f"[{self.device_id}] gotogacha1.png not found")
            sleep(0.5)
            if not self.wait_and_click_image("gotogacha2.png", timeout=15):
                 print(f"[{self.device_id}] gotogacha2.png not found")
        
        # --- Mandatory Stable Wait ---
        # หา fixgems ตลอด (ลอยๆ) เจอ popup gems กดปิด 1 รอบ แล้ววนกลับไปหา waitgacha
        # เจอ waitgacha.png ค่อยเริ่มสแกน (เพดาน 90 วิ - เดิมไม่มี timeout
        # พอเน็ตหลุดตอนเข้าหน้ากาชา waitgacha ไม่มีวันโผล่ = ค้างถาวร)
        WAITGACHA_SIM = 0.95
        FIXGEMS_SIM = 0.85
        print(f"[{self.device_id}] [RESOURCE-WAIT] Waiting for waitgacha.png (stable screen)...")
        wait_deadline = time.time() + 90
        while True:
            if time.time() > wait_deadline:
                print(f"[{self.device_id}] [RESOURCE-WAIT] waitgacha ไม่มาใน 90 วิ (เน็ตหลุด/จอไม่มา) - ข้ามการเช็ค Ruby/Ticket")
                return None, None
            self.capture_screen()

            # หา fixgems ตลอด — เจอ fixgems แล้วกด fixgems1 (1 รอบ) แล้วกลับไปหา waitgacha
            if self.exists_in_cache("img/fixgems.png", similarity=FIXGEMS_SIM):
                print(f"[{self.device_id}] [RESOURCE-WAIT] fixgems found -> clicking fixgems1.")
                self.click("img/fixgems1.png", similarity=FIXGEMS_SIM)
                sleep(1.0)
                continue

            # เจอ waitgacha แล้วเริ่มสแกน (ONLY Check visibility, DO NOT CLICK)
            if self.exists_in_cache("img/waitgacha.png", similarity=WAITGACHA_SIM):
                print(f"[{self.device_id}] [RESOURCE-WAIT] Screen confirmed stable (waitgacha found). Scanning now.")
                break

            # Auto-clear popups if they appear during transition
            self.check_floating_popups()
            sleep(0.5)
        
        # Settle wait
        sleep(1.0)
        
        ruby = None
        ticket = None
        
        # Retry loop for OCR (Up to 3 attempts, total wait approx 5-8s)
        for attempt in range(3):
            if attempt > 0:
                print(f"[{self.device_id}] OCR returned None, retrying in 1s (Attempt {attempt+1}/3)...")
                sleep(1.0)
            
            self.capture_screen()
            ticket, ruby = self.read_ticket_and_ruby()

            # retry จนกว่าจะอ่านได้ครบทั้ง ruby และ ticket (หรือครบ 3 รอบ)
            if ruby is not None and ticket is not None:
                break
        
        print(f"[{self.device_id}] Result -> Ruby: {ruby}, Ticket: {ticket}")
        return ruby, ticket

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
    # OCR Methods - For Gear Mode
    # =========================================================
    def ocr_read_region(self, x, y, w, h):
        """Read text from a specific region of the cached color screen using EasyOCR."""
        color = self.get_screen_color()
        if color is None or not self.do_gear:
            return []
        
        # Crop region from color image
        img = color[y:y+h, x:x+w]
        
        if img is None or img.size == 0:
            print(f"[{self.device_id}] OCR crop region empty!")
            return []
        
        try:
            reader = get_ocr_reader()
            with _ocr_run_lock:  # OCR ทีละเครื่อง กัน CPU ตัน
                results = reader.readtext(img, detail=1)
            
            text_results = []
            for (bbox, text, conf) in results:
                if conf > 0.3:
                    text_results.append((text, conf))
            
            return text_results
        except Exception as e:
            print(f"[{self.device_id}] [OCR ERROR] OCR failed: {e}")
            print(f"[{self.device_id}] [OCR ERROR] Please install Visual C++ Redistributable: https://aka.ms/vs/17/release/vc_redist.x64.exe")
            return []

    def ocr_read_full_screen(self):
        """Read all text from the full cached color screen."""
        color = self.get_screen_color()
        if color is None or not self.do_gear:
            return ""
        
        region = self.ocr_region
        return self.ocr_read_region(region["x"], region["y"], region["w"], region["h"])

    def check_gear_by_text(self):
        """Check gear by reading text from screen and matching against config gear names."""
        if not self.do_gear:
            return set()
        
        try:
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
            print(f"[{self.device_id}] Reading screen text with OCR...")
            print(f"[{self.device_id}] OCR Text: {all_text}")
            
            found_gears = set()
            
            # Check config gears (Only what user specified)
            for gear_key, gear_data in self.gear_names.items():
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
        except Exception as e:
            print(f"[{self.device_id}] [OCR ERROR] check_gear_by_text failed: {e}")
            print(f"[{self.device_id}] [OCR ERROR] Gear scan skipped due to OCR error")
            return set()

    # =========================================================
    # Logic Methods
    # =========================================================
    def clear_specific_shared_prefs(self):
        """Delete ALL shared_prefs and clear app cache"""
        base = "/data/data/com.linecorp.LGRGS/shared_prefs"
        cache_dir = "/data/data/com.linecorp.LGRGS/cache"
        
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(1)
        
        # Total clear including cache (Restore to Full Clear)
        self.adb_shell(f"su -c 'rm -rf {base}/* && rm -rf {cache_dir}/*'")
        print(f"[{self.device_id}] Cleared shared_prefs + cache (Full)")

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

    def inject_file(self, local_xml_path):
        print(f"[{self.device_id}] Injecting file (Robust Mode)...")

        # ปลดล็อก Read-only (ถ้ามี)
        self.adb_shell("su -c 'mount -o remount,rw / 2>/dev/null || mount -o remount,rw /data 2>/dev/null'", timeout=30)

        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(2)

        self.adb_shell("su -c 'killall -9 com.linecorp.LGRGS 2>/dev/null || true'")
        sleep(1)

        src = os.path.abspath(local_xml_path)
        tmp = f"/data/local/tmp/temp_pref_{self.device_id.replace(':','_')}.xml"
        pkg_dir = "/data/data/com.linecorp.LGRGS"
        final_dir = f"{pkg_dir}/shared_prefs"
        final = f"{final_dir}/_LINE_COCOS_PREF_KEY.xml"

        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                # 1) วางไฟล์ลง /data/local/tmp ก่อน (base64 ผ่าน shell, สำรองด้วย adb push)
                ok, local_size = self._put_remote_file(src, tmp)
                if not local_size:
                    return None                    # ไฟล์ต้นทางพัง/ว่าง - ไม่ต้องลองซ้ำ
                if not ok:
                    print(f"[{self.device_id}] Put attempt {attempt}: ส่งไฟล์เข้าเครื่องไม่สำเร็จ - ลองใหม่")
                    sleep(2)
                    continue

                # 2) แอปที่เพิ่งถูกล้างยังไม่มีโฟลเดอร์ shared_prefs -> cp ล้มเงียบ ๆ สร้างให้ก่อน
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

                # 4) su สำเร็จ ไม่ได้แปลว่า cp สำเร็จ - ยืนยันขนาด + md5 ก่อนบอกว่าเข้าแล้ว
                final_size = self._remote_size(final)
                if final_size != local_size:
                    print(f"[{self.device_id}] Inject attempt {attempt}: ไฟล์ไม่เข้า/ไม่ครบ "
                          f"(บนเครื่อง {final_size} ไบต์, ต้นทาง {local_size} ไบต์)"
                          + (f" | {out[:200]}" if out else ""))
                    sleep(2)
                    continue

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
                sleep(2)

        print(f"[{self.device_id}] Injection FAILED after {max_retries} attempts!")
        # auto-recover: push ล้มเหลวติดต่อกัน -> emu/adb เน่า (md5 mismatch, ADB protocol corrupt)
        # 3 ไฟล์ติด -> reconnect adb ; 5 ไฟล์ติด -> adb reboot เฉพาะจอนี้
        _PUT_FAIL_STREAK[self.device_id] = _PUT_FAIL_STREAK.get(self.device_id, 0) + 1
        streak = _PUT_FAIL_STREAK[self.device_id]
        try:
            if streak >= 5:
                print(f"[{self.device_id}] [RECOVER] push ล้ม {streak} ไฟล์ติด - สั่ง reboot emu")
                subprocess.run([self.adb_cmd, "-s", self.device_id, "reboot"],
                               capture_output=True, timeout=15)
                _PUT_FAIL_STREAK[self.device_id] = 0   # reset หลัง reboot (ให้ลองใหม่หลัง boot เสร็จ)
            elif streak == 3:
                print(f"[{self.device_id}] [RECOVER] push ล้ม 3 ไฟล์ติด - ต่อ adb ใหม่")
                subprocess.run([self.adb_cmd, "disconnect", self.device_id],
                               capture_output=True, timeout=10)
                sleep(1)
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
            if err in ["fixid", "apple", "fixunkown"]: return "restart"
            if err == "icon":
                print(f"[{self.device_id}] App closed/crashed! Relaunching with am start...")
                self.open_app()
                return "restart"
            if err == "stopcheck": return "complete"

            if isinstance(item, tuple):
                print(f"[{self.device_id}] Tapping: {item}")
                self.tap(item[0], item[1])
                sleep(1.5) # Wait for checkbox animation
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
                    
                    # ---- Check floating popups on every iteration ----
                    self.check_floating_popups()
                    # --------------------------------------------------
                    
                    err = self.check_error_images(skip_icon=skip_icon)
                    if err == "fixcak": return "restart"
                    if err in ["fixid", "apple", "fixunkown"]: return "restart"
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
                    sleep(self.loop_delay(0.3))   # was 0.3
                sleep(0.3)
                continue
                
            img_path = f"img/{item}" if isinstance(item, str) and not item.startswith('img') else item
            
            if item == 'icon.png':
                print(f"[{self.device_id}] Opening app via am start (instead of icon click)...")
                self.open_app()
                print(f"[{self.device_id}] App launched, waiting 4s...")
                sleep(4)
                continue

            # Handle standard click for apple.png as a regular sequence item
            # The global check_critical_errors (via check_error_images) will handle any popups.
            if item == 'apple.png':
                self.click("img/apple.png")
                sleep(2)
                continue

            print(f"[{self.device_id}] Waiting for {item}...")
            start_wait = time.time()
            
            # Custom timeout for specific images
            item_timeout = 480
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
                
                # ---- Check floating popups on every iteration ----
                self.check_floating_popups()
                # --------------------------------------------------
                
                err = self.check_error_images()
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
                
                pos = self._find_in_screen(img_path)
                if pos:
                    print(f"[{self.device_id}] Found {item}, clicking...")
                    self.click(pos)
                    sleep(0.3) # Fast transition for images
                    break
                sleep(self.loop_delay(0.2)) # Fast loop search
            
        return "success"



    # =========================================================
    # FIND RANGER PROCESS
    # =========================================================
    def process_find_ranger(self, current_file):
        """Process find-ranger sequence - Returns results dict instead of backing up"""
        if not self.do_ranger:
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

            # ---- Check floating popups ----
            self.check_floating_popups()
            # --------------------------------
            
            # Check for crash while waiting (ใช้ pidof แทน icon.png)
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
            except:
                pass

            # Check if we are already at sec2
            if self.exists_in_cache("img/sec2.png", similarity=0.95):
                print(f"[{self.device_id}] Reached search screen (sec2), clicking to confirm...")
                self.click("img/sec2.png")
                break
                
            # Try clicking sec1 only once
            if not sec1_clicked and self.exists_in_cache("img/sec1.png", similarity=0.95):
                print(f"[{self.device_id}] Found sec1, clicking once then waiting for sec2...")
                self.click("img/sec1.png")
                sec1_clicked = True
                sleep(1) # Brief wait after click
            
            # If nothing found or already clicked sec1, just wait and loop again
            sleep(0.3)
            
        print(f"[{self.device_id}] Reached search screen successfully.")
        sleep(0.2)
        
        # Loop through each character
        for i, character in enumerate(self.characters):
            print(f"\n[{self.device_id}] --- Character {i+1}/{len(self.characters)}: {character} ---")
            
            # 0. Safety Check: Close popups like Detail window if it accidentally opened
            if self.exists_in_cache("img/cancelsec.png", similarity=0.9):
                print(f"[{self.device_id}] Recovery: Closing detail popup (cancelsec.png)")
                self.click("img/cancelsec.png")
                sleep(0.5)

            # a) Tap search box position first
            print(f"[{self.device_id}] Tapping search box (388, 288)")
            self.tap(388, 288)
            sleep(0.3) # Increased to wait for keyboard
            
            # b) Type character name
            print(f"[{self.device_id}] Typing: {character}")
            self.type_text(character)
            sleep(0.2)
            # Auto-Enter to dismiss keyboard so sec3 is visible
            self.adb_shell("input keyevent 66") 
            sleep(0.6) # Wait for keyboard to disappear and UI to settle
            
            # c) Click sec3
            print(f"[{self.device_id}] Clicking sec3.png")
            if not self.wait_and_click_image("sec3.png", timeout=15, similarity=0.95):
                print(f"[{self.device_id}] Failed to find sec3, skipping character")
                continue
            sleep(0.3) # Wait for animation
            
            # d) Click sec4
            print(f"[{self.device_id}] Clicking sec4.png")
            if not self.wait_and_click_image("sec4.png", timeout=15, similarity=0.95):
                print(f"[{self.device_id}] Failed to find sec4, skipping character")
                continue
            
            # Add longer wait for search results to appear fully
            print(f"[{self.device_id}] Waiting 1.0s for results...")
            sleep(1.0)
            
            # e) Scan ranger images with RETRY (to be sure)
            current_found_in_iteration = False
            # Revert to full folder scan as requested ("ขอแบบเดิมเลย")
            matching_files = self.ranger_files

            for attempt in range(2):
                if attempt > 0:
                    print(f"[{self.device_id}] Retry scanning ranger (Attempt {attempt+1})...")
                    sleep(0.3)
                    
                self.capture_screen()
                self.check_floating_popups()
                
                for ranger_img in matching_files:
                    ranger_path = f"img/{ranger_img}"
                    # Use very high similarity 0.95 for strict matching (Original images)
                    if self.exists_in_cache(ranger_path, similarity=0.95):
                        # Get base filename (รองรับทั้ง .png และ .bmp)
                        file_base = os.path.splitext(os.path.basename(ranger_img))[0]
                        found_hero_name = file_base
                            
                        # Get folder name from config or default to found_hero_name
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
                        current_found_in_iteration = True
                        print(f"[{self.device_id}] Found ranger: {ranger_img} -> hero: {hero_name}, folder: {folder_name}")
                
                if current_found_in_iteration:
                    break # Stop retrying if found
            
            if current_found_in_iteration:
                print(f"[{self.device_id}] Iteration results: {results}")
            else:
                print(f"[{self.device_id}] No rangers found for character: {character}")
            
            # f) Click sec5 (Close)
            print(f"[{self.device_id}] Clicking sec5.png")
            if not self.wait_and_click_image("sec5.png", timeout=15, similarity=0.95):
                print(f"[{self.device_id}] Failed to find sec5, continuing")
            sleep(0.6) # Give time for search results to close
            
            # g) Click sec2 again for next character (if not last)
            if i < len(self.characters) - 1:
                # Extra check for Detail window before next
                if self.exists_in_cache("img/cancelsec.png", similarity=0.9):
                    self.click("img/cancelsec.png")
                    sleep(0.5)

                print(f"[{self.device_id}] Waiting 0.5s for UI to settle before sec2...")
                sleep(0.5)
                print(f"[{self.device_id}] Clicking sec2.png to start search for next character...")
                if not self.wait_and_click_image("sec2.png", timeout=15, similarity=0.95):
                    print(f"[{self.device_id}] CRITICAL: Failed to find sec2 for next iteration. Search might be blocked.")
                    break
                sleep(0.5) # Wait for input box to open
        
        # Print final results
        print(f"\n[{self.device_id}] ========== FIND-RANGER RESULTS ==========")
        print(f"[{self.device_id}] File: {self.current_original_filename}")
        if results:
            for hero_name, folder_name in results.items():
                print(f"[{self.device_id}]   {hero_name} -> {folder_name}")
        else:
            print(f"[{self.device_id}]   No rangers found for any character")
        print(f"[{self.device_id}] ==========================================\n")
        
        # IMPORTANT: Return results instead of backing up
        # The backup will be done in main_login after combining with gear results
        print(f"[{self.device_id}] Find-Ranger complete - NOT clearing app, continuing to gear...")
        return results

    def backup_ranger_results(self, results):
        """Save backup based on find-ranger results"""
        filename = self.current_original_filename or "unknown.xml"
        source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
        
        # วิธีที่ได้ผล 100%: cp ไป /data/local/tmp → chmod → pull
        safe_dev = self.device_id.replace(":", "_")
        temp_remote = f"/data/local/tmp/backup_{safe_dev}.xml"
        
        try:
            self.adb_shell(f"su -c 'cp {source_path} {temp_remote}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_remote}'")
            
            if results:
                # Build folder name from folder values
                folder_parts = sorted(set(results.values()))
                folder_name = "+".join(folder_parts)
                
                backup_dir = os.path.join("backup-id", folder_name)
                if not os.path.exists(backup_dir):
                    os.makedirs(backup_dir)
                
                dst = os.path.join(backup_dir, filename)
                result = subprocess.run(
                    [self.adb_cmd, '-s', self.device_id, 'pull', temp_remote, dst],
                    capture_output=True, text=True
                )
                
                if result.returncode == 0:
                    print(f"[{self.device_id}] Backed up to: {dst}")
                else:
                    print(f"[{self.device_id}] Backup failed: {result.stderr}")
            else:
                # No results -> not-found
                not_found_dir = "not-found"
                if not os.path.exists(not_found_dir):
                    os.makedirs(not_found_dir)
                
                dst = os.path.join(not_found_dir, filename)
                result = subprocess.run(
                    [self.adb_cmd, '-s', self.device_id, 'pull', temp_remote, dst],
                    capture_output=True, text=True
                )
                
                if result.returncode == 0:
                    print(f"[{self.device_id}] Backed up to not-found: {dst}")
                else:
                    print(f"[{self.device_id}] Backup failed: {result.stderr}")
            
            # Cleanup temp
            self.adb_shell(f"rm -f {temp_remote}")
        except Exception as e:
            print(f"[{self.device_id}] Backup error: {e}")

    # =========================================================
    # CHECK GEAR PROCESS
    # =========================================================
    def process_check_gear(self, current_file, ranger_results=None, skip_findgear1=False):
        """Process check-gear sequence
        
        Args:
            current_file: Current file being processed
            ranger_results: Dict of ranger results to combine with gear results
            skip_findgear1: If True, skip findgear1 and go directly to findgear2 (used when coming from ranger process)
        """
        if not self.do_gear:
            return {}
        
        print(f"\n[{self.device_id}] === Starting CHECK-GEAR Process ===\n")
        
        filename = self.current_original_filename or "unknown_LINE_COCOS_PREF_KEY.xml"
        source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
        
        # Phase 1: Navigation with Home-screen recovery
        print(f"[{self.device_id}] Navigating to Gear screen...")
        
        # 1. Back to home screen if needed (press Back until findgear1.png or findgear2.png is visible)
        for i in range(8):
             self.capture_screen()
             if self.exists_in_cache("img/findgear1.png") or self.exists_in_cache("img/findgear2.png"):
                 print(f"[{self.device_id}] [NAVI-GEAR] At Gear-accessible screen.")
                 break
             print(f"[{self.device_id}] [NAVI-GEAR] Not at Gear screen (attempt {i+1}/8), pressing BACK...")
             self.adb_shell("input keyevent 4")
             sleep(0.5)
             self.capture_screen()
             if self.exists_in_cache("img/cancel.png"):
                 self.click("img/cancel.png")
                 sleep(0.3)

        # 2. Click findgear1.png if visible (Main menu Gear button)
        self.capture_screen()
        if self.exists_in_cache("img/findgear1.png"):
            if not self.wait_and_click_image("findgear1.png", timeout=10):
                print(f"[{self.device_id}] Failed to click findgear1.png")
                return set()
            sleep(0.5)
        
        # 3. Click findgear2.png (Gear inventory tab)
        if not self.wait_and_click_image("findgear2.png", timeout=15):
            print(f"[{self.device_id}] Failed to find findgear2.png")
            return set()
        
        # 4. Click findgear3.png (Ranger gear button)
        if not self.wait_and_click_image("findgear3.png", timeout=15):
            print(f"[{self.device_id}] Failed to find findgear3.png")
            return set()

        # รอจอ Gear โหลดจริงก่อนเริ่มเช็ค: หา weapons1/weapons2 ไปเรื่อย ๆ
        # เจอตัวใดตัวหนึ่ง = จอมาแล้ว ค่อยเริ่มหา checkgear2
        # กันเคสเน็ตหลุด/จอโหลดช้าแล้วรีบสรุปว่าไม่มีของ ระหว่างรอเคลียร์ป๊อปอัพให้
        # เพดาน gear_wait_timeout วิ - เดิมเป็น while True เปล่า ๆ (คอมเมนต์เขียนไว้เองว่า
        # "ไม่มี timeout") พอ weapons1/weapons2 ไม่มาสักที thread ค้างตรงนี้ตลอดกาล
        # ทั้งที่ยังถือ lock ของไฟล์อยู่ = บอทดูเหมือนหยุดทำงาน แต่ไฟล์ยังค้างใน backup/
        gear_wait_timeout = config.get("gear_wait_timeout", 120)
        print(f"[{self.device_id}] [GEAR-WAIT] รอ weapons1/weapons2 โผล่ก่อนเริ่มเช็คเกียร์ (เพดาน {gear_wait_timeout} วิ)...")
        gear_wait_rounds = 0
        gear_wait_deadline = time.time() + gear_wait_timeout
        while True:
            if time.time() > gear_wait_deadline:
                print(f"[{self.device_id}] [GEAR-WAIT] weapons1/weapons2 ไม่มาใน {gear_wait_timeout} วิ - ไปต่อด้วย checkgear2 แทน (ไม่ค้างรอถาวร)")
                break
            self.capture_screen()
            if (self.exists_in_cache("img/weapons1.png", similarity=0.9)
                    or self.exists_in_cache("img/weapons2.png", similarity=0.9)):
                print(f"[{self.device_id}] [GEAR-WAIT] จอ Gear พร้อมแล้ว - เริ่มเช็คเกียร์")
                break
            self.check_floating_popups()
            gear_wait_rounds += 1
            if gear_wait_rounds % 30 == 0:
                print(f"[{self.device_id}] [GEAR-WAIT] ยังรอ weapons1/weapons2 อยู่ ({gear_wait_rounds} รอบ)")
            sleep(0.5)

        # Step 2: Read gear names with OCR (Linear, one-way scan)
        print(f"\n[{self.device_id}] Starting streamlined gear OCR check...")
        all_found_gears = set()
        
        # 1. Try initial screen scan (checkgear2/3 point)
        print(f"[{self.device_id}] [GEAR] Phase 1: checkgear2 -> checkgear3...")
        checkgear2_ok = self.wait_and_click_image("checkgear2.png", timeout=8, similarity=0.92)
        if not checkgear2_ok:
            # เปิดหน้ารายการ gear ไม่ขึ้นเลย - ส่วนใหญ่คือเน็ตหลุด/ป๊อปอัพบังตอน
            # เปลี่ยนจอ (fixnet เด้ง) - เคลียร์ป๊อปอัพ รอเกมโหลด แล้วเดินเข้าใหม่
            # อีกยกเดียวก่อนยอมสรุปว่าไม่มี gear ไม่งั้นไฟล์โดนตัดสินผิดเพราะเน็ตสะดุด
            print(f"[{self.device_id}] [GEAR] checkgear2 ไม่มา (เน็ตหลุด/ป๊อปอัพ?) - ลองเข้าหน้า gear ใหม่อีกยก")
            self.capture_screen()
            self.check_floating_popups()
            sleep(3)
            self.wait_and_click_image("findgear2.png", timeout=10)
            self.wait_and_click_image("findgear3.png", timeout=10)
            checkgear2_ok = self.wait_and_click_image("checkgear2.png", timeout=10, similarity=0.92)
        if checkgear2_ok:
            if self.wait_and_click_image("checkgear3.png", timeout=10, similarity=0.92):
                print(f"[{self.device_id}] [GEAR] Detailed view opened, scanning...")
                all_found_gears.update(self.check_gear_by_text())
                sleep(0.5)
        
        # 2. Sequential tab scan (Always move forward and scan all steps)
        # We explicitly wait and click each tab to ensure they are visited
        gear_tabs = ["weapons1.png", "weapons2.png"]
        for tab_img in gear_tabs:
            print(f"[{self.device_id}] [GEAR] Attempting to access tab: {tab_img}...")
            # Use lower similarity for tab buttons as they might be partially obscured or highlighted
            if self.wait_and_click_image(tab_img, timeout=10, similarity=0.90):
                print(f"[{self.device_id}] [GEAR] Tab {tab_img} opened, waiting for content...")
                sleep(1.2) # Increased to ensure gear icons load fully
                self.capture_screen()
                self.check_floating_popups()
                all_found_gears.update(self.check_gear_by_text())
                sleep(0.3)
            else:
                print(f"[{self.device_id}] [GEAR] Warning: Failed to find/click tab {tab_img}")
        
        # Return gear results (will be combined with ranger results in main_login)
        print(f"\n[{self.device_id}] Gear scan done. Found: {all_found_gears if all_found_gears else 'none'}")
        return all_found_gears

    def backup_to_not_found(self, filename, source_path):
        """Backup pref file to not-found folder (เปลี่ยน prefix ชื่อฮีโร่ -> noherofound)"""
        not_found_dir = "not-found"
        if not os.path.exists(not_found_dir):
            os.makedirs(not_found_dir)

        # ไม่เจอฮีโร่ -> เปลี่ยน prefix ชื่อฮีโร่เป็น noherofound (คง ruby[]+ticket[] ข้างหน้าไว้)
        import re
        # แยกส่วน tag ruby[]+ticket[] ข้างหน้าออกก่อน
        mtag = re.match(r'^((?:ruby\[[^\]]*\]\+)?(?:ticket\[[^\]]*\]\+)?)(.*)$', filename)
        tag_prefix, rest = mtag.group(1), mtag.group(2)
        # account id ขึ้นต้นด้วยตัวเลขเสมอ, prefix เป็นตัวอักษร -> ตัดตัวอักษรนำหน้าออก
        m = re.match(r'^(?:\(D\d+\))?[A-Za-z]*(\d.*)$', rest)
        if m:
            rest = "noherofound" + m.group(1)
        filename = tag_prefix + rest

        backup_path = os.path.join(not_found_dir, filename)
        
        # วิธีที่ได้ผล 100%: cp ไป /data/local/tmp → chmod → pull
        safe_dev = self.device_id.replace(":", "_")
        temp_remote = f"/data/local/tmp/backup_{safe_dev}.xml"
        
        try:
            self.adb_shell(f"su -c 'cp {source_path} {temp_remote}'")
            self.adb_shell(f"su -c 'chmod 666 {temp_remote}'")
            result = subprocess.run(
                [self.adb_cmd, '-s', self.device_id, 'pull', temp_remote, backup_path],
                capture_output=True, text=True
            )
            if result.returncode == 0:
                print(f"[{self.device_id}] Backed up to not-found: {backup_path}")
            else:
                print(f"[{self.device_id}] Backup failed: {result.stderr}")
            # Cleanup temp
            self.adb_shell(f"rm -f {temp_remote}")
        except Exception as e:
            print(f"[{self.device_id}] Backup error: {e}")

    def clear_and_restart(self):
        """Clear app and prepare for next file"""
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"], timeout=10)
        self._screen = None
        self._screen_color = None
        self._screen_raw_png = None
        self._screen_rgba = None
        sleep(0.5)

    def _click_fixid_ok(self, max_wait=3.0):
        """เจอ fixid (Authentication failed) -> กดปุ่ม OK (fixokk/fikcheck/fixok) ทันที"""
        deadline = time.time() + max_wait
        first = True
        while True:
            if not first:
                self.capture_screen()
            first = False
            for ok_img in ("img/fixokk.png", "img/fikcheck.png", "img/fixok.png"):
                if self.exists_in_cache(ok_img, similarity=0.8):
                    self.click(ok_img, similarity=0.8)
                    print(f"[{self.device_id}] [FIXID] กด {ok_img[4:]} ทันที -> ไปหา refresh ต่อ")
                    sleep(0.8)
                    return True
            if time.time() >= deadline:
                for ok_img in ("img/fixokk.png", "img/fikcheck.png", "img/fixok.png"):
                    m = self._best_match_any(self._screen, ok_img, self.NET_SCALES) if self._screen is not None else None
                    if m and m[0] >= 0.78:
                        self.tap(m[1], m[2])
                        print(f"[{self.device_id}] [FIXID] กด {ok_img[4:]} (scale x{m[3]:.2f}, {m[0]:.2f}) -> ไปหา refresh ต่อ")
                        sleep(0.8)
                        return True
                print(f"[{self.device_id}] [FIXID] ไม่เจอปุ่ม OK ใน {max_wait:.0f}s -> ไปหา refresh เลย")
                return False
            sleep(0.25)

    # =========================================================
    # Main Login
    # =========================================================
    def main_login(self, current_filename):
        print(f"[{self.device_id}] Starting Main Login...")
        self._login_fixid_count = 0  # Reset fixid counter for each new ID
        self._fixid_seen = False
        self._fixnet1_requeued = False
        self._need_restart = False
        self._wg_net_hits = 0
        self._wg_recover_n = 0       # โควตาเคลียร์แอป+ปิด/เปิด VPN เมื่อเจอ Unstable network (ต่อไอดี)
        
        # Clear app
        self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
        sleep(0.5)
        
        # เปิดแอปด้วย am start (เร็วกว่าและเสถียรกว่าคลิก icon.png)
        self.open_app()
        sleep(1)
        
        # === Black Screen Check หลังเปิดแอพ (15 วิ ถ้ายังดำ/เทา > 80% → clear + restart) ===
        for black_attempt in range(3):  # ลองได้ 3 ครั้ง
            black_start = time.time()
            is_stuck = False
            while time.time() - black_start < 10:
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
                print(f"[{self.device_id}] [BLACK] Dark screen 15s after launch! (attempt {black_attempt+1}/3) Clearing...")
                self._wg_strike("จอดำหลังเปิดเกม")
                self._proxy_verified_ok = False
                self._proxy_had_fail = True
                self.clear_and_restart()
                self.open_app()
                sleep(1)
            else:
                break  # แอพโหลดสำเร็จ ออกจาก loop
            
        loop_count = 0
        status = "unknown"
        event_passed = False  # หลังเจอ event.png แล้วหยุดเช็ค fixok
        event_popup_count = 0  # กัน event popup เด้งวนไม่จบ (จำกัดจำนวนครั้งที่กด)
        login_wall_start = time.time()
        restart_count = 0
        login_stage_start = time.time()
        event_first_seen_ts = None
        event_last_seen_ts = 0.0
        event_wait_satisfied = False
        
        while True:
            if getattr(self, "_fixnet1_requeued", False):
                self._fixnet1_requeued = False
                print(f"[{self.device_id}] [FIXNET1] ออกจาก main_login เพื่อวนไฟล์จาก input-id ใหม่")
                return "fixnet1_requeue"

            if (time.time() - login_wall_start) >= 360.0 or restart_count >= 5:
                print(f"[{self.device_id}] [TIMEOUT] ค้างหน้า login/fixnet นานเกินขีดจำกัด ({restart_count} รีสตาร์ท, {int(time.time() - login_wall_start)}s) -> สลับ Proxy แล้วข้ามไฟล์นี้")
                self._proxy_verified_ok = False
                self._proxy_had_fail = True
                self._need_tproxy_repair = True
                _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)
                return "timeout"

            if getattr(self, "_need_restart", False):
                restart_count += 1
                print(f"[{self.device_id}] [RESTART] Monitor/Net-recovery requested app restart (#{restart_count}) -> rotating proxy & relaunching...")
                self._need_restart = False
                self._proxy_verified_ok = False
                self._proxy_had_fail = True
                self._need_tproxy_repair = True
                self.clear_and_restart()
                self.open_app()
                login_stage_start = time.time()
                event_first_seen_ts = None
                event_last_seen_ts = 0.0
                event_wait_satisfied = False
                sleep(2)
                continue

            loop_count += 1
            if loop_count % 5 == 0:
                print(f"[{self.device_id}] Login loop iteration {loop_count}")

            self.capture_screen()

            # === เช็คว่าเกมยังรันอยู่จริงไหม (ทุกรอบ) ===
            try:
                pid_result = subprocess.run(
                    [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                    capture_output=True, text=True, timeout=5
                )
                if not pid_result.stdout.strip():
                    print(f"[{self.device_id}] [CRASH] App not running! Relaunching...")
                    self._proxy_verified_ok = False
                    self._proxy_had_fail = True
                    self.open_app()
                    login_stage_start = time.time()
                    event_first_seen_ts = None
                    event_last_seen_ts = 0.0
                    event_wait_satisfied = False
                    sleep(5)
                    continue
            except:
                pass

            # === fixid (Authentication failed) มาแล้ว -> กัน block fixokk ข้างล่างแย่งกดก่อน ===
            fixid_now = self.exists_in_cache("img/fixid.png", similarity=0.88)

            # ===== FLOATING POPUP CHECKS (กดแล้วทำงานต่อ) =====
            # checkline.png: ลำดับเช็คบล็อกพิเศษ
            if not fixid_now and self.exists_in_cache("img/checkline.png"):
                self.check_floating_popups()
                continue

            # fixnetv2.png: เจอก็กด แล้วรอกด fixnetv2ok.png
            if not fixid_now and self.exists_in_cache("img/fixnetv2.png", similarity=0.8):
                print(f"[{self.device_id}] [POPUP] fixnetv2.png detected in login loop, clicking...")
                self.click("img/fixnetv2.png", similarity=0.8)
                sleep(0.5)
                self.capture_screen()
                if self.exists_in_cache("img/fixnetv2ok.png", similarity=0.8):
                    self.click("img/fixnetv2ok.png", similarity=0.8)
                    sleep(0.3)
                continue

            # fixplay.png (PLAY): เช็คตลอดเหมือน fixnet - capture_screen() เคลียร์ให้แล้วทาง NET_POPUPS
            # (กดซ้ำจนหาย แล้วรอกด check-ok1.png ต่อ) ตรงนี้เผื่อหลุดมาถึง ส่งเข้าทางเดียวกัน
            if not fixid_now and self.exists_in_cache("img/fixplay.png", similarity=0.8) and not getattr(self, "_in_net_check", False):
                print(f"[{self.device_id}] [POPUP] fixplay.png detected in login loop, clearing via net-popup path...")
                self._in_net_check = True
                try:
                    self._netpopup_last_click = 0
                    _hit = self._dismiss_net_popup(self._screen)
                    if _hit:
                        self._clear_net_popup_loop(_hit)
                finally:
                    self._in_net_check = False
                continue

            # fixnet1.png / fixnet.png / fixnet-tiket.png: ส่งผ่าน _dismiss_net_popup
            if (not fixid_now
                    and (self.exists_in_cache("img/fixnet1.png", similarity=0.8)
                         or self.exists_in_cache("img/fixnet.png", similarity=0.8))
                    and not getattr(self, "_in_net_check", False)):
                self._in_net_check = True
                try:
                    self._netpopup_last_click = 0
                    _hit = self._dismiss_net_popup(self._screen, scales=self.NET_SCALES)
                    if _hit and not getattr(self, "_fixnet1_requeued", False):
                        self._clear_net_popup_loop(_hit)
                finally:
                    self._in_net_check = False
                continue

            # fixnetv3.png Check in login loop
            if not fixid_now and self.exists_in_cache("img/fixnetv3.png", similarity=0.8) and self._wg_request_net_recover("login loop"):
                continue                      # ปิดเกม + ปิด/เปิด VPN + เปิดเกมใหม่แล้ว (wg_once=1 จะไม่ทำ -> กดแบบเดิม)
            if not fixid_now and self.exists_in_cache("img/fixnetv3.png", similarity=0.8):
                print(f"[{self.device_id}] [POPUP] fixnetv3.png detected in login loop! Tapping (472, 361)...")
                if self._maybe_rotate_on_net_popup("fixnetv3"):
                    if getattr(self, "_need_restart", False):
                        continue
                    sleep(0.25)
                self._adb_tap(472, 361)   # ป๊อปอัพเน็ต: กดผ่าน adb ตรง ๆ เหมือน bot-tiket
                sleep(0.5)
                continue

            # === fixokk.png Persistence Check (รอค้างครบ 5 วิ ถึงจะกด) — ยกเว้น popup fixid (กดผ่าน _click_fixid_ok ด้านล่าง) ===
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
                    sleep(0.5)
            else:
                self._fixokk_start_time = None

            # === alert2.png Persistence Check (รอค้างครบ 25 วิ ให้ clear app แล้วเปิดใหม่ - เหมือน login.py v5.9.141+) ===
            if self.exists_in_cache("img/alert2.png", similarity=0.8):
                if not hasattr(self, '_alert2_start_time') or self._alert2_start_time is None:
                    self._alert2_start_time = time.time()
                    print(f"[{self.device_id}] Detected alert2.png... waiting 25s to clear app")
                elif time.time() - self._alert2_start_time >= 25:
                    print(f"[{self.device_id}] ⚠️ alert2.png ค้างอยู่ครบ 25 วินาที! เคลียร์แอพและเข้าใหม่...")
                    if not _direct_game_only() and (_webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))):
                        self._proxy_verified_ok = False
                        self._proxy_had_fail = True
                        self._need_tproxy_repair = True
                    self._wg_strike("LINE GAME ค้าง")
                    self.clear_and_restart()
                    self.open_app()
                    self._alert2_start_time = None
                    login_stage_start = time.time()
                    event_first_seen_ts = None
                    event_last_seen_ts = 0.0
                    event_wait_satisfied = False
                    sleep(1)
                    continue
            else:
                self._alert2_start_time = None

            # === fixid1.png → failed ทันที ===
            if self.exists_in_cache("img/fixid1.png", similarity=0.9):
                print(f"[{self.device_id}] Found fixid1.png! -> login-failed immediately")
                self._login_fixid_count = 0
                return "failed"

            # === fixid.png Check (เช็คทุกรอบ) -> กด fixokk/fikcheck/fixok ทันที -> refresh -> check ===
            if fixid_now:
                self._fixid_seen = True   # จำไว้: ต่อจากนี้เจอ fixokk กดทันที
                self._fixokk_start_time = None
                # 1) กด OK ปิด popup fixid ก่อนเลย (รองรับทั้ง fixokk.png, fikcheck.png, fixok.png)
                self._click_fixid_ok()
                # Authentication failed ตอนต่อ VPN = IP นี้โดนบล็อก -> ปิดเกม + เปลี่ยน IP ทันที + เปิดเกมใหม่ (config "wg_fixid_switch")
                if (int(config.get("wg_fixid_switch", 1) or 0)
                        and self._wg_request_net_recover("Authentication failed", switch_now=True)):
                    self._login_fixid_count = 0
                    sleep(2)
                    continue
                self._login_fixid_count += 1
                print(f"[{self.device_id}] Found fixid.png ({self._login_fixid_count}/15), OK -> refresh -> check...")

                _has_ws_fx = (not _direct_game_only()) and (
                    _webshare_mode() or bool(_iter_ws_bridge_control_ports(device_id=self.device_id))
                )
                if _has_ws_fx and self._login_fixid_count in (2, 4, 6, 8, 10, 12):
                    self._proxy_verified_ok = False
                    self._proxy_had_fail = True
                    self._net_last_rot_ts = time.time()
                    _signal_host_vpn_rotate(f"alert2-clear {self.device_id}", device_id=self.device_id)
                
                if self._login_fixid_count >= 15:
                    print(f"[{self.device_id}] fixid limit reached (15 times)! Failing...")
                    if _has_ws_fx:
                        self._proxy_verified_ok = False
                        self._proxy_had_fail = True
                        self._net_last_rot_ts = time.time()
                        print(f"[{self.device_id}] [WEBSHARE] ติด fixid ครบ 15 รอบ -> สลับ Proxy ทันที!")
                        _signal_host_vpn_rotate(f"fixid-15 {self.device_id}", device_id=self.device_id)
                    self._wg_auth_failed()
                    self._wg_strike("fixid ครบ 15")
                    self._login_fixid_count = 0
                    return "failed"
                
                # 2) กด refresh (ถ้าอยู่หน้า Title Screen ไม่มี refresh ก็ไม่เสียเวลารอ check 60 วิ)
                print(f"[{self.device_id}] Step 2: clicking refresh.png (10s timeout)...")
                clicked_refresh = False
                for _ in range(10): # Timeout ~5-10s
                    self.capture_screen()
                    if self.exists_in_cache("img/refresh.png", similarity=0.8):
                        self.click("img/refresh.png", similarity=0.8)
                        print(f"[{self.device_id}] Clicked refresh.png")
                        self._wg_after_refresh()
                        clicked_refresh = True
                        sleep(0.5)
                        break
                    if self.exists_in_cache("img/check.png", similarity=0.85):
                        clicked_refresh = True
                        break
                    if self.exists_in_cache("img/fixid.png", similarity=0.88):
                        break
                    sleep(0.4)
                
                if not clicked_refresh:
                    _sc = self._match_score("img/refresh.png")
                    _shot = self._save_debug_screen("refresh-miss")
                    print(f"[{self.device_id}] [REFRESH] ไม่เจอ refresh.png (คะแนนสูงสุด {_sc:.2f} / ต้องการ 0.80)"
                          + (f" - เก็บภาพไว้ที่ {_shot}" if _shot else ""))
                    continue

                # 3) รอ check.png (20s timeout เหมือน login.py) แล้วกด
                print(f"[{self.device_id}] Step 3: waiting for check.png (20s timeout)...")
                check_wait_start = time.time()
                while time.time() - check_wait_start < 20:
                    self.capture_screen()
                    if getattr(self, "_fixnet1_requeued", False):
                        break
                    if self.exists_in_cache("img/fixid.png", similarity=0.88):
                        print(f"[{self.device_id}] Found fixid.png while waiting for check! Re-routing...")
                        break
                    _early_ok = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                    if _early_ok:
                        print(f"[{self.device_id}] Found {_early_ok[4:]} while waiting for check -> กดและวนต่อ")
                        self.click(_early_ok, similarity=0.8)
                        sleep(0.5)
                        break
                    if self.exists_in_cache("img/check.png"):
                        print(f"[{self.device_id}] Found check.png! Clicking...")
                        self.click("img/check.png")
                        sleep(0.5)
                        # หลังกด check -> รอดู fixid ก่อน 2 วิ
                        found_fixid_after_check = False
                        for _ in range(4):
                            self.capture_screen()
                            if self.exists_in_cache("img/fixid.png", similarity=0.88):
                                print(f"[{self.device_id}] Found fixid.png right after check! Re-routing...")
                                found_fixid_after_check = True
                                break
                            _ok_hit = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                            if _ok_hit:
                                print(f"[{self.device_id}] Found {_ok_hit[4:]} after check -> กด!")
                                self.click(_ok_hit, similarity=0.8)
                                found_fixid_after_check = True
                                break
                            sleep(0.5)
                        
                        if found_fixid_after_check:
                            break

                        if self.exists_in_cache("img/fikcheck.png", similarity=0.8):
                            print(f"[{self.device_id}] Found fikcheck.png after check! Clicking...")
                            self.click("img/fikcheck.png", similarity=0.8)
                            sleep(0.5)
                        break
                    sleep(0.5)
                
                continue

            # === เจอ refresh.png (ไม่มี fixid) -> กด refresh -> check ===
            if self.exists_in_cache("img/refresh.png", similarity=0.8):
                print(f"[{self.device_id}] Found refresh.png (no fixid), clicking refresh -> check...")
                self.click("img/refresh.png", similarity=0.8)
                self._wg_after_refresh()
                sleep(0.5)
                
                check_wait_start = time.time()
                while time.time() - check_wait_start < 20:
                    self.capture_screen()
                    if getattr(self, "_fixnet1_requeued", False):
                        break
                    if self.exists_in_cache("img/fixid.png", similarity=0.88):
                        print(f"[{self.device_id}] Found fixid.png while waiting for check! Re-routing...")
                        break
                    _early_ok = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                    if _early_ok:
                        print(f"[{self.device_id}] Found {_early_ok[4:]} while waiting for check -> กดและวนต่อ")
                        self.click(_early_ok, similarity=0.8)
                        sleep(0.5)
                        break
                    if self.exists_in_cache("img/check.png"):
                        print(f"[{self.device_id}] Found check.png! Clicking...")
                        self.click("img/check.png")
                        sleep(0.5)
                        # หลังกด check -> รอดู fixid ก่อน 2 วิ
                        found_fixid_after_check = False
                        for _ in range(4):
                            self.capture_screen()
                            if self.exists_in_cache("img/fixid.png", similarity=0.88):
                                print(f"[{self.device_id}] Found fixid.png right after check! Re-routing...")
                                found_fixid_after_check = True
                                break
                            _ok_hit = next((p for p in ("img/fixokk.png", "img/fixok.png") if self.exists_in_cache(p, similarity=0.8)), None)
                            if _ok_hit:
                                print(f"[{self.device_id}] Found {_ok_hit[4:]} after check -> กด!")
                                self.click(_ok_hit, similarity=0.8)
                                found_fixid_after_check = True
                                break
                            sleep(0.5)
                        
                        if found_fixid_after_check:
                            break
 
                        if self.exists_in_cache("img/fikcheck.png", similarity=0.8):
                            print(f"[{self.device_id}] Found fikcheck.png after check! Clicking...")
                            self.click("img/fikcheck.png", similarity=0.8)
                            sleep(0.3)
                        break
                    sleep(0.5)
                
                continue
            # ====================================================

            # Crash Check: ใช้ pidof + open_app แทนคลิก icon.png
            try:
                pid_result = subprocess.run(
                    [self.adb_cmd, "-s", self.device_id, "shell", "pidof", "com.linecorp.LGRGS"],
                    capture_output=True, text=True, timeout=5
                )
                if not pid_result.stdout.strip():
                    print(f"[{self.device_id}] App crashed during login. Relaunching...")
                    self.open_app()
                    sleep(1)
                    loop_count = 0
                    continue
            except:
                pass
            
            # fixalerterror1 Check
            if self.exists_in_cache("img/fixalerterror1.png"):
                print(f"[{self.device_id}] Alert error detected. Dimissing...")
                self.click("img/fixalerterror1.png")
                sleep(0.5)
                loop_count = 0
                continue

            # fixcak.png Check
            if self.exists_in_cache("img/fixcak.png"):
                print(f"[{self.device_id}] Fixcak detected (fix bug login). Dismissing...")
                self.click("img/fixcak.png")
                sleep(0.5)
                loop_count = 0
                continue
                
            # ไก่บี้ทุกแบบ
            kaiby_hit = self.find_kaiby(similarity=0.8)
            if kaiby_hit:
                print(f"[{self.device_id}] ⚠️ พบ {kaiby_hit}! (ไก่บี้เด้งระหว่าง Login) เคลียร์แอพและส่งเข้าโฟลเดอร์ kaiby...")
                self.clear_and_restart()
                sleep(0.5)
                return "kaiby"

            # *** SUCCESS -> Just Login and Backup ***
            if self.exists_in_cache("img/stoplogin.png", similarity=0.8):
                print(f"[{self.device_id}] Login successful! (stoplogin detected)")
                self._wg_past_login = True
                self._proxy_verified_ok = True
                self._proxy_had_fail = False
                self._net_popup_streak = 0
                self._wg_ok()
                self._wg_auth_fail = 0
                if int(config.get("wg_after_login", 0) or 0):
                    self._ensure_wireguard()   # ล็อกอินผ่านแล้ว -> ค่อยต่อ VPN (เซิร์ฟ LINE ไม่ยอมให้ล็อกอินผ่าน VPN)
                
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
                        sleep(0.5)
                    
                    if kaibyswap_found:
                        print(f"[{self.device_id}] ⚠️ Found kaibyswap_shop.png! Returning kaiby...")
                        self.clear_and_restart()
                        return "kaiby"
                # ====================================================================

                print(f"[{self.device_id}] [DEBUG] Modes -> do_ranger={self.do_ranger}, do_gear={self.do_gear}")
                
                ranger_results = {}
                gear_results = set()
                
                # Run ranger process first if enabled
                if self.do_ranger:
                    print(f"[{self.device_id}] [DEBUG] Starting Ranger scan...")
                    ranger_results = self.process_find_ranger(current_filename)
                    print(f"[{self.device_id}] [DEBUG] Ranger results: {ranger_results}")
                    if getattr(self, "_fixnet1_requeued", False):
                        self._fixnet1_requeued = False
                        return "fixnet1_requeue"
                else:
                    print(f"[{self.device_id}] [DEBUG] Ranger scan SKIPPED (do_ranger={self.do_ranger})")
                
                # Then run gear process if enabled
                if self.do_gear:
                    self.update_gui_status("Checking Gear")
                    print(f"[{self.device_id}] Starting Gear scan (do_gear={self.do_gear})...")
                    gear_results = self.process_check_gear(current_filename, ranger_results)
                    print(f"[{self.device_id}] Gear scan done. Found: {gear_results}")
                    if getattr(self, "_fixnet1_requeued", False):
                        self._fixnet1_requeued = False
                        return "fixnet1_requeue"
                else:
                    print(f"[{self.device_id}] Gear scan SKIPPED (do_gear={self.do_gear})")
                
                # Ruby and Ticket Check
                ruby_count = None
                ticket_count = None
                is_rt_enabled = (config.get("check_ruby_ticket", 0) == 1) or (config.get("find_all", 1) == 1)
                
                if is_rt_enabled:
                    self.update_gui_status("Ruby/Ticket Check")
                    print(f"[{self.device_id}] Starting Resource check (is_rt_enabled={is_rt_enabled})...")
                    ruby_count, ticket_count = self.process_check_ruby_ticket()
                    print(f"[{self.device_id}] Resource check done. Ruby: {ruby_count}, Ticket: {ticket_count}")
                    if getattr(self, "_fixnet1_requeued", False):
                        self._fixnet1_requeued = False
                        return "fixnet1_requeue"
                
                # Combine results and backup
                filename = self.current_original_filename or "unknown.xml"
                
                # Handle Ruby/Ticket in filename — ย้าย tag มาไว้ข้างหน้า: ruby[]+ticket[]+ชื่อ
                import re
                # strip tag ruby/ticket เดิม (อยู่หน้าหรือหลังก็ได้) ให้เหลือชื่อ base สะอาด
                base = os.path.splitext(filename)[0]
                base = re.sub(r'\+?ruby\[[^\]]*\]', '', base)
                base = re.sub(r'\+?ticket\[[^\]]*\]', '', base)
                base = re.sub(r'\+{2,}', '+', base).strip('+')
                clean_filename = base + ".xml"
                if ruby_count is not None or ticket_count is not None:
                    ruby_str = ruby_count if ruby_count else "0"
                    ticket_str = ticket_count if ticket_count else "0"
                    filename = f"ruby[{ruby_str}]+ticket[{ticket_str}]+{base}.xml"
                else:
                    filename = clean_filename
                
                source_path = "/data/data/com.linecorp.LGRGS/shared_prefs/_LINE_COCOS_PREF_KEY.xml"
                
                # Create subfolder name from all found items
                all_names_list = []
                if ranger_results:
                    all_names_list.extend(ranger_results.values())
                if gear_results:
                    all_names_list.extend(gear_results)
                
                found_names = "+".join(sorted(set(all_names_list))) if all_names_list else "unknown"
                print(f"[{self.device_id}] [DEBUG] all_names_list={all_names_list}, found_names={found_names}")
                
                # Determine category folder name
                has_ranger = len(ranger_results) > 0
                has_gear = len(gear_results) > 0
                print(f"[{self.device_id}] [DEBUG] has_ranger={has_ranger}, has_gear={has_gear}")
                
                category = "unknown"
                if has_gear and has_ranger:
                    category = "gear+ranger"
                elif has_gear:
                    category = "gear only"
                elif has_ranger:
                    count = len(ranger_results)
                    category = "ranger" if count == 1 else f"ranger({count})"
                
                print(f"[{self.device_id}] [DEBUG] category={category}")
                
                if category != "unknown":
                    msg = f"[{self.device_id}] 🏆 Success! Found {category}: {found_names}"
                    print(msg)
                    
                    # ALWAYS update hero stats for shared Dashboard (even in CLI mode)
                    ui_stats.update_hero(found_names)
                    
                    # chmod for pull (วิธีที่ได้ผล 100%: cp → tmp → chmod → pull)
                    safe_dev = self.device_id.replace(":", "_")
                    temp_remote = f"/data/local/tmp/backup_{safe_dev}.xml"
                    self.adb_shell(f"su -c 'cp {source_path} {temp_remote}'")
                    self.adb_shell(f"su -c 'chmod 666 {temp_remote}'")
                    
                    # Create backup folder structure: backup-id/category/found_names
                    backup_dir = os.path.join("backup-id", category, found_names)
                    if not os.path.exists(backup_dir):
                        os.makedirs(backup_dir)
                    
                    # Delete old files for the same account to avoid accumulation (as requested)
                    clean_base = os.path.splitext(clean_filename)[0]
                    if os.path.exists(backup_dir):
                        for old_f in os.listdir(backup_dir):
                            # match ทั้งชื่อเก่า (tag ข้างหลัง) และใหม่ (tag ข้างหน้า) ด้วย account base
                            is_match = old_f.endswith(".xml") and (
                                old_f == (clean_base + ".xml")
                                or old_f.startswith(clean_base + "+")          # เก่า: base+ruby[]+ticket[]
                                or old_f.endswith("+" + clean_base + ".xml")   # ใหม่: ruby[]+ticket[]+base
                            )
                            if is_match:
                                try:
                                    os.remove(os.path.join(backup_dir, old_f))
                                except:
                                    pass

                    # Pull file
                    dst = os.path.join(backup_dir, filename)
                    result = subprocess.run(
                        [self.adb_cmd, '-s', self.device_id, 'pull', temp_remote, dst],
                        capture_output=True, text=True
                    )
                    
                    if result.returncode == 0:
                        print(f"[{self.device_id}] ✓ Backed up to: {dst}")
                    else:
                        print(f"[{self.device_id}] ✗ Backup failed: {result.stderr}")
                    # Cleanup temp
                    self.adb_shell(f"rm -f {temp_remote}")
                else:
                    # No results from either ranger or gear -> backup to not-found
                    msg = f"[{self.device_id}] ไม่เจอ Ranger/Gear ที่ต้องการ"
                    print(msg)
                    
                    # ALWAYS update hero stats for shared Dashboard (even in CLI mode)
                    ui_stats.update_hero("ไม่เจอ")
                    
                    print(f"[{self.device_id}] No results from ranger or gear - backing up to not-found")
                    self.backup_to_not_found(filename, source_path)
                
                # Clear app and restart (Wait 8s as requested by user to ensure completion)
                print(f"[{self.device_id}] Success! Waiting 8s before clearing...")
                sleep(8.0)
                self.clear_and_restart()
                return "success"
                
            # ไก่บี้ทุกแบบ (High Priority)
            reason = self.find_kaiby()
            if reason:
                print(f"[{self.device_id}] {reason} detected! Stopping login...")
                return "kaiby"

            # Failed
            if self.exists_in_cache("img/login-failed.png"):
                print(f"[{self.device_id}] Login failed (login-failed.png detected)")
                self._proxy_verified_ok = False
                self._proxy_had_fail = True
                _signal_host_vpn_rotate(f"alert2-clear login-failed {self.device_id}", device_id=self.device_id)
                self._wg_strike("login failed")
                self._login_fixid_count = 0
                return "failed"
                
            # Error/Reset
            error_found = self.check_error_images()
            
            if error_found:
                print(f"[{self.device_id}] Error image found: {error_found}. Resetting...")
                if error_found in ["fixbug", "unkhow"]:
                    img = "img/fixbuglogin.png" if error_found == "fixbug" else "img/unkhow.png"
                    self.click(img)
                    sleep(0.5)
                self.adb_run([self.adb_cmd, "-s", self.device_id, "shell", "am", "force-stop", "com.linecorp.LGRGS"])
                sleep(0.5)
                self.open_app()
                sleep(1)
                loop_count = 0
                login_stage_start = time.time()
                event_first_seen_ts = None
                event_last_seen_ts = 0.0
                event_wait_satisfied = False
                continue
            
            # === fixok.png Check (เช็คตลอด แต่หยุดหลัง event) ===
            if not event_passed and self.exists_in_cache("img/fixok.png"):
                print(f"[{self.device_id}] Found fixok.png! Clicking...")
                self.click("img/fixok.png")
                sleep(1)
                continue

            # Event / Popups:
            # 1) ช่วง 10 วินาทีแรกก่อนเจอ stoplogin.png -> ไม่ค้นหา event.png เลย
            # 2) หลัง 10 วินาที -> ถ้าเจอ event.png ให้จับเวลาก่อน ต้องค้างเกิน 15 วิ ค่อยลองกดแล้วทำงานต่อปกติ
            if event_wait_satisfied or (time.time() - login_stage_start >= 10.0):
                if self.exists_in_cache("img/event.png"):
                    _now_ev = time.time()
                    if not event_wait_satisfied:
                        if event_first_seen_ts is None:
                            event_first_seen_ts = _now_ev
                            event_last_seen_ts = _now_ev
                            print(f"[{self.device_id}] [EVENT] พบ event.png -> รอครบ 15 วิ ก่อนลองกด (ยังหา stoplogin ต่อ)...")
                        else:
                            event_last_seen_ts = _now_ev
                            _held = _now_ev - event_first_seen_ts
                            if _held > 15.0:
                                event_wait_satisfied = True
                                event_first_seen_ts = None
                                event_passed = True
                                event_popup_count += 1
                                print(f"[{self.device_id}] [EVENT] เจอ event.png เกิน 15 วิ ({_held:.1f}s) -> ลองกดแล้วทำงานต่อปกติ...")
                                self.click("img/event.png")
                                sleep(0.5)
                                self.adb_shell("input keyevent 4")
                                sleep(1)
                                self.capture_screen()
                                if self.exists_in_cache("img/cancel.png"):
                                    print(f"[{self.device_id}] Cancel button after event. Clicking...")
                                    self.click("img/cancel.png")
                                    sleep(1)
                                continue
                    else:
                        event_passed = True  # หลังจากนี้หยุดเช็ค fixok
                        event_popup_count += 1
                        if event_popup_count > 15:
                            if event_popup_count == 16:
                                print(f"[{self.device_id}] Event popup keeps returning (>15) - stop clicking, let timeout handle it")
                        else:
                            print(f"[{self.device_id}] Event popup detected ({event_popup_count}/15). Clicking then Back...")
                            self.click("img/event.png")
                            sleep(0.5)
                            self.adb_shell("input keyevent 4")  # Back button
                            sleep(1)

                            # เช็ค cancel.png เฉพาะหลังเจอ event เท่านั้น
                            self.capture_screen()
                            if self.exists_in_cache("img/cancel.png"):
                                print(f"[{self.device_id}] Cancel button after event. Clicking...")
                                self.click("img/cancel.png")
                                sleep(1)
                            continue
                elif event_first_seen_ts is not None and (time.time() - event_last_seen_ts) > 2.5:
                    event_first_seen_ts = None
            
            sleep(0.5)
            # ทุก 100 รอบที่ไม่มีการ match (= ค้างหน้า splash/LINE login) -> restart app ครั้งเดียว
            # แล้วถ้ายังไม่ขึ้นค่อย timeout ที่ 300 รอบ (= ~2.5 นาที) แทนรอครบ 500 (~4 นาที)
            if loop_count == 100 and not event_passed:
                print(f"[{self.device_id}] [STUCK] 100 iter no progress - force relaunch app")
                try:
                    self._proxy_verified_ok = False
                    self._proxy_had_fail = True
                    self._need_tproxy_repair = True
                    self.clear_and_restart()
                    self.open_app()
                    login_stage_start = time.time()
                    event_first_seen_ts = None
                    event_last_seen_ts = 0.0
                    event_wait_satisfied = False
                    sleep(3)
                except Exception as e:
                    print(f"[{self.device_id}] [STUCK] relaunch failed: {e}")
            if loop_count > 300:
                print(f"[{self.device_id}] Login timeout after 300 iterations (~2.5 min)")
                self._proxy_verified_ok = False
                self._proxy_had_fail = True
                _signal_host_vpn_rotate(f"alert2-clear login-timeout {self.device_id}", device_id=self.device_id)
                status = "timeout"
                return status
        
        return status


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


if __name__ == "__main__":
    _disable_console_quick_edit()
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
    parser.add_argument("--net-mode", type=str, help="โหมดเน็ต: 1=ExpressVPN/WG, 2=Proxy Webshare, 3=ไม่ใช้ VPN/Proxy")
    args = parser.parse_args()

    print(f"=== Auto Ranger+Gear Script v{BOT_VERSION} ===")
    print(f"[VERSION] v{BOT_VERSION} | ไฟล์แก้ล่าสุด {time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(os.path.abspath(__file__))))}")
    load_config()

    # === สลับโหมดอัตโนมัติตาม config / ไฟล์ proxy (เหมือน login.py เป๊ะ) ===
    # - direct_game_only=1 -> ไม่ใช้ Proxy / ไม่ใช้ VPN เด็ดขาด
    # - พบ Webshare user:pass หรือ pc_proxy1..99 / proxy.txt -> โหมด 2 (Proxy Webshare)
    # - ไม่พบ -> โหมด 1 (ExpressVPN)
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
                    subprocess.run(["taskkill", "/F", "/IM", "swap_bot.exe"],
                                   capture_output=True, timeout=4, check=False, **_kw)
                    subprocess.run(
                        ["powershell", "-NoProfile", "-Command",
                         "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
                         "Where-Object { $_.CommandLine -like '*swap_bot.py*' } | "
                         "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                        capture_output=True, timeout=6, check=False, **_kw
                    )
                except Exception:
                    pass
        else:
            print("[NET-MODE] โหมด 3 = ไม่ใช้ VPN/Proxy (ข้าม swap_bot.py - ใช้ IP เครื่องตรง ๆ)")

    if args.minimized:
        try:
            import ctypes
            # SW_MINIMIZE = 6 or SW_HIDE = 0. Using 2 (SW_SHOWMINIMIZED) or 6.
            # 2 is show minimized, 0 is hide. Let's use 2 as requested "minimized".
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 2)
        except: pass
    
    # ลบไฟล์ .lock ทั้งหมดตอนเริ่มรัน (ทั้ง backup/ และ temp/)
    cleanup_count = 0
    # 1. ลบ lock เก่าที่อาจค้างในโฟลเดอร์คิว (รวมโฟลเดอร์ย่อย — ข้ามถ้าเจ้าของ PID อื่นยังรันอยู่)
    for queue_folder in queue_folder_paths():
        if not os.path.exists(queue_folder):
            continue
        for _r, _d, _fs in os.walk(queue_folder):
            for _fn in _fs:
                if _fn.lower().endswith(".lock"):
                    lf = os.path.join(_r, _fn)
                    try:
                        pid, _ = RangerGearBot._lock_owner(lf)
                        if pid > 0 and pid != os.getpid() and RangerGearBot._pid_alive(pid):
                            continue
                        os.remove(lf)
                        cleanup_count += 1
                    except Exception:
                        pass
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
    # 2c. ล้างการจองไฟล์ WireGuard ของรอบก่อน (แต่ละจอจะจองใหม่ไม่ซ้ำกัน)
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
                print(f"[DEV] เจอแล้ว {len(devices)}/{running_vms} จอ - รอจอที่เหลืออีก 2s แล้วสแกนใหม่...")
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

    # === ตั้งค่าจอ MuMu ให้ตรง config ก่อนเริ่ม (default 960x540 dpi 160) ===
    try:
        if ensure_screen_resolution(devices):
            if relaunch_self("ตั้งค่าจอใหม่แล้ว"):
                sys.exit(0)
            redetect = [d for d in get_connected_devices()
                        if d.startswith("emulator-") or d.startswith("127.0.0.1:")]
            if redetect:
                devices = redetect
                print(f"[INFO] Devices after screen fix ({len(devices)}): {', '.join(devices)}")
    except Exception as e:
        print(f"[SCREEN] ตั้งค่าจอไม่สำเร็จ: {e} - ไปต่อตามปกติ")

    # === ตั้งค่า Proxy Webshare หรือล้าง Proxy เก่า (เหมือน login.py เป๊ะ) ===
    _ws_manager = None
    if _webshare_mode():
        _ws_pool = load_proxy_pool()
        if not _ws_pool:
            print(f"{Fore.YELLOW}[WEBSHARE] ❌ ไม่พบ proxy ใน proxy.txt (หรือไฟล์ว่าง) - รันต่อโดยไม่ตั้ง proxy{Style.RESET_ALL}")
            os.environ["LGR_NET_MODE"] = "3"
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
            _ws_threads = []
            for _d in devices:
                _p = _webshare_port_for_device(_d)
                if _p:
                    _t = threading.Thread(target=_webshare_setup_tproxy, args=(adb_path, _d, _p), daemon=True)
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
    # use_host_vpn=1: VPN อยู่บน Windows host - ข้าม auto-gen (ไม่แตะโฟลเดอร์ wg/)
    # wg_auto_gen=0: Proton mode - wg_gen ใช้ไม่ได้กับ Proton conf (ไม่มี PresharedKey)
    if (int(config.get("wg_enabled", 1) or 0)
            and int(config.get("wg_auto_gen", 1) or 0)
            and not int(config.get("use_host_vpn", 0) or 0)):
        try:
            import wg_gen
            _mach = int(config.get("wg_machine", 0) or 0)   # เลขเครื่อง (หลายเครื่องใช้กุญแจเดียวกัน) 0 = ปิด
            _per = int(config.get("wg_per_machine", 0) or 0) or (len(devices) + int(config.get("wg_gen_spare", 2)))
            wg_gen.generate(_per, config.get("wg_gen_countries") or None, str(config.get("wg_dir", "wg")), _mach,
                            str(config.get("wg_account", "") or "").strip() or None,   # เลือกบัญชี: wg_accounts/<ชื่อ>/
                            int(config.get("wg_total_machines", 30) or 30))
        except Exception as e:
            print(f"[WG-GEN] สร้างไฟล์อัตโนมัติไม่สำเร็จ: {e}")

    # Prepare OCR
    find_ranger = config.get("find_ranger", 0)
    find_gear = config.get("find_gear", 0)
    find_all = config.get("find_all", 1)
    if find_gear or find_all:
        print("[INFO] Pre-loading OCR model...")
        try:
            get_ocr_reader()
            print("[OK] OCR model loaded.")
        except Exception as e:
            print(f"[WARN] Failed to load OCR: {e}")
    
    # Setup Queue (Still needed for GUI but threads will use directory scanning)
    # เดิมนับเฉพาะชั้นบนสุดของ backup/ เลยไม่ตรงกับที่บอทหยิบได้จริง
    total_files = 0
    for source_folder in queue_folder_paths():
        if not os.path.exists(source_folder):
            continue
        n = 0
        for _root, _dirs, _fs in os.walk(source_folder):
            n += len([f for f in _fs if f.lower().endswith(".xml")])
        total_files += n
        print(f"[FILE] Found {n} files in {source_folder} (รวมโฟลเดอร์ย่อย)")
    ui_stats.update(total=total_files)
    print(f"[FILE] คิวรวมทั้งหมด {total_files} ไฟล์")
    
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

    # CLI Mode
    print(f"\n{Fore.CYAN}Starting bot in CLI Mode...{Style.RESET_ALL}")
    
    threads = []
    # If device is specified, only run that one (useful for multi-window mode)
    targets = [args.device] if args.device else devices
    
    # ปล่อยพร้อมกัน start_batch ตัว แล้วเติมตัวถัดไปทันทีที่ตัวก่อนหน้าส่งสัญญาณพร้อม
    delay = float(config.get("thread_delay", 5))
    batch = max(1, int(config.get("start_batch", 4)))
    start_timeout = float(config.get("start_timeout", delay * 4))
    print(f"[INFO] Starting {len(targets)} threads: ปล่อยพร้อมกัน {batch} ตัว "
          f"แล้วต่อคิวทันทีที่แต่ละตัวพร้อม (เพดาน {start_timeout:.0f}s/ตัว)")
    ready_q = queue.Queue()
    inflight = 0
    for dev in targets:
        while inflight >= batch:
            try:
                print(f"[INFO] {ready_q.get(timeout=start_timeout)} พร้อมแล้ว")
            except queue.Empty:
                print(f"[WARN] ไม่มีสัญญาณพร้อมใน {start_timeout:.0f}s - ปล่อยตัวถัดไปเลย")
            inflight -= 1
        t = RangerGearBot(dev, args)
        t._ready_q = ready_q
        t.start()
        threads.append(t)
        inflight += 1
        
    try:
        for t in threads:
            t.join()
    except KeyboardInterrupt:
        print("\n[STOP] Keyboard Interrupt. Stopping...")
    print("\n[DONE] All tasks completed.")