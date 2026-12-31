"""The twelve display currencies the owner approved on 2026-11-11, in the owner's order."""
from decimal import Decimal, ROUND_HALF_UP

DISPLAY_CURRENCIES = ("CAD", "USD", "TWD", "EUR", "GBP", "JPY", "AUD", "CHF", "HKD", "SGD", "CNY", "KRW")

MINOR_DIGITS = {code: (0 if code in ("JPY", "KRW") else 2) for code in DISPLAY_CURRENCIES}

CURRENCY_NAMES = {
    "CAD": {"en-CA": "Canadian dollar", "zh-TW": "\u52a0\u5e63", "zh-CN": "\u52a0\u5143"},
    "USD": {"en-CA": "US dollar", "zh-TW": "\u7f8e\u5143", "zh-CN": "\u7f8e\u5143"},
    "TWD": {"en-CA": "New Taiwan dollar", "zh-TW": "\u65b0\u53f0\u5e63", "zh-CN": "\u65b0\u53f0\u5e01"},
    "EUR": {"en-CA": "Euro", "zh-TW": "\u6b50\u5143", "zh-CN": "\u6b27\u5143"},
    "GBP": {"en-CA": "British pound", "zh-TW": "\u82f1\u938a", "zh-CN": "\u82f1\u9551"},
    "JPY": {"en-CA": "Japanese yen", "zh-TW": "\u65e5\u5713", "zh-CN": "\u65e5\u5143"},
    "AUD": {"en-CA": "Australian dollar", "zh-TW": "\u6fb3\u5e63", "zh-CN": "\u6fb3\u5143"},
    "CHF": {"en-CA": "Swiss franc", "zh-TW": "\u745e\u58eb\u6cd5\u90ce", "zh-CN": "\u745e\u58eb\u6cd5\u90ce"},
    "HKD": {"en-CA": "Hong Kong dollar", "zh-TW": "\u6e2f\u5e63", "zh-CN": "\u6e2f\u5143"},
    "SGD": {"en-CA": "Singapore dollar", "zh-TW": "\u65b0\u52a0\u5761\u5e63", "zh-CN": "\u65b0\u52a0\u5761\u5143"},
    "CNY": {"en-CA": "Chinese yuan", "zh-TW": "\u4eba\u6c11\u5e63", "zh-CN": "\u4eba\u6c11\u5e01"},
    "KRW": {"en-CA": "South Korean won", "zh-TW": "\u97d3\u5143", "zh-CN": "\u97e9\u5143"},
}

FX_SOURCE_NAMES = {
    "boc": "Bank of Canada",
    "ecb": "European Central Bank",
    "cbc": "Central Bank of the Republic of China (Taiwan)",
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
