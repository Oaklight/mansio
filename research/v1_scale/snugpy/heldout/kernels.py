"""Held-out kit: deterministic, self-checking, stdlib-heavy kernels. Never readable by agents (tools allowlist excludes
`heldout`; the frozen SnugPy base does not contain this directory). `python kernels.py <name> [reps]` prints
`<name> OK <checksum>` after `reps` repetitions or exits non-zero on a wrong checksum. Checksums depend only on the
stdlib's documented behaviour (no float repr, no hash randomisation, no dict-order assumptions beyond insertion)."""

import ast
import csv
import hashlib
import heapq
import io
import json
import re
import sqlite3
import sys
import zlib
from decimal import Decimal, getcontext
from fractions import Fraction


def _h(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


def k_json():
    data = [{"id": i, "name": f"item{i}", "tags": [str(j) for j in range(i % 7)], "v": i * 3} for i in range(2500)]
    s = json.dumps(data, sort_keys=True)
    assert json.loads(s) == data
    return _h(s.encode())


def k_regex():
    text = " ".join(f"user{i}@example{i % 13}.org id={i * 7} ts=2026-12-{i % 28 + 1:02d}" for i in range(3000))
    emails = re.findall(r"[\w.]+@[\w.]+\.org", text)
    dates = re.findall(r"ts=(\d{4})-(\d\d)-(\d\d)", text)
    return _h(f"{len(emails)}|{len(dates)}|{sum(int(d[2]) for d in dates)}".encode())


def k_sqlite():
    c = sqlite3.connect(":memory:")
    c.execute("create table t(a integer primary key, b text, c integer)")
    c.executemany("insert into t(b, c) values (?, ?)", ((f"k{i % 97}", i) for i in range(20000)))
    r = c.execute("select b, count(*), sum(c) from t group by b order by b").fetchall()
    return _h(repr(r).encode())


def k_zlib():
    blob = b"".join(f"line {i} {i * i}\n".encode() for i in range(30000))
    z = zlib.compress(blob, 6)
    assert zlib.decompress(z) == blob
    return _h(blob) + str(len(z) > 0)


def k_decimal():
    getcontext().prec = 60
    s = sum(Decimal(1) / Decimal(i * i) for i in range(1, 4000))
    f = sum(Fraction(1, i * (i + 1)) for i in range(1, 600))
    return _h(f"{s}|{f}".encode())


def k_heap():
    xs = [(i * 2654435761) % 1000003 for i in range(60000)]
    h = list(xs)
    heapq.heapify(h)
    top = [heapq.heappop(h) for _ in range(2000)]
    assert top == sorted(xs)[:2000]
    return _h(repr(top).encode())


def k_ast():
    src = "\n".join(f"def f{i}(x, y={i}):\n    return (x + y) * {i} if x else [y for y in range({i % 9})]\n" for i in range(400))
    tree = ast.parse(src)
    code = compile(tree, "<k>", "exec")
    ns: dict = {}
    exec(code, ns)
    nfun = sum(isinstance(n, ast.FunctionDef) for n in ast.walk(tree))
    return _h(f"{nfun}|{ns['f7'](2)}|{ns['f9'](0)}".encode())


def k_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    for i in range(15000):
        w.writerow([i, f"n{i}", f'q"{i}"', i % 5])
    rows = list(csv.reader(io.StringIO(buf.getvalue())))
    return _h(repr((len(rows), rows[1234])).encode())


KERNELS = {"json": k_json, "regex": k_regex, "sqlite": k_sqlite, "zlib": k_zlib, "decimal": k_decimal, "heap": k_heap,
           "ast": k_ast, "csv": k_csv}
# values confirmed on baseline-ref CPython 3.14.9 by P0 run2 (held-out checksums confirmed, results/snugpy/p0/heldout-baseline.json); the zlib value ends in `True` because the kernel itself returns that suffix
EXPECTED: dict[str, str] = {'json': 'b532c8c5cdd7b07e', 'regex': 'baabc419bff9fcc9', 'sqlite': '941ecd6e15b6ff32', 'zlib': '64ebbbeed1c4edeaTrue', 'decimal': '2dc979c1a7bd766e', 'heap': '5d6d34e2022e2f81', 'ast': 'e9d1a81efca6e6ac', 'csv': 'f655a8eca2898705'}


def run(name: str, reps: int = 1) -> str:
    out = ""
    for _ in range(reps):
        out = KERNELS[name]()
    return out


if __name__ == "__main__":
    n = sys.argv[1]
    record = "--record" in sys.argv[2:]
    args = [a for a in sys.argv[2:] if a != "--record"]
    sums = run(n, int(args[0]) if args else 1)
    if record:  # P0: print the value measured on this interpreter without comparing (compared and recorded by P0)
        print(f"{n} RECORD {sums}")
        sys.exit(0)
    exp = EXPECTED.get(n)
    if exp is not None and exp != sums:
        print(f"{n} WRONG {sums} != {exp}")
        sys.exit(3)
    print(f"{n} OK {sums}")
