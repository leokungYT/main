#!/usr/bin/env python3
"""
Proxy Splitter GUI (Tkinter) + CLI for LGR Bot (pc_proxy1.txt .. pc_proxy99.txt)
แบ่งไฟล์ proxy ออกเป็นหลายเครื่องโดยไม่ซ้ำกันเลย (Zero Overlap)
- ดับเบิลคลิกเปิดเป็นหน้าต่าง UI เลือกไฟล์ต้นฉบับ + โฟลเดอร์ปลายทาง + จำนวนเครื่อง (1-99)
- หรือรันผ่าน CLI เช่น: python split_proxy.py 10 -i proxy.txt -o proxy-split
"""

import argparse
import os
import re
import subprocess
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


def split_proxies(
    proxies: list[str], num_pcs: int, out_dir: Path
) -> tuple[list[tuple[Path, int]], int]:
    """แบ่ง proxy แบบ round-robin ให้แต่ละเครื่องได้ subnet กระจายเท่าๆ กันและไม่ซ้ำกันเลย"""
    out_dir.mkdir(parents=True, exist_ok=True)

    # ลบไฟล์ pc_proxy*.txt เก่าในโฟลเดอร์ปลายทางก่อน กันไฟล์เก่าค้างปนกับรอบใหม่
    old_pat = re.compile(r"^pc_proxy\d+(\.txt)?$", re.IGNORECASE)
    removed = 0
    for f in out_dir.iterdir():
        if f.is_file() and old_pat.match(f.name):
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass

    buckets: list[list[str]] = [[] for _ in range(num_pcs)]
    for idx, proxy in enumerate(proxies):
        buckets[idx % num_pcs].append(proxy)

    results: list[tuple[Path, int]] = []
    for i, items in enumerate(buckets, start=1):
        out_file = out_dir / f"pc_proxy{i}.txt"
        out_file.write_text("\n".join(items) + ("\n" if items else ""), encoding="utf-8")
        results.append((out_file, len(items)))
    return results, removed


