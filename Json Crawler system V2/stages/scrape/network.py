"""处理 Shopify 商品请求、店铺币种识别与美元换算。"""
import codecs
import json
import math
import os
import ssl
import time
import urllib.request
from datetime import date
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from app.project_paths import default_project_dir
from app.url_utils import normalize_request_url, normalize_url_dashes
from common.atomic_io import replace_file

try:
    import certifi
except ImportError:
    certifi = None

_exchange_rates_cache = {}
_shop_currency_cache = {}


def _valid_exchange_rates(rates):
    """筛选三位 ASCII 字母币种代码和有限正汇率，返回以大写代码为键的汇率表。"""
    if not isinstance(rates, dict):
        return {}
    valid = {}
    for currency, value in rates.items():
        code = str(currency).strip().upper()
        if isinstance(value, bool):
            continue
        try:
            rate = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if len(code) == 3 and code.isascii() and code.isalpha() and rate > 0 and math.isfinite(rate):
            valid[code] = rate
    return valid


def _read_exchange_rates_cache(path, today):
    """读取当天的美元汇率缓存，缺少当天记录时返回 None。

    当天已有记录但汇率不可用时返回空字典，避免重复请求。
    """
    try:
        payload = json.loads(path.read_text(encoding='utf-8-sig'))
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get('date') != today:
        return None
    if payload.get('status') != 'ok' or payload.get('base') != 'USD':
        return {}
    return _valid_exchange_rates(payload.get('rates'))


def _write_exchange_rates_cache(path, today, status, rates):
    """将本地日期、请求状态和美元基准汇率原子写入项目缓存。"""
    payload = {'date': today, 'base': 'USD', 'status': status, 'rates': rates}
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    replace_file(path, lambda tmp: Path(tmp).write_text(text, encoding='utf-8'), '.tmp')


def _lock_exchange_rates(file):
    """锁定独立文件以免替换汇率缓存时失去互斥保护，关闭文件句柄即可释放锁。"""
    if os.name == 'nt':
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(file.fileno(), fcntl.LOCK_EX)


def to_shopify_json_url(url):
    """规范化商品页地址并补齐 .json 后缀，去掉尾部斜杠、查询参数和片段以便去重。"""
    parsed = urlparse(normalize_request_url(url))
    path = parsed.path.rstrip("/")
    if not path.endswith(".json"):
        path = f"{path}.json"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def group_targets_by_json_url(targets):
    """按商品 JSON 地址去重，返回分组字典和重复条数。

    每组保留首条记录的分类、MD5 和去除查询参数及片段的商品页地址。空链接不参与计数。
    """
    json_url_groups = {}
    duplicate_product_count = 0
    for title, url, md5 in targets:
        original_url = normalize_request_url(url)
        if not original_url:
            continue
        json_url = to_shopify_json_url(original_url)
        if json_url in json_url_groups:
            duplicate_product_count += 1
            continue
        title_text = str(title).strip() if title is not None else ""
        json_url_groups[json_url] = {
            "title": title_text,
            "md5": str(md5 or "").strip(),
            "original_url": urlunparse(
                urlparse(original_url)._replace(query="", fragment="")
            ),
        }
    return json_url_groups, duplicate_product_count


def _declared_charset(response):
    """从响应头 Content-Type 中提取 charset，缺失或非法时返回空字符串。"""
    try:
        headers = getattr(response, 'headers', None) or {}
        content_type = str(headers.get('Content-Type') or headers.get('content-type') or '')
        charset = content_type.partition('charset=')[2].split(';', 1)[0].strip().strip('"\'')
        if charset:
            codecs.lookup(charset)
            return charset
    except (AttributeError, LookupError, TypeError, ValueError):
        pass
    return ''


