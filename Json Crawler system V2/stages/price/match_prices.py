"""按采集价格、候选窗口和同款价差上限为商品分配库价。"""
import re
from collections import Counter
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

import pandas as pd
from common import styles_codec
from common.atomic_io import replace_file
from . import pricing_config as _pricing
from .pricing_config import price_library_sorted
from .styles_utils import parse_styles, to_float


def variant_size(option1_name, variant):
    """从首选项或后续名值对中提取尺码，统一常见别名，找不到时返回空字符串。"""
    values = variant['option_values']
    if str(option1_name).strip().casefold() in ('size', 'sizes'):
        value = values[0] if values else ''
    else:
        value = next((values[i + 1] for i in range(1, len(values) - 1, 2)
                      if values[i].strip().casefold() in ('size', 'sizes')), '')
    value = value.strip().upper().replace(' ', '').replace('-', '')
    aliases = {'XSMALL': 'XS', 'SMALL': 'S', 'MEDIUM': 'M', 'LARGE': 'L',
               'XLARGE': 'XL', 'XXL': '2XL', 'XXXL': '3XL', 'XXXXL': '4XL',
               'XXSMALL': 'XXS', 'XXLARGE': '2XL', 'XXXLARGE': '3XL',
               'XXXXLARGE': '4XL'}
    return aliases.get(value, value)


def size_sort_key(size):
    """生成尺码排序键，依次排列标准字母尺码、数字尺码和其他文本。"""
    standard = ['XXS', 'XS', 'S', 'M', 'L', 'XL']
    if size in standard:
        return (0, standard.index(size))
    plus = re.fullmatch(r'(\d+)XL', size)
    if plus:
        return (0, 4 + int(plus.group(1)))
    if re.fullmatch(r'\d+(?:\.\d+)?', size):
        return (1, float(size))
    return (2, size)


def spread_prices(points, count):
    """按尺码数截取价格档位，档位不足时重复最后一档，无可用档位时返回空列表。"""
    if not points or count <= 0:
        return []
    if len(points) >= count:
        return points[:count]
    return points + [points[-1]] * (count - len(points))


def row_original(row):
    """优先取正数采集划线价作为参考价，其次取正数采集售价，两者均无效时返回 None。"""
    for name in ('采集划线价', '采集售价'):
        value = to_float(row.get(name))
        if value is not None and value > 0:
            return value
    return None


def cents(value):
    """将金额按四舍五入换算为整数分。"""
    return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _library():
    """校验价格库并返回按分去重的升序价格列表，遇到无效金额或空库时抛出 ValueError。"""
    values = set()
    for raw in price_library_sorted:
        value = to_float(raw)
        if value is None or value <= 0 or cents(value) <= 0:
            raise ValueError(f'价格库包含无效金额：{raw}')
        values.add(cents(value))
    values = sorted(values)
    if not values:
        raise ValueError('价格库没有有效的正数价格')
    return values


def _variants(raw):
    """解析款式名和变体，兼容仅含价格的旧格式，为空款式提供一个无选项的占位变体。"""
    if pd.isna(raw) or str(raw).strip() == '':
        return '', [{'option_values': [], 'price1': None, 'price2': None, 'image': '', 'raw': ''}]
    text = str(raw).strip()
    if text.startswith('$'):
        text = '#' + text
    return parse_styles(text)


