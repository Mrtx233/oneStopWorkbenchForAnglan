"""读取一行设置，在独立进程中运行指定阶段，向 stdout 报告事件。"""
import json
from pathlib import Path
import sys
import threading
import traceback

from app.constants import PREFIX


def stage_runner(stage):
    """按任务 ID 延迟导入，切分和图片下载分别为 5 和 6。"""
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
    # 跨进程协议：一行「前缀 + 单行 JSON」；controller 逐行解析后回灌 UI（进度、产物、日志、预览）。
    # flush 保证进度即时可见，即使子进程忘了设无缓冲也不会卡在管道里。
    print(PREFIX + json.dumps({'kind': kind, **values}, ensure_ascii=False), flush=True)


def main():
    # settings 从 stdin 读一行（父进程写完后立刻关闭，readline 即得 EOF，不会阻塞）
    settings = json.loads(sys.stdin.readline())
    stage = int(sys.argv[1])
    stop = threading.Event()      # 交给阶段 run() 的停止信号
    finished = threading.Event()  # 主流程结束标记，用于让轮询线程退出
    stop_path = Path(sys.argv[2]) # 父进程 stop() 时 touch 的文件

    def listen():
        # 停止靠「文件是否存在」跨进程传递：每 0.1 秒看一次；
        # wait(0.1) 兼作休眠，任务一结束就退出轮询，不遗留线程。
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
        # 退出码约定：0=成功，3=部分失败，2=被停止，1=失败；controller 会结合 result 事件一起判定
        return {'success': 0, 'partial': 3, 'failed': 1, 'stopped': 2}[outcome]
    except BaseException as exc:
        # 捕获 BaseException：浏览器/DrissionPage 异常退出时可能抛非 Exception 子类，
        # 也必须转成 failed 事件回传，否则 UI 会一直停在「运行中」。
        traceback.print_exc()
        emit('result', status='stopped' if stop.is_set() else 'failed', message=str(exc))
        return 2 if stop.is_set() else 1
    finally:
        finished.set()    # 通知 listen 线程收工
        listener.join()   # 等它退出，让解释器干净结束（daemon 只是兜底）


if __name__ == '__main__':
    # 把 main() 的返回值作为进程退出码，controller 的 process.wait() 读到的就是它
    raise SystemExit(main())
