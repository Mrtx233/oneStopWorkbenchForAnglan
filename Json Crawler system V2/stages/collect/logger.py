"""提供线程安全的采集日志出口，将消息写入原始标准输出以便 worker 转发。"""
import sys
import threading
import traceback

_lock = threading.RLock()
_REAL_STDOUT = sys.stdout


def log(msg: str = "") -> None:
    """为消息补齐末尾换行并在锁内写入原始标准输出，忽略写入异常以免打断采集。"""
    text = "" if msg is None else str(msg)
    if not text.endswith("\n"):
        text += "\n"
    with _lock:
        try:
            _REAL_STDOUT.write(text)
        except Exception:
            pass


def log_exc(prefix: str = "") -> None:
    """格式化并输出当前异常的完整追踪信息；可选前缀用于标识错误来源。"""
    text = traceback.format_exc()
    if prefix:
        text = f"{prefix}{text}"
    log(text.rstrip("\n"))
