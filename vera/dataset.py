"""Load the challenge dataset from either the expanded folder or the raw seed files."""
from __future__ import annotations

import json
from pathlib import Path


def _read(p: Path):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def load_dataset(path: str | Path) -> dict:
    """Return {'categories': {slug: ...}, 'merchants': {id: ...}, 'customers': {...}, 'triggers': {...},
    'test_pairs': [...]}. Works with `expanded/` (generator output) or `dataset/` (seeds)."""
    root = Path(path)
    out = {"categories": {}, "merchants": {}, "customers": {}, "triggers": {}, "test_pairs": []}
    for f in sorted((root / "categories").glob("*.json")):
        d = _read(f)
        out["categories"][d.get("slug", f.stem)] = d
    for scope, key, seed_file in (("merchants", "merchant_id", "merchants_seed.json"),
                                  ("customers", "customer_id", "customers_seed.json"),
                                  ("triggers", "id", "triggers_seed.json")):
        folder = root / scope
        if folder.is_dir():
            for f in sorted(folder.glob("*.json")):
                d = _read(f)
                out[scope][d[key]] = d
        elif (root / seed_file).exists():
            for d in _read(root / seed_file).get(scope, []):
                out[scope][d[key]] = d
    if (root / "test_pairs.json").exists():
        out["test_pairs"] = _read(root / "test_pairs.json").get("pairs", [])
    return out
