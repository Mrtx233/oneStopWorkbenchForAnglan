# -*- coding: utf-8 -*-
"""商品数据转换工具 GUI 主框架。

八个功能的面板与运行逻辑都在这里；各功能的纯逻辑在 features/ 下，便于独立修改。
"""

import sys
import threading
import time
from pathlib import Path

import tkinter as tk
from tkinter import BooleanVar, IntVar, StringVar, filedialog, messagebox
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

_UTILS_PATH = str(Path(__file__).resolve().parents[1])
if _UTILS_PATH not in sys.path:
    sys.path.insert(0, _UTILS_PATH)
from workbench_ui import (
    WorkbenchNav, choose_font, MONO_FONTS, apply_workbench_controls, show_stacked_page,
)

from .constants import (
    DEFAULT_TITLE_COL, DEFAULT_PRICE_COL, DEFAULT_PARTS, SRC_ONLY_KEEP,
    DEFAULT_WP_SITE,
)
from .utils import strip_quotes
from .theme import (
    SURFACE, INPUT, TEXT, MUTED, LINE, SIDE, PRIMARY,
    SELECTION, SELECTED_FG, FOCUS, ERROR, SOFT, configure_theme,
)
from .features import price_check, wp_to_styles, sku_check, sku_update
from .features import split_by_title as split_by_title_mod
from .features import split_by_title_each as split_by_title_each_mod
from .features import slim_src_links as slim_src_links_mod
from .features import json_sizes
from .features import image_downloader as image_downloader_mod

TOOL_DETAILS = (
    ("WP 价格检查", "核对 WP 商品价格，定位需要关注的价格记录。", "核对商品价格"),
    ("WP 还原 styles", "从 WP 数据还原商品 styles，整理后继续使用。", "还原商品规格"),
    ("SKU 查重", "检查商品 SKU，快速发现重复的商品标识。", "检查重复标识"),
    ("SKU 更新", "按现有规则更新商品 SKU，保持商品标识一致。", "整理商品标识"),
    ("CSV 按 title 拆分", "按标题分组并参考价格，把商品均衡拆成指定份数。", "均衡拆分 CSV"),
    ("CSV 按 title 切分", "按每个商品标题分别输出文件，便于逐款整理。", "逐款输出文件"),
    ("图片链接精简", "保留规格引用图片，精简其余图片链接。", "整理商品图片"),
    ("JSON 尺码调整", "先检查商品尺码，再按预设或自定义序列统一调整。", "统一商品尺码"),
    ("图片下载", "从 CSV 的 Images 列下载图片，并替换为 WordPress 上传路径。", "下载商品图片"),
)


