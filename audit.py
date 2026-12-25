import json
from datetime import datetime, timezone
from pathlib import Path

from constants import USER_LOG_FILE


def audit_path() -> Path:
    path = Path(USER_LOG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("", encoding="utf-8")
    return path


def log_action(action: str, tool: str, status: str = "started", detail: str = "") -> None:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "tool": tool,
        "status": status,
        "detail": detail,
    }
    path = audit_path()
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_entries(limit: int = 200) -> list[dict]:
    path = audit_path()
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries[-limit:]
