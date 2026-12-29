# -*- coding: utf-8 -*-
"""商品描述编辑器（tkinter 桌面版，JSON / CSV 自动识别）。

打开文件时按后缀自动选择底层格式：
- `.json`：V2 商品汇总 JSON（商品记录数组），编辑每条记录的 `body_html`；
- `.csv`：WooCommerce 商品 CSV，编辑描述列（默认 `Description`），
  且只允许 `Type` 为 variable / simple 的行参与编辑与批量处理。

共同的界面与功能：
- 左侧：商品列表（搜索 / 过滤），中间：HTML 源码编辑，右侧：HTML 近似渲染预览。
- 源码读出时格式化为多行缩进，保存/导出时统一压回紧凑单行。
- 导出另存为 `<原文件名>_edited_YYYYMMDD_HHMMSS.<后缀>`，不覆盖原文件：
  JSON 保持对象数组、2 空格缩进与字段原样；CSV 保持表头、行序、列数、BOM 与换行风格，
  只改描述列。
- 精确渲染用「浏览器预览」生成临时 HTML 文档并用系统浏览器打开。
"""

import os
import queue
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from workbench_ui import (
    BG, SURFACE, INPUT, TEXT, MUTED, FOCUS, SELECTION, SELECTION_FG,
    RAISED, LINE, DANGER, apply_workbench_controls, choose_font, MONO_FONTS,
)
from document import DocumentError, load_document
from html_renderer import HtmlRenderer, build_browser_html
from html_format import format_html, normalize_html
from batch_delete import (
    plain_text, segments_in_range, contains_key, remove_segments,
    contains_keyword, remove_segments_containing,
)
from batch_insert import normalize_block, append_content
from product_attributes import build_attribute_block, prepend_block
from translator import (
    TranslationCancelled, TranslationError, TranslationService,
    extract_units, model_status,
)


