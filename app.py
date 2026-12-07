# -*- coding: utf-8 -*-
"""磁盘清理助手 - 图形界面.

全盘清点 -> 左侧按类别汇总 -> 右侧看明细 -> 自己勾选 -> 移入回收站.
扫描在后台线程跑, 并把线程优先级降到后台级, 尽量不打扰前台使用.
本程序不联网、不上传、不写日志.
"""

from __future__ import annotations

import ctypes
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
import traceback
from tkinter import messagebox, ttk
from typing import Dict, List, Optional, Tuple

import core
from core import FileItem, FolderItem, ScanResult, SmallAgg, fmt_size

APP_TITLE = "磁盘清理助手"

# ---- 配色
BG = "#f1f3f6"
CARD = "#ffffff"
BORDER = "#e3e7ee"
ACCENT = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
TEXT = "#1a2233"
TEXT_SOFT = "#4b5565"
MUTED = "#6b7280"
DANGER = "#dc2626"
SAFE = "#15803d"
CAUTION = "#b45309"
STRIPE = "#fafbfd"
SEL_BG = "#dbeafe"

FONT_CANDIDATES = ["Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans SC",
                   "Noto Sans CJK SC", "DengXian", "Segoe UI", "SimHei"]

RISK_TEXT = {"safe": "可清理", "caution": "需确认", "info": "仅展示",
             "danger": "不可删"}
RISK_FG = {"safe": SAFE, "caution": CAUTION, "info": TEXT_SOFT, "danger": DANGER}

MAX_RENDER = 20000          # 单次最多渲染多少行, 超出提示缩小筛选范围


# ---------------------------------------------------------------- 工具

def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def pick_font(root: tk.Misc) -> str:
    try:
        families = set(tkfont.families(root))
    except Exception:
        return "Microsoft YaHei UI"
    for f in FONT_CANDIDATES:
        if f in families:
            return f
    return "TkDefaultFont"


class ScannerThread(threading.Thread):
    def __init__(self, drives: List[str], list_all: bool, out: queue.Queue,
                 cancel: threading.Event):
        super().__init__(daemon=True)
        self.drives = drives
        self.list_all = list_all
        self.out = out
        self.cancel = cancel

    def run(self) -> None:
        try:
            handle = ctypes.windll.kernel32.GetCurrentThread()
            ctypes.windll.kernel32.SetThreadPriority(handle, 0x00010000)
        except Exception:
            pass
        try:
            scanner = core.Scanner(drives=self.drives, cancel_event=self.cancel,
                                   list_all_files=self.list_all)
            result = scanner.run(progress=lambda m: self.out.put(("progress", m)))
            self.out.put(("done", result))
        except core.ScanCancelled:
            self.out.put(("cancelled", None))
        except Exception:
            self.out.put(("error", traceback.format_exc()))
        finally:
            try:
                handle = ctypes.windll.kernel32.GetCurrentThread()
                ctypes.windll.kernel32.SetThreadPriority(handle, 0x00200000)
            except Exception:
                pass


# ---------------------------------------------------------------- 主窗口

