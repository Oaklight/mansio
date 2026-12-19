# Wake acceptance probe — Section 11 task 8

Worktree: `/home/pding/projects/mansio-wt-wake-probe`, branch `feat/wake-probe-acceptance`.
Base: master `f037bbb` (PR #563 merged). Implement a reusable, opt-in probe harness that can
produce evidence rows for the per-CLI acceptance matrix. **Do not run live model calls** —
they need credentials, user consent and may spend credits. Tests use fakes only.

## Core (`agent/wake_probe.py`)

```python
@dataclass(frozen=True)
class ProbeEvidence:
    runtime: str
    test_name: str
    date: str                 # UTC ISO-8601, injected clock
    outcome: str              # "passed" | "failed" | "skipped"
    route: str                # wake.route result
    driver: str
    ack_source: str           # "echo" | "turn/completed" | "none"
    detail: str

def run_probe(runtime, *, session_id, text, tier=None, live=False, driver=None,
              ack_waiter=None, timeout=60.0, evidence_dir=None, now=None) -> ProbeEvidence
def append_evidence(evidence, *, path=None) -> Path
def read_evidence(path) -> list[ProbeEvidence]
```

Default `live=False` returns `outcome="skipped"` with `detail="live probe not enabled"`
and never invokes a driver. With `live=True`, call the registered driver, then wait on an
`AckWaiter` (`wait(session_id, timeout) -> str | None`). Only an echo/turn-completed
ack yields `passed`; a successful enqueue alone stays `failed` with `ack_source="none"`.
Write evidence as JSONL, 0600, under `MANSIO_WAKE_PROBE_DIR` or
`XDG_STATE_HOME/mansio/wake-probe`. No retry of side effects.

## Profiles (`agent/wake_probe_profiles.py`)

One frozen profile per runtime: `name`, `session_source`, `echo_path_builder`,
`prerequisites: tuple[str, ...]`, `notes`. Builders take `(session_id, workspace)` and return
a `Path` for a generic echo file; they must not touch the filesystem. Profiles describe
how a live test would obtain an echo for: Claude transcript, Codex `turn/completed`,
opencode session messages, agy ACP `session/update`, pi extension echo. No subprocess is
run in profiles. `profile_for(name)` raises `ConfigError` for unknown runtimes.

## CLI (owner: me)

`mansio-agent wake-probe --runtime ... --session-id ... [--message ...] [--live]
[--timeout N] [--evidence-dir PATH] [--format json|text]`; default dry-run.

## Ownership — strict

- Agent A: new `agent/wake_probe.py`, new `tests/test_wake_probe.py`.
- Agent B: new `agent/wake_probe_profiles.py`, new `tests/test_wake_probe_profiles.py`.
- Do not edit `cli.py`, `config.py`, `wake.py`, `watch.py`, docs, existing tests, or each other's files.
  Do not commit, push, run live CLIs, or change user config. Python >= 3.10, stdlib only,
  English comments, Google-style docstrings. Run ruff and your tests; report API and results.
