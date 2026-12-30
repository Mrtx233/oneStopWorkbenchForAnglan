"""价格与导出（V3 独立脚本，无 GUI）：对应 V2 阶段 04，合并款式表→原价修正→尺码梯度定价→WooCommerce CSV。

用法:
    python export_prices.py

运行后在控制台依次输入两项:
    1) 项目路径（直接回车默认脚本同目录；读取 <路径>/CSV/*_style.csv）
    2) 规则字典（可空，直接回车使用默认；可只写要改的键）:
       {
         "make_raw_prices": false,      # 是否输出原价表（划线价低于售价时修正为售价）
         "match_prices": true,          # 是否按尺码匹配价格库
         "price_spread_percent": 30,    # 同款总价差上限（%），0～100
         "window_lower": 0.75,          # 候选窗口下界（× 参考价）
         "window_upper": 1.25           # 候选窗口上界（× 参考价）
       }

输出（<项目>/ 下，V2 同名目录；<名> = <项目名>_合并）:
    合并/<名>.csv
    原价/<名>_原价.csv + wp-<名>_原价.csv                           （仅 make_raw_prices）
    价格匹配/<名>_价格匹配.csv + wp-<名>_价格匹配.csv + <名>_未匹配到的价格.csv（仅 match_prices）
    合并/wp-<名>.csv                                               （两项都关时）

退出码: 0 成功；2 输入/规则错误；1 执行失败。
"""
import ast
import csv
import hashlib
import json
import math
import os
import re
import string
import sys
import tempfile
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path

import pandas as pd

MERGED_DIR = "合并"
RAW_DIR = "原价"
MATCH_DIR = "价格匹配"

DEFAULT_OPTIONS = {
    "make_raw_prices": False,
    "match_prices": True,
    "price_spread_percent": 30,
    "window_lower": 0.75,
    "window_upper": 1.25,
}


def log(message=""):
    print(message, flush=True)


# =====================================================================
# 原子写、URL、款式编码
# =====================================================================

def replace_file(target, writer, suffix):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=suffix, dir=target.parent)
    os.close(fd)
    try:
        writer(temporary)
        for attempt in range(5):
            try:
                os.replace(temporary, target)
                return target
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
    return target


def save_csv(frame, path):
    replace_file(path, lambda tmp: frame.to_csv(tmp, index=False, encoding="utf-8-sig"), ".csv")


def normalize_url_dashes(url):
    dashes = "\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\u2e3a\u2e3b\ufe58\ufe63\uff0d"
    table = str.maketrans({ch: "-" for ch in dashes})
    return str(url or "").strip().translate(table)


RESERVED = "\\&#@"


def style_escape(value):
    text = "" if value is None else str(value)
    return "".join("\\" + ch if ch in RESERVED else ch for ch in text)


def style_unescape(text):
    result, index = [], 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in RESERVED:
            index += 1
        result.append(text[index])
        index += 1
    return "".join(result)


def style_split(text, separator):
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
    parts = style_split(segment, "@")
    return (parts[0], "@", "@".join(parts[1:])) if len(parts) > 1 else (segment, "", "")


def decode_segment(segment):
    text, _, image = partition_image(segment)
    parts = text.rsplit("$", 2)
    options, sale, compare = parts if len(parts) == 3 else (text, "", "")
    values = [style_unescape(v) for v in style_split(options, "&")] if options else []
    return values, sale, compare, image


def encode_segment(values, sale, compare, image=""):
    segment = f"{'&'.join(style_escape(v) for v in values)}${sale}${compare}"
    return f"{segment}@{image}" if image else segment


# =====================================================================
# 定价配置
# =====================================================================

price_library = [
    8.99, 9.01, 9.31, 9.33, 9.37, 9.63, 9.71, 9.72, 9.84, 9.86, 9.95, 9.99,
    10.03, 10.05, 10.11, 10.13, 10.15, 10.35, 10.36, 10.38, 10.54, 10.63, 10.64, 10.66,
    10.71, 10.78, 10.83, 10.94, 10.95, 10.99, 11.22, 11.36, 11.48, 11.65, 11.87, 11.95,
    11.99, 12.22, 12.25, 12.36, 12.41, 12.87, 12.92, 12.95, 12.99, 13.02, 13.13, 13.14,
    13.47, 13.69, 13.95, 13.99, 14.25, 14.32, 14.62, 14.83, 14.91, 14.95, 14.99, 15.31,
    15.52, 15.78, 15.95, 15.99, 16.34, 16.53, 16.66, 16.77, 16.95, 16.99, 17.11, 17.34,
    17.57, 17.95, 17.99, 18.62, 18.81, 18.84, 18.95, 18.99, 19.04, 19.25, 19.95, 19.99,
    20.14, 20.19, 20.34, 20.68, 20.74, 20.95, 20.99, 21.3, 21.47, 21.74, 21.95, 21.99,
    22.31, 22.34, 22.81, 22.95, 22.99, 23.14, 23.32, 23.95, 23.99, 24.22, 24.46, 24.63,
    24.95, 24.99, 25.37, 25.95, 25.99, 26.18, 26.34, 26.95, 26.99, 27.31, 27.54, 27.95,
    27.99, 28.11, 28.95, 28.99, 29, 29.31, 29.95, 29.99, 30.54, 30.95, 30.99, 31.26,
    31.52, 31.95, 31.99, 32.14, 32.24, 32.95, 32.99, 33.62, 33.84, 33.95, 33.99, 34.18,
    34.62, 34.95, 34.99, 35, 35.14, 35.33, 35.95, 35.99, 36.47, 36.95, 36.99, 37.21,
    37.95, 37.99, 38.14, 38.52, 38.95, 38.99, 39, 39.54, 39.95, 39.99, 40.02, 40.15,
    40.95, 40.99, 41.32, 41.95, 41.99, 42.51, 42.95, 42.99, 43.16, 43.95, 43.99, 44.82,
    44.95, 44.99, 45.17, 45.95, 45.99, 46.57, 47.82, 48.36, 49, 49.31, 50.03, 50.13,
    50.81, 55, 59, 60, 65, 69, 75, 79, 85, 89, 90, 95, 99, 105, 109, 115, 119,
    125, 129, 135, 145, 155, 169, 179, 189, 199, 209, 219, 229, 239, 259, 299,
    319, 349, 369, 399, 459, 499, 519, 599,
]
price_library_sorted = sorted(price_library)


