# -*- coding: utf-8 -*-
"""读取 WooCommerce 商品 CSV，聚合成可预览的商品数据。

纯数据层：不依赖 Tk，可单独导入或运行做校验。
"""

from __future__ import annotations

import csv
import os
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlparse


REQUIRED_COLUMNS = ("Type", "SKU", "Name")
MAX_DESCRIPTION_ITEMS = 80


class CsvReadError(Exception):
    """CSV 无法读取或不是 WooCommerce 商品表。"""


@dataclass(eq=False)
class GalleryImage:
    """商品图库中的一张图。

    - ``color`` 非空：该图绑定到对应颜色选项（来自变体图，或按商品图顺序兜底）
    - ``color`` 为空：未绑定任何颜色选项的产品细节图/场景图
    - ``source``：``variation`` 变体行绑定 / ``product`` 按商品图顺序兜底 /
      ``detail`` 未绑定的附加图
    """

    file: str
    color: Optional[str] = None
    source: str = "detail"

    @property
    def bound(self) -> bool:
        return bool(self.color)


@dataclass(eq=False)
class Product:
    sku: str
    name: str
    categories: list[str]
    description: list[str]
    colors: list[str]
    color_images: dict[str, Optional[str]]
    sizes: list[str]
    # (color, size) -> (sale_price or None, regular_price or None)
    matrix: dict[tuple[str, str], tuple[Optional[float], Optional[float]]]
    # 图片顺序：先颜色主图（绑定颜色），再未绑定的细节图
    gallery: list[GalleryImage]
    price_min: Optional[float]
    price_max: Optional[float]
    stock: str
    published: bool
    variation_count: int

    @property
    def color_gallery(self) -> list[GalleryImage]:
        return [entry for entry in self.gallery if entry.bound]

    @property
    def detail_gallery(self) -> list[GalleryImage]:
        return [entry for entry in self.gallery if not entry.bound]


class ImageDeleteError(Exception):
    """删除图片引用失败（找不到商品/图片、CSV 不可写等）。"""


@dataclass(eq=False)
class ImageDeletePlan:
    """一次图片引用删除的预演结果。"""

    csv_path: Path
    sku: str
    filename: str
    bound: bool
    url: str = ""
    variable_row: int = -1
    variable_changed: bool = False
    variable_remaining: int = 0
    # (CSV 数据行下标, 变体 SKU, 颜色)
    variation_changes: list[tuple[int, str, str]] = field(default_factory=list)
    # 按本计划删除引用后，CSV 中是否仍有其他位置引用同一文件名
    file_still_referenced: bool = False

    @property
    def total_rows(self) -> int:
        return (1 if self.variable_changed else 0) + len(self.variation_changes)


# ============================================================
# CSV
# ============================================================

def read_wp_csv(path) -> list[dict]:
    path = Path(path)
    last_error = None
    rows = None
    fieldnames = []
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            with path.open("r", encoding=encoding, newline="") as stream:
                reader = csv.DictReader(stream)
                fieldnames = reader.fieldnames or []
                rows = [dict(row) for row in reader]
            break
        except UnicodeDecodeError as exc:
            last_error = exc
    if rows is None:
        raise CsvReadError(f"无法识别文件编码：{last_error}")
    missing = [name for name in REQUIRED_COLUMNS if name not in fieldnames]
    if missing:
        raise CsvReadError("缺少列 " + "、".join(missing) + "，不是 WooCommerce 商品 CSV")
    return rows


