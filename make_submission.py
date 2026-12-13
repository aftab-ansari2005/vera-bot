"""Write submission.jsonl for the canonical test pairs.

    python make_submission.py <dataset_dir> [out_file]

<dataset_dir> should be the generator output (`expanded/`, which contains test_pairs.json). If it has no
test_pairs.json (e.g. the raw seed folder), every trigger is used instead, numbered T01, T02, ...
"""
import json
import sys

from bot import compose
from vera.dataset import load_dataset

sys.stdout.reconfigure(encoding="utf-8")


def main():
    ds = load_dataset(sys.argv[1] if len(sys.argv) > 1 else "expanded")
    out_path = sys.argv[2] if len(sys.argv) > 2 else "submission.jsonl"
    pairs = ds["test_pairs"] or [
        {"test_id": f"T{i:02d}", "trigger_id": tid, "merchant_id": t.get("merchant_id"),
         "customer_id": t.get("customer_id")}
        for i, (tid, t) in enumerate(ds["triggers"].items(), 1)]
    if not ds["test_pairs"]:
        print("note: no test_pairs.json found — composing for every trigger instead")
    n = 0
    with open(out_path, "w", encoding="utf-8") as f:
        for p in pairs:
            trg = ds["triggers"][p["trigger_id"]]
            merchant = ds["merchants"][p.get("merchant_id") or trg["merchant_id"]]
            category = ds["categories"][merchant["category_slug"]]
            cid = p.get("customer_id") or trg.get("customer_id")
            customer = ds["customers"].get(cid) if cid else None
            out = compose(category, merchant, trg, customer)
            f.write(json.dumps({"test_id": p["test_id"], **out}, ensure_ascii=False) + "\n")
            n += 1
    print(f"wrote {n} lines to {out_path}")


if __name__ == "__main__":
    main()
