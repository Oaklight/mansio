# Execution host policy (owner directive, 2026-12-23)

- **lambda10 only:** every formal experiment, benchmark, performance test, real-model experiment and large-scale test runs on the remote host `lambda10`.
- **pding-x1 (development host) only:** development, light unit tests (offline, fake transport, tiny cells), result analysis and paper builds.
- **If lambda10 is unavailable:** wait or report the exact blocker. Never fall back to a local run. Partial local files are never mixed into evidence.
- **Existing runs are not restarted or duplicated.** Checks use read-only independent ssh (hostname, PIDs, advancing logs).

## How this is enforced in the repository
- `research/v1_scale/hostguard.py: require_lambda10()` is called by the Stage A runner CLI (`runner.py`), the Stage B arm runner and probe; the Stage C runners (`run_c0.py`, `run_arm_c.py`) refuse live mode off lambda10 and also need the owner approval variable for C0b.
- The only bypass is `MANSIO_ALLOW_LOCAL_SMOKE=1`, meant for tiny offline smoke tests; it must never be set for evidence runs. Unit tests call internal functions directly and do not need it.
- Early history, disclosed: five Stage A cells and one 213-call capacity probe ran on pding-x1 before this rule; they are labelled LOCAL partial / non-evidence and are not in any aggregate.
