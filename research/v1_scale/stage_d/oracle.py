"""Sandboxed hidden-test oracle with S FIFO slots. The sandbox follows Stage B (`unshare -rn`, rlimits, empty env, `-I`).
Failure classes: syntax_import, wrong_result, timeout, contract (names a culprit package)."""

from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
import tempfile
import time

from research.v1_scale.stage_d import spec as S
from research.v1_scale.stage_d.fileslots import FileSlots

RUNNER = S.LOADER_SRC + '''
import json, sys
p = json.load(open(sys.argv[1]))
get = load_modules(p["modules"])
try:
    for name in p["preload"]:
        get(name)
except BaseException as e:
    print(json.dumps({"import_error": type(e).__name__}))
    sys.exit(0)
res = []
for _ in range(p.get("reps", 1)):
    res = []
    for c in p["calls"]:
        try:
            res.append({"ok": True, "out": getattr(get(c["module"]), c["func"])(json.loads(json.dumps(c["input"])))})
        except BaseException as e:
            res.append({"ok": False, "err": type(e).__name__})
print(json.dumps({"results": res}))
'''


def _unshare_ok() -> bool:
    try:
        return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


NET_ISOLATED = _unshare_ok()


class IsolationError(RuntimeError):
    """A live run needs `unshare -rn` network isolation for the hidden-test sandbox and it is not available."""


def run_sandbox(modules: dict[str, str], calls: list[dict], preload: list[str], limit_s: float, reps: int = 1,
                require_isolation: bool = False) -> dict:
    """Returns {"status": ok|timeout|import_error|crash, "results": [...], "wall_s": float}.
    With require_isolation (live runs) the call REFUSES, instead of silently running without a network namespace."""
    if require_isolation and not NET_ISOLATED:
        raise IsolationError("`unshare -rn` is unavailable: refusing to run model-written code without network isolation")
    def limits():
        resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
        resource.setrlimit(resource.RLIMIT_CPU, (int(limit_s) + 2, int(limit_s) + 2))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))

    t0 = time.time()
    with tempfile.TemporaryDirectory() as d:
        pf = os.path.join(d, "payload.json")
        with open(pf, "w") as f:
            json.dump({"modules": modules, "calls": calls, "preload": preload, "reps": reps}, f)
        cmd = [sys.executable, "-I", "-c", RUNNER, pf]
        if NET_ISOLATED:
            cmd = ["unshare", "-rn"] + cmd
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=limit_s, cwd=d, env={}, preexec_fn=limits,
                               check=False)
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "results": [], "wall_s": time.time() - t0}
    wall = time.time() - t0
    if p.returncode != 0:
        return {"status": "crash", "results": [], "wall_s": wall, "err": (p.stderr or "")[-200:]}
    try:
        j = json.loads(p.stdout)
    except ValueError:
        return {"status": "crash", "results": [], "wall_s": wall, "err": "bad output"}
    if "import_error" in j:
        return {"status": "import_error", "results": [], "wall_s": wall, "err": j["import_error"]}
    return {"status": "ok", "results": j["results"], "wall_s": wall}


