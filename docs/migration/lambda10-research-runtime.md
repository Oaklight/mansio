# Lambda10 research and benchmark runtime plan

Status: **proposed and prepared; no production change**. This runbook covers
the safe migration of Mansio v1 research and benchmark execution to the
research host reached through SSH alias `lambda10` via the configured jump
host. No local disk IO benchmark, benchmark load test, or large transfer was
run while preparing this plan.

## Audit facts (verified 2026-12-19 UTC)

SSH config resolves `lambda10` to the research host on port 22 through the
configured jump host. Direct login works with BatchMode key auth; the SSH
session warns that the connection does not use a post-quantum key exchange.
Site-specific hostnames and absolute home paths are omitted from this public
document; all scripts derive them from `$HOME` and the environment overrides
listed above.

| Area | Verified fact | Evidence command |
| --- | --- | --- |
| Host and OS | Research host (FQDN omitted), Ubuntu 22.04.5 LTS, kernel `5.15.0-177-generic`, bare metal (`systemd-detect-virt` reported `none`) | `hostname -f`, `cat /etc/os-release`, `uname -sr`, `systemd-detect-virt` |
| CPU | 48 logical CPUs; 2 sockets x 12 cores x 2 threads, Intel Xeon Silver 4214 @ 2.20 GHz | `nproc`, `lscpu` |
| Memory | 251 GiB RAM (39 GiB used, 209 GiB available at audit time); 2 GiB swap | `free -h`, `/proc/meminfo` |
| Home filesystem | `$HOME` resolves to the NFS home mount (site NFS server, name omitted), XFS, 400T total, 399T used, 1.8T available, **100% used**. Do not place artifacts or databases in home. | `readlink -f ~`, `findmnt -T ~`, `df -hT ~` |
| `~/ml_lab` | Symlink `$HOME/ml_lab` -> shared NFS project root on the site NFS server (hostnames and absolute path omitted); NFSv4.2, 188T total, 114T used, **75T available** (61%), inode use 1%, 75T free blocks | `readlink -f ~/ml_lab`, `findmnt -T ~/ml_lab`, `df -hT ~/ml_lab`, `df -i ~/ml_lab` |
| Local ext4 | Node-local root ext4 filesystem: 1.7T total, 106G used, **1.5T available** (7% used). `/tmp` and `/var/tmp` are on this ext4; `/dev/shm` is tmpfs 126G. | `findmnt -T /tmp`, `df -hT /tmp /var/tmp /dev/shm` |
| `/tmp` cleanup | `tmpfiles.d/tmp.conf` has `D /tmp 1777 root root -`; `/var/tmp` age rule is commented out. Prefer `/var/tmp` on the same ext4 for run state that must survive a reboot. | `cat /usr/lib/tmpfiles.d/tmp.conf` |
| Quota | `quota -s` exits 1 with no output; the NFS mount shows no quota option. Hard/soft quota status is **unconfirmed**; only filesystem free space is verified. | `quota -s; echo $?`, `findmnt -T ~/ml_lab` |
| Scheduler | No scheduler binaries or configs found: `sbatch`, `squeue`, `srun`, `qsub`, `qstat`, `bsub`, `bjobs`, `runjob`, `flux` missing; `/etc/slurm*`, `/etc/pbs*`, `/opt/slurm*`, `/opt/pbs*` absent; `slurmd` inactive. | audit script `scripts/migration/audit_lambda10.sh` |
| Containers | `docker`, `podman`, `singularity`, `apptainer`, and `module` are not on PATH; `/opt` has no container runtime. | `command -v`, audit script |
| Site policy | `/etc/motd` contains only the federal system-use notice. No local usage-policy or job-limit file was found on the host. The host is shared: other users' processes were observed on the host (`ps`); interactive login count was 1 at audit time. | `cat /etc/motd`, `who`, `ps` |
| Python | System `python3` is 3.10.12 with SQLite 3.37.2 and pytest 9.1.1; `pip` is broken (`ModuleNotFoundError: No module named 'pip'`) and `python3 -m pip` is absent. No `uv`, `sqlite3` CLI, or `gh`. | `python3 --version`, `python3 -m pip --version` |
| Usable Python | `$HOME/ml_lab/envs/pyco/bin/python3.12` is Python 3.12.16 with pytest 9.2.0 and SQLite 3.54.1. It satisfies the v1 `requires-python = ">=3.11"`. | direct `--version`, `-m pytest --version`, `sqlite3.sqlite_version` |
| Git access | `git` 2.34.1; `rsync`, `tmux` present. HTTPS `git ls-remote https://github.com/Oaklight/mansio.git HEAD` succeeds from lambda10. Repo is public, about 4.9 MB (`diskUsage` 4968 KB), so a clone is a small transfer. | `git --version`, `git ls-remote`, GitHub repo metadata |
| Limits | `ulimit -n` is 1024; no explicit per-user cgroup limit check was verified. | `ulimit -a`, audit script |

