# -*- coding: utf-8 -*-
"""离线英译中对照模块（纯逻辑，不依赖 tkinter）。

引擎：Argos `translate-en_zh-1_9`（OPUS-MT）经 CTranslate2 int8 量化后的本地模型，
配合 SentencePiece 词表在 CPU 上离线推理；依赖仅 `ctranslate2` 与 `sentencepiece`。

职责：
1. `extract_units(html)`：把描述 HTML 拆成带字符偏移的块级文本单元
   （p / li / 标题 / 引用 / dt / dd / figcaption / pre，以及表格单元格与整行），
   偏移直接对应编辑器源码区，用于点译文定位原文；
2. `TranslationService`：懒加载本地模型，按句批量翻译；磁盘缓存
   （`translation_cache.json`）按段缓存模型结果；内置术语表先匹配固定文案与字段名，
   减少模型直译造成的误读；
3. 全部只读：不改写、不返回 HTML，译文只用于界面展示。
"""

import hashlib
import json
import os
import re
import sys
import threading
from html.parser import HTMLParser
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 打包为单文件 exe 后 __file__ 位于临时解压目录；术语表与缓存应放在 exe 同级目录。
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BASE


def _resolve_glossary_path():
    for base in (APP_DIR, BASE):
        path = base / "translation_glossary.json"
        if path.is_file():
            return path
    return APP_DIR / "translation_glossary.json"


GLOSSARY_PATH = _resolve_glossary_path()
MODEL_ID = "argos-en_zh-1_9-int8"
CACHE_VERSION = 1
MAX_CACHE_ITEMS = 60000


def _resolve_model_dir():
    """定位模型目录：优先 exe 同级（打包后），其次工具目录。"""
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "models" / "en-zh")
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass) / "models" / "en-zh")
    candidates.append(BASE / "models" / "en-zh")
    for path in candidates:
        if (path / "model").is_dir() and (path / "sentencepiece.model").is_file():
            return path
    return candidates[-1]


MODEL_DIR = _resolve_model_dir()
MODEL_PATH = MODEL_DIR / "model"
SP_PATH = MODEL_DIR / "sentencepiece.model"

CELL_TAGS = {"td", "th"}
BLOCK_TAGS = {
    "p", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "dt", "dd", "figcaption", "pre",
}
SKIP_TAGS = {"script", "style", "noscript", "template"}


class TranslationError(Exception):
    """翻译不可用或执行失败（消息面向用户，可直接展示）。"""


class TranslationCancelled(TranslationError):
    """任务在后台被新任务取代时抛出，不展示给用户。"""


def _clean(text):
    return " ".join((text or "").split())


def _kind_of(tag):
    if len(tag) == 2 and tag[0] == "h" and tag[1].isdigit():
        return "标题"
    if tag == "li":
        return "列表项"
    if tag in ("td", "th"):
        return "单元格"
    if tag == "tr":
        return "表格行"
    if tag in ("dt", "dd"):
        return "术语"
    if tag == "blockquote":
        return "引用"
    return "段落"


