# -*- coding: utf-8 -*-
"""商品描述编辑器入口（双击 / python 运行均可，支持 JSON 与 CSV）。

在工具栏「打开文件」中按后缀自动识别格式：
- `.json`：V2 商品汇总 JSON（编辑 `body_html`）；
- `.csv`：WooCommerce 商品 CSV（编辑描述列，仅 variable / simple 行可改）。
实现在 description_editor.py、document.py、csv_store.py、html_renderer.py、
workbench_ui.py 等同目录模块中。
"""

from pathlib import Path
import sys

_here = Path(__file__).resolve().parent
if str(_here) not in sys.path:
    sys.path.insert(0, str(_here))

from description_editor import main

if __name__ == "__main__":
    main()
