"""读取一行设置，在独立进程中运行指定阶段，向 stdout 报告事件。"""
import json
from pathlib import Path
import sys
import threading
import traceback

from app.constants import PREFIX


def stage_runner(stage):
    """按任务编号延迟导入并返回对应的阶段入口，编号未知时抛出 ValueError。"""
    if stage == 1:
        from stages.collect.entry import run
    elif stage == 2:
        from stages.scrape.entry import run
    elif stage == 3:
        from stages.analyze.entry import run
    elif stage == 4:
        from stages.price.entry import run
    elif stage == 5:
        from stages.split.entry import run
    elif stage == 6:
        from stages.images.entry import run
    else:
        raise ValueError(f'未知阶段：{stage}')
    return run


def emit(kind, **values):
    """将事件类型和数据编码为带协议前缀的单行 JSON，写入标准输出并立即刷新。"""
    print(PREFIX + json.dumps({'kind': kind, **values}, ensure_ascii=False), flush=True)


def main():
    """从标准输入读取配置，运行命令行指定的阶段并发送结果事件。

    阶段未返回状态时默认成功，收到停止信号时优先报告停止。
    退出码 0、1、2、3 分别表示成功、失败、停止和部分失败。
    """
    settings = json.loads(sys.stdin.readline())
    stage = int(sys.argv[1])
    stop = threading.Event()
    finished = threading.Event()
    stop_path = Path(sys.argv[2])

    def listen():
        """在任务结束前轮询停止文件，发现文件时设置阶段停止事件并退出。"""
        while not finished.wait(0.1):
            if stop_path.exists():
                stop.set()
                return

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    try:
        outcome = stage_runner(stage)(settings, stop, emit)
        outcome = 'stopped' if stop.is_set() else (outcome or 'success')
        if outcome not in ('success', 'partial', 'failed', 'stopped'):
            raise ValueError(f'未知阶段结果：{outcome}')
        emit('result', status=outcome)
        return {'success': 0, 'partial': 3, 'failed': 1, 'stopped': 2}[outcome]
    except BaseException as exc:
        traceback.print_exc()
        emit('result', status='stopped' if stop.is_set() else 'failed', message=str(exc))
        return 2 if stop.is_set() else 1
    finally:
        finished.set()
        listener.join()


if __name__ == '__main__':
    raise SystemExit(main())
