#!/usr/bin/env python3
"""
Proxy Splitter for LGR Bot (pc_proxy1.txt .. pc_proxy99.txt)
แบ่งไฟล์ proxy.txt ออกเป็นหลายเครื่องโดยไม่ซ้ำกันเลย (Zero Overlap)
เก็บผลลัพธ์ไว้ในโฟลเดอร์ proxy-split/ แล้วโยนไฟล์ของแต่ละเครื่องลงโฟลเดอร์หลัก
login.py จะตรวจจับ pc_proxy1..pc_proxy99 และใช้งานให้อัตโนมัติ
"""

import argparse
import os
import re
import sys
from pathlib import Path


def _endpoint_key(line: str) -> str:
    """ดึง key ของ proxy เพื่อตัดตัวซ้ำ (ip:port หรือข้อความเต็ม)"""
    s = line.strip()
    if "://" in s:
        after = s.split("://", 1)[1]
        host_port = after.rsplit("@", 1)[-1].split("/", 1)[0]
        return host_port.lower()
    if "@" in s:
        return s.rsplit("@", 1)[-1].lower()
    parts = s.split(":")
    if len(parts) >= 2 and parts[1].isdigit():
        return f"{parts[0].lower()}:{parts[1]}"
    return s.lower()


def load_unique_proxies(src_path: Path) -> tuple[list[str], int]:
    """อ่าน proxy ทั้งหมด ตัดบรรทัดว่าง/คอมเมนต์ และตัดซ้ำ คืนค่า (unique_list, dup_count)"""
    proxies: list[str] = []
    seen_keys: set[str] = set()
    dup_count = 0
    with src_path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            ln = raw.strip()
            if not ln or ln.startswith(("#", ";")):
                continue
            key = _endpoint_key(ln)
            if key in seen_keys:
                dup_count += 1
                continue
            seen_keys.add(key)
            proxies.append(ln)
    return proxies, dup_count


def find_source_proxy(script_dir: Path, explicit: str | None = None) -> Path | None:
    if explicit:
        p = Path(explicit).expanduser().resolve()
        return p if p.is_file() else None
    candidates = [
        script_dir / "proxy.txt",
        script_dir.parent / "proxy.txt",
        Path.cwd() / "proxy.txt",
    ]
    for c in candidates:
        if c.is_file():
            return c.resolve()
    return None


def split_proxies(proxies: list[str], num_pcs: int, out_dir: Path) -> list[tuple[Path, int]]:
    """แบ่ง proxy แบบ round-robin ให้แต่ละเครื่องได้ subnet กระจายเท่าๆ กันและไม่ซ้ำกันเลย"""
    out_dir.mkdir(parents=True, exist_ok=True)

    # ลบไฟล์ pc_proxy*.txt เก่าในโฟลเดอร์ proxy-split ก่อน กันไฟล์เก่าค้างปนกับรอบใหม่
    old_pat = re.compile(r"^pc_proxy\d+(\.txt)?$", re.IGNORECASE)
    removed = 0
    for f in out_dir.iterdir():
        if f.is_file() and old_pat.match(f.name):
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    if removed:
        print(f"[CLEAN] ลบไฟล์ pc_proxy เก่าออก {removed} ไฟล์")

    buckets: list[list[str]] = [[] for _ in range(num_pcs)]
    for idx, proxy in enumerate(proxies):
        buckets[idx % num_pcs].append(proxy)

    results: list[tuple[Path, int]] = []
    for i, items in enumerate(buckets, start=1):
        out_file = out_dir / f"pc_proxy{i}.txt"
        out_file.write_text("\n".join(items) + ("\n" if items else ""), encoding="utf-8")
        results.append((out_file, len(items)))
    return results


def main() -> int:
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        description="แบ่งไฟล์ proxy.txt เป็น pc_proxy1.txt .. pc_proxyN.txt (ไม่ซ้ำกัน)"
    )
    parser.add_argument("pcs", nargs="?", type=int, help="จำนวนเครื่องที่ต้องการแบ่ง (1-99)")
    parser.add_argument("-i", "--input", type=str, default=None, help="ไฟล์ proxy ต้นฉบับ (ค่าเริ่มต้น: proxy.txt)")
    parser.add_argument("-o", "--output", type=str, default=None, help="โฟลเดอร์ปลายทาง (ค่าเริ่มต้น: proxy-split/)")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    out_dir = Path(args.output).resolve() if args.output else script_dir

    print("=" * 56)
    print("   LGR Proxy Splitter (pc_proxy1 -> pc_proxy99)")
    print("=" * 56)

    src = find_source_proxy(script_dir, args.input)
    if not src:
        print("[ERROR] ไม่พบไฟล์ proxy.txt!")
        print(f"        กรุณาวาง proxy.txt ไว้ที่ {script_dir.parent} หรือ {script_dir}")
        return 1

    proxies, dups = load_unique_proxies(src)
    if not proxies:
        print(f"[ERROR] ไฟล์ {src} ไม่มีรายการ proxy ที่ใช้งานได้")
        return 1

    print(f"[INPUT]  ไฟล์ต้นฉบับ : {src}")
    print(f"[COUNT]  Proxy ไม่ซ้ำ : {len(proxies)} รายการ" + (f" (ตัดซ้ำออก {dups})" if dups else ""))
    print(f"[OUTPUT] โฟลเดอร์เก็บ : {out_dir}")
    print("-" * 56)

    num_pcs = args.pcs
    if num_pcs is None:
        while True:
            try:
                raw = input("ใส่จำนวนเครื่องที่ต้องการแบ่ง (1 - 99): ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nยกเลิกการทำงาน")
                return 0
            if raw.isdigit():
                val = int(raw)
                if 1 <= val <= 99:
                    num_pcs = val
                    break
            print("กรุณาใส่ตัวเลข 1 ถึง 99 เท่านั้น")
    elif not (1 <= num_pcs <= 99):
        print("[ERROR] จำนวนเครื่องต้องอยู่ระหว่าง 1 ถึง 99")
        return 1

    if num_pcs > len(proxies):
        print(f"[WARN] จำนวนเครื่อง ({num_pcs}) มากกว่าจำนวน Proxy ({len(proxies)}) — บางไฟล์จะว่าง")

    results = split_proxies(proxies, num_pcs, out_dir)

    print()
    print(f"[DONE] แบ่ง Proxy สำเร็จทั้งหมด {len(results)} เครื่อง (ไม่ซ้ำกัน 100%):")
    for fp, cnt in results:
        print(f"   - {fp.name:<16s} : {cnt:4d} proxy")
    print()
    print("วิธีใช้งาน:")
    print("  นำไฟล์ pc_proxyX.txt ของแต่ละเครื่องไปวางในโฟลเดอร์หลัก (ข้างๆ login.py)")
    print("  login.py จะตรวจจับ pc_proxy1..pc_proxy99 และเลือกใช้งานให้อัตโนมัติ (ทับ proxy.txt ให้เลย)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
