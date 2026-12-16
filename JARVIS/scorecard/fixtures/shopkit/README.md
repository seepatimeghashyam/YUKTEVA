# ShopKit

A tiny shopping-cart library used as JARVIS's evaluation project.

```
python -m pytest -q tests
python -m shopkit.cli --item pen:2.5 --tax
```

Layout:

- `shopkit/models.py` - `Item` and `Cart`
- `shopkit/pricing.py` - discount and tax rules
- `shopkit/storage.py` - JSON persistence
- `shopkit/cli.py` - command line front end
