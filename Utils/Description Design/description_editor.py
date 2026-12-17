# -*- coding: utf-8 -*-
"""商品描述编辑器（tkinter 桌面版）。

对 WooCommerce 商品 CSV 的 Description 列做：查看渲染、编辑源码、写回导出。
- 左侧：商品列表（搜索 / 过滤），中间：HTML 源码编辑，右侧：HTML 近似渲染预览。
- 导出由 Python 直接写文件（utf-8-sig + 26 列 + 原行序），彻底避开浏览器下载限制。
- 需要查看与浏览器完全一致的真实效果时，点“浏览器预览”生成临时 HTML 并用系统浏览器打开。

渲染说明：tkinter 无 HTML 引擎，右侧用内置轻量渲染器把常见标签
(p/h1-h5/strong/em/ul/li/br/hr/font/span/div/section/spz-accordion) 映射为
Text 的字体与缩进，做到“近似所见即所得”；精确效果以浏览器预览为准。
"""

import csv
import os
import re
import sys
import tempfile
import webbrowser
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from workbench_ui import (
    BG, SIDE, SURFACE, INPUT, SOFT, RAISED, HOVER, LINE, TEXT, MUTED,
    PRIMARY, PRIMARY_HOVER, ON_PRIMARY, FOCUS, SELECTION, SELECTION_FG,
    DISABLED_FG, DANGER, apply_workbench_controls, choose_font, MONO_FONTS,
)

from html_renderer import HtmlRenderer, build_browser_html
from html_format import format_html, minify_html

