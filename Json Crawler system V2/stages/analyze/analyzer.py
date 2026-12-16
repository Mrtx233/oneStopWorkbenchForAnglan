# 读文件并组织数据，写 CSV 与 UI 通信由 entry 负责。
import json
from math import prod as combination_count
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import config, option_split, product_parser


def _expand_selected(selected_options):
    """展开已选维度的别名，使预览和拆行采用相同的匹配规则。"""
    return option_split.expand_selected_names(selected_options)


def iter_products(data_dir):
    """从单个文件或目录首层的 JSON 逐条产出来源路径和商品字典。读取或结构校验失败时报告文件名。"""
    root = Path(data_dir)
    if root.is_file():
        files = [root]
    else:
        files = sorted(root.glob('*.json'))
    for f in files:
        try:
            with open(f, encoding='utf-8') as fh:
                data = json.load(fh)
            products = data if isinstance(data, list) else [data]
            for item in products:
                if not isinstance(item, dict):
                    raise ValueError('商品对象不是字典')
                prod = item.get('product', item)
                if not isinstance(prod, dict):
                    raise ValueError('product 不是字典')
                if not product_parser.is_analysis_product(prod):
                    raise ValueError('不是阶段二产出的九字段汇总记录（缺 option_counts / url / price）')
                yield f, prod
        except Exception as exc:
            raise ValueError(f'读取商品 JSON 失败：{f}: {exc}') from exc


def domain_groups(data_dir):
    """按文件名排序，返回汇总目录中各域名及其 JSON 路径。"""
    root = Path(data_dir)
    return [(f.stem, f) for f in sorted(root.glob('*.json'))]


def stat_options(data_dir):
    """排除非款式维度，统计各选项的出现次数、取值总数和各维度组合对应的商品数。"""
    opt_count = Counter()
    opt_total = Counter()
    combos = defaultdict(int)
    for f, prod in iter_products(data_dir):
        opts = product_parser.get_sorted_options(prod, skip_options=config.SKIP_OPTIONS)
        names = tuple(o.get('name', '') for o in opts)
        combos[names] += 1
        for o in opts:
            n = o.get('name', '')
            opt_count[n] += 1
            opt_total[n] += len(o.get('values', []))
    return opt_count, opt_total, combos


def expand_cartesian(data_dir, selected_options, option_limits=None, row_limit=200, stop=None):
    """返回限量预览行、已扫描的组合总数和缺少所选维度的商品数。

    option_limits 仅用于校验。按完整维度计算组合总数，row_limit 只限制返回的预览行数。
    收到停止信号时返回已处理商品的预览和统计结果。
    """
    rows, total, missing_count = [], 0, 0
    selected = list(selected_options)
    product_parser.normalize_option_limits(option_limits)
    row_limit = max(0, int(row_limit))
    for _, prod in iter_products(data_dir):
        if stop is not None and stop.is_set():
            break
        options, prices, entries = product_parser.selected_product_combinations(
            prod, selected, config.SKIP_OPTIONS, option_limits=None,
            max_entries=max(0, row_limit - len(rows)))
        total += combination_count(len(opt['values']) for opt in options)
        names = [opt['name'] for opt in options]
        have = _expand_selected(names)
        if any(n.casefold() not in have for n in selected):
            missing_count += 1
        for entry in entries:
            values = dict(zip(names, entry['combo']))
            color_value = next((values[name] for name in names if product_parser.is_color_name(name)), '')
            rows.append({
                'handle': prod.get('handle') or unquote(urlsplit(prod.get('url', '')).path).rstrip('/').split('/')[-1],
                'title': prod.get('title', ''),
                'variant_title': ' / '.join(entry['combo']),
                'price': prices['price'],
                'compare_at_price': prices['compare_at_price'],
                'currency': prices['currency'],
                'image_url': entry['image_url'],
                'image_status': entry['image_status'],
                **{name: values.get(name, color_value if product_parser.is_color_name(name) else '') for name in selected},
            })
    return rows, total, missing_count


def build_ten_field_rows(data_dir, selected_options=None, option_limits=None,
                         color_images_only=False, failures=None, output_products=None,
                         gallery_image_limit=4):
    """批量生成商品表行，返回有效行列表和跳过的商品数。

    遇到 InvalidProductError 时跳过该商品，其他异常交给调用方处理。
    若提供 failures 或 output_products，则分别向其中追加失败原因或与导出行对应的商品记录。
    """
    rows, invalid = [], 0
    for f, prod in iter_products(data_dir):
        url = prod['url']
        try:
            rows.extend(option_split.parse_product_rows(
                {'product': prod}, selected_options=selected_options,
                option_limits=option_limits, color_images_only=color_images_only,
                output_products=output_products, gallery_image_limit=gallery_image_limit))
        except product_parser.InvalidProductError as exc:
            invalid += 1
            if failures is not None:
                failures.append(f"{f.name}：{prod.get('title', '')} | {url} | {exc}")
            print(f'[跳过商品] {prod.get("title", "")} | {url} | {exc}')
    if invalid:
        print(f'[导出统计] {data_dir}：{len(rows)} 行可导出，数据或币种无效跳过 {invalid} 个')
    return rows, invalid
