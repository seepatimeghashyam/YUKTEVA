"""Cart and item models for ShopKit."""

from dataclasses import dataclass, field


@dataclass
class Item:
    """One product line in a cart."""

    name: str
    price: float
    quantity: int = 1

    def line_total(self) -> float:
        """Price times quantity, rounded to cents."""
        return round(self.price * self.quantity, 2)


@dataclass
class Cart:
    """A collection of items with merge-on-add semantics."""

    items: list[Item] = field(default_factory=list)

    def add(self, item: Item) -> None:
        """Add an item, merging quantity when the name already exists."""
        for existing in self.items:
            if existing.name == item.name:
                existing.quantity += item.quantity
                return
        self.items.append(item)

    def remove(self, name: str) -> None:
        """Remove the item with this name."""
        self.items = [item for item in self.items if item.name != name]

    def total(self) -> float:
        """Sum of every line total, rounded to cents."""
        return round(sum(item.line_total() for item in self.items), 2)

    def names(self) -> list[str]:
        """Item names in cart order."""
        return [item.name for item in self.items]