class SwitchToolGui:
    def __init__(self, root):
        self.root = root
        self.root.title("商品数据转换工具")

        window_width = 1240
        window_height = 820
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        x = (screen_width - window_width) // 2
        y = (screen_height - window_height) // 2
        self.root.geometry(f"{window_width}x{window_height}+{x}+{y}")
        self.root.minsize(1080, 740)

        self.run_buttons = []
        self.tab_buttons = {}
        self.frames = {}
        self._active_tab = None
        self._form_width = None
        self._form_height = None
        self._form_scrollregion = None
        self._form_layout_job = None
        self._form_wrap_labels = []
        self._reset_form_scroll = False
        self.running = False
        self._size_checked = None
        self._size_files = []
        self._build_ui()

    def _build_ui(self):
        self.style = configure_theme(self.root)
        self.ui_font = choose_font(self.root)
        self.mono_font = choose_font(self.root, MONO_FONTS)
        apply_workbench_controls(self.root)

        shell = ttk.Frame(self.root)
        shell.pack(fill="both", expand=True)
        shell.columnconfigure(2, weight=1, minsize=430)
        shell.columnconfigure(4, weight=0, minsize=300)
        shell.rowconfigure(0, weight=1)

        side = tk.Frame(shell, bg=SIDE, width=220)
        side.grid(row=0, column=0, sticky="ns")
        side.pack_propagate(False)
        tk.Frame(shell, bg=LINE, width=1).grid(row=0, column=1, sticky="ns")
        tk.Label(side, text="Anglan", bg=SIDE, fg=TEXT,
                 font=(self.ui_font, 18), anchor="w").pack(fill="x", padx=20, pady=(24, 0))
        tk.Label(side, text="商品数据工具", bg=SIDE, fg=MUTED,
                 font=(self.ui_font, 10), anchor="w").pack(fill="x", padx=20, pady=(4, 24))
        tk.Label(side, text="工具", bg=SIDE, fg=MUTED,
                 font=(self.ui_font, 10), anchor="w").pack(fill="x", padx=20, pady=(0, 8))
        self.tab_frame = tk.Frame(side, bg=SIDE)
        self.tab_frame.pack(fill="x", padx=10)

        tk.Frame(shell, bg=LINE, width=1).grid(row=0, column=3, sticky="ns")
        workspace = ttk.Frame(shell, padding=(24, 20))
        workspace.grid(row=0, column=2, sticky="nsew")
        workspace.columnconfigure(0, weight=1)
        workspace.rowconfigure(4, weight=1)
        self.tool_number = StringVar(value="01 / 09")
        self.tool_title = StringVar()
        self.tool_description = StringVar()
        ttk.Label(workspace, textvariable=self.tool_number, foreground=PRIMARY,
                  font=(self.mono_font, 10)).grid(row=0, column=0, sticky="w", pady=(0, 8))
        ttk.Label(workspace, textvariable=self.tool_title, style="Title.TLabel").grid(
            row=1, column=0, sticky="w")
        self.tool_description_label = ttk.Label(
            workspace, textvariable=self.tool_description, foreground=MUTED,
            justify="left", wraplength=460,
        )
        self.tool_description_label.grid(row=2, column=0, sticky="ew", pady=(6, 16))
        tk.Frame(workspace, bg=LINE, height=1).grid(row=3, column=0, sticky="ew", pady=(0, 16))

        form_host = ttk.Frame(workspace)
        form_host.grid(row=4, column=0, sticky="nsew")
        form_host.columnconfigure(0, weight=1)
        form_host.rowconfigure(0, weight=1)
        self.form_canvas = tk.Canvas(form_host, bg=SURFACE, highlightthickness=0, bd=0)
        form_scroll = ttk.Scrollbar(form_host, orient="vertical", command=self.form_canvas.yview)
        form_scroll.pack(side="right", fill="y")
        self.form_canvas.pack(side="left", fill="both", expand=True)
        self.form_canvas.configure(yscrollcommand=form_scroll.set)
        self.cards_frame = ttk.Frame(self.form_canvas)
        self._form_window = self.form_canvas.create_window(0, 0, anchor="nw", window=self.cards_frame)
        self.cards_frame.bind("<Configure>", self._queue_form_layout)
        self.form_canvas.bind("<Configure>", self._resize_workspace)
        self.form_canvas.bind("<Destroy>", self._cancel_form_layout)

        log_frame = ttk.Frame(shell, padding=(16, 20))
        log_frame.grid(row=0, column=4, sticky="nsew")
        log_frame.rowconfigure(2, weight=1)
        log_frame.columnconfigure(0, weight=1)
        ttk.Label(log_frame, text="运行记录", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(log_frame, text="任务进度和输出", foreground=MUTED).grid(
            row=1, column=0, sticky="w", pady=(5, 12))

        self.log_box = ScrolledText(
            log_frame, wrap="word", width=20, height=1,
            font=(self.mono_font, 10),
            bg=INPUT, fg=TEXT,
            insertbackground=TEXT,
            selectbackground=SELECTION, selectforeground=SELECTED_FG,
            highlightbackground=LINE, highlightcolor=FOCUS, highlightthickness=1,
            padx=10, pady=10, relief="flat",
        )
        self.log_box.grid(row=2, column=0, sticky="nsew")
        self.log_box.frame.configure(background=INPUT)
        self.log_box.vbar.destroy()
        self.log_box.vbar = ttk.Scrollbar(self.log_box.frame, orient="vertical", command=self.log_box.yview)
        self.log_box.vbar.pack(side="right", fill="y", before=self.log_box._w)
        self.log_box.configure(yscrollcommand=self.log_box.vbar.set)
        ttk.Button(log_frame, text="清空记录", command=self.clear_log).grid(
            row=3, column=0, sticky="ew", pady=(12, 0))

        tk.Frame(shell, bg=LINE, height=1).grid(row=1, column=0, columnspan=5, sticky="ew")
        status_bar = ttk.Frame(shell, padding=(20, 10))
        status_bar.grid(row=2, column=0, columnspan=5, sticky="ew")
        status_bar.columnconfigure(1, weight=1)
        self.status = StringVar(value="就绪")
        self.status_dot = tk.Canvas(status_bar, width=8, height=8, bg=SURFACE,
                                    bd=0, highlightthickness=0)
        self.status_dot.grid(row=0, column=0, padx=(0, 8))
        self.status_dot_item = self.status_dot.create_oval(1, 1, 7, 7, fill=MUTED, outline="")
        ttk.Label(status_bar, textvariable=self.status).grid(row=0, column=1, sticky="w")
        ttk.Label(status_bar, text="9 个商品数据工具").grid(row=0, column=2, sticky="e")

        # ── 通用工具面板 ──
        operations = [
            ("wp价格检查", "WP 价格检查", "选择 WP CSV文件",
             price_check.price_check, [("CSV 文件", "*.csv")], False),
            ("WP 还原 styles", "WP 还原 styles", "选择 wp-*.csv 文件",
             wp_to_styles.wp_to_styles, [("CSV 文件", "*.csv")], False),
            ("SKU 查重", "SKU 查重", "选择 wp-*.csv 文件",
             sku_check.sku_check, [("CSV 文件", "*.csv")], False),
            ("SKU 更新", "SKU 更新", "选择 wp-*.csv 文件",
             sku_update.sku_update, [("CSV 文件", "*.csv")], False),
        ]
        for idx, (internal_name, btn_name, prompt, func, filetypes, allow_dir) in enumerate(operations):
            self._build_tool_panel(idx, internal_name, btn_name, prompt, func, filetypes, allow_dir)

        # ── 第 5 个：CSV 按 title 拆分 ──
        self._build_split_panel(4)

        # ── 第 6 个：CSV 按 title 切分 ──
        self._build_split_each_panel(5)

        # ── 第 7 个：图片链接精简 ──
        self._build_src_slim_panel(6)

        # ── 第 8 个：JSON 尺码调整 ──
        self._build_size_panel(7)

        # ── 第 9 个：图片下载 ──
        self._build_image_downloader_panel(8)

        # 页面只布局一次；容器高度由当前页决定，避免隐藏的长表单撑大滚动区。
        for page in self.frames.values():
            page.place(x=0, y=0, relwidth=1)
            page.bind("<Configure>", self._queue_form_layout)
            pending = [page]
            while pending:
                widget = pending.pop()
                pending.extend(widget.winfo_children())
                if (widget.winfo_class() in ("TLabel", "Label")
                        and widget.winfo_pixels(widget.cget("wraplength") or 0)):
                    self._form_wrap_labels.append(widget)

        self.select_tab(operations[0][0])

    # ---------- 通用工具面板 ----------

    def _build_tool_panel(self, idx, internal_name, btn_name, prompt, func, filetypes, allow_dir=False):
        f = ttk.Frame(self.cards_frame)
        self.frames[internal_name] = f

        content = ttk.Frame(f)
        content.pack(fill="x", expand=False)

        ttk.Label(content, text="输入文件", style="Section.TLabel",
                  foreground=PRIMARY).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        ttk.Label(content, text=prompt, foreground=MUTED).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(0, 8))

        var = StringVar()
        ttk.Entry(content, textvariable=var).grid(
            row=2, column=0, columnspan=2, sticky="ew")

        if allow_dir:
            browse_cmd = lambda: self._browse_dir(var)
        else:
            browse_cmd = lambda: self.browse_file(var, filetypes)
        ttk.Button(content, text="浏览文件", command=browse_cmd).grid(row=2, column=2, padx=(10, 0))

        ttk.Label(content, text="执行",
                  style="Section.TLabel",
                  foreground=PRIMARY).grid(row=3, column=0, columnspan=3, sticky="w", pady=(32, 12))
        ttk.Label(content, text="确认输入后开始处理。进度与结果路径会显示在运行记录中。",
                  foreground=MUTED, justify="left").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(0, 16))

        run_button = ttk.Button(content, text="运行", style="Primary.TButton",
                                command=lambda: self.run_operation(internal_name, func, var.get()))
        run_button.grid(row=5, column=0, columnspan=3, sticky="ew")
        self.run_buttons.append(run_button)

        content.columnconfigure(0, weight=1)
        self._create_nav_button(idx, internal_name, btn_name)

    # ---------- CSV 按 title 拆分面板 ----------

    def _build_split_panel(self, idx):
        internal_name = "CSV 按 title 拆分"
        f = ttk.Frame(self.cards_frame)
        self.frames[internal_name] = f

        self.split_path_var = StringVar()
        self.split_title_var = StringVar(value=DEFAULT_TITLE_COL)
        self.split_price_var = StringVar(value=DEFAULT_PRICE_COL)
        self.split_parts_var = IntVar(value=DEFAULT_PARTS)
        self.split_overwrite_var = BooleanVar(value=True)

        content = ttk.Frame(f)
        content.pack(fill="x", expand=False)
        content.columnconfigure(1, weight=1)

        ttk.Label(content, text="输入文件或目录").grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(content, textvariable=self.split_path_var).grid(
            row=1, column=1, sticky="ew", pady=6)
        ttk.Button(content, text="选择目录或文件",
                   command=lambda: self._browse_dir(self.split_path_var)).grid(
            row=1, column=2, padx=(12, 0), pady=6)

        param_row = ttk.Frame(content)
        param_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        for column in range(3):
            param_row.columnconfigure(column, weight=1, uniform="split_parameters")
        ttk.Label(param_row, text="分组列:").grid(row=0, column=0, sticky="w")
        ttk.Entry(param_row, textvariable=self.split_title_var, width=9).grid(
            row=1, column=0, sticky="ew", padx=(0, 10), pady=(4, 0))
        ttk.Label(param_row, text="价格列:").grid(row=0, column=1, sticky="w")
        ttk.Entry(param_row, textvariable=self.split_price_var, width=9).grid(
            row=1, column=1, sticky="ew", padx=(0, 10), pady=(4, 0))
        ttk.Label(param_row, text="拆分份数:").grid(row=0, column=2, sticky="w")
        ttk.Spinbox(param_row, from_=1, to=99, width=5, textvariable=self.split_parts_var).grid(
            row=1, column=2, sticky="ew", pady=(4, 0))

        ttk.Checkbutton(content, text="覆盖同名文件（不勾选则按「_新、_新2…」另存）",
                        variable=self.split_overwrite_var).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))

        run_button = ttk.Button(content, text="开始拆分", style="Primary.TButton", command=self._run_split)
        run_button.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(15, 0))
        self.run_buttons.append(run_button)

        self._create_nav_button(idx, internal_name, "CSV 按 title 拆分")

    def _run_split(self):
        input_path = strip_quotes(self.split_path_var.get())
        if not input_path:
            messagebox.showwarning("缺少文件", "请先选择 CSV 文件或文件夹。")
            return
        if not Path(input_path).exists():
            messagebox.showerror("路径不存在", input_path)
            return

        try:
            parts = int(self.split_parts_var.get())
        except (tk.TclError, ValueError):
            messagebox.showwarning("提示", "拆分份数必须是数字。")
            return
        if parts < 1:
            messagebox.showwarning("提示", "拆分份数至少为 1。")
            return

        title_col = self.split_title_var.get().strip()
        if not title_col:
            messagebox.showwarning("提示", "请填写分组列名。")
            return
        price_col = self.split_price_var.get().strip()
        overwrite = self.split_overwrite_var.get()

        self.set_running(True)
        self._log_separator("CSV 按 title 拆分")
        self.log(f"输入: {input_path}")
        self.log(f"分组列: {title_col}    价格列: {price_col or '（空，保持原序）'}    份数: {parts}")

        def worker():
            try:
                files = split_by_title_mod.collect_csv_files_split(input_path)
                if not files:
                    raise ValueError(f"未找到 csv 文件: {input_path}")
                self.log(f"待处理 {len(files)} 个文件")
                self.log("-" * 60)

                total_rows = total_files = failed = 0
                for path in files:
                    try:
                        stat = split_by_title_mod.split_by_title(path, parts, title_col, price_col,
                                                                 overwrite=overwrite, log=self.log)
                    except Exception as exc:
                        failed += 1
                        self.log(f"[失败] {path.name}：{exc}")
                        continue
                    if stat:
                        total_files += 1
                        total_rows += stat["total"]

                self.log("-" * 60)
                summary = f"处理完成：{total_files} 个文件，共 {total_rows} 行，各拆成 {parts} 份"
                if failed:
                    summary += f"，失败 {failed} 个"
                self.log(summary)
            except Exception as exc:
                self.log(f"失败: {exc}")
                self.root.after(0, messagebox.showerror, "运行失败", str(exc))
            finally:
                self.root.after(0, lambda: self.set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- CSV 按 title 切分面板 ----------

    def _build_split_each_panel(self, idx):
        internal_name = "CSV 按 title 切分"
        f = ttk.Frame(self.cards_frame)
        self.frames[internal_name] = f

        self.split_each_path_var = StringVar()
        self.split_each_title_var = StringVar(value=DEFAULT_TITLE_COL)
        self.split_each_overwrite_var = BooleanVar(value=True)

        content = ttk.Frame(f)
        content.pack(fill="x", expand=False)
        content.columnconfigure(1, weight=1)

        ttk.Label(content, text="输入文件或目录").grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(content, textvariable=self.split_each_path_var).grid(
            row=1, column=1, sticky="ew", pady=6)
        ttk.Button(content, text="选择目录或文件",
                   command=lambda: self._browse_dir(self.split_each_path_var)).grid(
            row=1, column=2, padx=(12, 0), pady=6)

        param_row = ttk.Frame(content)
        param_row.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))

        ttk.Label(param_row, text="分组列").pack(side="left")
        ttk.Entry(param_row, textvariable=self.split_each_title_var, width=12).pack(side="left", padx=(4, 15))

        ttk.Checkbutton(content, text="覆盖同名文件（不勾选则按「_新、_新2…」另存）",
                        variable=self.split_each_overwrite_var).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))

        run_button = ttk.Button(content, text="开始切分", style="Primary.TButton", command=self._run_split_each)
        run_button.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(15, 0))
        self.run_buttons.append(run_button)

        self._create_nav_button(idx, internal_name, "CSV 按 title 切分")

    def _run_split_each(self):
        input_path = strip_quotes(self.split_each_path_var.get())
        if not input_path:
            messagebox.showwarning("缺少文件", "请先选择 CSV 文件或文件夹。")
            return
        if not Path(input_path).exists():
            messagebox.showerror("路径不存在", input_path)
            return

        title_col = self.split_each_title_var.get().strip()
        if not title_col:
            messagebox.showwarning("提示", "请填写分组列名。")
            return
        overwrite = self.split_each_overwrite_var.get()

        self.set_running(True)
        self._log_separator("CSV 按 title 切分")
        self.log(f"输入: {input_path}")
        self.log(f"分组列: {title_col}    覆盖: {'是' if overwrite else '否'}")

        def worker():
            try:
                files = split_by_title_mod.collect_csv_files_split(input_path)
                if not files:
                    raise ValueError(f"未找到 csv 文件: {input_path}")
                self.log(f"待处理 {len(files)} 个文件")
                self.log("-" * 60)

                total_rows = total_files = total_titles = failed = 0
                for path in files:
                    try:
                        stat = split_by_title_each_mod.split_by_title_each(path, title_col,
                                                                           overwrite=overwrite, log=self.log)
                    except Exception as exc:
                        failed += 1
                        self.log(f"[失败] {path.name}：{exc}")
                        continue
                    if stat:
                        total_files += 1
                        total_rows += stat["total"]
                        total_titles += stat["groups"]

                self.log("-" * 60)
                summary = f"处理完成：{total_files} 个文件，共 {total_rows} 行 / {total_titles} 个 title"
                if failed:
                    summary += f"，失败 {failed} 个"
                self.log(summary)
            except Exception as exc:
                self.log(f"失败: {exc}")
                self.root.after(0, messagebox.showerror, "运行失败", str(exc))
            finally:
                self.root.after(0, lambda: self.set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- 图片链接精简面板 ----------

    def _build_src_slim_panel(self, idx):
        internal_name = "图片链接精简"
        f = ttk.Frame(self.cards_frame)
        self.frames[internal_name] = f

        self.slim_path_var = StringVar()
        self.slim_keep_var = IntVar(value=SRC_ONLY_KEEP)
        self.slim_overwrite_var = BooleanVar(value=True)

        content = ttk.Frame(f)
        content.pack(fill="x", expand=False)
        content.columnconfigure(1, weight=1)

        ttk.Label(
            content,
            text=("按 styles1 精简 src_links 列：\n"
                  "已被 styles1 引用的图片会全部保留。未引用的图片只保留开头指定张数。\n"
                  "精简结果写回源文件的 src_links 列。"),
            font=("Microsoft YaHei UI", 10),
            foreground=MUTED, wraplength=480,
            justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 15))

        ttk.Label(content, text="输入文件或目录").grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(content, textvariable=self.slim_path_var).grid(
            row=1, column=1, sticky="ew", pady=6)
        ttk.Button(content, text="选择目录或文件",
                   command=lambda: self._browse_dir(self.slim_path_var)).grid(
            row=1, column=2, padx=(12, 0), pady=6)

        param_row = ttk.Frame(content)
        param_row.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))

        ttk.Label(param_row, text="未引用图片保留张数").pack(side="left")
        ttk.Spinbox(param_row, from_=0, to=99, width=5, textvariable=self.slim_keep_var).pack(
            side="left", padx=(6, 0))

        ttk.Checkbutton(content, text="覆盖原文件（自动备份为 .bak；\n不勾选则另存为「_图片精简」）",
                        variable=self.slim_overwrite_var).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(10, 0))

        run_button = ttk.Button(content, text="开始精简", style="Primary.TButton", command=self._run_src_slim)
        run_button.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(15, 0))
        self.run_buttons.append(run_button)

        self._create_nav_button(idx, internal_name, "图片链接精简")

    def _run_src_slim(self):
        input_path = strip_quotes(self.slim_path_var.get())
        if not input_path:
            messagebox.showwarning("缺少文件", "请先选择 Excel 文件或文件夹。")
            return
        if not Path(input_path).exists():
            messagebox.showerror("路径不存在", input_path)
            return

        try:
            keep = int(self.slim_keep_var.get())
        except (tk.TclError, ValueError):
            messagebox.showwarning("提示", "保留张数必须是数字。")
            return
        if keep < 0:
            messagebox.showwarning("提示", "保留张数不能为负数。")
            return

        overwrite = self.slim_overwrite_var.get()

        self.set_running(True)
        self._log_separator("图片链接精简")
        self.log(f"输入: {input_path}")
        self.log(f"未引用图片保留张数: {keep}    覆盖原文件: {'是（备份 .bak）' if overwrite else '否'}")

        def worker():
            try:
                slim_src_links_mod.slim_src_links_target(input_path, keep=keep, overwrite=overwrite, log=self.log)
            except Exception as exc:
                self.log(f"失败: {exc}")
                self.root.after(0, messagebox.showerror, "运行失败", str(exc))
            finally:
                self.root.after(0, lambda: self.set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- JSON 尺码面板 ----------

    def _build_size_panel(self, idx):
        name = "JSON 尺码调整"
        content = ttk.Frame(self.cards_frame)
        self.frames[name] = content
        content.columnconfigure(1, weight=1)
        self.size_path_var = StringVar()
        self.size_count_var = StringVar(value="8")
        self.size_custom_var = StringVar()
        self.size_add_missing_var = BooleanVar(value=True)
        self.size_backup_var = BooleanVar(value=True)
        self.size_adaptive_var = BooleanVar(value=False)

        ttk.Label(content, text="商品 JSON", foreground=PRIMARY,
                  style="Section.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))
        ttk.Entry(content, textvariable=self.size_path_var).grid(
            row=1, column=0, columnspan=3, sticky="ew")
        browse = ttk.Frame(content)
        browse.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Button(browse, text="选择文件", command=lambda: self.browse_file(
            self.size_path_var, [("JSON 文件", "*.json")],
        )).pack(side="left")
        ttk.Button(browse, text="选择目录", command=self._browse_size_dir).pack(side="left", padx=(4, 0))

        ttk.Label(content, text="尺码规则", foreground=PRIMARY,
                  style="Section.TLabel").grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(24, 10))
        presets = ttk.Frame(content)
        presets.grid(row=4, column=0, columnspan=3, sticky="w", pady=(0, 10))
        ttk.Label(presets, text="预设数量").pack(side="left", padx=(0, 10))
        ttk.Spinbox(presets, from_=2, to=9, width=5, textvariable=self.size_count_var).pack(side="left")
        ttk.Label(presets, text="自定义为空时使用").pack(side="left", padx=(10, 0))
        ttk.Label(content, text="自定义尺码（可选）").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(0, 6))
        ttk.Entry(content, textvariable=self.size_custom_var).grid(
            row=6, column=0, columnspan=3, sticky="ew")
        ttk.Label(content, text="用逗号或分号分隔，例如：S, M, L",
                  foreground=MUTED).grid(row=7, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.size_preview = ttk.Label(content, foreground=PRIMARY, wraplength=380, justify="left")
        self.size_preview.grid(row=8, column=0, columnspan=3, sticky="w", pady=(12, 0))

        options = ttk.Frame(content)
        options.grid(row=9, column=0, columnspan=3, sticky="w", pady=(14, 0))
        ttk.Checkbutton(options, text="补充没有 Size 的商品", variable=self.size_add_missing_var).pack(side="left")
        ttk.Checkbutton(options, text="写入前备份", variable=self.size_backup_var).pack(side="left", padx=(16, 0))
        adaptive_row = ttk.Frame(content)
        adaptive_row.grid(row=10, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Checkbutton(
            adaptive_row, text="自适应（按各商品自身 Size 个数套标准序列，\n忽略预设数量/自定义）",
            variable=self.size_adaptive_var,
        ).pack(side="left")
        actions = ttk.Frame(content)
        actions.grid(row=11, column=0, columnspan=3, sticky="w", pady=(20, 12))
        self.size_check_button = ttk.Button(actions, text="读取检查", command=lambda: self._run_size_fix(check_only=True))
        self.size_check_button.pack(side="left")
        self.size_apply_button = ttk.Button(actions, text="执行修改", style="Primary.TButton", command=self._run_size_fix, state="disabled")
        self.size_apply_button.pack(side="left", padx=(8, 0))
        self.run_buttons.extend([self.size_check_button, self.size_apply_button])
        for variable in (self.size_path_var, self.size_count_var, self.size_custom_var, self.size_add_missing_var, self.size_adaptive_var):
            variable.trace_add("write", self._update_size_preview)
        self._update_size_preview()
        self._create_nav_button(idx, name, name)

    def _browse_size_dir(self):
        selected = filedialog.askdirectory(title="选择商品 JSON 目录")
        if selected:
            self.size_path_var.set(strip_quotes(selected))

    def _size_values(self):
        custom = json_sizes.parse_size_list(self.size_custom_var.get())
        if custom:
            return custom
        try:
            count = int(self.size_count_var.get())
        except (tk.TclError, ValueError):
            return []
        return list(json_sizes.SIZE_PRESETS.get(count, []))

    def _size_signature(self):
        adaptive = bool(self.size_adaptive_var.get())
        return (strip_quotes(self.size_path_var.get()),
                tuple(self._size_values()) if not adaptive else (),
                bool(self.size_add_missing_var.get()), adaptive)

    def _update_size_preview(self, *_):
        self._size_checked = None
        self._size_files = []
        adaptive = bool(self.size_adaptive_var.get())
        sizes = self._size_values()
        if adaptive:
            self.size_preview.configure(
                text="自适应模式：按各商品自身 Size 个数套标准序列（2–9 码，超过 9 码保留原值）",
                foreground=PRIMARY,
            )
        elif sizes:
            self.size_preview.configure(
                text=(f"将写入 {len(sizes)} 个尺码：{' / '.join(sizes)}" if sizes
                      else "请填写有效数量（预设支持 2–9 码），或填写自定义列表"),
                foreground=PRIMARY if sizes else ERROR,
            )
        else:
            self.size_preview.configure(
                text="请填写有效数量（预设支持 2–9 码），或填写自定义列表",
                foreground=ERROR,
            )
        self._update_size_apply_state()

    def _update_size_apply_state(self):
        ready = (not self.running and self._size_checked is not None
                 and self._size_checked == self._size_signature() and bool(self._size_files))
        self.size_apply_button.configure(state="normal" if ready else "disabled")

    def _run_size_fix(self, check_only=False):
        if self.running:
            return
        signature = self._size_signature()
        source, sizes, add_missing, adaptive = signature
        if not source or (not sizes and not adaptive):
            messagebox.showwarning("提示", "请选择商品 JSON 文件或目录，并指定有效尺码（或勾选自适应）。")
            return
        if not check_only and self._size_checked != signature:
            messagebox.showwarning("提示", "设置已改变，请先重新「读取检查」。")
            return
        try:
            files = json_sizes.iter_targets(source) if check_only else list(self._size_files)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法读取", str(exc))
            return
        if not files:
            messagebox.showwarning("提示", "没有可处理的 JSON 文件。")
            return
        backup = bool(self.size_backup_var.get())
        self._size_checked = None
        self._size_files = []
        self.set_running(True)
        self._log_separator("JSON 尺码调整 · " + ("读取检查" if check_only else "执行修改"))
        self.log(f"输入：{source}")

        def finish(stats, error):
            if check_only and stats and stats["readable"] and self._size_signature() == signature:
                self._size_checked = signature
                self._size_files = stats["readable"]
                self.log("检查完成，可以点击「执行修改」；读取失败的文件不会写入。")
            self.set_running(False)
            if error is not None:
                messagebox.showerror("运行失败", error)
            elif check_only:
                if not stats["readable"]:
                    messagebox.showwarning("检查失败", "没有读取成功的商品文件，请查看日志。")
            else:
                summary = (f"写入 {stats['written']} 个文件，跳过 {stats['skipped']} 个，"
                           f"失败 {stats['failed']} 个")
                if stats["failed"]:
                    messagebox.showwarning("部分失败", summary + "，详见日志。")
                else:
                    messagebox.showinfo("完成", summary)

        def worker():
            stats = None
            error = None
            try:
                stats = json_sizes.process_json_sizes(files, sizes, add_missing=add_missing, backup=backup,
                                                      check_only=check_only, adaptive=adaptive, log=self.log)
            except Exception as exc:
                error = str(exc)
                self.log(f"失败：{error}")
            finally:
                self.root.after(0, finish, stats, error)

        threading.Thread(target=worker, daemon=True).start()

    # ---------- 图片下载面板 ----------

    def _build_image_downloader_panel(self, idx):
        internal_name = "图片下载"
        f = ttk.Frame(self.cards_frame)
        self.frames[internal_name] = f

        self.download_csv_var = StringVar()
        self.download_site_var = StringVar(value=DEFAULT_WP_SITE)
        self.download_workers_var = IntVar(value=20)

        content = ttk.Frame(f)
        content.pack(fill="x", expand=False)
        content.columnconfigure(1, weight=1)

        ttk.Label(
            content,
            text=("从 CSV 的 Images 列下载图片，统一转为 JPG，\n"
                  "并把成功下载的链接替换为 WordPress 上传路径。"),
            font=("Microsoft YaHei UI", 10),
            foreground=MUTED, wraplength=480, justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 15))

        ttk.Label(content, text="CSV 源文件").grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(content, textvariable=self.download_csv_var).grid(
            row=1, column=1, sticky="ew", pady=6)
        ttk.Button(content, text="选择 CSV",
                   command=self._browse_download_csv).grid(
            row=1, column=2, padx=(12, 0), pady=6)

        ttk.Label(content, text="WordPress 站点").grid(
            row=2, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Entry(content, textvariable=self.download_site_var).grid(
            row=2, column=1, sticky="ew", pady=6)

        ttk.Label(content, text="并发线程数（1–50）").grid(
            row=3, column=0, sticky="w", padx=(0, 12), pady=6)
        ttk.Spinbox(content, from_=1, to=50, width=8,
                    textvariable=self.download_workers_var).grid(
            row=3, column=1, sticky="w", pady=6)

        run_button = ttk.Button(content, text="开始下载", style="Primary.TButton",
                                command=self._run_image_downloader)
        run_button.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(15, 0))
        self.run_buttons.append(run_button)

        self._create_nav_button(idx, internal_name, "图片下载")

    def _browse_download_csv(self):
        selected = filedialog.askopenfilename(
            title="选择 CSV 文件",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not selected:
            return
        self.download_csv_var.set(strip_quotes(selected))
        domain = image_downloader_mod._extract_domain_from_name(selected)
        if domain:
            self.download_site_var.set(f"https://{domain}/")
            self.log(f"已从文件名识别域名: {domain}，自动填入地址 https://{domain}/")

    def _run_image_downloader(self):
        csv_file = strip_quotes(self.download_csv_var.get())
        if not csv_file:
            messagebox.showwarning("缺少文件", "请先选择 CSV 文件。")
            return
        if not Path(csv_file).exists():
            messagebox.showerror("路径不存在", csv_file)
            return

        wp_site = self.download_site_var.get().strip()
        if not wp_site:
            messagebox.showwarning("提示", "请填写 WordPress 站点地址。")
            return
        if not wp_site.startswith("https://"):
            messagebox.showwarning("提示", "WordPress 地址必须以 https:// 开头。")
            return

        try:
            workers = int(self.download_workers_var.get())
        except (tk.TclError, ValueError):
            messagebox.showwarning("提示", "并发线程数必须是数字。")
            return
        if workers < 1 or workers > 50:
            messagebox.showwarning("提示", "并发线程数必须在 1-50 之间。")
            return

        self.set_running(True)
        self._log_separator("图片下载")
        self.log(f"CSV 文件: {csv_file}")
        self.log(f"WordPress 地址: {wp_site}")
        self.log(f"下载线程数: {workers}")

        def worker():
            try:
                stat = image_downloader_mod.download_images(
                    csv_file, wp_site, workers=workers, log=self.log)
                self.log("-" * 60)
                self.log(f"完成：共 {stat['total']} 张，成功 {stat['success']}，失败 {stat['failed']}")
                self.log(f"新 CSV 文件: {stat['new_csv']}")
                self.log(f"图片目录: {stat['image_dir']}")
            except Exception as exc:
                self.log(f"失败: {exc}")
                self.root.after(0, messagebox.showerror, "运行失败", str(exc))
            finally:
                self.root.after(0, lambda: self.set_running(False))

        threading.Thread(target=worker, daemon=True).start()

    # ---------- 公共 UI ----------

    def _resize_workspace(self, _event):
        self._queue_form_layout()

    def _queue_form_layout(self, _event=None):
        if self._form_layout_job is None:
            self._form_layout_job = self.root.after_idle(self._layout_form)

    def _cancel_form_layout(self, _event=None):
        if self._form_layout_job is not None:
            self.root.after_cancel(self._form_layout_job)
            self._form_layout_job = None

    def _layout_form(self):
        self._form_layout_job = None
        width = max(1, self.form_canvas.winfo_width())
        if width != self._form_width:
            self._form_width = width
            self.form_canvas.itemconfigure(self._form_window, width=width)
            self.tool_description_label.configure(wraplength=max(240, width))
            for label in self._form_wrap_labels:
                label.configure(wraplength=max(240, width - 10))
            # 等待换行后的请求高度稳定，再统一更新滚动区。
            self._queue_form_layout()
            return
        page = self.frames.get(self._active_tab)
        if page is None:
            return
        height = max(1, page.winfo_reqheight())
        if height != self._form_height:
            self._form_height = height
            self.form_canvas.itemconfigure(self._form_window, height=height)
        region = (0, 0, width, height)
        if region != self._form_scrollregion:
            self._form_scrollregion = region
            self.form_canvas.configure(scrollregion=region)
        if self._reset_form_scroll:
            self.form_canvas.yview_moveto(0)
            self._reset_form_scroll = False

    def _create_nav_button(self, idx, internal_name, display_text):
        """保留原有索引与名称，以紧凑纵向导航展示八个工具。"""
        btn = WorkbenchNav(
            self.tab_frame, idx + 1, display_text, hint="",
            command=lambda n=internal_name: self.select_tab(n), width=198,
        )
        btn.pack(fill="x", pady=(0, 4))
        self.tab_buttons[internal_name] = btn

    def _log_separator(self, name):
        self._append_log(f"[{time.strftime('%H:%M:%S')}][{name}]======================")

    def select_tab(self, name):
        """切换选中功能面板；同页点击不改布局、滚动或日志。"""
        if name == self._active_tab:
            return
        index = list(self.tab_buttons).index(name)
        self._active_tab = name
        show_stacked_page(self.frames, name)
        for n, btn in self.tab_buttons.items():
            btn.set_selected(n == name)
        self.tool_number.set(f"{index + 1:02d} / 09")
        self.tool_title.set(TOOL_DETAILS[index][0])
        self.tool_description.set(TOOL_DETAILS[index][1])
        self._reset_form_scroll = True
        self._queue_form_layout()
        self._log_separator(name)

    def browse_file(self, var, filetypes):
        selected = filedialog.askopenfilename(
            title="选择输入文件",
            filetypes=filetypes + [("所有文件", "*.*")],
        )
        if selected:
            var.set(strip_quotes(selected))

    def _browse_dir(self, var):
        """目录选择：既可以选文件夹，也可以选单个文件。"""
        choice = messagebox.askyesnocancel(
            "选择目标",
            "是 → 选择文件夹（递归处理其中的 CSV / XLSX）\n否 → 选择单个文件",
        )
        if choice is None:
            return
        if choice:
            selected = filedialog.askdirectory(title="选择文件夹")
        else:
            selected = filedialog.askopenfilename(
                title="选择文件",
                filetypes=[("所有支持", "*.csv *.xlsx"), ("CSV 文件", "*.csv"),
                           ("Excel 文件", "*.xlsx"), ("所有文件", "*.*")],
            )
        if selected:
            var.set(strip_quotes(selected))

    def log(self, text=""):
        self.root.after(0, self._append_log, str(text))

    def _append_log(self, text):
        self.log_box.insert("end", f"{text}\n")
        self.log_box.see("end")

    def clear_log(self):
        self.log_box.delete("1.0", "end")

    def set_running(self, running):
        self.running = running
        state = "disabled" if running else "normal"
        for button in self.run_buttons:
            button.configure(state=state)
        if hasattr(self, "size_apply_button"):
            self._update_size_apply_state()
        self.status.set("运行中" if running else "就绪")
        self.status_dot.itemconfigure(self.status_dot_item, fill=PRIMARY if running else MUTED)

    def run_operation(self, name, func, input_file):
        input_file = strip_quotes(input_file)
        if not input_file:
            messagebox.showwarning("缺少文件", "请先选择输入文件或文件夹。")
            return
        if not Path(input_file).exists():
            messagebox.showerror("路径不存在", input_file)
            return

        self.set_running(True)
        self._log_separator(name)
        self.log(f"输入: {input_file}")

        def worker():
            try:
                output = func(input_file, self.log)
                self.log(f"完成: {name}")
                if output:
                    self.log(f"输出: {output}")
            except Exception as exc:
                self.log(f"失败: {exc}")
                self.root.after(0, messagebox.showerror, "运行失败", str(exc))
            finally:
                self.root.after(0, lambda: self.set_running(False))

        threading.Thread(target=worker, daemon=True).start()


def main():
    from tkinter import Tk
    root = Tk()
    SwitchToolGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
