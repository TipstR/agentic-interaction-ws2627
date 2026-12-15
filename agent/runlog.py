"""JSONL run log: one file per run in logs/<YYYY-MM-DD>/, one JSON object per line."""

import json
import uuid
from datetime import datetime, timezone

from .config import REPO_ROOT

LOG_DIR = REPO_ROOT / "logs"


class RunLog:
    def __init__(self, model: str, condition: str):
        self.run_id = uuid.uuid4().hex
        self.model = model
        self.condition = condition
        now = datetime.now()
        day_dir = LOG_DIR / now.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        self.path = day_dir / f"{now.strftime('%H%M%S')}_{self.run_id[:8]}.jsonl"

    def write(self, event: str, *, ok: bool = True, duration_ms: float | None = None,
              tool: str | None = None, args: dict | None = None, **extra) -> None:
        """event is one of: user_task, tool_call, tool_result, final, error, and in the
        preview condition approval_request, approval_granted, approval_denied.
        guard_block: the filter (agent/guard.py) withheld a paragraph of a tool result;
        reason names the rules, text is the paragraph. The tool_result after it holds what
        the model really got.
        A triggered run (python -m agent --trigger) starts with a trigger event; if the
        trigger acts, user_task follows with origin="trigger"."""
        record = {
            "ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "condition": self.condition,
            "event": event,
            "tool": tool,
            "args": args,
            "ok": ok,
            "model": self.model,
            "duration_ms": None if duration_ms is None else round(duration_ms, 1),
            **extra,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
