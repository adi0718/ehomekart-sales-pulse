"""
profile_lock.py - Cross-process mutex locks on Windows/POSIX so parallel runners
(office-pc, office-pc-2) never collide on the same Chrome user_data_dir, Drive PDF
merge output, or shared state files.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import IO, Any

LOCKS_DIR = Path(r"C:\ehomekart-bot-profiles\.locks") if os.name == "nt" else Path("/tmp/ehk-locks")


class ProfileLock:
    """Exclusive cross-process lock backed by msvcrt.locking (Windows) or fcntl.flock (POSIX)."""

    def __init__(self, name: str, timeout_sec: float = 120.0) -> None:
        self.name = name
        self.timeout_sec = timeout_sec
        self.lock_path = LOCKS_DIR / f"{name}.lock"
        self._fh: IO[Any] | None = None

    def acquire(self) -> None:
        LOCKS_DIR.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + self.timeout_sec
        fh = open(self.lock_path, "a+b")
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fh.seek(0)
                fh.truncate()
                fh.write(f"pid={os.getpid()} ts={int(time.time())}\n".encode("utf-8"))
                fh.flush()
                self._fh = fh
                return
            except OSError:
                if time.time() >= deadline:
                    try:
                        fh.close()
                    except Exception:
                        pass
                    raise TimeoutError(f"Timed out after {self.timeout_sec:.0f}s waiting for lock '{self.name}'")
                time.sleep(1.5)

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        finally:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None

    def __enter__(self) -> "ProfileLock":
        self.acquire()
        return self

    def __exit__(self, *_args: Any) -> None:
        self.release()