@dataclass(frozen=True)
class PriceRules:
    spread_percent: Decimal
    window_lower: Decimal
    window_upper: Decimal

    @property
    def max_ratio(self):
        return Decimal("1") + self.spread_percent / 100


def resolve_rules(spread_percent=None, window_lower=None, window_upper=None):
    """补齐默认值并校验：价差 0～100，窗口 0 < 下界 ≤ 上界。"""
    try:
        spread = Decimal(str(DEFAULT_OPTIONS["price_spread_percent"] if spread_percent is None else spread_percent))
    except (InvalidOperation, ValueError):
        raise ValueError("同款总价差必须是 0～100 的百分比") from None
    if not spread.is_finite() or not 0 <= spread <= 100:
        raise ValueError("同款总价差必须是 0～100 的百分比")
    try:
        lower = Decimal(str(DEFAULT_OPTIONS["window_lower"] if window_lower is None else window_lower))
        upper = Decimal(str(DEFAULT_OPTIONS["window_upper"] if window_upper is None else window_upper))
    except (InvalidOperation, ValueError):
        raise ValueError("候选窗口必须是小数（如 0.75 和 1.25）") from None
    if not (lower.is_finite() and upper.is_finite()) or not 0 < lower <= upper:
        raise ValueError("候选窗口必须满足 0 < 下界 ≤ 上界（如 0.75 ~ 1.25）")
    return PriceRules(spread, lower, upper)


# =====================================================================
# 表格读写与款式解析
# =====================================================================

REQUIRED_COLUMNS = ("title", "name", "price1", "price2", "details", "src_links", "styles1")


def read_style_csv(path):
    """读取款式表并校验导出所需列（全按字符串读取，空串保持空串）。"""
    try:
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError as exc:
        raise ValueError(f"款式表没有表头：{path}") from exc
    missing = [name for name in REQUIRED_COLUMNS if name not in frame.columns]
    if missing:
        raise ValueError(f"款式表 {path} 缺少必要列：{', '.join(missing)}")
    return frame


def to_float(value):
    """转有限浮点数，无法解析或非有限返回 None。"""
    try:
        amount = float(value)
        return amount if math.isfinite(amount) else None
    except (ValueError, TypeError):
        return None


def style_parts(raw):
    """所有款式读取路径统一兼容空值和 $售价$划线价 的简单商品格式。"""
    if pd.isna(raw):
        return [""]
    text = str(raw).strip()
    if text.startswith("$"):
        text = "#" + text
    return style_split(text, "#")


def parse_styles(raw):
    """解码 styles1 → (首选项名, 变体列表)，划线价低于售价时调至售价。"""
    if pd.isna(raw) or str(raw).strip() == "":
        return None, []
    segments = style_parts(raw)
    option1_name = style_unescape(segments[0])
    variants = []
    for segment in segments[1:]:
        if len(partition_image(segment)[0].rsplit("$", 2)) != 3:
            raise ValueError("款式片段缺少价格分隔符")
        values, sale, compare, image = decode_segment(segment)
        if len(values) > 5:
            raise ValueError("最多支持三个商品属性，禁止静默丢弃后续属性")
        if values and len(values) % 2 != 1:
            raise ValueError("款式属性必须为首属性值及后续属性名/值配对")
        p1, p2 = to_float(sale), to_float(compare)
        if p1 is not None and p2 is not None and p2 < p1:
            p2 = p1
        variants.append({"option_values": values, "price1": p1, "price2": p2,
                         "image": image})
    if not variants:
        raise ValueError("款式没有可解析的价格片段")
    return option1_name, variants


def fix_styles(raw):
    """仅重写划线价低于售价的变体，返回 (修正后的 styles1, 修正数量)。"""
    if pd.isna(raw) or str(raw).strip() == "":
        return raw, 0
    segments = style_parts(raw)
    fixed, count = [segments[0]], 0
    for segment in segments[1:]:
        values, sale, compare, image = decode_segment(segment)
        p1, p2 = to_float(sale), to_float(compare)
        if p1 is not None and p2 is not None and p2 < p1:
            fixed.append(encode_segment(values, p1, p1, image))
            count += 1
        else:
            fixed.append(segment)
    result = "#".join(fixed)
    return (result[1:] if str(raw).strip().startswith("$") else result), count


# =====================================================================
# 第一步：合并
# =====================================================================

@dataclass(frozen=True)
class OutputPaths:
    merged: Path
    raw: Path
    matched: Path
    unused: Path


def is_style_table(name):
    """判断文件名是否为可合并的款式表（跳过 ~$、. 开头与 wp- 导出文件）。"""
    lowered = name.casefold()
    return (lowered.endswith("_style.csv")
            and not lowered.startswith(("~$", ".", "wp-")))