def find_images_dir(csv_path):
    """按命名规律定位同目录的图片文件夹，找不到时返回 None。"""
    csv_path = Path(csv_path)
    folder = csv_path.parent
    stem = csv_path.stem
    base = re.sub(r"-imageOK.*$", "", stem)
    base = re.sub(r"_cleaned$", "", base)
    candidates = [
        folder / f"{base}-images",
        folder / f"{base}_images",
        folder / f"{stem}-images",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    if folder.is_dir():
        dirs = sorted(p for p in folder.iterdir() if p.is_dir() and p.name.lower().endswith("-images"))
        if len(dirs) == 1:
            return dirs[0]
    return None


# ============================================================
# Field helpers
# ============================================================

def _cell(row, key):
    value = row.get(key)
    return "" if value is None else str(value).strip()


def split_values(value) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def parse_price(value) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        match = re.search(r"-?\d+(?:\.\d+)?", text)
        return float(match.group()) if match else None


def url_filename(url) -> str:
    path = urlparse((url or "").strip()).path
    return unquote(path.rsplit("/", 1)[-1]).strip()


# ============================================================
# Description
# ============================================================

class _DescriptionParser(HTMLParser):
    """提取 <ul><li> 要点；没有列表结构时退化为整段文字。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[str] = []
        self._buffer: list[str] = []
        self._loose: list[str] = []
        self._in_item = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "li":
            self._flush_loose()
            self._in_item = True
            self._buffer = []
        elif tag == "br":
            self._text("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "li":
            self._flush_item()
        elif tag in ("p", "div", "ul", "ol"):
            self._text("\n")

    def handle_data(self, data):
        self._text(data)

    def _text(self, data):
        if self._in_item:
            self._buffer.append(data)
        else:
            self._loose.append(data)

    @staticmethod
    def _clean(chunks):
        return " ".join("".join(chunks).split())

    def _flush_item(self):
        text = self._clean(self._buffer)
        if text:
            self.items.append(text)
        self._in_item = False
        self._buffer = []

    def _flush_loose(self):
        if self._in_item:
            return
        text = self._clean(self._loose)
        self._loose = []
        if text:
            self.items.append(text)

    def finish(self):
        if self._in_item:
            self._flush_item()
        self._flush_loose()
        return self.items


def parse_description(value) -> list[str]:
    if not value or not str(value).strip():
        return []
    parser = _DescriptionParser()
    try:
        parser.feed(str(value))
        parser.close()
    except Exception:
        return []
    items = [item for item in parser.finish() if item]
    return items[:MAX_DESCRIPTION_ITEMS]


# ============================================================
# Products
# ============================================================

def build_products(rows) -> list[Product]:
    product_rows = []
    variations_by_parent = defaultdict(list)
    for row in rows:
        kind = _cell(row, "Type").lower()
        if kind == "variation":
            parent = _cell(row, "Parent")
            if parent:
                variations_by_parent[parent].append(row)
        else:
            product_rows.append(row)
    return [_build_product(row, variations_by_parent.get(_cell(row, "SKU"), []))
            for row in product_rows]


def _build_product(row, variations) -> Product:
    sku = _cell(row, "SKU")
    name = _cell(row, "Name") or sku or "(未命名商品)"
    categories = split_values(_cell(row, "Categories"))
    description = parse_description(row.get("Description"))
    product_images = [url_filename(url) for url in split_values(_cell(row, "Images"))]
    product_images = [file for file in product_images if file]

    declared_colors = split_values(_cell(row, "Attribute 1 value(s)"))
    sizes = split_values(_cell(row, "Attribute 2 value(s)"))
    colors = list(declared_colors)
    color_fold = {color.casefold(): color for color in colors}

    def canonical_color(raw):
        raw = raw.strip()
        if raw in colors:
            return raw
        folded = color_fold.get(raw.casefold())
        if folded is not None:
            return folded
        if raw:
            colors.append(raw)
            color_fold[raw.casefold()] = raw
        return raw

    def canonical_size(raw):
        raw = raw.strip()
        if raw in sizes:
            return raw
        for size in sizes:
            if size.casefold() == raw.casefold():
                return size
        if raw:
            sizes.append(raw)
        return raw

    entries = []
    variation_images = {}
    for variation in variations:
        color = canonical_color(_cell(variation, "Attribute 1 value(s)"))
        size = canonical_size(_cell(variation, "Attribute 2 value(s)"))
        image_urls = split_values(_cell(variation, "Images"))
        image = url_filename(image_urls[0]) if image_urls else ""
        if image and color not in variation_images:
            variation_images[color] = image
        entries.append((color, size, parse_price(variation.get("Sale price")),
                        parse_price(variation.get("Regular price"))))

    color_images: dict[str, Optional[str]] = {}
    use_position_fallback = not variation_images
    for index, color in enumerate(declared_colors):
        image = variation_images.get(color)
        if not image and use_position_fallback and index < len(product_images):
            image = product_images[index]
        color_images[color] = image
    for color in colors:
        if color not in color_images:
            color_images[color] = variation_images.get(color)

    matrix = {}
    for color, size, sale, regular in entries:
        matrix.setdefault((color, size), (sale, regular))

    if not matrix:
        # 无变体的简单商品：用商品行自身价格铺满
        sale = parse_price(row.get("Sale price"))
        regular = parse_price(row.get("Regular price"))
        if sale is not None or regular is not None:
            for color in colors or [""]:
                for size in sizes or [""]:
                    matrix[(color, size)] = (sale, regular)

    effective = [sale if sale is not None else regular
                 for sale, regular in matrix.values()
                 if sale is not None or regular is not None]
    price_min = min(effective) if effective else None
    price_max = max(effective) if effective else None

    gallery: list[GalleryImage] = []
    seen = set()
    for color in colors:
        image = color_images.get(color)
        if image and image not in seen:
            source = "variation" if variation_images.get(color) == image else "product"
            gallery.append(GalleryImage(image, color, source))
            seen.add(image)
    for image in product_images:
        if image and image not in seen:
            gallery.append(GalleryImage(image, None, "detail"))
            seen.add(image)

    return Product(
        sku=sku,
        name=name,
        categories=categories,
        description=description,
        colors=[c for c in colors if c],
        color_images=color_images,
        sizes=[s for s in sizes if s],
        matrix=matrix,
        gallery=gallery,
        price_min=price_min,
        price_max=price_max,
        stock=_cell(row, "Stock"),
        published=_cell(row, "Published").lower() in ("1", "true", "yes"),
        variation_count=len(variations),
    )


# ============================================================
# 删除图片引用（写回 CSV）
# ============================================================

_DELETE_COLUMNS = ("Type", "SKU", "Parent", "Images", "Attribute 1 value(s)")


def _split_urls(cell) -> list[str]:
    return [part.strip() for part in str(cell or "").split(",") if part.strip()]


def _load_csv_table(path):
    """读取原始 CSV 表格，同时记录编码与换行符以便原样写回。"""
    path = Path(path)
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        try:
            raw.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            encoding = "gb18030"
    newline = "\r\n" if b"\r\n" in raw else "\n"
    with path.open("r", encoding=encoding, newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, None)
        rows = list(reader)
    if not header:
        raise ImageDeleteError("CSV 文件为空")
    missing = [name for name in _DELETE_COLUMNS if name not in header]
    if missing:
        raise ImageDeleteError("CSV 缺少列 " + "、".join(missing) + "，不是 WooCommerce 商品 CSV")
    return header, rows, encoding, newline


def _row_cell(row, index) -> str:
    return row[index].strip() if index < len(row) else ""


def _plan_from_table(path, header, rows, sku, filename):
    idx_type = header.index("Type")
    idx_sku = header.index("SKU")
    idx_parent = header.index("Parent")
    idx_images = header.index("Images")
    idx_color = header.index("Attribute 1 value(s)")

    variable_row = -1
    for row_no, row in enumerate(rows):
        if _row_cell(row, idx_type).lower() != "variation" and _row_cell(row, idx_sku) == sku:
            variable_row = row_no
            break
    if variable_row < 0:
        raise ImageDeleteError(f"CSV 中找不到商品 {sku} 的主体行")

    plan = ImageDeletePlan(csv_path=Path(path), sku=sku, filename=filename, bound=False,
                           variable_row=variable_row)

    urls = _split_urls(_row_cell(rows[variable_row], idx_images))
    matched = [url for url in urls if url_filename(url) == filename]
    if matched:
        plan.url = matched[0]
        plan.variable_changed = True
        plan.variable_remaining = len([url for url in urls if url_filename(url) != filename])

    for row_no, row in enumerate(rows):
        if _row_cell(row, idx_type).lower() != "variation":
            continue
        if _row_cell(row, idx_parent) != sku:
            continue
        urls = _split_urls(_row_cell(row, idx_images))
        matched = [url for url in urls if url_filename(url) == filename]
        if not matched:
            continue
        if not plan.url:
            plan.url = matched[0]
        plan.variation_changes.append(
            (row_no, _row_cell(row, idx_sku), _row_cell(row, idx_color)))

    if not plan.variable_changed and not plan.variation_changes:
        raise ImageDeleteError(f"CSV 中商品 {sku} 已不再引用图片 {filename}")
    plan.file_still_referenced = _compute_file_still_referenced(header, rows, plan)
    return plan


def _mentions_file(value, filename) -> bool:
    """单元格中是否独立出现该文件名（按边界匹配，避免文件名互为子串）。"""
    if not value:
        return False
    pattern = r"(?<![A-Za-z0-9_.-])" + re.escape(filename) + r"(?![A-Za-z0-9_.-])"
    return re.search(pattern, str(value), re.IGNORECASE) is not None


def _compute_file_still_referenced(header, rows, plan: ImageDeletePlan) -> bool:
    """按计划移除引用后，判断 CSV 中是否仍有其他位置引用该文件名。"""
    idx_images = header.index("Images")
    needle = plan.filename.lower()
    changed_rows = set()
    if plan.variable_changed:
        changed_rows.add(plan.variable_row)
    changed_rows.update(row_no for row_no, _sku, _color in plan.variation_changes)
    for row_no, row in enumerate(rows):
        for col_no, value in enumerate(row):
            if row_no in changed_rows and col_no == idx_images:
                text = ", ".join(
                    url for url in _split_urls(value) if url_filename(url).lower() != needle)
            else:
                text = value
            if _mentions_file(text, plan.filename):
                return True
    return False


def plan_image_delete(csv_path, sku, filename, bound=True) -> ImageDeletePlan:
    """只读预演：列出删除该图片会改动的行，不写文件。"""
    path = Path(csv_path)
    header, rows, _encoding, _newline = _load_csv_table(path)
    plan = _plan_from_table(path, header, rows, sku, filename)
    plan.bound = bool(bound)
    return plan


def backup_path_for(csv_path) -> Path:
    """每个 CSV 固定只保留一份备份：<csv>.bak。"""
    path = Path(csv_path)
    return path.with_name(path.name + ".bak")


def _make_backup(path: Path) -> Path:
    backup = backup_path_for(path)
    shutil.copy2(path, backup)
    return backup


def apply_image_delete(csv_path, sku, filename, bound=True, backup=True):
    """从主体行（以及引用该图的变体行）删除图片 URL，写回前先备份。

    本函数只修改 CSV 中的引用；本地图片文件由调用方在写回成功后按
    plan.file_still_referenced 判断是否调用 delete_local_image 同步删除。
    备份为固定的 <csv>.bak（覆盖更新，不按次累加）；调用方可用 backup=False
    跳过本次备份（例如同一会话内已经备份过）。
    返回 (plan, backup_path 或 None)。
    """
    path = Path(csv_path)
    header, rows, encoding, newline = _load_csv_table(path)
    plan = _plan_from_table(path, header, rows, sku, filename)
    plan.bound = bool(bound)
    idx_images = header.index("Images")

    for row_no, row, _sk, _color in [(plan.variable_row, rows[plan.variable_row], "", "")] + [
            (row_no, rows[row_no], v_sku, color) for row_no, v_sku, color in plan.variation_changes]:
        if row_no < 0:
            continue
        if idx_images >= len(row):
            continue
        urls = _split_urls(row[idx_images])
        remaining = [url for url in urls if url_filename(url) != filename]
        if len(remaining) != len(urls):
            row[idx_images] = ", ".join(remaining)

    backup_path = _make_backup(path) if backup else None
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    try:
        with tmp.open("w", encoding=encoding, newline="") as stream:
            writer = csv.writer(stream, lineterminator=newline)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return plan, backup_path


def delete_local_image(images_dir, filename):
    """删除本地图片目录中对应的图片文件。

    应在 apply_image_delete 成功写回 CSV 且 plan.file_still_referenced 为 False
    时调用。只允许删除 images_dir 直接子文件，避免相对路径越界。
    返回 (status, detail)，status 为：
    - ``deleted``：文件已删除
    - ``missing``：目录为空或文件不存在
    - ``unsafe``：文件名越界或目标不是普通文件，未删除
    - ``failed``：删除时发生 OSError
    """
    if not images_dir:
        return "missing", "未找到图片目录"
    directory = Path(images_dir)
    target = directory / filename
    try:
        resolved_dir = directory.resolve()
        resolved_target = target.resolve()
    except OSError as exc:
        return "failed", str(exc)
    if resolved_target.parent != resolved_dir:
        return "unsafe", "文件不在当前图片目录内，未删除"
    if not resolved_target.exists():
        return "missing", "本地文件不存在"
    if not resolved_target.is_file():
        return "unsafe", "目标不是普通文件，未删除"
    try:
        resolved_target.unlink()
    except OSError as exc:
        return "failed", str(exc)
    return "deleted", ""
