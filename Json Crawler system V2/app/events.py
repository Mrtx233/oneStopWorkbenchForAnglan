"""把 worker 输出分成界面可消费的事件和原始日志行。"""
import json
from math import isfinite

from .constants import PREFIX


def _valid(event):
    if not isinstance(event, dict):
        return False
    kind = event.get('kind')
    if kind == 'log':
        return isinstance(event.get('text'), str)
    if kind == 'artifact':
        return isinstance(event.get('text'), str) and isinstance(event.get('path'), str)
    if kind == 'progress':
        if not isinstance(event.get('text', ''), str):
            return False
        if 'total' not in event and 'current' not in event:
            return 'text' in event  # 采集阶段也会单独发送进度文案
        current, total = event.get('current'), event.get('total')
        return (all(type(n) in (int, float) and isfinite(n) for n in (current, total))
                and (not total or isfinite(100 * current / total)))
    if kind == 'stats':
        return (type(event.get('products')) is int and isinstance(event.get('options'), dict)
                and isinstance(event.get('totals'), dict))
    if kind == 'preview':
        rows = event.get('rows')
        return (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)
                and type(event.get('total')) is int and type(event.get('missing')) is int)
    if kind == 'result':
        return (event.get('status') in ('success', 'failed', 'partial', 'stopped')
                and isinstance(event.get('message', ''), str))
    # stage 和 finished 仅由调度器生成。
    return False


def parse_line(line, stage):
    if line.startswith(PREFIX):
        try:
            event = json.loads(line[len(PREFIX):])
            if _valid(event):
                event['stage'] = stage
                return event
        except (ValueError, OverflowError, RecursionError):
            pass
    return {'kind': 'log', 'stage': stage, 'text': line}
