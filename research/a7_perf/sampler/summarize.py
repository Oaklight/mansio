"""Merge shard-*.json from a profile dir: python summarize.py DIR [topN]."""
import collections
import glob
import json
import sys

d = sys.argv[1]
top = int(sys.argv[2]) if len(sys.argv) > 2 else 25
cats = collections.Counter()
keys = collections.Counter()
shards = 0
for p in glob.glob(f"{d}/shard-*.json"):
    r = json.load(open(p))
    shards += 1
    cats.update(r["cats"])
    for c, k, v in r["top"]:
        keys[(c, k)] += v
tot = sum(v for c, v in cats.items() if c != "work") or 1
print(f"shards={shards}  non-work samples={tot}  (work samples={cats.get('work',0)})")
print("category share of non-work samples:", {c: round(v / tot, 3) for c, v in cats.items() if c != "work"})
for (c, k), v in keys.most_common(top):
    print(f"{v/tot:6.1%}  {c:6s} {k}")
