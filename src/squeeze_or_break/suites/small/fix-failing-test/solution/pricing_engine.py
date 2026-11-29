"""Order pricing. All amounts are integer cents."""

BULK_THRESHOLD = 10  # orders of this many units or more get the bulk discount
BULK_DISCOUNT_PCT = 10
TAX_PCT = 8


def line_total(unit_price_cents: int, qty: int) -> int:
    """Price of one invoice line, after the bulk discount."""
    if qty < 0:
        raise ValueError("qty must be >= 0")
    gross = unit_price_cents * qty
    if qty >= BULK_THRESHOLD:
        return gross * (100 - BULK_DISCOUNT_PCT) // 100
    return gross


def invoice(lines: list[dict]) -> dict:
    """Build an invoice from lines of {"sku", "unit_price_cents", "qty"}."""
    out_lines = []
    for ln in lines:
        total = line_total(ln["unit_price_cents"], ln["qty"])
        out_lines.append({
            "sku": ln["sku"],
            "qty": ln["qty"],
            "unit_price_cents": ln["unit_price_cents"],
            "line_total_cents": total,
            "bulk_discount_applied": total != ln["unit_price_cents"] * ln["qty"],
        })
    subtotal = sum(x["line_total_cents"] for x in out_lines)
    tax = subtotal * TAX_PCT // 100
    return {
        "lines": out_lines,
        "subtotal_cents": subtotal,
        "tax_cents": tax,
        "total_cents": subtotal + tax,
        "currency": "USD",
    }
