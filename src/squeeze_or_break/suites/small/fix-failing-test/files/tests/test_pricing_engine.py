import logging

import pytest

from pricing_engine import BULK_DISCOUNT_PCT, BULK_THRESHOLD, invoice, line_total

log = logging.getLogger("pricing.tests")

SKUS = [f"SKU-{i:04d}" for i in range(1, 41)]


def expected_line(price, qty):
    gross = price * qty
    return gross * (100 - BULK_DISCOUNT_PCT) // 100 if qty >= BULK_THRESHOLD else gross


@pytest.mark.parametrize("qty", range(0, 31))
@pytest.mark.parametrize("price", [99, 1250, 4999])
def test_line_total(price, qty):
    log.info("checking price=%s qty=%s threshold=%s", price, qty, BULK_THRESHOLD)
    assert line_total(price, qty) == expected_line(price, qty)


def test_negative_qty_rejected():
    with pytest.raises(ValueError):
        line_total(100, -1)


def big_order():
    # 40 lines; quantities cycle 1..12 so several lines sit exactly at the threshold
    return [
        {"sku": sku, "unit_price_cents": 100 + 37 * i, "qty": (i % 12) + 1}
        for i, sku in enumerate(SKUS)
    ]


def test_big_invoice_matches_reference():
    lines = big_order()
    exp_lines = []
    for ln in lines:
        t = expected_line(ln["unit_price_cents"], ln["qty"])
        exp_lines.append({
            "sku": ln["sku"],
            "qty": ln["qty"],
            "unit_price_cents": ln["unit_price_cents"],
            "line_total_cents": t,
            "bulk_discount_applied": t != ln["unit_price_cents"] * ln["qty"],
        })
    subtotal = sum(x["line_total_cents"] for x in exp_lines)
    expected = {
        "lines": exp_lines,
        "subtotal_cents": subtotal,
        "tax_cents": subtotal * 8 // 100,
        "total_cents": subtotal + subtotal * 8 // 100,
        "currency": "USD",
    }
    for ln in lines:
        log.debug("line %s", ln)
    assert invoice(lines) == expected


def test_empty_invoice():
    assert invoice([])["total_cents"] == 0