def _parse_response_body(response):
    """直接解析监听到的原始响应体，避免浏览器渲染导致编码损坏。

    DrissionPage 的 response.body 在响应为 JSON 时可能已是 dict/list，
    base64 响应则为 bytes。按 UTF-8（含 BOM）、响应头声明编码、GB18030
    的顺序尝试解码并解析 JSON，任一成功即返回解析结果；全部失败返回 None。
    """
    body = getattr(response, 'body', None)
    if body is None:
        return None
    if isinstance(body, (dict, list)):
        return body
    raw = body if isinstance(body, (bytes, bytearray)) else str(body).encode('utf-8')
    candidates = ['utf-8-sig']
    declared = _declared_charset(response)
    if declared and declared.lower() not in ('utf-8', 'utf8', 'utf-8-sig'):
        candidates.append(declared)
    candidates.append('gb18030')
    for encoding in candidates:
        try:
            return json.loads(bytes(raw).decode(encoding))
        except (UnicodeError, json.JSONDecodeError, ValueError):
            continue
    return None


def fetch_json(tab, json_url, stop_event=None):
    """监听浏览器访问商品地址时的响应，返回状态码和解析后的 JSON 数据。

    导航后最多等待响应 30 秒，停止或超时返回 (0, None)。仅在状态码为 200 时
    优先解析监听到的原始响应体（避免浏览器按错误编码渲染 innerText 造成乱码），
    原始响应不可用时再回退读取页面正文与 pre 元素。解析失败时保留状态码并返回空数据。
    """
    request_url = normalize_request_url(json_url)
    tab.listen.start(request_url)
    try:
        tab.get(request_url)
    except Exception as exc:
        print(f"  商品请求异常：{request_url}（{exc}）")
        raise
    packet = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return 0, None
        remaining = deadline - time.monotonic()
        packet = tab.listen.wait(timeout=min(1.0, max(0.05, remaining)))
        if packet:
            break
    status = packet.response.status if packet else 0
    if not packet:
        print(f"  未监听到商品 JSON 响应（status=0）：{request_url}")
    elif status != 200:
        print(f"  商品 JSON HTTP {status}：请求={request_url}；响应={getattr(packet, 'url', request_url)}")
    if status == 200:
        if stop_event is not None and stop_event.is_set():
            return 0, None
        try:
            data = _parse_response_body(getattr(packet, 'response', None))
        except Exception:
            data = None
        if data is not None:
            return status, data
        text = tab.run_js("return document.body.innerText")
        if not text:
            text = tab.run_js("return document.body.textContent")
        try:
            return status, json.loads(text)
        except json.JSONDecodeError:
            pre_text = tab.run_js("return document.querySelector('pre')?.innerText || ''")
            if pre_text:
                try:
                    return status, json.loads(pre_text)
                except json.JSONDecodeError:
                    pass
            print(f"  商品 JSON HTTP 200，但响应内容无法解析：{request_url}")
            return status, None
    return status, None


def shop_origin(url):
    """提取店铺地址的协议和主机部分（含端口），缺少任一部分时返回空字符串。"""
    parsed = urlparse(normalize_url_dashes(url) or url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))


def extract_currency(data):
    """从商品、顶层数据或变体中提取三字母币种代码，返回大写代码或空字符串。"""
    if not isinstance(data, dict):
        return ""
    product = data.get("product", data)
    for key in ("currency", "presentment_currency"):
        value = str(product.get(key) or data.get(key) or "").strip().upper()
        if len(value) == 3 and value.isalpha():
            return value
    for variant in product.get("variants") or []:
        for key in ("price_currency", "compare_at_price_currency", "currency"):
            value = str(variant.get(key) or "").strip().upper()
            if len(value) == 3 and value.isalpha():
                return value
    return ""


def detect_shop_currency_http(url):
    """请求店铺的 /cart.js 并按店铺根地址缓存币种，识别失败时缓存并返回空字符串。"""
    origin = shop_origin(url)
    if not origin:
        return ""
    if origin in _shop_currency_cache:
        return _shop_currency_cache[origin]
    currency = ""
    try:
        req = urllib.request.Request(f"{origin}/cart.js", headers={"User-Agent": "Mozilla/5.0"})
        context = ssl.create_default_context()
        if certifi is not None:
            context.load_verify_locations(cafile=certifi.where())
        with urllib.request.urlopen(req, timeout=10, context=context) as response:
            currency = extract_currency(json.loads(response.read().decode()))
    except Exception as exc:
        print(f"  识别币种失败: {origin} ({exc})")
    _shop_currency_cache[origin] = currency
    if currency:
        print(f"  店铺币种: {currency} ({origin})")
    else:
        print(f"  未识别店铺币种，价格按原样保存 ({origin})")
    return currency


