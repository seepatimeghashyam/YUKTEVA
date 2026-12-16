from shopkit.models import Cart, Item
from shopkit.storage import load_cart, save_cart


def test_round_trip(tmp_path):
    cart = Cart([Item("pen", 1.5, 2)])
    path = tmp_path / "cart.json"
    save_cart(cart, str(path))
    loaded = load_cart(str(path))
    assert loaded.names() == ["pen"]
    assert loaded.total() == 3.0