def style_tables(source_dir):
    """列出目录首层可合并的 *_style.csv（按名称排序）。"""
    folder = Path(source_dir)
    if not folder.is_dir():
        return []
    manifest = folder / "_stage03_manifest.json"
    if manifest.exists():
        try:
            record = json.loads(manifest.read_text(encoding="utf-8"))
            if (not isinstance(record, dict) or record.get("version") != 1
                    or record.get("status") != "complete" or not isinstance(record.get("files"), list)):
                raise ValueError("阶段三尚未完整结束或产物清单格式错误")
            files = record["files"]
            if any(not isinstance(name, str) or Path(name).name != name
                   or "/" in name or "\\" in name or not is_style_table(name) for name in files):
                raise ValueError("清单包含非法文件名")
            tables = [folder / name for name in dict.fromkeys(files)]
            if any(not path.is_file() for path in tables):
                raise ValueError("清单中的输出文件缺失")
            return sorted(tables)
        except (ValueError, OSError) as exc:
            raise ValueError(f"无法安全读取本轮款式表清单：{manifest}（{exc}）") from exc
    return sorted(path for path in folder.iterdir() if path.is_file() and is_style_table(path.name))


def collect_tables(source_dir):
    """取目录首层 *_style.csv，没有可用表时报错。"""
    tables = style_tables(source_dir)
    if not tables:
        raise ValueError(f"{source_dir} 首层没有可合并的 *_style.csv")
    return tables


def _ensure_link_md5(df):
    """原地补齐缺失的 md5：优先 link-href，缺该列时取 src_links 首个非空地址。"""
    if "md5" not in df.columns:
        df["md5"] = ""

    def url_md5(link):
        link = (link or "").strip()
        return hashlib.md5(link.encode("utf-8")).hexdigest() if link else ""

    filled = 0
    for i in range(len(df)):
        if str(df.at[i, "md5"] or "").strip():
            continue
        raw_link = ""
        if "link-href" in df.columns:
            raw_link = str(df.at[i, "link-href"] or "").strip()
        if not raw_link and "src_links" in df.columns:
            raw_link = next((seg.strip() for seg in str(df.at[i, "src_links"] or "").split("#") if seg.strip()), "")
        df.at[i, "md5"] = url_md5(raw_link)
        if not df.at[i, "md5"]:
            raise ValueError(f"第 {i + 2} 行缺少 md5、商品链接和图片，无法生成稳定 SKU")
        if df.at[i, "md5"]:
            filled += 1
    if filled:
        log(f"  已为 {filled} 行补齐链接 md5")
    return df


def merge_tables(source_dir, paths):
    """逐表读取、补齐 md5 后合并写入合并表，返回合并后的 DataFrame。"""
    log(f"合并款式表：{source_dir}")
    frames = []
    for table in collect_tables(source_dir):
        part = read_style_csv(table)
        log(f"  {table.name}: {len(part)} 行")
        frames.append(_ensure_link_md5(part))
    df = pd.concat(frames, ignore_index=True).fillna("")
    if df.empty:
        raise ValueError("本轮款式表没有有效商品行")
    if df["md5"].duplicated().any():
        raise ValueError("输入款式表存在重复商品 md5，请先处理重复商品，避免 SKU 身份冲突")
    for column in ("price1", "price2"):
        df[column] = df[column].astype(object)
    save_csv(df, paths.merged)
    log(f"{len(frames)} 张表 → {len(df)} 行，已保存合并表：{paths.merged}")
    return df


# =====================================================================
# 第二步：原价修正
# =====================================================================

def fix_prices(data, raw_path):
    """副本中把低于售价的划线价（行与 styles1 内嵌）修正为售价，写原价表并返回副本。"""
    df = data.copy(deep=True)
    log("#" * 110)
    log("第一步：原价修正（D < C → D = C；内嵌价 p2 < p1 → p2 = p1）")
    log("#" * 110)
    cd_fixed = seg_fixed = 0
    for row_idx, row in df.iterrows():
        c, d = to_float(row.get("price1")), to_float(row.get("price2"))
        if c is not None and d is not None and d < c:
            df.at[row_idx, "price2"] = c
            cd_fixed += 1
        fixed_raw, n = fix_styles(row.get("styles1"))
        if n:
            df.at[row_idx, "styles1"] = fixed_raw
            seg_fixed += n
    log(f"\nC/D 修正行数: {cd_fixed}    styles1 内嵌修正变体数: {seg_fixed}")
    save_csv(df, raw_path)
    log(f"已保存: {raw_path}")
    return df


# =====================================================================
# 第三步：尺码梯度定价
# =====================================================================

def variant_size(option1_name, variant):
    """从首选项或后续名值对提取尺码，统一常见别名，找不到返回空串。"""
    values = variant["option_values"]
    if str(option1_name).strip().casefold() in ("size", "sizes"):
        value = values[0] if values else ""
    else:
        value = next((values[i + 1] for i in range(1, len(values) - 1, 2)
                      if values[i].strip().casefold() in ("size", "sizes")), "")
    value = value.strip().upper().replace(" ", "").replace("-", "")
    aliases = {"XSMALL": "XS", "SMALL": "S", "MEDIUM": "M", "LARGE": "L",
               "XLARGE": "XL", "XXL": "2XL", "XXXL": "3XL", "XXXXL": "4XL",
               "XXSMALL": "XXS", "XXLARGE": "2XL", "XXXLARGE": "3XL", "XXXXLARGE": "4XL"}
    return aliases.get(value, value)


