"""
traffic_controller.py - Lightweight local file-lock traffic controller for the
5-lane office-pc worker architecture.

Provides:
  1. Per-portal session locks (amazon.lock, flipkart.lock, firstcry.lock, oms.lock)
     so no two workers ever collide on the same portal/Chrome profile.
  2. Global browser concurrency gate (browser_slot_1.lock .. browser_slot_N.lock,
     default MAX_CONCURRENT_BROWSERS=2) to protect 8 GB RAM hosts.
  3. Print-lane bypass: TSPL / label printing jobs NEVER acquire browser or portal locks.
  4. Hard per-job browser timeout helper and guaranteed finally cleanup.

Locks live in `C:\\ehomekart-runner\\locks\\` on Windows (overridable via `EHK_LOCKS_DIR`).
"""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any, IO

DEFAULT_LOCKS_DIR = (
    Path(r"C:\ehomekart-runner\locks") if os.name == "nt" else Path("/tmp/ehk-runner-locks")
)
PORTAL_LOCK_NAMES = (
    "flex",
    "df",
    "amazon_sc_ads",
    "flipkart",
    "firstcry",
    "oms_1",
    "oms_2",
    "oms_3",
    "oms",
)
DEFAULT_MAX_CONCURRENT_BROWSERS = 3
DEFAULT_BROWSER_TIMEOUT_SEC = 180.0


def get_locks_dir() -> Path:
    override = os.getenv("EHK_LOCKS_DIR", "").strip()
    if override:
        return Path(override)
    return DEFAULT_LOCKS_DIR


def get_max_concurrent_browsers() -> int:
    raw = os.getenv("MAX_CONCURRENT_BROWSERS", "").strip()
    if not raw:
        return DEFAULT_MAX_CONCURRENT_BROWSERS
    try:
        return max(1, int(raw))
    except ValueError:
        return DEFAULT_MAX_CONCURRENT_BROWSERS


def get_browser_timeout_sec() -> float:
    raw = os.getenv("EHK_BROWSER_TIMEOUT_SEC", "").strip()
    if not raw:
        return DEFAULT_BROWSER_TIMEOUT_SEC
    try:
        return max(10.0, float(raw))
    except ValueError:
        return DEFAULT_BROWSER_TIMEOUT_SEC


def _channel_to_portal(channel: str) -> str | None:
    ch = str(channel or "").strip().lower()
    if ch in ("flex", "amazon_flex", "sellerflex"):
        return "flex"
    if ch in ("df", "amazon_df"):
        return "df"
    if ch in ("amazon", "amazon_sc", "amazon_ads"):
        return "amazon_sc_ads"
    if ch in ("flipkart", "fk"):
        return "flipkart"
    if ch in ("firstcry", "fc"):
        return "firstcry"
    if ch in ("oms", "omsguru", "oms_1"):
        if ch == "oms":
            if is_oms_user3_configured():
                return "oms_3"
            if is_oms_user2_configured():
                return "oms_2"
        return "oms_1"
    if ch == "oms_2":
        return "oms_2"
    if ch == "oms_3":
        return "oms_3"
    return None


def is_oms_user2_configured() -> bool:
    """Return True when both OMS_USER2_EMAIL and OMS_USER2_PASSWORD are set."""
    return bool(os.getenv("OMS_USER2_EMAIL", "").strip() and os.getenv("OMS_USER2_PASSWORD", "").strip())


def is_oms_user3_configured() -> bool:
    """Return True when both OMS_USER3_EMAIL and OMS_USER3_PASSWORD are set."""
    return bool(os.getenv("OMS_USER3_EMAIL", "").strip() and os.getenv("OMS_USER3_PASSWORD", "").strip())


def get_oms_user2_channels() -> set[str]:
    """Return set of normalized channels assigned to OMS User 2 (default: {'fc'})."""
    raw = os.getenv("OMS_USER2_CHANNELS", "fc").strip()
    out: set[str] = set()
    for part in raw.split(","):
        p = part.strip().lower()
        if not p:
            continue
        if p == "firstcry":
            p = "fc"
        elif p == "fk":
            p = "flipkart"
        out.add(p)
    return out


OMS_USER2_SESSION_OBJECT = "oms_user2_session.json"


