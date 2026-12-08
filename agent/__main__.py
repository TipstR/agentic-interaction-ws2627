"""Entry point.

    python -m agent "Was steht am 29.10.2026 im Kalender?"   # a requested run
    python -m agent --trigger                                # a triggered run, see trigger.py
"""

import sys

from .agent import run_agent
from .config import load_config
from .runlog import RunLog
from .trigger import run_trigger

USAGE = 'Usage: python -m agent "<question>"\n       python -m agent --trigger'


def main() -> int:
    args = sys.argv[1:]
    triggered = args == ["--trigger"]
    task = " ".join(args).strip()
    if not task or ("--trigger" in args and not triggered):
        print(USAGE, file=sys.stderr)
        return 2

    # Make sure umlauts print correctly on Windows consoles.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    try:
        cfg = load_config()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    log = RunLog(cfg.model, cfg.condition)
    try:
        if triggered:
            output = run_trigger(cfg, log)
        else:
            output = run_agent(task, cfg, log)
    except Exception as exc:
        log.write("error", ok=False, error=f"{type(exc).__name__}: {exc}")
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
