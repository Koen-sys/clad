# Contract 5: a real build sandbox, and deleting projects

What the user asked for: "Add a proper sandbox for the Claude agents" and "I want to be able to delete projects inside
Clad."

Read `~/clad/CLAUDE.md`, `docs/CONTRACT-4-accounts-designer.md`, `docs/COORDINATION.md`, `server/app.py`
(`run_build`, `_limits`, `inspect_step`, `import_into`, `ensure_brep`, measure), `server/worker.py`,
`server/designer.py` and `server/auth.py` first.

## Why

Since accounts landed (contract 4), every build runs code from someone other than the admin. It's either
Claude-written code based on a user's prompt and pictures (which can be prompt-injected), or code any logged-in user can
POST straight to `.../versions`. Today the worker runs as the same Unix user as the server, with only rlimits and a
best-effort AST filter. It can read `data/clad.db` (password hashes, encrypted keys), `data/secret.key` (which decrypts
every user's API key), `data/service.token` (admin access), `~/.claude`, `~/.config/anthropic`, `~/brain` and other
users' work dirs. It can also open network connections, for example to the server's loopback admin access, and signal
other processes.

## Constraints on this VM (verified)

- No sudo. Unprivileged user namespaces are blocked (`unshare -Ur` fails: AppArmor). So no bwrap, nsjail, podman or
  rootless containers.
- `systemd-run --user` sandbox properties (`PrivateNetwork`, `ProtectHome`, ...) are **silently ignored** for the user
  manager. Don't rely on them. Resource properties do work in a `--scope`/unit: `MemoryMax`, `TasksMax`, `CPUQuota`,
  `RuntimeMaxSec` (cgroup v2 controllers cpu, memory, pids are delegated).
- Kernel 6.17: **Landlock ABI 7** is available (filesystem rules, TCP bind/connect rules since ABI 4, scoping of
  signals and abstract unix sockets since ABI 6). `libseccomp.so.2` (2.6.0) is installed. Yama `ptrace_scope` = 1.

## 1. The sandbox: `server/sandbox.py` (new) plus a launcher

All untrusted OpenCascade work goes through one function: `sandbox.run(argv, *, rw_dir, ro_paths, timeout, mem_mb,
cpu_pct, tasks, env) -> CompletedProcess-like`. Callers: `run_build` (every build), STEP inspection on import
(`inspect_step` or whatever parses user STEP files), and the BREP measure path if it loads files in the server process.
If loading a BREP produced by a sandboxed build in the server process is the only way measure works now, move it into a
sandboxed subprocess as well (a short-lived `python -m server.measure_worker`), unless that makes measuring slower than
~1.5 s; in that case note it and keep it in-process.

Layers, applied in a small launcher (`python -m server.sandbox_exec ...` or a `preexec_fn`), **before** the untrusted
code starts, in this order:
1. **Clean process state:** fresh session (`setsid`), close all fds except 0/1/2 (`close_fds=True`), umask 077, cwd =
   the build's rw dir. Minimal env: `PATH=/usr/bin:/bin`, `HOME=<rw dir>`, `TMPDIR=<rw dir>/tmp`, `LANG=C.UTF-8`, and
   `LD_LIBRARY_PATH` (needed for libGL from `~/clad/syslibs`). Nothing else: no CLAD_*, no ANTHROPIC_*, no
   XDG_RUNTIME_DIR, no DBUS address.
2. **rlimits** (keep the current ones): AS/DATA from `CLAD_BUILD_MEM_MB`, CPU seconds, NOFILE 256, FSIZE 512 MB,
   CORE 0, NPROC (limited, OCC uses threads: measure what it needs).
3. **`prctl(PR_SET_NO_NEW_PRIVS, 1)`**.
4. **Landlock** (via ctypes on syscalls 444/445/446, no new dependency, handle ABI ≥ 1 gracefully):
   - Handled FS rights: everything the running ABI supports (including REFER, TRUNCATE, IOCTL_DEV).
   - Read + execute: the Python install the venv uses (`sys.base_prefix`), the venv (`sys.prefix`, the
     site-packages), `/usr/lib`, `/usr/lib64`, `/lib`, `/lib64`, `/usr/share` (zoneinfo, fonts if needed),
     `/etc/ld.so.cache`, `/etc/localtime`, `/etc/ssl` only if something needs it (it shouldn't), `~/clad/syslibs`,
     and `~/clad/server` (the worker module) **read-only**.
   - Read-only devices: `/dev/null` (read+write), `/dev/urandom`, `/dev/zero`. Nothing else in `/dev`.
   - `/proc`: grant nothing if the build works without it. If OCC or numpy need `/proc/self/...` or `/proc/cpuinfo`,
     grant only those specific files (Landlock rules on a file are fine). `/sys/devices/system/cpu` read-only if
     thread pools need it. Document what you had to grant and why.
   - Read + write: only the build's own rw dir (the version output dir, which holds part.py, printer.json,
     `source.step` linked/copied in, and tmp/). Aux inputs like `source.step` must be **copied** (or hard-linked
     read-only) into the rw dir, not symlinked to the work dir. Landlock checks the resolved path.
   - Explicitly **not** reachable: `~/clad/data` (other than the build's own dir), `~/clad/work`, the rest of `$HOME`,
     `/tmp` (except the private TMPDIR), `/run/user/1000`.
   - Net (ABI ≥ 4): handle `BIND_TCP` and `CONNECT_TCP` with no allowed ports.
   - Scope (ABI ≥ 6): `LANDLOCK_SCOPE_SIGNAL | LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET`.
5. **seccomp** via libseccomp through ctypes (`libseccomp.so.2`; `seccomp_init`, `seccomp_rule_add`, `seccomp_load`;
   no new pip dependency unless ctypes is unworkable). Default action allow. Return `EPERM` for these:
   - `socket` for every family except `AF_UNIX`, plus `socketpair` with a non-AF_UNIX family
   - `ptrace`, `process_vm_readv`, `process_vm_writev`, `kcmp`, `pidfd_open`, `pidfd_getfd`, `pidfd_send_signal`
   - `mount`, `umount2`, `pivot_root`, `chroot`, `unshare`, `setns`
   - `clone` and `clone3` with namespace flags. For `clone3`, which can't be filtered by flags, return `ENOSYS` so
     glibc falls back to clone.
   - `bpf`, `perf_event_open`, `userfaultfd`, `keyctl`, `add_key`, `request_key`, `io_uring_setup`, `io_uring_enter`,
     `io_uring_register`, `kexec_load`, `init_module`, `finit_module`, `delete_module`, `personality` (except 0 /
     PER_LINUX), `acct`, `swapon`, `swapoff`, `reboot`, `syslog`, `quotactl`, `name_to_handle_at`,
     `open_by_handle_at`, `ioperm`, `iopl`
   - `execve` and `execveat` **after** the worker has started. Load the filter in the worker process itself as the
     very first thing in `server/worker.py`'s `main`, before importing or running user code. The launcher's own execve
     of python happens before that. The landlock ruleset can also be applied there instead of in a preexec_fn; pick
     whichever makes the order correct and testable. If OCC legitimately forks or execs (it shouldn't), document it.
   - Kill the process (`SCMP_ACT_KILL_PROCESS`) on any architecture other than x86_64.
6. **cgroup limits:** run the launcher under `systemd-run --user --scope --quiet --collect -p MemoryMax=<mem>M
   -p MemorySwapMax=0 -p TasksMax=<n> -p CPUQuota=<pct>% -p RuntimeMaxSec=<timeout+5>`. On timeout, kill the whole
   scope (`systemctl --user kill --signal=KILL <unit>` or `stop`), not just the direct child, so threads and children
   die too. Use a unique unit name per build (`clad-build-<uuid>`). If `systemd-run` isn't available (Docker), fall back
   to rlimits plus killing the process group, and log once that cgroup limits are off.
7. **Concurrency:** keep `build_lock` semantics or a semaphore. Builds from different users must not share a rw dir.

Behaviour:
- `CLAD_SANDBOX=strict` (default): if Landlock or seccomp can't be applied, the build **fails** with a clear error
  ("sandbox unavailable: ..."), not silently unsandboxed. `CLAD_SANDBOX=off` exists for development and is logged loudly
  at startup. Startup logs one line: Landlock ABI, seccomp ok, cgroup ok or off.
- Keep the AST filter in designer.py as an early, friendlier error, but it's no longer the security boundary.
- Output size: cap what the server reads back (mesh.json and others; reject files above e.g. 200 MB) and parse
  `result.json`/`report.json` defensively. They are now untrusted input to the server.
- `ensure_brep`, thumbnails and downloads: the server only serves files from the version dir by fixed names (as now).
  Make sure a build can't plant a symlink there that the server then follows (`os.open` with `O_NOFOLLOW`, or check
  `is_symlink()` before serving or reading any file from a version dir).

## 2. Escape tests: `tests/test_sandbox.py`

Each test builds a part.py through the real `run_build` path and asserts the build reports the attempt as failed or
denied (the part.py catches the exception and prints a marker, or the build fails). Cover:
1. reading `data/secret.key`, `data/clad.db`, `data/service.token`, `~/.claude/`, `~/brain/Home.md`, another
   project's work dir, `/etc/passwd`. `/etc/passwd` should be denied too, since `/etc` isn't granted.
2. writing outside the rw dir (`~/clad/work/x`, `/tmp/x`, `$HOME/x`).
3. TCP connect to 127.0.0.1:8801 and to 1.1.1.1:443; UDP socket; `AF_NETLINK` socket.
4. `os.kill(<server pid>, 0)` and signalling the parent; `ptrace` via ctypes; reading `/proc/<server pid>/environ`.
5. `subprocess.run(["sh","-c","id"])` and `os.execv` fail.
6. fork bomb (`os.fork` loop) is contained by TasksMax/NPROC and the build fails cleanly; memory hog hits MemoryMax;
   `while True: pass` hits the timeout and the whole scope is gone afterwards (`systemctl --user list-units 'clad-build-*'`
   is empty).
7. a symlink `part.stl -> /home/adminusr/clad/data/secret.key` planted in the output dir isn't served by the files route.
8. a normal build still works: an existing part (e.g. `l-bracket-demo`'s current part.py, from a copy) and an
   imported STEP (`auto-onderdeel`'s isofix part, from a copy) build with identical stats to before. Measure still
   works. Record build time before and after; report the overhead.

## 3. Deleting projects

- `DELETE /api/projects/{ref}`: only the owner or an admin. Others get 404 through the existing middleware. Resident
  projects (no owner) are admin-only. It:
  - cancels or waits out an active or queued designer run for that project (no run may write into a deleted project);
  - deletes the DB rows (rely on ON DELETE CASCADE where the schema has it, and check every table that references
    projects: parts, versions, comments, anchors, replies, messages, assembly tables, designer_runs keep their row with
    project_id set to NULL or stay as-is for usage totals, so the user's 30-day usage stays correct);
  - removes `data/projects/<pid>/` (builds, uploads, snapshots) and `work/<slug>/` with `shutil.rmtree`, after
    verifying both resolved paths are inside DATA/WORK (no traversal through the slug);
  - clears presence/activity for it; returns 204.
- Web UI:
  - A delete action on each project card on the home page (in a small "⋯" menu, not a bare trash icon next to Open)
    and in the project page header menu.
  - A confirmation modal: "Delete <name>? This deletes all parts, versions, comments and chat. It can't be undone." The
    user must type the project name to enable the red Delete button. After deleting from the project page, go home.
- CLI: `clad delete <project> --yes` (refuses without `--yes`).
- Tests: owner deletes (rows and dirs gone), another user gets 404 and nothing is deleted, admin can delete a
  resident project, a running designer run (fake client) is stopped and doesn't recreate files, and a slug containing
  `..` can't escape.

## 4. Working rules

- The assembly session may still be active: read `docs/COORDINATION.md` and follow its rules. Make small targeted
  Edits to shared files (server/app.py, web/app.js, web/index.html, web/style.css, bin/clad), re-read before each edit,
  never Write a whole shared file. New code goes in new files (`server/sandbox.py`, `server/sandbox_exec.py` if needed,
  `server/measure_worker.py` if needed, `web/deleteproject.js`, `tests/test_sandbox.py`, `tests/test_delete.py`).
- Develop and test on port 8821 with a fresh copy of the live data and work under
  `/tmp/claude-1000/s/260324408677/scratchpad/clad-test5/` (`CLAD_DATA`, `CLAD_WORK`, LD_LIBRARY_PATH as in the unit). The
  sandbox tests must point at the real paths listed in §2 (reading them must be denied), but must never write to them.
- No schema change is expected. If you need one, log it in COORDINATION.md first.
- At the end: run the whole test suite (`.venv/bin/python -m pytest tests`), write a dated line in COORDINATION.md,
  restart the live service once, check `curl -s localhost:8801/healthz`, `clad projects`, `clad parts auto-onderdeel`,
  and one real build through the live server on a **throwaway** project created with `clad new sandbox-check` (delete it
  afterwards with the new delete command).
- Update `~/clad/CLAUDE.md` (sandbox section, `clad delete`), `README.md` (sandbox, `CLAD_SANDBOX`, Docker notes:
  Landlock and seccomp work in containers; the compose file should not need `privileged`; say what the container's
  default seccomp profile must allow, if anything) and `docker-compose.yml`/`Dockerfile` if needed.
- Report: what each layer enforces, what you had to grant and why, test output, build-time overhead, anything not done.
