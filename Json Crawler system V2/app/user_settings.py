"""保存和恢复本机使用的项目位置和工作台选项。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS_PATH = ROOT / 'user_settings.json'


def load_user_settings():
    """读取本机设置字典，文件访问失败、JSON 语法错误或顶层不是对象时返回空字典。"""
    try:
        data = json.loads(SETTINGS_PATH.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def save_user_settings(data):
    """以 UTF-8 写入本机设置，忽略文件系统错误以免中断当前操作。"""
    try:
        SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError:
        pass