class DescriptionEditor(tk.Tk):
    def __init__(self):
        super().__init__()
        # 字体探测需要已创建的 root，故延迟到此处。
        self.FONT_UI = choose_font(self)
        self.FONT_MONO = choose_font(self, MONO_FONTS)
        self.title("商品描述编辑器")
        self.geometry("1500x900")
        self.minsize(1080, 640)
        self.configure(bg=BG)
        apply_workbench_controls(self)
        self._style_treeview()
        self._apply_window_icon()

        # ---- 状态 ----
        self.doc = None             # JsonDocument / CsvDocument，按文件后缀加载
        self.current = -1           # 当前行索引（数据行，从 0 开始）
        self.dirty = False
        self.changed = set()
        self.filter_mode = "desc"
        self.query = ""
        self.visible = []
        self._preview_job = None
        self._loading = False
        self.renderer = HtmlRenderer()
        self.match_keys = []
        self.match_hits = []
        self.match_vars = {}
        self.match_mode = tk.StringVar(value="整句")
        self.match_mode_value = "sentence"
        self.match_keyword = ""
        self.desc_column_var = tk.StringVar(value="")
        # 中文对照（离线翻译）状态
        self.right_view = "preview"
        self.trans_service = None
        self._trans_queue = queue.Queue()
        self._trans_job = 0
        self._trans_cancel = None
        self._trans_running = False
        self._trans_started = 0.0
        self._trans_source = ""
        self._trans_units = []
        self._trans_ranges = []
        self._trans_active_tag = None
        self._trans_poll_id = None

        self._build_ui()
        self._set_right_view("preview", translate=False)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind_all("<Control-s>", lambda e: self.save_current())
        self.bind_all("<Alt-Up>", lambda e: self.move(-1))
        self.bind_all("<Alt-Down>", lambda e: self.move(1))

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _apply_window_icon(self):
        """为窗口标题栏设置图标（未打包时取同目录 icon.png，打包后取资源目录）。"""
        bases = [Path(getattr(sys, "_MEIPASS", "")), HERE]
        for base in bases:
            if not base:
                continue
            png = base / "icon.png"
            if not png.exists():
                continue
            try:
                photo = tk.PhotoImage(file=str(png))
                self.iconphoto(True, photo)
                self._window_icon = photo  # 保持引用，避免被垃圾回收
                return
            except Exception:
                continue

    def _style_treeview(self):
        st = ttk.Style(self)
        st.configure("Treeview", background=SURFACE, fieldbackground=INPUT,
                     foreground=TEXT, bordercolor=LINE, rowheight=30, font=(self.FONT_UI, 10))
        st.configure("Treeview.Heading", background=RAISED, foreground=TEXT,
                     bordercolor=LINE, font=(self.FONT_UI, 10, "bold"))
        st.map("Treeview", background=[("selected", SELECTION)],
               foreground=[("selected", SELECTION_FG)])

    def _build_ui(self):
        bar = ttk.Frame(self, padding=(12, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="打开文件", command=self.open_file).pack(side="left")
        ttk.Button(bar, text="保存修改", style="Primary.TButton", command=self.save_current).pack(side="left", padx=6)
        self.btn_export = ttk.Button(bar, text="导出", command=self.export_file, state="disabled")
        self.btn_export.pack(side="left")
        ttk.Label(bar, text="描述列", style="Muted.TLabel").pack(side="left", padx=(12, 2))
        self.cmb_desc_col = ttk.Combobox(bar, textvariable=self.desc_column_var,
                                         state="disabled", width=18)
        self.cmb_desc_col.pack(side="left")
        self.cmb_desc_col.bind("<<ComboboxSelected>>", self._on_desc_column_changed)
        ttk.Label(bar, text="匹配", style="Muted.TLabel").pack(side="left", padx=(10, 2))
        self.cmb_match_mode = ttk.Combobox(bar, textvariable=self.match_mode,
                                           values=("整句", "关键词"), state="readonly", width=6)
        self.cmb_match_mode.pack(side="left")
        ttk.Button(bar, text="检查相同描述", command=self.check_duplicates).pack(side="left", padx=6)
        ttk.Button(bar, text="批量新增", command=self.batch_insert).pack(side="left")
        ttk.Button(bar, text="一键添加属性", command=self.add_product_attributes).pack(side="left", padx=6)
        ttk.Button(bar, text="浏览器预览", command=self.browser_preview).pack(side="left", padx=6)
        self.lbl_file = ttk.Label(bar, text="未打开文件", style="Muted.TLabel")
        self.lbl_file.pack(side="left", padx=(14, 0))
        self.lbl_stat = ttk.Label(bar, text="")
        self.lbl_stat.pack(side="right")

        main = ttk.PanedWindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, padx=12, pady=(0, 6))

        # 左：行列表
        left = ttk.Frame(main, width=300)
        head = ttk.Frame(left, padding=(0, 0, 0, 6))
        head.pack(fill="x")
        ttk.Label(head, text="商品列表", style="Section.TLabel").pack(side="left")
        self.lbl_listmeta = ttk.Label(head, text="0 条", style="Muted.TLabel")
        self.lbl_listmeta.pack(side="right")
        self.var_search = tk.StringVar()
        ttk.Entry(left, textvariable=self.var_search).pack(fill="x", pady=(0, 6))
        self.var_search.trace_add("write", lambda *_: self._on_search())
        seg = ttk.Frame(left)
        seg.pack(fill="x", pady=(0, 6))
        self.filter_btns = {}
        for i, (key, label) in enumerate([("desc", "有描述"), ("all", "全部行"), ("changed", "已修改")]):
            b = ttk.Button(seg, text=label, command=lambda k=key: self.set_filter(k))
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 2, 0))
            seg.columnconfigure(i, weight=1)
            self.filter_btns[key] = b
        self._update_filter_buttons()

        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill="both", expand=True)
        cols = ("id", "name", "len", "flag")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        for key, text, width in [("id", "ID", 84), ("name", "标题", 170), ("len", "字数", 46), ("flag", "", 26)]:
            self.tree.heading(key, text=text)
            self.tree.column(key, width=width, anchor="w" if key in ("id", "name") else "center",
                             stretch=(key == "name"))
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        main.add(left, weight=2)

        # 中：源码
        mid = ttk.Frame(main, width=520)
        mh = ttk.Frame(mid, padding=(0, 0, 0, 6))
        mh.pack(fill="x")
        ttk.Label(mh, text="HTML 源码（可编辑）", style="Section.TLabel").pack(side="left")
        self.lbl_srcmeta = ttk.Label(mh, text="", style="Muted.TLabel")
        self.lbl_srcmeta.pack(side="right")
        src_frame = ttk.Frame(mid)
        src_frame.pack(fill="both", expand=True)
        self.src = tk.Text(src_frame, wrap="word", bg=INPUT, fg=TEXT, insertbackground=FOCUS,
                           selectbackground=SELECTION, selectforeground=SELECTION_FG,
                           font=(self.FONT_MONO, 11), relief="flat", padx=10, pady=8,
                           undo=True, maxundo=200)
        self.src.configure(state="disabled")
        svsb = ttk.Scrollbar(src_frame, orient="vertical", command=self.src.yview)
        self.src.configure(yscrollcommand=svsb.set)
        self.src.pack(side="left", fill="both", expand=True)
        svsb.pack(side="right", fill="y")
        self.src.bind("<<Modified>>", self._on_source_modified)
        main.add(mid, weight=4)

        # 右：渲染预览 / 中文对照（同一区域切换）
        right = ttk.Frame(main, width=560)
        self.right = right
        rh = ttk.Frame(right, padding=(0, 0, 0, 6))
        rh.pack(fill="x")
        self.btn_view_preview = ttk.Button(rh, text="渲染预览",
                                           command=lambda: self._set_right_view("preview"))
        self.btn_view_preview.pack(side="left")
        self.btn_view_trans = ttk.Button(rh, text="中文对照",
                                         command=lambda: self._set_right_view("trans"))
        self.btn_view_trans.pack(side="left", padx=(4, 8))
        self.lbl_right_hint = ttk.Label(rh, text="精确效果请用浏览器预览", style="Muted.TLabel")
        self.lbl_right_hint.pack(side="right")

        body = ttk.Frame(right)
        body.pack(fill="both", expand=True)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

        # 预览页
        pv_frame = ttk.Frame(body)
        pv_frame.grid(row=0, column=0, sticky="nsew")
        self.pv_frame = pv_frame
        self.preview = tk.Text(pv_frame, wrap="word", bg="#ffffff", fg="#222222",
                               relief="flat", padx=14, pady=12, font=(self.FONT_UI, 10))
        self.preview.configure(state="disabled")
        pvsb = ttk.Scrollbar(pv_frame, orient="vertical", command=self.preview.yview)
        self.preview.configure(yscrollcommand=pvsb.set)
        self.preview.pack(side="left", fill="both", expand=True)
        pvsb.pack(side="right", fill="y")

        # 中文对照页（只读，不写回 HTML）
        tr_frame = ttk.Frame(body)
        tr_frame.grid(row=0, column=0, sticky="nsew")
        self.tr_frame = tr_frame
        tr_bar = ttk.Frame(tr_frame, padding=(0, 0, 0, 6))
        tr_bar.pack(fill="x")
        self.btn_translate = ttk.Button(tr_bar, text="翻译当前描述", style="Primary.TButton",
                                        command=self.translate_current)
        self.btn_translate.pack(side="left")
        self.lbl_transmeta = ttk.Label(tr_bar, text="本地模型 · 离线 · 只读", style="Muted.TLabel")
        self.lbl_transmeta.pack(side="left", padx=(10, 0))
        tr_body = ttk.Frame(tr_frame)
        tr_body.pack(fill="both", expand=True)
        self.trans = tk.Text(tr_body, wrap="word", bg=INPUT, fg=TEXT,
                             insertbackground=INPUT, insertwidth=0, cursor="arrow",
                             relief="flat", padx=10, pady=8, takefocus=0,
                             font=(self.FONT_UI, 11))
        tsb = ttk.Scrollbar(tr_body, orient="vertical", command=self.trans.yview)
        self.trans.configure(yscrollcommand=tsb.set)
        self.trans.pack(side="left", fill="both", expand=True)
        tsb.pack(side="right", fill="y")
        self.trans.tag_configure("hint", foreground=MUTED, font=(self.FONT_UI, 10),
                                 spacing1=2, spacing3=6, lmargin1=8, lmargin2=8, rmargin=10)
        self.trans.tag_configure("warn", foreground=DANGER, font=(self.FONT_UI, 10),
                                 spacing1=2, spacing3=6, lmargin1=8, lmargin2=8, rmargin=10)
        # 译文渲染时的字体/段距标签会在每次渲染时按渲染器配置重新写入
        self.trans.tag_configure("active", background=SELECTION)
        self.trans.tag_raise("active")
        self.trans.bind("<Key>", self._on_trans_key)
        self.trans.bind("<<Paste>>", lambda e: "break")
        self.trans.bind("<<Cut>>", lambda e: "break")
        self._set_trans_message("选中商品后点击「翻译当前描述」。\n\n"
                                "译文仅用于对照阅读，不会写回 HTML，也不影响导出。")
        main.add(right, weight=4)

        # 底部状态栏
        self.status = ttk.Frame(self, padding=(12, 4))
        self.status.pack(fill="x", side="bottom")
        self.lbl_current = ttk.Label(self.status, text="当前: —", style="Muted.TLabel")
        self.lbl_current.pack(side="left")
        self.lbl_state = ttk.Label(self.status, text="未打开文件", style="Muted.TLabel")
        self.lbl_state.pack(side="left", padx=18)
        ttk.Label(self.status, text="Ctrl+S 保存 · Alt+↑/↓ 切换", style="Muted.TLabel").pack(side="right")

    # ------------------------------------------------------------------
    # 文档访问（统一走 document.py，不直接碰 JSON / CSV 底层结构）
    # ------------------------------------------------------------------
    def _desc(self, i):
        return self.doc.desc(i) if self.doc else ""

    def _set_desc(self, i, value):
        if self.doc:
            self.doc.set_desc(i, value)

    def _title(self, i):
        return self.doc.title(i) if self.doc else ""

    def _ident(self, i):
        return self.doc.ident(i) if self.doc else ""

    def _display_ident(self, i):
        return self.doc.display_ident(i) if self.doc else ""

    def _row_type(self, i):
        return self.doc.row_type(i) if self.doc else ""

    def _is_target_row(self, i):
        """批量操作目标行：CSV 仅 variable / simple；JSON 全部记录。"""
        return self.doc.is_target_row(i) if self.doc else False

    def _target_indices(self):
        return self.doc.target_indices() if self.doc else []

    def _require_batch(self, action):
        """批量类操作的统一前置检查：已打开文件、可批量、已定位描述列。"""
        if not self.doc:
            messagebox.showinfo(action, "请先打开一个商品文件（JSON / CSV）。")
            return False
        reason = self.doc.batch_block_reason()
        if reason:
            messagebox.showinfo(action, reason)
            return False
        if not self.doc.has_desc_column:
            messagebox.showinfo(action, "尚未选择描述列，请在顶部「描述列」下拉框选择。")
            return False
        return True

    # ------------------------------------------------------------------
    # 过滤 / 列表
    # ------------------------------------------------------------------
    def _update_filter_buttons(self):
        for key, b in self.filter_btns.items():
            b.configure(style="Primary.TButton" if key == self.filter_mode else "TButton")

    def set_filter(self, mode):
        self.filter_mode = mode
        self._update_filter_buttons()
        self.render_list()

    def _on_search(self):
        self.query = self.var_search.get()
        self.render_list()

    def visible_rows(self):
        if not self.doc:
            return []
        out = []
        q = self.query.strip().lower()
        for i in range(self.doc.row_count):
            if self.filter_mode == "desc":
                if self.doc.restrict_by_type and not self._is_target_row(i):
                    continue
                if not self._desc(i).strip():
                    continue
            if self.filter_mode == "changed" and i not in self.changed:
                continue
            if q and q not in self.doc.search_haystack(i):
                continue
            out.append(i)
        return out

    def render_list(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.visible = self.visible_rows()
        self.lbl_listmeta.configure(text=f"{len(self.visible)} 条")
        if self.doc:
            for i in self.visible:
                flag = "●" if i in self.changed else ""
                self.tree.insert("", "end", iid=str(i),
                                 values=(self._display_ident(i), self._title(i),
                                         len(self._desc(i)), flag))
        if self.current >= 0 and str(self.current) in self.tree.get_children():
            self.tree.selection_set(str(self.current))
            self.tree.see(str(self.current))

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        self.load_row(int(sel[0]))

    # ------------------------------------------------------------------
    # 行操作
    # ------------------------------------------------------------------
    def _show_editor_content(self, raw, title=""):
        """把紧凑 HTML 规整并格式化到源码区，同时同步渲染预览。"""
        normalized = normalize_html(raw)
        val = format_html(normalized)
        self._loading = True
        self.src.configure(state="normal")
        self.src.delete("1.0", "end")
        self.src.insert("1.0", val)
        self.src.edit_modified(False)
        # 源码区保持可编辑：载入后用户即可直接修改。
        self._loading = False
        self.dirty = False
        self.lbl_srcmeta.configure(text=f"显示 {len(val)} 字符 · 写回 {len(normalized)} 字符")
        if title:
            self.lbl_current.configure(text=f"当前: {title}")
        self.render_preview(val)
        self._update_state()
        self._reset_translation_panel()
        if self.right_view == "trans":
            self.after(60, self._auto_translate_current)

    def _show_non_target_row(self, i):
        """CSV 非 variable / simple 行没有 Description，源码区只读并给出说明。"""
        self._loading = True
        self.src.configure(state="normal")
        self.src.delete("1.0", "end")
        self.src.insert(
            "1.0",
            f"该行 Type 为「{self._row_type(i) or '未知'}」，不是 variable / simple，\n"
            "按规则不含 Description，禁止新增或编辑描述。",
        )
        self.src.configure(state="disabled")
        self.src.edit_modified(False)
        self._loading = False
        self.dirty = False
        self.lbl_srcmeta.configure(text="不可编辑")
        self.lbl_current.configure(text=f"当前: {self._title(i) or self._ident(i)}")
        self.render_preview("")
        self._reset_translation_panel("当前行不是 variable / simple，描述只读，无需翻译。")
        self._update_state()

    def load_row(self, i):
        if not self.doc or i == self.current:
            return
        if self.dirty and not messagebox.askyesno("未保存", "当前行有未保存的修改，确定切换吗？"):
            if str(self.current) in self.tree.get_children():
                self.tree.selection_set(str(self.current))
            return
        if self.dirty:
            self.save_current()
            if self.dirty:
                # 保存失败（例如 CSV 尚未选择描述列）时不切换，避免丢失编辑内容。
                if str(self.current) in self.tree.get_children():
                    self.tree.selection_set(str(self.current))
                return
        self.current = i
        if not self.doc.editable(i):
            self._show_non_target_row(i)
            return
        self._show_editor_content(self._desc(i), self._title(i) or self._ident(i) or "—")

    def _on_source_modified(self, _event=None):
        if self._loading or not self.src.edit_modified():
            return
        self.src.edit_modified(False)
        if self.current < 0 or not self.doc or not self.doc.editable(self.current):
            return
        self.dirty = True
        text = self.src.get("1.0", "end-1c")
        self.lbl_srcmeta.configure(text=f"显示 {len(text)} 字符 · 写回 {len(normalize_html(text))} 字符")
        self._update_state()
        if self.right_view == "trans" and self._trans_source and not self._trans_running:
            self.lbl_transmeta.configure(text="源码已修改 · 点击「重新翻译」更新对照")
            self.btn_translate.configure(text="重新翻译")
        if self._preview_job:
            self.after_cancel(self._preview_job)
        self._preview_job = self.after(280, lambda: self.render_preview(text))

    def save_current(self):
        if self.current < 0 or not self.dirty or not self.doc:
            return
        if not self.doc.has_desc_column:
            messagebox.showinfo("保存修改", "尚未选择描述列，请在顶部「描述列」下拉框选择后再保存。")
            return
        if not self.doc.editable(self.current):
            self.dirty = False
            self._update_state()
            return
        compact = normalize_html(self.src.get("1.0", "end-1c"))
        self._set_desc(self.current, compact)
        self.changed.add(self.current)
        self.dirty = False
        self._update_state()
        self.render_list()
        self.status_config(text="已规整为单行并保存到内存（导出后写入文件）")

    def status_config(self, text):
        self.lbl_state.configure(text=text)

    def _update_state(self):
        n = len(self.changed)
        if self.dirty:
            self.lbl_state.configure(text="● 有未保存修改")
        elif n:
            self.lbl_state.configure(text=f"● 已改 {n} 条（未导出）")
        else:
            self.lbl_state.configure(text="无修改")

    def move(self, delta):
        if not self.visible:
            return
        pos = self.visible.index(self.current) if self.current in self.visible else -1
        nxt = 0 if pos < 0 else max(0, min(len(self.visible) - 1, pos + delta))
        self.load_row(self.visible[nxt])

    # ------------------------------------------------------------------
    # 渲染
    # ------------------------------------------------------------------
    def render_preview(self, html):
        parts = self.renderer.parse(html)
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        for key, cfg in self.renderer.tag_specs(self.FONT_MONO).items():
            self.preview.tag_configure(key, **cfg)
        for key, text in parts:
            self.preview.insert("end", text, key)
        self.preview.configure(state="disabled")

    def browser_preview(self):
        if self.current < 0:
            return
        html = self.src.get("1.0", "end-1c")
        doc = build_browser_html(html)
        fd, path = tempfile.mkstemp(prefix="desc_preview_", suffix=".html")
        os.close(fd)
        Path(path).write_text(doc, encoding="utf-8")
        webbrowser.open(Path(path).as_uri())
        self.status_config(text=f"已在浏览器打开预览：{path}")

    # ------------------------------------------------------------------
    # 中文对照（离线翻译，只读，不写回 HTML）
    # ------------------------------------------------------------------
    def _set_right_view(self, view, translate=True):
        self.right_view = view
        active, inactive = "Primary.TButton", "TButton"
        if view == "trans":
            self.tr_frame.tkraise()
            self.btn_view_trans.configure(style=active)
            self.btn_view_preview.configure(style=inactive)
            self.lbl_right_hint.configure(text="按预览格式显示译文 · 点击可定位源码 · 灰色为保留原文")
            if translate:
                self.after(40, self._auto_translate_current)
        else:
            self.pv_frame.tkraise()
            self.btn_view_preview.configure(style=active)
            self.btn_view_trans.configure(style=inactive)
            self.lbl_right_hint.configure(text="精确效果请用浏览器预览")

    def _auto_translate_current(self):
        """切到中文对照页或切换商品后，若当前行尚无结果则自动翻译一次。"""
        if self.right_view != "trans" or self.current < 0 or not self.doc:
            return
        if not self.doc.editable(self.current):
            return
        source = self.src.get("1.0", "end-1c")
        if not source.strip():
            return
        if self._trans_source == source and self._trans_units:
            return
        if self._trans_running:
            return
        self.translate_current()

    def _get_translation_service(self):
        if self.trans_service is None:
            self.trans_service = TranslationService()
        return self.trans_service

    def _on_trans_key(self, event):
        """对照列表只读：拦截输入类按键，保留方向键/翻页/复制。"""
        if event.keysym in ("BackSpace", "Delete", "Return", "KP_Enter", "Tab", "ISO_Left_Tab"):
            return "break"
        if event.state & 0x4:  # Ctrl 组合键（复制、全选等）放行
            return None
        if event.char and event.char.isprintable():
            return "break"
        return None

    def _clear_trans_unit_tags(self):
        for tag in list(self.trans.tag_names()):
            if tag.startswith("unit_"):
                try:
                    self.trans.tag_delete(tag)
                except tk.TclError:
                    pass

    def _set_trans_message(self, text, warn=False):
        self.trans.configure(state="normal", cursor="arrow")
        self.trans.delete("1.0", "end")
        self._clear_trans_unit_tags()
        if text:
            self.trans.insert("1.0", text, "warn" if warn else "hint")

    def _reset_translation_panel(self, message=None):
        """取消进行中的任务并清空对照区（切换商品 / 文档时调用）。"""
        if self._trans_cancel is not None:
            self._trans_cancel.set()
            self._trans_cancel = None
        self._trans_job += 1
        self._trans_running = False
        self._trans_source = ""
        self._trans_units = []
        self._trans_ranges = []
        self._trans_active_tag = None
        self.btn_translate.configure(state="normal", text="翻译当前描述")
        self.lbl_transmeta.configure(text="本地模型 · 离线 · 只读")
        self._set_trans_message(
            message or "选中商品后点击「翻译当前描述」。\n\n"
                       "译文仅用于对照阅读，不会写回 HTML，也不影响导出。")

    def translate_current(self):
        if self.current < 0 or not self.doc:
            messagebox.showinfo("中文对照", "请先打开文件并选中一条商品。")
            return
        if not self.doc.editable(self.current):
            self._reset_translation_panel("当前行不是 variable / simple，描述只读，无需翻译。")
            return
        source = self.src.get("1.0", "end-1c")
        if not source.strip():
            self._reset_translation_panel("当前描述为空。")
            return
        ok, msg = model_status()
        if not ok:
            self.lbl_transmeta.configure(text="翻译不可用")
            self.btn_translate.configure(text="重新检查", state="normal")
            self._set_trans_message(msg, warn=True)
            return
        units = extract_units(source)
        if not units:
            self._reset_translation_panel("未找到可翻译的文本段落（p / li / 标题 / 表格内容）。")
            return

        if self._trans_cancel is not None:
            self._trans_cancel.set()
        cancel = threading.Event()
        self._trans_cancel = cancel
        self._trans_job += 1
        job = self._trans_job
        self._trans_source = ""
        self._trans_units = []
        self._trans_ranges = []
        self._trans_active_tag = None
        self._trans_running = True
        self._trans_started = time.time()
        service = self._get_translation_service()

        self.btn_translate.configure(state="disabled", text="翻译中…")
        self.lbl_transmeta.configure(text=f"正在翻译 {len(units)} 段 · 首次需加载本地模型…")
        self._set_trans_message(f"正在翻译 {len(units)} 段文本…\n\n"
                                "本地 CPU 推理，通常 1~5 秒；重复段落与已翻过的商品会直接命中缓存。")

        def worker():
            try:
                zh = service.translate_units(units, cancel_event=cancel)
                if cancel.is_set():
                    return
                self._trans_queue.put(("ok", job, source, units, zh,
                                       time.time() - self._trans_started, dict(service.last_stats)))
            except TranslationCancelled:
                return
            except Exception as e:  # 依赖/模型/推理异常都在面板内提示
                if not cancel.is_set():
                    self._trans_queue.put(("err", job, str(e)))

        threading.Thread(target=worker, daemon=True, name="translation-worker").start()
        self._schedule_trans_poll()

    def _schedule_trans_poll(self):
        if self._trans_poll_id is None:
            self._trans_poll_id = self.after(80, self._poll_translation)

    def _poll_translation(self):
        self._trans_poll_id = None
        while True:
            try:
                item = self._trans_queue.get_nowait()
            except queue.Empty:
                break
            if item[1] != self._trans_job:
                continue
            if item[0] == "ok":
                _kind, job, source, units, zh, elapsed, stats = item
                self._trans_running = False
                self._render_translation(source, units, zh, elapsed, stats)
            else:
                _kind, job, msg = item
                self._trans_running = False
                self.btn_translate.configure(state="normal", text="重新翻译")
                self.lbl_transmeta.configure(text="翻译失败")
                self._set_trans_message(msg, warn=True)
                self.status_config(text="本地翻译失败，请查看右侧提示")
            return
        if self._trans_running:
            elapsed = time.time() - self._trans_started
            self.lbl_transmeta.configure(text=f"正在翻译… {elapsed:.1f}s")
            self._schedule_trans_poll()

    def _render_translation(self, source, units, zh, elapsed, stats):
        """按预览格式渲染译文：保留标题/列表/加粗/表格等结构，并给每个单元绑定点击定位。"""
        self._trans_source = source
        self._trans_units = units
        self._trans_ranges = []
        self._trans_active_tag = None

        rendered, untranslated = self.renderer.parse_translated(source, units, zh)
        w = self.trans
        w.configure(state="normal", cursor="arrow")
        w.delete("1.0", "end")
        self._clear_trans_unit_tags()
        for key, cfg in self.renderer.tag_specs(self.FONT_MONO).items():
            w.tag_configure(key, **cfg)
        w.tag_configure("untrans", foreground=MUTED)
        w.tag_configure("active", background=SELECTION)

        # 记录每个译文单元在渲染结果中的字符区间（用于点击定位与高亮）
        ranges = {}
        offset = 0
        for key, text, uid in rendered:
            if not text:
                continue
            w.insert("end", text, key)
            if uid is not None:
                span = ranges.get(uid)
                if span is None:
                    ranges[uid] = [offset, offset + len(text)]
                else:
                    span[1] = offset + len(text)
            offset += len(text)

        for uid in sorted(ranges):
            start, end = ranges[uid]
            i1 = f"1.0 + {start} chars"
            i2 = f"1.0 + {end} chars"
            tag = f"unit_{uid + 1}"
            unit = units[uid]
            number = uid + 1
            w.tag_add(tag, i1, i2)
            if uid in untranslated:
                w.tag_add("untrans", i1, i2)
            w.tag_bind(tag, "<Button-1>",
                       lambda e, u=unit, t=tag, n=number: self._on_trans_click(u, t, n))
            w.tag_bind(tag, "<Enter>", lambda e: w.configure(cursor="hand2"))
            w.tag_bind(tag, "<Leave>", lambda e: w.configure(cursor="arrow"))
            self._trans_ranges.append((tag, unit, number))
        w.tag_raise("active")
        w.yview_moveto(0)

        meta = [f"{len(units)} 段"]
        if stats.get("glossary_only"):
            meta.append(f"术语直出 {stats['glossary_only']}")
        if stats.get("model_segments"):
            meta.append(f"模型 {stats['model_segments']}")
        if stats.get("cache_hits"):
            meta.append(f"缓存命中 {stats['cache_hits']}")
        if untranslated:
            meta.append(f"保留原文 {len(untranslated)}")
        meta.append(f"{elapsed:.2f}s")
        self.lbl_transmeta.configure(text=" · ".join(meta))
        self.btn_translate.configure(state="normal", text="重新翻译")
        self.status_config(text=f"中文对照已更新（{len(units)} 段，{elapsed:.2f}s），点击译文可定位源码")

    def _on_trans_click(self, unit, tag, number):
        if self.current < 0 or not self.doc or not self.doc.editable(self.current):
            return "break"
        source = self.src.get("1.0", "end-1c")
        span = None
        if self._trans_source and source == self._trans_source:
            span = (unit["start"], unit["end"])
        else:
            # 源码已改动：按相同段落文本重新定位
            for u in extract_units(source):
                if u["text"] == unit["text"]:
                    span = (u["start"], u["end"])
                    break
        if not span:
            self.status_config(text="源码已修改，未找到对应的英文段落，请点击「重新翻译」后再定位")
            return "break"
        start = max(0, min(span[0], len(source)))
        end = max(0, min(span[1], len(source)))
        if end <= start:
            return "break"
        i1 = f"1.0 + {start} chars"
        i2 = f"1.0 + {end} chars"
        self.src.tag_remove("sel", "1.0", "end")
        self.src.tag_add("sel", i1, i2)
        self.src.mark_set("insert", i2)
        self.src.see(i2)
        self.src.see(i1)
        self.src.focus_set()

        self.trans.tag_remove("active", "1.0", "end")
        ranges = self.trans.tag_ranges(tag)
        if ranges:
            self.trans.tag_add("active", ranges[0], ranges[-1])
            self.trans.see(ranges[0])
        self._trans_active_tag = tag
        self.status_config(text=f"已定位第 {number} 段（{unit['kind']}）：已选中源码 {end - start} 个字符")
        return "break"

    # ------------------------------------------------------------------
    # 检查相同描述 + 批量删除
    # ------------------------------------------------------------------
    def _selected_keys(self):
        if self.current < 0:
            return None, "请先选中一条商品"
        try:
            s_idx = self.src.index("sel.first")
            e_idx = self.src.index("sel.last")
        except tk.TclError:
            return None, "请先在中间的源码区选中一段文字"
        source = self.src.get("1.0", "end-1c")
        try:
            start = int(self.src.count("1.0", s_idx, "chars")[0])
            end = int(self.src.count("1.0", e_idx, "chars")[0])
        except Exception:
            return None, "无法定位选区，请重新选择"
        segs = segments_in_range(source, start, end)
        if not segs:
            return None, "选区不在完整段落内，请选择包含 <p>…</p> 等段落的文字"
        keys = []
        for _raw, plain, _s, _e in segs:
            if plain not in keys:
                keys.append(plain)
        return keys, None

    def _selected_plain_text(self):
        if self.current < 0:
            return None, "请先选中一条商品"
        try:
            selected = self.src.get("sel.first", "sel.last")
        except tk.TclError:
            return None, "请先在中间的源码区选中作为关键词的文字"
        text = plain_text(selected)
        if not text:
            return None, "选中的内容没有可用的文字"
        return text, None

    def check_duplicates(self):
        if self.dirty:
            self.save_current()
        if not self._require_batch("检查相同描述"):
            return
        targets = self._target_indices()
        if self.match_mode.get() == "关键词":
            keyword, err = self._selected_plain_text()
            if keyword is None:
                messagebox.showinfo("检查相同描述", err)
                return
            self.match_mode_value = "keyword"
            self.match_keyword = keyword
            self.match_keys = []
            hits = [i for i in targets if contains_keyword(self._desc(i), keyword)]
            self.match_hits = hits
            if not hits:
                messagebox.showinfo("检查相同描述", f"没有找到含关键词“{keyword[:80]}”的商品。")
                return
            self._show_match_dialog([], hits)
            return
        keys, err = self._selected_keys()
        if keys is None:
            messagebox.showinfo("检查相同描述", err)
            return
        self.match_mode_value = "sentence"
        self.match_keyword = ""
        self.match_keys = keys
        hits = [i for i in targets
                if all(contains_key(self._desc(i), k) for k in keys)]
        self.match_hits = hits
        if not hits:
            messagebox.showinfo(
                "检查相同描述",
                f"没有找到同时含这 {len(keys)} 段的商品。\n\n第一段：{keys[0][:80]}")
            return
        self._show_match_dialog(keys, hits)

    def _show_match_dialog(self, keys, hits):
        dlg = tk.Toplevel(self)
        dlg.title("检查相同描述")
        dlg.geometry("820x560")
        dlg.transient(self)
        dlg.grab_set()

        top = ttk.Frame(dlg, padding=(14, 12))
        top.pack(fill="x")
        if self.match_mode_value == "keyword":
            ttk.Label(top, text="匹配关键词（已自动去标签）",
                      style="Section.TLabel").pack(anchor="w")
            ttk.Label(top, text=f"关键词：{self.match_keyword[:200]}",
                      wraplength=780, justify="left",
                      style="Muted.TLabel").pack(anchor="w", pady=(2, 8))
            ttk.Label(top, text=f"命中 {len(hits)} 条商品（描述中存在含该关键词的段，忽略大小写），"
                               f"勾选后批量删除这些段").pack(anchor="w")
        else:
            ttk.Label(top, text=f"匹配段落（已自动去标签，共 {len(keys)} 段）",
                      style="Section.TLabel").pack(anchor="w")
            preview = "\n".join(f"{i + 1}. {k[:90] + ('…' if len(k) > 90 else '')}"
                                for i, k in enumerate(keys))
            ttk.Label(top, text=preview, wraplength=780, justify="left",
                      style="Muted.TLabel").pack(anchor="w", pady=(2, 8))
            ttk.Label(top, text=f"命中 {len(hits)} 条商品（均含全部 {len(keys)} 段），勾选后批量删除这些段").pack(anchor="w")

        body = ttk.Frame(dlg, padding=(14, 0))
        body.pack(fill="both", expand=True)
        canvas = tk.Canvas(body, bg="#1a1b1d", highlightthickness=0)
        vsb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.match_vars = {}
        for i in hits:
            var = tk.BooleanVar(value=True)
            self.match_vars[i] = var
            r = ttk.Frame(inner, padding=(4, 6))
            r.pack(fill="x")
            tag = "（当前）" if i == self.current else ""
            ttk.Checkbutton(r, variable=var).pack(side="left")
            info = ttk.Frame(r)
            info.pack(side="left", fill="x", expand=True, padx=(8, 0))
            ttk.Label(info, text=f"{self._title(i)}  {self._display_ident(i)}{tag}",
                      style="Section.TLabel").pack(anchor="w")

        btns = ttk.Frame(dlg, padding=(14, 12))
        btns.pack(fill="x", side="bottom")

        def set_all(value):
            for var in self.match_vars.values():
                var.set(value)

        ttk.Button(btns, text="全选", command=lambda: set_all(True)).pack(side="left")
        ttk.Button(btns, text="全不选", command=lambda: set_all(False)).pack(side="left", padx=6)
        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="right")
        ttk.Button(btns, text="批量删除选中", style="Danger.TButton",
                   command=lambda: self._apply_batch_delete(dlg)).pack(side="right", padx=6)

    def _apply_batch_delete(self, dlg):
        keys = list(self.match_keys)
        keyword_mode = self.match_mode_value == "keyword"
        keyword = self.match_keyword
        targets = [i for i, var in self.match_vars.items()
                   if var.get() and self._is_target_row(i)]
        if not targets:
            messagebox.showinfo("批量删除", "没有勾选任何商品。", parent=dlg)
            return
        removed_rows = removed_segs = 0
        for i in targets:
            raw = self._desc(i)
            if keyword_mode:
                new, n_total = remove_segments_containing(raw, keyword)
            else:
                new, n_total = raw, 0
                for key in keys:
                    new, n = remove_segments(new, key)
                    n_total += n
            if n_total:
                self._set_desc(i, normalize_html(new))
                self.changed.add(i)
                removed_rows += 1
                removed_segs += n_total
        dlg.destroy()
        if self.current in targets:
            self._show_editor_content(self._desc(self.current))
        self.match_keys = []
        self.match_hits = []
        self.match_vars = {}
        self.match_keyword = ""
        self.match_mode_value = "sentence"
        self.render_list()
        self._update_state()
        self.status_config(text=f"已从 {removed_rows} 个商品删除 {removed_segs} 处描述（导出后写入文件）")

    # ------------------------------------------------------------------
    # 批量新增
    # ------------------------------------------------------------------
    def batch_insert(self):
        if self.dirty:
            self.save_current()
        if not self._require_batch("批量新增"):
            return
        dlg = tk.Toplevel(self)
        dlg.title("批量新增描述")
        dlg.geometry("640x420")
        dlg.transient(self)
        dlg.grab_set()

        ttk.Label(dlg, text="要新增的内容（HTML 或纯文本，纯文本会自动包成 <p>）",
                  style="Section.TLabel").pack(anchor="w", padx=14, pady=(12, 4))
        box = tk.Text(dlg, wrap="word", height=10, bg=INPUT, fg=TEXT,
                      insertbackground=FOCUS, selectbackground=SELECTION,
                      selectforeground=SELECTION_FG, font=(self.FONT_MONO, 11),
                      relief="flat", padx=10, pady=8)
        box.pack(fill="both", expand=True, padx=14)
        ttk.Label(dlg, text=self.doc.insert_scope_hint(),
                  style="Muted.TLabel", wraplength=600).pack(anchor="w", padx=14, pady=(6, 4))
        btns = ttk.Frame(dlg, padding=(14, 12))
        btns.pack(fill="x")
        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="right")
        ttk.Button(btns, text="确定新增", style="Primary.TButton",
                   command=lambda: self._apply_batch_insert(dlg, box.get("1.0", "end-1c"))).pack(side="right", padx=6)

    def _apply_batch_insert(self, dlg, text):
        block = normalize_block(text)
        if not block:
            messagebox.showinfo("批量新增", "请输入要新增的内容。", parent=dlg)
            return
        added = skipped = 0
        touched = set()
        target_indices = self._target_indices()
        for i in target_indices:
            new, ok = append_content(self._desc(i), block)
            if ok:
                self._set_desc(i, new)
                self.changed.add(i)
                touched.add(i)
                added += 1
            else:
                skipped += 1
        skipped_by_type = self.doc.row_count - len(target_indices)
        dlg.destroy()
        if self.current in touched:
            self._show_editor_content(self._desc(self.current))
        self.render_list()
        self._update_state()
        if added:
            if self.doc.kind == "csv":
                msg = (f"已为 {added} 个 variable/simple 商品新增内容"
                       f"（已含跳过 {skipped} 个，按类型跳过 {skipped_by_type} 个，导出后写入文件）")
            else:
                msg = f"已为 {added} 个商品新增内容（跳过已含 {skipped} 个，导出后写入文件）"
            self.status_config(text=msg)
        else:
            messagebox.showinfo("批量新增", f"没有商品需要新增：{skipped} 个均已含该内容。")

    # ------------------------------------------------------------------
    # 一键添加属性
    # ------------------------------------------------------------------
    def add_product_attributes(self):
        if self.dirty:
            self.save_current()
        if not self._require_batch("一键添加属性"):
            return
        ok, msg = self.doc.attribute_check()
        if not ok:
            messagebox.showinfo("一键添加属性", msg)
            return
        added = 0
        touched = set()
        for i in self._target_indices():
            block = build_attribute_block(self._title(i), self.doc.attribute_pairs(i))
            if not block:
                continue
            self._set_desc(i, prepend_block(self._desc(i), block))
            self.changed.add(i)
            touched.add(i)
            added += 1
        if self.current in touched:
            self._show_editor_content(self._desc(self.current))
        self.render_list()
        self._update_state()
        if added:
            scope = "variable/simple 商品" if self.doc.kind == "csv" else "商品"
            self.status_config(text=f"已为 {added} 个{scope}在描述开头加入属性列表（导出后写入文件）")
        else:
            messagebox.showinfo("一键添加属性", "没有可添加属性的商品。")

    # ------------------------------------------------------------------
    # 打开 / 导出
    # ------------------------------------------------------------------
    def _on_desc_column_changed(self, _event=None):
        if not self.doc or self.doc.kind != "csv":
            return
        if self.dirty and not messagebox.askyesno("未保存", "当前行有未保存的修改，切换描述列会丢失，确定继续吗？"):
            self.desc_column_var.set(self.doc.desc_column)
            return
        label = self.desc_column_var.get()
        if not self.doc.set_desc_column(label):
            return
        self.current = -1
        self.dirty = False
        self.changed = set()
        self._reset_translation_panel()
        self.render_list()
        self._show_editor_content("")
        self.src.configure(state="disabled")
        self._update_stat()
        if self.visible:
            self.load_row(self.visible[0])

    def _update_stat(self):
        if not self.doc:
            self.lbl_stat.configure(text="")
            return
        self.lbl_stat.configure(text=self.doc.stat_text())

    def _set_document(self, doc):
        self.doc = doc
        self.current = -1
        self.dirty = False
        self.changed = set()
        self.query = ""
        self.var_search.set("")
        self.filter_mode = "desc"
        self._update_filter_buttons()
        self.match_keys = []
        self.match_hits = []
        self.match_vars = {}
        self.match_keyword = ""
        self.match_mode_value = "sentence"
        self._reset_translation_panel()

        self.cmb_desc_col["values"] = doc.desc_columns
        if doc.kind == "csv":
            self.cmb_desc_col.configure(state="readonly")
            self.desc_column_var.set(doc.desc_column)
        else:
            self.cmb_desc_col.configure(state="disabled")
            self.desc_column_var.set(doc.desc_column)
        self.btn_export.configure(text=f"导出 {doc.kind_label}", state="normal")
        self.lbl_file.configure(text=f"{Path(doc.path).name} · {doc.kind_label}")
        self._update_stat()
        self.src.configure(state="disabled")
        self.src.delete("1.0", "end")
        self.render_preview("")
        self.render_list()
        self._update_state()
        self.status_config(text="已载入，选择一行开始编辑")
        for title, msg, level in doc.open_warnings():
            if level == "error":
                messagebox.showerror(title, msg)
            else:
                messagebox.showwarning(title, msg)
        if self.visible:
            self.load_row(self.visible[0])

    def open_file(self):
        if self.dirty and not messagebox.askyesno("未保存", "当前有未保存的修改，打开新文件会丢失，确定继续吗？"):
            return
        path = filedialog.askopenfilename(
            title="选择商品文件（JSON / CSV）",
            filetypes=[
                ("商品描述文件（JSON / CSV）", "*.json *.csv"),
                ("JSON 文件", "*.json"),
                ("CSV 文件", "*.csv"),
                ("所有文件", "*.*"),
            ],
        )
        if not path:
            return
        try:
            doc = load_document(path)
        except DocumentError as e:
            messagebox.showerror("读取失败", str(e))
            return
        self._set_document(doc)

    def export_file(self):
        if not self.doc or not self.doc.has_desc_column or not self.doc.row_count:
            return
        if self.dirty:
            self.save_current()
        doc = self.doc
        path = filedialog.asksaveasfilename(
            title=f"导出 {doc.kind_label}",
            defaultextension=doc.export_extension,
            filetypes=[(doc.export_filetype_label, f"*{doc.export_extension}"), ("所有文件", "*.*")],
            initialfile=doc.export_name(),
        )
        if not path:
            return
        try:
            doc.normalize_for_export()
            doc.save_export(path)
        except Exception as e:
            messagebox.showerror("导出失败", str(e))
            return
        self.status_config(text=f"已导出：{path}")
        messagebox.showinfo("导出完成", f"文件已写入：\n{path}\n\n原文件未被修改。")

    def _on_close(self):
        if self.dirty and not messagebox.askyesno("未保存", "有未保存的修改，确定退出吗？"):
            return
        if self._trans_cancel is not None:
            self._trans_cancel.set()
        if self._trans_poll_id is not None:
            try:
                self.after_cancel(self._trans_poll_id)
            except tk.TclError:
                pass
            self._trans_poll_id = None
        self.destroy()


def main():
    app = DescriptionEditor()
    app.mainloop()


if __name__ == "__main__":
    main()
