"""阶段 02 入口：域名链接 CSV → 域名商品汇总 JSON。"""
from pathlib import Path
from common.atomic_io import replace_file

from . import scraper_runner

INDEX_NAMES = ('links_index.csv', 'links_index.json')


def collect_input_files(json_dir):
    """返回目录第一层按路径排序的域名链接文件，排除索引和恢复副本。

    同名 CSV 优先于旧版 JSON，目录不存在时返回空列表。
    """
    files = []
    if not json_dir.is_dir():
        return files
    for path in json_dir.iterdir():
        suffix = path.suffix.lower()
        if suffix not in ('.csv', '.json') or not path.is_file():
            continue
        if path.name in INDEX_NAMES or '.recovery-' in path.name:
            continue
        if suffix == '.json' and (json_dir / (path.stem + '.csv')).exists():
            continue
        files.append(path)
    return sorted(files)


def run(settings, stop, emit):
    """采集各域名的商品并上报汇总目录，返回 success 或 partial。

    停止时直接返回 None。正常结束时更新或清除失败清单，
    运行器异常或没有有效商品时抛出异常。
    """
    project = Path(settings['project'])
    json_dir = project / 'Json'
    files = collect_input_files(json_dir)
    if not files:
        raise ValueError('Json 目录没有域名链接文件，请先运行阶段一')
    failures = []
    analysis = project / 'Json' / 'Data Analysis'
    analysis.mkdir(parents=True, exist_ok=True)

    def status(index, text, state):
        """上报带文件名的进度消息，并将失败原因加入本轮清单。"""
        if state == 'failed':
            failures.append(f'{files[index].name}：{text}')
        emit('progress', text=f'{files[index].name}：{text}')

    run_error = None
    try:
        results = scraper_runner.ScraperRunner(
            [{'path': str(p)} for p in files], str(project), stop,
            on_file_status=status,
            on_progress=lambda current, total, text: emit('progress', current=current, total=total, text=text),
            skip_positions=settings.get('skip_image_positions') or [],
            use_standard_sizes=settings.get('use_standard_sizes', False),
            keep_description_images=settings.get('keep_description_images', False),
            keep_description_tables=settings.get('keep_description_tables', False),
            description_to_ul=settings.get('description_to_ul', False),
            browser_path=settings.get('browser_path') or None,
        ).run()
    except Exception as exc:
        run_error = exc
        results = []
        failures.append(str(exc))
    if stop.is_set():
        return
    if failures:
        fail_path = analysis / '_stage02_failures.txt'
        replace_file(fail_path, lambda path: Path(path).write_text('\n'.join(failures), encoding='utf-8'), '.txt')
        emit('artifact', path=str(fail_path), text='阶段二失败清单')
        print('\n'.join(failures), flush=True)
    else:
        (analysis / '_stage02_failures.txt').unlink(missing_ok=True)
    if run_error is not None:
        raise run_error
    if not results:
        raise RuntimeError('本轮输入没有成功采集或续采的商品，请查看失败清单')
    emit('artifact', path=str(analysis), text=f'商品汇总 JSON（{len(results)} 条有效商品）')
    return 'partial' if failures else 'success'