def _request_exchange_rates():
    """请求美元基准汇率，返回状态不成功、基准不符或没有有效汇率时抛出 ValueError。"""
    req = urllib.request.Request('https://open.er-api.com/v6/latest/USD', headers={'User-Agent': 'Mozilla/5.0'})
    context = ssl.create_default_context()
    if certifi is not None:
        context.load_verify_locations(cafile=certifi.where())
    with urllib.request.urlopen(req, timeout=10, context=context) as response:
        data = json.loads(response.read().decode())
    if data.get('base_code', 'USD') != 'USD' or data.get('result', 'success') != 'success':
        raise ValueError('接口未返回美元基准汇率')
    rates = _valid_exchange_rates(data.get('rates'))
    if not rates:
        raise ValueError('接口未返回有效汇率')
    return rates


def fetch_exchange_rates(project_dir=None):
    """按项目和本地日期复用内存或磁盘中的美元汇率，获取失败时返回空字典。

    持有文件锁时先写入待完成标记再请求接口，进程中断或请求失败后当天不再重试。
    """
    path = Path(project_dir or default_project_dir()).absolute() / 'exchange_rates.json'
    today = date.today().isoformat()
    cached = _exchange_rates_cache.get(path)
    if cached is not None and cached[0] == today:
        return cached[1]

    rates = {}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name('.exchange_rates.lock').open('a+b') as lock:
            _lock_exchange_rates(lock)
            today = date.today().isoformat()
            stored = _read_exchange_rates_cache(path, today)
            if stored is not None:
                rates = stored
                print(f'[汇率] 复用 {today} 项目记录，{len(rates)} 种货币，{path}')
            else:
                _write_exchange_rates_cache(path, today, 'pending', {})
                try:
                    rates = _request_exchange_rates()
                except Exception as exc:
                    print(f'[汇率] 获取失败，今天不再重试，保留原价和币种。{exc}')
                _write_exchange_rates_cache(path, today, 'ok' if rates else 'failed', rates)
                if rates:
                    print(f'[汇率] 已保存 {today} 汇率，{len(rates)} 种货币，{path}')
    except OSError as exc:
        print(f'[汇率] 项目缓存读写失败，{path}，{exc}')
    _exchange_rates_cache[path] = (today, rates)
    return rates


def convert_price_to_usd(price_str, currency, rates=None, *, project_dir=None):
    """将金额除以每美元对应的外币汇率，返回保留两位小数的美元价格字符串。

    未指定汇率表时按需查询项目汇率。美元金额、空值、缺少汇率或无法解析的价格原样返回。
    """
    if not price_str or not currency:
        return price_str
    currency = str(currency).upper().strip()
    if currency == "USD":
        return price_str
    if rates is None:
        rates = fetch_exchange_rates(project_dir)
    rate = (rates or {}).get(currency)
    if not rate:
        return price_str
    try:
        amount = float(str(price_str).strip())
    except (ValueError, TypeError):
        return price_str
    return f"{amount / float(rate):.2f}"


def prices_to_usd(price, compare, currency, *, project_dir=None):
    """换算售价和划线价，返回两个价格及币种代码。

    仅在汇率有效且所有非空金额均为有限非负数时换算外币并标记 USD，
    否则保留两项原价及规范化后的币种代码。
    """
    currency = str(currency or "").strip().upper()
    if not currency or currency == "USD":
        return price, compare, "USD" if currency == "USD" else currency
    rates = fetch_exchange_rates(project_dir)
    try:
        rate = float(rates.get(currency, 0))
        amounts = [float(value) for value in (price, compare) if value not in (None, "")]
        valid = (rate > 0 and math.isfinite(rate)
                 and all(amount >= 0 and math.isfinite(amount) for amount in amounts))
    except (TypeError, ValueError):
        valid = False
    if not valid:
        return price, compare, currency
    return (
        convert_price_to_usd(price, currency, rates),
        convert_price_to_usd(compare, currency, rates),
        "USD",
    )
