# Idle wake drivers — five-runtime implementation contract

Worktree: `/home/pding/projects/mansio-wt-idle-wake`, branch `feat/idle-wake-five-runtimes`.
Base: master `aec7201` (contains PR #561 and #562). Read `packages/mansio-client/src/mansio_client/agent/wake.py` first:
`wake.route(manifest, available=..., handlers=...)` and `wake.dispatch(...)` already exist and are unit-tested.

## Driver protocol (`agent/wake_drivers/base.py`)

```python
@dataclass(frozen=True)
class WakeResult:
    status: str            # "enqueued" | "processed" | "failed"
    detail: str = ""

class WakeDriver(Protocol):
    name: str
    def available(self, *, session_id: str | None, workspace: Path | None) -> bool: ...
    def wake(self, text: str, *, session_id: str | None, tier: str,
             workspace: Path | None) -> WakeResult: ...
```

`agent/wake_drivers/__init__.py` exposes `get_driver(runtime: str) -> WakeDriver | None` and
`DRIVERS: dict[str, WakeDriver]`. No driver imports `config`, `wake`, or `cli` (avoid cycles).
Only stdlib + `mansio-core`; Python >= 3.10; Google-style docstrings on public APIs; English comments.

## Runtime mechanisms (probed locally 2026-12-06, versions in parentheses)

| runtime | native path | fallback |
| --- | --- | --- |
| claude (2.1.299) | no external user-role injection; installed Stop hook + `asyncRewake` exit 2 is the wake | tmux bridge → nextTurn pointer |
| codex (0.162.1) | `codex queue --thread <id> --message <text>` (confirmed by `codex queue --help`) | installed Stop hook → tmux → nextTurn |
| opencode (1.19.0) | local server `POST /session/{id}/message` with `{"parts":[{"type":"text","text":...}]}`; async `prompt_async` returns 204; v2 `POST /api/session/{id}/prompt` accepts `delivery: steer|queue` | installed `session.idle` plugin → tmux → nextTurn |
| agy (1.5.25) | ACP stdio: `agy acp` → `initialize` → `session/resume` (or `session/load`) → `session/prompt` with text parts; conversation id from `agy conversations list` | installed Stop hook (`decision:"continue"`) → tmux → nextTurn |
| pi (1.2.0) | extension bridge: local Unix socket → `pi.sendMessage({customType:"mansio-wake",content:[{type:"text",text:body}],display:true},{triggerTurn:true,deliverAs:"steer"})` after `session_start` | `pi --mode rpc` prompt → tmux → nextTurn |

Never claim a driver woke an idle session without an explicit acknowledgement (`turn/completed`,
echo, HTTP 2xx + session status, ACP prompt response). Enqueue is not processed.

## Ownership — strict, no cross edits

- Agent A: new `agent/wake_drivers/base.py`, `agent/wake_drivers/__init__.py` (registry skeleton,
  A owns it), `agent/wake_drivers/claude.py`, `agent/wake_drivers/codex.py`; tests
  `tests/test_wake_drivers_base.py`, `test_wake_claude.py`, `test_wake_codex.py`.
- Agent B: new `agent/wake_drivers/opencode.py`, `agent/wake_drivers/agy.py`,
  `agent/wake_drivers/pi.py`, `agent/assets/pi-wake.js`; tests
  `tests/test_wake_opencode.py`, `test_wake_agy.py`, `test_wake_pi.py`.
  B imports `base.py` but does NOT edit it or `__init__.py`; report the driver classes for me to register.

Do not edit: `config.py`, `agent/cli.py`, `wake.py`, `watch.py`, `runtimes.py`, `docs/`, `design/`,
existing tests, or any file owned by the other driver agent. Do not commit or push. Do not change
user config or start interactive CLI sessions; tests must use fakes/mocks only. Run `ruff check`
and your own tests, report pass/fail counts and any blocked item under 500 words.
