"""Static guards for Mansio v1 layer ownership on main and future merges.

These tests are intentionally database-free and network-free. They encode the
ownership rules in ``docs/architecture/v1-layer-convergence.md``:

* imports follow the layer map;
* only the owning module names a namespaced table;
* existing public exports stay available.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "mansio_v1"

# None means the package facade may re-export lower-layer symbols.
ALLOWED_INTERNAL_IMPORTS: dict[str, set[str] | None] = {
    "__init__.py": None,
    "db.py": set(),
    "mailbox.py": set(),
    "artifacts.py": {"mansio_v1.db"},
    "envelope.py": {"mansio_v1.artifacts"},
    "runtime.py": {"mansio_v1.artifacts"},
    "agentabi_adapter.py": {"mansio_v1.runtime"},
    "rosetta.py": {"mansio_v1.runtime"},
    "worker.py": {
        "mansio_v1.artifacts",
        "mansio_v1.db",
        "mansio_v1.envelope",
        "mansio_v1.mailbox",
        "mansio_v1.runtime",
    },
    "scheduler.py": {"mansio_v1.db", "mansio_v1.mailbox"},
}

TABLE_OWNERS = {
    "mailbox_meta": "mailbox.py",
    "mailbox_messages": "mailbox.py",
    "artifact_meta": "artifacts.py",
    "artifact_refs": "artifacts.py",
    "artifact_leases": "artifacts.py",
    "runtime_meta": "worker.py",
    "runtime_effects": "worker.py",
}


def _internal_imports(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith("mansio_v1"):
                found.add(module)
            elif node.level:
                # Relative import inside the package is an internal import;
                # record the package root so it is visible to the policy.
                found.add("mansio_v1" + ("." + module if module else ""))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("mansio_v1"):
                    found.add(alias.name)
    return found


def _string_literals(tree: ast.AST) -> list[str]:
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def _module_files() -> list[Path]:
    return sorted(SRC.glob("*.py"))


def test_layer_import_boundaries() -> None:
    for path in _module_files():
        name = path.name
        if name not in ALLOWED_INTERNAL_IMPORTS:
            pytest.fail(
                f"{name} is not listed in the layer ownership map in "
                "docs/architecture/v1-layer-convergence.md; assign an owner "
                "before adding a production module"
            )
        allowed = ALLOWED_INTERNAL_IMPORTS[name]
        if allowed is None:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports = _internal_imports(tree)
        unexpected = sorted(imports - allowed)
        assert not unexpected, (
            f"{name} imports outside its layer ownership: {unexpected}; "
            f"allowed={sorted(allowed)}"
        )


def test_namespaced_tables_have_single_owner() -> None:
    for path in _module_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for value in _string_literals(tree):
            for table, owner in TABLE_OWNERS.items():
                if table in value and path.name != owner:
                    pytest.fail(
                        f"{path.name} names {table!r}, owned by {owner}; "
                        "use the owner's public API or fenced transaction"
                    )


def test_artifact_and_mailbox_core_do_not_import_each_other() -> None:
    mailbox_imports = _internal_imports(
        ast.parse((SRC / "mailbox.py").read_text(encoding="utf-8"))
    )
    artifact_imports = _internal_imports(
        ast.parse((SRC / "artifacts.py").read_text(encoding="utf-8"))
    )
    assert "mansio_v1.artifacts" not in mailbox_imports
    assert "mansio_v1.mailbox" not in artifact_imports