class Oracle:
    """verify_* methods block for a slot (FIFO), run the sandbox, and return a verdict dict. Hidden expected values are
    computed on the host from the reference modules and never leave it."""

    def __init__(self, pset: S.ProjectSet, slots: FileSlots | None, limit_s: float = 8.0, cost_reps: int = 1,
                 emit=None, agent: str = "", require_isolation: bool = False):
        self.require_isolation = require_isolation
        if require_isolation and not NET_ISOLATED:
            raise IsolationError("live Stage D oracle needs `unshare -rn`; it failed on this host")
        self.pset, self.slots, self.limit_s, self.cost_reps = pset, slots, limit_s, cost_reps
        self.emit = emit or (lambda **k: None)
        self.agent = agent

    # -- plumbing -------------------------------------------------------------------------------------------------
    def _slot_run(self, kind: str, task: str, modules, calls, preload, limit_s, reps, queued: bool = True) -> tuple[dict, dict]:
        t_req = time.time()
        held = self.slots.acquire() if (queued and self.slots is not None) else None
        t_start = time.time()
        try:
            r = run_sandbox(modules, calls, preload, limit_s, reps, self.require_isolation)
        finally:
            if held:
                held.release()
        t_end = time.time()
        meta = {"kind": kind, "task": task, "t_req": t_req, "t_start": t_start, "t_end": t_end,
                "wait_s": t_start - t_req, "run_s": t_end - t_start, "queued": queued, "status": r["status"]}
        return r, meta

    def _compare(self, r: dict, expected: list, labels: list[str]) -> tuple[int, list[int]]:
        bad = [i for i, (a, e) in enumerate(zip(r["results"], expected)) if not a["ok"] or a["out"] != e]
        return len(bad), bad

    def _verdict(self, ok, cls, meta, culprit=None, n_fail=0, n_total=0, detail="") -> dict:
        return {"ok": ok, "cls": cls, "culprit": culprit, "n_fail": n_fail, "n_total": n_total, "detail": detail,
                **{k: meta[k] for k in ("t_req", "t_start", "t_end", "wait_s", "run_s", "status")}}

    def _modules(self, accepted: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
        return {**accepted, **extra}

    # -- public tests (cheap, not slot-limited) ----------------------------------------------------------------------
    def run_public(self, gid: str, code: str, accepted: dict[str, str], task: str = "") -> dict:
        pkg = self.pset.pkgs[gid]
        ins = S.public_inputs(self.pset, pkg)
        exp = S.ref_eval(self.pset, gid, ins, "public")
        try:
            compile(code, pkg.module + ".py", "exec")
        except SyntaxError as e:
            return {"ok": False, "n": len(ins), "n_fail": len(ins), "msg": f"syntax error line {e.lineno}"}
        calls = [{"module": pkg.module, "func": pkg.func, "input": x} for x in ins]
        r, meta = self._slot_run("public", task, self._modules(accepted, {pkg.module: code}), calls, [pkg.module],
                                 self.limit_s, 1, queued=False)
        if r["status"] != "ok":
            return {"ok": False, "n": len(ins), "n_fail": len(ins), "msg": r["status"]}
        nf, bad = self._compare(r, exp, [])
        msg = ""
        if bad:
            i = bad[0]
            a = r["results"][i]
            msg = f"input #{i} expected {json.dumps(exp[i])[:160]} got {json.dumps(a.get('out', a.get('err')))[:160]}"
        return {"ok": nf == 0, "n": len(ins), "n_fail": nf, "msg": msg}

    # -- hidden verification ------------------------------------------------------------------------------------------
    def verify_unit(self, gid: str, code: str, accepted: dict[str, str], task: str = "", limit_s: float | None = None,
                    queued: bool = True, extra_contract: bool = False) -> dict:
        """impl / adapter oracle. extra_contract adds the package's own contract-input check (adapter)."""
        pkg = self.pset.pkgs[gid]
        now = time.time()
        try:
            compile(code, pkg.module + ".py", "exec")
        except SyntaxError as e:
            meta = {"t_req": now, "t_start": now, "t_end": now, "wait_s": 0.0, "run_s": 0.0, "status": "precheck"}
            return self._verdict(False, "syntax_import", meta, detail=f"syntax error line {e.lineno}")
        uin = S.unit_inputs(self.pset, pkg)
        calls = [{"module": pkg.module, "func": pkg.func, "input": x} for x in uin]
        exp = S.ref_eval(self.pset, gid, uin, "unit")
        if extra_contract:
            cin = S.contract_inputs(self.pset, pkg.proj)
            calls += [{"module": pkg.module, "func": pkg.func, "input": x} for x in cin]
            exp = exp + S.ref_eval(self.pset, gid, cin, "contract")
        lim = limit_s or self.limit_s
        r, meta = self._slot_run("adapter" if extra_contract else "unit", task, self._modules(accepted, {pkg.module: code}),
                                 calls, [pkg.module], lim, self.cost_reps, queued)
        self.emit(ev="oracle", task=task, agent=self.agent, **{k: meta[k] for k in
                  ("kind", "t_req", "t_start", "t_end", "wait_s", "run_s", "status", "queued")})
        if r["status"] == "timeout":
            return self._verdict(False, "timeout", meta, detail=f"over {lim}s")
        if r["status"] in ("import_error", "crash"):
            return self._verdict(False, "syntax_import", meta, detail=r.get("err", ""))
        nf, _ = self._compare(r, exp, [])
        return self._verdict(nf == 0, None if nf == 0 else "wrong_result", meta, n_fail=nf, n_total=len(exp),
                             detail="" if nf == 0 else f"{nf}/{len(exp)} hidden cases differ")

    def verify_contract(self, unit: S.Unit, accepted: dict[str, str], task: str = "", limit_s: float | None = None,
                        queued: bool = True) -> dict:
        """integrate / release oracle: every package of the target's closure is evaluated on the contract inputs
        and compared with the reference; the first deviating package (dependencies first) is named."""
        closure = self.pset.closure(unit.target)
        cin = S.contract_inputs(self.pset, unit.proj)
        calls, owners = [], []
        for gid in closure:
            pk = self.pset.pkgs[gid]
            for x in cin:
                calls.append({"module": pk.module, "func": pk.func, "input": x})
                owners.append(gid)
        exp = [e for gid in closure for e in S.ref_eval(self.pset, gid, cin, "contract:" + unit.proj)]
        missing = [g for g in closure if self.pset.pkgs[g].module not in accepted]
        now = time.time()
        if missing:
            meta = {"t_req": now, "t_start": now, "t_end": now, "wait_s": 0.0, "run_s": 0.0, "status": "precheck"}
            return self._verdict(False, "syntax_import", meta, detail="missing accepted modules")
        lim = limit_s or self.limit_s
        r, meta = self._slot_run("contract", task, dict(accepted), calls, [self.pset.pkgs[g].module for g in closure],
                                 lim, self.cost_reps, queued)
        self.emit(ev="oracle", task=task, agent=self.agent, **{k: meta[k] for k in
                  ("kind", "t_req", "t_start", "t_end", "wait_s", "run_s", "status", "queued")})
        if r["status"] == "timeout":
            return self._verdict(False, "timeout", meta, detail=f"over {lim}s")
        if r["status"] in ("import_error", "crash"):
            return self._verdict(False, "syntax_import", meta, detail=r.get("err", ""))
        nf, bad = self._compare(r, exp, [])
        if nf == 0:
            return self._verdict(True, None, meta, n_total=len(exp))
        culprit = owners[bad[0]]  # closure order is dependencies first
        return self._verdict(False, "contract", meta, culprit=culprit, n_fail=nf, n_total=len(exp),
                             detail=f"package {culprit} deviates on contract inputs")

    def audit(self, kind: str, rerun, factor: float = 5.0) -> dict:
        """Re-run a rejected verification outside the slots with `factor` times the time limit."""
        return rerun(self.limit_s * factor)
