from shopkit.models import Cart, Item


def test_line_total():
    assert Item("pen", 2.5, 2).line_total() == 5.0


def test_cart_merges_duplicate_names():
    cart = Cart()
    cart.add(Item("pen", 2.0, 1))
    cart.add(Item("pen", 2.0, 2))
    assert len(cart.items) == 1
    assert cart.items[0].quantity == 3


def test_cart_remove():
    cart = Cart([Item("pen", 1.0), Item("pad", 3.0)])
    cart.remove("pen")
    assert cart.names() == ["pad"]