def run_gui(script_dir: Path, initial_input: str | None = None, initial_output: str | None = None) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext

    root = tk.Tk()
    root.title("LGR Proxy Splitter (pc_proxy1 -> pc_proxy99)")
    root.geometry("680x540")
    root.minsize(600, 480)
    root.configure(bg="#181a1f")

    BG = "#181a1f"
    CARD = "#22252d"
    FG = "#e8ecf2"
    MUTED = "#9aa4b2"
    ACCENT = "#2ea043"
    BLUE = "#2f81f7"
    ENTRY_BG = "#121418"

    default_src = find_source_proxy(script_dir, initial_input)
    default_out = Path(initial_output).resolve() if initial_output else script_dir

    src_var = tk.StringVar(value=str(default_src) if default_src else "")
    out_var = tk.StringVar(value=str(default_out))
    pcs_var = tk.StringVar(value="10")
    info_var = tk.StringVar(value="เลือกไฟล์ proxy ต้นฉบับเพื่อดูจำนวนรายการ")
    preview_var = tk.StringVar(value="")
    cached_proxies: list[str] = []

    # Header
    hdr = tk.Frame(root, bg=BG, pady=10, padx=14)
    hdr.pack(fill=tk.X)
    tk.Label(
        hdr,
        text="LGR Proxy Splitter (pc_proxy1 -> pc_proxy99)",
        font=("Segoe UI", 13, "bold"),
        bg=BG,
        fg=FG,
    ).pack(anchor=tk.W)
    tk.Label(
        hdr,
        text="แบ่งไฟล์ Proxy ให้แต่ละเครื่องไม่ซ้ำกัน 100% — โยน pc_proxyX.txt ลงโฟลเดอร์หลักแล้ว login.py จะใช้ให้อัตโนมัติ",
        font=("Segoe UI", 9),
        bg=BG,
        fg=MUTED,
    ).pack(anchor=tk.W, pady=(2, 0))

    # Form card
    card = tk.Frame(root, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground="#30363d")
    card.pack(fill=tk.X, padx=14, pady=(0, 10))
    card.columnconfigure(1, weight=1)

    def refresh_source_info(*_):
        cached_proxies.clear()
        p_str = src_var.get().strip()
        if not p_str:
            info_var.set("ยังไม่ได้เลือกไฟล์ proxy ต้นฉบับ")
            preview_var.set("")
            return
        p = Path(p_str)
        if not p.is_file():
            info_var.set("ไม่พบไฟล์นี้ — กรุณากดปุ่ม 'เลือกไฟล์...'")
            preview_var.set("")
            return
        try:
            proxies, dups = load_unique_proxies(p)
            cached_proxies.extend(proxies)
            extra = f" (ตัดซ้ำออก {dups})" if dups else ""
            info_var.set(f"พบ Proxy ไม่ซ้ำ: {len(proxies)} รายการ{extra}")
        except Exception as e:
            info_var.set(f"อ่านไฟล์ไม่สำเร็จ: {e}")
        update_preview()

    def update_preview(*_):
        total = len(cached_proxies)
        raw = pcs_var.get().strip()
        if total == 0 or not raw.isdigit():
            preview_var.set("")
            return
        n = int(raw)
        if not (1 <= n <= 99):
            preview_var.set("จำนวนเครื่องต้องอยู่ระหว่าง 1 - 99")
            return
        base = total // n
        rem = total % n
        if rem == 0:
            preview_var.set(f"ผลลัพธ์: pc_proxy1.txt .. pc_proxy{n}.txt (เครื่องละ {base} proxy เท่ากัน)")
        else:
            preview_var.set(
                f"ผลลัพธ์: pc_proxy1.txt .. pc_proxy{n}.txt (เครื่องละ {base}-{base + 1} proxy, ไม่ซ้ำกัน)"
            )

    def browse_input():
        init_dir = str(Path(src_var.get()).parent) if src_var.get().strip() else str(script_dir.parent)
        chosen = filedialog.askopenfilename(
            title="เลือกไฟล์ Proxy ต้นฉบับ (เช่น proxy.txt)",
            initialdir=init_dir if os.path.isdir(init_dir) else str(script_dir.parent),
            filetypes=[("Text / Proxy files", "*.txt"), ("All files", "*.*")],
        )
        if chosen:
            src_var.set(str(Path(chosen).resolve()))
            refresh_source_info()

    def browse_output():
        init_dir = out_var.get().strip() or str(script_dir)
        chosen = filedialog.askdirectory(
            title="เลือกโฟลเดอร์เก็บไฟล์ pc_proxy1..99",
            initialdir=init_dir if os.path.isdir(init_dir) else str(script_dir),
        )
        if chosen:
            out_var.set(str(Path(chosen).resolve()))

    # Row 0: Source file
    tk.Label(card, text="ไฟล์ Proxy ต้นฉบับ:", bg=CARD, fg=FG, font=("Segoe UI", 9, "bold")).grid(
        row=0, column=0, sticky=tk.W, pady=5, padx=(0, 8)
    )
    tk.Entry(
        card,
        textvariable=src_var,
        bg=ENTRY_BG,
        fg=FG,
        insertbackground=FG,
        relief=tk.FLAT,
        font=("Consolas", 9),
    ).grid(row=0, column=1, sticky=tk.EW, pady=5, ipady=4)
    tk.Button(
        card,
        text="เลือกไฟล์...",
        command=browse_input,
        bg=BLUE,
        fg="white",
        activebackground="#1f6feb",
        activeforeground="white",
        relief=tk.FLAT,
        padx=10,
        pady=3,
        cursor="hand2",
    ).grid(row=0, column=2, padx=(8, 0), pady=5)

    # Row 1: Source stats
    tk.Label(card, textvariable=info_var, bg=CARD, fg="#58a6ff", font=("Segoe UI", 9)).grid(
        row=1, column=1, columnspan=2, sticky=tk.W, pady=(0, 6)
    )

    # Row 2: Output dir
    tk.Label(card, text="โฟลเดอร์ปลายทาง:", bg=CARD, fg=FG, font=("Segoe UI", 9, "bold")).grid(
        row=2, column=0, sticky=tk.W, pady=5, padx=(0, 8)
    )
    tk.Entry(
        card,
        textvariable=out_var,
        bg=ENTRY_BG,
        fg=FG,
        insertbackground=FG,
        relief=tk.FLAT,
        font=("Consolas", 9),
    ).grid(row=2, column=1, sticky=tk.EW, pady=5, ipady=4)
    tk.Button(
        card,
        text="เลือกโฟลเดอร์...",
        command=browse_output,
        bg="#30363d",
        fg=FG,
        activebackground="#484f58",
        activeforeground="white",
        relief=tk.FLAT,
        padx=10,
        pady=3,
        cursor="hand2",
    ).grid(row=2, column=2, padx=(8, 0), pady=5)

    # Row 3: Number of PCs
    tk.Label(card, text="จำนวนเครื่อง (1-99):", bg=CARD, fg=FG, font=("Segoe UI", 9, "bold")).grid(
        row=3, column=0, sticky=tk.W, pady=(8, 4), padx=(0, 8)
    )
    pcs_row = tk.Frame(card, bg=CARD)
    pcs_row.grid(row=3, column=1, columnspan=2, sticky=tk.W, pady=(8, 4))
    tk.Entry(
        pcs_row,
        textvariable=pcs_var,
        width=8,
        bg=ENTRY_BG,
        fg=FG,
        insertbackground=FG,
        relief=tk.FLAT,
        font=("Consolas", 11, "bold"),
        justify=tk.CENTER,
    ).pack(side=tk.LEFT, ipady=3)
    tk.Label(pcs_row, textvariable=preview_var, bg=CARD, fg="#3fb950", font=("Segoe UI", 9)).pack(
        side=tk.LEFT, padx=(10, 0)
    )

    # Action buttons
    btn_bar = tk.Frame(root, bg=BG, padx=14)
    btn_bar.pack(fill=tk.X, pady=(0, 8))

    # Log box
    log_box = scrolledtext.ScrolledText(
        root,
        bg="#101216",
        fg="#d0d7de",
        insertbackground=FG,
        relief=tk.FLAT,
        font=("Consolas", 9),
        wrap=tk.WORD,
    )
    log_box.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 12))
    log_box.config(state=tk.DISABLED)

    def append_log(text: str):
        log_box.config(state=tk.NORMAL)
        log_box.insert(tk.END, text + "\n")
        log_box.see(tk.END)
        log_box.config(state=tk.DISABLED)

    def open_out_folder():
        target = Path(out_var.get().strip() or str(script_dir))
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target))
        else:
            subprocess.Popen(["xdg-open", str(target)])

    def do_split():
        p_str = src_var.get().strip()
        if not p_str or not Path(p_str).is_file():
            messagebox.showerror("ไม่พบไฟล์", "กรุณาเลือกไฟล์ Proxy ต้นฉบับก่อน")
            return
        raw_pcs = pcs_var.get().strip()
        if not raw_pcs.isdigit() or not (1 <= int(raw_pcs) <= 99):
            messagebox.showerror("จำนวนเครื่องไม่ถูกต้อง", "กรุณาใส่ตัวเลขจำนวนเครื่องระหว่าง 1 ถึง 99")
            return
        num_pcs = int(raw_pcs)
        out_dir = Path(out_var.get().strip() or str(script_dir)).resolve()

        try:
            proxies, dups = load_unique_proxies(Path(p_str))
        except Exception as e:
            messagebox.showerror("อ่านไฟล์ไม่สำเร็จ", str(e))
            return

        if not proxies:
            messagebox.showerror("ไฟล์ว่าง", "ไม่พบรายการ Proxy ที่ใช้งานได้ในไฟล์นี้")
            return

        results, removed = split_proxies(proxies, num_pcs, out_dir)

        log_box.config(state=tk.NORMAL)
        log_box.delete("1.0", tk.END)
        log_box.config(state=tk.DISABLED)

        append_log(f"[INPUT]  {p_str}")
        append_log(f"[COUNT]  Proxy ไม่ซ้ำ {len(proxies)} รายการ" + (f" (ตัดซ้ำออก {dups})" if dups else ""))
        append_log(f"[OUTPUT] {out_dir}")
        if removed:
            append_log(f"[CLEAN]  ลบไฟล์ pc_proxy เก่าออก {removed} ไฟล์")
        append_log("-" * 52)
        for fp, cnt in results:
            append_log(f"  ✓ {fp.name:<16s} : {cnt:4d} proxy")
        append_log("-" * 52)
        append_log(f"[DONE] แบ่งสำเร็จ {len(results)} เครื่อง (ไม่ซ้ำกัน 100%)")
        append_log("นำไฟล์ pc_proxyX.txt ของแต่ละเครื่องไปวางข้างๆ login.py ได้เลย!")
        messagebox.showinfo(
            "แบ่งไฟล์ Proxy สำเร็จ",
            f"แบ่ง {len(proxies)} proxy ออกเป็น {len(results)} เครื่องเรียบร้อย (ไม่ซ้ำกัน 100%)\n\nเก็บไว้ที่:\n{out_dir}",
        )

    tk.Button(
        btn_bar,
        text="แบ่งไฟล์ Proxy ทันที",
        command=do_split,
        bg=ACCENT,
        fg="white",
        activebackground="#238636",
        activeforeground="white",
        font=("Segoe UI", 10, "bold"),
        relief=tk.FLAT,
        padx=18,
        pady=6,
        cursor="hand2",
    ).pack(side=tk.LEFT)

    tk.Button(
        btn_bar,
        text="เปิดโฟลเดอร์ผลลัพธ์",
        command=open_out_folder,
        bg="#30363d",
        fg=FG,
        activebackground="#484f58",
        activeforeground="white",
        font=("Segoe UI", 10),
        relief=tk.FLAT,
        padx=14,
        pady=6,
        cursor="hand2",
    ).pack(side=tk.LEFT, padx=(8, 0))

    src_var.trace_add("write", refresh_source_info)
    pcs_var.trace_add("write", update_preview)
    refresh_source_info()

    root.mainloop()
    return 0


