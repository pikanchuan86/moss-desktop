"""运行遥测:jsonl 落盘。"""

import json
import threading
from contextlib import suppress

import settings

_LOCK = threading.Lock()


def _append(path, item: dict) -> None:
    with suppress(Exception):
        path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")


def append_run_log(item: dict) -> None:
    _append(settings.RUN_LOG_PATH, item)


def append_event_log(item: dict) -> None:
    _append(settings.EVENT_LOG_PATH, item)


def _tail_jsonl(path, limit: int) -> list:
    if not path.is_file():
        return []
    out = []
    with suppress(Exception):
        for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]):
            with suppress(Exception):
                if isinstance(item := json.loads(line), dict):
                    out.append(item)
    return out


def recent_runs(limit: int) -> list:
    return _tail_jsonl(settings.RUN_LOG_PATH, max(1, min(500, limit)))


def recent_events(limit: int) -> list:
    return _tail_jsonl(settings.EVENT_LOG_PATH, max(1, min(10000, limit)))
