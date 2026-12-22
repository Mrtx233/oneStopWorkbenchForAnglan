# -*- coding: utf-8 -*-
"""CSV 商品描述编辑器入口（双击 / python 运行均可）。

实现在 description_editor.py、html_renderer.py、html_format.py、csv_store.py
等同目录模块中，与「Description Design」JSON 版完全独立。
"""

from pathlib import Path
import sys

_here = Path(__file__).resolve().parent
if str(_here) not in sys.path:
    sys.path.insert(0, str(_here))

from description_editor import main

if __name__ == "__main__":
    main()