class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)
        try:
            self.state("zoomed")
        except tk.TclError:
            self.geometry("1200x800")
        self.minsize(1040, 640)
        self.configure(bg=BG)

        self.ui_font = pick_font(self)
        self.result: Optional[ScanResult] = None
        self.by_cat: Dict[str, List[object]] = {}
        self.current_cat: Optional[str] = None
        self.current_rows: List[object] = []
        self._iid_map: Dict[str, object] = {}
        self.queue: queue.Queue = queue.Queue()
        self.cancel = threading.Event()
        self.scanning = False
        self.drive_vars: Dict[str, tk.BooleanVar] = {}
        self.sel: set = set()          # 已勾选对象的 id()
        self.sel_objs: Dict[int, object] = {}
        self._check_parent: Optional[tk.Misc] = None

        self._setup_style()
        self._build_ui()
        self._refresh_usage()
        self.after(120, self._poll_queue)

    # ------------------------------------------------------------ 样式
    def _setup_style(self) -> None:
        try:
            self.tk.call("tk", "scaling", max(1.0, self.winfo_fpixels("1i") / 72.0))
        except Exception:
            pass
        f = self.ui_font
        style = ttk.Style(self)
        for theme in ("vista", "clam", "default"):
            try:
                style.theme_use(theme)
                break
            except tk.TclError:
                continue
        style.configure(".", font=(f, 10), background=BG, foreground=TEXT)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT)
        style.configure("Treeview", font=(f, 10), rowheight=30,
                        background=CARD, fieldbackground=CARD,
                        foreground=TEXT, borderwidth=0)
        style.configure("Treeview.Heading", font=(f, 9, "bold"), padding=(8, 6),
                        background="#f5f7fa", foreground=TEXT_SOFT, relief="flat")
        style.map("Treeview.Heading", background=[("active", "#e9eef6")])
        style.map("Treeview", background=[("selected", SEL_BG)],
                  foreground=[("selected", TEXT)])
        style.configure("Horizontal.TProgressbar", thickness=6)

    def _btn(self, parent, text: str, command, kind: str = "plain",
             state: str = "normal", wide: bool = False) -> tk.Button:
        colors = {
            "accent": (ACCENT, ACCENT_HOVER, "#ffffff"),
            "danger": (DANGER, "#b91c1c", "#ffffff"),
            "plain": ("#eef1f6", "#e2e7ef", TEXT),
        }[kind]
        b = tk.Button(parent, text=text, command=command, state=state,
                      bg=colors[0], fg=colors[2], activebackground=colors[1],
                      activeforeground=colors[2], disabledforeground="#9aa4b2",
                      font=(self.ui_font, 10, "bold" if kind != "plain" else "normal"),
                      relief="flat", bd=0, padx=16 if kind != "plain" else 12,
                      pady=8 if kind != "plain" else 6, cursor="hand2",
                      highlightthickness=0, width=20 if wide else 0)
        if kind != "plain":
            b.bind("<Enter>", lambda e: b.configure(bg=colors[1])
                   if b["state"] == "normal" else None)
            b.bind("<Leave>", lambda e: b.configure(bg=colors[0])
                   if b["state"] == "normal" else None)
        return b

    def check(self, var: tk.BooleanVar, text: str) -> tk.Checkbutton:
        return tk.Checkbutton(self._check_parent, text=text, variable=var,
                              bg=CARD, fg=TEXT, activebackground=CARD,
                              activeforeground=TEXT, selectcolor="#ffffff",
                              font=(self.ui_font, 9), bd=0, highlightthickness=0,
                              cursor="hand2", anchor="w")

    # ------------------------------------------------------------ 布局
    def _build_ui(self) -> None:
        f = self.ui_font
        outer = ttk.Frame(self, padding=(18, 14, 18, 12))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(3, weight=1)

        # 头部
        head = tk.Frame(outer, bg=BG)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(1, weight=1)
        tk.Label(head, text=APP_TITLE, bg=BG, fg=TEXT,
                 font=(f, 18, "bold")).grid(row=0, column=0, sticky="w")
        self.disk_frame = tk.Frame(head, bg=BG)
        self.disk_frame.grid(row=0, column=1, sticky="e")

        # 操作栏
        bar = tk.Frame(outer, bg=CARD, highlightbackground=BORDER,
                       highlightthickness=1)
        bar.grid(row=1, column=0, sticky="ew", pady=(12, 8))
        bar.columnconfigure(1, weight=1)

        self.btn_scan = self._btn(bar, "⚡  清点全部磁盘", self.start_scan,
                                  "accent", wide=True)
        self.btn_scan.grid(row=0, column=0, padx=(14, 12), pady=12, sticky="nw")

        opts = tk.Frame(bar, bg=CARD)
        opts.grid(row=0, column=1, sticky="nw", pady=12)
        self._check_parent = opts
        self.listall_var = tk.BooleanVar(value=False)
        self.check(self.listall_var,
                   "逐个列出所有文件（默认把小文件按文件夹聚合，更省内存）"
                   ).pack(anchor="w")
        self.drive_box = tk.Frame(opts, bg=CARD)
        self.drive_box.pack(anchor="w", pady=(6, 0))
        tk.Label(self.drive_box, text="清点磁盘：", bg=CARD, fg=TEXT_SOFT,
                 font=(f, 9)).pack(side="left", padx=(0, 4))
        self._build_drive_checks()

        right = tk.Frame(bar, bg=CARD)
        right.grid(row=0, column=2, sticky="ne", padx=(0, 14), pady=12)
        tk.Label(right, text="只读取文件名、大小和日期，不改动、不上传、不记录内容。",
                 bg=CARD, fg=MUTED, font=(f, 9), anchor="e").pack(anchor="e")
        self.lbl_status = tk.Label(right, text="", bg=CARD, fg=TEXT_SOFT,
                                   font=(f, 9), anchor="e", justify="right")
        self.lbl_status.pack(anchor="e", pady=(4, 0))
        self.progress = ttk.Progressbar(right, mode="indeterminate", length=240)
        self.progress.pack(anchor="e", pady=(6, 0))
        self.progress.pack_forget()

        # 提示条
        tk.Label(outer, bg="#eef4ff", fg="#1e3a8a", font=(f, 9), anchor="w",
                 justify="left", padx=12, pady=8,
                 text="💡 左边选类别，右边看明细。单击 ☐ 勾选，双击看完整路径，"
                      "右键可打开文件夹。勾选后点右下角删除，全部进回收站可还原。"
                 ).grid(row=2, column=0, sticky="ew", pady=(0, 8))

        # 主体：左类别 + 右明细
        body = tk.PanedWindow(outer, orient="horizontal", bg=BG, sashwidth=6,
                              sashrelief="flat", bd=0)
        body.grid(row=3, column=0, sticky="nsew")

        left = tk.Frame(body, bg=CARD, highlightbackground=BORDER,
                        highlightthickness=1)
        body.add(left, minsize=300, width=360)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)

        lh = tk.Frame(left, bg=CARD)
        lh.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        tk.Label(lh, text="类别", bg=CARD, fg=TEXT,
                 font=(f, 10, "bold")).pack(side="left")
        self.lbl_cat_total = tk.Label(lh, text="", bg=CARD, fg=MUTED,
                                      font=(f, 9))
        self.lbl_cat_total.pack(side="right")

        self.cat_tree = ttk.Treeview(left, columns=("name", "count", "size"),
                                     show="tree headings", selectmode="browse")
        self.cat_tree.heading("#0", text="类别")
        self.cat_tree.column("#0", width=170, stretch=True)
        self.cat_tree.heading("count", text="数量")
        self.cat_tree.column("count", width=70, anchor="e", stretch=False)
        self.cat_tree.heading("size", text="占用")
        self.cat_tree.column("size", width=100, anchor="e", stretch=False)
        self.cat_tree.grid(row=1, column=0, sticky="nsew")
        self.cat_tree.bind("<<TreeviewSelect>>", self._on_cat_select)

        rightf = tk.Frame(body, bg=CARD, highlightbackground=BORDER,
                          highlightthickness=1)
        body.add(rightf, minsize=520)
        rightf.columnconfigure(0, weight=1)
        rightf.rowconfigure(1, weight=1)

        rh = tk.Frame(rightf, bg=CARD)
        rh.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        self.lbl_detail = tk.Label(rh, text="清点后在这里看明细", bg=CARD,
                                   fg=TEXT_SOFT, font=(f, 10))
        self.lbl_detail.pack(side="left")
        self.chk_all = self._btn(rh, "全选本页可清理项", self.select_safe_here,
                                 "plain")
        self.chk_all.pack(side="right")

        cols = ("check", "name", "risk", "size", "drive", "note")
        self.tree = ttk.Treeview(rightf, columns=cols, show="headings",
                                 selectmode="extended")
        for c, text, width, anchor, stretch in [
                ("check", "", 44, "center", False),
                ("name", "名称 / 文件夹", 300, "w", True),
                ("risk", "标记", 70, "center", False),
                ("size", "占用", 96, "e", False),
                ("drive", "盘", 44, "center", False),
                ("note", "说明 / 路径", 520, "w", True)]:
            self.tree.heading(c, text=text, command=lambda cc=c: self.sort_by(cc))
            self.tree.column(c, width=width, anchor=anchor, stretch=stretch)
        self.tree.tag_configure("stripe", background=STRIPE)
        self.tree.tag_configure("locked", foreground=MUTED)
        self.tree.grid(row=1, column=0, sticky="nsew")
        vsb = ttk.Scrollbar(rightf, orient="vertical", command=self.tree.yview)
        vsb.grid(row=1, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=vsb.set)

        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-1>", self._on_double)
        self.tree.bind("<space>", self._toggle_current)
        self.tree.bind("<Control-a>", self._select_all_rows)

        self.menu = tk.Menu(self, tearoff=0, font=(f, 10))
        self.menu.add_command(label="勾选 / 取消勾选", command=self._toggle_current)
        self.menu.add_command(label="打开所在文件夹", command=self._open_folder)
        self.menu.add_command(label="复制完整路径", command=self._copy_path)
        self.tree.bind("<Button-3>", self._on_right)

        self.empty_hint = tk.Label(
            rightf, bg=CARD, fg=MUTED, justify="center", font=(f, 12),
            text="点「⚡ 清点全部磁盘」开始\n\n"
                 "会把磁盘上的文件夹、各类文件全部列出来\n"
                 "并标出哪些可以安全清理")
        self.empty_hint.place(relx=0.5, rely=0.42, anchor="center")

        # 底部
        foot = tk.Frame(outer, bg=BG)
        foot.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        foot.columnconfigure(2, weight=1)
        self.btn_none = self._btn(foot, "取消全部勾选", self.clear_selection, "plain")
        self.btn_none.grid(row=0, column=0, padx=(0, 8))
        self.btn_recheck = self._btn(foot, "重新清点", self.start_scan, "plain",
                                     state="disabled")
        self.btn_recheck.grid(row=0, column=1)
        self.lbl_summary = tk.Label(foot, text="", bg=BG, fg=TEXT_SOFT,
                                    font=(f, 10), anchor="w")
        self.lbl_summary.grid(row=0, column=2, sticky="w", padx=14)
        self.btn_delete = self._btn(foot, "🗑  删除勾选项（回收站）", self.do_delete,
                                    "danger", state="disabled", wide=True)
        self.btn_delete.grid(row=0, column=3, sticky="e")

    def _build_drive_checks(self) -> None:
        for w in self.drive_box.winfo_children():
            if isinstance(w, tk.Checkbutton):
                w.destroy()
        self.drive_vars.clear()
        self._check_parent = self.drive_box
        for d in core.available_drives():
            try:
                free, total = core.drive_space(d)
                pct = (free / total * 100) if total else 0
                label = f"{d[0]}: 剩 {pct:.0f}%" + (" ⚠" if pct < 10 else "")
            except Exception:
                label = d[0]
            var = tk.BooleanVar(value=True)
            self.drive_vars[d] = var
            self.check(var, label).pack(side="left", padx=(0, 6))

    # ------------------------------------------------------------ 磁盘条
    def _refresh_usage(self) -> None:
        for w in self.disk_frame.winfo_children():
            w.destroy()
        for i, d in enumerate(core.available_drives()):
            try:
                free, total = core.drive_space(d)
            except Exception:
                continue
            if not total:
                continue
            used = total - free
            pct = used / total
            color = DANGER if pct > 0.9 else CAUTION if pct > 0.8 else "#94a3b8"
            cell = tk.Frame(self.disk_frame, bg=BG)
            cell.grid(row=0, column=i, padx=(12, 0))
            tk.Label(cell, text=f"{d[0]}: 已用 {pct * 100:.0f}%（剩 {fmt_size(free)}）",
                     bg=BG, fg=TEXT_SOFT, font=(self.ui_font, 9)).pack(anchor="w")
            cv = tk.Canvas(cell, width=130, height=6, bg="#e1e6ee",
                           highlightthickness=0, bd=0)
            cv.pack(anchor="w", pady=(3, 0))
            cv.create_rectangle(0, 0, 130 * pct, 6, fill=color, width=0)

    # ------------------------------------------------------------ 扫描
    def start_scan(self) -> None:
        if self.scanning:
            self.cancel.set()
            self.lbl_status.config(text="正在停止…")
            return
        drives = [d for d in core.available_drives()
                  if self.drive_vars.get(d, tk.BooleanVar(value=True)).get()]
        if not drives:
            messagebox.showinfo(APP_TITLE, "请至少勾选一个磁盘。")
            return

        self.scanning = True
        self.cancel.clear()
        self.sel.clear()
        self.sel_objs.clear()
        self._iid_map.clear()
        self._clear_all()
        self.empty_hint.place_forget()
        self.btn_scan.config(text="■  停止清点", command=self.start_scan)
        self.btn_recheck.config(state="disabled")
        self.btn_delete.config(state="disabled")
        self.progress.pack(anchor="e", pady=(6, 0))
        self.progress.start(12)
        self.lbl_status.config(text="正在准备…")

        ScannerThread(drives, self.listall_var.get(), self.queue,
                      self.cancel).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "progress":
                    self.lbl_status.config(text=payload[:120])
                elif kind == "done":
                    self._on_done(payload)
                elif kind == "cancelled":
                    self._reset_ui()
                    self.lbl_status.config(text="已停止清点。")
                elif kind == "error":
                    self._reset_ui()
                    messagebox.showerror("清点出错", str(payload)[-2000:])
                elif kind == "deleted":
                    self._on_delete_done(payload)
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _reset_ui(self) -> None:
        self.scanning = False
        self.progress.stop()
        self.progress.pack_forget()
        self.btn_scan.config(text="⚡  清点全部磁盘", command=self.start_scan)
        self.btn_recheck.config(state="normal")
        self._refresh_usage()

    def _clear_all(self) -> None:
        for t in (self.cat_tree, self.tree):
            for iid in t.get_children():
                t.delete(iid)
        self.lbl_detail.config(text="清点后在这里看明细")
        self.lbl_cat_total.config(text="")

    def _on_done(self, result: ScanResult) -> None:
        self._reset_ui()
        for a in getattr(self, "_last_ivs", []):
            try:
                self.after_cancel(a)
            except Exception:
                pass
        self._last_ivs = []
        self.result = result
        self.by_cat = {}
        for f in result.files:
            self.by_cat.setdefault(f.category, []).append(f)
        for fo in result.folders:
            self.by_cat.setdefault("文件夹", []).append(fo)
        for a in result.aggs:
            self.by_cat.setdefault("小文件（聚合）", []).append(a)
        for f in result.locked:
            self.by_cat.setdefault("系统文件（不可删）", []).append(f)

        order = [c for c in core.CATEGORY_ORDER if c in self.by_cat]
        order += [c for c in self.by_cat if c not in order]
        for i, cat in enumerate(order):
            items = self.by_cat[cat]
            # 文件夹里, 子目录已包含在父目录大小中, 统计时只算顶层, 避免重复
            stat_items = [x for x in items if not getattr(x, "nested", False)]
            size = sum(getattr(x, "size", 0) for x in stat_items)
            count = sum(getattr(x, "count", 1) for x in items)
            self.cat_tree.insert("", "end", iid=f"c{i}", text=cat,
                                 values=(f"{count:,}", fmt_size(size)))

        total = result.total_size()
        self.lbl_cat_total.config(text=f"共 {fmt_size(total)}")
        note = "（部分磁盘超时，结果可能不完整）" if result.truncated else ""
        self.lbl_status.config(
            text=f"清点完成 · {result.elapsed:.1f} 秒 · "
                 f"{len(result.files):,} 个文件 / {len(result.folders):,} 个文件夹 {note}")
        kids = self.cat_tree.get_children()
        if kids:
            self.cat_tree.selection_set(kids[0])
            self.cat_tree.focus(kids[0])
            self._show_category(order[0])
        self._update_summary()

    # ------------------------------------------------------------ 类别 / 明细
    def _on_cat_select(self, event=None) -> None:
        sel = self.cat_tree.selection()
        if not sel:
            return
        cat = self.cat_tree.item(sel[0], "text")
        self._show_category(cat)

    def _show_category(self, cat: str) -> None:
        self.current_cat = cat
        rows = list(self.by_cat.get(cat, []))
        rows.sort(key=lambda x: -getattr(x, "size", 0))
        self.current_rows = rows
        self._iid_map.clear()
        for iid in self.tree.get_children():
            self.tree.delete(iid)

        shown = rows[:MAX_RENDER]
        total_size = sum(getattr(x, "size", 0) for x in rows)
        nested = sum(1 for x in rows if getattr(x, "nested", False))
        extra = f"（其中 {nested:,} 个是上层文件夹的子目录，已包含在父目录大小里）" if nested else ""
        self.lbl_detail.config(
            text=f"{cat} · {len(rows):,} 项 · {fmt_size(total_size)} "
                 + (f"· 仅显示前 {MAX_RENDER:,} 项" if len(rows) > MAX_RENDER else "")
                 + extra)
        for idx, it in enumerate(shown):
            iid = f"r{idx}"
            self._iid_map[iid] = it
            tags = ["stripe"] if idx % 2 else []
            if getattr(it, "locked", False):
                tags.append("locked")
            self.tree.insert("", "end", iid=iid, values=self._row_values(it),
                             tags=tuple(tags))

    def _row_values(self, it) -> tuple:
        locked = getattr(it, "locked", False)
        checked = id(it) in self.sel
        box = "🔒" if locked else ("☑" if checked else "☐")
        risk = getattr(it, "risk", "info")
        if isinstance(it, FolderItem):
            name = it.path
            note = f"{it.file_count:,} 个文件"
        elif isinstance(it, SmallAgg):
            name = f"{it.name} · {it.category}"
            note = it.note
        else:
            name = it.name
            note = getattr(it, "note", "") or it.path
        return (box, name, RISK_TEXT.get(risk, ""), fmt_size(getattr(it, "size", 0)),
                getattr(it, "drive", ""), note.replace("\n", "  "))

    def _refresh_row(self, iid: str) -> None:
        it = self._iid_map.get(iid)
        if not it:
            return
        try:
            idx = int(iid[1:])
        except ValueError:
            idx = 0
        tags = ["stripe"] if idx % 2 else []
        if getattr(it, "locked", False):
            tags.append("locked")
        self.tree.item(iid, values=self._row_values(it), tags=tuple(tags))

    def sort_by(self, col: str) -> None:
        colmap = {"name": lambda x: getattr(x, "name", "").lower(),
                  "size": lambda x: getattr(x, "size", 0),
                  "drive": lambda x: getattr(x, "drive", ""),
                  "risk": lambda x: getattr(x, "risk", "")}
        if col not in colmap or not self.current_cat:
            return
        rows = self.current_rows if getattr(self, "current_rows", None) else \
            self.by_cat.get(self.current_cat, [])
        rows.sort(key=colmap[col], reverse=(col != "name"))
        self._show_category(self.current_cat)

    # ------------------------------------------------------------ 勾选
    def _on_click(self, event):
        if self.tree.identify("region", event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        it = self._iid_map.get(iid) if iid else None
        if not it or getattr(it, "locked", False):
            return
        self._toggle(it)
        self._refresh_row(iid)
        self._update_summary()
        return "break"

    def _toggle(self, it) -> None:
        k = id(it)
        if k in self.sel:
            self.sel.discard(k)
            self.sel_objs.pop(k, None)
        else:
            self.sel.add(k)
            self.sel_objs[k] = it

    def _toggle_current(self, event=None) -> None:
        iid = self.tree.focus()
        it = self._iid_map.get(iid)
        if not it or getattr(it, "locked", False):
            return
        self._toggle(it)
        self._refresh_row(iid)
        self._update_summary()

    def _select_all_rows(self, event=None):
        for iid, it in self._iid_map.items():
            if not getattr(it, "locked", False):
                self.sel.add(id(it))
                self.sel_objs[id(it)] = it
                self._refresh_row(iid)
        self._update_summary()
        return "break"

    def select_safe_here(self) -> None:
        for iid, it in self._iid_map.items():
            if getattr(it, "locked", False):
                continue
            if getattr(it, "risk", "") in ("safe", "caution"):
                self.sel.add(id(it))
                self.sel_objs[id(it)] = it
                self._refresh_row(iid)
        self._update_summary()

    def clear_selection(self) -> None:
        self.sel.clear()
        self.sel_objs.clear()
        for iid in list(self._iid_map):
            self._refresh_row(iid)
        self._update_summary()

    def _update_summary(self) -> None:
        objs = list(self.sel_objs.values())
        if not objs:
            self.lbl_summary.config(text="尚未勾选任何项目")
            self.btn_delete.config(state="disabled",
                                   text="🗑  删除勾选项（回收站）")
            return
        size = sum(getattr(x, "size", 0) for x in objs)
        self.lbl_summary.config(
            text=f"已勾选 {len(objs)} 项 · 约 {fmt_size(size)} · 删除后进回收站可还原")
        self.btn_delete.config(state="normal",
                               text=f"🗑  删除 {len(objs)} 项（回收站）")

    # ------------------------------------------------------------ 明细弹窗
    def _on_double(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        it = self._iid_map.get(iid) if iid else None
        if it:
            self._show_detail(it)

    def _on_right(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if iid:
            self.tree.selection_set(iid)
            self.tree.focus(iid)
            self.menu.tk_popup(event.x_root, event.y_root)

    def _current_entry(self):
        iid = self.tree.focus()
        return self._iid_map.get(iid) if iid else None

    def _show_detail(self, it) -> None:
        lines = []
        if isinstance(it, FolderItem):
            lines += [it.path, "", f"总大小：{fmt_size(it.size)}",
                      f"文件数：{it.file_count:,}", ""]
            lines.append("这是一个文件夹。勾选后整个文件夹会移入回收站。")
        elif isinstance(it, SmallAgg):
            lines += [f"{it.parent}", "",
                      f"类别：{it.category}",
                      f"数量：{it.count:,}   合计：{fmt_size(it.size)}", "",
                      it.note]
        else:
            lines += [it.name, "", it.path, "",
                      f"类别：{it.category}",
                      f"大小：{fmt_size(it.size)}",
                      f"标记：{RISK_TEXT.get(it.risk, '')}"]
            if it.note:
                lines += ["", it.note]
            if it.mtime:
                import datetime
                lines += ["", "修改时间：" +
                          datetime.datetime.fromtimestamp(it.mtime).strftime("%Y-%m-%d %H:%M")]
        messagebox.showinfo("详细信息", "\n".join(lines))

    def _open_folder(self) -> None:
        it = self._current_entry()
        if not it:
            return
        p = getattr(it, "path", getattr(it, "parent", ""))
        try:
            if os.path.isdir(p):
                os.startfile(p)  # type: ignore[attr-defined]
            elif os.path.exists(p):
                subprocess.Popen(["explorer", "/select,", p])
        except Exception as ex:
            messagebox.showerror("打开失败", str(ex))

    def _copy_path(self) -> None:
        it = self._current_entry()
        if not it:
            return
        p = getattr(it, "path", getattr(it, "parent", ""))
        self.clipboard_clear()
        self.clipboard_append(p)
        self.lbl_status.config(text="路径已复制。")

    # ------------------------------------------------------------ 删除
    def do_delete(self) -> None:
        objs = list(self.sel_objs.values())
        if not objs:
            return
        size = sum(getattr(x, "size", 0) for x in objs)
        names = "\n".join("  · " + (getattr(x, "name", "") or "") for x in objs[:8])
        if len(objs) > 8:
            names += f"\n  … 以及另外 {len(objs) - 8} 项"
        ok = messagebox.askyesno(
            "确认移入回收站",
            f"即将把 {len(objs)} 项（约 {fmt_size(size)}）移入回收站：\n\n{names}\n\n"
            "文件不会被永久删除，可以在回收站里还原。\n是否继续？",
            icon="warning", default="no")
        if not ok:
            return

        self.btn_delete.config(state="disabled", text="正在移入回收站…")
        self.progress.pack(anchor="e", pady=(6, 0))
        self.progress.start(12)
        threading.Thread(target=self._delete_worker, args=(objs,),
                         daemon=True).start()

    def _delete_worker(self, objs: List[object]) -> None:
        errors: List[str] = []
        try:
            paths = core.paths_for(objs, include_folder_contents=True)
            code, remaining = core.shell_delete(paths)
            if remaining:
                errors.append(f"{len(remaining)} 项没能移动（可能被占用或需管理员权限），"
                              f"例如：{remaining[0]}")
            elif code != 0:
                errors.append(f"系统返回 {code}，但目标已不在原位置。")
        except Exception as ex:
            errors.append(str(ex))
        self.queue.put(("deleted", (objs, errors)))

    def _on_delete_done(self, payload) -> None:
        objs, errors = payload
        self.progress.stop()
        self.progress.pack_forget()
        gone = {id(x) for x in objs}
        if self.result:
            self.result.files = [f for f in self.result.files if id(f) not in gone]
            self.result.folders = [f for f in self.result.folders if id(f) not in gone]
            self.result.aggs = [a for a in self.result.aggs if id(a) not in gone]
        self.sel.clear()
        self.sel_objs.clear()
        self._rebuild_after_delete()
        self._refresh_usage()
        if errors:
            messagebox.showwarning("部分完成", "\n\n".join(errors[:5]))
        self.lbl_status.config(text=f"完成：{len(objs)} 项已移入回收站。")

    def _rebuild_after_delete(self) -> None:
        if not self.result:
            return
        self._on_done(self.result)

    # ------------------------------------------------------------ 摘要
    def _refresh_footer(self) -> None:
        self._update_summary()


# ---------------------------------------------------------------- CLI

def run_cli_scan(all_files: bool) -> int:
    drives = core.available_drives()
    print(f"清点磁盘：{', '.join(drives)}")
    res = core.Scanner(drives=drives, list_all_files=all_files).run(
        progress=lambda m: None)
    for d, (free, total) in res.usage.items():
        print(f"  {d}: 剩 {fmt_size(free)} / 共 {fmt_size(total)}")
    print(f"\n用时 {res.elapsed:.1f}s；文件 {len(res.files):,}，文件夹 "
          f"{len(res.folders):,}，聚合组 {len(res.aggs):,}")
    print("\n按类别统计：")
    for cat in core.CATEGORY_ORDER:
        if cat not in res.stats:
            continue
        count, size = res.stats[cat]
        print(f"  {cat:<14} {count:>10,} 项  {fmt_size(size):>10}")
    print(f"\n合计 {fmt_size(res.total_size())}")
    return 0


def main() -> int:
    if "--scan-only" in sys.argv:
        try:
            sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
        return run_cli_scan("--all-files" in sys.argv)

    enable_dpi_awareness()
    app = App()
    if "--selftest" in sys.argv:
        app.update_idletasks()
        app.destroy()
        print("selftest ok")
        return 0
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
