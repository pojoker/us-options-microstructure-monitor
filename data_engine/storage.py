"""Atomic local files, serialized across the HTTP process and the daily CLI."""
import fcntl
import json
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile


def date_key(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected a YYYY-MM-DD trading date")
    return value


def json_read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        try:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def json_write(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")


class Storage:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.snapshots = self.directory / "snapshots"
        self.history_file = self.directory / "history.jsonl"
        self.overrides_file = self.directory / "overrides.json"
        self.pcr_file = self.directory / "cboe_pcr_cache.json"
        self.squawk_file = self.directory / "squawkflow_gex_cache.json"
        self.finra_file = self.directory / "finra_darkpool_cache.json"

    @contextmanager
    def transaction(self):
        with (self.directory / ".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def history(self):
        # Snapshots are written first. A later upsert reconciles an interrupted JSONL publish.
        try:
            with self.history_file.open(encoding="utf-8") as handle:
                return [json.loads(line) for line in handle if line.strip()]
        except FileNotFoundError:
            return []

    def snapshot(self, day):
        return json_read(self.snapshots / (date_key(day) + ".json"))

    def upsert(self, records, merge):
        with self.transaction():
            current = {row["date"]: row for row in self.history()}
            updated = current.copy()
            for record in records:
                day = date_key(record["date"])
                stored = self.snapshot(day) or current.get(day)
                combined = merge(stored, record)
                if combined != stored or not (self.snapshots / f"{day}.json").exists():
                    json_write(self.snapshots / f"{day}.json", combined)
                if combined.get("session_closed", combined.get("finalized")):
                    updated[day] = combined
            rows = [updated[day] for day in sorted(updated)]
            if updated != current:
                atomic_write(self.history_file, "".join(
                    json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
                    for row in rows
                ))
            return rows

    def overrides(self):
        return json_read(self.overrides_file)

    def change_override(self, day, changes):
        date_key(day)
        with self.transaction():
            overrides = self.overrides()
            if changes is None:
                overrides.pop(day, None)
            else:
                values = overrides.get(day, {}) | changes
                overrides[day] = {key: value for key, value in values.items() if value is not None}
                if not overrides[day]:
                    del overrides[day]
            json_write(self.overrides_file, overrides)

    def pcr_cache(self):
        return json_read(self.pcr_file)

    def update_pcr_cache(self, entries):
        if not entries:
            return
        with self.transaction():
            cache = self.pcr_cache()
            for day, entry in entries.items():
                if entry.get("values") or not cache.get(day, {}).get("values"):
                    cache[day] = entry
            json_write(self.pcr_file, cache)

    def squawk_cache(self):
        return json_read(self.squawk_file)

    def update_squawk_cache(self, entries):
        if not entries:
            return
        with self.transaction():
            cache = self.squawk_cache()
            for day, entry in entries.items():
                if entry.get("values") or not cache.get(day, {}).get("values"):
                    cache[day] = entry
            json_write(self.squawk_file, cache)

    def finra_cache(self):
        return json_read(self.finra_file)

    def update_finra_cache(self, entries):
        if not entries:
            return
        with self.transaction():
            cache = self.finra_cache()
            for day, entry in entries.items():
                if entry.get("tickers") or not cache.get(day, {}).get("tickers"):
                    cache[day] = entry
            json_write(self.finra_file, cache)
