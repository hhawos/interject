#!/usr/bin/env python
"""Single-process hook glue (host-agnostic; identical for WorkBuddy and Trae).

Reads one hook JSON payload on stdin, dispatches via interject_core.hooklib on
hook_event_name, writes at most one JSON object on stdout. Never raises, never
exits non-zero.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # app/ dir -> core.py

try:
    import core
    from interject_core import hooklib
except Exception:  # pragma: no cover - core must exist next to hooks/
    sys.exit(0)

handle, main = hooklib.make(core)

if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
