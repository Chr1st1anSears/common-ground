"""Persistent daily request quota.

The counter lives on disk (not in memory) so restarting the server does NOT
reset the limit. Access is serialized with a thread lock plus an OS file lock,
so two simultaneous requests can't both squeeze past the limit. Any storage
problem fails closed: the request is denied rather than allowed.
"""

import contextlib
import datetime
import fcntl
import json
import os
import tempfile
import threading

DAILY_LIMIT = 3
BUCKETS = frozenset({"live", "mock"})  # Mock testing never uses live quota.
_MAX_FILE_BYTES = 4096


class QuotaStorageError(RuntimeError):
    """The usage file is unreadable or corrupt. Callers must deny the request."""


def _local_today():
    return datetime.date.today().isoformat()


class DailyQuota:
    """Allows at most `limit` requests per bucket per local calendar day."""

    def __init__(self, path, limit=DAILY_LIMIT, today=_local_today):
        self._path = os.fspath(path)
        self._dir = os.path.dirname(self._path) or "."
        self._lock_path = self._path + ".lock"
        self._limit = limit
        self._today = today
        self._thread_lock = threading.Lock()
        os.makedirs(self._dir, mode=0o700, exist_ok=True)

    @property
    def limit(self):
        return self._limit

    @contextlib.contextmanager
    def _locked(self):
        with self._thread_lock:
            fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _read(self):
        try:
            with open(self._path, encoding="utf-8") as f:
                raw = f.read(_MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return {}
        except OSError as e:
            raise QuotaStorageError("Could not read usage file.") from e
        if len(raw) > _MAX_FILE_BYTES:
            raise QuotaStorageError("Usage file is unexpectedly large.")
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise QuotaStorageError("Usage file is corrupt.") from e
        if not isinstance(data, dict):
            raise QuotaStorageError("Usage file has an unexpected format.")
        for bucket, entry in data.items():
            if (
                bucket not in BUCKETS
                or not isinstance(entry, dict)
                or not isinstance(entry.get("date"), str)
                or type(entry.get("count")) is not int
                or entry["count"] < 0
            ):
                raise QuotaStorageError("Usage file has an unexpected format.")
        return data

    def _write(self, data):
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=".usage-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)  # Atomic: never a half-written file.
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def _used_today(self, data, bucket):
        entry = data.get(bucket)
        if entry and entry["date"] == self._today():
            return entry["count"]
        return 0

    def remaining(self, bucket):
        if bucket not in BUCKETS:
            raise ValueError("Unknown quota bucket.")
        with self._locked():
            used = self._used_today(self._read(), bucket)
        return max(0, self._limit - used)

    def try_consume(self, bucket):
        """Atomically reserves one request. Returns (allowed, remaining)."""
        if bucket not in BUCKETS:
            raise ValueError("Unknown quota bucket.")
        with self._locked():
            data = self._read()
            used = self._used_today(data, bucket)
            if used >= self._limit:
                return False, 0
            used += 1
            data[bucket] = {"date": self._today(), "count": used}
            try:
                self._write(data)
            except OSError as e:
                raise QuotaStorageError("Could not write usage file.") from e
            return True, self._limit - used
