"""将款式表直接转换为 WooCommerce 商品及变体导入表。"""
import csv
import hashlib
import string
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from common import styles_codec
from common.atomic_io import replace_file
from app.url_utils import normalize_url_dashes
from .styles_utils import read_style_csv


_SKU_ALPHABET = string.digits + string.ascii_uppercase


def deterministic_parent_sku(product_md5, used_skus):
    """根据商品摘要生成带 SKU 前缀的八位数字编号，冲突时递增计数重算并登记新编号。"""
    counter = 0
    while True:
        seed = f"{product_md5 or ''}:{counter}"
        h = hashlib.md5(seed.encode('utf-8')).hexdigest()
        digits = "".join(c for c in h if c.isdigit())
        if len(digits) < 8:
            digits = (digits + "0" * 8)[:8]
        sku = f"SKU{digits[:8]}"
        if sku not in used_skus:
            used_skus.add(sku)
            return sku
        counter += 1


def deterministic_variant_sku(product_md5, variant_index):
    """根据商品摘要和变体序号生成三组五位字符的 SKU，首位为非零数字。"""
    seed = f"{product_md5 or ''}:{variant_index}"
    digest = hashlib.md5(seed.encode('utf-8')).hexdigest()
    n = int(digest, 16)
    chars = [string.digits[n % 9 + 1]]
    n //= 9
    for _ in range(14):
        chars.append(_SKU_ALPHABET[n % 36])
        n //= 36
    code = ''.join(chars)
    return f"{code[0:5]}-{code[5:10]}-{code[10:15]}"


def _dedup_variant_sku(product_md5, variant_index, used_skus):
    """递增变体序号直至得到未使用的 SKU，将其加入已用集合并返回。"""
    sku = deterministic_variant_sku(product_md5, variant_index)
    while sku in used_skus:
        variant_index += 1
        sku = deterministic_variant_sku(product_md5, variant_index)
    used_skus.add(sku)
    return sku


def _split_styles(value):
    """按未转义的井号拆分款式，为直接以价格开头的旧记录补上空属性名。"""
    if pd.isna(value):
        return ['']
    text = str(value)
    if text.startswith('$'):
        text = '#' + text
    return styles_codec.split(text, '#')


def _clean_option_name(raw):
    """将占位名称 Title 和以美元符号开头的异常属性名置空。"""
    raw = str(raw or '')
    if raw == 'Title' or raw.startswith('$'):
        return ''
    return raw


def WPTitle(opt1, opt2, opt3):
    """按顺序拼接最多三个选项值作为变体名称后缀，遇到空值即停止。"""
    title = ''
    if opt1:
        title += "-" + opt1
        if opt2:
            title += "," + opt2
            if opt3:
                title += "," + opt3
    return title


def WPAdd(value, obj):
    """将非空且尚未出现的值追加到逗号分隔的列表中，返回更新后的字符串。"""
    if value != "" and value not in obj.split(','):
        obj = value if obj == "" else obj + "," + value
    return obj


def _export_prices(sale, compare):
    """按促销价、常规价的顺序返回导出值。只有正售价低于有效划线价时才填促销价。"""
    try:
        current, original = Decimal(str(sale)), Decimal(str(compare))
        paired = current.is_finite() and original.is_finite() and 0 < current < original
    except (InvalidOperation, ValueError):
        paired = False
    return (sale, compare) if paired else ('', sale)


def _wp_header():
    """返回 WooCommerce 导入文件的有序列名，包含三组属性列。"""
    return ["Type", "SKU", "Name", "Published", "Visibility in catalog", "Description",
            "In stock?", "Stock", "Sale price", "Regular price", "Categories", "Images",
            "Parent", "Position", "Attribute 1 name", "Attribute 1 value(s)",
            "Attribute 1 visible", "Attribute 1 global", "Attribute 2 name",
            "Attribute 2 value(s)", "Attribute 2 visible", "Attribute 2 global",
            "Attribute 3 name", "Attribute 3 value(s)", "Attribute 3 visible",
            "Attribute 3 global"]


