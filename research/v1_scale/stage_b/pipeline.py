"""Stage B workload (module pipeline), sandboxed oracle, and Rosetta chat client."""

from __future__ import annotations

import http.client
import json
import os
import random
import re
import resource
import socket
import ssl
import subprocess
import sys
import tempfile
import time

HOST = "rosetta.service.oaklight.top"
M = 1009


def ref_funcs(c: dict):
    def s0(xs):
        return [x * c["a"] + c["b"] for x in xs if x % c["m"] == c["r"]]

    def s1(xs):
        return sorted(s0(xs), reverse=True)[: c["k"]]

    def s2(xs):
        return sum(s1(xs)) % M

    return s0, s1, s2


def build(seed: int = 20261222, jobs: int = 12):
    """Returns tasks (list of dicts in dependency order) and per-job constants."""
    rng = random.Random(seed)
    projects = ["p0", "p1", "p2"]
    consts = []
    for j in range(jobs):
        consts.append(
            {
                "a": rng.randint(2, 9),
                "b": rng.randint(1, 30),
                "m": rng.choice([2, 3, 4, 5]),
                "r": 0,
                "k": rng.randint(2, 4),
                "A": rng.randint(2, 9),
            }
        )
        consts[-1]["r"] = rng.randrange(consts[-1]["m"])
    tasks = []
    for j in range(jobs):
        pr = projects[j % 3]
        other = j - 1 if j >= 1 and projects[(j - 1) % 3] != pr else (j - 2 if j >= 2 else None)
        for s in range(4):
            deps = [f"j{j}-s{s - 1}"] if s else []
            if s == 3 and other is not None:
                deps.append(f"j{other}-s2")
            tasks.append(
                {
                    "id": f"j{j}-s{s}",
                    "project": pr,
                    "job": j,
                    "stage": s,
                    "deps": deps,
                    "other": other if s == 3 else None,
                    "c": consts[j],
                }
            )
    return tasks, consts


def spec_text(t: dict) -> str:
    c, j, s = t["c"], t["job"], t["stage"]
    if s == 0:
        return (
            f"Write a Python function `j{j}_s0(xs)` taking a list of ints and returning a new list, "
            f"in input order, of `x * {c['a']} + {c['b']}` for every x with `x % {c['m']} == {c['r']}`."
        )
    if s == 1:
        return (
            f"Write `j{j}_s1(xs)` that applies `j{j}_s0` (defined in the artifact below) and returns the "
            f"{c['k']} largest results sorted in descending order (all of them if fewer). The constants of "
            f"`j{j}_s0` are only in its source; use that source unchanged."
        )
    if s == 2:
        return (
            f"Write `j{j}_s2(xs)` returning `sum(j{j}_s1(xs)) % {M}` (0 for an empty list), using `j{j}_s1` "
            f"from the artifact below."
        )
    return (
        f"Write `j{j}_s3(xs)` returning `(j{j}_s2(xs) * {c['A']} + j{t['other']}_s2(xs)) % {M}` if a second "
        f"artifact is given, else `j{j}_s2(xs) % {M}`. Both `j{j}_s2` and `j{t['other']}_s2` are in the artifacts below."
        if t["other"] is not None
        else f"Write `j{j}_s3(xs)` returning `j{j}_s2(xs) % {M}` using the artifact below."
    )


def prompt(t: dict, dep_artifacts: list[str]) -> str:
    p = (
        "You write Python modules. Reply with ONE ```python code block containing a complete module: "
        "all function definitions needed (copy the artifact sources below verbatim, then your new function), "
        "no tests, no prints, no imports of third-party packages.\n\nTask: " + spec_text(t)
    )
    if dep_artifacts:
        p += "\n\nArtifacts from earlier tasks:\n" + "\n\n".join(
            f"```python\n{a}\n```" for a in dep_artifacts
        )
    return p


def public_tests(t: dict) -> list[list[int]]:
    return [[1, 2, 3, 4, 5, 6], [10, 7, 8, 9, 12, 15, 20], []]