def size_sort_key(size):
    """标准字母尺码 → 数字尺码 → 其他文本 的顺序键。"""
    standard = ["XXS", "XS", "S", "M", "L", "XL"]
    if size in standard:
        return (0, standard.index(size))
    plus = re.fullmatch(r"(\d+)XL", size)
    if plus:
        return (0, 4 + int(plus.group(1)))
    if re.fullmatch(r"\d+(?:\.\d+)?", size):
        return (1, float(size))
    return (2, size)


def spread_prices(points, count):
    """截取档位，不足时重复最后一档，无可用档位返回空列表。"""
    if not points or count <= 0:
        return []
    if len(points) >= count:
        return points[:count]
    return points + [points[-1]] * (count - len(points))


def row_original(row):
    """优先取正数采集划线价，其次正数采集售价，均无效返回 None。"""
    for name in ("采集划线价", "采集售价"):
        value = to_float(row.get(name))
        if value is not None and value > 0:
            return value
    return None


def cents(value):
    return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _library():
    values = set()
    for raw in price_library_sorted:
        value = to_float(raw)
        if value is None or value <= 0 or cents(value) <= 0:
            raise ValueError(f"价格库包含无效金额：{raw}")
        values.add(cents(value))
    values = sorted(values)
    if not values:
        raise ValueError("价格库没有有效的正数价格")
    return values


def _variants(raw):
    """解析 styles1；为空款式时给一个无选项的占位变体，兼容仅含价格的旧格式。"""
    if pd.isna(raw) or str(raw).strip() == "":
        return "", [{"option_values": [], "price1": None, "price2": None, "image": ""}]
    return parse_styles(raw)


def rewrite_styles(name, variants, prices, compare):
    return "#".join([style_escape(name)] + [
        encode_segment(variant["option_values"], f"{price:.2f}",
                       "" if compare == "" else f"{compare:.2f}", variant["image"])
        for variant, price in zip(variants, prices)
    ])


