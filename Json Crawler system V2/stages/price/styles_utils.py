"""styles1 解码与价格修正，读写共用转义规则。"""
import math
import pandas as pd
from common import styles_codec


def read_style_csv(path):
    """逐表校验导出所需的列，防止不相干的 CSV 在合并后获得空商品字段。"""
    required = ('title', 'name', 'price1', 'price2', 'details', 'src_links', 'styles1')
    try:
        frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    except pd.errors.EmptyDataError as exc:
        raise ValueError(f'款式表没有表头：{path}') from exc
    missing = [name for name in required if name not in frame.columns]
    if missing:
        raise ValueError(f'款式表 {path} 缺少必要列：{", ".join(missing)}')
    return frame


def to_float(value):
    """将价格转成有限浮点数，无法解析或结果非有限时返回 None。"""
    try:
        amount = float(value)
        return amount if math.isfinite(amount) else None
    except (ValueError, TypeError):
        return None


def parse_styles(raw):
    """解码款式字段，返回首个选项名和变体列表，将低于售价的划线价调至售价。"""
    if pd.isna(raw) or str(raw).strip() == '':
        return None, []
    segments = styles_codec.split(str(raw), '#')
    option1_name = styles_codec.unescape(segments[0])
    variants = []
    for segment in segments[1:]:
        values, sale, compare, image = styles_codec.decode_segment(segment)
        p1, p2 = to_float(sale), to_float(compare)
        if p1 is not None and p2 is not None and p2 < p1:
            p2 = p1
        variants.append({'option_values': values, 'price1': p1, 'price2': p2,
                         'image': image, 'raw': segment})
    return option1_name, variants


def fix_styles(raw):
    """仅重写划线价低于售价的变体，返回修正后的款式字符串和修正数量。"""
    if pd.isna(raw) or str(raw).strip() == '':
        return raw, 0
    segments = styles_codec.split(str(raw), '#')
    fixed, count = [segments[0]], 0
    for segment in segments[1:]:
        values, sale, compare, image = styles_codec.decode_segment(segment)
        p1, p2 = to_float(sale), to_float(compare)
        if p1 is not None and p2 is not None and p2 < p1:
            fixed.append(styles_codec.encode_segment(values, p1, p1, image))
            count += 1
        else:
            fixed.append(segment)
    return '#'.join(fixed), count
