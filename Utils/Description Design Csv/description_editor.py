# -*- coding: utf-8 -*-
"""CSV 商品描述编辑器（tkinter 桌面版，独立实现）。

读取 WooCommerce / 商品 CSV，对指定描述列（默认 Description）做：
查看渲染、编辑源码、批量处理、规整写回 CSV。

- 左侧：商品列表（搜索 / 过滤），中间：HTML 源码编辑，右侧：HTML 近似渲染预览。
- 源码读出时格式化为多行缩进，保存/导出时统一压回紧凑单行。
- 导出由 Python 直接写 CSV，保持表头、行序、列数、BOM 与换行风格，只改描述列。
- 精确渲染用「浏览器预览」生成临时 HTML 文档并用系统浏览器打开。
"""

import os
import sys
import tempfile
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from csv_store import (
    CsvTable, DESC_COLUMN_CANDIDATES, ID_COLUMN_CANDIDATES,
    NAME_COLUMN_CANDIDATES, TYPE_COLUMN_CANDIDATES, read_csv, safe_filename, write_csv,
)
from theme import (
    BG, SURFACE, INPUT, TEXT, MUTED, FOCUS, SELECTION, SELECTION_FG,
    apply_workbench_controls, choose_font, MONO_FONTS,
)
from html_renderer import HtmlRenderer, build_browser_html
from html_format import format_html, normalize_html
from batch_delete import (
    is_target_type, plain_text, segments_in_range, contains_key, remove_segments,
    contains_keyword, remove_segments_containing,
)
from batch_insert import normalize_block, append_content
from product_attributes import attribute_columns, build_attribute_block, prepend_block


