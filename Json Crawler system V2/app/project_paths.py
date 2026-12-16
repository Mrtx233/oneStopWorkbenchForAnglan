"""选择工作台启动时使用的项目目录。"""
import os
from pathlib import Path

from .user_settings import ROOT, load_user_settings

REPO = ROOT.parent


def default_project_dir():
    """优先使用环境变量指定的路径，其次选择仍存在的上次项目、仓库输出目录或仓库根目录。"""
    env = os.environ.get('ANGLAN_PROJECT_DIR', '').strip()
    if env:
        return env
    saved = load_user_settings().get('last_project', '').strip()
    if saved and Path(saved).exists():
        return saved
    output = REPO / 'ANG_OUTPUT_XLSX'
    if output.is_dir():
        return str(output)
    return str(REPO)
