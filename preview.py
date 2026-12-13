"""Print the composed message for every trigger in a dataset folder (seeds or expanded).

    python preview.py ../challenge-pack/dataset
"""
import sys

sys.stdout.reconfigure(encoding="utf-8")
from vera.composer import compose  # noqa: E402
from vera.dataset import load_dataset  # noqa: E402

ds = load_dataset(sys.argv[1] if len(sys.argv) > 1 else "../challenge-pack/dataset")
only = sys.argv[2] if len(sys.argv) > 2 else None
for tid, t in ds["triggers"].items():
    if only and only not in tid:
        continue
    m = ds["merchants"].get(t.get("merchant_id"))
    if not m:
        print(f"!! {tid}: merchant missing")
        continue
    cat = ds["categories"].get(m.get("category_slug"))
    cust = ds["customers"].get(t.get("customer_id")) if t.get("customer_id") else None
    out = compose(cat, m, t, cust)
    print(f"=== {tid}  [{t['kind']}]  send_as={out['send_as']}  cta={out['cta']}  len={len(out['body'])}")
    print(out["body"])
    print(f"   -- {out['rationale']}\n")