class _UnitExtractor(HTMLParser):
    """带字符偏移的文本单元提取器（只读）。

    偏移按 `html` 字符串的字符下标计算，覆盖单元对应的完整标签区间，
    方便点击译文时在源码区整段选中。
    """

    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source = source
        self._line_offsets = [0]
        for i, ch in enumerate(source):
            if ch == "\n":
                self._line_offsets.append(i + 1)
        self.units = []
        self._stack = []   # [tag, chunks, start_offset]
        self._row = None   # {"cells": [...], "start": int}
        self._loose = []   # [chunks, start]
        self._skip = 0

    # -- 偏移换算 ------------------------------------------------------
    def _offset(self):
        line, col = self.getpos()
        if line - 1 < len(self._line_offsets):
            return min(len(self.source), self._line_offsets[line - 1] + col)
        return len(self.source)

    def _tag_end(self, start):
        """当前起始标签（<…>）结束后的偏移。"""
        pos = self.source.find(">", start)
        return len(self.source) if pos < 0 else pos + 1

    # -- 事件 ----------------------------------------------------------
    def _append_text(self, data):
        if self._stack:
            self._stack[-1][1].append(data)
        else:
            if not self._loose:
                self._loose = [[], self._offset()]
            self._loose[0].append(data)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        pos = self._offset()
        if tag == "br":
            self._append_text(" ")
        elif tag == "tr":
            self._flush_loose()
            self._row = {"cells": [], "start": pos}
        elif tag in CELL_TAGS or tag in BLOCK_TAGS:
            self._flush_loose()
            self._stack.append([tag, [], pos])

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self._skip or tag in SKIP_TAGS:
            return
        if tag == "br":
            self._append_text(" ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        start = self._offset()
        end = self._tag_end(start)
        if tag in CELL_TAGS and self._stack and self._stack[-1][0] == tag:
            _t, chunks, open_pos = self._stack.pop()
            text = _clean("".join(chunks))
            if self._row is not None:
                if text:
                    self._row["cells"].append(text)
            elif text:
                self.units.append({"kind": "单元格", "text": text, "start": open_pos, "end": end})
            return
        if tag in BLOCK_TAGS and self._stack and self._stack[-1][0] == tag:
            _t, chunks, open_pos = self._stack.pop()
            text = _clean("".join(chunks))
            if text:
                self.units.append({"kind": _kind_of(tag), "text": text, "start": open_pos, "end": end})
            return
        if tag == "tr":
            if self._row and self._row["cells"]:
                self.units.append({
                    "kind": "表格行",
                    "text": " ｜ ".join(self._row["cells"]),
                    "start": self._row["start"],
                    "end": end,
                })
            self._row = None

    def _flush_loose(self):
        if not self._loose:
            return
        chunks, start = self._loose
        self._loose = []
        text = _clean("".join(chunks))
        if text:
            self.units.append({"kind": "段落", "text": text, "start": start, "end": len(self.source)})

    def handle_data(self, data):
        if not self._skip:
            self._append_text(data)

    def close(self):
        super().close()
        while self._stack:
            tag, chunks, open_pos = self._stack.pop()
            text = _clean("".join(chunks))
            if text:
                self.units.append({"kind": _kind_of(tag), "text": text,
                                   "start": open_pos, "end": len(self.source)})
        self._flush_loose()


def extract_units(html):
    """把描述 HTML 拆成 [{kind, text, start, end}, ...]，顺序与文档一致。"""
    source = html or ""
    parser = _UnitExtractor(source)
    try:
        parser.feed(source)
        parser.close()
    except Exception:
        return []
    return parser.units


# ----------------------------------------------------------------------
# 模型推理
# ----------------------------------------------------------------------
_SENT_RE = re.compile(
    r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[✔•▪●◆■□★✓])|(?<=[。！？])|(?=[✔•▪●◆■□★✓])"
)


def _needs_translation(text):
    """像编号/代码/纯数字的串不送模型：模型对这类输入会胡言乱语。

    全大写多词短语（如 STANDARD SHIPPING）是正常标题，照常翻译；
    含数字的全大写串（SKU 编号等）与单个短词（XL 等）跳过。
    """
    t = (text or "").strip()
    if not re.search(r"[A-Za-z]", t):
        return False
    if re.search(r"[a-z]", t):
        return True
    if re.search(r"\d", t):
        return False
    words = re.findall(r"[A-Za-z]+", t)
    return len(words) >= 2 and any(len(w) >= 2 for w in words)


def split_sentences(text):
    """按句末标点切句，用于把过长段落拆成模型可处理的句子。"""
    parts = [s.strip() for s in _SENT_RE.split(text) if s and s.strip()]
    return parts or [text.strip()]