def _to_float(value):
    """将输入转为浮点数，空值、NaN 或无法解析的值返回 None。"""
    try:
        if value is None or value == '' or (isinstance(value, float) and pd.isna(value)):
            return None
        f = float(value)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def convert_to_wp(input_file_name, output_file_name):
    """校验款式表并写出 WooCommerce CSV，缺少必要列时抛出 ValueError。

    无选项商品写为单行，有选项商品展开为父商品和变体行，父行汇总图片及最多三组属性值。
    """
    print(f"读取：{input_file_name}", flush=True)
    input_df = read_style_csv(input_file_name)

    has_md5 = 'md5' in input_df.columns
    priced_flags = (input_df['定价状态'].isin(('已匹配', '原价', '低价'))
                    if '定价状态' in input_df.columns
                    else pd.Series([False] * len(input_df)))

    rows = []
    used_parent_skus = set()
    used_variant_skus = set()
    total = len(input_df)

    for idx in range(total):
        name = str(input_df.at[idx, 'name'] or '').strip()
        title = str(input_df.at[idx, 'title'] or '').strip()
        details = str(input_df.at[idx, 'details'] or '')
        collection = title
        md5 = str(input_df.at[idx, 'md5'] or '').strip() if has_md5 else ''

        main_price1 = input_df.at[idx, 'price1']
        main_price2 = input_df.at[idx, 'price2']
        priced = bool(priced_flags.at[idx])

        raw_srcs = str(input_df.at[idx, 'src_links'] or '')
        images = ""
        for src in raw_srcs.split('#'):
            src = normalize_url_dashes(src)
            if src:
                images = WPAdd(src, images)

        style_parts = _split_styles(input_df.at[idx, 'styles1'])
        opt1_name = _clean_option_name(styles_codec.unescape(style_parts[0]))
        o1_segments = style_parts[1:] or ['']

        variants = []
        for seg in o1_segments:
            values, sale, compare, image = styles_codec.decode_segment(seg)
            opt1_value = values[0] if len(values) > 0 else ''
            opt2_name = values[1] if len(values) > 1 else ''
            opt2_value = values[2] if len(values) > 2 else ''
            opt3_name = values[3] if len(values) > 3 else ''
            opt3_value = values[4] if len(values) > 4 else ''
            sale = sale or main_price1
            # 已定价/保留原价段里的空划线价是明确的“无折扣”，不再回退制造划线价
            compare = compare or ('' if priced else main_price2)
            variants.append({
                'opt1_value': opt1_value, 'opt2_name': opt2_name, 'opt2_value': opt2_value,
                'opt3_name': opt3_name, 'opt3_value': opt3_value,
                'sale': _to_float(sale), 'compare': _to_float(compare),
                'image': normalize_url_dashes(image) if image else '',
            })

        has_real_option = any(v['opt1_value'] or v['opt2_value'] or v['opt3_value']
                              for v in variants)

        if not has_real_option:
            variant_sku = _dedup_variant_sku(md5, 0, used_variant_skus)
            first = variants[0] if variants else {'sale': None, 'compare': None}
            sale_str, reg_str = _export_prices(first['sale'] or '', first['compare'] or '')
            entity = {
                "Type": "simple", "SKU": variant_sku, "Name": name, "Published": "1",
                "Visibility in catalog": "visible", "Description": details,
                "In stock?": "1", "Stock": "99999",
                "Sale price": sale_str, "Regular price": reg_str,
                "Categories": collection, "Images": images,
                "Parent": "", "Position": "0",
                "Attribute 1 name": "", "Attribute 1 value(s)": "",
                "Attribute 1 visible": "", "Attribute 1 global": "",
                "Attribute 2 name": "", "Attribute 2 value(s)": "",
                "Attribute 2 visible": "", "Attribute 2 global": "",
                "Attribute 3 name": "", "Attribute 3 value(s)": "",
                "Attribute 3 visible": "", "Attribute 3 global": "",
            }
            rows.append(entity)
            continue

        parent_sku = deterministic_parent_sku(md5, used_parent_skus)
        parent = {
            "Type": "variable", "SKU": parent_sku, "Name": name, "Published": "1",
            "Visibility in catalog": "visible", "Description": details,
            "In stock?": "1", "Stock": "99999",
            "Sale price": "", "Regular price": "", "Categories": collection,
            "Images": images, "Parent": "", "Position": "0",
            "Attribute 1 name": opt1_name,
            "Attribute 1 value(s)": "",
            "Attribute 1 visible": "1" if opt1_name else "",
            "Attribute 1 global": "1" if opt1_name else "",
            "Attribute 2 name": "", "Attribute 2 value(s)": "",
            "Attribute 2 visible": "", "Attribute 2 global": "",
            "Attribute 3 name": "", "Attribute 3 value(s)": "",
            "Attribute 3 visible": "", "Attribute 3 global": "",
        }
        rows.append(parent)
        parent_index = len(rows) - 1

        for i, v in enumerate(variants):
            sale_str, reg_str = _export_prices(v['sale'] or '', v['compare'] or '')
            if v['opt2_name'] and not parent["Attribute 2 name"]:
                parent["Attribute 2 name"] = _clean_option_name(v['opt2_name'])
                parent["Attribute 2 visible"] = "1"
                parent["Attribute 2 global"] = "1"
            if v['opt3_name'] and not parent["Attribute 3 name"]:
                parent["Attribute 3 name"] = _clean_option_name(v['opt3_name'])
                parent["Attribute 3 visible"] = "1"
                parent["Attribute 3 global"] = "1"
            variation = {
                "Type": "variation", "SKU": _dedup_variant_sku(md5, i, used_variant_skus),
                "Name": parent["Name"] + WPTitle(v['opt1_value'], v['opt2_value'], v['opt3_value']),
                "Published": "1", "Visibility in catalog": "visible", "Description": "",
                "In stock?": "1", "Stock": "99999",
                "Sale price": sale_str, "Regular price": reg_str,
                "Categories": collection, "Images": v['image'],
                "Parent": parent_sku, "Position": str(len(rows) - parent_index),
                "Attribute 1 name": parent["Attribute 1 name"],
                "Attribute 1 value(s)": v['opt1_value'],
                "Attribute 1 visible": "", "Attribute 1 global": "1" if v['opt1_value'] else "",
                "Attribute 2 name": parent["Attribute 2 name"],
                "Attribute 2 value(s)": v['opt2_value'],
                "Attribute 2 visible": "", "Attribute 2 global": "1" if v['opt2_value'] else "",
                "Attribute 3 name": parent["Attribute 3 name"],
                "Attribute 3 value(s)": v['opt3_value'],
                "Attribute 3 visible": "", "Attribute 3 global": "1" if v['opt3_value'] else "",
            }
            if v['image']:
                parent["Images"] = WPAdd(v['image'], parent["Images"])
            parent["Attribute 1 value(s)"] = WPAdd(v['opt1_value'], parent["Attribute 1 value(s)"])
            parent["Attribute 2 value(s)"] = WPAdd(v['opt2_value'], parent["Attribute 2 value(s)"])
            parent["Attribute 3 value(s)"] = WPAdd(v['opt3_value'], parent["Attribute 3 value(s)"])
            rows.append(variation)

        if (idx + 1) % 25 == 0 or idx + 1 == total:
            print(f'展开进度：{idx + 1}/{total} 个商品，{len(rows)} 行', flush=True)

    target = Path(output_file_name)
    header = _wp_header()

    def _write(path):
        """按导入列顺序将商品和变体写入临时 CSV，缺失字段留空。"""
        with open(path, 'w', newline='', encoding='utf-8-sig') as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: row.get(k, '') for k in header})

    replace_file(target, _write, '.csv')
    print(f'WP文件 {target} 已生成！')