def match_prices(data, output_path, rules, source_data):
    """按采集价格与候选窗口分配库价，写出匹配表并返回 (匹配表, 已用价格集合)。"""
    max_ratio, lower, upper = rules.max_ratio, rules.window_lower, rules.window_upper
    df = data.copy(deep=True).reset_index(drop=True)
    source = source_data.reset_index(drop=True)
    if len(source) != len(df):
        raise ValueError("原始价格与匹配数据行数不一致")
    for column in ("price1", "price2"):
        df[column] = df[column].astype(object)
    df["styles1"] = df["styles1"].astype(object)
    for saved, column in (("采集售价", "price1"), ("采集划线价", "price2"), ("采集款式", "styles1")):
        df[saved] = source[saved] if saved in source else source[column]
    df["定价参考价"] = None
    df["定价状态"] = "未匹配"
    library = _library()
    log(f"尺码梯度定价：以划线价为参考，候选窗口 = 划线价 × [{lower}, {upper}]；"
        f"最高价 ≤ 最低价 × {max_ratio}；库价全局去重不重复")
    counts = {"低价": 0, "已匹配": 0, "原价": 0, "未匹配": 0}
    used_prices = set()

    def log_result(idx, row, status, reason):
        counts[status] = counts.get(status, 0) + 1
        log(f"定价行 {idx + 2} | {row.get('name', '')} | {status} | {reason}")

    # 低价商品（采集售价 < 8.99）按售价升序循环使用 8.99～19.99 库价，无划线折扣。
    low_library = [price for price in library if 899 <= price <= 1999]
    if not low_library:
        raise ValueError("价格库没有 8.99～19.99 范围内的可用价格")
    low_rows = []
    for idx, row in df.iterrows():
        sale = to_float(row["采集售价"])
        if sale is not None and Decimal(str(sale)) < Decimal("8.99"):
            low_rows.append((sale, idx))
    low_done = set()
    for rank, (_, idx) in enumerate(sorted(low_rows)):
        low_done.add(idx)
        row = df.loc[idx]
        price = low_library[rank % len(low_library)] / 100
        try:
            name, variants = _variants(df.at[idx, "styles1"])
        except ValueError as exc:
            log_result(idx, row, "未匹配", str(exc))
            continue
        if to_float(row["采集售价"]) < 0:
            log_result(idx, row, "未匹配", "采集售价不能为负数")
            continue
        df.at[idx, "styles1"] = rewrite_styles(name, variants, [price] * len(variants), "")
        df.at[idx, "price1"] = price
        df.at[idx, "price2"] = ""
        df.at[idx, "定价状态"] = "低价"
        used_prices.add(cents(price))
        log_result(idx, row, "低价", f"采集售价低于 8.99，按售价升序赋值 {price:.2f} 为原价，无划线折扣")

    def ref_of(i):
        return row_original({"采集售价": df.at[i, "采集售价"], "采集划线价": df.at[i, "采集划线价"]})

    ordered = sorted((idx for idx in df.index if idx not in low_done),
                     key=lambda i: (ref_of(i) is None, -(ref_of(i) or 0)))
    for idx in ordered:
        row = df.loc[idx]
        reference = row_original({"采集售价": row["采集售价"], "采集划线价": row["采集划线价"]})
        try:
            name, variants = _variants(row.get("styles1"))
        except ValueError as exc:
            log_result(idx, row, "未匹配", str(exc))
            continue
        df.at[idx, "定价参考价"] = reference
        if reference is None:
            log_result(idx, row, "未匹配", "采集售价和划线价均无有效正数")
            continue
        sale_orig, compare_orig = to_float(row["采集售价"]), to_float(row["采集划线价"])
        if (sale_orig is not None and compare_orig is not None
                and compare_orig > 0 and sale_orig < compare_orig * 0.5):
            used_prices.add(cents(sale_orig))
            log_result(idx, row, "未匹配", "售价低于划线价五折，保持原样不匹配")
            continue
        if not variants:
            log_result(idx, row, "未匹配", "款式格式无法解析，请修正数据")
            continue
        sizes = sorted({variant_size(name, v) for v in variants}, key=size_sort_key)
        has_size = any(str(size).strip() for size in sizes)
        lower_cents = int((Decimal(str(reference)) * lower * 100).to_integral_value(rounding=ROUND_HALF_UP))
        upper_cents = int((Decimal(str(reference)) * upper * 100).to_integral_value(rounding=ROUND_HALF_UP))
        candidates = [p for p in library if lower_cents <= p <= upper_cents and p not in used_prices]
        if candidates:
            cap_cents = int((Decimal(candidates[0]) * max_ratio).to_integral_value(rounding=ROUND_DOWN))
            trimmed = [p for p in candidates if p <= cap_cents]
            if len(trimmed) != len(candidates) and len(trimmed) <= len(sizes):
                log(f"定价行 {idx + 2} | 价差上限 {rules.spread_percent}%：候选 {len(candidates)} 档"
                    f"收窄为 {len(trimmed)} 档（剔除 > {cap_cents / 100:.2f}），档数因此减少")
            candidates = trimmed
        if not candidates:
            df.at[idx, "price1"] = reference
            df.at[idx, "price2"] = ""
            df.at[idx, "styles1"] = rewrite_styles(name, variants, [reference] * len(variants), "")
            df.at[idx, "定价状态"] = "未匹配"
            log_result(idx, row, "未匹配", f"窗口内无未用库价，保持 Regular={reference:.2f}、Sale 空")
            continue
        if not has_size:
            price = candidates[0] / 100
            df.at[idx, "price1"] = price
            df.at[idx, "price2"] = price
            df.at[idx, "styles1"] = rewrite_styles(name, variants, [price] * len(variants), price)
            df.at[idx, "定价状态"] = "原价"
            used_prices.add(cents(price))
            log_result(idx, row, "原价", f"无尺码，划线价 {reference:.2f} 窗口内取未用库价 {price:.2f}")
            continue
        points = [p / 100 for p in candidates]
        if len(points) > len(sizes):
            points = points[1:len(sizes) + 1]
        elif len(sizes) > len(points):
            points = spread_prices(points, len(sizes))
        size_prices = dict(zip(sizes, points))
        low_v, high_v = points[0], points[-1]
        df.at[idx, "price1"] = low_v
        df.at[idx, "price2"] = high_v
        df.at[idx, "styles1"] = rewrite_styles(
            name, variants, [size_prices[variant_size(name, variant)] for variant in variants], high_v)
        df.at[idx, "定价状态"] = "已匹配"
        used_prices.update(cents(p) for p in points)
        log_result(idx, row, "已匹配",
                   f"{len(sizes)} 个尺码 / {len(set(points))} 档；售价 {low_v:.2f}～{high_v:.2f}；"
                   f"同款价差 {(high_v / low_v - 1) * 100:.2f}%")
    save_csv(df, output_path)
    log(f"尺码梯度定价完成：已处理 {sum(counts.values())}/{len(df)} 条；"
        f"低价 {counts['低价']}，已匹配 {counts['已匹配']}，保留原价 {counts['原价']}，"
        f"未匹配 {counts['未匹配']}；分配库价 {len(used_prices)}/{len(library)}；已保存 {output_path}")
    return df, {p / 100 for p in used_prices}


def write_unused_prices(used_prices, unused_path):
    """价格库中本轮未用到的金额按分排除后写入 CSV。"""
    used_cents = {cents(p) for p in used_prices}
    unused = [p for p in price_library_sorted if cents(p) not in used_cents]
    replace_file(unused_path,
                 lambda tmp: pd.DataFrame({"未匹配价格": unused}).to_csv(tmp, index=False, encoding="utf-8-sig"),
                 ".csv")
    log("")
    log("#" * 110)
    log(f"第三步：未匹配到的价格（价格库 {len(price_library_sorted)} 个，用到 {len(used_prices)} 个，未用 {len(unused)} 个）")
    log("#" * 110)
    log(f"已保存: {unused_path}")
    return unused_path


# =====================================================================
# 第四步：WooCommerce 导出
# =====================================================================

_SKU_ALPHABET = string.digits + string.ascii_uppercase
WP_HEADER = [
    "Type", "SKU", "Name", "Published", "Visibility in catalog", "Description",
    "In stock?", "Stock", "Sale price", "Regular price", "Categories", "Images",
    "Parent", "Position", "Attribute 1 name", "Attribute 1 value(s)",
    "Attribute 1 visible", "Attribute 1 global", "Attribute 2 name",
    "Attribute 2 value(s)", "Attribute 2 visible", "Attribute 2 global",
    "Attribute 3 name", "Attribute 3 value(s)", "Attribute 3 visible", "Attribute 3 global",
]


def deterministic_parent_sku(product_md5, used_skus):
    """按 md5 生成 SKU + 8 位数字编号，冲突时递增计数重算。"""
    counter = 0
    while True:
        digest = hashlib.md5(f"{product_md5 or ''}:{counter}".encode("utf-8")).hexdigest()
        digits = "".join(c for c in digest if c.isdigit())
        if len(digits) < 8:
            digits = (digits + "0" * 8)[:8]
        sku = f"SKU{digits[:8]}"
        if sku not in used_skus:
            used_skus.add(sku)
            return sku
        counter += 1