def model_status(model_dir=None):
    """检查本地模型与依赖是否就绪，返回 (是否可用, 说明文本)。"""
    mdir = Path(model_dir) if model_dir else MODEL_DIR
    if not (mdir / "model").is_dir() or not (mdir / "sentencepiece.model").is_file():
        return False, (f"未找到本地翻译模型：\n{mdir}\n\n"
                       "请将 Argos translate-en_zh-1_9 模型解压到该目录"
                       "（需包含 model/ 与 sentencepiece.model）。")
    missing = []
    for name in ("ctranslate2", "sentencepiece"):
        try:
            __import__(name)
        except Exception:
            missing.append(name)
    if missing:
        return False, ("缺少本地翻译依赖：" + "、".join(missing) +
                       "\n请执行：\npip install ctranslate2 sentencepiece")
    return True, f"本地模型就绪：{mdir}"


class LocalTranslator:
    """CTranslate2 + SentencePiece 的最小封装（与 Argos 包内推理流程一致）。"""

    def __init__(self, model_dir=None, threads=None):
        mdir = Path(model_dir) if model_dir else MODEL_DIR
        model_path = mdir / "model"
        sp_path = mdir / "sentencepiece.model"
        if not model_path.is_dir() or not sp_path.is_file():
            raise TranslationError(f"未找到本地翻译模型：{mdir}")
        try:
            import ctranslate2
            import sentencepiece as spm
        except Exception as e:  # 依赖缺失
            raise TranslationError(
                "缺少本地翻译依赖（ctranslate2 / sentencepiece），请执行：\n"
                "pip install ctranslate2 sentencepiece") from e
        if threads is None:
            threads = max(1, min(4, os.cpu_count() or 4))
        self.sp = spm.SentencePieceProcessor(model_file=str(sp_path))
        self.engine = ctranslate2.Translator(
            str(model_path), device="cpu", compute_type="int8",
            intra_threads=threads, inter_threads=1,
        )

    def translate_sentences(self, sentences, batch_size=16):
        out = [""] * len(sentences)
        todo = [i for i, s in enumerate(sentences) if _needs_translation(s)]
        for start in range(0, len(todo), batch_size):
            idxs = todo[start:start + batch_size]
            # 仅全大写文本转小写再送模型（全大写标题直译质量明显更差，如 STANDARD SHIPPING）；
            # 正常大小写句子保持原样，否则专有名词与句首大写会丢失语境。
            tokenized = [
                self.sp.encode(sentences[i].lower() if sentences[i].isupper() else sentences[i],
                               out_type=str)
                for i in idxs
            ]
            results = self.engine.translate_batch(
                tokenized, beam_size=1, max_batch_size=32, batch_type="tokens",
                max_decoding_length=400, no_repeat_ngram_size=3,
                replace_unknowns=True, length_penalty=0.2,
            )
            for i, r in zip(idxs, results):
                # 解码方式与 Argos 包内 SentencePieceTokenizer.decode 一致，去掉 ▁ 标记
                zh = self.sp.decode_pieces(r.hypotheses[0]).replace("▁", " ").strip()
                # 模型偶发复读/幻觉：译文比原文长很多就判为失败（调用方回退展示原文）
                if len(zh) > len(sentences[i]) + 10:
                    zh = ""
                out[i] = zh
        return out

    def translate_texts(self, texts, batch_size=16, cancel_event=None):
        """逐段翻译：段内先切句，批量送模型，再按段拼回中文。"""
        sentences, owners = [], []
        for idx, text in enumerate(texts):
            if cancel_event is not None and cancel_event.is_set():
                raise TranslationCancelled("cancelled")
            for s in split_sentences(text):
                sentences.append(s)
                owners.append(idx)
        translated = self.translate_sentences(sentences, batch_size=batch_size)
        out = [""] * len(texts)
        for owner, zh in zip(owners, translated):
            out[owner] += zh
        return out


# ----------------------------------------------------------------------
# 术语表 / 缓存
# ----------------------------------------------------------------------
def _norm_key(text):
    return " ".join((text or "").split()).lower()