## Safety decision: what may run on lambda10

`lambda10` is a shared host with no scheduler, no container runtime, and no
confirmed quota or local policy allowing bulk benchmark campaigns. Until site
owners confirm compute policy and resource limits:

- Run only lightweight, bounded unit/smoke tests (seconds of single-host CPU).
- Do not run `research/auth-diagnosis/microbench.py`, HTTP concurrency tests,
  disk IO benchmarks, or sustained load tests on `lambda10`.
- Do not run containers or install system packages.
- Keep active SQLite state on node-local ext4, not on NFS.
- Do not modify host keys, SSH configuration, DNS, or network/egress settings.

The `audit_lambda10.sh` script is read-only. `prepare_lambda10.sh` creates only
the directories and Git checkouts named below. `smoke_lambda10.sh` runs unit
tests and one-item functional roundtrips only.

## Storage layout

Use canonical resolved paths; `~/ml_lab` is a symlink.

```text
$HOME/ml_lab/mansio-v1/                        # shared NFSv4.2 root, durable, 75T free
  artifacts/        # immutable LocalCas object bytes and staging
  results/          # benchmark JSON/log files and summaries
  logs/             # run logs
  checkouts/
    mansio-v1/                  # isolated detached checkout of MANSIO_REF
    v1-minimal-core/            # detached PR #594 worktree
    v1-artifact-reduction/      # detached PR #595 worktree

/var/tmp/$USER/mansio-v1/active/               # local ext4, 0700, node-local
  artifacts.db      # LocalCas SQLite catalog in WAL mode
  mailbox.db        # Mailbox SQLite database in WAL mode
  pytest.*/         # ephemeral unit-test databases and TMPDIR
```

Rules for the split:

1. Put artifact bytes, benchmark outputs, and logs on `ml_lab` NFSv4.2.
2. Put every active SQLite database, `-wal`, and `-shm` file on local ext4.
   Never open a live SQLite WAL database from NFS.
3. `LocalCas(root=...)` defaults its catalog to `<root>/artifacts.db`. When
   `root` is on `ml_lab`, always pass an explicit `db_path` on local ext4:
   `LocalCas(root=$HOME/ml_lab/mansio-v1/artifacts/..., db_path=/var/tmp/$USER/mansio-v1/active/artifacts.db)`.
4. Prefer `/var/tmp` over `/tmp` for the active directory because both are on
   the same ext4 but `/tmp` is cleared by tmpfiles policy. Both are node-local:
   not shared across hosts and not backed up. Copy consistent SQLite backups
   (for example SQLite `.backup` after checkpoint) to `ml_lab` if state must
   outlive this node's local disk.
5. Create user directories with mode `0700`. The v1 database helpers enforce
   `0600` on SQLite databases and sidecars; callers still choose directories.