def deterministic_variant_sku(product_md5, variant_key):
    """按商品标识和属性内容生成 SKU，不受变体排列顺序影响。"""
    payload = json.dumps(["variant-v2", product_md5, variant_key], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.md5(payload.encode("utf-8")).hexdigest()
    n = int(digest, 16)
    chars = [string.digits[n % 9 + 1]]
    n //= 9
    for _ in range(14):
        chars.append(_SKU_ALPHABET[n % 36])
        n //= 36
    code = "".join(chars)
    return f"{code[0:5]}-{code[5:10]}-{code[10:15]}"


def _dedup_variant_sku(product_md5, variant_key, used_skus):
    counter = 0
    sku = deterministic_variant_sku(product_md5, variant_key)
    while sku in used_skus:
        counter += 1
        sku = deterministic_variant_sku(product_md5, [variant_key, counter])
    used_skus.add(sku)
    return sku


def _clean_option_name(raw):
    raw = str(raw or "")
    if raw.startswith("$"):
        return ""
    return raw


def WPTitle(opt1, opt2, opt3):
    title = ""
    if opt1:
        title += "-" + opt1
        if opt2:
            title += "," + opt2
            if opt3:
                title += "," + opt3
    return title


def WPAdd(value, obj):
    if value != "" and value not in obj.split(","):
        obj = value if obj == "" else obj + "," + value
    return obj


def _export_prices(sale, compare):
    """只有正售价低于有效划线价时返回促销价，否则促销价留空、常规价取售价。"""
    current = to_float(sale)
    original = to_float(compare)
    if current is None or current < 0:
        raise ValueError(f"售价必须是非负有限数值：{sale!r}")
    if compare not in (None, "") and (original is None or original < 0):
        raise ValueError(f"划线价必须是非负有限数值：{compare!r}")
    paired = original is not None and 0 < current < original
    return (current, original) if paired else ("", current)


def variant_identity(option1_name, values):
    pairs = [(option1_name, values[0])] if values else []
    pairs.extend(zip(values[1::2], values[2::2]))
    if any(not str(name).strip() or not str(value).strip() for name, value in pairs):
        raise ValueError("变体属性名称和取值不能为空")
    normalized = sorted((str(name).strip().casefold(), str(value).strip()) for name, value in pairs)
    if len({name for name, _ in normalized}) != len(normalized):
        raise ValueError("同一个变体不能包含重名属性")
    return normalized


def convert_to_wp(input_file_name, output_file_name):
    """款式表 → WooCommerce CSV：无真实选项写 simple 单行；有选项写 variable 父行 + variation 子行。"""
    log(f"读取：{input_file_name}")
    input_df = _ensure_link_md5(read_style_csv(input_file_name))
    if input_df["md5"].duplicated().any():
        raise ValueError("存在重复商品 md5，无法安全导出稳定 SKU")
    has_md5 = "md5" in input_df.columns
    priced_flags = (input_df["定价状态"].isin(("已匹配", "原价", "低价"))
                    if "定价状态" in input_df.columns
                    else pd.Series([False] * len(input_df)))

    rows, used_parent_skus, used_variant_skus = [], set(), set()
    total = len(input_df)
    for idx in range(total):
        name = str(input_df.at[idx, "name"] or "").strip()
        title = str(input_df.at[idx, "title"] or "").strip()
        details = str(input_df.at[idx, "details"] or "")
        collection = title
        md5 = str(input_df.at[idx, "md5"] or "").strip() if has_md5 else ""
        main_price1, main_price2 = input_df.at[idx, "price1"], input_df.at[idx, "price2"]
        priced = bool(priced_flags.at[idx])

        images = ""
        for src in str(input_df.at[idx, "src_links"] or "").split("#"):
            src = normalize_url_dashes(src)
            if src:
                images = WPAdd(src, images)

        parts = style_parts(input_df.at[idx, "styles1"])
        if len(parts) == 1 and parts[0]:
            raise ValueError(f"第 {idx + 2} 行款式没有价格片段")
        opt1_name = _clean_option_name(style_unescape(parts[0]))
        o1_segments = parts[1:] or [""]
        variants, identities = [], set()
        for seg in o1_segments:
            if seg and len(partition_image(seg)[0].rsplit("$", 2)) != 3:
                raise ValueError(f"第 {idx + 2} 行款式缺少价格分隔符")
            values, sale, compare, image = decode_segment(seg)
            if parts[0] == "Title" and values == ["Default Title"]:
                values = []
            if len(values) > 5 or (values and len(values) % 2 != 1):
                raise ValueError(f"第 {idx + 2} 行属性格式错误或超过三个属性，禁止截断")
            identity = variant_identity(opt1_name, values)
            identity_key = tuple(identity)
            if identity_key in identities:
                raise ValueError(f"第 {idx + 2} 行存在重复的变体属性组合")
            identities.add(identity_key)
            sale = sale or main_price1
            # 已定价/保留原价段里的空划线价明确表示“无折扣”，不再回退制造划线价
            compare = compare or ("" if priced else main_price2)
            sale_value, compare_value = _export_prices(sale, compare)
            variants.append({
                "opt1_value": values[0] if len(values) > 0 else "",
                "opt2_name": values[1] if len(values) > 1 else "",
                "opt2_value": values[2] if len(values) > 2 else "",
                "opt3_name": values[3] if len(values) > 3 else "",
                "opt3_value": values[4] if len(values) > 4 else "",
                "sale": sale_value if sale_value != "" else compare_value,
                "compare": compare_value if sale_value != "" else "",
                "image": normalize_url_dashes(image) if image else "",
                "identity": identity,
            })

        has_real_option = any(v["opt1_value"] or v["opt2_value"] or v["opt3_value"] for v in variants)
        if not has_real_option:
            variant_sku = _dedup_variant_sku(md5, [], used_variant_skus)
            first = variants[0] if variants else {"sale": None, "compare": None}
            sale_str, reg_str = _export_prices(first["sale"], first["compare"])
            rows.append({
                "Type": "simple", "SKU": variant_sku, "Name": name, "Published": "1",
                "Visibility in catalog": "visible", "Description": details,
                "In stock?": "1", "Stock": "99999",
                "Sale price": sale_str, "Regular price": reg_str,
                "Categories": collection, "Images": images, "Parent": "", "Position": "0",
                "Attribute 1 name": "", "Attribute 1 value(s)": "", "Attribute 1 visible": "", "Attribute 1 global": "",
                "Attribute 2 name": "", "Attribute 2 value(s)": "", "Attribute 2 visible": "", "Attribute 2 global": "",
                "Attribute 3 name": "", "Attribute 3 value(s)": "", "Attribute 3 visible": "", "Attribute 3 global": "",
            })
            continue

        parent_sku = deterministic_parent_sku(md5, used_parent_skus)
        parent = {
            "Type": "variable", "SKU": parent_sku, "Name": name, "Published": "1",
            "Visibility in catalog": "visible", "Description": details,
            "In stock?": "1", "Stock": "99999",
            "Sale price": "", "Regular price": "", "Categories": collection,
            "Images": images, "Parent": "", "Position": "0",
            "Attribute 1 name": opt1_name, "Attribute 1 value(s)": "",
            "Attribute 1 visible": "1" if opt1_name else "", "Attribute 1 global": "1" if opt1_name else "",
            "Attribute 2 name": "", "Attribute 2 value(s)": "", "Attribute 2 visible": "", "Attribute 2 global": "",
            "Attribute 3 name": "", "Attribute 3 value(s)": "", "Attribute 3 visible": "", "Attribute 3 global": "",
        }
        rows.append(parent)
        parent_index = len(rows) - 1
        for i, v in enumerate(variants):
            sale_str, reg_str = _export_prices(v["sale"], v["compare"])
            if v["opt2_name"] and not parent["Attribute 2 name"]:
                parent["Attribute 2 name"] = _clean_option_name(v["opt2_name"])
                parent["Attribute 2 visible"] = "1"
                parent["Attribute 2 global"] = "1"
            if v["opt3_name"] and not parent["Attribute 3 name"]:
                parent["Attribute 3 name"] = _clean_option_name(v["opt3_name"])
                parent["Attribute 3 visible"] = "1"
                parent["Attribute 3 global"] = "1"
            variation = {
                "Type": "variation", "SKU": _dedup_variant_sku(md5, v["identity"], used_variant_skus),
                "Name": parent["Name"] + WPTitle(v["opt1_value"], v["opt2_value"], v["opt3_value"]),
                "Published": "1", "Visibility in catalog": "visible", "Description": "",
                "In stock?": "1", "Stock": "99999",
                "Sale price": sale_str, "Regular price": reg_str,
                "Categories": collection, "Images": v["image"],
                "Parent": parent_sku, "Position": str(len(rows) - parent_index),
                "Attribute 1 name": parent["Attribute 1 name"], "Attribute 1 value(s)": v["opt1_value"],
                "Attribute 1 visible": "", "Attribute 1 global": "1" if v["opt1_value"] else "",
                "Attribute 2 name": parent["Attribute 2 name"], "Attribute 2 value(s)": v["opt2_value"],
                "Attribute 2 visible": "", "Attribute 2 global": "1" if v["opt2_value"] else "",
                "Attribute 3 name": parent["Attribute 3 name"], "Attribute 3 value(s)": v["opt3_value"],
                "Attribute 3 visible": "", "Attribute 3 global": "1" if v["opt3_value"] else "",
            }
            if v["image"]:
                parent["Images"] = WPAdd(v["image"], parent["Images"])
            parent["Attribute 1 value(s)"] = WPAdd(v["opt1_value"], parent["Attribute 1 value(s)"])
            parent["Attribute 2 value(s)"] = WPAdd(v["opt2_value"], parent["Attribute 2 value(s)"])
            parent["Attribute 3 value(s)"] = WPAdd(v["opt3_value"], parent["Attribute 3 value(s)"])
            rows.append(variation)
        if (idx + 1) % 25 == 0 or idx + 1 == total:
            log(f"展开进度：{idx + 1}/{total} 个商品，{len(rows)} 行")

    def write(path):
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=WP_HEADER)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: row.get(k, "") for k in WP_HEADER})

    replace_file(output_file_name, write, ".csv")
    log(f"WP文件 {output_file_name} 已生成！")


