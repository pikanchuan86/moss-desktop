"""运行遥测:jsonl 落盘。"""

import json
import threading

from settings import EVENT_LOG_PATH, RUN_LOG_PATH

_LOCK = threading.Lock()


def append_run_log(item: dict) -> None:
    try:
        RUN_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, RUN_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    except Exception:
        pass


def append_event_log(item: dict) -> None:
    try:
        EVENT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, EVENT_LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _tail_jsonl(path, limit: int) -> list:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        out = []
        for line in reversed(lines):
            try:
                item = json.loads(line)
            except Exception:
                continue
            if isinstance(item, dict):
                out.append(item)
        return out
    except Exception:
        return []


def recent_runs(limit: int) -> list:
    return _tail_jsonl(RUN_LOG_PATH, max(1, min(500, limit)))


def recent_events(limit: int) -> list:
    return _tail_jsonl(EVENT_LOG_PATH, max(1, min(10000, limit)))
