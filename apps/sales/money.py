"""Money helpers: Indian digit grouping (₹12,34,567.50) and 2-decimal quantization."""

from decimal import ROUND_HALF_UP, Decimal

TWO = Decimal("0.01")
SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}


def q2(value) -> Decimal:
    return Decimal(value).quantize(TWO, rounding=ROUND_HALF_UP)


def group_indian(integer_digits: str) -> str:
    if len(integer_digits) <= 3:
        return integer_digits
    head, tail = integer_digits[:-3], integer_digits[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def format_money(value, currency: str = "INR") -> str:
    if value is None or value == "":
        return "—"
    amount = q2(value)
    sign = "-" if amount < 0 else ""
    whole, _, frac = f"{abs(amount):.2f}".partition(".")
    grouped = group_indian(whole) if currency == "INR" else f"{int(whole):,}"
    symbol = SYMBOLS.get(currency, f"{currency} ")
    return f"{sign}{symbol}{grouped}.{frac}"
