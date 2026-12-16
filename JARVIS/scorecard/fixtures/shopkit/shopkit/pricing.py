"""Pricing rules: bulk discount and sales tax."""

DISCOUNT_THRESHOLD = 100.0
DISCOUNT_RATE = 0.10
TAX_RATE = 0.08


def discount_rate(subtotal: float) -> float:
    """Return the discount rate that applies to a subtotal."""
    if subtotal >= DISCOUNT_THRESHOLD:
        return DISCOUNT_RATE
    return 0.0


def apply_discount(subtotal: float) -> float:
    """Apply the bulk discount to a subtotal."""
    return round(subtotal - subtotal * discount_rate(subtotal), 2)


def order_total(subtotal: float) -> float:
    """Final total after discount and tax."""
    discounted = apply_discount(subtotal)
    return round(discounted * (1 + TAX_RATE), 2)