class Glossary:
    """内置术语表：固定整句、字段名、常见取值三层精确匹配。"""

    def __init__(self, path=None):
        self.phrases = {}
        self.labels = {}
        self.terms = {}
        self.context_terms = {}
        self.load(path or GLOSSARY_PATH)

    def load(self, path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return
        for attr in ("phrases", "labels", "terms"):
            raw = data.get(attr) or {}
            target = getattr(self, attr)
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, str):
                    target[_norm_key(k)] = v
        raw_ctx = data.get("context_terms") or {}
        for label, mapping in raw_ctx.items():
            if not isinstance(mapping, dict):
                continue
            cleaned = {}
            for k, v in mapping.items():
                if isinstance(k, str) and isinstance(v, str):
                    cleaned[_norm_key(k)] = v
            if cleaned:
                self.context_terms[_norm_key(label)] = cleaned

    def phrase(self, text):
        key = _norm_key(text)
        for candidate in (key, key.rstrip(":：.。 ")):
            value = self.phrases.get(candidate)
            if value is not None:
                return value
        return None

    def label(self, text):
        return self.labels.get(_norm_key(text).rstrip(":："))

    def term(self, text):
        return self.terms.get(_norm_key(text).rstrip(":：.。"))

    def context_term(self, label, text):
        mapping = self.context_terms.get(_norm_key(label))
        if not mapping:
            return None
        return mapping.get(_norm_key(text).rstrip(":：.。"))


def default_cache_roots():
    """缓存候选目录：先程序目录，若不可写退回本地应用数据目录。"""
    roots = [APP_DIR]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "DescriptionEditor")
    return roots


def cache_path():
    for root in default_cache_roots():
        try:
            root.mkdir(parents=True, exist_ok=True)
            probe = root / ".translation_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return root / "translation_cache.json"
        except Exception:
            continue
    return APP_DIR / "translation_cache.json"


def _cache_key(text):
    return hashlib.sha1((MODEL_ID + "\n" + text).encode("utf-8")).hexdigest()


_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 /&'()\-]{0,38}?)\s*[:：]\s*(.*)$", re.S)


