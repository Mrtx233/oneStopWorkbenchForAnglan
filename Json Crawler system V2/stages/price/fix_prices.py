"""第一步：修正商品及 styles1 内的划线价，保存原价表。"""
from common.atomic_io import replace_file
from .styles_utils import fix_styles, to_float


def run(data, raw_path, stop=None):
    """在副本中将商品和变体低于售价的划线价修正为售价，写入原价表并返回副本。

    收到停止请求时仍保存整张表，尚未处理的行保持原值。
    """
    df = data.copy(deep=True)
    print('#' * 110)
    print('第一步：原价修正（D < C → D = C；内嵌价 p2 < p1 → p2 = p1）')
    print('#' * 110)

    cd_fixed = 0
    seg_fixed = 0
    for row_idx, row in df.iterrows():
        if stop is not None and stop.is_set():
            print('原价修正已停止，保存已处理行', flush=True)
            break
        c = to_float(row.get('price1'))
        d = to_float(row.get('price2'))

        if c is not None and d is not None and d < c:
            df.at[row_idx, 'price2'] = c
            cd_fixed += 1

        fixed_raw, n = fix_styles(row.get('styles1'))
        if n:
            df.at[row_idx, 'styles1'] = fixed_raw
            seg_fixed += n

    print(f"\nC/D 修正行数: {cd_fixed}    styles1 内嵌修正变体数: {seg_fixed}")
    replace_file(raw_path, lambda path: df.to_csv(path, index=False, encoding='utf-8-sig'), ".csv")
    print(f"已保存: {raw_path}")
    return df
