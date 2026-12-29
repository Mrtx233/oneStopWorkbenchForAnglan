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


class NameEditError(Exception):
    """修改商品名称失败（找不到商品、名称为空、CSV 缺少列等）。"""


@dataclass(eq=False)
class NameChangePlan:
    """一次商品改名预演：主体行与变体行同步修改名称。

    变体行保留原属性后缀（如 ``-Green,S`` 或多属性 ``-Green,S,Cotton``），
    只替换前面的商品名。
    """

    sku: str
    old_name: str
    new_name: str
    variable_row: int = -1
    variable_changed: bool = False
    # (CSV 数据行下标, 变体 SKU, 旧名称, 新名称)
    variation_changes: list[tuple[int, str, str, str]] = field(default_factory=list)

    @property
    def total_rows(self) -> int:
        return (1 if self.variable_changed else 0) + len(self.variation_changes)

    @property
    def is_noop(self) -> bool:
        return not self.variable_changed and not self.variation_changes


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


@dataclass(eq=False)
class CsvTable:
    """内存中的原始 CSV 表格，保留编码与换行符以便导出时原样写回。"""

    path: Path
    header: list[str]
    rows: list[list[str]]
    encoding: str
    newline: str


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

_DELETE_COLUMNS = ("Type", "SKU", "Name", "Parent", "Images", "Attribute 1 value(s)")


def _split_urls(cell) -> list[str]:
    return [part.strip() for part in str(cell or "").split(",") if part.strip()]


def read_csv_table(path) -> CsvTable:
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
    return CsvTable(path=path, header=header, rows=rows, encoding=encoding, newline=newline)


def table_to_dict_rows(table: CsvTable) -> list[dict]:
    """把内存表格转成 build_products 需要的字典行（与 read_wp_csv 输出一致）。"""
    return [dict(zip(table.header, row)) for row in table.rows]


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


def plan_table_delete(table: CsvTable, sku, filename, bound=True) -> ImageDeletePlan:
    """基于内存表格只读预演：列出删除该图片会改动的行，不修改表格也不写盘。"""
    plan = _plan_from_table(table.path, table.header, table.rows, sku, filename)
    plan.bound = bool(bound)
    return plan


def plan_image_delete(csv_path, sku, filename, bound=True) -> ImageDeletePlan:
    """只读预演：从磁盘读取表格，列出删除该图片会改动的行，不写文件。"""
    table = read_csv_table(csv_path)
    return plan_table_delete(table, sku, filename, bound)


def apply_plan_to_table(table: CsvTable, plan: ImageDeletePlan) -> ImageDeletePlan:
    """把删除计划应用到内存表格（只改内存，不写盘、不备份、不删本地文件）。"""
    idx_images = table.header.index("Images")
    row_numbers = [plan.variable_row] if plan.variable_row >= 0 else []
    row_numbers.extend(row_no for row_no, _sku, _color in plan.variation_changes)
    for row_no in row_numbers:
        if not 0 <= row_no < len(table.rows):
            continue
        row = table.rows[row_no]
        if idx_images >= len(row):
            continue
        urls = _split_urls(row[idx_images])
        remaining = [url for url in urls if url_filename(url) != plan.filename]
        if len(remaining) != len(urls):
            row[idx_images] = ", ".join(remaining)
    return plan


def file_still_referenced_in_table(table: CsvTable, filename) -> bool:
    """表格任意行/列中是否仍出现该文件名（用于导出后判断能否删除本地图片）。"""
    for row in table.rows:
        for value in row:
            if _mentions_file(value, filename):
                return True
    return False


# ============================================================
# 商品改名（主体行 + 变体行同步）
# ============================================================

def _attribute_value_columns(header) -> list[int]:
    """按 Attribute N 的序号返回 Attribute N value(s) 列下标（支持多属性）。"""
    columns = []
    for idx, name in enumerate(header):
        match = re.fullmatch(r"Attribute\s+(\d+)\s+value\(s\)", str(name).strip(), re.IGNORECASE)
        if match:
            columns.append((int(match.group(1)), idx))
    return [idx for _order, idx in sorted(columns)]


def _variation_name_suffix(old_var_name, old_parent_name, attr_values) -> str:
    """提取变体名称的属性后缀（含分隔符如 ``-Green,S``）。

    优先保留原变体名中主体名之后的内容，确保多属性、自定义分隔符原样保留；
    原名称不以主体名开头时，退回按 Attribute N 值用逗号拼接。
    """
    old_var = (old_var_name or "").strip()
    old_parent = (old_parent_name or "").strip()
    if old_parent and old_var.startswith(old_parent):
        return old_var[len(old_parent):]
    attr_text = ",".join(attr_values)
    return f"-{attr_text}" if attr_text else ""