def check_wp_skus(input_file_name):
    """只读核对导出表中的重复 SKU 和找不到父商品的变体，打印摘要并返回两类明细。"""
    path = Path(input_file_name)
    with open(path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))

    sku_rows = {}
    for line_no, row in enumerate(rows, start=2):
        sku = str(row.get('SKU', '') or '').strip()
        if sku:
            sku_rows.setdefault(sku, []).append((
                line_no, row.get('Type', ''), row.get('Name', ''), row.get('Parent', ''),
            ))

    duplicates = {sku: entries for sku, entries in sku_rows.items() if len(entries) > 1}
    parent_skus = {
        str(row.get('SKU', '') or '').strip()
        for row in rows
        if row.get('Type', '') in ('variable', 'simple') and str(row.get('SKU', '') or '').strip()
    }
    orphans = [
        (line_no, row)
        for line_no, row in enumerate(rows, start=2)
        if row.get('Type', '') == 'variation'
        and str(row.get('Parent', '') or '').strip() not in parent_skus
    ]

    print(f'SKU查重：{path}', flush=True)
    print(f'总行数：{len(rows)}，SKU总数：{sum(len(v) for v in sku_rows.values())}，'
          f'唯一SKU数：{len(sku_rows)}', flush=True)
    print(f'重复SKU数：{len(duplicates)}，孤立变体数：{len(orphans)}', flush=True)
    if duplicates:
        print('重复SKU明细：', flush=True)
        for sku, entries in sorted(duplicates.items()):
            print(f'  SKU {sku} 出现 {len(entries)} 次', flush=True)
            for line_no, row_type, name, parent in entries[:10]:
                parent_text = f', Parent={parent}' if parent else ''
                print(f'    行 {line_no}: Type={row_type}, Name={str(name)[:60]}{parent_text}', flush=True)
            if len(entries) > 10:
                print(f'    还有 {len(entries) - 10} 条未显示。', flush=True)
    else:
        print('没有发现重复 SKU。', flush=True)
    if orphans:
        print('孤立变体明细：', flush=True)
        for line_no, row in orphans[:20]:
            print(f"  行 {line_no}: SKU={row.get('SKU', '')}, "
                  f"Parent={row.get('Parent', '')}, Name={str(row.get('Name', ''))[:60]}", flush=True)
        if len(orphans) > 20:
            print(f'  还有 {len(orphans) - 20} 条未显示。', flush=True)
    return {'duplicates': duplicates, 'orphans': orphans}


def run(sources):
    """逐表生成同目录下带 wp- 前缀的 CSV，核对 SKU 后返回输出路径列表。"""
    outputs = []
    print('第四步：style 直转 WooCommerce')
    for source in sources:
        source = Path(source)
        target = source.with_name(f"wp-{source.stem}.csv")
        convert_to_wp(str(source), str(target))
        outputs.append(target)
        print(f"已保存: {target}")
        check_wp_skus(target)
    return outputs