6. The `mansio-v1` project directory and its subdirectories are mode `0700`
   (inherited setgid is cleared by the prepare script); do not relax permissions
   without a sharing decision.

## Commands

Run from the repository checkout on any host that has SSH access to `lambda10`:

```bash
# 1. Read-only host audit (no writes, no benchmarks)
ssh lambda10 'bash -s' < scripts/migration/audit_lambda10.sh

# 2. Isolated storage and checkout preparation (creates directories and clone)
ssh lambda10 'MANSIO_REF=docs/lambda10-research-migration bash -s' \
  < scripts/migration/prepare_lambda10.sh

# 3. Lightweight smoke tests from the prepared checkout
ssh lambda10 \
  'bash "$HOME/ml_lab/mansio-v1/checkouts/mansio-v1/scripts/migration/smoke_lambda10.sh"'
```

`prepare_lambda10.sh` checks that the shared root resolves on NFS, that the
active root resolves on ext4, refuses dirty checkouts, fails if the requested
remote ref is absent instead of silently falling back to a local ref, and
updates detached worktrees for `MANSIO_PR_REFS` (default `v1/minimal-core
v1/artifact-reduction`). `git worktree list` in the main checkout is the source
of truth for registered worktrees; the script prunes stale registrations.
`smoke_lambda10.sh` verifies those filesystems again, points `TMPDIR` and pytest
`--basetemp` at local ext4, and deletes only its own temporary test directory.

## Coordination with open PRs and ADRs

Verified at audit time via `git ls-remote` and `gh pr view`:

- **PR #594** (`v1/minimal-core`): open; adds minimal SQLite WAL
  mailbox core (`src/mansio_v1/mailbox.py`), docs, README link,
  `tests/conftest.py`, and tests including committed SIGKILL and multiprocess
  regressions. It is stdlib-only and does not add `pyproject.toml`. Its
  `docs/mailbox.md` still cites pre-rebase PR numbers `#585`/`#587`; a follow-up
  edit should update those to `#594`/`#595`. No shared-schema conflict: the
  mailbox owns only `mailbox_meta`/`mailbox_messages` and never touches
  `PRAGMA user_version`. Check the PR head for the current test count.
- **PR #595** (`v1/artifact-reduction`): open; adds package scaffold
  (`.gitignore`, `pyproject.toml`, `src/mansio_v1/__init__.py`), shared
  `src/mansio_v1/db.py`, `src/mansio_v1/artifacts.py`, and the contract doc.
  Its contract doc also cites stale pre-rebase PR numbers `#587`/`#585`; update
  to `#594`/`#595` in a follow-up. `pyproject.toml` owns pytest configuration
  (`pythonpath = ["src"]`) and `requires-python = ">=3.11"`. Check the PR head
  for the current test count.
- **Merge independence**: `git diff --name-status origin/main...<branch>` shows
  no overlapping paths between #594 and #595. #595 supplies the package
  scaffold and shared DB helper; #594 supplies the mailbox and test conftest.
  Both can merge in either order without textual or schema conflicts. Do not
  modify either PR branch from this migration work.
- **ADR PRs** (documentation only): PR #592 (`v1/identity-presence`)
  adds `docs/adr/0001-identity-and-presence.md` and `docs/adr/README.md` with a
  unique-number table reserving `0002` for #593 and `0003` for #596; merged to
  `main` as commit `b7000d2`. PR #593 (`v1/comm-semantics`) adds
  `docs/adr/0002-communication-semantics.md`; merged to `main` as commit
  `3f0f857`. PR #596 (`v1/retention`, head `4ea3e4e`) adds
  `docs/adr/0003-retention-and-record-lifecycle.md`. This migration change
  deliberately adds no `docs/adr/` file so it cannot collide with the ADR index
  or number reservations; if a runtime ADR is wanted later, reserve the next
  number in `docs/adr/README.md` after #592 landed.
