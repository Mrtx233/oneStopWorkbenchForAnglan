"""停止检查。"""


def stopped(stop):
    """判断可选停止事件是否已置位；未提供事件时返回 False。"""
    return stop is not None and stop.is_set()
