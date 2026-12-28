# -*- coding: utf-8 -*-
"""商品快速预览。

读取一份 WooCommerce 商品 CSV，自动关联同目录下的 `-images` 图片文件夹，
提供缩略图列表、大图预览、颜色/尺码价格矩阵与描述要点的快速浏览；
支持在界面中删除图片（细节图仅改主体行，颜色主图同时改主体行与对应变体行），
写回前校验外部改动并保留单份 `.bak` 备份；CSV 写回成功且不再被其他记录引用时，
同步删除对应的本地图片文件。
"""

import json
import os
import subprocess
import sys
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

TOOL_DIR = Path(__file__).resolve().parent
if str(TOOL_DIR) not in sys.path:
    sys.path.insert(0, str(TOOL_DIR))

from workbench_ui import (  # noqa: E402
    BG, FOCUS, HOVER, INPUT, LINE, MUTED, PRIMARY, SELECTION, SELECTION_FG,
    SOFT, SURFACE, TEXT, apply_workbench_controls,
)
from product_data import (  # noqa: E402
    CsvReadError, ImageDeleteError, apply_image_delete, backup_path_for,
    build_products, delete_local_image, find_images_dir, plan_image_delete, read_wp_csv,
)

SETTINGS_PATH = TOOL_DIR / "preview_settings.json"
DEFAULT_GEOMETRY = "1360x860"

C = {
    "bg": BG,
    "card": SURFACE,
    "input": INPUT,
    "soft": SOFT,
    "line": LINE,
    "text": TEXT,
    "sub": "#cdcfd1",
    "muted": MUTED,
    "primary": PRIMARY,
    "focus": FOCUS,
    "select": SELECTION,
    "select_fg": SELECTION_FG,
    "hover": HOVER,
    "good": "#9fc4ac",
}

FONT = {"darwin": "PingFang SC", "win32": "Microsoft YaHei UI"}.get(sys.platform, "Noto Sans CJK SC")
FONT_MONO_FAMILY = {"darwin": "Menlo", "win32": "Consolas"}.get(sys.platform, "DejaVu Sans Mono")

FONT_TITLE = (FONT, 20)
FONT_BODY = (FONT, 11)
FONT_SMALL = (FONT, 10)
FONT_CAPTION = (FONT, 10)
FONT_SECTION = (FONT, 12, "bold")
FONT_LABEL = (FONT, 10, "bold")
FONT_PRODUCT = (FONT, 12, "bold")
FONT_MONO = (FONT_MONO_FAMILY, 10)

# 三栏宽度比例：左（列表）20% / 中（预览）50% / 右（详情）30%
LEFT_RATIO = 20
CENTER_RATIO = 50
RIGHT_RATIO = 30
ROW_HEIGHT = 76
ROW_THUMB = 56
ROW_PADX = 14
ROW_TEXT_X = ROW_PADX + ROW_THUMB + 14
STRIP_THUMB = 64
STRIP_STEP = 74
STRIP_PAD = 6
STRIP_THUMB_TOP = 6
STRIP_LABEL_Y = 82
STRIP_GROUP_GAP = 26
STRIP_HEIGHT = 98


# ============================================================
# Helpers
# ============================================================

def fmt_number(value):
    return f"{value:.2f}"


def fmt_range(low, high):
    if low is None or high is None:
        return "无价格"
    if abs(low - high) < 0.004:
        return f"${low:.2f}"
    return f"${low:.2f}–${high:.2f}"


def ellipsize(text, font, max_px):
    text = str(text)
    if max_px <= 0:
        return ""
    if font.measure(text) <= max_px:
        return text
    ellipsis = "…"
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if font.measure(text[:mid] + ellipsis) <= max_px:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + ellipsis


def open_with_os(path):
    if os.name == "nt":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


# ============================================================
# Image loading
# ============================================================

