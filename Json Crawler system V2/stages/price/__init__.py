"""价格阶段与界面共用的输出目录名和停止信号。"""

MERGED_DIR = '合并'
RAW_DIR = '原价'
MATCH_DIR = '价格匹配'


class StopRequested(Exception):
    """用户请求停止，保留已完成的产物。"""
