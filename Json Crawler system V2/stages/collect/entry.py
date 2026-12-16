"""提供阶段 01 的工作台入口，将任务设置、采集器与事件回调连接起来。"""
from pathlib import Path
from common.atomic_io import replace_file

from . import config, collector


def run(settings, stop, emit):
    """采集分类下的商品链接，向工作台报告进度、失败清单和保存结果。

    无有效分类时抛出 ValueError。采集器收尾后若收到停止信号，返回 None 并跳过产物上报。
    正常收尾时，未写入任何链接会抛出 RuntimeError，有错误或恢复副本则返回 partial，否则返回 success。
    """
    categories = collector.parse_categories(settings['categories'])
    if not categories:
        raise ValueError('请填写至少一个有效分类 URL')
    output_dir = Path(settings['project']) / 'Json'
    output_dir.mkdir(parents=True, exist_ok=True)
    cfg = config.CollectConfig(
        categories=categories, output_dir=str(output_dir),
        max_pages=int(settings.get('max_pages', 0)), xpath=settings.get('xpath', ''),
        proxy=config.PROXY_SERVER,
        browser_path=settings.get('browser_path') or None,
    )
    runner = collector.CollectorRunner(
        cfg, stop, on_progress=lambda current, total, title: emit(
            'progress', current=current, total=total, text=title),
        on_count=lambda count: emit('progress', text=f'已采集 {count} 条链接'),
    )
    runner.run()
    if stop.is_set():
        return
    report = runner.last_report
    runner.errors.extend(report.errors)
    if report.recovery_files:
        runner.errors.append("部分链接另存 recovery 文件，需恢复后再运行商品采集")
    if runner.errors:
        fail_path = output_dir / '_stage01_failures.txt'
        replace_file(fail_path, lambda path: Path(path).write_text('\n'.join(str(item) for item in runner.errors), encoding='utf-8'), '.txt')
        emit('artifact', path=str(fail_path), text='阶段一失败清单')
        for item in runner.errors:
            print(f'分类或保存警告：{item}', flush=True)
    else:
        (output_dir / '_stage01_failures.txt').unlink(missing_ok=True)
    if report.recovery_files:
        print(f'已另存 recovery 文件：{report.recovery_files}', flush=True)
    if report.written_rows <= 0:
        raise RuntimeError('没有写成任何链接，请查看日志后重试')
    emit('artifact', path=str(Path(cfg.output_dir)), text=report.describe())

    return 'partial' if runner.errors else 'success'