class ImageStore:
    """按需读取本地图片并缓存缩略图/原图。"""

    MAX_ORIGINALS = 24

    def __init__(self, root):
        self.root = root
        self.dir = None
        self._thumbs = {}
        self._originals = OrderedDict()

    def set_dir(self, directory):
        self.dir = Path(directory) if directory else None
        self._thumbs.clear()
        self._originals.clear()

    def path_for(self, name):
        if not self.dir or not name:
            return None
        return self.dir / name

    def _open(self, name):
        path = self.path_for(name)
        if path is None or not path.is_file():
            return None
        try:
            image = Image.open(path)
            image = ImageOps.exif_transpose(image)
            if image.mode in ("RGBA", "LA", "P"):
                rgba = image.convert("RGBA")
                backdrop = Image.new("RGB", image.size, C["input"])
                backdrop.paste(rgba, mask=rgba.getchannel("A"))
                image = backdrop
            else:
                image = image.convert("RGB")
            return image
        except Exception:
            return None

    def _original(self, name):
        if name in self._originals:
            self._originals.move_to_end(name)
            return self._originals[name]
        image = self._open(name)
        if image is not None:
            self._originals[name] = image
            while len(self._originals) > self.MAX_ORIGINALS:
                self._originals.popitem(last=False)
        return image

    def thumb(self, name, size):
        key = (name, size)
        if key in self._thumbs:
            return self._thumbs[key]
        image = self._original(name)
        if image is None:
            photo = None
        else:
            small = image.copy()
            small.thumbnail((size, size), Image.Resampling.LANCZOS)
            box = Image.new("RGB", (size, size), C["input"])
            box.paste(small, ((size - small.width) // 2, (size - small.height) // 2))
            photo = ImageTk.PhotoImage(box, master=self.root)
        self._thumbs[key] = photo
        return photo

    def fit(self, name, max_width, max_height):
        image = self._original(name)
        if image is None or max_width < 4 or max_height < 4:
            return None
        scale = min(max_width / image.width, max_height / image.height, 1.0)
        width = max(1, int(image.width * scale))
        height = max(1, int(image.height * scale))
        resized = image.resize((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(resized, master=self.root)


# ============================================================
# App
# ============================================================

class PreviewApp:

    def __init__(self, root, csv_path=None):
        self.root = root
        self.root.title("商品预览")
        self.root.configure(bg=C["bg"])
        self.root.minsize(1120, 700)
        apply_workbench_controls(root)

        self.products = []
        self.filtered = []
        self.csv_path = None
        self._csv_stat = None
        self._backed_up_csvs = set()
        self.images_dir = None

        self.selected_idx = 0
        self.gallery = []
        self.gallery_idx = 0

        self._row_photos = {}
        self._row_image_items = {}
        self._list_layout = []
        self._row_names = []
        self._row_subs = []
        self._hover_idx = None
        self._list_width = 0
        self._vis_job = None
        self._preview_job = None
        self._relayout_job = None

        self._preview_photo = None
        self._strip_photos = []
        self._strip_rects = []
        self._strip_xs = []
        self._strip_bound = []
        self._strip_labels = []
        self._strip_content_w = 0
        self._chip_labels = {}
        self._chip_bound = {}
        self._title_raw = ""
        self._meta_raw = ""
        self._header_job = None

        self.font_name = tkfont.Font(root=root, font=FONT_BODY)
        self.font_sub = tkfont.Font(root=root, font=FONT_CAPTION)
        self.font_section = tkfont.Font(root=root, font=FONT_SECTION)
        self.font_label = tkfont.Font(root=root, font=FONT_LABEL)
        self.font_money = tkfont.Font(root=root, family=FONT, size=10, weight="bold")
        self.font_strike = tkfont.Font(root=root, family=FONT, size=10, overstrike=True)

        self.store = ImageStore(root)

        self._build_ui()
        self._bind_keys()

        settings = self._load_settings()
        self.root.geometry(settings.get("geometry") or DEFAULT_GEOMETRY)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        initial = csv_path or settings.get("last_csv")
        if initial and Path(initial).is_file():
            self.root.after(80, lambda: self.load_csv(initial, quiet=True))
        else:
            self._show_empty_state()

    # ========================================================
    # Settings
    # ========================================================

    def _load_settings(self):
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        data = {
            "geometry": self.root.geometry(),
            "last_csv": str(self.csv_path) if self.csv_path else "",
        }
        try:
            SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _on_close(self):
        self._save_settings()
        self.root.destroy()

    # ========================================================
    # UI construction
    # ========================================================

    def _button(self, parent, text, command, kind="secondary", padx=14, pady=5, font=FONT_SMALL):
        style = "Primary.TButton" if kind == "primary" else "TButton"
        if font:
            prefix = "Compact" if font == FONT_SMALL else "Emphasis"
            style = f"{prefix}.{style}"
            ttk.Style(self.root).configure(style, font=font)
        return ttk.Button(parent, text=text, command=command, style=style,
                          padding=(padx, pady), width=0, cursor="hand2", takefocus=True)

    def _build_ui(self):
        shell = tk.Frame(self.root, bg=C["bg"])
        shell.pack(fill=tk.BOTH, expand=True)
        shell.columnconfigure(0, weight=1)
        shell.rowconfigure(2, weight=1)

        # Header
        header = tk.Frame(shell, bg=C["card"])
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        tk.Label(header, text="商品预览", bg=C["card"], fg=C["text"],
                 font=FONT_TITLE).grid(row=0, column=0, sticky="w", padx=24, pady=(16, 0))
        self.subtitle = tk.Label(header, text="打开一份 WooCommerce 商品 CSV 开始预览",
                                 bg=C["card"], fg=C["muted"], font=FONT_SMALL, anchor="w")
        self.subtitle.grid(row=1, column=0, sticky="w", padx=24, pady=(2, 16))
        actions = tk.Frame(header, bg=C["card"])
        actions.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 24))
        self._button(actions, "图片目录", self.choose_images_dir).pack(side=tk.LEFT, padx=(0, 8))
        self._button(actions, "打开 CSV", self.choose_csv, kind="primary").pack(side=tk.LEFT)

        tk.Frame(shell, bg=C["line"], height=1).grid(row=1, column=0, sticky="ew")

        # Body
        body = tk.Frame(shell, bg=C["card"])
        body.grid(row=2, column=0, sticky="nsew")
        body.rowconfigure(0, weight=1)
        # 三栏按 20% / 50% / 30% 分配；分隔线所在列不参与比例
        body.columnconfigure(0, weight=LEFT_RATIO, uniform="body")
        body.columnconfigure(2, weight=CENTER_RATIO, uniform="body")
        body.columnconfigure(4, weight=RIGHT_RATIO, uniform="body")

        left = tk.Frame(body, bg=C["card"], width=1)
        left.grid(row=0, column=0, sticky="nsew")
        left.pack_propagate(False)
        self._build_list_panel(left)

        tk.Frame(body, bg=C["line"], width=1).grid(row=0, column=1, sticky="ns")

        center = tk.Frame(body, bg=C["card"])
        center.grid(row=0, column=2, sticky="nsew")
        self._build_center(center)

        tk.Frame(body, bg=C["line"], width=1).grid(row=0, column=3, sticky="ns")

        right = tk.Frame(body, bg=C["card"], width=1)
        right.grid(row=0, column=4, sticky="nsew")
        right.pack_propagate(False)
        self._build_detail_panel(right)

        # Status bar
        tk.Frame(shell, bg=C["line"], height=1).grid(row=3, column=0, sticky="ew")
        status = tk.Frame(shell, bg=C["card"])
        status.grid(row=4, column=0, sticky="ew", padx=24, pady=12)
        self.statusbar = tk.Label(status, text="就绪", bg=C["card"], fg=C["muted"], font=FONT_CAPTION)
        self.statusbar.pack(side=tk.LEFT)
        tk.Label(status, text="↑↓ 切换商品 · ←→ 切换图片", bg=C["card"], fg=C["muted"],
                 font=FONT_CAPTION).pack(side=tk.RIGHT)

    # --------------------------------------------------------
    # Left: search + list
    # --------------------------------------------------------

    def _build_list_panel(self, panel):
        search_box = tk.Frame(panel, bg=C["input"], highlightthickness=1, highlightbackground=C["line"])
        search_box.pack(fill=tk.X, padx=16, pady=(16, 10))
        tk.Label(search_box, text="搜索", bg=C["input"], fg=C["muted"],
                 font=FONT_CAPTION).pack(side=tk.LEFT, padx=(12, 8))
        self.search_var = tk.StringVar()
        self.search_entry = tk.Entry(
            search_box, textvariable=self.search_var, bg=C["input"], fg=C["text"],
            insertbackground=C["text"], selectbackground=C["select"], selectforeground=C["select_fg"],
            relief=tk.FLAT, bd=0, font=FONT_BODY,
        )
        self.search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=8)
        self.search_entry.bind("<FocusIn>", lambda e: search_box.config(highlightbackground=C["focus"]))
        self.search_entry.bind("<FocusOut>", lambda e: search_box.config(highlightbackground=C["line"]))
        self.search_entry.bind("<KeyRelease>", lambda e: self.on_search_changed())

        tools = tk.Frame(panel, bg=C["card"])
        tools.pack(fill=tk.X, padx=16, pady=(0, 10))
        self.category_var = tk.StringVar(value="全部分类")
        self.category_combo = ttk.Combobox(
            tools, textvariable=self.category_var, state="readonly", width=17,
            values=["全部分类"], font=FONT_SMALL,
        )
        self.category_combo.pack(side=tk.LEFT)
        self.category_combo.bind("<<ComboboxSelected>>", lambda e: self.on_filter_changed())
        self.list_count = tk.Label(tools, text="", bg=C["card"], fg=C["muted"], font=FONT_CAPTION)
        self.list_count.pack(side=tk.RIGHT)

        list_wrap = tk.Frame(panel, bg=C["card"])
        list_wrap.pack(fill=tk.BOTH, expand=True, padx=(8, 0), pady=(0, 10))
        list_wrap.rowconfigure(0, weight=1)
        list_wrap.columnconfigure(0, weight=1)
        self.list_canvas = tk.Canvas(list_wrap, bg=C["card"], highlightthickness=0, bd=0,
                                     yscrollincrement=24, takefocus=1)
        self.list_scroll = ttk.Scrollbar(list_wrap, orient="vertical", command=self.list_canvas.yview)
        self.list_canvas.configure(yscrollcommand=self._on_list_yscroll)
        self.list_canvas.grid(row=0, column=0, sticky="nsew")
        self.list_scroll.grid(row=0, column=1, sticky="ns")
        self.list_canvas.bind("<Configure>", self._on_list_configure)
        self.list_canvas.bind("<Button-1>", self._on_list_click)
        self.list_canvas.bind("<Motion>", self._on_list_motion)
        self.list_canvas.bind("<Leave>", self._on_list_leave)
        self.list_canvas.bind("<MouseWheel>", self._on_list_wheel)

    def _on_list_yscroll(self, first, last):
        self.list_scroll.set(first, last)
        self._schedule_visible()

    def _on_list_wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            direction = -1 if event.delta > 0 else 1
            self.list_canvas.yview_scroll(direction * steps, "units")
        return "break"

    def _on_list_configure(self, event=None):
        width = self.list_canvas.winfo_width()
        height = self.list_canvas.winfo_height()
        self.list_canvas.configure(
            scrollregion=(0, 0, width, max(height, len(self.filtered) * ROW_HEIGHT)))
        self._schedule_visible()
        if width != self._list_width and self._list_layout:
            if self._relayout_job is not None:
                self.root.after_cancel(self._relayout_job)
            self._relayout_job = self.root.after(40, self._relayout_rows)

    def _relayout_rows(self):
        self._relayout_job = None
        width = self.list_canvas.winfo_width()
        if width < 40:
            return
        self._apply_row_layout(width)

    def _row_index_at(self, y):
        idx = int(self.list_canvas.canvasy(y) // ROW_HEIGHT)
        if 0 <= idx < len(self.filtered):
            return idx
        return None

    def _on_list_click(self, event):
        self.list_canvas.focus_set()
        idx = self._row_index_at(event.y)
        if idx is not None:
            self.select_product(idx)

    def _on_list_motion(self, event):
        idx = self._row_index_at(event.y)
        if idx == self._hover_idx:
            return
        old = self._hover_idx
        self._hover_idx = idx
        if old is not None:
            self._paint_row(old)
        if idx is not None:
            self._paint_row(idx)

    def _on_list_leave(self, event=None):
        old = self._hover_idx
        self._hover_idx = None
        if old is not None:
            self._paint_row(old)

    def _row_fill(self, idx):
        if idx == self.selected_idx:
            return C["select"]
        if idx == self._hover_idx:
            return C["hover"]
        return C["card"]

    def _paint_row(self, idx):
        if 0 <= idx < len(self._list_layout):
            self.list_canvas.itemconfigure(self._list_layout[idx]["rect"], fill=self._row_fill(idx))

    def _rebuild_list(self):
        canvas = self.list_canvas
        canvas.delete("all")
        self._list_layout = []
        self._row_photos = {}
        self._row_image_items = {}
        self._hover_idx = None
        self._row_names = []
        self._row_subs = []

        width = max(canvas.winfo_width(), 250)
        for idx, product in enumerate(self.filtered):
            y = idx * ROW_HEIGHT
            rect = canvas.create_rectangle(0, y + 1, width, y + ROW_HEIGHT - 1,
                                           fill=C["card"], outline="")
            canvas.create_rectangle(ROW_PADX, y + 10, ROW_PADX + ROW_THUMB, y + 10 + ROW_THUMB,
                                    fill=C["input"], outline="")
            img = canvas.create_image(ROW_PADX, y + 10, anchor="nw")
            name_id = canvas.create_text(ROW_TEXT_X, y + 12, anchor="nw", text="",
                                         font=self.font_name, fill=C["text"])
            sub_id = canvas.create_text(ROW_TEXT_X, y + 12 + 28, anchor="nw", text="",
                                        font=self.font_sub, fill=C["muted"])
            self._list_layout.append({"rect": rect, "img": img, "name": name_id, "sub": sub_id})
            self._row_image_items[idx] = img
            self._row_names.append(product.name)
            color_total = len(product.colors) or 1
            self._row_subs.append(
                f"{fmt_range(product.price_min, product.price_max)} · {color_total}色 · "
                f"{product.variation_count or 1}变体")

        self._apply_row_layout(width)
        canvas.configure(scrollregion=(0, 0, width, max(canvas.winfo_height(), len(self.filtered) * ROW_HEIGHT)))
        for idx in range(len(self._list_layout)):
            self._paint_row(idx)
        self._schedule_visible()

    def _apply_row_layout(self, width):
        self._list_width = width
        max_text = max(60, width - ROW_TEXT_X - 12)
        for idx, layout in enumerate(self._list_layout):
            y = idx * ROW_HEIGHT
            self.list_canvas.coords(layout["rect"], 0, y + 1, width, y + ROW_HEIGHT - 1)
            self.list_canvas.itemconfigure(
                layout["name"], text=ellipsize(self._row_names[idx], self.font_name, max_text))
            self.list_canvas.itemconfigure(
                layout["sub"], text=ellipsize(self._row_subs[idx], self.font_sub, max_text))

    # --------------------------------------------------------
    # Lazy list thumbnails
    # --------------------------------------------------------

    def _schedule_visible(self):
        if self._vis_job is None:
            self._vis_job = self.root.after(30, self._load_visible_thumbs)

    def _load_visible_thumbs(self):
        self._vis_job = None
        if not self.filtered or not self._list_layout:
            return
        height = max(1, self.list_canvas.winfo_height())
        top = self.list_canvas.canvasy(0)
        start = max(0, int(top // ROW_HEIGHT))
        end = min(len(self.filtered), int((top + height) // ROW_HEIGHT) + 2)
        pending = [idx for idx in range(start, end) if idx not in self._row_photos]
        if not pending:
            return
        for idx in pending[:6]:
            product = self.filtered[idx]
            name = product.gallery[0].file if product.gallery else None
            photo = self.store.thumb(name, ROW_THUMB) if name else None
            self._row_photos[idx] = photo
            if photo is not None:
                item = self._row_image_items.get(idx)
                if item is not None:
                    self.list_canvas.itemconfigure(item, image=photo)
        if len(pending) > 6:
            self._vis_job = self.root.after(10, self._load_visible_thumbs)

    # --------------------------------------------------------
    # Center: preview + strip
    # --------------------------------------------------------

    def _build_center(self, center):
        center.columnconfigure(0, weight=1)
        center.rowconfigure(1, weight=1)

        head = tk.Frame(center, bg=C["card"])
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 8))
        head.columnconfigure(0, weight=1)
        self.center_head = head

        title_box = tk.Frame(head, bg=C["card"])
        title_box.grid(row=0, column=0, sticky="w")
        self.center_title = tk.Label(title_box, text="", bg=C["card"], fg=C["text"],
                                     font=FONT_SECTION, anchor="w")
        self.center_title.pack(anchor="w")
        self.center_meta = tk.Label(title_box, text="", bg=C["card"], fg=C["muted"],
                                    font=FONT_CAPTION, anchor="w")
        self.center_meta.pack(anchor="w", pady=(2, 0))

        nav = tk.Frame(head, bg=C["card"])
        nav.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self._button(nav, "下一款 ›", lambda: self._key_product(1), padx=10, pady=4).pack(side=tk.RIGHT)
        self._button(nav, "‹ 上一款", lambda: self._key_product(-1), padx=10,
                     pady=4).pack(side=tk.RIGHT, padx=(0, 6))
        head.bind("<Configure>", lambda e: self._fit_center_header())

        preview_wrap = tk.Frame(center, bg=C["input"], highlightthickness=1, highlightbackground=C["line"])
        preview_wrap.grid(row=1, column=0, sticky="nsew", padx=18)
        preview_wrap.rowconfigure(0, weight=1)
        preview_wrap.columnconfigure(0, weight=1)
        self.preview_canvas = tk.Canvas(preview_wrap, bg=C["input"], highlightthickness=0, bd=0)
        self.preview_canvas.grid(row=0, column=0, sticky="nsew")
        self.preview_canvas.bind("<Configure>", lambda e: self._request_preview())
        self.preview_canvas.bind("<Double-Button-1>", lambda e: self.open_current_image())

        strip_bar = tk.Frame(center, bg=C["card"])
        strip_bar.grid(row=2, column=0, sticky="ew", padx=18, pady=(12, 0))
        tk.Label(strip_bar, text="图片", bg=C["card"], fg=C["sub"], font=FONT_LABEL).pack(side=tk.LEFT)
        self.strip_count = tk.Label(strip_bar, text="", bg=C["card"], fg=C["muted"], font=FONT_CAPTION)
        self.strip_count.pack(side=tk.LEFT, padx=(8, 0))
        self._button(strip_bar, "所在文件夹", self.open_images_folder, padx=10,
                     pady=3).pack(side=tk.RIGHT)
        self._button(strip_bar, "打开原图", self.open_current_image, padx=10,
                     pady=3).pack(side=tk.RIGHT, padx=(0, 8))
        self._button(strip_bar, "删除当前图", self.delete_current_image, padx=10,
                     pady=3).pack(side=tk.RIGHT, padx=(0, 8))

        strip_wrap = tk.Frame(center, bg=C["card"])
        strip_wrap.grid(row=3, column=0, sticky="ew", padx=18, pady=(4, 12))
        strip_wrap.columnconfigure(0, weight=1)
        self.strip_canvas = tk.Canvas(strip_wrap, bg=C["card"], height=STRIP_HEIGHT,
                                      highlightthickness=0, bd=0, xscrollincrement=20)
        self.strip_scroll = ttk.Scrollbar(strip_wrap, orient="horizontal", command=self.strip_canvas.xview)
        self.strip_canvas.configure(xscrollcommand=self._on_strip_xscroll)
        self.strip_canvas.grid(row=0, column=0, sticky="ew")
        self.strip_canvas.configure(scrollregion=(0, 0, 10, STRIP_HEIGHT))
        self.strip_canvas.bind("<Configure>", lambda e: self._update_strip_overflow())
        self.strip_canvas.bind("<MouseWheel>", self._on_strip_wheel)

    def _on_strip_xscroll(self, first, last):
        self.strip_scroll.set(first, last)

    def _on_strip_wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            self.strip_canvas.xview_scroll(-1 if event.delta > 0 else steps, "units")
        return "break"

    def _fit_center_header(self, event=None):
        head = self.center_head
        width = head.winfo_width()
        if width < 60:
            return
        nav_width = 0
        for child in head.grid_slaves(row=0, column=1):
            nav_width = child.winfo_reqwidth()
        available = max(80, width - nav_width - 16)
        self.center_title.configure(text=ellipsize(self._title_raw, self.font_section, available))
        self.center_meta.configure(text=ellipsize(self._meta_raw, self.font_sub, available))

    def _render_strip(self):
        canvas = self.strip_canvas
        canvas.delete("all")
        self._strip_rects = []
        self._strip_photos = []
        self._strip_xs = []
        self._strip_bound = []
        self._strip_labels = []
        width = canvas.winfo_width()
        if width < 10:
            width = 400

        # 计算每个缩略图的横向位置：颜色主图一组，细节图一组，组间留空并画分隔线
        cursor = STRIP_PAD
        previous = None
        divider_x = None
        for idx, entry in enumerate(self.gallery):
            if previous is not None:
                if previous.bound and not entry.bound:
                    gap = STRIP_GROUP_GAP
                    divider_x = cursor + gap / 2
                else:
                    gap = STRIP_STEP - STRIP_THUMB
                cursor += gap
            self._strip_xs.append(cursor)
            cursor += STRIP_THUMB
            previous = entry

        if divider_x is not None:
            canvas.create_line(divider_x, 10, divider_x, STRIP_HEIGHT - 12, fill=C["line"], dash=(2, 3))

        for idx, entry in enumerate(self.gallery):
            x = self._strip_xs[idx]
            y = STRIP_THUMB_TOP
            active = idx == self.gallery_idx
            bound = entry.bound
            self._strip_bound.append(bound)
            outline = C["primary"] if active else (C["line"] if bound else C["muted"])
            dash = () if bound else (3, 3)
            rect = canvas.create_rectangle(
                x, y, x + STRIP_THUMB, y + STRIP_THUMB, fill=C["input"],
                outline=outline, width=2 if active else 1, dash=dash)
            self._strip_rects.append(rect)
            photo = self.store.thumb(entry.file, STRIP_THUMB - 6)
            if photo is not None:
                self._strip_photos.append(photo)
                canvas.create_image(x + STRIP_THUMB / 2, y + STRIP_THUMB / 2, image=photo, anchor="center")
            else:
                canvas.create_text(x + STRIP_THUMB / 2, y + STRIP_THUMB / 2, text="无图",
                                   fill=C["muted"], font=self.font_sub)
            if bound:
                label = ellipsize(entry.color or "", self.font_sub, STRIP_THUMB + 18)
                label_fill = C["primary"] if active else C["sub"]
            else:
                label = "细节图"
                label_fill = C["primary"] if active else C["muted"]
            self._strip_labels.append(canvas.create_text(
                x + STRIP_THUMB / 2, STRIP_LABEL_Y, text=label, fill=label_fill, font=self.font_sub))
            tag = f"strip{idx}"
            canvas.create_rectangle(x, y, x + STRIP_THUMB, y + STRIP_THUMB, outline="", fill="", tags=(tag,))
            canvas.tag_bind(tag, "<Button-1>", lambda e, i=idx: self.set_gallery(i))
        count = len(self.gallery)
        if count and self._strip_xs:
            self._strip_content_w = self._strip_xs[-1] + STRIP_THUMB + STRIP_PAD
        else:
            self._strip_content_w = 10
        self._strip_content_w = max(10, self._strip_content_w)
        canvas.configure(scrollregion=(0, 0, max(width, self._strip_content_w), STRIP_HEIGHT))
        canvas.xview_moveto(0)
        self._update_strip_overflow()

    def _update_strip_overflow(self):
        if not hasattr(self, "strip_scroll"):
            return
        width = self.strip_canvas.winfo_width()
        if width < 10:
            return
        self.strip_canvas.configure(scrollregion=(0, 0, max(width, self._strip_content_w), STRIP_HEIGHT))
        if self._strip_content_w > width:
            self.strip_scroll.grid(row=1, column=0, sticky="ew")
        else:
            self.strip_scroll.grid_remove()
            self.strip_canvas.xview_moveto(0)

    def _update_strip_active(self):
        for idx, rect in enumerate(self._strip_rects):
            active = idx == self.gallery_idx
            bound = self._strip_bound[idx] if idx < len(self._strip_bound) else True
            self.strip_canvas.itemconfigure(
                rect, outline=C["primary"] if active else (C["line"] if bound else C["muted"]),
                width=2 if active else 1, dash=() if bound else (3, 3))
        for idx, label_id in enumerate(self._strip_labels):
            if idx >= len(self.gallery):
                break
            entry = self.gallery[idx]
            active = idx == self.gallery_idx
            if entry.bound:
                text = ellipsize(entry.color or "", self.font_sub, STRIP_THUMB + 18)
                fill = C["primary"] if active else C["sub"]
            else:
                text = "细节图"
                fill = C["primary"] if active else C["muted"]
            self.strip_canvas.itemconfigure(label_id, text=text, fill=fill)
        if 0 <= self.gallery_idx < len(self.gallery):
            self._scroll_strip_to(self.gallery_idx)

    def _scroll_strip_to(self, idx):
        width = self.strip_canvas.winfo_width()
        if width < 10 or self._strip_content_w <= width or idx >= len(self._strip_xs):
            return
        left = self._strip_xs[idx]
        right = left + STRIP_THUMB
        view_left = self.strip_canvas.canvasx(0)
        view_right = view_left + width
        if left < view_left:
            target = left - STRIP_PAD
        elif right > view_right:
            target = right - width + STRIP_PAD
        else:
            return
        self.strip_canvas.xview_moveto(max(0, target) / self._strip_content_w)

    def _render_preview(self):
        self._preview_job = None
        canvas = self.preview_canvas
        canvas.delete("all")
        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width < 20 or height < 20:
            return
        if not self.filtered:
            self._preview_photo = None
            canvas.create_text(width // 2, height // 2, text="打开 CSV 后在此预览商品大图",
                               fill=C["muted"], font=FONT_BODY)
            return
        if not self.gallery or self.gallery_idx < 0:
            self._preview_photo = None
            text = "该颜色暂无图片" if self.gallery else "暂无图片"
            canvas.create_text(width // 2, height // 2, text=text, fill=C["muted"], font=FONT_BODY)
            return
        entry = self.gallery[self.gallery_idx]
        self._preview_photo = self.store.fit(entry.file, width - 28, height - 28)
        if self._preview_photo is None:
            canvas.create_text(width // 2, height // 2, text=f"图片缺失：{entry.file}",
                               fill=C["muted"], font=FONT_BODY)
        else:
            canvas.create_image(width // 2, height // 2, image=self._preview_photo, anchor="center")
        self._draw_preview_badge(entry)

    def _draw_preview_badge(self, entry):
        canvas = self.preview_canvas
        if entry.bound:
            text = f"颜色主图 · {entry.color}"
            color = C["primary"]
            border = C["primary"]
        else:
            text = "产品细节图 · 未绑定颜色选项"
            color = C["sub"]
            border = C["line"]
        pad_x, height = 11, 26
        x0, y0 = 12, 12
        x1 = x0 + self.font_label.measure(text) + pad_x * 2
        canvas.create_rectangle(x0, y0, x1, y0 + height, fill=C["card"], outline=border, width=1)
        canvas.create_text(x0 + pad_x, y0 + height / 2, text=text, anchor="w", fill=color,
                           font=self.font_label)

    def _request_preview(self):
        if self._preview_job is not None:
            self.root.after_cancel(self._preview_job)
        self._preview_job = self.root.after(70, self._render_preview)

    # --------------------------------------------------------
    # Right: detail panel
    # --------------------------------------------------------

    def _build_detail_panel(self, panel):
        tk.Label(panel, text="商品信息", bg=C["card"], fg=C["text"], font=FONT_SECTION,
                 anchor="w").pack(fill=tk.X, padx=18, pady=(14, 10))
        host = tk.Frame(panel, bg=C["card"])
        host.pack(fill=tk.BOTH, expand=True)
        host.rowconfigure(0, weight=1)
        host.columnconfigure(0, weight=1)
        self.detail_canvas = tk.Canvas(host, bg=C["card"], highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(host, orient="vertical", command=self.detail_canvas.yview)
        self.detail_canvas.configure(yscrollcommand=scrollbar.set)
        self.detail_canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.detail_inner = tk.Frame(self.detail_canvas, bg=C["card"])
        self._detail_window = self.detail_canvas.create_window((0, 0), window=self.detail_inner, anchor="nw")
        self.detail_inner.bind(
            "<Configure>",
            lambda e: self.detail_canvas.configure(scrollregion=self.detail_canvas.bbox("all")))
        self.detail_canvas.bind(
            "<Configure>",
            lambda e: self.detail_canvas.itemconfigure(self._detail_window, width=e.width))
        self.detail_canvas.bind("<Enter>", lambda e: self.detail_canvas.bind_all("<MouseWheel>", self._on_detail_wheel))
        self.detail_canvas.bind("<Leave>", lambda e: self.detail_canvas.unbind_all("<MouseWheel>"))

    def _on_detail_wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            self.detail_canvas.yview_scroll(-1 if event.delta > 0 else steps, "units")
        return "break"

    def _section(self, title, meta=None):
        row = tk.Frame(self.detail_inner, bg=C["card"])
        row.pack(fill=tk.X, padx=18, pady=(16, 0))
        tk.Label(row, text=title, bg=C["card"], fg=C["sub"], font=FONT_LABEL).pack(side=tk.LEFT)
        if meta:
            tk.Label(row, text=meta, bg=C["card"], fg=C["muted"], font=FONT_CAPTION).pack(side=tk.RIGHT)

    def _render_detail(self, product):
        inner = self.detail_inner
        for child in inner.winfo_children():
            child.destroy()
        self._chip_labels = {}
        self._chip_bound = {}
        self._detail_canvas_matrix = None

        if product is None:
            tk.Label(inner, text="选择左侧商品查看详情", bg=C["card"], fg=C["muted"],
                     font=FONT_SMALL).pack(anchor="w", padx=18, pady=(4, 0))
            self.detail_canvas.yview_moveto(0)
            return

        wrap = 296

        tk.Label(inner, text=product.name, bg=C["card"], fg=C["text"], font=FONT_PRODUCT,
                 wraplength=wrap, justify=tk.LEFT, anchor="w").pack(fill=tk.X, padx=18, pady=(14, 6))

        meta_row = tk.Frame(inner, bg=C["card"])
        meta_row.pack(fill=tk.X, padx=18)
        tk.Label(meta_row, text=product.sku or "-", bg=C["card"], fg=C["sub"],
                 font=FONT_MONO).pack(side=tk.LEFT)
        publish = "已发布" if product.published else "未发布"
        tk.Label(meta_row, text=f" · {publish}", bg=C["card"], fg=C["muted"],
                 font=FONT_CAPTION).pack(side=tk.LEFT)

        info = f"{product.variation_count} 个变体 · 库存 {product.stock or '-'}"
        if product.categories:
            info = f"{' / '.join(product.categories)} · " + info
        tk.Label(inner, text=info, bg=C["card"], fg=C["muted"], font=FONT_CAPTION,
                 wraplength=wrap, justify=tk.LEFT, anchor="w").pack(fill=tk.X, padx=18, pady=(4, 0))

        if product.colors:
            bound_colors = sum(1 for color in product.colors if product.color_images.get(color))
            meta = f"{len(product.colors)} 色"
            if bound_colors < len(product.colors):
                meta += f" · {bound_colors} 色有图"
            self._section("颜色", meta)
            self._build_color_chips(product)

        if product.gallery:
            self._section("图片归属", f"{len(product.gallery)} 张")
            self._build_image_binding(product)

        self._section("价格", fmt_range(product.price_min, product.price_max))
        if product.sizes and product.matrix:
            self._build_price_matrix(product)
        elif product.price_min is not None:
            tk.Label(inner, text=fmt_range(product.price_min, product.price_max), bg=C["card"],
                     fg=C["text"], font=FONT_SMALL).pack(anchor="w", padx=18, pady=(6, 0))

        if product.description:
            self._section("描述")
            for item in product.description:
                if item.endswith((":", "：")):
                    tk.Label(inner, text=item, bg=C["card"], fg=C["text"], font=FONT_LABEL,
                             wraplength=wrap, justify=tk.LEFT, anchor="w").pack(
                        fill=tk.X, padx=18, pady=(10, 0))
                else:
                    tk.Label(inner, text="• " + item, bg=C["card"], fg=C["sub"], font=FONT_SMALL,
                             wraplength=wrap, justify=tk.LEFT, anchor="w").pack(
                        fill=tk.X, padx=18, pady=(4, 0))

        tk.Frame(inner, bg=C["card"], height=16).pack()
        self.detail_canvas.yview_moveto(0)
        self._sync_chip_states()

    def _build_image_binding(self, product):
        host = tk.Frame(self.detail_inner, bg=C["card"])
        host.pack(fill=tk.X, padx=18, pady=(8, 0))
        color_entries = product.color_gallery
        detail_entries = product.detail_gallery
        rows = [
            ("●", C["primary"], "颜色主图", len(color_entries), "已绑定颜色选项", C["sub"]),
            ("○", C["muted"], "细节图", len(detail_entries), "未绑定颜色选项", C["muted"]),
        ]
        for symbol, symbol_color, title, count, note, title_color in rows:
            row = tk.Frame(host, bg=C["card"])
            row.pack(fill=tk.X, pady=(0, 4))
            tk.Label(row, text=symbol, bg=C["card"], fg=symbol_color,
                     font=FONT_SMALL).pack(side=tk.LEFT)
            tk.Label(row, text=f"{title} {count} 张", bg=C["card"], fg=title_color,
                     font=FONT_SMALL).pack(side=tk.LEFT, padx=(2, 0))
            tk.Label(row, text=note, bg=C["card"], fg=C["muted"],
                     font=FONT_CAPTION).pack(side=tk.LEFT, padx=(8, 0))
        missing = [color for color in product.colors if not product.color_images.get(color)]
        if missing:
            tk.Label(host, text="未绑定图片的颜色：" + "、".join(missing), bg=C["card"],
                     fg=C["muted"], font=FONT_CAPTION, wraplength=296, justify=tk.LEFT,
                     anchor="w").pack(fill=tk.X, pady=(2, 0))

    def _build_color_chips(self, product):
        host = tk.Frame(self.detail_inner, bg=C["card"])
        host.pack(fill=tk.X, padx=18, pady=(8, 0))
        max_width = 296
        rows = []
        row, used = [], 0
        for color in product.colors:
            chip_w = self.font_sub.measure(color) + 22
            if row and used + chip_w + 6 > max_width:
                rows.append(row)
                row, used = [], 0
            row.append((color, chip_w))
            used += chip_w + 6
        if row:
            rows.append(row)
        for row_items in rows:
            line = tk.Frame(host, bg=C["card"])
            line.pack(fill=tk.X, anchor="w", pady=(0, 6))
            for color, _w in row_items:
                has_image = bool(product.color_images.get(color))
                label = tk.Label(
                    line, text=color, bg=C["soft"] if has_image else C["card"],
                    fg=C["sub"] if has_image else C["muted"], font=FONT_SMALL,
                    padx=10, pady=4, cursor="hand2",
                    highlightthickness=0 if has_image else 1,
                    highlightbackground=C["line"])
                label.pack(side=tk.LEFT, padx=(0, 6))
                label.bind("<Button-1>", lambda e, c=color: self.select_color(c))
                self._chip_labels[color] = label
                self._chip_bound[color] = has_image

    def _sync_chip_states(self):
        active = self._active_color()
        for color, label in self._chip_labels.items():
            selected = color == active
            has_image = self._chip_bound.get(color, True)
            if selected:
                bg, fg = C["select"], C["select_fg"]
            elif has_image:
                bg, fg = C["soft"], C["sub"]
            else:
                bg, fg = C["card"], C["muted"]
            label.configure(bg=bg, fg=fg, highlightthickness=0 if (selected or has_image) else 1)

    def _build_price_matrix(self, product):
        colors = product.colors or [""]
        sizes = product.sizes
        row_w, col_w, head_h, row_h = 78, 56, 26, 46
        content_w = row_w + col_w * len(sizes)
        content_h = head_h + row_h * len(colors)
        avail_w = 310
        view_w = min(content_w, avail_w)
        view_h = min(content_h, 430)

        frame = tk.Frame(self.detail_inner, bg=C["card"])
        frame.pack(fill=tk.X, padx=18, pady=(8, 0))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        canvas = tk.Canvas(frame, bg=C["card"], highlightthickness=0, bd=0,
                           width=view_w, height=view_h, yscrollincrement=20)
        canvas.grid(row=0, column=0, sticky="nsew")
        need_v = content_h > view_h
        need_h = content_w > view_w
        if need_v:
            vbar = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=vbar.set)
            vbar.grid(row=0, column=1, sticky="ns")
        if need_h:
            hbar = ttk.Scrollbar(frame, orient="horizontal", command=canvas.xview)
            canvas.configure(xscrollcommand=hbar.set)
            hbar.grid(row=1, column=0, sticky="ew")
        canvas.configure(scrollregion=(0, 0, content_w, content_h))
        if need_v:
            canvas.bind("<MouseWheel>", self._on_matrix_wheel)

        active_color = self._active_color()
        canvas.create_text(2, head_h / 2, text="颜色", anchor="w", fill=C["muted"], font=self.font_sub)
        for col, size in enumerate(sizes):
            x = row_w + col * col_w
            canvas.create_text(x + col_w / 2, head_h / 2,
                               text=ellipsize(size or "-", self.font_sub, col_w - 8),
                               fill=C["muted"], font=self.font_sub)

        for row_i, color in enumerate(colors):
            y = head_h + row_i * row_h
            canvas.create_text(2, y + row_h / 2,
                               text=ellipsize(color or "-", self.font_sub, row_w - 8),
                               anchor="w", fill=C["primary"] if color == active_color else C["sub"],
                               font=self.font_sub)
            for col, size in enumerate(sizes):
                x = row_w + col * col_w
                canvas.create_rectangle(x + 1, y + 1, x + col_w - 1, y + row_h - 1,
                                        fill=C["soft"], outline="")
                sale, regular = product.matrix.get((color, size), (None, None))
                cx, cy = x + col_w / 2, y + row_h / 2
                if sale is None and regular is None:
                    canvas.create_text(cx, cy, text="—", fill=C["muted"], font=self.font_sub)
                elif sale is not None:
                    has_strike = regular is not None and abs(regular - sale) > 0.004
                    if has_strike:
                        canvas.create_text(cx, cy - 8, text=fmt_number(sale),
                                           fill=C["good"], font=self.font_money)
                        canvas.create_text(cx, cy + 9, text=fmt_number(regular),
                                           fill=C["muted"], font=self.font_strike)
                    else:
                        canvas.create_text(cx, cy, text=fmt_number(sale),
                                           fill=C["good"], font=self.font_money)
                else:
                    canvas.create_text(cx, cy, text=fmt_number(regular),
                                       fill=C["text"], font=self.font_sub)

    def _on_matrix_wheel(self, event):
        widget = event.widget
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            widget.yview_scroll(-1 if event.delta > 0 else steps, "units")
        return "break"

    # ========================================================
    # Product / gallery selection
    # ========================================================

    def _active_color(self):
        if 0 <= self.gallery_idx < len(self.gallery):
            return self.gallery[self.gallery_idx].color
        return None

    def _show_product(self, reset_gallery=True):
        if not self.filtered or not (0 <= self.selected_idx < len(self.filtered)):
            self._title_raw = ""
            self._meta_raw = ""
            self.gallery = []
            self.gallery_idx = 0
            self.strip_count.configure(text="")
            self._render_strip()
            self._render_preview()
            self._render_detail(None)
            self._fit_center_header()
            return

        product = self.filtered[self.selected_idx]
        self.gallery = list(product.gallery)
        self.gallery_idx = 0
        self._title_raw = product.name
        color_total = len(product.colors) or 1
        size_total = len(product.sizes)
        meta = f"第 {self.selected_idx + 1}/{len(self.filtered)} 款 · {color_total} 色"
        if size_total:
            meta += f" · {size_total} 码"
        meta += f" · {product.variation_count} 变体 · {len(product.color_gallery)} 颜色图"
        if product.detail_gallery:
            meta += f" + {len(product.detail_gallery)} 细节图"
        self._meta_raw = meta
        self._fit_center_header()
        self._render_strip()
        self._render_preview()
        self._render_detail(product)
        self._update_strip_label()

    def _update_strip_label(self):
        total = len(self.gallery)
        if not total or self.gallery_idx < 0:
            self.strip_count.configure(text=f"0 / {total}" if total else "")
            return
        entry = self.gallery[self.gallery_idx]
        if entry.bound:
            text = f"{self.gallery_idx + 1} / {total} · 颜色图 · {entry.color}"
        else:
            text = f"{self.gallery_idx + 1} / {total} · 细节图（未绑定）"
        self.strip_count.configure(text=text)

    def select_product(self, idx, scroll=False, force=False):
        if not (0 <= idx < len(self.filtered)):
            return
        if idx == self.selected_idx and not force:
            return
        old = self.selected_idx
        self.selected_idx = idx
        if scroll:
            self._scroll_to_index(idx)
        self._paint_row(old)
        self._paint_row(idx)
        self._show_product(reset_gallery=True)

    def _scroll_to_index(self, idx):
        canvas = self.list_canvas
        view_h = canvas.winfo_height()
        total = len(self.filtered) * ROW_HEIGHT
        if view_h < 10 or total <= view_h:
            return
        top = canvas.canvasy(0)
        row_top = idx * ROW_HEIGHT
        row_bottom = row_top + ROW_HEIGHT
        if row_top < top:
            target = row_top
        elif row_bottom > top + view_h:
            target = row_bottom - view_h
        else:
            return
        canvas.yview_moveto(max(0, target) / total)

    def select_color(self, color):
        target = None
        if self.filtered and 0 <= self.selected_idx < len(self.filtered):
            target = self.filtered[self.selected_idx].color_images.get(color)
        for idx, entry in enumerate(self.gallery):
            if entry.color == color or (target and entry.file == target):
                self.set_gallery(idx)
                return
        self.gallery_idx = -1
        self._render_preview()
        self._update_strip_active()
        self._update_strip_label()
        self._sync_chip_states()
        self.set_status(f"颜色「{color}」未绑定图片")

    def set_gallery(self, idx):
        if not self.gallery:
            return
        self.gallery_idx = idx % len(self.gallery)
        self._render_preview()
        self._update_strip_active()
        self._update_strip_label()
        self._sync_chip_states()

    def _key_product(self, step):
        if self._typing():
            return "break"
        target = self.selected_idx + step
        if 0 <= target < len(self.filtered):
            self.select_product(target, scroll=True)
        return "break"

    def _key_gallery(self, step):
        if self._typing():
            return "break"
        if not self.gallery:
            return "break"
        if self.gallery_idx < 0:
            self.set_gallery(0)
        else:
            self.set_gallery(self.gallery_idx + step)
        return "break"

    def _typing(self):
        widget = self.root.focus_get()
        return isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text))

    def _bind_keys(self):
        self.root.bind("<Up>", lambda e: self._key_product(-1))
        self.root.bind("<Down>", lambda e: self._key_product(1))
        self.root.bind("<Left>", lambda e: self._key_gallery(-1))
        self.root.bind("<Right>", lambda e: self._key_gallery(1))

    # ========================================================
    # Search / filter
    # ========================================================

    def on_search_changed(self):
        self._apply_filters()

    def on_filter_changed(self):
        self._apply_filters()

    def _apply_filters(self):
        query = self.search_var.get().strip().lower()
        category = self.category_var.get()
        current = None
        if self.filtered and 0 <= self.selected_idx < len(self.filtered):
            current = self.filtered[self.selected_idx]

        items = []
        for product in self.products:
            if category != "全部分类" and category not in product.categories:
                continue
            if query:
                haystack = " ".join((product.name, product.sku, " ".join(product.categories),
                                     " ".join(product.colors))).lower()
                if query not in haystack:
                    continue
            items.append(product)

        self.filtered = items
        if current is not None and any(item is current for item in items):
            self.selected_idx = next(i for i, item in enumerate(items) if item is current)
        else:
            self.selected_idx = 0

        if len(items) == len(self.products):
            self.list_count.configure(text=f"{len(items)} 款")
        else:
            self.list_count.configure(text=f"{len(items)} / {len(self.products)} 款")

        self._rebuild_list()
        self.list_canvas.yview_moveto(0)
        if items:
            self._show_product(reset_gallery=True)
        else:
            self._show_product()
            self.preview_canvas.delete("all")
            width = self.preview_canvas.winfo_width()
            height = self.preview_canvas.winfo_height()
            if width > 20 and height > 20:
                self.preview_canvas.create_text(width // 2, height // 2, text="没有匹配的商品",
                                                fill=C["muted"], font=FONT_BODY)

    # ========================================================
    # File loading
    # ========================================================

    def choose_csv(self):
        if self.csv_path:
            initial = self.csv_path.parent
        else:
            last = self._load_settings().get("last_csv", "")
            initial = Path(last).parent if last else Path.cwd()
        path = filedialog.askopenfilename(
            parent=self.root, title="选择 WooCommerce 商品 CSV", initialdir=str(initial),
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if path:
            self.load_csv(path)

    def choose_images_dir(self):
        if self.images_dir:
            initial = self.images_dir.parent
        elif self.csv_path:
            initial = self.csv_path.parent
        else:
            initial = Path.cwd()
        folder = filedialog.askdirectory(parent=self.root, title="选择图片文件夹",
                                         initialdir=str(initial))
        if not folder:
            return
        self.images_dir = Path(folder)
        self.store.set_dir(self.images_dir)
        if not self.products:
            self.set_status(f"图片目录：{self.images_dir}")
            return
        self._update_summary()
        self._rebuild_list()
        if self.filtered:
            product = self.filtered[self.selected_idx]
            self._render_strip()
            self._render_preview()
            self._render_detail(product)
            self._update_strip_label()
        else:
            self.set_status(f"图片目录：{self.images_dir}")

    def load_csv(self, path, quiet=False):
        try:
            rows = read_wp_csv(path)
        except (OSError, CsvReadError) as exc:
            if not quiet:
                messagebox.showerror("无法打开 CSV", str(exc), parent=self.root)
            self.set_status(f"打开失败：{exc}")
            return False

        products = build_products(rows)
        if not products:
            if not quiet:
                messagebox.showerror("没有可预览的商品", "CSV 中没有商品记录。", parent=self.root)
            self.set_status("CSV 中没有商品记录")
            return False

        self.products = products
        self.csv_path = Path(path)
        try:
            stat = self.csv_path.stat()
            self._csv_stat = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self._csv_stat = None
        self.images_dir = find_images_dir(self.csv_path)
        self.store.set_dir(self.images_dir)
        self.root.title(f"商品预览 — {self.csv_path.name}")
        self._save_settings()

        categories = sorted({category for product in products for category in product.categories})
        self.category_var.set("全部分类")
        self.category_combo.configure(values=["全部分类"] + categories)
        self.search_var.set("")

        self._update_summary()
        self._apply_filters()
        return True

    def _update_summary(self):
        if not self.products:
            return
        total_variants = sum(product.variation_count for product in self.products)
        files = {entry.file for product in self.products for entry in product.gallery}
        color_files = {entry.file for product in self.products for entry in product.color_gallery}
        detail_files = {entry.file for product in self.products for entry in product.detail_gallery}
        matched = sum(1 for file in files
                      if self.images_dir and (self.images_dir / file).is_file())
        image_text = f"{matched}/{len(files)} 图匹配" if files else "无图片引用"
        dir_text = self.images_dir.name if self.images_dir else "未找到图片目录"
        self.subtitle.configure(
            text=f"{self.csv_path.name} · {len(self.products)} 款 · {total_variants} 变体 · "
                 f"{image_text} · {dir_text}")
        message = (f"已加载 {len(self.products)} 款商品 · {total_variants} 个变体 · "
                   f"颜色图 {len(color_files)} / 细节图 {len(detail_files)} · "
                   f"图片 {matched}/{len(files)}")
        if not self.images_dir:
            message += " · 未找到图片文件夹，可点击「图片目录」选择"
        self.set_status(message)

    # ========================================================
    # Actions
    # ========================================================

    def open_current_image(self):
        if not self.gallery or self.gallery_idx < 0:
            self.set_status("当前没有可打开的图片")
            return
        file = self.gallery[self.gallery_idx].file
        path = self.store.path_for(file)
        if path is not None and path.is_file():
            try:
                open_with_os(path)
            except OSError as exc:
                self.set_status(f"无法打开图片：{exc}")
        else:
            self.set_status(f"图片文件不存在：{file}")

    def open_images_folder(self):
        if self.images_dir and self.images_dir.is_dir():
            try:
                open_with_os(self.images_dir)
            except OSError as exc:
                self.set_status(f"无法打开文件夹：{exc}")
        else:
            self.set_status("尚未找到图片文件夹，可点击右上角「图片目录」选择")

    def _csv_unchanged(self):
        try:
            stat = self.csv_path.stat()
        except OSError:
            return False
        return self._csv_stat == (stat.st_mtime_ns, stat.st_size)

    def delete_current_image(self):
        if not self.csv_path or not self.filtered or not self.gallery or self.gallery_idx < 0:
            self.set_status("当前没有可删除的图片")
            return
        product = self.filtered[self.selected_idx]
        entry = self.gallery[self.gallery_idx]
        if not self._csv_unchanged():
            messagebox.showwarning(
                "CSV 已变化", "CSV 在打开后已被其他程序修改，\n请重新打开该 CSV 后再删除。",
                parent=self.root)
            self.set_status("CSV 已被外部修改，未执行删除")
            return

        try:
            plan = plan_image_delete(self.csv_path, product.sku, entry.file, entry.bound)
        except (ImageDeleteError, OSError) as exc:
            messagebox.showerror("无法删除", str(exc), parent=self.root)
            self.set_status(f"无法删除：{exc}")
            return

        lines = [
            "确定要删除这张图片吗？",
            "",
            f"图片：{entry.file}",
            ("类型：颜色主图（绑定颜色：" + str(entry.color) + "）")
            if entry.bound else "类型：细节图（未绑定颜色选项）",
            "",
        ]
        if plan.variable_changed:
            lines.append(f"· 主体行 {product.sku}：移除该 URL（该行剩余 {plan.variable_remaining} 张图）")
        else:
            lines.append(f"· 主体行 {product.sku}：未引用该图")
        if plan.variation_changes:
            colors = []
            for _row, _sku, color in plan.variation_changes:
                if color and color not in colors:
                    colors.append(color)
            color_text = ("颜色 " + "/".join(colors) + " 的") if colors else ""
            lines.append(f"· 变体行：{len(plan.variation_changes)} 行（{color_text}全部尺码）")
        else:
            lines.append("· 变体行：无需修改（没有变体引用该图）")
        lines.append("")
        local_path = None
        if self.images_dir:
            candidate = self.images_dir / entry.file
            if candidate.is_file():
                local_path = candidate
        if plan.file_still_referenced:
            lines.append("· 本地图片仍被 CSV 中其他记录引用，将保留本地文件")
        elif local_path is not None:
            lines.append(
                f"· 将同步删除本地图片文件：{local_path.parent.name}/{entry.file}（不可恢复）")
        elif self.images_dir:
            lines.append(f"· 本地图片目录中未找到 {entry.file}，仅移除 CSV 引用")
        else:
            lines.append("· 未找到本地图片目录，仅移除 CSV 引用")
        lines.append(f"· 备份为同名 .bak 文件（{backup_path_for(self.csv_path).name}，只保留一份）")
        lines.append("· 删除后该颜色将变为无绑定图片" if entry.bound else "· 删除后该细节图不再显示")
        lines.append("")
        lines.append("确认删除吗？")

        if not messagebox.askyesno("删除图片", "\n".join(lines), icon="warning",
                                   default="no", parent=self.root):
            self.set_status("已取消删除")
            return

        gallery_idx = self.gallery_idx
        csv_key = self.csv_path.resolve()
        backup_target = backup_path_for(self.csv_path)
        need_backup = csv_key not in self._backed_up_csvs or not backup_target.exists()
        try:
            applied, backup = apply_image_delete(
                self.csv_path, product.sku, entry.file, entry.bound, backup=need_backup)
        except (ImageDeleteError, OSError) as exc:
            messagebox.showerror("删除失败", str(exc), parent=self.root)
            self.set_status(f"删除失败：{exc}")
            return
        if backup is not None:
            self._backed_up_csvs.add(csv_key)

        # CSV 已写回成功，再处理本地图片：仍被其他记录引用时保留文件
        if applied.file_still_referenced:
            file_status, file_detail = "kept", ""
        else:
            file_status, file_detail = delete_local_image(self.images_dir, entry.file)

        parts = [f"已删除图片：{entry.file}（"]
        targets = []
        if applied.variable_changed:
            targets.append("主体行")
        if applied.variation_changes:
            targets.append(f"{len(applied.variation_changes)} 个变体行")
        parts.append(" + ".join(targets) + "）")
        if entry.bound:
            parts.append(f" · 颜色「{entry.color}」已无绑定图片")
        if file_status == "deleted":
            parts.append(" · 本地图片文件已同步删除")
        elif file_status == "kept":
            parts.append(" · 本地图片仍被其他记录引用，已保留")
        elif file_status == "missing":
            if self.images_dir:
                parts.append(" · 本地图片文件未找到，仅移除 CSV 引用")
            else:
                parts.append(" · 未找到图片目录，本地图片未删除")
        elif file_status == "failed":
            parts.append(f" · 本地图片删除失败：{file_detail}")
            messagebox.showwarning(
                "本地图片未删除",
                f"CSV 引用已删除，但本地图片文件删除失败：\n{entry.file}\n\n{file_detail}",
                parent=self.root)
        else:
            parts.append(f" · 本地图片未删除：{file_detail}")
        parts.append(f" · 备份：{backup_target.name}（{'已更新' if backup is not None else '沿用，未重复生成'}）")
        self._reload_after_delete(product.sku, gallery_idx, "".join(parts))

    def _reload_after_delete(self, sku, gallery_idx, message):
        search = self.search_var.get()
        category = self.category_var.get()
        if not self.load_csv(self.csv_path, quiet=True):
            return
        if search:
            self.search_var.set(search)
        if category and category != "全部分类":
            values = list(self.category_combo.cget("values"))
            self.category_var.set(category if category in values else "全部分类")
        self._apply_filters()
        target = next((i for i, item in enumerate(self.filtered) if item.sku == sku), None)
        if target is None:
            self.set_status(message)
            return
        self.select_product(target, scroll=True, force=True)
        if self.gallery:
            self.set_gallery(max(0, min(gallery_idx, len(self.gallery) - 1)))
        self.set_status(message)

    def _show_empty_state(self):
        self._render_detail(None)
        self._show_product()
        self.preview_canvas.delete("all")

    def set_status(self, text):
        self.statusbar.configure(text=text)


def main():
    root = tk.Tk()
    PreviewApp(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main()
