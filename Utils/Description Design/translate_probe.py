# -*- coding: utf-8 -*-
"""离线英译中命令行验证脚本（Argos 英中模型 + CTranslate2 + SentencePiece）。

只做只读验证，不写回任何文件：
1. 从真实 WooCommerce CSV 取一条 variable / simple 商品描述；
2. 按 HTML 块级结构切出文本单元（p / li / 标题 / 表格行）；
3. 用本地模型批量翻译为中文，打印原文、译文与耗时。
   翻译逻辑与界面共用 translator.py（术语校正 + 磁盘缓存）。

运行：
    .venv\\Scripts\\python.exe "Utils/Description Design/translate_probe.py" [SKU] [CSV路径]
不带参数时默认取内置样本 SKU20949406（Lianne Graceful Floral Blouse）。
"""
import csv
import glob
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from translator import TranslationService, extract_units, model_status, _needs_translation

DEFAULT_SKU = "SKU20949406"
DEFAULT_CSV = glob.glob(
    r"D:\C_code\oneStopWorkbenchForAnglan\Anglan_Crawler_Data\**\wp-*imageOK*.csv",
    recursive=True,
)


def find_row(csv_path, sku):
    with open(csv_path, encoding="utf-8-sig", newline="", errors="replace") as f:
        for row in csv.DictReader(f):
            if (row.get("SKU") or "").strip() == sku:
                return row
    raise SystemExit(f"CSV 中未找到 SKU={sku}: {csv_path}")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sku = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SKU
    csv_path = sys.argv[2] if len(sys.argv) > 2 else (DEFAULT_CSV[0] if DEFAULT_CSV else "")
    if not csv_path or not os.path.exists(csv_path):
        raise SystemExit("找不到 CSV 文件，请手动传入路径")

    ok, msg = model_status()
    if not ok:
        raise SystemExit(msg)

    row = find_row(csv_path, sku)
    html = row.get("Description") or ""
    print(f"文件: {os.path.basename(csv_path)}")
    print(f"商品: {row.get('Name')}  (Type={row.get('Type')}, SKU={sku})")
    print(f"描述: {len(html)} 字符")

    units = extract_units(html)
    texts = [u["text"] for u in units]

    service = TranslationService()
    t0 = time.time()
    zh = service.translate_texts(texts)
    t_trans = time.time() - t0
    stats = service.last_stats

    print(f"提取文本单元 {len(units)} 个 · 翻译 {t_trans:.3f}s · 术语直出 {stats['glossary_only']} 段"
          f" · 模型处理 {stats['model_segments']} 段（缓存命中 {stats['cache_hits']}）")
    print("-" * 72)
    for i, (unit, cn) in enumerate(zip(units, zh), 1):
        en = unit["text"]
        print(f"[{i:02d}] {unit['kind']} [{unit['start']}:{unit['end']}]  EN: {en}")
        if _needs_translation(en) and not cn:
            cn = "（模型未给出译文）"
        print(f"              ZH: {cn}")
    print("-" * 72)
    print(f"合计: {len(units)} 段，{t_trans:.3f}s")


if __name__ == "__main__":
    main()
