#!/usr/bin/env python3
"""Start of the designer container: seed Claude Code's first-run answers in the home volume, then run the command."""
import json
import os
import sys
from pathlib import Path

import isolation

MARKER = "/tmp/isolation-ok"            # tmpfs: gone at every container start

HOME = Path(os.environ.get("HOME", "/home/designer"))
WORK = HOME / "work"


def seed(home=HOME, work=WORK, env=os.environ):
    """Skip the onboarding and "trust this folder?" screens (nobody could answer them in an unattended session)."""
    for d in (work, home / "state", home / ".claude"):
        d.mkdir(parents=True, exist_ok=True)
    f = home / ".claude.json"
    try:
        cfg = json.loads(f.read_text())
    except (OSError, ValueError):
        cfg = {}
    cfg["hasCompletedOnboarding"] = True
    cfg.setdefault("theme", "dark")
    cfg.setdefault("projects", {}).setdefault(str(work), {})["hasTrustDialogAccepted"] = True
    key = env.get("ANTHROPIC_API_KEY", "")
    if key:                                     # "Use this API key?": the user set it for exactly this
        ok = cfg.setdefault("customApiKeyResponses", {}).setdefault("approved", [])
        if key[-20:] not in ok:
            ok.append(key[-20:])
    tmp = f.with_name(".claude.json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    tmp.chmod(0o600)
    os.replace(tmp, f)


def main():
    # also for `run designer claude` (the login): nothing runs in a container that is not shut in
    if not isolation.check(MARKER, lambda *a: print(*a, flush=True)):
        sys.exit(78)
    for k in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_MODEL"):
        if not os.environ.get(k):
            os.environ.pop(k, None)             # an empty compose variable is not a setting
    seed()
    os.chdir(WORK)
    cmd = sys.argv[1:] or [sys.executable, str(Path(__file__).with_name("dispatcher.py"))]
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
