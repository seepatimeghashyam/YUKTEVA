"""Small command line front end for ShopKit."""

import argparse

from .models import Cart, Item
from .pricing import order_total


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(prog="shopkit")
    parser.add_argument("--item", action="append", default=[], metavar="NAME:PRICE")
    parser.add_argument("--tax", action="store_true", help="show total with tax")
    return parser


def parse_item(raw: str) -> Item:
    """Turn 'name:price' into an Item."""
    name, price = raw.split(":", 1)
    return Item(name=name, price=float(price))


def main(argv=None) -> int:
    """Run the CLI."""
    args = build_parser().parse_args(argv)
    cart = Cart()
    for raw in args.item:
        cart.add(parse_item(raw))
    print(f"items: {len(cart.names())}")
    print(f"total: {cart.total():.2f}")
    if args.tax:
        print(f"with tax: {order_total(cart.total()):.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
