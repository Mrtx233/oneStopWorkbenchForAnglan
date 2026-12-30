"""数据分析（V3 独立脚本，无 GUI）：对应 V2 阶段 03，把 Json/Data Analysis/<域名>.json 转成 11 列款式表。

用法:
    python export_data.py

运行后在控制台依次输入两项:
    1) 项目路径（直接回车默认脚本同目录；读取 <路径>/Json/Data Analysis/*.json）
    2) 选项字典（可空，直接回车使用默认；可只写要改的键）:
       {
         "options": ["Color", "Size"],    # 参与组合的维度（支持颜色/尺码别名）
         "include_other_options": false,  # 其余实际出现的维度也参与组合（Type 多值记为 Style）
         "color_images_only": false,      # 拆色或选了颜色时不补相册图
          "gallery_image_limit": 4,        # 无颜色维度时补相册图张数（≥0）
          "allow_unconverted_currency": false, # 明确允许未换汇/未知币种价格（默认拒绝）
         "option_limits": {"Color": ""}   # 每行最多 N 个颜色（留空不限），超出时拆成多行
       }

输出（<项目>/CSV/）:
    <域名>_style.csv      11 列款式表：title,name,price1,price2,styles1..3,src_links,link-href,details,md5
    <域名>_style.json     与导出行对应的切片商品记录（供切分/复查）
    _stage03_failures.txt 有失败或跳过商品时生成，全部成功时自动删除

退出码: 0 成功；2 输入错误；3 有失败但已导出部分域名；1 没有导出任何域名。
"""
import ast
import csv
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from itertools import product as itertools_product
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse, urlunparse, quote

DEFAULT_OPTIONS = {
    "options": ["Color", "Size"],
    "include_other_options": False,
    "color_images_only": False,
    "gallery_image_limit": 4,
    "option_limits": {},
    "allow_unconverted_currency": False,
}

SKIP_OPTIONS = ["ships from"]
MAX_STYLES_LENGTH = 32000
CSV_FIELDS = ["title", "name", "price1", "price2", "styles1", "styles2", "styles3",
               "src_links", "link-href", "details", "md5"]
MANIFEST_NAME = "_stage03_manifest.json"


def log(message=""):
    print(message, flush=True)


# =====================================================================
# 基础工具：原子写、URL 横杠、款式编码
# =====================================================================

def replace_file(target, writer, suffix):
    """writer 写目标同目录临时文件，成功后原子替换；失败不覆盖原文件。"""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=suffix, dir=target.parent)
    os.close(fd)
    try:
        writer(temporary)
        replace_with_retry(temporary, target)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
    return target


def replace_with_retry(source, target):
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.2 * (attempt + 1))


