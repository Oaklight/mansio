import tempfile

import pytest

from research.v1_scale.stage_d import spec as S
from research.v1_scale.stage_d.fileslots import FileSlots
from research.v1_scale.stage_d.oracle import Oracle


def oracle(ps, slots=2, limit=3.0):
    return Oracle(ps, FileSlots(tempfile.mkdtemp(), slots), limit_s=limit)


def test_topology_names_and_validation():
    assert S.TOPOLOGIES == ("intra", "inter", "hybrid")
    with pytest.raises(ValueError):
        S.build("I")
    with pytest.raises(ValueError):
        S.build("hybrid", m=3, n_agents=2, pool_mode="disjoint")


def test_intra_single_project_dag_and_unique_ids():
    ps = S.build("intra", k=6)
    assert [p.name for p in ps.projects] == ["p0"]
    ids = [u.id for u in ps.units]
    assert len(ids) == len(set(ids)) == 6 + 2 + 1  # impl + two integrate + release
    assert all(e["type"] == "intra" for e in S.edge_list(ps))
    assert ps.unit("p0.release").deps == ["p0.int.k3", "p0.int.k4", "p0.impl.k5"]


def test_inter_has_no_cross_project_edges_and_one_shared_pool():
    ps = S.build("inter", m=3, k=6, n_agents=4)
    assert len(ps.projects) == 3
    assert all(e["type"] == "intra" for e in S.edge_list(ps))
    pools = S.pools(ps)
    assert all(sorted(v) == ["p0", "p1", "p2"] for v in pools.values())
    ids = [u.id for u in ps.units]
    assert len(ids) == len(set(ids))


def test_hybrid_release_edges_platform_and_system():
    ps = S.build("hybrid", m=2, k=6, release_edges=True, n_agents=4)
    assert {p.name for p in ps.projects} == {"p0", "p1", "plat", "sys"}
    edges = S.edge_list(ps)
    inter = [e for e in edges if e["type"] == "inter"]
    assert any(e["from"] == "p0.release" and e["to"] == "p1.impl.k0" for e in inter)
    assert any(e["from"] == "plat.release" and e["to"].startswith("p0.impl") for e in inter)
    assert set(ps.unit("sys.impl.k0").deps) == {"p0.release", "p1.release"}
    no = S.build("hybrid", m=2, k=6, release_edges=False, n_agents=2)
    assert all(e["type"] == "intra" for e in S.edge_list(no))


def test_hybrid_pool_modes():
    dis = S.pools(S.build("hybrid", m=3, k=4, pool_mode="disjoint", n_agents=3))
    assert [v[0] for v in dis.values()] == ["p0", "p1", "p2"] and all(len(v) == 1 for v in dis.values())
    ov = S.pools(S.build("hybrid", m=3, k=4, pool_mode="overlapping", n_agents=3))
    assert ov["a0"] == ["p0", "p1"] and ov["a2"] == ["p2", "p0"]
    rel = S.pools(S.build("hybrid", m=2, k=4, pool_mode="disjoint", release_edges=True, n_agents=2))
    assert rel["a0"] == ["p0", "plat", "sys"]  # shared infrastructure projects are open to every agent


def test_reference_passes_every_oracle_check_and_is_deterministic():
    ps = S.build("intra", k=6, seed=7)
    ps2 = S.build("intra", k=6, seed=7)
    assert S.ref_modules(ps) == S.ref_modules(ps2)
    o = oracle(ps)
    acc = {}
    for gid in ps.closure("p0.k5"):
        pk = ps.pkgs[gid]
        v = o.verify_unit(gid, S.pkg_source(ps, pk), dict(acc), "t")
        assert v["ok"], (gid, v)
        assert o.run_public(gid, S.pkg_source(ps, pk), dict(acc))["ok"]
        acc[pk.module] = S.pkg_source(ps, pk)
    assert o.verify_contract(ps.unit("p0.int.k3"), acc)["ok"]
    assert o.verify_contract(ps.unit("p0.release"), acc)["ok"]


def test_mutation_classes_and_proxy_gap():
    ps = S.build("intra", k=6, seed=7)
    pk = ps.pkgs["p0.k0"]  # leaf: hidden-only mutations stay invisible to public tests
    o = oracle(ps, limit=1.5)
    got = {}
    for m in S.MUTATIONS:
        src = S.pkg_source(ps, pk, m)
        v = o.verify_unit(pk.gid, src, {}, "t")
        got[m] = (v["ok"], v["cls"], o.run_public(pk.gid, src, {})["ok"])
    assert got["wrong_visible"] == (False, "wrong_result", False)
    assert got["wrong_hidden"] == (False, "wrong_result", True)  # public pass, hidden fail
    assert got["edge"][:2] == (True, None) and got["edge"][2] is True  # passes unit tests, fails the contract
    assert got["timeout"] == (False, "timeout", True)
    assert got["syntax"][:2] == (False, "syntax_import")


def test_contract_names_the_deviating_package_and_audit_rerun():
    ps = S.build("intra", k=6, seed=7)
    acc = {ps.pkgs[g].module: S.pkg_source(ps, ps.pkgs[g]) for g in ps.closure("p0.k3")}
    acc["p0_k1"] = S.pkg_source(ps, ps.pkgs["p0.k1"], "edge")
    o = oracle(ps)
    v = o.verify_contract(ps.unit("p0.int.k3"), acc, "t")
    assert (v["ok"], v["cls"], v["culprit"]) == (False, "contract", "p0.k1")
    # the timeout audit: a slow-but-correct module is rejected under a tight limit and accepted with 5x
    ps2 = S.build("intra", k=3, seed=9)
    pk = ps2.pkgs["p0.k0"]
    slow = S.pkg_source(ps2, pk).replace("    return rows", "    import time\n    if not globals().get('_s'):\n        globals()['_s'] = 1\n        time.sleep(1.5)\n    return rows")
    o2 = oracle(ps2, limit=1.0)
    first = o2.verify_unit(pk.gid, slow, {}, "t")
    assert first["cls"] == "timeout" and not first["ok"]
    again = o2.audit("unit", lambda lim: o2.verify_unit(pk.gid, slow, {}, "t", limit_s=lim, queued=False))
    assert again["ok"]  # false reject under load, caught by the audit


def test_oracle_slots_are_fifo_and_queue_wait_is_measured():
    import threading
    import time

    ps = S.build("intra", k=3, seed=9)
    pk = ps.pkgs["p0.k0"]
    slow = S.pkg_source(ps, pk).replace("    return rows", "    import time\n    if not globals().get('_s'):\n        globals()['_s'] = 1\n        time.sleep(0.9)\n    return rows")
    o = oracle(ps, slots=1, limit=5.0)
    out = []

    def work(i):
        time.sleep(0.12 * i)   # spacing >> thread/sandbox start jitter under host load (was 0.03: flaky under CPU contention)
        out.append((i, o.verify_unit(pk.gid, slow, {}, f"t{i}")))

    th = [threading.Thread(target=work, args=(i,)) for i in range(3)]
    [t.start() for t in th]
    [t.join() for t in th]
    by = {i: v for i, v in out}
    assert by[0]["wait_s"] < 0.5 and by[2]["wait_s"] > by[1]["wait_s"] > 0.3
    assert by[0]["t_end"] <= by[1]["t_start"] + 0.05 and by[1]["t_end"] <= by[2]["t_start"] + 0.05