# 提高 csv 单字段上限，描述最长约 1.3 万字符，默认 131072 足够，这里显式放大以防万一。
csv.field_size_limit(10 * 1024 * 1024)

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

        # ---- 状态 ----
        self.header = []
        self.rows = []
        self.desc_idx = -1
        self.sku_idx = -1
        self.name_idx = -1
        self.file_path = ""
        self.current = -1
        self.dirty = False
        self.changed = set()
        self.filter_mode = "desc"
        self.query = ""
        self.visible = []
        self._preview_job = None
        self._loading = False
        self.renderer = HtmlRenderer()

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind_all("<Control-s>", lambda e: self.save_current())
        self.bind_all("<Alt-Up>", lambda e: self.move(-1))
        self.bind_all("<Alt-Down>", lambda e: self.move(1))

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _style_treeview(self):
        st = ttk.Style(self)
        st.configure("Treeview", background=SURFACE, fieldbackground=INPUT,
                     foreground=TEXT, bordercolor=LINE, rowheight=30, font=(self.FONT_UI, 10))
        st.configure("Treeview.Heading", background=RAISED, foreground=TEXT,
                     bordercolor=LINE, font=(self.FONT_UI, 10, "bold"))
        st.map("Treeview", background=[("selected", SELECTION)],
               foreground=[("selected", SELECTION_FG)])

    def _build_ui(self):
        # 顶部工具栏
        bar = ttk.Frame(self, padding=(12, 10))
        bar.pack(fill="x")
        ttk.Button(bar, text="打开 CSV", command=self.open_file).pack(side="left")
        ttk.Button(bar, text="保存修改", style="Primary.TButton", command=self.save_current).pack(side="left", padx=6)
        ttk.Button(bar, text="导出 CSV", command=self.export_csv).pack(side="left")
        ttk.Button(bar, text="浏览器预览", command=self.browser_preview).pack(side="left", padx=6)
        self.lbl_file = ttk.Label(bar, text="未打开文件", style="Muted.TLabel")
        self.lbl_file.pack(side="left", padx=(14, 0))
        self.lbl_stat = ttk.Label(bar, text="")
        self.lbl_stat.pack(side="right")

        # 主体三栏
        main = ttk.PanedWindow(self, orient="horizontal")
        main.pack(fill="both", expand=True, padx=12, pady=(0, 6))

        # 左：列表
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
        cols = ("sku", "name", "len", "flag")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        for key, text, width in [("sku", "SKU", 118), ("name", "名称", 120), ("len", "字数", 46), ("flag", "", 26)]:
            self.tree.heading(key, text=text)
            self.tree.column(key, width=width, anchor="w" if key in ("sku", "name") else "center",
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
    # 过滤 / 列表
    # ------------------------------------------------------------------
    def _update_filter_buttons(self):
        # 用 relief 模拟选中态（clam 主题下 Button 无 selected 状态）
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
        for i, r in enumerate(self.rows):
            if self.filter_mode == "desc" and not str(r[self.desc_idx] or "").strip():
                continue
            if self.filter_mode == "changed" and i not in self.changed:
                continue
            if q:
                sku = str(r[self.sku_idx] or "").lower()
                name = str(r[self.name_idx] or "").lower()
                if q not in sku and q not in name:
                    continue
            out.append(i)
        return out

    def render_list(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.visible = self.visible_rows()
        self.lbl_listmeta.configure(text=f"{len(self.visible)} 条")
        for i in self.visible:
            r = self.rows[i]
            sku = str(r[self.sku_idx] or "(无 SKU)")
            name = str(r[self.name_idx] or "")
            length = len(str(r[self.desc_idx] or ""))
            flag = "●" if i in self.changed else ""
            self.tree.insert("", "end", iid=str(i), values=(sku, name, length, flag))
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
    def load_row(self, i):
        if i == self.current:
            return
        if self.dirty and not messagebox.askyesno("未保存", "当前行有未保存的修改，确定切换吗？"):
            self.tree.selection_set(str(self.current))
            return
        if self.dirty:
            self.save_current()
        self.current = i
        r = self.rows[i]
        raw = str(r[self.desc_idx] or "")
        # 读出时格式化为多行，便于阅读与编辑；写回时再压缩为单行。
        val = format_html(raw)
        self._loading = True
        self.src.configure(state="normal")
        self.src.delete("1.0", "end")
        self.src.insert("1.0", val)
        self.src.edit_modified(False)
        # 源码区保持可编辑：加载后用户即可直接修改（最初只读预览遗留的 disabled 会挡住输入）
        self._loading = False
        self.dirty = False
        self.lbl_srcmeta.configure(text=f"显示 {len(val)} 字符 · 写回 {len(raw)} 字符")
        self.lbl_current.configure(text=f"当前: {r[self.sku_idx] or '—'}")
        self.render_preview(val)
        self._update_state()

    def _on_source_modified(self, _event=None):
        if self._loading or not self.src.edit_modified():
            return
        self.src.edit_modified(False)
        if self.current < 0:
            return
        self.dirty = True
        text = self.src.get("1.0", "end-1c")
        self.lbl_srcmeta.configure(text=f"显示 {len(text)} 字符 · 写回 {len(minify_html(text))} 字符")
        self._update_state()
        if self._preview_job:
            self.after_cancel(self._preview_job)
        self._preview_job = self.after(280, lambda: self.render_preview(text))

    def save_current(self):
        if self.current < 0 or not self.dirty:
            return
        # 编辑区是格式化后的多行文本，写回时压缩为单行，保证 CSV 里仍是原始的一行。
        compact = minify_html(self.src.get("1.0", "end-1c"))
        self.rows[self.current][self.desc_idx] = compact
        self.changed.add(self.current)
        self.dirty = False
        self._update_state()
        self.render_list()
        self.status_config(text="已压缩为单行并保存到内存（导出后写入文件）")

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
    # 文件 IO
    # ------------------------------------------------------------------
    def open_file(self):
        if self.dirty and not messagebox.askyesno("未保存", "当前有未保存的修改，打开新文件会丢失，确定继续吗？"):
            return
        path = filedialog.askopenfilename(title="选择商品 CSV", filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8-sig", newline="") as f:
                grid = list(csv.reader(f))
        except Exception as e:
            messagebox.showerror("读取失败", str(e))
            return
        if not grid:
            messagebox.showerror("错误", "文件为空或无法解析")
            return
        header = grid[0]
        rows = grid[1:]
        desc = self._find_col(header, "description")
        if desc < 0:
            messagebox.showerror("错误", "未找到 Description 列。\n表头：" + " | ".join(header))
            return
        self.header = header
        self.rows = rows
        self.desc_idx = desc
        self.sku_idx = self._find_col(header, "sku")
        self.name_idx = self._find_col(header, "name")
        if self.sku_idx < 0:
            self.sku_idx = 0
        if self.name_idx < 0:
            self.name_idx = min(1, len(header) - 1)
        self.file_path = path
        self.current = -1
        self.dirty = False
        self.changed = set()
        self.query = ""
        self.var_search.set("")
        self.filter_mode = "desc"
        self._update_filter_buttons()

        self.lbl_file.configure(text=Path(path).name)
        with_desc = sum(1 for r in rows if str(r[desc] or "").strip())
        self.lbl_stat.configure(text=f"共 {len(rows)} 行 · 有描述 {with_desc} 条 · {len(header)} 列")
        self.src.configure(state="disabled")
        self.src.delete("1.0", "end")
        self.render_preview("")
        self.render_list()
        self._update_state()
        self.status_config(text="已载入，选择一条商品开始编辑")
        if self.visible:
            self.load_row(self.visible[0])

    @staticmethod
    def _find_col(header, wanted):
        for i, name in enumerate(header):
            if str(name).strip().lower() == wanted:
                return i
        return -1

    def export_csv(self):
        if not self.rows:
            return
        if self.dirty:
            self.save_current()
        base = Path(self.file_path).name
        base = re.sub(r"\.csv$", "", base, flags=re.I) if base else "description"
        d = datetime.now()
        stamp = f"{d:%Y%m%d_%H%M%S}"
        path = filedialog.asksaveasfilename(
            title="导出 CSV", defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv")],
            initialfile=f"{base}_edited_{stamp}.csv",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f, lineterminator="\r\n")
                w.writerow(self.header)
                w.writerows(self.rows)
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
    app = DescriptionEditor()
    app.mainloop()


if __name__ == "__main__":
    main()