def plan_table_rename(table: CsvTable, sku, new_name) -> NameChangePlan:
    """只读预演改名：计算主体行与所有变体行的新名称，不修改表格也不写盘。

    主体行按 SKU 匹配（Type 不为 variation）；变体行按 Parent == SKU 匹配。
    变体行保留原属性后缀（如 ``-Green,S`` 或 ``-Green,S,Cotton``），仅替换商品名。
    """
    new_name = (new_name or "").strip()
    if not new_name:
        raise NameEditError("商品名称不能为空")
    header = table.header
    if "Name" not in header:
        raise NameEditError("CSV 缺少 Name 列，无法修改商品名称")
    idx_type = header.index("Type")
    idx_sku = header.index("SKU")
    idx_name = header.index("Name")
    idx_parent = header.index("Parent") if "Parent" in header else -1
    attr_columns = _attribute_value_columns(header)

    variable_row = -1
    for row_no, row in enumerate(table.rows):
        if _row_cell(row, idx_type).lower() != "variation" and _row_cell(row, idx_sku) == sku:
            variable_row = row_no
            break
    if variable_row < 0:
        raise NameEditError(f"CSV 中找不到商品 {sku} 的主体行")

    old_name = _row_cell(table.rows[variable_row], idx_name)
    plan = NameChangePlan(sku=sku, old_name=old_name, new_name=new_name, variable_row=variable_row)
    if old_name != new_name:
        plan.variable_changed = True

    for row_no, row in enumerate(table.rows):
        if _row_cell(row, idx_type).lower() != "variation":
            continue
        if idx_parent < 0 or _row_cell(row, idx_parent) != sku:
            continue
        old_var_name = _row_cell(row, idx_name)
        attr_values = [_row_cell(row, col) for col in attr_columns]
        attr_values = [value for value in attr_values if value]
        suffix = _variation_name_suffix(old_var_name, old_name, attr_values)
        new_var_name = f"{new_name}{suffix}"
        if new_var_name != old_var_name:
            plan.variation_changes.append(
                (row_no, _row_cell(row, idx_sku), old_var_name, new_var_name))
    return plan


def apply_name_plan_to_table(table: CsvTable, plan: NameChangePlan) -> NameChangePlan:
    """把改名计划应用到内存表格（只改内存，不写盘、不备份）。"""
    idx_name = table.header.index("Name")
    if plan.variable_changed and 0 <= plan.variable_row < len(table.rows):
        row = table.rows[plan.variable_row]
        if idx_name < len(row):
            row[idx_name] = plan.new_name
    for row_no, _sku, _old, new_var_name in plan.variation_changes:
        if 0 <= row_no < len(table.rows):
            row = table.rows[row_no]
            if idx_name < len(row):
                row[idx_name] = new_var_name
    return plan


def backup_path_for(csv_path) -> Path:
    """每个 CSV 固定只保留一份备份：<csv>.bak。"""
    path = Path(csv_path)
    return path.with_name(path.name + ".bak")


def _make_backup(path: Path) -> Path:
    backup = backup_path_for(path)
    shutil.copy2(path, backup)
    return backup


def export_csv_with_backup(table: CsvTable, backup=True):
    """先备份原 CSV 为 <csv>.bak，再把内存表格原子写回原 CSV。

    每次导出都会把当前磁盘上的原 CSV 复制为固定单份 .bak（覆盖旧备份），
    只有备份成功后才写回；写回使用临时文件加 os.replace，失败不会留下半成品。
    返回 (csv_path, backup_path 或 None)。
    """
    path = Path(table.path)
    backup_path = _make_backup(path) if backup else None
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    try:
        with tmp.open("w", encoding=table.encoding, newline="") as stream:
            writer = csv.writer(stream, lineterminator=table.newline)
            writer.writerow(table.header)
            writer.writerows(table.rows)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path, backup_path


def delete_local_image(images_dir, filename):
    """删除本地图片目录中对应的图片文件。

    应在 export_csv_with_backup 成功写回 CSV 且
    file_still_referenced_in_table 为 False 时调用。
    只允许删除 images_dir 直接子文件，避免相对路径越界。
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
