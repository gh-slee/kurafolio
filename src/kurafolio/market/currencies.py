"""The twelve display currencies the owner approved on 2026-11-11, in the owner's order."""
from decimal import Decimal, ROUND_HALF_UP

DISPLAY_CURRENCIES = ("CAD", "USD", "TWD", "EUR", "GBP", "JPY", "AUD", "CHF", "HKD", "SGD", "CNY", "KRW")

MINOR_DIGITS = {code: (0 if code in ("JPY", "KRW") else 2) for code in DISPLAY_CURRENCIES}

CURRENCY_NAMES = {
    "CAD": {"en-CA": "Canadian dollar", "zh-TW": "加拿大元", "zh-CN": "加拿大元"},
    "USD": {"en-CA": "US dollar", "zh-TW": "美元", "zh-CN": "美元"},
    "TWD": {"en-CA": "New Taiwan dollar", "zh-TW": "新臺幣", "zh-CN": "新台币"},
    "EUR": {"en-CA": "Euro", "zh-TW": "歐元", "zh-CN": "欧元"},
    "GBP": {"en-CA": "British pound", "zh-TW": "英鎊", "zh-CN": "英镑"},
    "JPY": {"en-CA": "Japanese yen", "zh-TW": "日圓", "zh-CN": "日元"},
    "AUD": {"en-CA": "Australian dollar", "zh-TW": "澳幣", "zh-CN": "澳元"},
    "CHF": {"en-CA": "Swiss franc", "zh-TW": "瑞士法郎", "zh-CN": "瑞士法郎"},
    "HKD": {"en-CA": "Hong Kong dollar", "zh-TW": "港幣", "zh-CN": "港币"},
    "SGD": {"en-CA": "Singapore dollar", "zh-TW": "新加坡元", "zh-CN": "新加坡元"},
    "CNY": {"en-CA": "Chinese yuan", "zh-TW": "人民幣", "zh-CN": "人民币"},
    "KRW": {"en-CA": "South Korean won", "zh-TW": "韓元", "zh-CN": "韩元"},
}


def round_minor(amount: Decimal, code: str) -> Decimal:
    """Round one display amount to the currency's minor unit with ROUND_HALF_UP."""
    if not isinstance(amount, Decimal):
        raise TypeError("Amount must be a Decimal")
    if code not in MINOR_DIGITS:
        raise ValueError("Unknown display currency")
    digits = MINOR_DIGITS[code]
    quantum = Decimal(1).scaleb(-digits)
    return amount.quantize(quantum, rounding=ROUND_HALF_UP)
