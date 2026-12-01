"""
test ESC/BACK keyevent ลง emulator
usage: python test_esc.py [device]   (default 127.0.0.1:5557)
ยิง 5 รอบ: ESCAPE, BACK, ESCAPE+BACK, tap(480,460), menu
ดูในจอเกมว่า key ไหนทำให้ popup ปิด / cancel โผล่
"""
import os, subprocess, sys, time

DEV = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1:5557"

def _find_adb():
    env = os.environ.get("ADB")
    if env and os.path.exists(env):
        return env
    # static candidates
    cands = [
        "F:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "C:\\Program Files\\Netease\\MuMuPlayerGlobal-12.0\\shell\\adb.exe",
        "C:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "F:\\MuMuPlayerGlobal-12.0\\shell\\adb.exe",
        "D:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "E:\\Program Files\\Netease\\MuMuPlayer\\shell\\adb.exe",
        "C:\\Program Files\\Nox\\bin\\adb.exe",
        "C:\\Program Files (x86)\\Nox\\bin\\nox_adb.exe",
        "C:\\LDPlayer\\LDPlayer9\\adb.exe",
        "D:\\LDPlayer\\LDPlayer9\\adb.exe",
        "C:\\Program Files\\BlueStacks_nxt\\HD-Adb.exe",
        "C:\\Program Files (x86)\\Memu\\adb.exe",
    ]
    for p in cands:
        if os.path.exists(p):
            return p
    # search typical roots for adb.exe
    roots = [r"C:\Program Files", r"C:\Program Files (x86)",
             r"D:\\", r"E:\\", r"F:\\",
             os.path.expanduser("~\\AppData\\Local\\Android\\Sdk\\platform-tools")]
    for root in roots:
        if not os.path.exists(root): continue
        try:
            for dp, _, fns in os.walk(root):
                depth = dp[len(root):].count(os.sep)
                if depth > 4: continue
                for fn in fns:
                    if fn.lower() in ("adb.exe", "nox_adb.exe", "hd-adb.exe"):
                        return os.path.join(dp, fn)
        except Exception: pass
    return None

ADB = _find_adb()
if not ADB:
    print("[ERR] หา adb.exe ไม่เจอ")
    print("     set ADB=C:\\full\\path\\to\\adb.exe  แล้วรันใหม่")
    print("     หรือ (where adb) ใน cmd ดู path")
    sys.exit(1)
print(f"[ADB] using: {ADB}")

# connect ก่อน แล้วเช็ค devices
print(f"\n[CONNECT] {DEV}")
r = subprocess.run([ADB, "connect", DEV], capture_output=True, text=True, timeout=10)
print(f"  {r.stdout.strip()} {r.stderr.strip()}")
r = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=5)
print(f"[DEVICES]\n{r.stdout.strip()}")
if DEV not in r.stdout or "device\n" not in r.stdout.replace(DEV + "\t", DEV + "\t"):
    if DEV not in r.stdout:
        print(f"[ERR] {DEV} ยังไม่ติด - เปิด MuMu / เช็ค port ที่ใช้จริง")
        sys.exit(1)

def sh(cmd):
    full = [ADB, "-s", DEV, "shell"] + cmd.split()
    print(f"> {' '.join(full)}")
    r = subprocess.run(full, capture_output=True, text=True, timeout=5)
    if r.stdout.strip(): print(f"  stdout: {r.stdout.strip()}")
    if r.stderr.strip(): print(f"  stderr: {r.stderr.strip()}")
    return r

def wait(s, msg=""):
    print(f"[wait {s}s] {msg}")
    time.sleep(s)

print(f"=== testing on {DEV} ===")
sh("getprop ro.product.model")

print("\n--- 1) KEYCODE_ESCAPE x3 ---")
for i in range(3):
    sh("input keyevent KEYCODE_ESCAPE")
    time.sleep(0.8)
wait(2, "ดูจอ: popup ปิดมั้ย?")

print("\n--- 2) KEYCODE_BACK x3 ---")
for i in range(3):
    sh("input keyevent KEYCODE_BACK")
    time.sleep(0.8)
wait(2, "ดูจอ: popup ปิดมั้ย?")

print("\n--- 3) KEYCODE_MENU x1 ---")
sh("input keyevent KEYCODE_MENU")
wait(2)

print("\n--- 4) tap (480,460) 'TOUCH SCREEN' x3 ---")
for i in range(3):
    sh("input tap 480 460")
    time.sleep(0.8)
wait(2, "ดูจอ: story screen ผ่านไปมั้ย?")

print("\n--- 5) swipe กลางจอ ---")
sh("input swipe 480 540 480 300 200")
wait(2)

print("\n--- 6) check current focus window ---")
r = subprocess.run([ADB, "-s", DEV, "shell", "dumpsys", "window", "windows"],
                   capture_output=True, text=True, timeout=5)
for line in r.stdout.splitlines():
    if "mCurrentFocus" in line or "mFocusedApp" in line:
        print(f"  {line.strip()}")

print("\n=== done ===")
print("ถ้า ESC/BACK ปิด popup ได้ -> loop เรา work (อาจ sim detect cancel ผิด)")
print("ถ้า ESC/BACK ไม่ทำอะไร -> game ไม่ bind keyevent ต้อง tap cancel button โดยตรง")
