"""RepoForge: seeded, generated multi-package projects with a hidden-test oracle (Stage D).

Topologies (names fixed by the design review):
  intra   one project, one DAG.
  inter   M independent projects sharing one agent pool; NO cross-project requires edges.
  hybrid  M projects, each with its own DAG; agent pools `overlapping` or `disjoint`; with
          release_edges=True: cross-project release edges + a shared `plat` project + a final `sys` project.
Task ids are globally unique (project name is a prefix). A package is `rows -> rows` over rows {"k": str, "v": int}.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

MOD = 1009
TOPOLOGIES = ("intra", "inter", "hybrid")
POOL_MODES = ("overlapping", "disjoint")
MUTATIONS = ("wrong_visible", "wrong_hidden", "edge", "timeout", "syntax")

LOADER_SRC = '''
import builtins, types
def load_modules(sources):
    mods = {}
    def get(name):
        if name in mods:
            return mods[name]
        m = types.ModuleType(name)
        mods[name] = m
        b = dict(vars(builtins))
        def imp(n, g=None, l=None, fromlist=(), level=0):
            if n in sources:
                return get(n)
            return builtins.__import__(n, g, l, fromlist, level)
        b["__import__"] = imp
        m.__dict__["__builtins__"] = b
        exec(compile(sources[name], name + ".py", "exec"), m.__dict__)
        return m
    return get
'''


@dataclass
class Rule:
    kind: str
    params: tuple = ()


@dataclass
class Pkg:
    gid: str  # "p0.k3"
    proj: str
    name: str  # "k3"
    deps: list[str]  # package gids this package imports
    rules: list[Rule]
    release_deps: list[str] = field(default_factory=list)  # projects whose release gates this package (inter-project)

    @property
    def module(self) -> str:
        return self.gid.replace(".", "_")

    func = module


@dataclass
class Unit:
    id: str  # "p0.impl.k3" | "p0.int.k3" | "p0.release"
    kind: str  # impl | int | release
    proj: str
    target: str  # package gid verified/implemented
    deps: list[str]  # unit ids
    weight: float = 1.0


@dataclass
class Project:
    name: str
    pkgs: list[Pkg]
    mids: list[str]  # packages that get an integrate unit
    top: str


@dataclass
class ProjectSet:
    topology: str
    seed: int
    difficulty: int
    projects: list[Project]
    units: list[Unit]
    pkgs: dict[str, Pkg]
    release_edges: bool = False
    pool_mode: str = "overlapping"
    n_agents: int = 1
    _cache: dict = field(default_factory=dict, repr=False)

    def unit(self, uid: str) -> Unit:
        return next(u for u in self.units if u.id == uid)

    def project(self, name: str) -> Project:
        return next(p for p in self.projects if p.name == name)

    def closure(self, gid: str) -> list[str]:
        """gid and all transitive package dependencies, dependencies first."""
        out: list[str] = []

        def rec(g):
            for d in self.pkgs[g].deps:
                rec(d)
            if g not in out:
                out.append(g)

        rec(gid)
        return out


# ---- rule source ------------------------------------------------------------------------------------------------

def _rule_lines(r: Rule, mut: str | None) -> list[str]:
    k, p = r.kind, r.params
    if k == "dedupe":
        if mut == "edge":  # keep-last instead of keep-first: only differs on duplicate keys
            return ["    seen = set()", "    out = []", "    for r in reversed(rows):", "        if r[\"k\"] not in seen:",
                    "            seen.add(r[\"k\"])", "            out.append(r)", "    rows = out[::-1]"]
        return ["    seen = set()", "    out = []", "    for r in rows:", "        if r[\"k\"] not in seen:",
                "            seen.add(r[\"k\"])", "            out.append(r)", "    rows = out"]
    if k == "filter_mod":
        m, rr = p
        if mut == "wrong_visible":
            rr = (rr + 1) % m
        return [f"    rows = [r for r in rows if r[\"v\"] % {m} == {rr}]"]
    if k == "affine":
        a, b = p
        mod = "" if mut == "wrong_hidden" else " % MOD"  # drops the modulus: differs only for large values
        return [f"    rows = [{{\"k\": r[\"k\"], \"v\": ({a} * r[\"v\"] + {b}){mod}}} for r in rows]"]
    if k == "sort_top":
        return [f"    rows = sorted(rows, key=lambda r: (-r[\"v\"], r[\"k\"]))[:{p[0]}]"]
    if k == "clamp":
        return [f"    rows = [{{\"k\": r[\"k\"], \"v\": min(max(r[\"v\"], {p[0]}), {p[1]})}} for r in rows]"]
    if k == "drop_prefix":
        return [f"    rows = [r for r in rows if not r[\"k\"].startswith({p[0]!r})]"]
    if k == "scale_tag":
        return ["    rows = [{\"k\": r[\"k\"], \"v\": (r[\"v\"] * 2) % MOD if r[\"k\"].endswith(\"x\") else r[\"v\"]} for r in rows]"]
    if k == "cumsum":
        return ["    acc = 0", "    out = []", "    for r in rows:", "        acc = (acc + r[\"v\"]) % MOD",
                "        out.append({\"k\": r[\"k\"], \"v\": acc})", "    rows = out"]
    raise ValueError(k)


def describe_rule(r: Rule) -> str:
    k, p = r.kind, r.params
    if k == "dedupe":
        return "Keep only the first row for each key `k` (input order)."
    if k == "filter_mod":
        return f"Keep rows whose `v` % {p[0]} == {p[1]}."
    if k == "affine":
        return f"Replace `v` with ({p[0]} * v + {p[1]}) % {MOD}."
    if k == "sort_top":
        return f"Sort by `v` descending then `k` ascending; keep the first {p[0]} rows."
    if k == "clamp":
        return f"Clamp `v` into [{p[0]}, {p[1]}]."
    if k == "drop_prefix":
        return f"Drop rows whose key starts with {p[0]!r}."
    if k == "scale_tag":
        return f"Rows whose key ends with 'x' get v = (2 * v) % {MOD}."
    if k == "cumsum":
        return f"Replace `v` with the running sum of `v` (mod {MOD}) in row order."
    raise ValueError(k)


def pkg_source(pset: ProjectSet, pkg: Pkg, mutation: str | None = None) -> str:
    """Reference source of a package; `mutation` yields a deliberately wrong variant (dry mode / audits)."""
    if mutation == "syntax":
        return pkg_source(pset, pkg)[: max(40, len(pkg_source(pset, pkg)) // 2)] + "\n    rows = [r for r in rows if (\n"
    lines = [f"MOD = {MOD}"]
    for d in pkg.deps:
        dp = pset.pkgs[d]
        lines.insert(0, f"from {dp.module} import {dp.func}")
    lines += ["", "", f"def {pkg.func}(rows):", "    rows = [dict(r) for r in rows]"]
    if mutation == "timeout":
        lines += ["    if len(rows) > 120:", "        while True:", "            pass"]
    if pkg.deps:
        lines += ["    _in = rows", "    rows = " + " + ".join(f"{pset.pkgs[d].func}(_in)" for d in pkg.deps)]
    for r in pkg.rules:
        lines += _rule_lines(r, mutation)
    lines.append("    return rows")
    return "\n".join(lines) + "\n"


def signature(pkg: Pkg) -> str:
    return f"def {pkg.func}(rows: list[dict]) -> list[dict]  # rows: [{{'k': str, 'v': int}}]"


def spec_text(pset: ProjectSet, pkg: Pkg) -> str:
    out = [f"Package `{pkg.module}` (project {pkg.proj}). Write the module `{pkg.module}.py` defining", f"    {signature(pkg)}",
           "Rows are dicts {'k': str, 'v': int}. Do not mutate the input list."]
    if pkg.deps:
        imps = ", ".join(f"`{pset.pkgs[d].func}` from module `{pset.pkgs[d].module}`" for d in pkg.deps)
        out.append(f"Dependencies (already verified, read-only): {imps}. First compute the concatenation "
                   "(in this order) of the dependency functions applied to the SAME input rows, then apply the rules.")
    else:
        out.append("No dependencies: apply the rules to the input rows.")
    out.append("Rules, in order:")
    out += [f"  {i + 1}. {describe_rule(r)}" for i, r in enumerate(pkg.rules)]
    return "\n".join(out)


# ---- test inputs ------------------------------------------------------------------------------------------------

def _rows(rng: random.Random, n: int, vmax: int, unique: bool = True, pool: int = 8) -> list[dict]:
    rows = []
    for i in range(n):
        base = rng.choice("abcx") + (str(i) if unique else str(rng.randrange(pool)))
        rows.append({"k": base + rng.choice(["", "x"]), "v": rng.randrange(vmax)})
    return rows


def public_inputs(pset: ProjectSet, pkg: Pkg) -> list[list[dict]]:
    rng = random.Random(f"{pset.seed}:{pkg.gid}:public")
    return [_rows(rng, rng.randrange(6, 13), 41) for _ in range(4)]


def unit_inputs(pset: ProjectSet, pkg: Pkg, n: int = 30) -> list[list[dict]]:
    """Hidden unit tests: unique keys, large values, one long input (exposes timeouts)."""
    rng = random.Random(f"{pset.seed}:{pkg.gid}:unit")
    ins = [_rows(rng, rng.randrange(3, 61), 5001) for _ in range(n)]
    ins.append([])
    ins.append(_rows(rng, 150, 5001))
    return ins


def contract_inputs(pset: ProjectSet, proj: str, n: int = 10) -> list[list[dict]]:
    """Contract tests: duplicate keys, empty input, large values (edge cases the unit tests leave out)."""
    rng = random.Random(f"{pset.seed}:{proj}:contract")
    ins = [_rows(rng, rng.randrange(4, 40), 5001, unique=False) for _ in range(n)]
    ins.append([])
    return ins


# ---- reference evaluation (host side, trusted) -------------------------------------------------------------------

def ref_modules(pset: ProjectSet, gids: list[str] | None = None) -> dict[str, str]:
    g = gids if gids is not None else list(pset.pkgs)
    return {pset.pkgs[x].module: pkg_source(pset, pset.pkgs[x]) for x in g}


def ref_eval(pset: ProjectSet, gid: str, inputs: list[list[dict]], key: str = "") -> list:
    ck = (gid, key or repr(len(inputs)), id(inputs[0]) if inputs else 0)
    if ck in pset._cache:
        return pset._cache[ck]
    ns: dict = {}
    exec(LOADER_SRC, ns)
    get = ns["load_modules"](ref_modules(pset, pset.closure(gid)))
    fn = getattr(get(pset.pkgs[gid].module), pset.pkgs[gid].func)
    out = [fn([dict(r) for r in x]) for x in inputs]
    pset._cache[ck] = out
    return out


# ---- generator --------------------------------------------------------------------------------------------------

def _make_rules(rng: random.Random, difficulty: int) -> list[Rule]:
    m = rng.choice([2, 3, 4])
    rules = [Rule("dedupe"), Rule("filter_mod", (m, rng.randrange(m)))]
    extras = ["sort_top", "clamp", "drop_prefix", "scale_tag", "cumsum"]
    rng.shuffle(extras)
    for e in extras[: max(0, difficulty - 3)]:
        rules.append({"sort_top": lambda: Rule("sort_top", (rng.randrange(4, 12),)),
                      "clamp": lambda: Rule("clamp", (rng.randrange(0, 20), rng.randrange(400, 900))),
                      "drop_prefix": lambda: Rule("drop_prefix", (rng.choice("abc"),)),
                      "scale_tag": lambda: Rule("scale_tag"), "cumsum": lambda: Rule("cumsum")}[e]())
    rules.append(Rule("affine", (rng.randrange(2, 10), rng.randrange(1, 31))))
    return rules


def _project(name: str, k: int, rng: random.Random, difficulty: int, extra_dep_at: dict[int, list[str]]) -> Project:
    """Layered DAG: ceil(k/2) leaves, mids with two deps each, one app on top (k>=3)."""
    pk: list[Pkg] = []
    if k == 1:
        pk.append(Pkg(f"{name}.k0", name, "k0", [], _make_rules(rng, difficulty)))
        return Project(name, pk, [], pk[0].gid)
    n_leaf = max(1, (k + 1) // 2) if k > 2 else 1
    n_leaf = min(n_leaf, k - 1)
    for i in range(n_leaf):
        pk.append(Pkg(f"{name}.k{i}", name, f"k{i}", [], _make_rules(rng, difficulty)))
    mids = []
    n_mid = k - n_leaf - 1
    for j in range(n_mid):
        i = n_leaf + j
        d = [pk[j % n_leaf].gid, pk[(j + 1) % n_leaf].gid]
        d = list(dict.fromkeys(d))
        pk.append(Pkg(f"{name}.k{i}", name, f"k{i}", d, _make_rules(rng, difficulty)))
        mids.append(pk[-1].gid)
    top_deps = mids if mids else [p.gid for p in pk]
    pk.append(Pkg(f"{name}.k{k - 1}", name, f"k{k - 1}", list(top_deps), _make_rules(rng, difficulty)))
    for i, extra in extra_dep_at.items():
        pk[i].release_deps += extra
    return Project(name, pk, mids, pk[-1].gid)


def build(topology: str = "intra", m: int = 1, k: int = 6, seed: int = 20261223, difficulty: int = 5,
          release_edges: bool = False, pool_mode: str = "overlapping", n_agents: int = 1) -> ProjectSet:
    if topology not in TOPOLOGIES:
        raise ValueError(f"topology must be one of {TOPOLOGIES}")
    if pool_mode not in POOL_MODES:
        raise ValueError(f"pool_mode must be one of {POOL_MODES}")
    if topology == "intra":
        m = 1
    if topology != "hybrid":
        release_edges = False
    if topology == "hybrid" and pool_mode == "disjoint" and n_agents < m:
        raise ValueError("disjoint pools need at least one agent per project")
    rng = random.Random(f"{seed}:build")
    names = [f"p{i}" for i in range(m)]
    projects: list[Project] = []
    for i, nm in enumerate(names):
        extra: dict[int, list[str]] = {}
        if release_edges:
            if i > 0:
                extra.setdefault(0, []).append(names[i - 1])  # k0 needs the previous project's release
            extra.setdefault(1 if k > 2 else 0, []).append("plat")  # a second package needs the platform release
        projects.append(_project(nm, k, rng, difficulty, extra))
    if release_edges:
        projects.append(_project("plat", 3, rng, difficulty, {}))
        sysp = Pkg("sys.k0", "sys", "k0", [pr.top for pr in projects if pr.name in names], _make_rules(rng, difficulty))
        projects.append(Project("sys", [sysp], [], sysp.gid))
    pkgs = {p.gid: p for pr in projects for p in pr.pkgs}
    units: list[Unit] = []
    rel = {pr.name: f"{pr.name}.release" for pr in projects}
    for pr in projects:
        for p in pr.pkgs:
            deps = [f"{pr.name}.impl.{pkgs[d].name}" for d in p.deps]
            deps += [rel[x] for x in p.release_deps]
            if pr.name == "sys":
                deps = [rel[x] for x in names]
            units.append(Unit(f"{pr.name}.impl.{p.name}", "impl", pr.name, p.gid, deps))
        for mid in pr.mids:
            closure_impl = [f"{pr.name}.impl.{pkgs[x].name}" for x in _closure(pkgs, mid) if pkgs[x].proj == pr.name]
            units.append(Unit(f"{pr.name}.int.{pkgs[mid].name}", "int", pr.name, mid, closure_impl))
        rel_deps = [f"{pr.name}.int.{pkgs[x].name}" for x in pr.mids] + [f"{pr.name}.impl.{pkgs[pr.top].name}"]
        units.append(Unit(rel[pr.name], "release", pr.name, pr.top, rel_deps, weight=2.0))
    return ProjectSet(topology, seed, difficulty, projects, units, pkgs, release_edges, pool_mode, n_agents)


def _closure(pkgs: dict[str, Pkg], gid: str) -> list[str]:
    out: list[str] = []

    def rec(g):
        for d in pkgs[g].deps:
            rec(d)
        if g not in out:
            out.append(g)

    rec(gid)
    return out


def edge_list(pset: ProjectSet) -> list[dict]:
    """Skeleton edges (dep unit -> unit) labelled intra / inter by project."""
    byid = {u.id: u for u in pset.units}
    return [{"from": d, "to": u.id, "type": "intra" if byid[d].proj == u.proj else "inter"}
            for u in pset.units for d in u.deps]


def pools(pset: ProjectSet) -> dict[str, list[str]]:
    """Allowed projects per agent id (a0..a{n-1}). `plat` and `sys` are shared infrastructure projects (all agents)."""
    names = [p.name for p in pset.projects if p.name not in ("plat", "sys")]
    shared = [p.name for p in pset.projects if p.name in ("plat", "sys")]
    n = pset.n_agents
    out = {}
    for i in range(n):
        if pset.topology == "intra":
            allowed = list(names)
        elif pset.topology == "inter":
            allowed = list(names)  # one shared pool
        elif pset.pool_mode == "disjoint":
            allowed = [names[i % len(names)]]
        else:  # overlapping: each agent serves two neighbouring projects
            allowed = list(dict.fromkeys([names[i % len(names)], names[(i + 1) % len(names)]]))
        out[f"a{i}"] = allowed + [s for s in shared if s not in allowed]
    return out


def projects_of_pool(pset: ProjectSet) -> dict[str, list[str]]:
    """project -> agents allowed to work on it."""
    res: dict[str, list[str]] = {p.name: [] for p in pset.projects}
    for a, allowed in pools(pset).items():
        for pn in allowed:
            res[pn].append(a)
    return res
