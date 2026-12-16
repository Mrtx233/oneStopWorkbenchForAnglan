"""商品售价与划线价缺失时互补，不改变已有的两个价格。"""

from decimal import Decimal, InvalidOperation


def _is_missing_price(value):
    """判断价格是否为空或为零；无法解析的非空值按有效价格保留。"""
    if value is None or isinstance(value, str) and not value.strip():
        return True
    try:
        return Decimal(str(value)) == 0
    except (InvalidOperation, ValueError):
        return False


def fill_missing_prices(price, compare):
    """互补售价与划线价中的缺失值；双方均缺失时返回两个空字符串。"""
    price_missing = _is_missing_price(price)
    compare_missing = _is_missing_price(compare)
    if price_missing and compare_missing:
        return '', ''
    if price_missing:
        return compare, compare
    if compare_missing:
        return price, price
    return price, compare