class CsvDescriptionEditor(tk.Tk):
    def __init__(self):
        super().__init__()
        # 字体探测需要已创建的 root，故延迟到此处。
        self.FONT_UI = choose_font(self)
        self.FONT_MONO = choose_font(self, MONO_FONTS)
        self.title("商品描述编辑器（CSV）")
        self.geometry("1500x900")
        self.minsize(1080, 640)
        self.configure(bg=BG)
        apply_workbench_controls(self)
        self._style_treeview()
        self._apply_window_icon()

        # ---- 状态 ----
        self.table = None           # CsvTable
        self.desc_idx = -1          # 描述列索引
        self.name_idx = -1          # 名称列索引
        self.id_idx = -1            # ID 列索引
        self.type_idx = -1          # 商品类型列索引（Type）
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

        self._build_ui()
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
                     foreground=TEXT, bordercolor=MUTED, rowheight=30, font=(self.FONT_UI, 10))
        st.configure("Treeview.Heading", background="#2d2e31", foreground=TEXT,
                     bordercolor=MUTED, font=(self.FONT_UI, 10, "bold"))
        st.map("Treeview", background=[("selected", SELECTION)],
               foreground=[("selected", SELECTION_FG)])

    def _build_ui(self):
        bar = ttk.Frame(self, padding=(12, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="打开 CSV", command=self.open_file).pack(side="left")
        ttk.Button(bar, text="保存修改", style="Primary.TButton", command=self.save_current).pack(side="left", padx=6)
        ttk.Button(bar, text="导出 CSV", command=self.export_csv).pack(side="left")
        ttk.Label(bar, text="描述列", style="Muted.TLabel").pack(side="left", padx=(12, 2))
        self.cmb_desc_col = ttk.Combobox(bar, textvariable=self.desc_column_var,
                                         state="readonly", width=18)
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

        # 右：渲染预览
        right = ttk.Frame(main, width=560)
        rh = ttk.Frame(right, padding=(0, 0, 0, 6))
        rh.pack(fill="x")
        ttk.Label(rh, text="渲染预览（近似）", style="Section.TLabel").pack(side="left")
        ttk.Label(rh, text="精确效果请用浏览器预览", style="Muted.TLabel").pack(side="right")
        pv_frame = ttk.Frame(right)
        pv_frame.pack(fill="both", expand=True)
        self.preview = tk.Text(pv_frame, wrap="word", bg="#ffffff", fg="#222222",
                               relief="flat", padx=14, pady=12, font=(self.FONT_UI, 10))
        self.preview.configure(state="disabled")
        pvsb = ttk.Scrollbar(pv_frame, orient="vertical", command=self.preview.yview)
        self.preview.configure(yscrollcommand=pvsb.set)
        self.preview.pack(side="left", fill="both", expand=True)
        pvsb.pack(side="right", fill="y")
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
    # CSV 单元格访问
    # ------------------------------------------------------------------
    def _desc(self, row):
        return self.table.cell(row, self.desc_idx) if self.table and self.desc_idx >= 0 else ""

    def _set_desc(self, row, value):
        self.table.set_cell(row, self.desc_idx, value)

    def _title(self, row):
        return self.table.cell(row, self.name_idx) if self.name_idx >= 0 else ""

    def _ident(self, row, i):
        val = self.table.cell(row, self.id_idx) if self.id_idx >= 0 else ""
        if val.strip():
            return val.strip()[:16]
        return f"#{i + 1}"

    def _row_type(self, row):
        return self.table.cell(row, self.type_idx).strip() if self.table and self.type_idx >= 0 else ""

    def _is_target_row(self, row):
        """绝对规则：只有 variable / simple 类型才有 Description。"""
        return self.type_idx >= 0 and is_target_type(self._row_type(row))

    def _target_indices(self):
        return [i for i, row in enumerate(self.table.rows) if self._is_target_row(row)]

    def _require_type_column(self, action):
        if self.type_idx < 0:
            messagebox.showinfo(
                action,
                "CSV 中未找到 Type 列，无法确定 variable / simple 行；\n"
                "为避免给 variation 行误加 Description，此操作已取消。")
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
        out = []
        q = self.query.strip().lower()
        for i, row in enumerate(self.table.rows):
            if self.filter_mode == "desc":
                if self.type_idx >= 0 and not self._is_target_row(row):
                    continue
                if not self._desc(row).strip():
                    continue
            if self.filter_mode == "changed" and i not in self.changed:
                continue
            if q:
                haystack = " ".join((self._title(row), self._ident(row, i), self._desc(row))).lower()
                if q not in haystack:
                    continue
            out.append(i)
        return out

    def render_list(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.visible = self.visible_rows()
        self.lbl_listmeta.configure(text=f"{len(self.visible)} 条")
        for i in self.visible:
            row = self.table.rows[i]
            flag = "●" if i in self.changed else ""
            self.tree.insert("", "end", iid=str(i),
                             values=(self._ident(row, i), self._title(row), len(self._desc(row)), flag))
        if self.current >= 0:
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

    def _show_non_target_row(self, row, i):
        """非 variable / simple 行没有 Description，源码区只读并给出说明。"""
        self._loading = True
        self.src.configure(state="normal")
        self.src.delete("1.0", "end")
        self.src.insert(
            "1.0",
            f"该行 Type 为「{self._row_type(row) or '未知'}」，不是 variable / simple，\n"
            "按规则不含 Description，禁止新增或编辑描述。",
        )
        self.src.configure(state="disabled")
        self.src.edit_modified(False)
        self._loading = False
        self.dirty = False
        self.lbl_srcmeta.configure(text="不可编辑")
        self.lbl_current.configure(text=f"当前: {self._title(row) or self._ident(row, i)}")
        self.render_preview("")
        self._update_state()

    def load_row(self, i):
        if i == self.current:
            return
        if self.dirty and not messagebox.askyesno("未保存", "当前行有未保存的修改，确定切换吗？"):
            self.tree.selection_set(str(self.current))
            return
        if self.dirty:
            self.save_current()
        self.current = i
        row = self.table.rows[i]
        if self.type_idx >= 0 and not self._is_target_row(row):
            self._show_non_target_row(row, i)
            return
        self._show_editor_content(self._desc(row), self._title(row) or self._ident(row, i))

    def _on_source_modified(self, _event=None):
        if self._loading or not self.src.edit_modified():
            return
        self.src.edit_modified(False)
        if self.current < 0:
            return
        if self.type_idx >= 0 and not self._is_target_row(self.table.rows[self.current]):
            return
        self.dirty = True
        text = self.src.get("1.0", "end-1c")
        self.lbl_srcmeta.configure(text=f"显示 {len(text)} 字符 · 写回 {len(normalize_html(text))} 字符")
        self._update_state()
        if self._preview_job:
            self.after_cancel(self._preview_job)
        self._preview_job = self.after(280, lambda: self.render_preview(text))

    def save_current(self):
        if self.current < 0 or not self.dirty:
            return
        if self.type_idx >= 0 and not self._is_target_row(self.table.rows[self.current]):
            self.dirty = False
            self._update_state()
            return
        compact = normalize_html(self.src.get("1.0", "end-1c"))
        self._set_desc(self.table.rows[self.current], compact)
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
        fd, path = tempfile.mkstemp(prefix="csv_desc_preview_", suffix=".html")
        os.close(fd)
        Path(path).write_text(doc, encoding="utf-8")
        webbrowser.open(Path(path).as_uri())
        self.status_config(text=f"已在浏览器打开预览：{path}")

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
        if not self._require_type_column("检查相同描述"):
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
            hits = [i for i in targets
                    if contains_keyword(self._desc(self.table.rows[i]), keyword)]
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
                if all(contains_key(self._desc(self.table.rows[i]), k) for k in keys)]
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
            row = self.table.rows[i]
            var = tk.BooleanVar(value=True)
            self.match_vars[i] = var
            r = ttk.Frame(inner, padding=(4, 6))
            r.pack(fill="x")
            tag = "（当前）" if i == self.current else ""
            ttk.Checkbutton(r, variable=var).pack(side="left")
            info = ttk.Frame(r)
            info.pack(side="left", fill="x", expand=True, padx=(8, 0))
            ttk.Label(info, text=f"{self._title(row)}  {self._ident(row, i)}{tag}",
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
                   if var.get() and self._is_target_row(self.table.rows[i])]
        if not targets:
            messagebox.showinfo("批量删除", "没有勾选任何商品。", parent=dlg)
            return
        removed_rows = removed_segs = 0
        for i in targets:
            raw = self._desc(self.table.rows[i])
            if keyword_mode:
                new, n_total = remove_segments_containing(raw, keyword)
            else:
                new, n_total = raw, 0
                for key in keys:
                    new, n = remove_segments(new, key)
                    n_total += n
            if n_total:
                self._set_desc(self.table.rows[i], normalize_html(new))
                self.changed.add(i)
                removed_rows += 1
                removed_segs += n_total
        dlg.destroy()
        if self.current in targets:
            self._show_editor_content(self._desc(self.table.rows[self.current]))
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
        if not self.table or not self.table.rows:
            messagebox.showinfo("批量新增", "请先打开一个商品 CSV。")
            return
        if not self._require_type_column("批量新增"):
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
        ttk.Label(dlg, text="仅追加到 Type 为 variable / simple 的商品描述末尾（已含该内容的自动跳过；variation 等不添加）",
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
            row = self.table.rows[i]
            new, ok = append_content(self._desc(row), block)
            if ok:
                self._set_desc(row, new)
                self.changed.add(i)
                touched.add(i)
                added += 1
            else:
                skipped += 1
        skipped_by_type = len(self.table.rows) - len(target_indices)
        dlg.destroy()
        if self.current in touched:
            self._show_editor_content(self._desc(self.table.rows[self.current]))
        self.render_list()
        self._update_state()
        if added:
            self.status_config(
                text=f"已为 {added} 个 variable/simple 商品新增内容"
                     f"（已含跳过 {skipped} 个，按类型跳过 {skipped_by_type} 个，导出后写入文件）")
        else:
            messagebox.showinfo("批量新增", f"没有商品需要新增：{skipped} 个均已含该内容。")

    # ------------------------------------------------------------------
    # 一键添加属性（来自 CSV 的 Name / Attribute N 列）
    # ------------------------------------------------------------------
    def add_product_attributes(self):
        if self.dirty:
            self.save_current()
        if not self.table or not self.table.rows:
            messagebox.showinfo("一键添加属性", "请先打开一个商品 CSV。")
            return
        if not self._require_type_column("一键添加属性"):
            return
        attr_cols = attribute_columns(self.table.header)
        if not attr_cols:
            messagebox.showinfo("一键添加属性",
                                "未找到 Attribute N name / Attribute N value(s) 列；"
                                "该按钮需要 WooCommerce 属性列。")
            return
        added = 0
        touched = set()
        for i in self._target_indices():
            row = self.table.rows[i]
            pairs = [(self.table.cell(row, ni), self.table.cell(row, vi)) for ni, vi in attr_cols]
            name = self._title(row) if self.name_idx >= 0 else ""
            block = build_attribute_block(name, pairs)
            if not block:
                continue
            self._set_desc(row, prepend_block(self._desc(row), block))
            self.changed.add(i)
            touched.add(i)
            added += 1
        if self.current in touched:
            self._show_editor_content(self._desc(self.table.rows[self.current]))
        self.render_list()
        self._update_state()
        if added:
            self.status_config(text=f"已为 {added} 个 variable/simple 商品在描述开头加入属性列表（导出后写入文件）")
        else:
            messagebox.showinfo("一键添加属性", "没有可添加属性的商品。")

    # ------------------------------------------------------------------
    # 打开 / 导出
    # ------------------------------------------------------------------
    def _on_desc_column_changed(self, _event=None):
        if not self.table:
            return
        if self.dirty and not messagebox.askyesno("未保存", "当前行有未保存的修改，切换描述列会丢失，确定继续吗？"):
            self.desc_column_var.set(self.table.header[self.desc_idx])
            return
        label = self.desc_column_var.get()
        if label not in self.table.header:
            return
        self.desc_idx = self.table.header.index(label)
        self.current = -1
        self.dirty = False
        self.changed = set()
        self.render_list()
        self._show_editor_content("")
        self.src.configure(state="disabled")
        self._update_stat()
        if self.visible:
            self.load_row(self.visible[0])

    def _update_stat(self):
        if not self.table:
            return
        with_desc = sum(1 for row in self.table.rows if self._desc(row).strip())
        target = len(self._target_indices()) if self.type_idx >= 0 else "—"
        self.lbl_stat.configure(
            text=f"共 {len(self.table.rows)} 行 · {self.table.width} 列 · "
                 f"有描述 {with_desc} 行 · variable/simple {target} 行")

    def open_file(self):
        if self.dirty and not messagebox.askyesno("未保存", "当前有未保存的修改，打开新文件会丢失，确定继续吗？"):
            return
        path = filedialog.askopenfilename(
            title="选择商品 CSV",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            table = read_csv(path)
        except Exception as e:
            messagebox.showerror("读取失败", str(e))
            return
        self.table = table
        self.desc_idx = table.find_column(DESC_COLUMN_CANDIDATES)
        self.name_idx = table.find_column(NAME_COLUMN_CANDIDATES)
        self.id_idx = table.find_column(ID_COLUMN_CANDIDATES)
        self.type_idx = table.find_column(TYPE_COLUMN_CANDIDATES)
        if self.desc_idx < 0:
            messagebox.showerror(
                "缺少描述列",
                "未自动找到 Description 列，请在顶部「描述列」下拉框手动选择。")
        if self.type_idx < 0:
            messagebox.showwarning(
                "缺少 Type 列",
                "未找到 Type 列，无法确定 variable / simple 行；\n"
                "批量新增、一键添加属性、检查相同描述将被禁用，以避免给 variation 行误加描述。")
        self.cmb_desc_col["values"] = table.header
        if self.desc_idx >= 0:
            self.desc_column_var.set(table.header[self.desc_idx])
        else:
            self.desc_column_var.set("")
        self.current = -1
        self.dirty = False
        self.changed = set()
        self.query = ""
        self.var_search.set("")
        self.filter_mode = "desc"
        self._update_filter_buttons()
        self.lbl_file.configure(text=Path(path).name)
        self._update_stat()
        self.src.configure(state="disabled")
        self.src.delete("1.0", "end")
        self.render_preview("")
        self.render_list()
        self._update_state()
        self.status_config(text="已载入，选择一行开始编辑")
        if self.visible:
            self.load_row(self.visible[0])

    def export_csv(self):
        if not self.table or self.desc_idx < 0:
            return
        if self.dirty:
            self.save_current()
        default_name = safe_filename(self.table.edited_filename())
        path = filedialog.asksaveasfilename(
            title="导出 CSV", defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv")],
            initialfile=default_name,
        )
        if not path:
            return
        try:
            # 导出前只规整 variable / simple 行的描述为紧凑单行 HTML；
            # 其余列、行序、列数以及非目标行的描述完全不动。
            for i in self._target_indices():
                row = self.table.rows[i]
                raw = self._desc(row)
                if raw.strip():
                    self._set_desc(row, normalize_html(raw))
            write_csv(path, self.table)
        except Exception as e:
            messagebox.showerror("导出失败", str(e))
            return
        self.status_config(text=f"已导出：{path}")
        messagebox.showinfo("导出完成", f"文件已写入：\n{path}\n\n原文件未被修改。")

    def _on_close(self):
        if self.dirty and not messagebox.askyesno("未保存", "有未保存的修改，确定退出吗？"):
            return
        self.destroy()


def main():
    app = CsvDescriptionEditor()
    app.mainloop()


if __name__ == "__main__":
    main()
