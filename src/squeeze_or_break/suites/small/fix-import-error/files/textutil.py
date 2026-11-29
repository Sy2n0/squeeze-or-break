"""Small text helpers shared by several scripts."""


def format_currency(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


def pad_right(text: str, width: int) -> str:
    return text + " " * max(0, width - len(text))