def expected(t: dict, consts: list[dict], xs: list[int]):
    j, s = t["job"], t["stage"]
    f = ref_funcs(consts[j])
    if s < 3:
        return f[s](xs)
    own = f[2](xs)
    if t["other"] is None:
        return own % M
    return (own * consts[j]["A"] + ref_funcs(consts[t["other"]])[2](xs)) % M


def hidden_inputs(t: dict, seed: int = 99) -> list[list[int]]:
    r = random.Random(seed * 31 + t["job"] * 7 + t["stage"])
    return [[r.randint(-50, 200) for _ in range(r.randint(0, 25))] for _ in range(20)]


def extract_code(text: str) -> str | None:
    m = re.findall(r"```(?:python)?\n(.*?)```", text or "", re.S)
    return m[-1].strip() if m else None


_RUN = """
import json,sys
src=open(sys.argv[1]).read(); name=sys.argv[2]; inputs=json.loads(sys.argv[3])
g={}
exec(compile(src,'artifact','exec'),g)
print(json.dumps([g[name](list(x)) for x in inputs]))
"""


def run_sandboxed(src: str, fname: str, inputs: list[list[int]]) -> tuple[bool, object]:
    def limits():
        resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
        resource.setrlimit(resource.RLIMIT_NPROC, (64, 64))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))

    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "a.py"), "w") as f:
            f.write(src)
        try:
            p = subprocess.run(
                [
                    "unshare",
                    "-rn",
                    sys.executable,
                    "-I",
                    "-c",
                    _RUN,
                    os.path.join(d, "a.py"),
                    fname,
                    json.dumps(inputs),
                ],
                capture_output=True,
                text=True,
                timeout=8,
                cwd=d,
                env={},
                preexec_fn=limits,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, "timeout"
        if p.returncode != 0:
            return False, (p.stderr or "")[-300:]
        try:
            return True, json.loads(p.stdout)
        except ValueError:
            return False, "bad output"


def check(
    t: dict, consts: list[dict], src: str | None, inputs: list[list[int]]
) -> tuple[bool, str]:
    if not src:
        return False, "no code block"
    ok, out = run_sandboxed(src, f"j{t['job']}_s{t['stage']}", inputs)
    if not ok:
        return False, str(out)
    exp = [expected(t, consts, x) for x in inputs]
    if out == exp:
        return True, ""
    bad = next(i for i, (a, b) in enumerate(zip(out, exp)) if a != b)
    return False, f"input {inputs[bad]} expected {exp[bad]} got {out[bad]}"


class _Conn(http.client.HTTPSConnection):
    def connect(self) -> None:
        ct = os.environ.get("ROSETTA_CONNECT_TO")
        if not ct:
            return super().connect()
        h, _, p = ct.rpartition(":")
        raw = socket.create_connection((h, int(p)), timeout=self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def chat(model: str, text: str, timeout: float = 40.0) -> dict:
    key = os.environ.get("MANSIO_ROSETTA_API_KEY") or os.environ["ROSETTA_API_KEY"]
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": text}],
            "max_tokens": 1024,
            "temperature": 0,
        }
    )
    rec = {
        "model": model,
        "t0": time.time(),
        "status": None,
        "err": None,
        "text": "",
        "tokens": [0, 0],
    }
    try:
        c = _Conn(HOST, timeout=timeout, context=ssl.create_default_context())
        c.request(
            "POST",
            "/v1/chat/completions",
            body,
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        r = c.getresponse()
        data = r.read(1 << 20)
        rec["status"] = r.status
        if r.status == 200:
            j = json.loads(data)
            rec["text"] = ((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            u = j.get("usage") or {}
            rec["tokens"] = [u.get("prompt_tokens") or 0, u.get("completion_tokens") or 0]
        c.close()
    except Exception as exc:  # noqa: BLE001
        rec["err"] = type(exc).__name__
    rec["t1"] = time.time()
    return rec
