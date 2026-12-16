"""阶段 03 入口：汇总统计、组合预览、每域名十字段 CSV。"""
import csv
import json
from pathlib import Path
from common.atomic_io import replace_file

from . import analyzer, option_split, product_parser, config


def run(settings, stop, emit):
    """校验分析参数并上报选项统计，按操作类型预览前 200 个组合或分域名导出 CSV 和 JSON。

    预览只发送事件，不写文件。预览结束或在开始处理某个域名前检测到停止信号时返回 None。
    每个域名先写配套 JSON，再写 CSV。导出成功返回 success，有失败记录时返回 partial，
    没有任何域名导出成功时抛出 ValueError。
    """
    source = Path(settings['project']) / 'Json' / 'Data Analysis'
    groups = analyzer.domain_groups(source)
    if not groups:
        raise ValueError('Data Analysis 目录没有汇总 JSON，请先运行阶段二')
    selected = settings.get('options', ['Color', 'Size'])
    limits = product_parser.normalize_option_limits(settings.get('option_limits'))
    color_images_only = bool(settings.get('color_images_only'))
    gallery_image_limit = settings.get('gallery_image_limit', 4)
    if isinstance(gallery_image_limit, bool):
        raise ValueError('无颜色补图数必须是 0 或更大的整数')
    if isinstance(gallery_image_limit, int):
        pass
    elif isinstance(gallery_image_limit, str) and gallery_image_limit.strip().isdecimal():
        gallery_image_limit = int(gallery_image_limit.strip())
    else:
        raise ValueError('无颜色补图数必须是 0 或更大的整数')
    if gallery_image_limit < 0:
        raise ValueError('无颜色补图数必须是 0 或更大的整数')
    if limits:
        print(f'属性上限（每行最多 N 个，多余拆行）：{limits}', flush=True)
    if color_images_only:
        print('拆色不补相册：src_links 只保留本件颜色图', flush=True)
    counts, totals, combos = analyzer.stat_options(source)
    selected = option_split.select_option_names(
        selected, (name for name, total in totals.items() if total > 0),
        include_other=bool(settings.get('include_other_options', False)),
    )
    if settings.get('include_other_options', False):
        print(f'其他维度参与组合，本轮选项：{selected}', flush=True)
    emit('stats', options=dict(counts), totals=dict(totals), products=sum(combos.values()))
    if settings.get('action') == 'preview':
        rows, total, missing = analyzer.expand_cartesian(
            source, selected, option_limits=limits, row_limit=200, stop=stop)
        if not stop.is_set():
            emit('preview', rows=rows, total=total, missing=missing)
        return
    output = Path(settings['project']) / 'CSV'
    output.mkdir(parents=True, exist_ok=True)
    exported = 0
    failures = []
    for index, (domain, path) in enumerate(groups, 1):
        if stop.is_set():
            return
        try:
            products = []
            rows, skipped = analyzer.build_ten_field_rows(
                path, selected_options=selected, option_limits=limits,
                color_images_only=color_images_only, failures=failures,
                output_products=products, gallery_image_limit=gallery_image_limit)
            if not rows:
                print(f'跳过空文件：{path}', flush=True)
                continue
            target = output / f'{domain}_style.csv'
            json_target = target.with_suffix('.json')
            def _write_products(tmp_path):
                """将与当前域名 CSV 各行对应的商品记录写入临时 JSON，供后续同步切分。"""
                with open(tmp_path, 'w', encoding='utf-8') as f:
                    json.dump(products, f, ensure_ascii=False, indent=2)
            replace_file(json_target, _write_products, '.json')
            def _write(tmp_path):
                """按配置的字段顺序写入带 BOM 的临时 CSV，缺失的字段留空。"""
                with open(tmp_path, 'w', newline='', encoding='utf-8-sig') as f:
                    writer = csv.writer(f)
                    writer.writerow(config.CSV_FIELDS)
                    for row in rows:
                        writer.writerow([row.get(c, '') for c in config.CSV_FIELDS])
            replace_file(target, _write, '.csv')
            exported += 1
            emit('progress', current=index, total=len(groups), text=f'{domain}：{len(rows)} 行，跳过 {skipped} 个')
            emit('artifact', path=str(target), text='十字段表')
            emit('artifact', path=str(json_target), text='十字段表对应商品 JSON')
        except Exception as exc:
            failures.append(f'{domain}：{exc}')
            print(f'导出失败，跳过 {domain}：{exc}', flush=True)
    if failures:
        fail_path = output / '_stage03_failures.txt'
        replace_file(fail_path, lambda path: Path(path).write_text('\n'.join(failures), encoding='utf-8'), '.txt')
        emit('artifact', path=str(fail_path), text='阶段三失败清单')
    else:
        (output / '_stage03_failures.txt').unlink(missing_ok=True)
    if not exported:
        raise ValueError('没有可导出的商品')

    return 'partial' if failures else 'success'