def resolve_oms_lock_for_channel(channel: str) -> str:
    """Route a channel to oms_2 when OMS User 2 is configured and assigned, else oms_1."""
    if not is_oms_user2_configured():
        return "oms_1"
    ch = str(channel or "").strip().lower()
    if ch == "firstcry":
        ch = "fc"
    elif ch == "fk":
        ch = "flipkart"
    return "oms_2" if ch in get_oms_user2_channels() else "oms_1"


def resolve_oms_session_object_for_channel(channel: str, default_object: str = "oms_session_slim.json") -> str:
    """Return the Supabase Storage session object name for a channel (User 2 vs User 1)."""
    if resolve_oms_lock_for_channel(channel) == "oms_2":
        return os.getenv("OMS_USER2_SESSION_OBJECT", OMS_USER2_SESSION_OBJECT).strip() or OMS_USER2_SESSION_OBJECT
    return default_object


def job_needs_browser(job: dict[str, Any]) -> bool:
    """Return False for zero-browser fast paths (print queue, worker reload, health check, clear locks, pause/resume)."""
    jtype = str(job.get("type") or "").strip().lower()
    channel = str(job.get("channel") or "").strip().lower()
    if jtype == "scan" and channel in (
        "print_queue",
        "worker_reload",
        "health_check",
        "clear_locks",
        "pause_auto",
        "resume_auto",
    ):
        return False
    return True


def resolve_portals_for_job(job: dict[str, Any]) -> tuple[str, ...]:
    """Return canonical sorted tuple of portal lock names required by `job`."""
    if not job_needs_browser(job):
        return ()

    jtype = str(job.get("type") or "").strip().lower()
    channel = str(job.get("channel") or "").strip().lower()
    params = job.get("params") if isinstance(job.get("params"), dict) else {}
    portals: set[str] = set()

    if jtype == "scan" and channel in ("portal_audit", "portal_canary"):
        # Sniper 1-portal audit acquires ONLY that single channel's lock upfront.
        chs = params.get("channels")
        if isinstance(chs, list) and len(chs) == 1:
            p = _channel_to_portal(str(chs[0]))
            return (p,) if p else ()
        # Multi-channel audits hold only a global browser slot upfront and lock each
        # portal one at a time inside portal_oms_audit so sync lanes aren't starved.
        return ()
    elif jtype == "scan" and channel == "platform_fallback":
        p = _channel_to_portal(str(params.get("channel") or "flex"))
        if p:
            portals.add(p)
        portals.add(resolve_oms_lock_for_channel(str(params.get("channel") or "flex")))
    elif jtype == "scan" and channel == "asin_health_scan":
        portals.add("amazon_sc_ads")
    elif jtype == "scan":
        portals.add("oms_1")
    elif jtype == "pick":
        p = _channel_to_portal(channel or "sellerflex")
        portals.add(p or "flex")
    elif jtype == "process":
        p = _channel_to_portal(channel or "flex")
        if p:
            portals.add(p)
        portals.add(resolve_oms_lock_for_channel(channel or "flex"))
    elif jtype == "sync":
        p = _channel_to_portal(channel or "oms")
        portals.add(p or "oms_1")
    elif jtype == "ads":
        portals.add("amazon_sc_ads")
    else:
        p = _channel_to_portal(channel)
        if p:
            portals.add(p)

    return tuple(sorted(portals))


class FileLock:
    """Cross-process exclusive lock backed by msvcrt.locking (Windows) or fcntl.flock (POSIX)."""

    def __init__(self, path: Path, owner: str = "") -> None:
        self.path = path
        self.owner = owner
        self._fh: IO[Any] | None = None

    def try_acquire(self) -> bool:
        if self._fh is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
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
            meta = f"pid={os.getpid()} owner={self.owner} ts={int(time.time())}\n"
            fh.write(meta.encode("utf-8"))
            fh.flush()
            self._fh = fh
            return True
        except OSError:
            try:
                fh.close()
            except Exception:
                pass
            return False

    def acquire(self, timeout_sec: float = 180.0, poll_sec: float = 0.25) -> None:
        deadline = time.monotonic() + max(0.0, timeout_sec)
        while True:
            if self.try_acquire():
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out after {timeout_sec:.1f}s waiting for lock {self.path.name}")
            time.sleep(max(0.05, poll_sec))

    def release(self) -> None:
        fh = self._fh
        if fh is None:
            return
        self._fh = None
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        finally:
            try:
                fh.close()
            except Exception:
                pass

    @staticmethod
    def is_busy(path: Path) -> bool:
        if not path.exists():
            return False
        probe = FileLock(path, owner="probe")
        if probe.try_acquire():
            probe.release()
            return False
        return True


