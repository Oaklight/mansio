"""Agent tools over a per-task workspace: list, read_file, write_file, run_public_tests, run_lint, submit."""

from __future__ import annotations

import ast
import json
import re

from research.v1_scale.stage_d import spec as S

TOOLS = ("list", "read_file", "write_file", "run_public_tests", "run_lint", "submit")
_FENCE = re.compile(r"```tool\s*\n(.*?)```", re.S)


def parse_tool(text: str) -> tuple[str, dict] | None:
    for m in _FENCE.finditer(text or ""):
        try:
            j = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(j, dict) and j.get("tool") in TOOLS and isinstance(j.get("args", {}), dict):
            return j["tool"], j.get("args", {})
    return None


class Workspace:
    def __init__(self, pset: S.ProjectSet, gid: str, accepted: dict[str, str], oracle, task: str,
                 max_public: int = 3, extra_files: dict[str, str] | None = None):
        self.pset, self.pkg, self.oracle, self.task = pset, pset.pkgs[gid], oracle, task
        self.accepted, self.max_public, self.public_runs = accepted, max_public, 0
        self.own = f"{self.pkg.module}.py"
        self.files = {"SPEC.md": S.spec_text(pset, self.pkg),
                      self.own: f"def {self.pkg.func}(rows):\n    raise NotImplementedError\n"}
        self.files.update(extra_files or {})
        self.readonly = {f"deps/{m}.py": src for m, src in accepted.items()}
        self.written = False
        self.submitted = False
        self.last_public: dict | None = None

    @property
    def code(self) -> str:
        return self.files[self.own]

    def call(self, name: str, args: dict) -> str:
        try:
            return getattr(self, "_t_" + name)(**args)[:1500]
        except TypeError as e:
            return f"error: bad arguments ({e})"[:200]

    def _t_list(self) -> str:
        return "\n".join(sorted(list(self.files) + list(self.readonly)))

    def _t_read_file(self, path: str) -> str:
        if path in self.files:
            return self.files[path]
        if path in self.readonly:
            return self.readonly[path]
        return f"error: no such file {path!r}"

    def _t_write_file(self, path: str, content: str) -> str:
        if path != self.own:
            return f"error: only {self.own} may be written"
        if len(content) > 20000:
            return "error: file too large"
        self.files[self.own] = content
        self.written = True
        return f"ok: wrote {len(content)} bytes"

    def _t_run_lint(self) -> str:
        try:
            tree = ast.parse(self.code)
        except SyntaxError as e:
            return f"lint: FAIL syntax error line {e.lineno}"
        names = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        f = names.get(self.pkg.func)
        if f is None:
            return f"lint: FAIL function {self.pkg.func} not defined"
        if len(f.args.args) != 1:
            return f"lint: FAIL {self.pkg.func} must take exactly one argument"
        return "lint: OK"

    def _t_run_public_tests(self) -> str:
        if self.public_runs >= self.max_public:
            return "public: limit reached (no further runs)"
        self.public_runs += 1
        r = self.oracle.run_public(self.pkg.gid, self.code, self.accepted, self.task)
        self.last_public = r
        if r["ok"]:
            return f"public: PASS ({r['n']}/{r['n']})"
        return f"public: FAIL {r['n_fail']}/{r['n']} {r.get('msg', '')}"

    def _t_submit(self) -> str:
        self.submitted = True
        return "submitted"
