from shopkit.pricing import apply_discount, discount_rate, order_total


def test_no_discount_below_threshold():
    assert discount_rate(99.99) == 0.0


def test_discount_at_threshold():
    assert discount_rate(100.0) == 0.10


def test_discount_is_subtracted():
    assert apply_discount(100.0) == 90.0


def test_order_total_applies_discount_then_tax():
    assert order_total(100.0) == 97.2