def run(data, output_path, stop=None, rules=None, source_data=None):
    """在副本中定价并写出匹配表，返回该表和已用价格集合，金额单位与输入表一致。

    source_data 按行提供采集价格和款式，行数须与 data 一致。售价低于 8.99 的商品优先循环取价，
    同一商品的变体共用一价。其余商品按参考价降序处理，售价低于划线价五折时保留原价并登记已用售价。

    在窗口和价差上限内，无尺码商品取最低可用价。有尺码时按尺码顺序分配，档位有余则跳过最低档，
    档位不足则重复最后一档。没有可用档位时采用参考价。收到停止请求后仍写出含未处理行的整张表。
    """
    rules = rules or _pricing.resolve_rules()
    max_ratio = rules.max_ratio
    lower = rules.window_lower
    upper = rules.window_upper
    df = data.copy(deep=True).reset_index(drop=True)
    source = (source_data if source_data is not None else data).reset_index(drop=True)
    if len(source) != len(df):
        raise ValueError('原始价格与匹配数据行数不一致')
    for column in ('price1', 'price2'):
        df[column] = df[column].astype(object)
    df['styles1'] = df['styles1'].astype(object)
    # 保留采集依据供复跑使用。
    for saved, column in (('采集售价', 'price1'), ('采集划线价', 'price2'), ('采集款式', 'styles1')):
        df[saved] = source[saved] if saved in source else source[column]
    df['定价参考价'] = None
    df['定价状态'] = '未匹配'
    library = _library()
    print(f'尺码梯度定价：以划线价为参考，候选窗口 = 划线价 × [{lower}, {upper}]；'
          f'最高价 ≤ 最低价 × {max_ratio}；库价全局去重不重复', flush=True)
    counts = Counter()
    used_prices = set()

    def log_result(idx, row, status, reason):
        """累计对应定价状态的商品数，并打印源表行号、商品名和定价原因。"""
        counts[status] += 1
        print(f'定价行 {idx + 2} | {row.get("name", "")} | {status} | {reason}', flush=True)

    # 低价商品按采集售价升序循环使用 8.99～19.99 的库价，导出时不设促销价。
    low_library = [price for price in library if 899 <= price <= 1999]
    if not low_library:
        raise ValueError('价格库没有 8.99～19.99 范围内的可用价格')
    low_rows = []
    for idx, row in df.iterrows():
        sale = to_float(row['采集售价'])
        if sale is not None and Decimal(str(sale)) < Decimal('8.99'):
            low_rows.append((sale, idx))
    low_done = set()
    for rank, (_, idx) in enumerate(sorted(low_rows)):
        if stop is not None and stop.is_set():
            break
        row = df.loc[idx]
        price = low_library[rank % len(low_library)] / 100
        name, variants = _variants(df.at[idx, 'styles1'])
        if not variants:
            log_result(idx, row, '未匹配', '低价商品款式无法解析，请修正数据')
            continue
        segments = [styles_codec.escape(name)]
        for variant in variants:
            segments.append(styles_codec.encode_segment(
                variant['option_values'], f'{price:.2f}', '', variant['image']))
        df.at[idx, 'styles1'] = '#'.join(segments)
        df.at[idx, 'price1'] = price
        df.at[idx, 'price2'] = ''
        df.at[idx, '定价状态'] = '低价'
        low_done.add(idx)
        used_prices.add(cents(price))
        log_result(idx, row, '低价', f'采集售价低于 8.99，按售价升序赋值 {price:.2f} 为原价，无划线折扣')

    def _ref_of(i):
        """按行索引读取采集时的两种价格，返回用于安排匹配顺序的参考价。"""
        return row_original({'采集售价': df.at[i, '采集售价'], '采集划线价': df.at[i, '采集划线价']})

    ordered_indices = sorted(
        (idx for idx in df.index if idx not in low_done),
        key=lambda i: (_ref_of(i) is None, -(_ref_of(i) or 0)),
    )
    for idx in ordered_indices:
        if stop is not None and stop.is_set():
            break
        row = df.loc[idx]
        reference = row_original({'采集售价': row['采集售价'], '采集划线价': row['采集划线价']})
        name, variants = _variants(row.get('styles1'))
        df.at[idx, '定价参考价'] = reference
        if reference is None:
            log_result(idx, row, '未匹配', '采集售价和划线价均无有效正数')
            continue
        sale_orig = to_float(row['采集售价'])
        compare_orig = to_float(row['采集划线价'])
        if (sale_orig is not None and compare_orig is not None and
                compare_orig > 0 and sale_orig < compare_orig * 0.5):
            used_prices.add(cents(sale_orig))
            log_result(idx, row, '未匹配', '售价低于划线价五折，保持原样不匹配')
            continue
        if not variants:
            log_result(idx, row, '未匹配', '款式格式无法解析，请修正数据')
            continue
        sizes = sorted({variant_size(name, v) for v in variants}, key=size_sort_key)
        has_size = any(str(size).strip() for size in sizes)
        lower_cents = int((Decimal(str(reference)) * lower * 100).to_integral_value(rounding=ROUND_HALF_UP))
        upper_cents = int((Decimal(str(reference)) * upper * 100).to_integral_value(rounding=ROUND_HALF_UP))
        candidates = [p for p in library
                      if lower_cents <= p <= upper_cents and p not in used_prices]
        # 同款总价差上限：候选集整体须满足 最高 ≤ 最低 × max_ratio，超出的高端档位剔除。
        if candidates:
            cap_cents = int((Decimal(candidates[0]) * max_ratio).to_integral_value(rounding=ROUND_DOWN))
            trimmed = [p for p in candidates if p <= cap_cents]
            if len(trimmed) != len(candidates) and len(trimmed) <= len(sizes):
                print(f'定价行 {idx + 2} | 价差上限 {rules.spread_percent}%：候选 {len(candidates)} 档'
                      f'收窄为 {len(trimmed)} 档（剔除 > {cap_cents / 100:.2f}），档数因此减少', flush=True)
            candidates = trimmed
        if not has_size:
            if not candidates:
                df.at[idx, 'price1'] = reference
                df.at[idx, 'price2'] = reference
                segments = [styles_codec.escape(name)]
                for variant in variants:
                    segments.append(styles_codec.encode_segment(
                        variant['option_values'], f'{reference:.2f}', '', variant['image']))
                df.at[idx, 'styles1'] = '#'.join(segments)
                df.at[idx, '定价状态'] = '未匹配'
                log_result(idx, row, '未匹配',
                           f'无尺码，窗口内无未用库价，保持 Regular={reference:.2f}、Sale 空')
                continue
            price = candidates[0] / 100
            df.at[idx, 'price1'] = price
            df.at[idx, 'price2'] = price
            segments = [styles_codec.escape(name)]
            for variant in variants:
                segments.append(styles_codec.encode_segment(
                    variant['option_values'], f'{price:.2f}', f'{price:.2f}', variant['image']))
            df.at[idx, 'styles1'] = '#'.join(segments)
            df.at[idx, '定价状态'] = '原价'
            used_prices.add(cents(price))
            log_result(idx, row, '原价',
                       f'无尺码，划线价 {reference:.2f} 窗口内取未用库价 {price:.2f}')
            continue
        if not candidates:
            df.at[idx, 'price1'] = reference
            df.at[idx, 'price2'] = reference
            segments = [styles_codec.escape(name)]
            for variant in variants:
                segments.append(styles_codec.encode_segment(
                    variant['option_values'], f'{reference:.2f}', '', variant['image']))
            df.at[idx, 'styles1'] = '#'.join(segments)
            df.at[idx, '定价状态'] = '未匹配'
            log_result(idx, row, '未匹配',
                       f'窗口内无未用库价，保持 Regular={reference:.2f}、Sale 空')
            continue
        points = [p / 100 for p in candidates]
        if len(points) > len(sizes):
            points = points[1:len(sizes) + 1]
        elif len(sizes) > len(points):
            points = spread_prices(points, len(sizes))
        size_prices = dict(zip(sizes, points))
        low_v, high_v = points[0], points[-1]
        df.at[idx, 'price1'] = low_v
        df.at[idx, 'price2'] = high_v
        segments = [styles_codec.escape(name)]
        for variant in variants:
            sale = size_prices[variant_size(name, variant)]
            segments.append(styles_codec.encode_segment(
                variant['option_values'], f'{sale:.2f}', f'{high_v:.2f}', variant['image']))
        df.at[idx, 'styles1'] = '#'.join(segments)
        df.at[idx, '定价状态'] = '已匹配'
        used_prices.update(cents(p) for p in points)
        log_result(idx, row, '已匹配',
                   f'{len(sizes)} 个尺码 / {len(set(points))} 档；售价 {low_v:.2f}～{high_v:.2f}；'
                   f'同款价差 {(high_v / low_v - 1) * 100:.2f}%')
    replace_file(output_path, lambda path: df.to_csv(path, index=False, encoding='utf-8-sig'), '.csv')
    print(f'尺码梯度定价完成：已处理 {sum(counts.values())}/{len(df)} 条；'
          f'低价 {counts["低价"]}，已匹配 {counts["已匹配"]}，保留原价 {counts["原价"]}，'
          f'未匹配 {counts["未匹配"]}；分配库价 {len(used_prices)}/{len(library)}；'
          f'已保存 {output_path}', flush=True)
    return df, {p / 100 for p in used_prices}
