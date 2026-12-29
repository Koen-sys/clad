#!/usr/bin/env python3
"""Claude Code status line of the designer container: keeps the plan's 5-hour and weekly use for the usage robot.
Reads the status line JSON on stdin (https://code.claude.com/docs/en/statusline, `rate_limits`: only for claude.ai
subscriptions) and writes $HOME/state/usage.json, which reporter.py sends to Clad. Prints nothing."""
import json
import math
import os
import sys
import time

OUT = os.path.join(os.environ.get("HOME", "/home/designer"), "state", "usage.json")


def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def windows(data):
    out = {}
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    for key in ("five_hour", "seven_day"):
        w = limits.get(key) if isinstance(limits, dict) else None
        used = number(w.get("used_percentage")) if isinstance(w, dict) else None
        if used is not None:
            out[key] = {"used_percentage": used, "resets_at": number(w.get("resets_at"))}
    return out


def main(out=OUT):
    try:
        found = windows(json.load(sys.stdin))
        if found:
            os.makedirs(os.path.dirname(out), exist_ok=True)
            tmp = f"{out}.{os.getpid()}"
            with open(tmp, "w") as f:
                json.dump({"updated": time.time(), "windows": found}, f)
            os.replace(tmp, out)
    except (OSError, ValueError):
        pass


if __name__ == "__main__":
    main()