- **Semantics alignment**: the layout keeps immutable artifact bytes and
  content-addressed records on durable storage while keeping mutable SQLite
  coordination and catalog state local and transactional, consistent with
  the artifact contract (#595) and mailbox/retention ADRs (#593/#596).

## Smoke test scope

`smoke_lambda10.sh` runs only:

1. PR #594 unit tests (`tests/test_mailbox.py`, 29 tests) with temporary
   SQLite databases under local ext4.
2. PR #595 unit tests (4 files, 32 tests) with temporary CAS/catalog files
   under local ext4.
3. Main research regression tests (`research/auth-diagnosis/tests/test_auth_diagnosis.py`,
   8 self-contained tests; the v0 parity test is skipped when no v0 checkout is
   present). It does not invoke `microbench.py` or any HTTP/load benchmark.
4. One-item `storage_layout_smoke.py`: publishes and resolves a 29-byte object
   with artifact bytes under `ml_lab` and the SQLite catalog under local ext4,
   then enqueues/claims/acks one mailbox message on local ext4 and checks both
   databases are in WAL mode and on the active root.

### Verification record

Verified on 2026-12-19 UTC on the research host from the prepared checkout
(branch `docs/lambda10-research-migration`, commit `2810140`):

- `prepare_lambda10.sh`: created the layout, cloned the public repo (6.3 MB
  total for three detached checkouts), checked out PR #594 `754e348`, PR #595
  `2d084b8`, and the migration branch; all three checkouts were clean;
  directories were mode `0700`; local active dir had only the smoke temp dirs.
- `smoke_lambda10.sh` with `$HOME/ml_lab/envs/pyco/bin/python3.12`:
  - PR #594 `tests/test_mailbox.py`: 29 passed in 0.62 s.
  - PR #595 artifact suite (4 files): 56 passed in 1.16 s (32 test
    functions, parametrized cases included).
  - `research/auth-diagnosis/tests/test_auth_diagnosis.py`: 8 passed,
    1 skipped in 0.10 s (v0 parity skipped because no v0 checkout exists on
    lambda10).
  - `storage_layout_smoke.py`: PASS; artifact object written under
    `$HOME/ml_lab/mansio-v1/artifacts/.../objects/...`, artifact catalog and
    mailbox DB written under `/var/tmp/$USER/mansio-v1/active/...`, both SQLite
    catalogs in WAL mode, and the smoke temp directories were removed after
    the test. The smoke script was later hardened to check filesystem types
    with `findmnt` and to assert the database file device and `synchronous`
    PRAGMA; that hardened check is not part of this historical run record.
- No `microbench.py`, HTTP load test, disk IO benchmark, or large transfer was
  run. Smoke test temp directories were cleaned up; `artifacts/` and `active/`
  were empty after the run.

## Caveats and open items

- Quotas are unconfirmed (`quota` returned no data; no mount quota option).
  Monitor `df` and keep artifacts bounded; ask site owners for quota status.
- No scheduler or container runtime; site policy for shared-host compute is
  unconfirmed. Keep benchmarks off lambda10 until approved.
- Node-local ext4 is single-node and not backed up; `/tmp` has boot cleanup
  rules. Use `/var/tmp` and copy consistent database backups to `ml_lab`.
- NFSv4.2 directory fsync/locking behavior was exercised only by the single
  smoke roundtrip. The smoke deliberately does not exercise an NFS-backed
  SQLite WAL database; no WAL-on-NFS configuration is supported or validated
  by this evidence. Do not host live SQLite WAL or multi-node writers on NFS.
- The auth-diagnosis benchmark still expects a separate v0 checkout path via
  `MANSIO_V0_ROOT`; none exists on lambda10. Reproducing full v0 parity or
  benchmarks requires a reviewed isolated v0 checkout and explicit permission
  to run bounded load tests.
- The research host has a post-quantum key-exchange warning from OpenSSH and
  is reached through the configured jump host; no host-key, SSH config,
  tunnel, or egress changes are part of this migration.
