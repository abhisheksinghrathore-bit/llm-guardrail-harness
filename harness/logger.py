import json
import time
from pathlib import Path


class TraceLogger:
    """Writes one JSON line per event: prompts, retrieved chunks, tool calls, guardrail decisions."""

    def __init__(self, path: Path | None):
        self.path = path
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")

    def log(self, run_id: str, event: str, **data):
        if not self.path:
            return
        rec = {"ts": round(time.time(), 3), "run_id": run_id, "event": event, **data}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
