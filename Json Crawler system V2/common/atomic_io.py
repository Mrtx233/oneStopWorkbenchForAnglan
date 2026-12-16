"""通过同目录临时文件安全地更新阶段产物。"""
import os
import tempfile
import time
from pathlib import Path

_REPLACE_RETRIES = 5
_REPLACE_RETRY_DELAY = 0.2


def _replace_with_retry(temporary, target):
    """用临时文件替换目标。仅对 PermissionError 逐次延长等待时间后重试，耗尽次数时抛出最后一次异常。"""
    last_exc = None
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(temporary, target)
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt < _REPLACE_RETRIES - 1:
                time.sleep(_REPLACE_RETRY_DELAY * (attempt + 1))
    raise last_exc


def replace_file(target, writer, suffix):
    """让 writer 写入目标目录下带指定后缀的临时文件，成功后原子替换目标并返回目标路径。

    写入前创建必要的父目录，结束时清理临时文件。写入失败不会覆盖原有目标。
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f'.{target.stem}_', suffix=suffix, dir=target.parent)
    os.close(fd)
    try:
        writer(temporary)
        _replace_with_retry(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return target