class BrowserSlotGate:
    """Global browser slot gate capping concurrent Chromium instances across the PC.

    When `max_slots >= 2`, Slot 1 is reserved exclusively for the `orders` lane
    (`pick`/`process`) and Slots 2..N serve background lanes (`sync`/`audit`/`ads`),
    so background jobs can never starve live order processing.
    """

    def __init__(self, max_slots: int | None = None, locks_dir: Path | None = None) -> None:
        self.max_slots = max(1, int(max_slots if max_slots is not None else get_max_concurrent_browsers()))
        self.locks_dir = locks_dir or get_locks_dir()

    def slot_path(self, slot_index: int) -> Path:
        return self.locks_dir / f"browser_slot_{slot_index}.lock"

    def candidate_slots(self, lane: str = "") -> tuple[int, ...]:
        """Return allowed slot indices for `lane`."""
        norm_lane = str(lane or "").strip().lower()
        if self.max_slots < 2:
            return (1,)
        if norm_lane in ("orders", "flex_pick"):
            # Priority lanes (orders + flex_pick) get Slot 1 first (reserved), and may spill onto higher slots if free.
            return tuple(range(1, self.max_slots + 1))
        if norm_lane:
            # Background lanes (sync/audit/ads/background) are restricted to Slots 2..N.
            return tuple(range(2, self.max_slots + 1))
        return tuple(range(1, self.max_slots + 1))

    def try_acquire(self, owner: str = "", *, lane: str = "") -> tuple[int, FileLock] | None:
        for idx in self.candidate_slots(lane):
            lk = FileLock(self.slot_path(idx), owner=owner)
            if lk.try_acquire():
                return idx, lk
        return None

    def acquire(
        self,
        timeout_sec: float = 180.0,
        owner: str = "",
        poll_sec: float = 0.25,
        *,
        lane: str = "",
    ) -> tuple[int, FileLock]:
        deadline = time.monotonic() + max(0.0, timeout_sec)
        while True:
            got = self.try_acquire(owner=owner, lane=lane)
            if got is not None:
                return got
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"Timed out after {timeout_sec:.1f}s waiting for a browser slot "
                    f"(MAX_CONCURRENT_BROWSERS={self.max_slots}, lane={lane or 'any'})"
                )
            time.sleep(max(0.05, poll_sec))


class TrafficLease:
    """Holds per-portal session locks + one global browser slot for a single job."""

    def __init__(
        self,
        *,
        portals: tuple[str, ...] = (),
        portal_locks: list[FileLock] | None = None,
        browser_slot: int | None = None,
        browser_lock: FileLock | None = None,
        bypassed: bool = False,
        timeout_sec: float = DEFAULT_BROWSER_TIMEOUT_SEC,
    ) -> None:
        self.portals = portals
        self._portal_locks = portal_locks or []
        self.browser_slot = browser_slot
        self._browser_lock = browser_lock
        self.bypassed = bypassed
        self.timeout_sec = timeout_sec
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self._browser_lock is not None:
            self._browser_lock.release()
            self._browser_lock = None
        for lk in reversed(self._portal_locks):
            lk.release()
        self._portal_locks.clear()

    def __enter__(self) -> "TrafficLease":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.release()


class _PortalStepLock:
    """Context manager acquiring a single per-portal lock for one audit step."""

    def __init__(
        self,
        portal: str,
        *,
        owner: str = "",
        timeout_sec: float = 120.0,
        locks_dir: Path | None = None,
    ) -> None:
        self.portal = portal
        self.owner = owner
        self.timeout_sec = timeout_sec
        self.locks_dir = locks_dir or get_locks_dir()
        self._lock: FileLock | None = None

    def __enter__(self) -> FileLock | None:
        norm = _channel_to_portal(self.portal) or self.portal.strip().lower()
        if not norm:
            return None
        lk = FileLock(self.locks_dir / f"{norm}.lock", owner=self.owner)
        lk.acquire(timeout_sec=self.timeout_sec)
        self._lock = lk
        return lk

    def __exit__(self, *_args: Any) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None


def acquire_portal_lock(
    portal: str,
    *,
    owner: str = "",
    timeout_sec: float = 120.0,
    locks_dir: Path | None = None,
) -> _PortalStepLock:
    """Acquire a single portal lock around one portal step (e.g. one channel in portal_audit)."""
    return _PortalStepLock(portal, owner=owner, timeout_sec=timeout_sec, locks_dir=locks_dir)


