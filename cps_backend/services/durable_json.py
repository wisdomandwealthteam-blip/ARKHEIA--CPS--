"""Single-host durable JSON persistence. Never use this across separate disks.

All read/modify/write operations must hold locked_file. Replacement is flushed
and fsynced, followed by parent-directory fsync before success is acknowledged.
"""
from __future__ import annotations

import fcntl
import errno
import json
import os
import tempfile
import time
from contextlib import contextmanager
from threading import Lock


@contextmanager
def locked_file(path: str, thread_lock: Lock):
    if not thread_lock.acquire(timeout=5):
        raise OSError(errno.EBUSY, "Store is busy")
    try:
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise OSError(errno.EBUSY, "Store is busy") from None
                    time.sleep(0.01)
            yield
        finally:
            os.close(fd)
    finally:
        thread_lock.release()


def atomic_write(path: str, data: dict) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".payment-store-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def invalid_constant(_value):
    raise ValueError("Invalid JSON constant")
