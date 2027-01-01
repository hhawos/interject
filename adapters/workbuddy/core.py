"""WorkBuddy glue over interject_core.core: default data dir ~/.workbuddy/interrupt.

The INTERJECT_HOME env var still overrides everything (shared across hosts).
Re-exports every public and private name of interject_core.core so callers can
`import core` and use it exactly like the old single-file core.
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _cand in (_HERE.parent.parent, _HERE):  # repo root (dev) / installed app dir
    if (_cand / "interject_core" / "core.py").is_file():
        if str(_cand) not in sys.path:
            sys.path.insert(0, str(_cand))
        break

import interject_core.core as _ic  # noqa: E402

globals().update({k: v for k, v in vars(_ic).items() if not k.startswith("__")})

set_default_data_dir(Path.home() / ".workbuddy" / "interrupt")
