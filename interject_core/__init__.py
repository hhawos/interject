"""interject_core: host-agnostic core for the interject adapters.

Pure standard library. Hosts (WorkBuddy, Trae, ...) provide a thin glue module
that sets the default data dir and re-exports this package, e.g.:

    import sys
    from pathlib import Path
    for _cand in (Path(__file__).resolve().parent.parent.parent,
                  Path(__file__).resolve().parent):
        if (_cand / "interject_core").is_dir():
            sys.path.insert(0, str(_cand))
            break
    from interject_core import core as _ic
    globals().update({k: v for k, v in vars(_ic).items() if not k.startswith("__")})
    set_default_data_dir(Path.home() / ".workbuddy" / "interrupt")

Data dir resolution: the INTERJECT_HOME env var overrides everything (shared
by all hosts); otherwise each host glue sets its own default via
set_default_data_dir (WorkBuddy: ~/.workbuddy/interrupt, Trae: ~/.trae/interrupt).
"""