def try_acquire_job_locks(
    job: dict[str, Any],
    *,
    lane: str = "",
    owner: str = "",
    max_browsers: int | None = None,
    locks_dir: Path | None = None,
    browser_timeout_sec: float | None = None,
) -> TrafficLease | None:
    """
    Non-blocking lock attempt for `job`.
    Returns a `TrafficLease` if all required portal locks + a browser slot are free,
    or `None` immediately (leaving any partial locks released) if anything is busy.
    Print lane / zero-browser jobs always return a bypass lease immediately.
    """
    norm_lane = str(lane or "").strip().lower()
    if norm_lane == "print" or not job_needs_browser(job):
        return TrafficLease(bypassed=True, timeout_sec=0.0)

    ldir = locks_dir or get_locks_dir()
    portals = resolve_portals_for_job(job)
    b_timeout = float(browser_timeout_sec if browser_timeout_sec is not None else get_browser_timeout_sec())
    acquired_portals: list[FileLock] = []
    browser_lock: FileLock | None = None
    browser_slot: int | None = None

    try:
        for portal in portals:
            lk = FileLock(ldir / f"{portal}.lock", owner=owner)
            if not lk.try_acquire():
                return None
            acquired_portals.append(lk)

        gate = BrowserSlotGate(max_slots=max_browsers, locks_dir=ldir)
        got = gate.try_acquire(owner=owner, lane=norm_lane)
        if got is None:
            return None
        browser_slot, browser_lock = got

        lease = TrafficLease(
            portals=portals,
            portal_locks=acquired_portals,
            browser_slot=browser_slot,
            browser_lock=browser_lock,
            bypassed=False,
            timeout_sec=b_timeout,
        )
        acquired_portals = []
        browser_lock = None
        return lease
    finally:
        if browser_lock is not None:
            browser_lock.release()
        for lk in reversed(acquired_portals):
            lk.release()


def acquire_job_locks(
    job: dict[str, Any],
    *,
    lane: str = "",
    owner: str = "",
    wait_timeout_sec: float = 180.0,
    max_browsers: int | None = None,
    locks_dir: Path | None = None,
    browser_timeout_sec: float | None = None,
) -> TrafficLease:
    """
    Acquire per-portal session locks and a global browser slot for `job`.
    If `lane == 'print'` or the job does not need a browser, returns a no-op bypass lease.
    """
    norm_lane = str(lane or "").strip().lower()
    if norm_lane == "print" or not job_needs_browser(job):
        return TrafficLease(bypassed=True, timeout_sec=0.0)

    ldir = locks_dir or get_locks_dir()
    portals = resolve_portals_for_job(job)
    b_timeout = float(browser_timeout_sec if browser_timeout_sec is not None else get_browser_timeout_sec())
    deadline = time.monotonic() + max(0.0, wait_timeout_sec)
    acquired_portals: list[FileLock] = []
    browser_lock: FileLock | None = None
    browser_slot: int | None = None

    try:
        for portal in portals:
            rem = max(0.0, deadline - time.monotonic())
            lk = FileLock(ldir / f"{portal}.lock", owner=owner)
            lk.acquire(timeout_sec=rem)
            acquired_portals.append(lk)

        rem = max(0.0, deadline - time.monotonic())
        gate = BrowserSlotGate(max_slots=max_browsers, locks_dir=ldir)
        browser_slot, browser_lock = gate.acquire(timeout_sec=rem, owner=owner, lane=norm_lane)

        return TrafficLease(
            portals=portals,
            portal_locks=acquired_portals,
            browser_slot=browser_slot,
            browser_lock=browser_lock,
            bypassed=False,
            timeout_sec=b_timeout,
        )
    except Exception:
        if browser_lock is not None:
            browser_lock.release()
        for lk in reversed(acquired_portals):
            lk.release()
        raise


def probe_busy_portal_locks(locks_dir: Path | None = None) -> list[str]:
    ldir = locks_dir or get_locks_dir()
    return [p for p in PORTAL_LOCK_NAMES if FileLock.is_busy(ldir / f"{p}.lock")]


def probe_active_browser_slots(max_slots: int | None = None, locks_dir: Path | None = None) -> list[int]:
    gate = BrowserSlotGate(max_slots=max_slots, locks_dir=locks_dir)
    return [i for i in range(1, gate.max_slots + 1) if FileLock.is_busy(gate.slot_path(i))]
