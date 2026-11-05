"""Dependency-free primitives shared by the stable launcher and release tools."""
from __future__ import annotations
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time


def atomic_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def atomic_json(path: Path, value: dict) -> None:
    atomic_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2)+'\n').encode())


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding='utf-8-sig'))


class Lock:
    """OS-released byte lock: no PID reuse/stale lockfile problem."""
    def __init__(self, path: Path):
        self.path = path
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        self.file.seek(0, 2)
        if self.file.tell() == 0:
            self.file.write(b'0'); self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close(); self.file = None
            raise RuntimeError('LOCK_BUSY') from None
        return self

    def __exit__(self, *args):
        if self.file:
            if os.name == 'nt':
                import msvcrt
                self.file.seek(0); msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            self.file.close(); self.file = None


def within(parent: Path, child: Path) -> Path:
    parent, child = parent.resolve(), child.resolve()
    if child == parent or parent not in child.parents:
        raise ValueError('PATH_OUTSIDE_ROOT')
    return child


def backup_sqlite(source: Path, target: Path) -> None:
    """Consistent online snapshot; explicit close is required on Windows."""
    source = source.resolve()
    if not source.is_file():
        raise FileNotFoundError('DB_MISSING')
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, suffix='.sqlite3')
    os.close(fd)
    try:
        with contextlib.closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=10)) as src:
            with contextlib.closing(sqlite3.connect(name)) as dst:
                deadline = time.monotonic() + 90
                def progress(*_):
                    if time.monotonic() > deadline:
                        raise TimeoutError('DB_BACKUP_TIMEOUT')
                src.backup(dst, pages=256, progress=progress, sleep=0.05)
                if dst.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise RuntimeError('DB_INTEGRITY_FAILED')
                dst.commit()
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def restore_sqlite(source: Path, target: Path) -> None:
    """Caller must hold maintenance AND bot instance lock (all writers stopped)."""
    temp = target.with_name(target.name + '.restore')
    backup_sqlite(source, temp)
    for suffix in ('-wal', '-shm'):
        Path(str(target)+suffix).unlink(missing_ok=True)
    os.replace(temp, target)
