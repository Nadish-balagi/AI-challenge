"""Append-only events plus atomic checkpoints. No automatic replay of uncertain writes."""
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from datetime import datetime, timezone


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


class Session:
    def __init__(self, root, run_id):
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("Session ID must be the 32-character Run ID")
        self.folder = Path(root).resolve() / run_id
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = (self.folder / "session.lock").open("a+b")
        self.lock.seek(0)
        if os.fstat(self.lock.fileno()).st_size == 0:
            self.lock.write(b"0")
            self.lock.flush()
        self.lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise ValueError("This session is already running") from None
        self.mutex = threading.Lock()
        self.path = self.folder / "events.jsonl"
        self.events = []
        if self.path.exists():
            with self.path.open("rb+") as file:
                while True:
                    start = file.tell()
                    line = file.readline()
                    if not line:
                        break
                    if not line.endswith(b"\n"):
                        file.truncate(start)  # Only a torn final append can be discarded.
                        break
                    self.events.append(json.loads(line))

    def event(self, kind, **data):
        with self.mutex:
            row = {"seq": len(self.events) + 1, "time": datetime.now(timezone.utc).isoformat(),
                   "type": kind, **data}
            row = json.loads(json.dumps(row, ensure_ascii=False))
            with self.path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")
                file.flush()
                os.fsync(file.fileno())
            self.events.append(row)
            return row

    def find(self, kind, key):
        return next((e for e in reversed(self.events) if e["type"] == kind and e.get("key") == key), None)

    def checkpoint(self, state):
        directory = self.folder / "checkpoints"
        directory.mkdir(exist_ok=True)
        name = f"{len(self.events) + 1:08d}.json"
        atomic_json(directory / name, state)
        self.event("checkpoint", file=name, sha256=digest(state))

    def restore(self):
        event = next((e for e in reversed(self.events) if e["type"] == "checkpoint"), None)
        if not event:
            return None
        value = json.loads((self.folder / "checkpoints" / event["file"]).read_text(encoding="utf-8"))
        if digest(value) != event["sha256"]:
            raise ValueError("Checkpoint integrity check failed")
        return value

    def close(self):
        self.lock.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