def check_wp_skus(input_file_name):
    """只读核对导出表的重复 SKU 和孤立变体，打印摘要并返回两类明细。"""
    path = Path(input_file_name)
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    sku_rows = {}
    for line_no, row in enumerate(rows, start=2):
        sku = str(row.get("SKU", "") or "").strip()
        if sku:
            sku_rows.setdefault(sku, []).append(
                (line_no, row.get("Type", ""), row.get("Name", ""), row.get("Parent", "")))
    duplicates = {sku: entries for sku, entries in sku_rows.items() if len(entries) > 1}
    parent_skus = {str(row.get("SKU", "") or "").strip() for row in rows
                   if row.get("Type", "") == "variable" and str(row.get("SKU", "") or "").strip()}
    orphans = [(line_no, row) for line_no, row in enumerate(rows, start=2)
               if row.get("Type", "") == "variation"
               and str(row.get("Parent", "") or "").strip() not in parent_skus]
    log(f"SKU查重：{path}")
    log(f"总行数：{len(rows)}，SKU总数：{sum(len(v) for v in sku_rows.values())}，唯一SKU数：{len(sku_rows)}")
    log(f"重复SKU数：{len(duplicates)}，孤立变体数：{len(orphans)}")
    if duplicates:
        log("重复SKU明细：")
        for sku, entries in sorted(duplicates.items()):
            log(f"  SKU {sku} 出现 {len(entries)} 次")
            for line_no, row_type, name, parent in entries[:10]:
                parent_text = f", Parent={parent}" if parent else ""
                log(f"    行 {line_no}: Type={row_type}, Name={str(name)[:60]}{parent_text}")
    else:
        log("没有发现重复 SKU。")
    if orphans:
        log("孤立变体明细：")
        for line_no, row in orphans[:20]:
            log(f"  行 {line_no}: SKU={row.get('SKU', '')}, Parent={row.get('Parent', '')}, "
                f"Name={str(row.get('Name', ''))[:60]}")
    return {"duplicates": duplicates, "orphans": orphans}