def write_output_pair(csv_target, json_target, rows, products):
    """先准备两份输出；任一提交失败则恢复旧版本，不删除无法恢复的备份。"""
    targets = [Path(csv_target), Path(json_target)]
    temporary, backups, committed = {}, {}, []
    keep_backups = False
    try:
        for target in targets:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=".pending", dir=target.parent)
            os.close(fd)
            temporary[target] = tmp
            if target.exists():
                fd, backup = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=".rollback", dir=target.parent)
                os.close(fd)
                backups[target] = backup
                shutil.copy2(target, backup)
        with open(temporary[targets[0]], "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        with open(temporary[targets[1]], "w", encoding="utf-8") as fh:
            json.dump(products, fh, ensure_ascii=False, indent=2, allow_nan=False)
        for target in targets:
            replace_with_retry(temporary[target], target)
            committed.append(target)
    except BaseException:
        for target in reversed(committed):
            try:
                if target in backups:
                    replace_with_retry(backups[target], target)
                else:
                    target.unlink()
            except OSError as exc:
                keep_backups = True
                log(f"恢复旧输出失败：{target}（{exc}）；恢复副本：{backups}")
        raise
    finally:
        cleanup = list(temporary.values()) + ([] if keep_backups else list(backups.values()))
        for path in cleanup:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                log(f"临时文件未能清理，请稍后核对：{path}（{exc}）")


def write_manifest(output, status, files):
    payload = {"version": 1, "status": status, "files": files}
    replace_file(Path(output) / MANIFEST_NAME,
                 lambda tmp: Path(tmp).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"),
                 ".json")


_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\u2e3a\u2e3b\ufe58\ufe63\uff0d"
_DASH_TABLE = str.maketrans({ch: "-" for ch in _DASHES})
_ENCODED_DASHES = re.compile(
    "|".join(re.escape(quote(ch, safe="")) for ch in _DASHES), re.IGNORECASE
)


def normalize_url_dashes(url):
    """统一 Unicode 横杠及其百分号编码为 ASCII 连字符，并去除首尾空白。"""
    return _ENCODED_DASHES.sub("-", str(url or "").strip().translate(_DASH_TABLE))


RESERVED = "\\&#@"


def style_escape(value):
    """转义款式属性中的反斜线及保留分隔符（\\ & # @）。"""
    text = "" if value is None else str(value)
    return "".join("\\" + ch if ch in RESERVED else ch for ch in text)


def style_split(text, separator):
    """仅按未转义的分隔符切分。"""
    parts, start, index = [], 0, 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in RESERVED:
            index += 2
            continue
        if text[index] == separator:
            parts.append(text[start:index])
            start = index + 1
        index += 1
    parts.append(text[start:])
    return parts


def partition_image(segment):
    """按首个未转义 @ 分离属性与图片地址，保留 URL 内后续 @。"""
    parts = style_split(segment, "@")
    return (parts[0], "@", "@".join(parts[1:])) if len(parts) > 1 else (segment, "", "")


# =====================================================================
# 选项值清洗
# =====================================================================

COLOR_NAMES = {"color", "colour", "colors", "colours", "颜色"}
SIZE_NAMES = {"size", "sizes", "尺寸"}
COLOR_NAME_PATTERN = re.compile(r"colou?rs?|颜色", re.IGNORECASE)
SIZE_NAME_PATTERN = re.compile(r"sizes?|尺寸", re.IGNORECASE)


def is_color_name(name):
    return COLOR_NAME_PATTERN.search(str(name or "")) is not None


def is_size_name(name):
    return SIZE_NAME_PATTERN.search(str(name or "")) is not None


def canonical_option_name(name):
    text = str(name or "").strip()
    if is_color_name(text):
        return "Color"
    if is_size_name(text):
        return "Size"
    return text


def _dimension(name):
    if is_color_name(name):
        return "Color"
    if is_size_name(name):
        return "Size"
    return None


def clean_option_value(value):
    return value.replace("\\", "").replace("&", "") if isinstance(value, str) else value


def _country_size_to_standard(value):
    if not isinstance(value, str):
        return value
    match = re.fullmatch(r"(US|UK|AUS|FR|ITY)\s*(\d+)(W)?", value.strip(), re.IGNORECASE)
    if not match:
        return value
    country, number, wide = match.groups()
    country, number = country.upper(), int(number)
    if wide:
        maps = {
            "US": {16: "1X", 18: "2X", 20: "2X", 22: "3X", 24: "3X", 26: "4X"},
            "UK": {20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
            "AUS": {20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
            "FR": {48: "1X", 50: "2X", 52: "2X", 54: "3X", 56: "3X", 58: "4X"},
            "ITY": {52: "1X", 54: "2X", 56: "2X", 58: "3X", 60: "3X", 62: "4X"},
        }
        return maps.get(country, {}).get(number, value)
    maps = {
        "US": {0: "XXS", 2: "XS", 4: "S", 6: "M", 8: "L", 10: "XL", 12: "2XL", 14: "3XL", 16: "4XL"},
        "UK": {4: "XXS", 6: "XS", 8: "S", 10: "M", 12: "L", 14: "XL", 16: "2XL", 18: "3XL", 20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
        "AUS": {4: "XXS", 6: "XS", 8: "S", 10: "M", 12: "L", 14: "XL", 16: "2XL", 18: "3XL", 20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
        "FR": {32: "XXS", 34: "XS", 36: "S", 38: "M", 40: "L", 42: "XL", 44: "2XL", 46: "3XL", 48: "1X", 50: "2X", 52: "2X", 54: "3X", 56: "3X", 58: "4X"},
        "ITY": {36: "XXS", 38: "XS", 40: "S", 42: "M", 44: "L", 46: "XL", 48: "2XL", 50: "3XL", 52: "1X", 54: "2X", 56: "2X", 58: "3X", 60: "3X", 62: "4X"},
    }
    return maps.get(country, {}).get(number, value)


def _clean_size_value(value):
    if not isinstance(value, str):
        return value
    if re.search(r"(?<![A-Za-z])one[\s_-]*size(?![A-Za-z])", value, re.IGNORECASE):
        return "One Size"
    text = value.split("(", 1)[0].split("（", 1)[0].strip()
    letter_sizes = (
        {"S", "M", "L", "OS", "ONESIZE", "ONE SIZE", "FREE SIZE"}
        | {"X" * count + "S" for count in range(1, 6)}
        | {"X" * count + "L" for count in range(1, 6)}
        | {f"{count}XL" for count in range(2, 11)}
    )
    compact_range = re.fullmatch(r"([A-Za-z]+)\s*\d+\s*[-–—]\s*\d+", text)
    if compact_range and compact_range.group(1).upper() in letter_sizes:
        return compact_range.group(1)
    if "/" in text:
        prefix, suffix = text.split("/", 1)
        prefix = prefix.strip()
        suffix_parts = suffix.split("/", 1)[0].replace("–", "-").replace("—", "-").replace(" ", "").split("-")
        if (prefix.upper() in letter_sizes and len(suffix_parts) in (1, 2)
                and all(part.isdigit() for part in suffix_parts)):
            text = prefix
    return _country_size_to_standard(text)


def _clean_values(values, *, size=False):
    cleaned = []
    for value in values:
        value = clean_option_value(value)
        if size:
            value = _clean_size_value(value)
        if isinstance(value, str) and not value.strip():
            continue
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


def clean_product_option_values(product):
    """返回清理颜色/尺码后的商品副本（阶段三只处理带 option_counts 的汇总记录，也兼容原始结构）。"""
    result = dict(product)
    options = product.get("options")
    if not isinstance(options, list):
        return result
    analysis = "option_counts" in product
    cleaned_options, dimensions, variant_fields = [], {}, []
    for index, entry in enumerate(options, 1):
        if not isinstance(entry, dict):
            cleaned_options.append(entry)
            continue
        prepared = dict(entry)
        if analysis:
            for name, values in entry.items():
                dimension = _dimension(name)
                if dimension is None:
                    continue
                if isinstance(values, dict):
                    mapping = {}
                    for value, image in values.items():
                        value = clean_option_value(value)
                        if dimension == "Size":
                            value = _clean_size_value(value)
                        if isinstance(value, str) and not value.strip():
                            continue
                        if value not in mapping or not mapping[value]:
                            mapping[value] = image
                    prepared[name] = mapping
                elif isinstance(values, list):
                    prepared[name] = _clean_values(values, size=dimension == "Size")
                else:
                    continue
                dimensions[dimension] = len(prepared[name])
        elif _dimension(entry.get("name")) is not None:
            dimension = _dimension(entry.get("name"))
            if isinstance(entry.get("values"), list):
                prepared["values"] = _clean_values(entry["values"], size=dimension == "Size")
            variant_fields.append((f"option{entry.get('position') or index}", dimension))
        cleaned_options.append(prepared)
    result["options"] = cleaned_options
    if analysis and isinstance(product.get("option_counts"), dict):
        counts = dict(product["option_counts"])
        for name in counts:
            dimension = _dimension(name)
            if dimension in dimensions:
                counts[name] = dimensions[dimension]
        result["option_counts"] = counts
    elif variant_fields and isinstance(product.get("variants"), list):
        variant_dimensions = dict(variant_fields)
        result["variants"] = [
            {key: (_clean_size_value(value) if variant_dimensions[key] == "Size"
                   else clean_option_value(value)) if key in variant_dimensions else value
             for key, value in variant.items()}
            if isinstance(variant, dict) else variant
            for variant in product["variants"]
        ]
    return result


# =====================================================================
# 选项组合与款式行解析
# =====================================================================

def analysis_options(product, selected_options=None, skip_options=None):
    """清洗商品选项，筛选所选维度，颜色排首位，多值 Type 改名 Style。"""
    return _analysis_options_clean(clean_product_option_values(product), selected_options, skip_options)


def _analysis_options_clean(product, selected_options=None, skip_options=None):
    options = []
    selected = None if selected_options is None else expand_selected_names(selected_options)
    skip = [n.casefold() for n in (skip_options or [])]
    for entry in product.get("options", []):
        for name, values in entry.items():
            if name.strip().casefold() == "title" and values == ["Default Title"]:
                continue
            output_name = canonical_option_name(name)
            if str(name or "").strip().casefold() == "type" and isinstance(values, list) and len(values) > 1:
                output_name = "Style"
            if selected is not None and output_name.casefold() not in selected:
                continue
            if any(n in name.casefold() for n in skip):
                continue
            options.append({"name": output_name, "values": list(values)})
    options.sort(key=lambda opt: 0 if is_color_name(opt["name"]) else 1)
    return options


def format_combo_value(value):
    return "" if value is None else str(value)


def get_sorted_options(product, skip_options=None):
    return analysis_options(product, skip_options=skip_options)


def normalize_option_limits(option_limits=None):
    """规范化维度名，非空上限必须为正整数；空值忽略。"""
    limits = {}
    for name, value in (option_limits or {}).items():
        text = "" if value is None else str(value).strip()
        if not text:
            continue
        if not text.isdecimal() or int(text) < 1:
            raise ValueError(f"{name} 上限必须为正整数，或留空")
        canonical = canonical_option_name(name).casefold()
        if canonical != "color":
            raise ValueError("option_limits 目前仅支持 Color，其他维度不能静默截断")
        limits[canonical] = int(text)
    return limits


def limit_option_values(options, option_limits=None):
    limits = normalize_option_limits(option_limits)
    return [dict(opt, values=list(opt.get("values", []))[:limits.get(opt["name"].strip().casefold())])
            for opt in options]


def build_option_combos(options):
    """各维度取值的笛卡尔积迭代器；无维度产生一个空组合，空维度不产生组合。"""
    value_groups = [[format_combo_value(value) for value in option.get("values", [])] for option in options]
    return itertools_product(*value_groups)


def product_modal_prices(product):
    return {"price": product["price"], "compare_at_price": product["compare_at_price"]}


def format_image_url(url, size="600x600"):
    """统一网址横杠，在扩展名前补 _600x600，已带后缀不重复添加，保留查询参数。"""
    if not url:
        return ""
    parsed = urlparse(normalize_url_dashes(url))
    path = parsed.path
    dot_index, slash_index = path.rfind("."), path.rfind("/")
    if dot_index > slash_index and not path[:dot_index].endswith(f"_{size}"):
        path = f"{path[:dot_index]}_{size}{path[dot_index:]}"
    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, ""))


class InvalidProductError(ValueError):
    """商品数据超出可写入范围，应跳过该商品。"""


class StylesTooLongError(InvalidProductError):
    """styles1 超过单元格长度上限，可跳过该商品。"""


def validate_product(product, allow_unconverted_currency=False):
    if not isinstance(product, dict):
        raise InvalidProductError("商品必须是字典")
    required = ("url", "title", "fennei", "body_html", "price", "compare_at_price",
                "images", "options", "option_counts")
    missing = [name for name in required if name not in product]
    if missing:
        raise InvalidProductError(f"缺少商品字段：{', '.join(missing)}")
    for name in ("url", "title", "fennei", "body_html"):
        if not isinstance(product[name], str):
            raise InvalidProductError(f"{name} 必须是字符串")
    parsed = urlparse(product["url"])
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise InvalidProductError("url 必须是 HTTP(S) 商品地址")
    if not isinstance(product["images"], list) or not all(isinstance(src, str) for src in product["images"]):
        raise InvalidProductError("images 必须是字符串列表")
    if not isinstance(product["options"], list) or not isinstance(product["option_counts"], dict):
        raise InvalidProductError("options 必须是列表，option_counts 必须是字典")
    if any(not isinstance(name, str) or not isinstance(count, int) or isinstance(count, bool) or count < 0
           for name, count in product["option_counts"].items()):
        raise InvalidProductError("option_counts 必须是非负整数计数字典")
    for entry in product["options"]:
        if not isinstance(entry, dict) or len(entry) != 1:
            raise InvalidProductError("选项条目必须是单键字典")
        name, values = next(iter(entry.items()))
        if (not isinstance(name, str) or not name.strip() or not isinstance(values, (list, dict))
                or not all(isinstance(value, str) for value in values)):
            raise InvalidProductError("选项名称或取值不合法")
        if isinstance(values, dict) and not all(isinstance(src, str) for src in values.values()):
            raise InvalidProductError("选项图片必须是字符串")
    for name in ("price", "compare_at_price"):
        try:
            number = Decimal(str(product[name]))
            valid = number.is_finite() and number >= 0
        except (InvalidOperation, ValueError):
            valid = False
        if not valid:
            raise InvalidProductError(f"{name} 必须是非负有限价格")
    currency = str(product.get("currency") or "").strip().upper()
    if currency != "USD" and not allow_unconverted_currency:
        raise InvalidProductError(f"币种为 {currency or '未知'}，未确认换成 USD，禁止直接导出数值价格")


def selected_product_combinations(product, selected_options=None, skip_options=None, option_limits=None,
                                  *, _prepared=False):
    """独立调用时清洗一次；组合使用迭代器，避免先完整展开笛卡尔积。"""
    if not _prepared:
        product = clean_product_option_values(product)
    return _selected_combinations_clean(product, selected_options, skip_options, option_limits)


def _selected_combinations_clean(product, selected_options=None, skip_options=None, option_limits=None):
    options = _analysis_options_clean(product, selected_options, skip_options)
    options = limit_option_values(options, option_limits)
    if len(options) > 3:
        raise InvalidProductError("最多支持三个商品属性；请减少所选维度或先拆分商品")
    names = [option["name"].casefold() for option in options]
    if len(names) != len(set(names)):
        raise InvalidProductError("规范化后出现重名商品属性，请先整理选项")
    if any(not option["values"] for option in options):
        raise InvalidProductError("所选商品属性没有有效取值")
    colors = next((values for entry in product.get("options", [])
                   for key, values in entry.items() if is_color_name(key)), {})
    color_index = next((i for i, opt in enumerate(options) if is_color_name(opt["name"])), None)
    color_images = {value: format_image_url(src) for value, src in colors.items()} if isinstance(colors, dict) else {}

    def entries():
        for combo in build_option_combos(options):
            image = color_images.get(combo[color_index], "") if color_index is not None else ""
            yield {"combo": combo, "image_url": image}

    return options, product_modal_prices(product), entries()


def style_image_urls(styles):
    """从带价格的款式片段中按序提取非空图片地址并去重。"""
    seen, seen_set = [], set()
    parts = style_split(str(styles or ""), "#")
    segments = parts[1:] if len(parts) > 1 else []
    for seg in segments:
        opt_text, sep, image = partition_image(seg)
        if not sep or opt_text.rfind("$") == -1 or not image or image in seen_set:
            continue
        seen.append(image)
        seen_set.add(image)
    return seen


def _build_src_links(images, style_images, gallery_image_limit=4):
    """款式图去重在前，按上限补相册图，返回井号分隔的地址串。"""
    style_images = list(dict.fromkeys(src for src in style_images if src))
    style_set = set(style_images)
    try:
        gallery_image_limit = max(0, int(gallery_image_limit))
    except (TypeError, ValueError):
        gallery_image_limit = 4
    main_images = list(dict.fromkeys(src for src in images if src and src not in style_set))[:gallery_image_limit]
    return "#".join(style_images + main_images)


def parse_product(data, selected_options=None, option_limits=None, gallery_image_limit=4,
                  allow_unconverted_currency=False, *, _prepared=False):
    """把单件商品编码为款式行；styles1 超长抛 StylesTooLongError，有颜色维度时补图上限固定 4 张。"""
    product = data.get("product", data)
    if not _prepared:
        validate_product(product, allow_unconverted_currency)
        product = clean_product_option_values(product)
    return _parse_product_clean(product, selected_options, option_limits, gallery_image_limit)


def _parse_product_clean(product, selected_options=None, option_limits=None, gallery_image_limit=4):
    options, prices, entries = selected_product_combinations(
        product, selected_options, skip_options=SKIP_OPTIONS, option_limits=option_limits, _prepared=True)
    segments, style_images = [], []
    length = len(style_escape(options[0]["name"])) + 1 if options else 0
    for entry in entries:
        parts = []
        for index, value in enumerate(entry["combo"]):
            if index:
                parts.append(style_escape(options[index]["name"]))
            parts.append(style_escape(value))
        segment = f"{'&'.join(parts)}${prices['price']}${prices['compare_at_price']}"
        if entry["image_url"]:
            segment += f"@{entry['image_url']}"
        length += len(segment) + bool(segments)
        if length > MAX_STYLES_LENGTH:
            raise StylesTooLongError(f"styles1 长度超过上限 {MAX_STYLES_LENGTH}")
        segments.append(segment)
        if entry["image_url"]:
            style_images.append(entry["image_url"])
    styles = "#".join(segments)
    if options:
        styles = f"{style_escape(options[0]['name'])}#{styles}"
    has_color = any(is_color_name(option.get("name")) for option in options)
    gallery_limit = 4 if has_color else gallery_image_limit
    gallery = list(product["images"])
    if not has_color:
        gallery.extend(src for entry in product["options"] for name, values in entry.items()
                       if is_color_name(name) and isinstance(values, dict) for src in values.values())
    return {
        "title": product["fennei"], "name": product["title"],
        "price1": prices["price"], "price2": prices["compare_at_price"],
        "styles1": styles, "styles2": "", "styles3": "",
        "src_links": _build_src_links([format_image_url(src) for src in gallery], style_images, gallery_limit),
        "link-href": normalize_url_dashes(product["url"]), "details": product["body_html"],
        "md5": product.get("md5", ""),
    }


# =====================================================================
# 颜色拆行（只拆 Color，并按上限切块）
# =====================================================================

def expand_selected_names(selected_options):
    """规范所选维度名并补齐颜色/尺码别名，返回忽略大小写的名称集合。"""
    selected = {canonical_option_name(name).casefold() for name in (selected_options or [])}
    if selected & COLOR_NAMES:
        selected |= COLOR_NAMES
    if selected & SIZE_NAMES:
        selected |= SIZE_NAMES
    if "type" in selected:
        selected.add("style")
    return selected


def select_option_names(selected_options, observed_names, include_other=False):
    """统计阶段已把多值 Type 记为 Style；此处保留实际名称，避免漏掉单值 Type。"""
    selected = list(selected_options)
    if include_other:
        primary = COLOR_NAMES | SIZE_NAMES
        chosen = {canonical_option_name(name).casefold() for name in selected}
        for name in observed_names:
            canonical = canonical_option_name(name)
            output_name = canonical
            output_key = output_name.casefold()
            if output_key and output_key not in primary and output_key not in chosen:
                selected.append(output_name)
                chosen.add(output_key)
    return selected


def chunk_values(values, limit):
    values = list(values or [])
    if not limit:
        return [values]
    return [values[i:i + limit] for i in range(0, len(values), limit)] or [[]]


def option_limit_sets(options, option_limits=None):
    """仅按颜色上限拆分选项组，其余维度保持完整；没有颜色时返回原选项组。"""
    limits = normalize_option_limits(option_limits)
    color = next((opt for opt in options if is_color_name(opt.get("name"))), None)
    others = [opt for opt in options if opt is not color]
    if color is None:
        return [list(options)]
    sets = []
    for chunk in chunk_values(color.get("values"), limits.get("color") or limits.get("colour")):
        sets.append([dict(color, name="Color", values=chunk), *[dict(opt) for opt in others]])
    return sets


def restrict_product(product, chunk, *, _prepared=False):
    """复制商品，只保留当前分组的颜色取值和对应图片映射，并重新清洗。"""
    if not _prepared:
        product = clean_product_option_values(product)
    return _restrict_product_clean(product, chunk)


def _restrict_product_clean(product, chunk):
    cloned = dict(product)
    wanted = {opt["name"]: list(opt.get("values") or []) for opt in chunk}
    color_allow = next((vals for name, vals in wanted.items() if is_color_name(name)), None)
    new_options = []
    for entry in product.get("options") or []:
        if not isinstance(entry, dict):
            new_options.append(entry)
            continue
        slim = {}
        for name, values in entry.items():
            allow = wanted.get(name)
            if allow is None and is_color_name(name):
                allow = color_allow
            if allow is None or not is_color_name(name):
                slim[name] = values
            elif isinstance(values, dict):
                slim["Color"] = {key: val for key, val in values.items() if key in allow}
            else:
                slim["Color"] = [val for val in values if val in allow]
        new_options.append(slim)
    cloned["options"] = new_options
    cloned["option_counts"] = dict(product["option_counts"])
    if color_allow is not None:
        for name in cloned["option_counts"]:
            if is_color_name(name):
                cloned["option_counts"][name] = len(color_allow)
    return cloned


def color_product_md5(product, chunk):
    """用来源商品标识和排序后的颜色值生成稳定 MD5（不受颜色顺序/价格/图片变化影响）。"""
    source = str(product.get("md5") or "").strip() or product["url"]
    colors = next(opt["values"] for opt in chunk if is_color_name(opt["name"]))
    payload = json.dumps(["color-product-v1", source, sorted(str(value) for value in colors)],
                         ensure_ascii=False, separators=(",", ":"))
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def drop_gallery_images(selected_options, options, split_by_color, color_images_only):
    """拆成多组颜色时省略相册补图；否则仅在开启纯颜色图且选中颜色时省略。"""
    if split_by_color:
        return True
    if not color_images_only:
        return False
    if not any(is_color_name(opt.get("name")) for opt in options):
        return False
    if selected_options is None:
        return True
    return bool(expand_selected_names(selected_options) & COLOR_NAMES)


def parse_product_rows(data, selected_options=None, option_limits=None, color_images_only=False,
                       output_products=None, gallery_image_limit=4, allow_unconverted_currency=False):
    """按所选维度和颜色上限生成商品行，为拆出的颜色组派生 md5 与图片列表；全部成功后才输出配套记录。"""
    product = data.get("product", data)
    validate_product(product, allow_unconverted_currency)
    product = clean_product_option_values(product)
    options = _analysis_options_clean(product, skip_options=SKIP_OPTIONS)
    if selected_options is not None:
        selected = expand_selected_names(selected_options)
        options = [opt for opt in options if opt["name"].strip().casefold() in selected]
    rows, products = [], []
    chunks = option_limit_sets(options, option_limits)
    split_by_color = len(chunks) > 1
    drop_gallery = drop_gallery_images(selected_options, options, split_by_color, color_images_only)
    for chunk in chunks:
        sliced = restrict_product(product, chunk, _prepared=True)
        if split_by_color:
            sliced["md5"] = color_product_md5(product, chunk)
        row = parse_product(sliced, selected_options=selected_options,
                            gallery_image_limit=gallery_image_limit, _prepared=True)
        if drop_gallery:
            sliced["images"] = style_image_urls(row["styles1"])
            row["src_links"] = "#".join(sliced["images"])
        rows.append(row)
        products.append(sliced)
    if output_products is not None:
        output_products.extend(products)
    return rows


# =====================================================================
# 读取汇总 JSON 与导出
# =====================================================================

def iter_products(json_file, failures=None, allow_unconverted_currency=False):
    """读取单个域名汇总 JSON，逐条产出来源文件与商品字典；结构非法抛 ValueError。"""
    try:
        with open(json_file, encoding="utf-8") as fh:
            data = json.load(fh)
        products = data if isinstance(data, list) else [data]
        result = []
        for index, item in enumerate(products, 1):
            try:
                prod = item.get("product", item) if isinstance(item, dict) else item
                validate_product(prod, allow_unconverted_currency)
            except InvalidProductError as exc:
                if failures is None:
                    raise
                failures.append(f"{os.path.basename(json_file)} 第 {index} 条：{exc}")
            else:
                result.append(prod)
        return result
    except Exception as exc:
        raise ValueError(f"读取商品 JSON 失败：{json_file}: {exc}") from exc


def domain_files(data_dir):
    if not os.path.isdir(data_dir):
        return []
    return [(name[:-5], os.path.join(data_dir, name))
            for name in sorted(os.listdir(data_dir))
            if name.lower().endswith(".json") and os.path.isfile(os.path.join(data_dir, name))]


def build_rows(json_file, selected_options, option_limits, color_images_only,
               gallery_image_limit, failures, allow_unconverted_currency=False):
    """返回 (行列表, 跳过商品数, 配套切片商品列表, 文件内商品数)。"""
    rejected = []
    inputs = iter_products(json_file, rejected, allow_unconverted_currency)
    failures.extend(rejected)
    rows, products, invalid, total = [], [], len(rejected), len(rejected)
    for prod in inputs:
        total += 1
        url = prod.get("url", "")
        try:
            rows.extend(parse_product_rows(
                {"product": prod}, selected_options=selected_options, option_limits=option_limits,
                color_images_only=color_images_only, output_products=products,
                gallery_image_limit=gallery_image_limit,
                allow_unconverted_currency=allow_unconverted_currency))
        except InvalidProductError as exc:
            invalid += 1
            failures.append(f"{os.path.basename(json_file)}：{prod.get('title', '')} | {url} | {exc}")
            log(f"[跳过商品] {prod.get('title', '')} | {url} | {exc}")
    return rows, invalid, products, total


def stat_options(data_dir, allow_unconverted_currency=False):
    """统计各维度出现商品数、取值总数与组合分布；读不了的文件只提示，由导出循环记失败。"""
    opt_count, opt_total, combos = {}, {}, {}
    for _, path in domain_files(data_dir):
        try:
            rejected = []
            products = iter_products(path, rejected, allow_unconverted_currency)
        except ValueError as exc:
            log(f"警告：跳过统计 {os.path.basename(path)}（{exc}）")
            continue
        for prod in products:
            options = get_sorted_options(prod, skip_options=SKIP_OPTIONS)
            key = tuple(opt.get("name", "") for opt in options)
            combos[key] = combos.get(key, 0) + 1
            for opt in options:
                name = opt.get("name", "")
                opt_count[name] = opt_count.get(name, 0) + 1
                opt_total[name] = opt_total.get(name, 0) + len(opt.get("values", []))
    return opt_count, opt_total, combos


# =====================================================================
# 控制台输入与入口
# =====================================================================

def read_block(prompt):
    print(prompt, flush=True)
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line.strip():
            break
        lines.append(line)
    return "\n".join(lines)


def ask_project():
    default = os.path.dirname(os.path.abspath(__file__))
    try:
        raw = input(f"请输入项目路径（直接回车使用 {default}）：").strip().strip('"').strip("'")
    except EOFError:
        raw = ""
    path = os.path.abspath(raw or default)
    if os.path.isfile(path):
        raise ValueError(f"路径是文件而不是目录：{path}")
    if os.path.basename(path).lower() == "json":
        return os.path.dirname(path), path
    return path, os.path.join(path, "Json")


def parse_options(text, defaults):
    raw = (text or "").strip()
    if not raw:
        return dict(defaults)
    for loader in (ast.literal_eval, json.loads):
        try:
            parsed = loader(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            options = dict(defaults)
            options.update(parsed)
            return options
    raise ValueError("选项不是合法的字典格式")


def normalize_options(options):
    result = dict(DEFAULT_OPTIONS)
    unknown = set(options or {}) - set(DEFAULT_OPTIONS)
    if unknown:
        raise ValueError(f"未知选项：{', '.join(sorted(unknown))}")
    result.update(options or {})
    selected = result.get("options", ["Color", "Size"])
    if not isinstance(selected, (list, tuple)) or not all(isinstance(n, str) for n in selected):
        raise ValueError("options 必须是维度名称列表，如 ['Color', 'Size']")
    result["options"] = list(selected)
    for key in ("include_other_options", "color_images_only", "allow_unconverted_currency"):
        if not isinstance(result[key], bool):
            raise ValueError(f"{key} 必须是 true/false，而不是字符串或数字")
    limit = result.get("gallery_image_limit", 4)
    if isinstance(limit, bool):
        raise ValueError("无颜色补图数必须是 0 或更大的整数")
    if isinstance(limit, int):
        pass
    elif isinstance(limit, str) and limit.strip().isdecimal():
        limit = int(limit.strip())
    else:
        raise ValueError("无颜色补图数必须是 0 或更大的整数")
    if limit < 0:
        raise ValueError("无颜色补图数必须是 0 或更大的整数")
    result["gallery_image_limit"] = limit
    limits = result.get("option_limits") or {}
    if not isinstance(limits, dict):
        raise ValueError("option_limits 必须是字典，如 {'Color': ''}")
    result["option_limits"] = normalize_option_limits(limits)
    return result


def main():
    try:
        project, json_dir = ask_project()
    except (ValueError, OSError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    try:
        raw_text = read_block('请输入选项字典（可空，直接回车使用默认；如 {"options": ["Color", "Size"], "gallery_image_limit": 4}）：')
        options = normalize_options(parse_options(raw_text, DEFAULT_OPTIONS))
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2

    source = os.path.join(json_dir, "Data Analysis")
    output = os.path.join(project, "CSV")
    if not domain_files(source):
        print(f"错误：Data Analysis 目录没有汇总 JSON，请先运行 collect_products.py：{source}", file=sys.stderr)
        return 2

    log(f"项目目录: {project}")
    log(f"选项: {options}")
    selected = options["options"]
    limits = options["option_limits"]
    if limits:
        log(f"属性上限（每行最多 N 个，多余拆行）：{limits}")
    if options["color_images_only"]:
        log("拆色不补相册：src_links 只保留本件颜色图")
    try:
        os.makedirs(output, exist_ok=True)
        write_manifest(output, "running", [])
    except OSError as exc:
        print(f"错误：无法准备导出目录或本轮产物清单：{exc}", file=sys.stderr)
        return 1
    try:
        counts, totals, combos = stat_options(source, options["allow_unconverted_currency"])
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    log(f"维度统计（出现商品数 / 取值总数）：{ {name: (counts[name], totals[name]) for name in counts} }")
    selected = select_option_names(selected, (name for name, total in totals.items() if total > 0),
                                   include_other=options["include_other_options"])
    if options["include_other_options"]:
        log(f"其他维度参与组合，本轮选项：{selected}")
    log(f"共 {sum(combos.values())} 个商品，将按维度导出：{selected}")

    exported, failures, generated = 0, [], []
    groups = domain_files(source)
    for index, (domain, path) in enumerate(groups, 1):
        try:
            rows, skipped, products, total = build_rows(
                path, selected, limits, options["color_images_only"],
                options["gallery_image_limit"], failures, options["allow_unconverted_currency"])
            csv_target = os.path.join(output, f"{domain}_style.csv")
            json_target = csv_target[:-4] + ".json"

            write_output_pair(csv_target, json_target, rows, products)
            generated.append(os.path.basename(csv_target))
            if not rows:
                log(f"本轮没有有效商品，已写入空结果，防止误用旧输出：{domain}（{total} 个商品）")
                continue
            exported += 1
            log(f"[{index}/{len(groups)}] {domain}：{len(rows)} 行（{len(products)} 条商品），跳过 {skipped} 个 → {csv_target}")
        except Exception as exc:
            failures.append(f"{domain}：{exc}")
            log(f"导出失败，跳过 {domain}：{exc}")

    fail_path = os.path.join(output, "_stage03_failures.txt")
    try:
        write_manifest(output, "complete", generated)
    except OSError as exc:
        print(f"错误：未能提交本轮产物清单，后续定价已被保护性阻止：{exc}", file=sys.stderr)
        return 1
    if failures:
        replace_file(fail_path, lambda tmp: Path(tmp).write_text("\n".join(failures), encoding="utf-8"), ".txt")
        for item in failures:
            log(f"警告: {item}")
        log(f"失败清单: {fail_path}")
    elif os.path.exists(fail_path):
        try:
            os.remove(fail_path)
        except OSError:
            pass

    log(f"导出完成: {exported} 个域名 CSV；失败/跳过记录 {len(failures)} 条")
    if failures:
        return 3 if exported else 1
    if not exported:
        print("错误：没有可导出的商品", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
