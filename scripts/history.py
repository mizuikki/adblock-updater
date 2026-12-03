"""Append-only execution history stored as JSON Lines; standard library only."""

import fcntl
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

FILENAME = "history.jsonl"
MAX_BYTES = 1024 * 1024
KEEP_LINES = 2048
ATTEMPT_EVENTS = ("update_success", "update_failure")


def path(state_dir):
    return Path(state_dir) / FILENAME


def redact_url(url):
    """Drop credentials and query strings so tokens never reach the history."""
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
    except ValueError:
        return "<invalid-url>"
    if not parsed.scheme or not hostname:
        return "<invalid-url>"
    netloc = hostname if parsed.port is None else f"{hostname}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def record(state_dir, event, zone, **fields):
    """Append one event. Never raises: a broken state directory must not stop updates."""
    entry = {"ts": datetime.now(zone).isoformat(timespec="seconds"), "event": event}
    entry.update(fields)
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    try:
        target = path(state_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                handle.write(line + "\n")
                handle.flush()
                _trim(target)
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError as error:
        logging.warning("history write failed: %s", error)


def _trim(target):
    if target.stat().st_size <= MAX_BYTES:
        return
    lines = target.read_text(encoding="utf-8").splitlines()[-KEEP_LINES:]
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(temporary, target)


def events(state_dir):
    """Return valid events in write order; malformed lines are ignored."""
    try:
        text = path(state_dir).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as error:
        logging.warning("history read failed: %s", error)
        return []
    result = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("event"), str):
            result.append(entry)
    return result


def summary(state_dir, rules):
    entries = events(state_dir)
    last_attempt = None
    for entry in entries:
        if entry["event"] in ATTEMPT_EVENTS:
            last_attempt = entry
    last_success = None
    for entry in reversed(entries):
        if entry["event"] == "update_success":
            last_success = entry
            break
    rules = Path(rules)
    try:
        stat = rules.stat()
    except OSError:
        rules_info = {"path": str(rules), "exists": False, "bytes": 0, "mtime": None}
    else:
        rules_info = {
            "path": str(rules),
            "exists": True,
            "bytes": stat.st_size,
            "mtime": stat.st_mtime,
        }
    return {
        "history": {
            "events": len(entries),
            "since": entries[0].get("ts") if entries else None,
        },
        "last_attempt": last_attempt,
        "last_success": last_success,
        "rules": rules_info,
    }