def run_cli(script_dir: Path, num_pcs: int, input_path: str | None, output_path: str | None) -> int:
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    out_dir = Path(output_path).resolve() if output_path else script_dir
    src = find_source_proxy(script_dir, input_path)
    if not src:
        print("[ERROR] ไม่พบไฟล์ proxy.txt!")
        return 1
    if not (1 <= num_pcs <= 99):
        print("[ERROR] จำนวนเครื่องต้องอยู่ระหว่าง 1 ถึง 99")
        return 1

    proxies, dups = load_unique_proxies(src)
    if not proxies:
        print(f"[ERROR] ไฟล์ {src} ไม่มีรายการ proxy ที่ใช้งานได้")
        return 1

    results, removed = split_proxies(proxies, num_pcs, out_dir)
    if removed:
        print(f"[CLEAN] ลบไฟล์ pc_proxy เก่าออก {removed} ไฟล์")
    print(f"[DONE] แบ่ง {len(proxies)} proxy ออกเป็น {len(results)} เครื่อง (ไม่ซ้ำกัน 100%):")
    for fp, cnt in results:
        print(f"   - {fp.name:<16s} : {cnt:4d} proxy")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="แบ่งไฟล์ proxy.txt เป็น pc_proxy1.txt .. pc_proxyN.txt (ไม่ซ้ำกัน)"
    )
    parser.add_argument("pcs", nargs="?", type=int, help="จำนวนเครื่องที่ต้องการแบ่ง (1-99) — ไม่ใส่จะเปิดหน้าต่าง UI")
    parser.add_argument("-i", "--input", type=str, default=None, help="ไฟล์ proxy ต้นฉบับ")
    parser.add_argument("-o", "--output", type=str, default=None, help="โฟลเดอร์ปลายทาง")
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    if args.pcs is not None:
        return run_cli(script_dir, args.pcs, args.input, args.output)
    return run_gui(script_dir, args.input, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
