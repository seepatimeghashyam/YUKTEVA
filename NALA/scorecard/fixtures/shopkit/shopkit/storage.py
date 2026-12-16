"""JSON persistence for carts."""

import json
from pathlib import Path

from .models import Cart, Item


def save_cart(cart: Cart, path: str) -> None:
    """Write a cart to a JSON file."""
    data = [{"name": i.name, "price": i.price, "quantity": i.quantity} for i in cart.items]
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_cart(path: str) -> Cart:
    """Read a cart back from a JSON file."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return Cart([Item(**row) for row in raw])
