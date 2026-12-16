"""只读款式源表，按列名合并到独立的输出目录。"""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

import pandas as pd

from common.atomic_io import replace_file
from common.stop import stopped
from . import MATCH_DIR, MERGED_DIR, RAW_DIR, StopRequested
from .styles_utils import read_style_csv


@dataclass(frozen=True)
class OutputPaths:
    base_dir: Path
    merged: Path
    raw: Path
    matched: Path
    unused: Path


def _directory_tables(source_dir):
    """整项目只读首层款式表。明确选择某个切分目录时，只取该份同名 CSV。"""
    if source_dir.name.casefold() == 'csv':
        folder = source_dir.parent
        if (re.fullmatch(r'.+_style_[0-9]+', folder.name, re.IGNORECASE)
                or folder.parent.name.casefold().endswith('_style_按title拆分')):
            part = source_dir / f'{folder.name}.csv'
            if not part.is_file():
                raise ValueError(f'找不到切分表 {part}，请直接选择要处理的 CSV 文件')
            return [part]

    tables = sorted(
        path for path in source_dir.iterdir()
        if path.name.casefold().endswith('_style.csv')
        and not path.name.casefold().startswith(('~$', '.', 'wp-'))
        and path.is_file()
    )
    if not tables:
        raise ValueError(f'{source_dir} 首层没有可合并的 *_style.csv，请选择款式表目录或单个 CSV 文件')
    return tables


def run(input_file, stop=None):
    """读取项目目录、CSV 目录或单表，校验并补齐摘要后写入合并副本。"""
    source = Path(input_file).expanduser().absolute()
    if not source.exists():
        raise ValueError(f'输入不存在：{source}')
    directory_mode = source.is_dir()
    if directory_mode:
        source_dir = source
        if source.name.casefold() != 'csv' and (source / 'CSV').is_dir():
            source_dir = source / 'CSV'
        tables = _directory_tables(source_dir)
    else:
        if not source.is_file() or source.suffix.casefold() != '.csv' or source.name.startswith(('~$', '.')):
            raise ValueError(f'请选择有效的款式 CSV 文件：{source}')
        source_dir = source.parent
        tables = [source]

    base = source_dir.parent if source_dir.name.casefold() == 'csv' else source_dir
    merged_stem = (base.name if directory_mode else source.stem) + '_合并'
    stem = merged_stem if directory_mode else source.stem
    paths = OutputPaths(
        base_dir=base,
        merged=base / MERGED_DIR / f'{merged_stem}.csv',
        raw=base / RAW_DIR / f'{stem}_原价.csv',
        matched=base / MATCH_DIR / f'{stem}_价格匹配.csv',
        unused=base / MATCH_DIR / f'{stem}_未匹配到的价格.csv',
    )

    print(f'合并款式表：{source_dir}')
    frames = []
    for table in tables:
        if stopped(stop):
            raise StopRequested('合并款式表')
        part = read_style_csv(table)
        print(f'  {table.name}: {len(part)} 行')
        # 各表独立补齐可选列，避免合并产生的 NaN 被当成已有的 MD5。
        frames.append(_ensure_link_md5(part))
    df = pd.concat(frames, ignore_index=True).fillna('')
    for column in ('price1', 'price2'):
        df[column] = df[column].astype(object)
    if stopped(stop):
        raise StopRequested('合并款式表')
    replace_file(paths.merged, lambda path: df.to_csv(path, index=False, encoding='utf-8-sig'), '.csv')
    print(f'{len(frames)} 张表 → {len(df)} 行，已保存合并表：{paths.merged}')
    return df, paths


def _ensure_link_md5(df: pd.DataFrame) -> pd.DataFrame:
    """原地补齐缺失的 md5 并返回数据表。仅当缺少 link-href 列时改用首个非空图片地址。"""
    if 'md5' not in df.columns:
        df['md5'] = ''
    if 'link-href' not in df.columns:
        link_col = 'src_links' if 'src_links' in df.columns else None
    else:
        link_col = 'link-href'

    def _url_md5(link: str) -> str:
        """对去除首尾空白的链接按 UTF-8 计算 MD5，空链接返回空字符串。"""
        link = (link or '').strip()
        return hashlib.md5(link.encode('utf-8')).hexdigest() if link else ''

    filled = 0
    for i in range(len(df)):
        md5_val = str(df.at[i, 'md5'] or '').strip()
        if md5_val:
            continue
        raw_link = ''
        if link_col and link_col in df.columns:
            raw_link = str(df.at[i, link_col] or '').strip()
            if link_col == 'src_links':
                raw_link = next((seg for seg in raw_link.split('#') if seg.strip()), '')
        df.at[i, 'md5'] = _url_md5(raw_link)
        if df.at[i, 'md5']:
            filled += 1
    if filled:
        print(f"  已为 {filled} 行补齐链接 md5", flush=True)
    return df