def export_wp(sources):
    """逐表生成同目录下带 wp- 前缀的 CSV，核对 SKU 后返回输出路径列表。"""
    outputs = []
    log("第四步：style 直转 WooCommerce")
    for source in sources:
        source = Path(source)
        target = source.with_name(f"wp-{source.stem}.csv")
        convert_to_wp(str(source), str(target))
        outputs.append(target)
        log(f"已保存: {target}")
        checked = check_wp_skus(target)
        if checked["duplicates"] or checked["orphans"]:
            raise ValueError(f"导出 SKU 或父子关系校验失败：{target}")
    return outputs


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
        return os.path.dirname(path)
    return path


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
    raise ValueError("规则不是合法的字典格式")


def resolve_source(project):
    """定位款式表目录：优先 <项目>/CSV；否则若传入目录首层直接有 *_style.csv 也接受。"""
    csv_dir = os.path.join(project, "CSV")
    folder = csv_dir if os.path.isdir(csv_dir) else project
    if not os.path.isdir(folder):
        raise ValueError(f"价格处理输入不存在：{folder}（请先运行 export_data.py）")
    if not style_tables(folder):
        raise ValueError(f"{folder} 首层没有可合并的 *_style.csv（请先运行 export_data.py）")
    return folder


def build_paths(source_dir):
    source = Path(source_dir).expanduser().absolute()
    base = source.parent if source.name.casefold() == "csv" else source
    merged_stem = f"{base.name}_合并"
    paths = OutputPaths(
        merged=base / MERGED_DIR / f"{merged_stem}.csv",
        raw=base / RAW_DIR / f"{merged_stem}_原价.csv",
        matched=base / MATCH_DIR / f"{merged_stem}_价格匹配.csv",
        unused=base / MATCH_DIR / f"{merged_stem}_未匹配到的价格.csv",
    )
    return source, paths


def main():
    try:
        project = ask_project()
    except (ValueError, OSError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    try:
        raw_text = read_block('请输入规则字典（可空，直接回车使用默认；如 {"make_raw_prices": true, "price_spread_percent": 30, "window_lower": 0.75, "window_upper": 1.25}）：')
        options = parse_options(raw_text, DEFAULT_OPTIONS)
        unknown = set(options) - set(DEFAULT_OPTIONS)
        if unknown:
            raise ValueError(f"未知规则：{', '.join(sorted(unknown))}")
        for key in ("make_raw_prices", "match_prices"):
            if not isinstance(options[key], bool):
                raise ValueError(f"{key} 必须是 true/false，而不是字符串或数字")
        rules = resolve_rules(options.get("price_spread_percent"), options.get("window_lower"),
                              options.get("window_upper"))
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    try:
        source_dir = resolve_source(project)
        source, paths = build_paths(source_dir)
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2

    make_raw = bool(options.get("make_raw_prices", False))
    match = bool(options.get("match_prices", True))
    log(f"项目目录: {project}")
    log(f"尺码梯度定价：同款总价差 ≤ {rules.spread_percent}%，候选窗口 [{rules.window_lower}, {rules.window_upper}]")
    flows = [name for name, on in (("原价表", make_raw), ("价格匹配", match)) if on]
    log(f"本轮流程：合并表 + {' + '.join(flows) if flows else '直接导出'} + WooCommerce")

    try:
        data = merge_tables(source, paths)
        corrected = data
        if make_raw:
            corrected = fix_prices(data, paths.raw)
        if match:
            _, used_prices = match_prices(corrected, paths.matched, rules, data)
            write_unused_prices(used_prices, paths.unused)
        sources = []
        if make_raw:
            sources.append(paths.raw)
        if match:
            sources.append(paths.matched)
        if not sources:
            sources.append(paths.merged)
        wp_files = export_wp(sources)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    log("")
    log("完成：")
    log(f"  合并表: {paths.merged}")
    if make_raw:
        log(f"  原价表: {paths.raw}")
    if match:
        log(f"  匹配表: {paths.matched}")
        log(f"  未用库价: {paths.unused}")
    for path in wp_files:
        log(f"  WooCommerce: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