class TranslationService:
    """对外统一入口：术语校正 + 磁盘缓存 + 本地模型批量翻译。"""

    def __init__(self, model_dir=None, cache_file=None, threads=None, glossary=None):
        self.model_dir = Path(model_dir) if model_dir else MODEL_DIR
        self.cache_file = Path(cache_file) if cache_file else cache_path()
        self.threads = threads
        self.glossary = glossary or Glossary()
        self._translator = None
        self._lock = threading.Lock()
        self._cache = self._load_cache()
        self._cache_dirty = False
        self.last_stats = {}

    # -- 模型 ----------------------------------------------------------
    def _ensure_model(self):
        if self._translator is None:
            ok, msg = model_status(self.model_dir)
            if not ok:
                raise TranslationError(msg)
            self._translator = LocalTranslator(self.model_dir, threads=self.threads)
        return self._translator

    # -- 缓存 ----------------------------------------------------------
    def _load_cache(self):
        try:
            data = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        if data.get("version") != CACHE_VERSION or data.get("model") != MODEL_ID:
            return {}
        items = data.get("items")
        return dict(items) if isinstance(items, dict) else {}

    def save_cache(self):
        if not self._cache_dirty:
            return
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_file.with_suffix(".tmp")
            payload = {"version": CACHE_VERSION, "model": MODEL_ID, "items": self._cache}
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.cache_file)
            self._cache_dirty = False
        except Exception:
            pass

    # -- 翻译计划（术语 + 分段） ----------------------------------------
    def _cell_plan(self, text, context=None):
        """单元格 / 取值的计划：上下文取值、术语命中则固定，并列取值拆分，否则送模型。"""
        text = text.strip()
        if not text:
            return ("fixed", "")
        hit = self.glossary.phrase(text)
        if hit is not None:
            return ("fixed", hit)
        if context:
            override = self.glossary.context_term(context, text)
            if override is not None:
                return ("fixed", override)
        hit = self.glossary.term(text)
        if hit is not None:
            return ("fixed", hit)
        if " / " in text:
            parts = [p.strip() for p in text.split(" / ")]
            if len(parts) > 1 and all(parts):
                return ("join", [self._cell_plan(p, context) for p in parts], " / ")
        if not _needs_translation(text):
            return ("keep", text)
        return ("model", text)

    def _plan(self, text):
        raw = (text or "").strip()
        if not raw:
            return ("fixed", "")
        hit = self.glossary.phrase(raw)
        if hit is not None:
            return ("fixed", hit)
        # 表格行：按单元格分开处理，避免模型把全角分隔符译成乱码
        if " ｜ " in raw:
            cells = [c.strip() for c in raw.split(" ｜ ")]
            if len(cells) > 1:
                return ("join", [self._cell_plan(c) for c in cells], " ｜ ")
        m = _LABEL_RE.match(raw)
        if m:
            label, value = m.group(1).strip(), m.group(2).strip()
            lzh = self.glossary.label(label)
            if lzh is not None:
                if not value:
                    return ("fixed", lzh + "：")
                return ("label", lzh + "：", self._cell_plan(value, context=label))
        return self._cell_plan(raw)

    @staticmethod
    def _collect_models(plan, out):
        if plan is None:
            return
        tag = plan[0]
        if tag == "model":
            out.append(plan[1])
        elif tag == "join":
            for p in plan[1]:
                TranslationService._collect_models(p, out)
        elif tag == "label":
            TranslationService._collect_models(plan[2], out)

    @staticmethod
    def _resolve(plan, translated):
        tag = plan[0]
        if tag in ("fixed", "keep"):
            return plan[1]
        if tag == "model":
            return translated.get(plan[1]) or plan[1]  # 模型失败时回退展示原文，仍可定位
        if tag == "join":
            return plan[2].join(TranslationService._resolve(p, translated) for p in plan[1])
        if tag == "label":
            return plan[1] + TranslationService._resolve(plan[2], translated)
        return ""

    # -- 对外翻译 ------------------------------------------------------
    def translate_units(self, units, cancel_event=None):
        return self.translate_texts([u["text"] for u in units], cancel_event=cancel_event)

    def translate_texts(self, texts, cancel_event=None):
        """把若干段文本译为中文，返回与输入等长的列表。

        术语命中的段不经过模型；其余分段经缓存与模型批量翻译，失败时回退原文。
        """
        plans = [self._plan(t) for t in texts]
        needed = []
        fixed_count = 0
        for plan in plans:
            before = len(needed)
            self._collect_models(plan, needed)
            if len(needed) == before:
                fixed_count += 1
        # 去重并保序
        unique = list(dict.fromkeys(needed))

        translated = {}
        misses = []
        hits = 0
        for text in unique:
            key = _cache_key(text)
            if key in self._cache:
                translated[text] = self._cache[key]
                hits += 1
            else:
                misses.append(text)

        if misses:
            with self._lock:
                engine = self._ensure_model()
                results = {}
                if cancel_event is not None and cancel_event.is_set():
                    raise TranslationCancelled("cancelled")
                # 长段按句切分后一起批量翻译；translate_texts 返回段级结果
                results = engine.translate_texts(misses, cancel_event=cancel_event)
            for text, zh in zip(misses, results):
                translated[text] = zh
                self._cache[_cache_key(text)] = zh
                self._cache_dirty = True
            if len(self._cache) > MAX_CACHE_ITEMS:
                for key in list(self._cache.keys())[:len(self._cache) - MAX_CACHE_ITEMS // 2]:
                    self._cache.pop(key, None)
            self.save_cache()

        outputs = [self._resolve(plan, translated) for plan in plans]
        self.last_stats = {
            "units": len(texts),
            "glossary_only": fixed_count,
            "model_segments": len(unique),
            "cache_hits": hits,
        }
        return outputs

    def status(self):
        return model_status(self.model_dir)
