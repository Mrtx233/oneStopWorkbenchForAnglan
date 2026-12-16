"""通过标准输出向工作进程回传采集异常。"""


def log_exc(prefix=""):
    """将当前异常的回溯打印到标准输出，可在回溯前附加定位信息。"""
    import traceback
    text = traceback.format_exc()
    if prefix:
        text = f"{prefix}{text}"
    print(text.rstrip("\n"))
