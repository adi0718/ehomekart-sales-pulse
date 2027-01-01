"""
ops_worker.py - Always-on local Windows worker draining Supabase `public.ops_jobs`.

Features:
  - Polls `claim_next_ops_job(p_host, p_busy_profiles)` every ~4 seconds.
  - Probes local `ProfileLock` files on disk without blocking so fallback GitHub
    Actions jobs never collide with Postgres-queued jobs on the same Chrome profile.
  - Runs `reap_stale_ops_jobs()` every ~60s and prunes finished `ops_runs` > 30 days daily.
  - Streams subprocess stdout into a sanitized ring buffer and updates `ops_workers`
    + `ops_runs` + `ops_jobs` cleanly on completion or timeout.

Usage:
  python scraper/ops_worker.py
  python scraper/ops_worker.py --once          # Run one poll cycle (smoke test)
  python scraper/ops_worker.py --host office-pc
"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import load_office_env
from ops_journal import _get_client, _sanitize_text, prune_old_ops_runs, record_attention, resolve_attention
from profile_lock import LOCKS_DIR
from traffic_controller import (
    TrafficLease,
    acquire_job_locks,
    get_browser_timeout_sec,
    get_max_concurrent_browsers,
    probe_active_browser_slots,
    probe_busy_portal_locks,
    try_acquire_job_locks,
)

IST = timezone(timedelta(hours=5, minutes=30))
KNOWN_PROFILES = ("omsguru", "sellerflex", "amazon_ads_sc", "flipkart")
LANE_NAMES = (
    "print",
    "flex_pick",
    "orders",
    "orders_oms2",
    "audit",
    "sync_amazon",
    "sync_flipkart",
    "sync_firstcry",
    "sync_oms",
    "background",
)
SYNC_LANE_NAMES = ("sync_amazon", "sync_flipkart", "sync_firstcry", "sync_oms")
PLANNER_OWNER_LANE = "sync_oms"
LANE_POLL_SEC: dict[str, float] = {
    "print": 1.5,
    "flex_pick": 2.0,
    "orders": 2.0,
    "orders_oms2": 2.0,
    "audit": 5.0,
    "sync_amazon": 5.0,
    "sync_flipkart": 5.0,
    "sync_firstcry": 5.0,
    "sync_oms": 5.0,
    "background": 15.0,
}
LANE_IDLE_MAX_POLL_SEC: dict[str, float] = {
    "print": 6.0,
    "flex_pick": 15.0,
    "orders": 15.0,
    "orders_oms2": 15.0,
    "audit": 30.0,
    "sync_amazon": 30.0,
    "sync_flipkart": 30.0,
    "sync_firstcry": 30.0,
    "sync_oms": 30.0,
    "background": 30.0,
}
_HEARTBEAT_KEEPALIVE_SEC = 75.0  # Stay safely below UI 120s online TTL (max 105s even at 30s idle poll)
_LAST_HEARTBEAT_STATE: dict[str, tuple[Any, float]] = {}


def classify_job_lane(job: dict[str, Any]) -> str:
    """Route any ops_jobs row deterministically to one of the functional worker lanes."""
    jtype = str(job.get("type") or "").strip().lower()
    channel = str(job.get("channel") or "").strip().lower()

    if jtype == "scan" and channel == "print_queue":
        return "print"
    if jtype in ("pick", "process"):
        if channel in ("df", "amazon_df", "flipkart", "fk", "firstcry", "fc"):
            return "orders_oms2"
        return "orders"
    if jtype == "scan" and channel in ("portal_audit", "portal_canary", "platform_fallback"):
        return "audit"
    if jtype == "scan" and channel == "asin_health_scan":
        return "background"
    if jtype == "sync":
        if channel in ("amazon", "amazon_sc", "amazon_flex", "flex", "sellerflex", "amazon_df", "df"):
            return "sync_amazon"
        if channel in ("flipkart", "fk"):
            return "sync_flipkart"
        if channel in ("firstcry", "fc"):
            return "sync_firstcry"
        return "sync_oms"
    if jtype == "scan" and channel in ("worker_reload", "health_check", "clear_locks", "pause_auto", "resume_auto", "", "oms", "omsguru"):
        return "sync_oms"
    if jtype == "ads":
        return "background"
    return "background"


def lane_owns_planner(lane: str) -> bool:
    """Only `sync_oms` runs the periodic schedule planner so jobs are never duplicated."""
    return str(lane or "").strip().lower() == PLANNER_OWNER_LANE
NATIVE_JOURNAL_SCRIPTS = {"oms_process_orders.py", "sellerflex_pick_bot.py", "ads_budget_bot.py"}
PLANNER_INTERVAL_SEC = 60.0
HEARTBEAT_INTERVAL_SEC = 30.0
SLA_FEED_INTERVAL_SEC = 180.0
_SEEN_SLOT_KEYS: set[str] = set()
_SEEN_SLOT_DAY: str = ""
_SLOT_CACHE_LOCK = threading.Lock()
DAYTIME_SYNC_CADENCE_SEC = {
    "oms": 10 * 60,
    "flipkart": 45 * 60,
    "amazon_sc": 10 * 60,
}
EVENING_SYNC_CADENCE_SEC = {
    "oms": 10 * 60,
    "flipkart": 45 * 60,
    "amazon_sc": 5 * 60,
}
NIGHTTIME_SYNC_CADENCE_SEC = {
    "oms": 30 * 60,
    "flipkart": 120 * 60,
    "amazon_sc": 30 * 60,
}
_LAST_FULL_AMZ_SC_TS = 0.0
_LAST_FULL_OMS_SYNC_TS = 0.0
_LAST_EXCEL_SYNC_RETRY_TS = 0.0


def _resolve_target_date_ist(explicit_date: str = "", now_ist_dt: datetime | None = None) -> str:
    """Resolve target print/processing date in IST; rolls to tomorrow at/after 16:00 IST unless overridden."""
    s = str(explicit_date or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    dt = now_ist_dt or datetime.now(IST)
    if dt.hour >= 16:
        return (dt + timedelta(days=1)).strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%d")


def _current_sync_cadences(ist_now: datetime) -> dict[str, int]:
    """Return Day (08:00-15:59 IST), Evening (16:00-23:59 IST), or Night (00:00-07:59 IST) sync cadences."""
    if 8 <= ist_now.hour < 16:
        return DAYTIME_SYNC_CADENCE_SEC
    if 16 <= ist_now.hour <= 23:
        return EVENING_SYNC_CADENCE_SEC
    return NIGHTTIME_SYNC_CADENCE_SEC

_STOP_REQUESTED = False
_RELOAD_REQUESTED = False
_RELOAD_REASON = ""
_LOG_LOCK = threading.Lock()
_CLAIM_LOCK = threading.Lock()
_PROC_LOCK = threading.Lock()
_ACTIVE_LANE_JOBS: dict[str, int | None] = {"lane-a": None, "lane-b": None}
_ACTIVE_PROCS: set[subprocess.Popen[str]] = set()
_PRINTER_LOCKS: dict[str, threading.Lock] = {}
_PRINTER_LOCKS_GUARD = threading.Lock()


def _get_printer_lock(printer_key: str) -> threading.Lock:
    key = (printer_key or "default").strip().lower() or "default"
    with _PRINTER_LOCKS_GUARD:
        lk = _PRINTER_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PRINTER_LOCKS[key] = lk
        return lk
LANE_A_PROFILES = ("omsguru", "sellerflex")
LANE_B_PROFILES = ("amazon_ads_sc", "flipkart")
WATCHED_RELOAD_FILES = (
    "ops_worker.py",
    "ops_journal.py",
    "traffic_controller.py",
    "sla_monitor.py",
    "portal_oms_audit.py",
    "amazon_session_store.py",
    "print_queue.py",
    "mrp_labels.py",
    "platform_fallback.py",
)


def _code_fingerprint() -> dict[str, int]:
    """Return {filename: mtime_ns} snapshot for core worker modules."""
    fp: dict[str, int] = {}
    for name in WATCHED_RELOAD_FILES:
        p = SCRAPER_DIR / name
        try:
            if p.is_file():
                fp[name] = p.stat().st_mtime_ns
        except OSError:
            pass
    return fp


def _check_code_updated(baseline_fp: dict[str, int]) -> tuple[bool, list[str]]:
    """Return (changed, changed_files) when watched files have newer mtimes and pass py_compile."""
    cur_fp = _code_fingerprint()
    changed = [n for n, mt in cur_fp.items() if baseline_fp.get(n) != mt]
    if not changed:
        return False, []
    import py_compile

    for name in changed:
        try:
            py_compile.compile(str(SCRAPER_DIR / name), doraise=True)
        except Exception as exc:
            with _LOG_LOCK:
                print(f"[ops_worker] Deferring auto-reload: {name} failed compile ({exc})", flush=True)
            return False, []
    return True, changed


_SUBPROC_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _terminate_proc_tree(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                creationflags=_SUBPROC_NO_WINDOW,
            )
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        pass


def _handle_sig(_signum: int, _frame: Any) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True


signal.signal(signal.SIGINT, _handle_sig)
if hasattr(signal, "SIGTERM"):
    signal.signal(signal.SIGTERM, _handle_sig)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_host(cli_host: str = "") -> str:
    return (
        cli_host.strip()
        or os.getenv("OPS_WORKER_HOST", "").strip()
        or os.getenv("RUNNER_NAME", "").strip()
        or os.getenv("COMPUTERNAME", "").strip()
        or socket.gethostname()
        or "office-pc"
    )


def _is_lock_busy(lock_path: Path) -> bool:
    """Non-blocking probe whether another OS process currently holds `lock_path`."""
    if not lock_path.exists():
        return False
    fh = None
    try:
        fh = open(lock_path, "a+b")
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            return False
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            return False
    except OSError:
        return True
    except Exception:
        return False
    finally:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass


def _blocked_profiles_from_env() -> list[str]:
    raw = os.getenv("BLOCKED_PROFILES", "").strip()
    if not raw:
        return []
    out: list[str] = []
    for part in raw.split(","):
        p = part.strip().lower()
        if p and p not in out:
            out.append(p)
    return out


def probe_busy_profiles() -> list[str]:
    """Return profile names whose local ProfileLock is held OR blocked via BLOCKED_PROFILES."""
    busy: list[str] = []
    for prof in KNOWN_PROFILES:
        if _is_lock_busy(LOCKS_DIR / f"profile_{prof}.lock") or _is_lock_busy(LOCKS_DIR / f"{prof}.lock"):
            busy.append(prof)
    for blocked in _blocked_profiles_from_env():
        if blocked not in busy:
            busy.append(blocked)
    return busy


_RAM_CACHE: dict[str, float] = {"ts": 0.0, "mb": 0.0}
_AUTO_PAUSED_OBJECT = "ops_auto_paused.json"
_ORDERS_ONLY_OBJECT = "orders_only_mode.json"
_ORDERS_ONLY_CACHE: dict[str, Any] = {"ts": 0.0, "val": False}
_ACTIVE_ORDER_CACHE: dict[str, Any] = {"ts": 0.0, "val": False}
_NET_OK_CACHE: dict[str, Any] = {"ts": 0.0, "val": True, "reason": ""}
_YIELD_LOG_LAST: dict[str, float] = {}
_GHOST_RESYNC_LAST_TS: dict[str, float] = {}
_OUTAGE_PROBE_HOSTS: tuple[str, ...] = ("client.omsguru.com", "omsguru.s3.ap-southeast-1.amazonaws.com")
_ADMIN_FAST_PATH_CHANNELS = frozenset({
    "print_queue",
    "clear_locks",
    "health_check",
    "pause_auto",
    "resume_auto",
    "worker_reload",
})


def _get_ram_free_mb_cached() -> float:
    now_t = time.time()
    if now_t - _RAM_CACHE["ts"] < 30.0 and _RAM_CACHE["mb"] > 0:
        return _RAM_CACHE["mb"]
    if os.name == "nt":
        try:
            import ctypes

            class _MEMSTAT(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            ms = _MEMSTAT()
            ms.dwLength = ctypes.sizeof(_MEMSTAT)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                _RAM_CACHE["mb"] = round(ms.ullAvailPhys / (1024 * 1024), 1)
                _RAM_CACHE["ts"] = now_t
        except Exception:
            pass
    return _RAM_CACHE["mb"]


def is_auto_paused(client: Any) -> bool:
    """Return True if scheduled orders & sync waves are paused via ops_auto_paused.json."""
    if client is None:
        return False
    try:
        import json
        raw = client.storage.from_("bot-sessions").download(_AUTO_PAUSED_OBJECT)
        data = json.loads(raw.decode("utf-8"))
        return bool(data.get("paused", False))
    except Exception:
        return False


def is_orders_only_mode(client: Any, *, ttl_sec: float = 10.0) -> bool:
    """Return True when Orders Only mode is ON (pauses background syncs, audits, and ads)."""
    if client is None:
        return False
    now_t = time.time()
    if now_t - float(_ORDERS_ONLY_CACHE["ts"]) < ttl_sec:
        return bool(_ORDERS_ONLY_CACHE["val"])
    val = False
    try:
        import json
        raw = client.storage.from_("bot-sessions").download(_ORDERS_ONLY_OBJECT)
        data = json.loads(raw.decode("utf-8"))
        val = bool(data.get("enabled", False))
    except Exception:
        val = False
    _ORDERS_ONLY_CACHE["ts"] = now_t
    _ORDERS_ONLY_CACHE["val"] = val
    return val


def _has_active_order_job(client: Any, *, ttl_sec: float = 2.5) -> bool:
    """Return True if any `pick` or `process` job is currently queued or running."""
    if client is None:
        return False
    now_t = time.time()
    if now_t - float(_ACTIVE_ORDER_CACHE["ts"]) < ttl_sec:
        return bool(_ACTIVE_ORDER_CACHE["val"])
    val = False
    try:
        res = (
            client.table("ops_jobs")
            .select("id")
            .in_("type", ["pick", "process"])
            .in_("status", ["queued", "running"])
            .limit(1)
            .execute()
        )
        val = bool(res.data)
    except Exception:
        val = False
    _ACTIVE_ORDER_CACHE["ts"] = now_t
    _ACTIVE_ORDER_CACHE["val"] = val
    return val


def _probe_host_dns_https(hostname: str, timeout_sec: float = 5.0) -> tuple[bool, str]:
    """Verify both DNS resolution and TLS/HTTPS reachability for `hostname`."""
    import socket
    import ssl

    try:
        addrs = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
        if not addrs:
            return False, f"dns_empty:{hostname}"
        with socket.create_connection((hostname, 443), timeout=timeout_sec) as raw_sock:
            ctx = ssl.create_default_context()
            with ctx.wrap_socket(raw_sock, server_hostname=hostname):
                return True, ""
    except Exception as exc:
        return False, f"{hostname}: {type(exc).__name__}: {str(exc)[:100]}"


def _is_network_reachable(timeout_sec: float = 5.0) -> bool:
    """DNS + HTTPS outage gate for `app.omsguru.com` and `omsguru.s3.ap-southeast-1.amazonaws.com`."""
    now_t = time.time()
    ttl = 10.0 if _NET_OK_CACHE["val"] else 5.0
    if now_t - float(_NET_OK_CACHE["ts"]) < ttl:
        return bool(_NET_OK_CACHE["val"])
    ok = True
    reason = ""
    for host in _OUTAGE_PROBE_HOSTS:
        host_ok, host_err = _probe_host_dns_https(host, timeout_sec=timeout_sec)
        if not host_ok:
            ok = False
            reason = host_err
            break
    _NET_OK_CACHE["ts"] = now_t
    _NET_OK_CACHE["val"] = ok
    _NET_OK_CACHE["reason"] = reason
    return ok


def _has_upcoming_scheduled_slot(client: Any, channel: str, *, within_minutes: int = 10) -> str | None:
    """Return upcoming enabled slot HH:MM if `channel` has a scheduled run due within `within_minutes`."""
    ch_norm = str(channel or "").strip().lower()
    if not ch_norm or client is None:
        return None
    try:
        res = (
            client.table("ops_schedule")
            .select("enabled,time_slots")
            .eq("channel", ch_norm)
            .limit(1)
            .execute()
        )
        rows = getattr(res, "data", None) or []
        if not rows or not rows[0].get("enabled"):
            return None
        now_ist_dt = datetime.now(IST)
        for raw_slot in rows[0].get("time_slots") or []:
            parsed = _parse_time_slot_entry(raw_slot, None)
            if parsed is None:
                continue
            slot_norm, _, _ = parsed
            hh, mm = [int(x) for x in slot_norm.split(":")]
            slot_dt = now_ist_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            delta_min = (slot_dt - now_ist_dt).total_seconds() / 60.0
            if -2.0 <= delta_min <= float(within_minutes):
                return slot_norm
    except Exception:
        return None
    return None


def _compute_scraper_code_version() -> str:
    """Lightweight mtime signature across core resident scraper modules for stale-worker detection."""
    try:
        mtimes: list[int] = []
        for fn in ("ops_worker.py", "print_queue.py", "firstcry_b2b_processor.py", "oms_process_orders.py", "platform_fallback.py"):
            p = SCRAPER_DIR / fn
            if p.exists():
                mtimes.append(int(p.stat().st_mtime))
        return str(max(mtimes)) if mtimes else ""
    except Exception:
        return ""


_LOADED_CODE_VERSION = _compute_scraper_code_version()


def _upsert_heartbeat(
    client: Any,
    host: str,
    *,
    status: str,
    active_job_id: int | None = None,
    busy_profiles: list[str] | None = None,
    lane: str | None = None,
) -> None:
    try:
        disk_ver = _compute_scraper_code_version()
        norm_profiles = sorted(str(x) for x in (busy_profiles or []))
        meta: dict[str, Any] = {
            "pid": os.getpid(),
            "busy_profiles": busy_profiles or [],
            "platform": os.name,
            "code_version": _LOADED_CODE_VERSION,
            "disk_code_version": disk_ver,
            "reload_recommended": bool(_LOADED_CODE_VERSION and disk_ver and disk_ver != _LOADED_CODE_VERSION),
        }
        ram_mb = _get_ram_free_mb_cached()
        if ram_mb > 0:
            meta["ram_free_mb"] = ram_mb
        norm_portals: tuple[str, ...] = ()
        norm_slots: tuple[str, ...] = ()
        if lane:
            meta["lane"] = lane
            if lane != "print":
                busy_portals = probe_busy_portal_locks()
                active_slots = probe_active_browser_slots()
                meta["busy_portals"] = busy_portals
                meta["active_browser_slots"] = active_slots
                meta["max_browsers"] = get_max_concurrent_browsers()
                norm_portals = tuple(sorted(str(x) for x in (busy_portals or [])))
                if isinstance(active_slots, (list, tuple, set)):
                    norm_slots = tuple(sorted(str(x) for x in active_slots))
                elif active_slots is not None:
                    norm_slots = (str(active_slots),)
        hb_sig = (
            status,
            active_job_id,
            tuple(norm_profiles),
            bool(meta.get("reload_recommended")),
            norm_portals,
            norm_slots,
        )
        now_hb = time.time()
        prev_hb = _LAST_HEARTBEAT_STATE.get(host)
        if (
            status != "offline"
            and prev_hb is not None
            and prev_hb[0] == hb_sig
            and (now_hb - prev_hb[1]) < _HEARTBEAT_KEEPALIVE_SEC
        ):
            return
        client.table("ops_workers").upsert(
            {
                "host": host,
                "last_heartbeat_at": _now_iso(),
                "active_job_id": active_job_id,
                "status": status,
                "meta_json": meta,
            },
            on_conflict="host",
        ).execute()
        _LAST_HEARTBEAT_STATE[host] = (hb_sig, now_hb)
    except Exception as exc:
        print(f"[ops_worker] heartbeat skipped ({exc})", flush=True)


def _create_run_row(client: Any, job: dict[str, Any], host: str) -> int | None:
    ts = _now_iso()
    try:
        res = (
            client.table("ops_runs")
            .insert(
                {
                    "job_id": job["id"],
                    "job_type": job.get("type") or "process",
                    "channel": job.get("channel") or "",
                    "runner_host": host,
                    "status": "running",
                    "current_step": "claimed by worker",
                    "progress_json": {"steps": [{"step": "claimed by worker", "ts": ts}]},
                    "started_at": ts,
                    "heartbeat_at": ts,
                }
            )
            .execute()
        )
        if res.data and isinstance(res.data[0], dict) and res.data[0].get("id"):
            return int(res.data[0]["id"])
    except Exception as exc:
        print(f"[ops_worker] could not create ops_runs row ({exc})", flush=True)
    return None


def _update_run_row(client: Any, run_id: int | None, fields: dict[str, Any]) -> None:
    if run_id is None:
        return
    try:
        client.table("ops_runs").update(fields).eq("id", run_id).execute()
    except Exception as exc:
        print(f"[ops_worker] ops_runs update #{run_id} failed: {exc}", flush=True)


def _read_run_row(client: Any, run_id: int | None) -> dict[str, Any] | None:
    if run_id is None:
        return None
    try:
        res = client.table("ops_runs").select("id,status,progress_json,error_summary").eq("id", run_id).limit(1).execute()
        if res.data and isinstance(res.data[0], dict):
            return res.data[0]
    except Exception as exc:
        print(f"[ops_worker] ops_runs read #{run_id} failed: {exc}", flush=True)
    return None


def _build_commands_for_job(job: dict[str, Any]) -> list[tuple[str, list[str], int]]:
    jtype = str(job.get("type") or "").strip().lower()
    channel = str(job.get("channel") or "").strip().lower()
    params = job.get("params") if isinstance(job.get("params"), dict) else {}

    dates_arg = str(params.get("dates") or "today,tomorrow").strip() or "today,tomorrow"
    future_date = str(params.get("future_date") or "").strip()
    dry_run = bool(params.get("dry_run", False))

    if jtype == "pick":
        sf_dates = str(params.get("dates") or "today").strip() or "today"
        args = ["--dates", sf_dates]
        if dry_run:
            args.append("--dry-run")
        if future_date:
            args.extend(["--future-date", future_date])
        if params.get("include_prepull"):
            args.append("--include-prepull")
        if params.get("notify"):
            args.append("--notify")
        return [("sellerflex_pick_bot.py", args, 300)]

    if jtype == "scan":
        if params.get("scan_only"):
            return [
                ("sellerflex_pick_bot.py", ["--dry-run", "--dates", "today,tomorrow,future"], 240),
                ("oms_process_orders.py", ["--scan-counts"], 240),
            ]
        return [("oms_process_orders.py", ["--scan-counts"], 240)]

    if jtype == "process":
        ch = channel or "flex"
        args = ["--channel", ch, "--dates", dates_arg]
        if params.get("batch_id"):
            args.extend(["--batch-id", str(params["batch_id"]).strip()])
        if future_date:
            args.extend(["--future-date", future_date])
        if dry_run:
            args.append("--dry-run")
        wait_sec = int(params.get("wait_seconds") or 0)
        if wait_sec > 0:
            args.extend(["--wait-seconds", str(wait_sec)])
        if params.get("refresh_sf"):
            args.append("--refresh-sf")
        target_date = _resolve_target_date_ist(str(params.get("target_date") or ""))
        args.extend(["--target-date", target_date])
        if params.get("expect_batches"):
            args.append("--expect-batches")
        timeout_sec = max(900, wait_sec + 720)
        return [("oms_process_orders.py", args, timeout_sec)]

    if jtype == "sync":
        if channel == "flipkart":
            return [("sync_flipkart.py", [], 300)]
        if channel == "amazon_sc":
            days = str(params.get("days") or "3")
            args = ["--days", days, "--max-orders", "1200"]
            if params.get("fast"):
                args.append("--fast")
            return [("sync_amazon_sc.py", args, 300)]
        days = str(params.get("days") or "1")
        args = ["--days", days]
        if params.get("scan_counts", True):
            args.append("--scan-counts")
        return [("sync_oms.py", args, 180)]

    if jtype == "ads":
        mode = str(params.get("mode") or "auto").strip() or "auto"
        ads_env_file = str(os.getenv("EHK_ADS_ENV_FILE") or r"C:\ads_bot\AMAZON_ADS.env").strip()
        ads_max_daily = str(os.getenv("EHK_ADS_MAX_DAILY_BUDGET") or "5000").strip()
        args = [
            "--mode", mode,
            "--max-daily-budget", ads_max_daily,
        ]
        if ads_env_file:
            args.extend(["--env-file", ads_env_file])
        if dry_run:
            args.extend(["--dry-run", "--record-log"])
        else:
            args.append("--apply")
        if params.get("with_portfolio_if_due") or mode in ("auto", "boost"):
            args.append("--with-portfolio-if-due")
        if params.get("force_reset"):
            args.append("--force-reset")
        return [("ads_budget_bot.py", args, 420)]

    raise ValueError(f"Unsupported ops_jobs type='{jtype}'")


def _is_job_cancelled(client: Any, job_id: int) -> bool:
    """Poll `ops_jobs.status` and return True if the job was cancelled remotely. Fails open on transient errors."""
    try:
        res = client.table("ops_jobs").select("status").eq("id", job_id).limit(1).execute()
        rows = getattr(res, "data", None) or []
        return bool(rows and str(rows[0].get("status") or "").strip().lower() == "cancelled")
    except Exception:
        return False


def _run_subprocess_monitored(
    client: Any,
    host: str,
    job_id: int,
    script_name: str,
    args: list[str],
    timeout_sec: int,
    *,
    worker_run_id: int | None,
    attach_run_id: int | None,
    disable_child_journal: bool,
    busy_profiles: list[str],
    auto_retry_count: int = 0,
) -> tuple[int, str]:
    cmd = [sys.executable, str(SCRAPER_DIR / script_name), *args]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["RUNNER_NAME"] = host
    env["EHK_OPS_JOB_ID"] = str(job_id)
    env["EHK_AUTO_RETRY_COUNT"] = str(max(0, int(auto_retry_count or 0)))
    if disable_child_journal:
        env["EHK_OPS_DISABLE_CHILD_JOURNAL"] = "1"
    else:
        env.pop("EHK_OPS_DISABLE_CHILD_JOURNAL", None)
    if attach_run_id is not None:
        env["EHK_OPS_RUN_ID"] = str(attach_run_id)
    else:
        env.pop("EHK_OPS_RUN_ID", None)

    print(f"[ops_worker:{host}] + {' '.join(cmd)}", flush=True)
    tail_buf: deque[str] = deque(maxlen=40)
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=_SUBPROC_NO_WINDOW,
    )

    base_prog: dict[str, Any] = {}
    timeline_steps: list[dict[str, str]] = []
    if worker_run_id is not None and disable_child_journal:
        try:
            _rr_init = _read_run_row(client, worker_run_id)
            if _rr_init and isinstance(_rr_init.get("progress_json"), dict):
                base_prog = dict(_rr_init["progress_json"])
                if isinstance(base_prog.get("steps"), list):
                    timeline_steps = [s for s in base_prog["steps"] if isinstance(s, dict)]
        except Exception:
            pass
    timeline_lock = threading.Lock()
    timeline_dirty = [False]

    def _is_timeline_worthy(line: str) -> bool:
        if not line or len(line) < 6:
            return False
        if set(line) <= set("-=_*. "):
            return False
        return True

    def _drain() -> None:
        if proc.stdout is None:
            return
        for raw in proc.stdout:
            try:
                with _LOG_LOCK:
                    sys.stdout.write(raw)
                    sys.stdout.flush()
            except Exception:
                pass
            clean = _sanitize_text(raw.rstrip("\r\n").strip())
            if clean:
                tail_buf.append(clean[:300])
                if worker_run_id is not None and disable_child_journal and _is_timeline_worthy(clean):
                    step_txt = clean[:140]
                    with timeline_lock:
                        if not timeline_steps or timeline_steps[-1].get("step") != step_txt:
                            timeline_steps.append({"step": step_txt, "ts": _now_iso()})
                            if len(timeline_steps) > 40:
                                del timeline_steps[:-40]
                            timeline_dirty[0] = True

    with _PROC_LOCK:
        _ACTIVE_PROCS.add(proc)
    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()

    start_ts = time.time()
    last_hb = 0.0
    last_run_hb = 0.0
    last_step_flush = 0.0
    last_cancel_check = start_ts
    rc = 1

    def _flush_timeline(force: bool = False) -> None:
        nonlocal last_step_flush
        if worker_run_id is None or not disable_child_journal:
            return
        with timeline_lock:
            if not timeline_dirty[0] and not force:
                return
            if not timeline_steps:
                return
            steps_copy = list(timeline_steps)
            timeline_dirty[0] = False
        last_step_flush = time.time()
        last_lbl = str(steps_copy[-1].get("step") or "")[:140]
        _update_run_row(
            client,
            worker_run_id,
            {
                "current_step": last_lbl,
                "progress_json": {**base_prog, "steps": steps_copy},
                "heartbeat_at": _now_iso(),
            },
        )

    try:
        while True:
            polled = proc.poll()
            if polled is not None:
                rc = int(polled)
                break
            now = time.time()
            if _STOP_REQUESTED:
                _terminate_proc_tree(proc)
                tail_buf.append(f"STOPPED: {script_name} terminated on worker shutdown")
                rc = 1
                break
            if now - last_cancel_check >= 3.0:
                last_cancel_check = now
                if _is_job_cancelled(client, job_id):
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] CANCELLED: job #{job_id} ({script_name}) cancelled remotely; terminating.", flush=True)
                    _terminate_proc_tree(proc)
                    tail_buf.append(f"CANCELLED: {script_name} terminated by user")
                    rc = 130
                    break
            if now - start_ts >= timeout_sec:
                with _LOG_LOCK:
                    print(f"[ops_worker:{host}] TIMEOUT: {script_name} exceeded {timeout_sec}s; terminating.", flush=True)
                _terminate_proc_tree(proc)
                tail_buf.append(f"TIMEOUT: {script_name} killed after {timeout_sec}s")
                rc = 124
                break
            if now - last_hb >= 10.0:
                last_hb = now
                _upsert_heartbeat(
                    client,
                    host,
                    status="busy",
                    active_job_id=job_id,
                    busy_profiles=busy_profiles,
                )
            if worker_run_id is not None and disable_child_journal and (now - last_step_flush >= 3.0):
                _flush_timeline(force=False)
            elif worker_run_id is not None and now - last_run_hb >= 20.0:
                last_run_hb = now
                _update_run_row(client, worker_run_id, {"heartbeat_at": _now_iso()})
            time.sleep(1.0)
    finally:
        with _PROC_LOCK:
            _ACTIVE_PROCS.discard(proc)

    reader.join(timeout=3.0)
    _flush_timeline(force=False)
    return rc, "\n".join(tail_buf)[-4000:]


def _execute_claimed_job(client: Any, host: str, job: dict[str, Any]) -> None:
    job_id = int(job["id"])
    jtype_fast = str(job.get("type") or "").strip().lower()
    jch_fast = str(job.get("channel") or "").strip().lower()
    params_fast = job.get("params") if isinstance(job.get("params"), dict) else {}

    # Fast-path for local Print Queue filesystem actions & platform fallback (zero Chrome launch)
    # Fast-path for remote zero-UAC 8-lane worker restart (inherits elevation on office-pc)
    if jtype_fast == "scan" and jch_fast == "worker_reload":
        global _RELOAD_REQUESTED, _RELOAD_REASON
        now_done = _now_iso()
        run_id = _create_run_row(client, job, host)
        restart_ps1 = Path(r"C:\ehomekart-runner\restart_ops_worker_now.ps1")
        spawn_note = "self-reload fallback"
        spawned_ps1 = False
        if os.name == "nt" and restart_ps1.is_file():
            try:
                creationflags = (
                    getattr(subprocess, "DETACHED_PROCESS", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | _SUBPROC_NO_WINDOW
                )
                subprocess.Popen(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(restart_ps1),
                    ],
                    cwd=str(restart_ps1.parent),
                    close_fds=True,
                    creationflags=creationflags,
                )
                spawned_ps1 = True
                spawn_note = f"spawned {restart_ps1.name} (all 8 lanes, zero-UAC)"
            except Exception as _sp_exc:
                spawn_note = f"ps1 spawn failed ({_sp_exc}); falling back to self-reload"
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": "ok",
                    "current_step": spawn_note[:140],
                    "error_summary": "",
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": "ok", "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        if not spawned_ps1:
            _RELOAD_REASON = f"remote worker_reload job #{job_id}"
            _RELOAD_REQUESTED = True
        with _LOG_LOCK:
            print(f"[ops_worker:{host}] Remote restart job #{job_id}: {spawn_note}", flush=True)
        return

    # Fast-path: zero-browser Pause / Resume scheduled automation (keeps print & manual jobs live)
    if jtype_fast == "scan" and jch_fast in ("pause_auto", "resume_auto"):
        import json
        paused_val = jch_fast == "pause_auto"
        now_done = _now_iso()
        run_id = _create_run_row(client, job, host)
        err_msg = ""
        final_st = "ok"
        try:
            payload = json.dumps({"paused": paused_val, "updated_at": now_done, "by": str(job.get("requested_by") or host)}).encode("utf-8")
            client.storage.from_("bot-sessions").upload(
                _AUTO_PAUSED_OBJECT,
                payload,
                {"content-type": "application/json", "upsert": "true"},
            )
        except Exception as exc:
            final_st = "error"
            err_msg = str(exc)[:300]
        msg = "automation paused (print & manual jobs stay live)" if paused_val else "automation resumed"
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": final_st,
                    "current_step": msg,
                    "error_summary": err_msg,
                    "progress_json": {"paused": paused_val, "steps": [{"step": msg, "ts": now_done}]},
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": final_st, "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        with _LOG_LOCK:
            print(f"[ops_worker:{host}] {jch_fast} #{job_id}: {msg}", flush=True)
        return

    # Fast-path: zero-browser Health Check (heartbeats, locks, RAM, Google Drive TO_PRINT)
    if jtype_fast == "scan" and jch_fast == "health_check":
        now_done = _now_iso()
        run_id = _create_run_row(client, job, host)
        ram_free_mb = 0.0
        ram_total_mb = 0.0
        if os.name == "nt":
            try:
                import ctypes

                class _MEMSTAT(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                ms = _MEMSTAT()
                ms.dwLength = ctypes.sizeof(_MEMSTAT)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                    ram_free_mb = round(ms.ullAvailPhys / (1024 * 1024), 1)
                    ram_total_mb = round(ms.ullTotalPhys / (1024 * 1024), 1)
            except Exception:
                pass
        busy_portals = probe_busy_portal_locks()
        active_slots = probe_active_browser_slots()
        drive_ok = False
        try:
            from print_queue import DAILY_SLIPS_ROOT
            drive_ok = DAILY_SLIPS_ROOT.exists() and DAILY_SLIPS_ROOT.is_dir()
        except Exception:
            drive_ok = False
        online_lanes = 0
        try:
            wk_rows = client.table("ops_workers").select("host,status,last_heartbeat_at").execute().data or []
            now_dt = datetime.now(timezone.utc)
            for w in wk_rows:
                hb_s = w.get("last_heartbeat_at")
                if not hb_s or w.get("status") == "offline":
                    continue
                hb_dt = datetime.fromisoformat(str(hb_s).replace("Z", "+00:00"))
                if (now_dt - hb_dt).total_seconds() <= 120:
                    online_lanes += 1
        except Exception:
            pass
        summary_msg = (
            f"lanes={online_lanes}/8 online | RAM={ram_free_mb:.0f}/{ram_total_mb:.0f} MB free | "
            f"slots={len(active_slots)}/2 busy | portals_locked={','.join(busy_portals) or 'none'} | "
            f"drive={'OK' if drive_ok else 'UNREACHABLE'}"
        )
        hc_payload = {
            "online_lanes": online_lanes,
            "ram_free_mb": ram_free_mb,
            "ram_total_mb": ram_total_mb,
            "busy_portals": busy_portals,
            "active_browser_slots": active_slots,
            "drive_ok": drive_ok,
            "summary": summary_msg,
            "steps": [
                {"step": "claimed by worker", "ts": now_done},
                {"step": summary_msg, "ts": now_done},
            ],
        }
        final_st = "ok" if (drive_ok and online_lanes >= 1) else "partial"
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": final_st,
                    "current_step": summary_msg[:140],
                    "error_summary": "" if drive_ok else "Google Drive TO_PRINT root unreachable",
                    "progress_json": hc_payload,
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": final_st, "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        with _LOG_LOCK:
            print(f"[ops_worker:{host}] health_check #{job_id}: {summary_msg}", flush=True)
        return

    # Fast-path: zero-browser safe Clear Locks (removes stale unlocked .lock files only)
    if jtype_fast == "scan" and jch_fast == "clear_locks":
        now_done = _now_iso()
        run_id = _create_run_row(client, job, host)
        from traffic_controller import FileLock, get_locks_dir
        ldir = get_locks_dir()
        cleared: list[str] = []
        still_held: list[str] = []
        if ldir.exists():
            for lf in sorted(ldir.glob("*.lock")):
                if FileLock.is_busy(lf):
                    still_held.append(lf.name)
                else:
                    try:
                        lf.unlink(missing_ok=True)
                        cleared.append(lf.name)
                    except OSError:
                        still_held.append(lf.name)
        msg = f"cleared={len(cleared)} ({','.join(cleared) or 'none'}) | held={','.join(still_held) or 'none'}"
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": "ok",
                    "current_step": msg[:140],
                    "error_summary": "",
                    "progress_json": {
                        "cleared": cleared,
                        "still_held": still_held,
                        "summary": msg,
                        "steps": [
                            {"step": "claimed by worker", "ts": now_done},
                            {"step": msg, "ts": now_done},
                        ],
                    },
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": "ok", "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        with _LOG_LOCK:
            print(f"[ops_worker:{host}] clear_locks #{job_id}: {msg}", flush=True)
        return

    if jtype_fast == "scan" and jch_fast == "portal_audit":
        if is_oms_only_mode():
            with _LOG_LOCK:
                print(
                    f"[ops_worker:{host}] portal_audit #{job_id}: paused (EHK_OMS_ONLY_MODE=1).",
                    flush=True,
                )
            try:
                client.table("ops_jobs").update({"status": "cancelled", "finished_at": _now_iso()}).eq("id", job_id).execute()
            except Exception:
                pass
            return
        if not _is_network_reachable():
            with _LOG_LOCK:
                print(
                    f"[ops_worker:{host}] portal_audit #{job_id}: skipped immediately (network/DNS unreachable, zero alerts).",
                    flush=True,
                )
            try:
                client.table("ops_jobs").update(
                    {
                        "status": "ok",
                        "finished_at": _now_iso(),
                        "error_msg": "skipped_network_unreachable",
                    }
                ).eq("id", job_id).execute()
            except Exception:
                pass
            return
        _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
        run_id = _create_run_row(client, job, host)
        final_st = "error"
        err_msg = ""
        aud_res: dict[str, Any] = {}
        try:
            from portal_oms_audit import run_portal_oms_audit
            chs = params_fast.get("channels") if isinstance(params_fast.get("channels"), list) else None
            notify_flag = not bool(params_fast.get("no_notify", False))
            force_proof_flag = bool(params_fast.get("force_proof", False))
            skip_auto_resync = bool(params_fast.get("auto_resync_done", False)) or bool(params_fast.get("no_auto_resync", False))
            # When ops_worker already holds the portal lock for a 1-portal sniper audit,
            # tell portal_oms_audit not to re-acquire the same lock (avoids 120s self-deadlock).
            _prev_skip_lk = os.environ.get("EHK_SKIP_PORTAL_LOCK")
            _worker_holds_portal = bool(chs and len(chs) == 1)
            if _worker_holds_portal:
                os.environ["EHK_SKIP_PORTAL_LOCK"] = "1"
            try:
                aud_res = run_portal_oms_audit(
                    channels=chs,
                    notify=notify_flag,
                    force_proof=force_proof_flag,
                    run_id=run_id,
                    runner_host=host,
                    defer_stale_oms_alert=not skip_auto_resync,
                )
            finally:
                if _worker_holds_portal:
                    if _prev_skip_lk is None:
                        os.environ.pop("EHK_SKIP_PORTAL_LOCK", None)
                    else:
                        os.environ["EHK_SKIP_PORTAL_LOCK"] = _prev_skip_lk
            stale_chs = [
                str(c).strip().lower()
                for c in (aud_res.get("deferred_stale_channels") or [])
                if str(c).strip()
            ]
            if stale_chs and not skip_auto_resync:
                now_ep_rs = time.time()
                stale_chs = [c for c in stale_chs if (now_ep_rs - _GHOST_RESYNC_LAST_TS.get(c, 0.0)) >= 1800.0]
                for c in stale_chs:
                    _GHOST_RESYNC_LAST_TS[c] = now_ep_rs
            if stale_chs and not skip_auto_resync:
                defer_wait_sec = max(0, int(os.getenv("EHK_PORTAL_TRUTH_DEFER_SEC", "300")))
                ts_rs = _now_iso()
                with _LOG_LOCK:
                    print(
                        f"[ops_worker:{host}] portal_audit #{job_id}: stale OMS New=0 mismatch on {stale_chs}; "
                        f"waiting {defer_wait_sec}s (5-min timer) before OMS Fetch New Orders + re-audit (no alert yet)",
                        flush=True,
                    )
                if defer_wait_sec > 0:
                    remaining_wait = defer_wait_sec
                    while remaining_wait > 0:
                        step_sleep = min(30, remaining_wait)
                        mins_left = max(1, (remaining_wait + 59) // 60)
                        if run_id is not None:
                            _update_run_row(
                                client,
                                run_id,
                                {
                                    "current_step": f"waiting ~{mins_left}m before OMS fetch & re-audit ({','.join(stale_chs)})",
                                    "heartbeat_at": _now_iso(),
                                },
                            )
                        _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
                        time.sleep(step_sleep)
                        remaining_wait -= step_sleep
                ts_rs = _now_iso()
                if run_id is not None:
                    _update_run_row(
                        client,
                        run_id,
                        {
                            "current_step": f"fetching new OMS orders & re-auditing ({','.join(stale_chs)})",
                            "heartbeat_at": ts_rs,
                        },
                    )
                _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
                # 1) Click OMSGuru 'Fetch New Orders' per stale channel BEFORE running sync_oms + re-audit
                try:
                    import oms_process_orders as _opo
                    from amazon_session_store import close_portal_context, open_portal_context
                    from auto_relogin import try_auto_relogin
                    from playwright.sync_api import sync_playwright as _spw

                    for _sch in stale_chs:
                        _cfg = _opo.OMSGURU_CHANNELS.get(_sch)
                        if not _cfg:
                            continue
                        _oms_id = _opo._resolve_oms_identity(_sch)
                        with _spw() as _pw:
                            _br, _ctx, _src, _pdir = open_portal_context(
                                _pw,
                                profile_name=_oms_id["profile_name"],
                                cloud_object_name=_oms_id["cloud_object_name"],
                                env_keys=_oms_id["env_keys"],
                                local_fallbacks=_oms_id["local_fallbacks"],
                                tmp_out=_oms_id["tmp_out"],
                                domain_filter="omsguru",
                                headless=True,
                            )
                            try:
                                _pg = _ctx.pages[0] if _ctx.pages else _ctx.new_page()
                                _pg.goto(f"{_opo.OMS_BASE}/orders/newOrders", wait_until="domcontentloaded", timeout=30000)
                                if "login" in _pg.url.lower() or _pg.locator("input[type='password']").count() > 0:
                                    try_auto_relogin(_pg, _oms_id["relogin_portal"])
                                _opo._trigger_fetch_new_orders(_pg, channel_id=_cfg["id"], wait_sec=10)
                            finally:
                                close_portal_context(
                                    _br,
                                    _ctx,
                                    cloud_object_name=_oms_id["cloud_object_name"],
                                    domain_filter="omsguru",
                                    profile_dir=_pdir,
                                    persist_cloud=False,
                                )
                except Exception as _fetch_exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] auto OMS Fetch New Orders skipped ({_fetch_exc})", flush=True)
                try:
                    sync_proc = subprocess.run(
                        [sys.executable, str(SCRAPER_DIR / "sync_oms.py"), "--days", "1", "--scan-counts"],
                        cwd=str(ROOT_DIR),
                        timeout=420,
                        capture_output=True,
                        text=True,
                    )
                    with _LOG_LOCK:
                        print(
                            f"[ops_worker:{host}] auto sync_oms finished rc={sync_proc.returncode}",
                            flush=True,
                        )
                except Exception as _sync_exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] auto sync_oms error: {_sync_exc}", flush=True)
                _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
                aud_res = run_portal_oms_audit(
                    channels=stale_chs,
                    notify=notify_flag,
                    force_proof=force_proof_flag,
                    run_id=run_id,
                    runner_host=host,
                    defer_stale_oms_alert=False,
                )
                aud_res["auto_resynced_channels"] = stale_chs
                aud_res["defer_wait_sec"] = defer_wait_sec
            # Immediately rebuild all_orders_cpt.json so CPT Channel Status reflects the fresh portal audit.
            try:
                from sla_monitor import sync_all_orders_cpt_feed
                sync_all_orders_cpt_feed(fire_alarms=False)
            except Exception as _sla_exc:
                with _LOG_LOCK:
                    print(f"[ops_worker:{host}] post-audit CPT refresh skipped ({_sla_exc})", flush=True)
            failed_chs = aud_res.get("failed_channels") if isinstance(aud_res.get("failed_channels"), dict) else {}
            partial_err = str(aud_res.get("partial_error") or "").strip()
            wanted_n = len(chs) if isinstance(chs, list) and chs else 4
            if failed_chs and (wanted_n == 1 or len(failed_chs) >= wanted_n):
                final_st = "error"
                err_msg = partial_err[:400] or f"Audit failed for {list(failed_chs.keys())}"
                step_txt = f"failed: {partial_err[:110]}" if partial_err else "audit failed"
            elif failed_chs:
                final_st = "ok"
                step_txt = f"partial_error: {partial_err[:110]}"
            else:
                final_st = "ok"
                step_txt = f"audited ({len(aud_res.get('mismatches') or [])} mismatch)"
            with _LOG_LOCK:
                print(
                    f"[ops_worker:{host}] portal_audit #{job_id} {final_st.upper()}: {step_txt}",
                    flush=True,
                )
        except Exception as exc:
            err_msg = str(exc)[:400]
            step_txt = "audit exception"
            with _LOG_LOCK:
                print(f"[ops_worker:{host}] portal_audit #{job_id} ERROR: {err_msg}", flush=True)
        now_done = _now_iso()
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": final_st,
                    "current_step": step_txt,
                    "error_summary": err_msg,
                    "progress_json": aud_res,
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": final_st, "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        return

    if jtype_fast == "scan" and jch_fast == "platform_fallback":
        _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
        run_id = _create_run_row(client, job, host)
        final_st = "error"
        err_msg = ""
        fb_res: dict[str, Any] = {}
        try:
            from platform_fallback import run_platform_fallback
            fb_res = run_platform_fallback(
                channel=str(params_fast.get("channel") or "flex"),
                batch_name=str(params_fast.get("batch_name") or ""),
                order_ids=params_fast.get("order_ids") if isinstance(params_fast.get("order_ids"), list) else None,
                error_reason=str(params_fast.get("error_reason") or "manual_fallback"),
                date_str=str(params_fast.get("date") or "") or None,
            )
            final_st = "ok"
            with _LOG_LOCK:
                print(f"[ops_worker:{host}] platform_fallback #{job_id} OK: {fb_res}", flush=True)
        except Exception as exc:
            err_msg = str(exc)[:400]
            with _LOG_LOCK:
                print(f"[ops_worker:{host}] platform_fallback #{job_id} ERROR: {err_msg}", flush=True)
        now_done = _now_iso()
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": final_st,
                    "current_step": f"fallback {fb_res.get('diagnosed_reason') or ''}".strip(),
                    "error_summary": err_msg,
                    "progress_json": fb_res,
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": final_st, "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        return

    if jtype_fast == "scan" and jch_fast == "asin_health_scan":
        _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
        run_id = _create_run_row(client, job, host)
        final_st = "error"
        err_msg = ""
        ah_res: dict[str, Any] = {}
        ah_steps: list[dict[str, str]] = [{"step": "claimed by worker", "ts": _now_iso()}]
        try:
            from asin_health_scan import run_asin_health_scan
            scan_type = str(params_fast.get("scan_type") or "hero").strip().lower()
            if scan_type not in ("hero", "full"):
                scan_type = "hero"
            cohort = str(params_fast.get("cohort") or "").strip().lower() or None
            ah_last_push = {"ts": 0.0, "hb_ts": 0.0, "step_idx": -1}

            def _on_ah_progress(evt: dict[str, Any]) -> None:
                now_m = time.monotonic()
                force = bool(evt.get("force", False))
                if not force and (now_m - ah_last_push["ts"]) < 10.0:
                    return
                ah_last_push["ts"] = now_m
                stage = str(evt.get("stage") or "").strip()
                pin_i = int(evt.get("pin_idx") or 0)
                pin_done = int(evt.get("asins_done") or 0)
                ts_now = _now_iso()
                if stage:
                    if pin_i > 0 and pin_done > 0 and 0 <= ah_last_push["step_idx"] < len(ah_steps):
                        ah_steps[ah_last_push["step_idx"]] = {"step": stage, "ts": ts_now}
                    else:
                        ah_steps.append({"step": stage, "ts": ts_now})
                        ah_last_push["step_idx"] = len(ah_steps) - 1 if (pin_i > 0 and pin_done > 0) else -1
                if force or (now_m - ah_last_push["hb_ts"]) >= 20.0:
                    ah_last_push["hb_ts"] = now_m
                    _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
                if run_id is not None:
                    prog_payload = {
                        "steps": list(ah_steps[-20:]),
                        "asins_done": pin_done,
                        "asins_total": int(evt.get("asins_total") or 0),
                        "checks_done": int(evt.get("checks_done") or 0),
                        "checks_total": int(evt.get("checks_total") or 0),
                        "pin_idx": pin_i,
                        "total_passes": int(evt.get("total_passes") or 0),
                        "pin_label": str(evt.get("pin_label") or ""),
                        "last_asin": str(evt.get("last_asin") or ""),
                        "suppressed_so_far": int(evt.get("suppressed_so_far") or 0),
                        "lost_bb_so_far": int(evt.get("lost_bb_so_far") or 0),
                    }
                    _update_run_row(
                        client,
                        run_id,
                        {
                            "current_step": stage or "scanning ASINs",
                            "progress_json": prog_payload,
                            "heartbeat_at": ts_now,
                        },
                    )

            ah_res = run_asin_health_scan(
                scan_type=scan_type,
                dry_run=bool(params_fast.get("dry_run", False)),
                cohort=cohort,
                progress_cb=_on_ah_progress,
            )
            final_st = "ok" if ah_res.get("ok") else "error"
            err_msg = str(ah_res.get("error_message") or "")[:400]
            with _LOG_LOCK:
                print(
                    f"[ops_worker:{host}] asin_health_scan #{job_id} ({scan_type}) {final_st}: "
                    f"total={ah_res.get('total_asins', 0)} hero_suppressed={ah_res.get('hero_suppressed_count', 0)}",
                    flush=True,
                )
        except Exception as exc:
            err_msg = str(exc)[:400]
            with _LOG_LOCK:
                print(f"[ops_worker:{host}] asin_health_scan #{job_id} ERROR: {err_msg}", flush=True)
        now_done = _now_iso()
        if run_id is not None:
            _update_run_row(
                client,
                run_id,
                {
                    "status": final_st,
                    "current_step": f"asin_health_scan ({ah_res.get('total_asins', 0)} ASINs)",
                    "error_summary": err_msg,
                    "progress_json": {
                        **(ah_res if isinstance(ah_res, dict) else {}),
                        "steps": (ah_steps + [{"step": f"completed ({ah_res.get('total_asins', 0)} ASINs)", "ts": now_done}])[-20:],
                        "asins_done": int(ah_res.get("total_asins") or 0),
                        "asins_total": int(ah_res.get("total_asins") or 0),
                    },
                    "finished_at": now_done,
                    "heartbeat_at": now_done,
                },
            )
        try:
            client.table("ops_jobs").update({"status": final_st, "finished_at": now_done}).eq("id", job_id).execute()
        except Exception:
            pass
        return

    if jtype_fast == "scan" and jch_fast == "print_queue":
        _execute_sniper_print_job(client, host, job)
        return

    # If this is a chained process/flex right after a direct push, wait briefly for OMSGuru ingestion
    if jtype_fast == "process" and str(job.get("slot_key") or "").startswith("chain|"):
        delay_sec = min(60, max(0, int(params_fast.get("chain_delay_sec") or 0)))
        if delay_sec > 0:
            try:
                c_iso = str(job.get("created_at") or "")
                c_ep = datetime.fromisoformat(c_iso.replace("Z", "+00:00")).timestamp() if c_iso else time.time()
                rem = max(0.0, (c_ep + delay_sec) - time.time())
                if rem > 0:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] Waiting {rem:.0f}s for OMSGuru direct-push ingest before #{job_id}...", flush=True)
                    deadline = time.time() + rem
                    while not _STOP_REQUESTED and time.time() < deadline:
                        if _is_job_cancelled(client, job_id):
                            with _LOG_LOCK:
                                print(f"[ops_worker:{host}] CANCELLED: chained job #{job_id} cancelled during wait.", flush=True)
                            _upsert_heartbeat(client, host, status="idle", active_job_id=None, busy_profiles=probe_busy_profiles())
                            return
                        time.sleep(min(2.0, max(0.2, deadline - time.time())))
            except Exception:
                pass

    _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
    run_id = _create_run_row(client, job, host)
    final_job_status = "error"
    last_rc = 1
    cancelled_remotely = False

    try:
        cmds = _build_commands_for_job(job)
        last_rc = 0
        combined_tail: list[str] = []
        single_native = len(cmds) == 1 and cmds[0][0] in NATIVE_JOURNAL_SCRIPTS

        for script_name, args, timeout_sec in cmds:
            if _is_job_cancelled(client, job_id):
                cancelled_remotely = True
                last_rc = 130
                combined_tail.append(f"CANCELLED: job #{job_id} cancelled before {script_name}")
                break
            if not single_native and run_id is not None:
                cur_row = _read_run_row(client, run_id)
                prog = dict((cur_row or {}).get("progress_json") or {})
                steps = list(prog.get("steps") or [])
                step_lbl = f"running {script_name}"
                steps.append({"step": step_lbl, "ts": _now_iso()})
                prog["steps"] = steps[-25:]
                _update_run_row(
                    client,
                    run_id,
                    {"current_step": step_lbl, "progress_json": prog, "heartbeat_at": _now_iso()},
                )

            rc, tail = _run_subprocess_monitored(
                client,
                host,
                job_id,
                script_name,
                args,
                timeout_sec,
                worker_run_id=run_id,
                attach_run_id=run_id if single_native else None,
                disable_child_journal=(not single_native),
                busy_profiles=probe_busy_profiles(),
                auto_retry_count=int((job.get("params") or {}).get("auto_retry_count") or 0)
                if isinstance(job.get("params"), dict)
                else 0,
            )
            if tail:
                combined_tail.append(tail)
            last_rc = rc
            if rc == 130:
                cancelled_remotely = True
                break
            if rc != 0 and rc != 3:
                break

        tail_str = "\n".join(combined_tail)[-4000:]
        run_row = _read_run_row(client, run_id)
        run_status = str((run_row or {}).get("status") or "")

        if cancelled_remotely or _is_job_cancelled(client, job_id):
            cancelled_remotely = True
            final_job_status = "cancelled"
        elif last_rc == 0:
            final_job_status = run_status if run_status in ("ok", "partial") else "ok"
        elif run_status == "ok":
            # Keep ops_jobs in sync when ops_runs already finished cleanly as 'ok'
            # (e.g. transient/cleanup non-zero exit after finish_run).
            final_job_status = "ok"
            rc_note = f"[ops_worker:{host}] run #{run_id} finished ok in ops_runs; preserving non-zero exit rc={last_rc}"
            print(rc_note, flush=True)
            tail_str = (tail_str + "\n" + rc_note)[-4000:]
        elif last_rc == 3:
            final_job_status = "partial"
        else:
            final_job_status = "error"

        if cancelled_remotely:
            _update_run_row(
                client,
                run_id,
                {
                    "status": "cancelled",
                    "current_step": "cancelled by user",
                    "log_tail": tail_str,
                    "heartbeat_at": _now_iso(),
                    "finished_at": _now_iso(),
                },
            )
        elif not single_native or run_status in ("queued", "running", ""):
            _update_run_row(
                client,
                run_id,
                {
                    "status": final_job_status,
                    "current_step": "finished" if final_job_status == "ok" else f"exit {last_rc}",
                    "error_summary": "" if final_job_status in ("ok", "partial") else f"{cmds[-1][0]} exited with {last_rc}",
                    "log_tail": tail_str,
                    "heartbeat_at": _now_iso(),
                    "finished_at": _now_iso(),
                },
            )
    except Exception as exc:
        err_msg = _sanitize_text(f"{type(exc).__name__}: {exc}")[:450]
        print(f"[ops_worker:{host}] job #{job_id} error: {err_msg}", flush=True)
        final_job_status = "error"
        _update_run_row(
            client,
            run_id,
            {
                "status": "error",
                "current_step": "worker exception",
                "error_summary": err_msg,
                "heartbeat_at": _now_iso(),
                "finished_at": _now_iso(),
            },
        )
    finally:
        params = job.get("params") if isinstance(job.get("params"), dict) else {}
        jtype = str(job.get("type") or "")
        jch = str(job.get("channel") or "").strip().lower()
        if final_job_status == "cancelled" or cancelled_remotely:
            try:
                client.table("ops_jobs").update({"finished_at": _now_iso()}).eq("id", job_id).eq("status", "cancelled").execute()
            except Exception:
                pass
            _upsert_heartbeat(client, host, status="idle", active_job_id=None, busy_profiles=probe_busy_profiles())
            return
        job_update: dict[str, Any] = {
            "status": final_job_status,
            "finished_at": _now_iso(),
        }

        if final_job_status == "ok" and jtype in ("pick", "process", "scan") and not params.get("dry_run"):
            chan_kinds: tuple[str, ...] = ("missed_slot", "worker_error")
            if jtype == "pick" and jch == "sellerflex":
                chan_kinds = chan_kinds + ("session_expired",)
                pj = (locals().get("run_row") or {}).get("progress_json") or {}
                if int(pj.get("activated_picklists") or 0) > 0:
                    chan_kinds = chan_kinds + ("hazmat_unavailable",)
            resolved_cnt = resolve_attention(channel=jch, kinds=chan_kinds, resolved_by=f"auto_resolved:job_{job_id}")
            pj_ok = (locals().get("run_row") or {}).get("progress_json") or {}
            inv_ok_n = int(pj_ok.get("invoice_pages") or 0)
            lbl_ok_n = int(pj_ok.get("label_pages") or 0)
            docs_complete_ok = (jtype != "process") or (lbl_ok_n > 0 and lbl_ok_n >= inv_ok_n)
            if jtype == "process" and params.get("batch_id") and docs_complete_ok:
                resolved_cnt += resolve_attention(
                    channel=jch,
                    kinds=("label_mismatch", "dispatch_pending"),
                    batch_id=str(params.get("batch_id") or ""),
                    resolved_by=f"auto_resolved:job_{job_id}",
                )
            elif jtype == "process" and docs_complete_ok:
                ok_oids = pj_ok.get("order_ids") or pj_ok.get("expected_order_ids") or []
                if isinstance(ok_oids, list) and ok_oids:
                    resolved_cnt += resolve_attention(
                        channel=jch,
                        kinds=("label_mismatch", "dispatch_pending"),
                        order_ids=ok_oids,
                        resolved_by=f"auto_resolved:job_{job_id}",
                    )
            parent_jid = params.get("parent_job_id")
            if parent_jid and (resolved_cnt > 0 or jtype == "process"):
                try:
                    from ops_journal import stamp_parent_job_resolved
                    stamp_parent_job_resolved(int(parent_jid), job_id, client=client)
                except Exception:
                    pass
            try:
                from ops_journal import reconcile_open_attention, reconcile_false_positive_runs
                rec_rows = reconcile_open_attention(client=client)
                fp_rows = reconcile_false_positive_runs(client=client)
                if rec_rows or fp_rows:
                    with _LOG_LOCK:
                        print(
                            f"[ops_worker:{host}] auto-reconciled {len(rec_rows)} attention + {len(fp_rows)} false-positive run(s).",
                            flush=True,
                        )
            except Exception as _rec_exc:
                with _LOG_LOCK:
                    print(f"[ops_worker:{host}] reconcile_open_attention skipped ({_rec_exc})", flush=True)

        if jtype == "pick" and jch == "sellerflex" and not params.get("dry_run") and final_job_status in ("ok", "partial"):
            try:
                pj = (locals().get("run_row") or {}).get("progress_json") or {}
                activated = int(pj.get("activated_picklists") or 0)
                chain_active = bool(params.get("chain_process"))
                other_process_active = False
                if not chain_active:
                    try:
                        proc_rows = (
                            client.table("ops_jobs")
                            .select("id")
                            .eq("type", "process")
                            .in_("status", ["queued", "running"])
                            .limit(1)
                            .execute()
                            .data
                            or []
                        )
                        other_process_active = bool(proc_rows)
                    except Exception:
                        other_process_active = False
                if activated > 0 and not chain_active and not other_process_active:
                    inserted = _try_insert_slot_job(
                        client,
                        {
                            "type": "sync",
                            "channel": "oms",
                            "params": {"days": "3", "scan_counts": True},
                            "source": str(job.get("source") or "schedule"),
                            "priority": 50,
                            "status": "queued",
                            "slot_key": f"postpick_sync|{job_id}",
                            "requested_by": f"postpick:{host}",
                        },
                    )
                    if inserted:
                        print(f"[ops_worker:{host}] Enqueued post-pick sync/oms ({job_id})", flush=True)
                elif activated > 0:
                    print(
                        f"[ops_worker:{host}] Skipping post-pick sync/oms ({job_id}): "
                        f"chain_process={chain_active} process_active={other_process_active}",
                        flush=True,
                    )
            except Exception as exc:
                print(f"[ops_worker:{host}] Warning: failed to enqueue post-pick sync/oms ({job_id}): {exc}", flush=True)

        # Defer 5-min Flex PENDING_SYNC (rc == 3) retries (or systemic +5/+15/+30/+60m outage retries) to _planner_tick()
        rr_for_defer = locals().get("run_row") or {}
        pj_for_defer = rr_for_defer.get("progress_json") if isinstance(rr_for_defer.get("progress_json"), dict) else {}
        outage_def = pj_for_defer.get("outage_deferral") if isinstance(pj_for_defer.get("outage_deferral"), dict) else None
        if outage_def and outage_def.get("reason") == "oms_systemic" and jtype == "process" and jch == "flex":
            offsets = list(outage_def.get("retry_offsets_min") or [5, 15, 30, 60])
            cur_idx = int(params.get("oms_outage_retry_idx") or 0)
            deferred_list = list(outage_def.get("deferred_batches") or pj_for_defer.get("deferred_picklists") or [])
            if cur_idx < len(offsets):
                wait_min = int(offsets[cur_idx])
                updated_params = dict(params)
                updated_params["oms_outage_retry_idx"] = cur_idx + 1
                updated_params["auto_retry_pending"] = True
                updated_params["auto_retry_count"] = cur_idx + 1
                updated_params["not_before_ts"] = int(time.time() + wait_min * 60)
                updated_params["deferred_picklists"] = deferred_list
                updated_params["base_slot"] = str(params.get("base_slot") or str(job.get("slot_key") or f"job_{job_id}").split("|autoretry|")[0])
                job_update["params"] = updated_params
                print(
                    f"[ops_worker:{host}] OMSGuru systemic outage on Flex #{job_id}; "
                    f"scheduled non-blocking retry {cur_idx + 1}/{len(offsets)} in +{wait_min}m "
                    f"({len(deferred_list)} batch(es) deferred).",
                    flush=True,
                )
            else:
                from ops_journal import format_manual_picklist_card
                card_txt = format_manual_picklist_card(deferred_list) if deferred_list else f"OMSGuru outage exhausted retries on Flex #{job_id}."
                record_attention(
                    "worker_error",
                    channel="flex",
                    slot_key=str(job.get("slot_key") or ""),
                    summary=card_txt[:480],
                    details={"job_id": job_id, "reason": "oms_systemic_exhausted", "deferred_picklists": deferred_list},
                    run_id=run_id,
                    status="open",
                )
                try:
                    from notify_ntfy import send_ntfy_card
                    send_ntfy_card(
                        title="Pack Manually: OMSGuru Systemic Outage",
                        subtitle=card_txt[:220],
                        status="error",
                        level="urgent",
                        priority="max",
                        dedupe_key=f"oms_systemic_exhausted|{job.get('slot_key') or job_id}",
                        dedupe_sec=3600,
                    )
                except Exception:
                    pass
        elif last_rc == 3 and jtype == "process" and jch == "flex":
            now_epoch = time.time()
            anchor_ts = params.get("retry_until_ts")
            if anchor_ts is None:
                try:
                    c_iso = str(job.get("created_at") or "")
                    c_epoch = datetime.fromisoformat(c_iso.replace("Z", "+00:00")).timestamp() if c_iso else now_epoch
                except Exception:
                    c_epoch = now_epoch
                retry_until_ts = int(c_epoch + 90 * 60)
            else:
                retry_until_ts = int(anchor_ts)
            raw_slot = str(job.get("slot_key") or f"manual_flex_{job_id}")
            base_slot = str(params.get("base_slot") or raw_slot.split("|retry|")[0])
            attempt_no = int(params.get("retry_attempt") or 0) + 1
            updated_params = dict(params)
            updated_params["pending_sync"] = True
            updated_params["retry_until_ts"] = retry_until_ts
            updated_params["base_slot"] = base_slot
            updated_params["retry_attempt"] = attempt_no
            job_update["params"] = updated_params
            print(
                f"[ops_worker:{host}] Flex job #{job_id} returned PENDING_SYNC (rc=3); "
                f"armed planner 5m retry #{attempt_no} until {datetime.fromtimestamp(retry_until_ts, tz=IST).strftime('%H:%M IST')}.",
                flush=True,
            )
        elif final_job_status == "error" and jtype == "process" and not params.get("dry_run"):
            prev_auto = int(params.get("auto_retry_count") or 0)
            rr = locals().get("run_row") or {}
            err_blob = f"{rr.get('error_summary') or ''} {(locals().get('tail_str') or '')[-1000:]}"
            non_retryable = any(
                tok in err_blob
                for tok in (
                    "SESSION_EXPIRED",
                    "captcha_required",
                    "otp_required",
                    "MISSING_DIMENSIONS:",
                    "SKIPPED_ALL_MISSING_DIMS:",
                )
            )
            if prev_auto < 1 and not non_retryable and not (rr.get("status") == "ok" and rr.get("current_step") == "saved to Drive"):
                upcoming_slot = _has_upcoming_scheduled_slot(client, jch, within_minutes=10)
                if upcoming_slot:
                    print(
                        f"[ops_worker:{host}] Process job #{job_id} ({jch}) failed, "
                        f"skipping auto-retry because scheduled slot {upcoming_slot} IST is due within 10m.",
                        flush=True,
                    )
                else:
                    pj = rr.get("progress_json") if isinstance(rr.get("progress_json"), dict) else {}
                    raw_slot = str(job.get("slot_key") or f"job_{job_id}")
                    base_slot = str(params.get("base_slot") or raw_slot.split("|autoretry|")[0])
                    updated_params = dict(params)
                    updated_params["auto_retry_pending"] = True
                    updated_params["auto_retry_count"] = prev_auto + 1
                    updated_params["base_slot"] = base_slot
                    if pj.get("batch_id") and not updated_params.get("batch_id") and jch != "flex":
                        updated_params["batch_id"] = str(pj["batch_id"])
                    job_update["params"] = updated_params
                    print(
                        f"[ops_worker:{host}] Process job #{job_id} ({jch}) failed cleanly; "
                        f"armed 1x automatic retry in 90s.",
                        flush=True,
                    )

        if final_job_status == "error" and str(job.get("source") or "") == "schedule" and last_rc != 2:
            err_blob_sched = f"{(locals().get('run_row') or {}).get('error_summary') or ''} {(locals().get('tail_str') or '')[-1000:]}"
            non_retryable_sched = any(
                tok in err_blob_sched
                for tok in (
                    "SESSION_EXPIRED",
                    "captcha_required",
                    "otp_required",
                    "MISSING_DIMENSIONS:",
                    "SKIPPED_ALL_MISSING_DIMS:",
                )
            )
            if (
                jtype != "process"
                or non_retryable_sched
                or last_rc == 124
                or int(params.get("auto_retry_count") or 0) >= 1
            ):
                rr_err = locals().get("run_row") or {}
                pj_err = rr_err.get("progress_json") if isinstance(rr_err.get("progress_json"), dict) else {}
                pend_pl = pj_err.get("pending_picklists") if isinstance(pj_err.get("pending_picklists"), list) else []
                done_bids = {str(x) for x in (pj_err.get("completed_batch_ids") or [])}
                unfinished_pl = [p for p in pend_pl if str(p.get("batch_id") or "") not in done_bids]
                summary_err = f"Scheduled {jtype}/{jch} job #{job_id} failed (rc={last_rc}): {(rr_err.get('error_summary') or 'see log')[:260]}"
                if last_rc == 124 and unfinished_pl:
                    try:
                        from ops_journal import format_manual_picklist_card
                        summary_err = format_manual_picklist_card(unfinished_pl)[:480]
                    except Exception:
                        pass
                record_attention(
                    "worker_error",
                    channel=jch,
                    batch_id=str(params.get("batch_id") or ""),
                    slot_key=str(job.get("slot_key") or ""),
                    summary=summary_err,
                    details={
                        "job_id": job_id,
                        "rc": last_rc,
                        "slot_key": job.get("slot_key"),
                        "unfinished_picklists": unfinished_pl,
                    },
                    run_id=run_id,
                    status="open",
                )

        try:
            client.table("ops_jobs").update(job_update).eq("id", job_id).execute()
        except Exception as exc:
            print(f"[ops_worker:{host}] failed updating ops_jobs #{job_id}: {exc}", flush=True)

        if jtype == "process" and not params.get("dry_run") and final_job_status == "ok":
            try:
                rr_ap = _read_run_row(client, run_id) or {}
                pj_ap = rr_ap.get("progress_json") if isinstance(rr_ap.get("progress_json"), dict) else {}
                emitted_ap = pj_ap.get("emitted_files") or []
                if emitted_ap:
                    target_d_ap = _resolve_target_date_ist(
                        str(pj_ap.get("target_date") or params.get("target_date") or "")
                    )
                    from print_queue import maybe_auto_print_after_process
                    ap_res = maybe_auto_print_after_process(target_d_ap, emitted_ap)
                    if ap_res.get("auto_printed"):
                        with _LOG_LOCK:
                            print(
                                f"[ops_worker:{host}] Auto-printed {len(ap_res.get('printed') or [])} PDF(s) "
                                f"for job #{job_id} ({target_d_ap}) -> moved={len(ap_res.get('auto_moved') or [])}",
                                flush=True,
                            )
            except Exception as ap_exc:
                with _LOG_LOCK:
                    print(f"[ops_worker:{host}] Auto-print skipped for job #{job_id}: {ap_exc}", flush=True)

        if jtype == "pick" and params.get("chain_process") and not params.get("dry_run") and final_job_status in ("ok", "partial", "error"):
            try:
                rr_chain = _read_run_row(client, run_id) or {}
                act = int(((rr_chain.get("progress_json") or {}).get("activated_picklists")) or 0)
                if act <= 0 and str(job.get("source") or "") == "schedule":
                    print(f"[ops_worker:{host}] Scheduled pick #{job_id} activated 0 picklists; skipping process/flex.", flush=True)
                else:
                    chain_slot_key = f"chain|{job_id}"
                    chain_delay = int(params.get("chain_delay_sec") or (45 if act > 0 else 0))
                    inserted_chain = _try_insert_slot_job(
                        client,
                        {
                            "type": "process",
                            "channel": "flex",
                            "params": {
                                "dates": str(params.get("dates") or "today"),
                                "future_date": str(params.get("future_date") or ""),
                                "wait_seconds": 120 if act > 0 else 0,
                                "refresh_sf": False,
                                "expect_batches": act > 0,
                                "parent_job_id": job_id,
                                "chain_delay_sec": chain_delay,
                                "target_date": _resolve_target_date_ist(str(params.get("target_date") or "")),
                            },
                            "source": str(job.get("source") or "manual"),
                            "priority": 100,
                            "status": "queued",
                            "slot_key": chain_slot_key,
                            "requested_by": str(job.get("requested_by") or f"chain:{host}"),
                        },
                    )
                    existing_slot = None
                    if inserted_chain:
                        print(f"[ops_worker:{host}] Enqueued chained process/flex ({chain_slot_key}, act={act}, delay={chain_delay}s)", flush=True)
                    else:
                        existing_slot = (
                            client.table("ops_jobs")
                            .select("id")
                            .eq("slot_key", chain_slot_key)
                            .limit(1)
                            .execute()
                            .data
                            or []
                        )
                        if not existing_slot:
                            record_attention(
                                "worker_error",
                                channel="flex",
                                slot_key=chain_slot_key,
                                summary=f"Failed to enqueue chained Flex processing after pick job #{job_id} (Flex busy).",
                                details={"parent_job_id": job_id, "activated_picklists": act},
                                run_id=run_id,
                            )
            except Exception as exc:
                print(f"[ops_worker:{host}] chain_process enqueue failed ({job_id}): {exc}", flush=True)

        _upsert_heartbeat(client, host, status="idle", active_job_id=None, busy_profiles=probe_busy_profiles())


def _dates_dict_to_arg(dates_dict: dict[str, Any] | None) -> tuple[str, str]:
    d = dates_dict if isinstance(dates_dict, dict) else {}
    parts = [k for k in ("today", "tomorrow", "future") if d.get(k)]
    if not parts:
        parts = ["today"]
    return ",".join(parts), str(d.get("future_date") or "").strip()


def _parse_time_slot_entry(
    raw_slot: Any,
    default_date_filter: dict[str, Any] | None,
) -> tuple[str, str, str] | None:
    """Parse a schedule slot entry into (slot_hhmm, dates_arg, future_date).

    Supports:
      - Legacy plain string: "14:00" (falls back to default_date_filter)
      - Dict with scope string: {"time": "14:00", "scope": "today"|"today_tomorrow"|"all"|"default"}
      - Dict with explicit boolean flags: {"time": "14:00", "today": True, "tomorrow": False, "future": False}
    Returns None if the slot time is missing or invalid.
    """
    default_dates_arg, default_future_date = _dates_dict_to_arg(default_date_filter)

    if isinstance(raw_slot, dict):
        hhmm = str(raw_slot.get("time") or "").strip()
    else:
        hhmm = str(raw_slot or "").strip()

    try:
        hh, mm = [int(x) for x in hhmm.split(":")]
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
        slot_norm = f"{hh:02d}:{mm:02d}"
    except Exception:
        return None

    if not isinstance(raw_slot, dict):
        return slot_norm, default_dates_arg, default_future_date

    # Check explicit scope string first
    raw_scope = str(raw_slot.get("scope") or "").strip().lower()
    slot_future_date = (
        str(raw_slot.get("future_date")).strip()
        if raw_slot.get("future_date") is not None and str(raw_slot.get("future_date")).strip()
        else default_future_date
    )

    if raw_scope and raw_scope != "default":
        if raw_scope == "today":
            return slot_norm, "today", ""
        if raw_scope in ("today_tomorrow", "today+tomorrow", "today+tmr", "today_tmr", "today,tomorrow"):
            return slot_norm, "today,tomorrow", ""
        if raw_scope in ("all", "today_tomorrow_future", "today+tomorrow+future", "today,tomorrow,future"):
            return slot_norm, "today,tomorrow,future", slot_future_date
        if raw_scope == "future":
            return slot_norm, "future", slot_future_date
        if raw_scope == "tomorrow":
            return slot_norm, "tomorrow", ""
        # Comma-separated fallback (e.g. "today,future")
        parts = [p.strip() for p in raw_scope.replace("+", ",").split(",") if p.strip() in ("today", "tomorrow", "future")]
        if parts:
            ordered = [k for k in ("today", "tomorrow", "future") if k in parts]
            return slot_norm, ",".join(ordered), (slot_future_date if "future" in ordered else "")

    # Check explicit boolean flags if provided on the dict
    has_bool_flags = any(k in raw_slot for k in ("today", "tomorrow", "future"))
    if has_bool_flags:
        parts = [k for k in ("today", "tomorrow", "future") if bool(raw_slot.get(k))]
        if not parts:
            return slot_norm, default_dates_arg, default_future_date
        return slot_norm, ",".join(parts), (slot_future_date if "future" in parts else "")

    return slot_norm, default_dates_arg, default_future_date


def _try_insert_slot_job(client: Any, payload: dict[str, Any]) -> bool:
    """Insert a scheduled/missed job cleanly, caching seen slot_keys to avoid 23505 WAL churn."""
    slot_key = str(payload.get("slot_key") or "").strip()
    today_tag = datetime.now(IST).strftime("%Y-%m-%d")
    global _SEEN_SLOT_DAY
    with _SLOT_CACHE_LOCK:
        if _SEEN_SLOT_DAY != today_tag:
            _SEEN_SLOT_KEYS.clear()
            _SEEN_SLOT_DAY = today_tag
            try:
                cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
                ex = (
                    client.table("ops_jobs")
                    .select("slot_key")
                    .gte("created_at", cutoff_iso)
                    .not_.is_("slot_key", "null")
                    .limit(1000)
                    .execute()
                )
                for r in ex.data or []:
                    sk = str(r.get("slot_key") or "").strip()
                    if sk:
                        _SEEN_SLOT_KEYS.add(sk)
            except Exception:
                pass
        if slot_key and slot_key in _SEEN_SLOT_KEYS:
            return False
    try:
        res = client.table("ops_jobs").insert(payload).execute()
        if slot_key:
            with _SLOT_CACHE_LOCK:
                _SEEN_SLOT_KEYS.add(slot_key)
        return bool(res.data)
    except Exception as exc:
        msg = str(exc)
        if "23505" in msg or "duplicate key" in msg.lower():
            if slot_key:
                with _SLOT_CACHE_LOCK:
                    _SEEN_SLOT_KEYS.add(slot_key)
            return False
        raise


def is_oms_only_mode() -> bool:
    """When True (default since 2026-12-30), pause all direct Amazon/Flipkart scraping & audits."""
    raw = str(os.getenv("EHK_OMS_ONLY_MODE", "1")).strip().lower()
    return raw not in ("0", "false", "no", "off")


def _fmt_supa_err(exc: Exception) -> str:
    s = str(exc)
    if "<!DOCTYPE html>" in s or "<html" in s:
        m = re.search(r"'code':\s*'(\d+)'", s)
        code = m.group(1) if m else "5xx"
        return f"HTTP {code} (Cloudflare/origin timeout HTML omitted)"
    return s[:220]


def _is_transient_supa_error(exc: Exception) -> bool:
    s = str(exc).lower()
    return any(
        tok in s
        for tok in (
            "timed out",
            "timeout",
            "429",
            "too_many_connections",
            "520",
            "521",
            "522",
            "524",
            "525",
            "544",
            "502",
            "503",
            "connection reset",
        )
    )


_SUPA_BACKOFF_STEPS = (5.0, 15.0, 30.0, 60.0)
_SUPA_CLAIM_BACKOFF: dict[str, int] = {}


def _planner_tick(client: Any, host: str) -> None:
    """Evaluate `ops_schedule` in IST and enqueue due slots, mark >45m missed slots, and schedule syncs."""
    if not _is_network_reachable():
        now_t = time.time()
        if now_t - _YIELD_LOG_LAST.get("planner_net", 0.0) >= 30.0:
            _YIELD_LOG_LAST["planner_net"] = now_t
            print(
                f"[planner:{host}] Outage gate open ({_NET_OK_CACHE.get('reason') or 'offline'}); "
                "pausing slot/retry enqueue until OMS DNS/HTTPS returns.",
                flush=True,
            )
        return
    if is_auto_paused(client):
        print(f"[planner:{host}] Automation paused (ops_auto_paused.json); skipping scheduled orders/sync.", flush=True)
        return
    try:
        sched_res = client.table("ops_schedule").select("*").execute()
    except Exception as exc:
        msg = str(exc)
        if "PGRST205" in msg or "does not exist" in msg or "Could not find the table" in msg:
            return
        print(f"[ops_worker:{host}] planner ops_schedule read skipped ({exc})", flush=True)
        return

    now_ist_dt = datetime.now(IST)
    today_str = now_ist_dt.strftime("%Y-%m-%d")

    for row in sched_res.data or []:
        if not isinstance(row, dict) or not row.get("enabled"):
            continue
        ch_key = str(row.get("channel") or "").strip().lower()
        if not ch_key:
            continue
        upd_ist: datetime | None = None
        if row.get("updated_at"):
            try:
                upd_ist = datetime.fromisoformat(str(row["updated_at"]).replace("Z", "+00:00")).astimezone(IST)
            except Exception:
                upd_ist = None
        times = row.get("time_slots") or []
        channel_date_filter = row.get("date_filter")

        for raw_slot in times:
            parsed_slot = _parse_time_slot_entry(raw_slot, channel_date_filter)
            if parsed_slot is None:
                continue
            slot_norm, dates_arg, future_date = parsed_slot
            hh, mm = [int(x) for x in slot_norm.split(":")]
            slot_dt = now_ist_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)

            diff_min = (now_ist_dt - slot_dt).total_seconds() / 60.0
            slot_key = f"{today_str}|{ch_key}|{slot_norm}"

            # Scheduled Flex: NO 15-min pre-pick lag. At the exact scheduled time, activate ->
            # direct savePicklist push (~2s) -> chain process/flex (~45s later) ONLY if activated > 0.
            if 0.0 <= diff_min <= 45.0:
                if ch_key == "flex" and not is_oms_only_mode():
                    pick_slot_key = f"{today_str}|flex_pick|{slot_norm}"
                    try:
                        inserted = _try_insert_slot_job(
                            client,
                            {
                                "type": "pick",
                                "channel": "sellerflex",
                                "params": {
                                    "dates": dates_arg,
                                    "future_date": future_date,
                                    "target_date": _resolve_target_date_ist(now_ist_dt=now_ist_dt),
                                    "chain_process": True,
                                    "chain_delay_sec": 45,
                                },
                                "source": "schedule",
                                "priority": 85,
                                "status": "queued",
                                "slot_key": pick_slot_key,
                                "requested_by": f"planner:{host}",
                            },
                        )
                        if inserted:
                            print(f"[planner:{host}] Enqueued scheduled Flex pick+chain slot {pick_slot_key} (dates={dates_arg}, offset={diff_min:.1f}m)", flush=True)
                    except Exception as exc:
                        print(f"[planner:{host}] flex pick slot enqueue note ({pick_slot_key}): {exc}", flush=True)
                    continue

                params: dict[str, Any] = {
                    "dates": dates_arg,
                    "future_date": future_date,
                    "target_date": _resolve_target_date_ist(now_ist_dt=now_ist_dt),
                }
                if ch_key == "flex" and is_oms_only_mode():
                    params["wait_seconds"] = 300
                try:
                    inserted = _try_insert_slot_job(
                        client,
                        {
                            "type": "process",
                            "channel": ch_key,
                            "params": params,
                            "source": "schedule",
                            "priority": 80,
                            "status": "queued",
                            "slot_key": slot_key,
                            "requested_by": f"planner:{host}",
                        },
                    )
                    if inserted:
                        print(f"[planner:{host}] Enqueued scheduled {ch_key} slot {slot_key} (dates={dates_arg}, offset={diff_min:.1f}m)", flush=True)
                except Exception as exc:
                    print(f"[planner:{host}] slot enqueue note ({slot_key}): {exc}", flush=True)

            # 3) Missed window: > 45 minutes late with no existing slot_key row
            elif diff_min > 45.0:
                # Guard against firing missed alerts for morning slots when enabling a channel mid-day
                if upd_ist is not None and (slot_dt + timedelta(minutes=45)) < upd_ist:
                    continue
                if ch_key == "flex" and not is_oms_only_mode():
                    try:
                        ex = (
                            client.table("ops_jobs")
                            .select("id")
                            .in_("slot_key", [f"{today_str}|flex_pick|{slot_norm}", slot_key])
                            .limit(1)
                            .execute()
                        )
                        if ex.data:
                            continue
                    except Exception:
                        pass
                try:
                    inserted_missed = _try_insert_slot_job(
                        client,
                        {
                            "type": "process",
                            "channel": ch_key,
                            "params": {"dates": dates_arg, "future_date": future_date},
                            "source": "schedule",
                            "priority": 10,
                            "status": "missed",
                            "slot_key": slot_key,
                            "requested_by": f"planner:{host}",
                            "finished_at": _now_iso(),
                        },
                    )
                    if inserted_missed:
                        summary = f"Missed {ch_key.upper()} slot {slot_norm} IST (>45m past scheduled window)."
                        print(f"[planner:{host}] {summary}", flush=True)
                        record_attention(
                            "missed_slot",
                            channel=ch_key,
                            slot_key=slot_key,
                            summary=summary,
                            details={"slot_time": slot_norm, "dates": dates_arg},
                        )
                        try:
                            from notify_ntfy import send_ntfy_card

                            send_ntfy_card(
                                title=f"Missed Slot: {ch_key.upper()} {slot_norm}",
                                subtitle="Passed 45-minute catch-up window",
                                status="error",
                                metrics=[("Channel", ch_key.upper()), ("Slot", f"{slot_norm} IST")],
                                rows=[("Action", "Order Processing", "Run manually if still pending")],
                                footer="Logged to Needs Attention in Sales Pulse",
                                click_url="https://ehomekart-sales-pulse.vercel.app/",
                                priority="high",
                            )
                        except Exception:
                            pass
                except Exception as exc:
                    print(f"[planner:{host}] missed slot check note ({slot_key}): {exc}", flush=True)

    # 4) Low-priority periodic portal syncs (Day 08:00-21:59 IST vs Night 22:00-07:59 IST)
    # Defer heavy Flipkart / Amazon SC syncs while any pick or process job is queued/running so urgent waves aren't starved.
    active_dispatch_exists = False
    try:
        disp_rows = (
            client.table("ops_jobs")
            .select("id")
            .in_("type", ["pick", "process"])
            .in_("status", ["queued", "running"])
            .limit(1)
            .execute()
            .data
            or []
        )
        active_dispatch_exists = bool(disp_rows)
    except Exception:
        active_dispatch_exists = False

    now_utc = datetime.now(timezone.utc)
    oms_only = is_oms_only_mode()
    for sync_ch, cadence_sec in _current_sync_cadences(now_ist_dt).items():
        if oms_only and sync_ch != "oms":
            continue
        if active_dispatch_exists and sync_ch in ("flipkart", "amazon_sc"):
            continue
        try:
            recent = (
                client.table("ops_jobs")
                .select("id,status,created_at,finished_at")
                .eq("type", "sync")
                .eq("channel", sync_ch)
                .order("id", desc=True)
                .limit(1)
                .execute()
                .data
            )
            should_enqueue = False
            if not recent:
                should_enqueue = True
            else:
                r = recent[0]
                if r.get("status") in ("queued", "running"):
                    should_enqueue = False
                else:
                    ref_iso = r.get("finished_at") or r.get("created_at")
                    ref_dt = datetime.fromisoformat(str(ref_iso).replace("Z", "+00:00"))
                    if (now_utc - ref_dt).total_seconds() >= cadence_sec:
                        should_enqueue = True
            if should_enqueue:
                global _LAST_FULL_AMZ_SC_TS, _LAST_FULL_OMS_SYNC_TS
                sync_bucket = int(now_utc.timestamp() // cadence_sec)
                sync_slot_key = f"sync|{sync_ch}|{sync_bucket}"
                if sync_ch == "amazon_sc":
                    is_full_due = (time.time() - _LAST_FULL_AMZ_SC_TS) >= 3600.0
                    sync_params = {"days": "3", "fast": False} if is_full_due else {"days": "1", "fast": True}
                elif sync_ch == "oms":
                    is_oms_full_due = (time.time() - _LAST_FULL_OMS_SYNC_TS) >= 3600.0
                    sync_params = {"days": "3" if is_oms_full_due else "1", "scan_counts": True}
                else:
                    sync_params = {}
                inserted_sync = _try_insert_slot_job(
                    client,
                    {
                        "type": "sync",
                        "channel": sync_ch,
                        "params": sync_params,
                        "source": "schedule",
                        "priority": 20,
                        "status": "queued",
                        "slot_key": sync_slot_key,
                        "requested_by": f"planner:{host}",
                    },
                )
                if inserted_sync:
                    if sync_ch == "amazon_sc" and not sync_params.get("fast"):
                        _LAST_FULL_AMZ_SC_TS = time.time()
                    elif sync_ch == "oms" and sync_params.get("days") == "3":
                        _LAST_FULL_OMS_SYNC_TS = time.time()
                    print(f"[planner:{host}] Enqueued periodic sync {sync_slot_key}", flush=True)
        except Exception as exc:
            if "23505" not in str(exc):
                print(f"[planner:{host}] periodic sync ({sync_ch}) skipped ({exc})", flush=True)

    # 5) 5-minute Flex PENDING_SYNC (rc == 3) retry check up to 90 minutes
    try:
        latest_flex_res = (
            client.table("ops_jobs")
            .select("id,status,params,slot_key,source,requested_by,finished_at")
            .eq("type", "process")
            .eq("channel", "flex")
            .eq("status", "partial")
            .order("id", desc=True)
            .limit(5)
            .execute()
        )
        flex_rows = [
            r for r in (latest_flex_res.data or [])
            if isinstance(r.get("params"), dict) and r["params"].get("pending_sync")
        ]
        if flex_rows:
            fj = flex_rows[0]
            f_params = fj.get("params") if isinstance(fj.get("params"), dict) else {}
            if fj.get("status") == "partial" and f_params.get("pending_sync") and fj.get("finished_at"):
                fin_dt = datetime.fromisoformat(str(fj["finished_at"]).replace("Z", "+00:00"))
                now_epoch = time.time()
                if now_epoch - fin_dt.timestamp() >= 300.0:
                    retry_until_ts = int(f_params.get("retry_until_ts") or (fin_dt.timestamp() + 90 * 60))
                    base_slot = str(
                        f_params.get("base_slot")
                        or str(fj.get("slot_key") or f"manual_flex_{fj['id']}").split("|retry|")[0]
                    )
                    attempt_no = int(f_params.get("retry_attempt") or 1)
                    cleared_params = {**f_params, "pending_sync": False}

                    if now_epoch <= retry_until_ts:
                        bucket_5m = int(now_epoch // 300)
                        retry_slot_key = f"{base_slot}|retry|{bucket_5m}"
                        retry_params = {
                            "dates": str(f_params.get("dates") or "today,tomorrow"),
                            "future_date": str(f_params.get("future_date") or ""),
                            "wait_seconds": 0,
                            "refresh_sf": True,
                            "expect_batches": True,
                            "base_slot": base_slot,
                            "retry_until_ts": retry_until_ts,
                            "retry_attempt": attempt_no,
                            "target_date": _resolve_target_date_ist(str(f_params.get("target_date") or ""), now_ist_dt=now_ist_dt),
                        }
                        inserted_retry = _try_insert_slot_job(
                            client,
                            {
                                "type": "process",
                                "channel": "flex",
                                "params": retry_params,
                                "source": str(fj.get("source") or "schedule"),
                                "priority": 75,
                                "status": "queued",
                                "slot_key": retry_slot_key,
                                "requested_by": str(fj.get("requested_by") or f"retry:{host}"),
                            },
                        )
                        if inserted_retry:
                            client.table("ops_jobs").update({"params": cleared_params}).eq("id", fj["id"]).execute()
                            print(
                                f"[planner:{host}] Scheduled 5m Flex catch-up retry #{attempt_no} ({retry_slot_key})",
                                flush=True,
                            )
                        else:
                            active_flex = (
                                client.table("ops_jobs")
                                .select("id")
                                .eq("type", "process")
                                .eq("channel", "flex")
                                .in_("status", ["queued", "running"])
                                .limit(1)
                                .execute()
                                .data
                                or []
                            )
                            if not active_flex:
                                client.table("ops_jobs").update({"params": cleared_params}).eq("id", fj["id"]).execute()
                    else:
                        client.table("ops_jobs").update({"params": cleared_params}).eq("id", fj["id"]).execute()
                        summary = f"Flex picklist never appeared in OMSGuru within 90m ({base_slot})."
                        print(f"[planner:{host}] {summary}", flush=True)
                        record_attention(
                            "worker_error",
                            channel="flex",
                            slot_key=base_slot,
                            summary=summary,
                            details={"job_id": fj["id"], "reason": "flex_90m_sync_timeout"},
                        )
                        try:
                            from notify_ntfy import send_ntfy_card

                            send_ntfy_card(
                                title="Flex Picklist Sync Timeout (90m)",
                                subtitle=f"Slot {base_slot}",
                                status="error",
                                metrics=[("Channel", "Amazon Flex"), ("Retries", str(attempt_no))],
                                rows=[("Issue", "OMSGuru", "Activated picklist never synced within 90m")],
                                footer="Logged to Needs Attention in Sales Pulse",
                                click_url="https://ehomekart-sales-pulse.vercel.app/",
                                priority="high",
                            )
                        except Exception:
                            pass
    except Exception as exc:
        if "23505" not in str(exc):
            print(f"[planner:{host}] flex retry check skipped ({exc})", flush=True)

    # 6) Bounded 1x automatic retry (90s after failure) for transient process errors (Label Mismatch / Pack lag)
    try:
        err_jobs_res = (
            client.table("ops_jobs")
            .select("id,channel,status,params,slot_key,source,requested_by,finished_at")
            .eq("type", "process")
            .in_("status", ["error", "partial"])
            .order("id", desc=True)
            .limit(8)
            .execute()
        )
        now_epoch = time.time()
        for ej in err_jobs_res.data or []:
            ep = ej.get("params") if isinstance(ej.get("params"), dict) else {}
            if not ep.get("auto_retry_pending") or not ej.get("finished_at"):
                continue
            not_before = float(ep.get("not_before_ts") or 0)
            if not_before > 0 and now_epoch < not_before:
                continue
            fin_dt = datetime.fromisoformat(str(ej["finished_at"]).replace("Z", "+00:00"))
            age_sec = now_epoch - fin_dt.timestamp()
            if not_before <= 0 and age_sec < 90.0:
                continue
            cleared_ep = {**ep, "auto_retry_pending": False}
            ech = str(ej.get("channel") or "flex").strip().lower()
            upcoming_slot = _has_upcoming_scheduled_slot(client, ech, within_minutes=10)
            if upcoming_slot and not ep.get("oms_outage_retry_idx"):
                client.table("ops_jobs").update({"params": cleared_ep}).eq("id", ej["id"]).execute()
                print(
                    f"[planner:{host}] Skipping auto-retry for {ech} job #{ej['id']} "
                    f"(scheduled slot {upcoming_slot} IST due within 10m).",
                    flush=True,
                )
                continue
            max_age_sec = 7200.0 if ep.get("oms_outage_retry_idx") else 1800.0
            if age_sec > max_age_sec:
                client.table("ops_jobs").update({"params": cleared_ep}).eq("id", ej["id"]).execute()
                record_attention(
                    "worker_error",
                    channel=ech,
                    batch_id=str(ep.get("batch_id") or ""),
                    slot_key=str(ej.get("slot_key") or ""),
                    summary=f"Auto-retry expired (>{int(max_age_sec // 60)}m) for failed {ech} job #{ej['id']}.",
                    details={"job_id": ej["id"], "reason": "auto_retry_expired"},
                )
                continue
            base_slot = str(ep.get("base_slot") or str(ej.get("slot_key") or f"job_{ej['id']}").split("|autoretry|")[0])
            auto_slot_key = f"{base_slot}|autoretry|{ej['id']}"
            retry_p = {
                "dates": str(ep.get("dates") or "today"),
                "future_date": str(ep.get("future_date") or ""),
                "batch_id": str(ep.get("batch_id") or ""),
                "auto_retry_count": int(ep.get("auto_retry_count") or 1),
                "oms_outage_retry_idx": int(ep.get("oms_outage_retry_idx") or 0),
                "parent_job_id": ej["id"],
                "target_date": _resolve_target_date_ist(str(ep.get("target_date") or ""), now_ist_dt=now_ist_dt),
            }
            inserted_auto = _try_insert_slot_job(
                client,
                {
                    "type": "process",
                    "channel": ech,
                    "params": retry_p,
                    "source": str(ej.get("source") or "schedule"),
                    "priority": 90,
                    "status": "queued",
                    "slot_key": auto_slot_key,
                    "requested_by": f"auto-retry:{host}",
                },
            )
            if inserted_auto:
                client.table("ops_jobs").update({"params": cleared_ep}).eq("id", ej["id"]).execute()
                print(
                    f"[planner:{host}] Scheduled 1x auto-retry for failed {ech} job #{ej['id']} ({auto_slot_key})",
                    flush=True,
                )
            else:
                existing_auto = (
                    client.table("ops_jobs")
                    .select("id")
                    .eq("slot_key", auto_slot_key)
                    .limit(1)
                    .execute()
                    .data
                    or []
                )
                if existing_auto:
                    client.table("ops_jobs").update({"params": cleared_ep}).eq("id", ej["id"]).execute()
    except Exception as exc:
        if "23505" not in str(exc):
            print(f"[planner:{host}] auto-retry check skipped ({exc})", flush=True)

    # 8) 9 targeted 1-portal sniper audits/day (replaces 20m bulk 4-portal sweep & T-5m duplicates).
    # Each job passes a single target channel channels=[ch] and acquires ONLY that channel's lock.
    # Zero checks run after a channel's CPT passes.
    SNIPER_AUDIT_SCHEDULE: tuple[tuple[int, str], ...] = (
        (11 * 60 + 30, "fc"),        # 11:30 IST (firstcry.lock)
        (11 * 60 + 45, "flipkart"),  # 11:45 IST (flipkart.lock)
        (12 * 60 + 45, "df"),        # 12:45 IST (df.lock)
        (13 * 60 + 42, "flipkart"),  # 13:42 IST (flipkart.lock)
        (13 * 60 + 44, "df"),        # 13:44 IST (df.lock)
        (13 * 60 + 46, "flex"),      # 13:46 IST (flex.lock)
        (14 * 60 + 15, "flex"),      # 14:15 IST (flex.lock)
        (14 * 60 + 45, "flex"),      # 14:45 IST (flex.lock)
        (15 * 60 + 45, "flex"),      # 15:45 IST (flex.lock)
    )
    if not active_dispatch_exists and not oms_only:
        try:
            now_min = now_ist_dt.hour * 60 + now_ist_dt.minute
            for target_m, ch in SNIPER_AUDIT_SCHEDULE:
                if target_m <= now_min <= target_m + 3:
                    hhmm = f"{target_m // 60:02d}{target_m % 60:02d}"
                    sk = f"sniper_audit|{today_str}|{ch}|{hhmm}"
                    ins_aud = _try_insert_slot_job(
                        client,
                        {
                            "type": "scan",
                            "channel": "portal_audit",
                            "params": {"channels": [ch]},
                            "source": "schedule",
                            "priority": 45,
                            "status": "queued",
                            "slot_key": sk,
                            "requested_by": f"planner:{host}",
                        },
                    )
                    if ins_aud:
                        print(f"[planner:{host}] Enqueued sniper 1-portal audit {sk} ({ch})", flush=True)
        except Exception as exc:
            if "23505" not in str(exc):
                print(f"[planner:{host}] sniper portal audit enqueue skipped ({exc})", flush=True)

    # 7) Scheduled Amazon Ads: allowed via official Ads API when EHK_OMS_ALLOW_ADS!=0
    allow_ads_sched = str(os.getenv("EHK_OMS_ALLOW_ADS", "1")).strip().lower() not in ("0", "false", "no", "off")
    try:
        if oms_only and not allow_ads_sched:
            pass
        elif now_ist_dt.hour == 0 and 1 <= now_ist_dt.minute <= 45:
            ads_slot_key = f"ads|{today_str}|reset"
            inserted_ads = _try_insert_slot_job(
                client,
                {
                    "type": "ads",
                    "channel": "amazon_ads",
                    "params": {"mode": "reset", "force_reset": False},
                    "source": "schedule",
                    "priority": 70,
                    "status": "queued",
                    "slot_key": ads_slot_key,
                    "requested_by": f"planner:{host}",
                },
            )
            if inserted_ads:
                print(f"[planner:{host}] Enqueued scheduled Ads reset {ads_slot_key}", flush=True)
        else:
            # Find latest :17 or :47 slot <= now_ist_dt within 25 minutes
            cand_slots: list[datetime] = []
            for h_off in (-1, 0):
                base_h = (now_ist_dt + timedelta(hours=h_off)).replace(minute=0, second=0, microsecond=0)
                for mm in (17, 47):
                    cand = base_h.replace(minute=mm)
                    if cand.hour == 0 and cand.minute == 17:
                        continue
                    diff_m = (now_ist_dt - cand).total_seconds() / 60.0
                    if 0.0 <= diff_m <= 25.0:
                        cand_slots.append(cand)
            if cand_slots:
                target_slot = max(cand_slots)
                ads_slot_key = f"ads|{target_slot.strftime('%Y-%m-%d')}|{target_slot.strftime('%H:%M')}"
                inserted_ads = _try_insert_slot_job(
                    client,
                    {
                        "type": "ads",
                        "channel": "amazon_ads",
                        "params": {"mode": "auto", "with_portfolio_if_due": True},
                        "source": "schedule",
                        "priority": 55,
                        "status": "queued",
                        "slot_key": ads_slot_key,
                        "requested_by": f"planner:{host}",
                    },
                )
                if inserted_ads:
                    print(f"[planner:{host}] Enqueued scheduled Ads boost {ads_slot_key}", flush=True)
    except Exception as exc:
        if "23505" not in str(exc):
            print(f"[planner:{host}] ads schedule check skipped ({exc})", flush=True)

    # 9) Lowest-priority rotating Amazon.in ASIN Health scan at 02:00 IST (02:00-03:59 window, NO ntfy)
    #    Mon/Wed/Fri: hero_1_50 (3 pins) | Tue/Thu/Sat: hero_51_100 (3 pins) | Sun: full (Pin-1 only)
    if not active_dispatch_exists and not oms_only and (2 <= now_ist_dt.hour < 4):
        try:
            from asin_health_scan import should_enqueue_scheduled_asin_scan

            # Dedupe against any queued/running manual or scheduled asin_health_scan job
            existing_ah_jobs = (
                client.table("ops_jobs")
                .select("id")
                .eq("type", "scan")
                .eq("channel", "asin_health_scan")
                .in_("status", ["queued", "running"])
                .limit(1)
                .execute()
                .data
                or []
            )
            if existing_ah_jobs:
                raise StopIteration("asin_health_scan already queued/running")

            last_hero_date: str | None = None
            last_full_date: str | None = None
            try:
                hr = (
                    client.table("asin_health_runs")
                    .select("started_at")
                    .eq("scan_type", "hero")
                    .in_("status", ["ok", "partial"])
                    .order("started_at", desc=True)
                    .limit(1)
                    .execute()
                    .data
                    or []
                )
                if hr and hr[0].get("started_at"):
                    last_hero_date = (
                        datetime.fromisoformat(str(hr[0]["started_at"]).replace("Z", "+00:00"))
                        .astimezone(IST)
                        .strftime("%Y-%m-%d")
                    )
                fr = (
                    client.table("asin_health_runs")
                    .select("started_at")
                    .eq("scan_type", "full")
                    .in_("status", ["ok", "partial"])
                    .order("started_at", desc=True)
                    .limit(1)
                    .execute()
                    .data
                    or []
                )
                if fr and fr[0].get("started_at"):
                    last_full_date = (
                        datetime.fromisoformat(str(fr[0]["started_at"]).replace("Z", "+00:00"))
                        .astimezone(IST)
                        .strftime("%Y-%m-%d")
                    )
            except Exception:
                pass

            due_cohort, due_slot = (None, None) if oms_only else should_enqueue_scheduled_asin_scan(now_ist_dt, last_hero_date, last_full_date)
            if due_cohort and due_slot:
                due_type = "full" if due_cohort == "full" else "hero"
                ins_ah = _try_insert_slot_job(
                    client,
                    {
                        "type": "scan",
                        "channel": "asin_health_scan",
                        "params": {"scan_type": due_type, "cohort": due_cohort},
                        "source": "schedule",
                        "priority": 5,
                        "status": "queued",
                        "slot_key": due_slot,
                        "requested_by": f"planner:{host}",
                    },
                )
                if ins_ah:
                    print(f"[planner:{host}] Enqueued lowest-priority ASIN health scan {due_slot} (prio=5)", flush=True)
        except StopIteration:
            pass
        except Exception as exc:
            if "23505" not in str(exc):
                print(f"[planner:{host}] asin_health_scan enqueue skipped ({exc})", flush=True)


def _planner_loop(host: str) -> None:
    """Dedicated daemon thread running _planner_tick(), Print Queue sync, Print Audit & CPT SLA monitor."""
    planner_client = _get_client()
    if planner_client is None:
        return
    last_pq_sync = 0.0
    last_cpt_sync = 0.0
    last_sla_feed = 0.0
    ran_print_audit_keys: set[str] = set()
    while not _STOP_REQUESTED:
        try:
            _planner_tick(planner_client, host)
        except Exception as exc:
            print(f"[planner:{host}] tick error ({exc})", flush=True)
        now_ep = time.time()
        if now_ep - last_pq_sync >= 30.0:
            last_pq_sync = now_ep
            try:
                from print_queue import sync_print_queue_manifest
                sync_print_queue_manifest(force=False)
                global _LAST_EXCEL_SYNC_RETRY_TS
                now_ts_ex = time.time()
                if now_ts_ex - _LAST_EXCEL_SYNC_RETRY_TS >= 300.0:
                    _LAST_EXCEL_SYNC_RETRY_TS = now_ts_ex
                    from mrp_labels import retry_pending_excel_syncs
                    retry_pending_excel_syncs()
                from print_queue import auto_resolve_missing_mrp_alerts
                mrp_w = auto_resolve_missing_mrp_alerts()
                if mrp_w.get("resolved"):
                    print(f"[planner:{host}] mrp_watcher auto-resolved {mrp_w['resolved']} alert(s): {mrp_w.get('generated_files')}", flush=True)
                now_ist_pq = datetime.now(IST)
                if now_ist_pq.hour >= 16:
                    tmr_str_pq = (now_ist_pq + timedelta(days=1)).strftime("%Y-%m-%d")
                    sync_print_queue_manifest(tmr_str_pq, force=False)
            except Exception as pq_exc:
                print(f"[planner:{host}] print_queue sync skipped ({pq_exc})", flush=True)
        if now_ep - last_cpt_sync >= 60.0:
            last_cpt_sync = now_ep
            # Google Drive stall watchdog (#13)
            try:
                from print_queue import DAILY_SLIPS_ROOT
                drive_ok = DAILY_SLIPS_ROOT.exists() and DAILY_SLIPS_ROOT.is_dir()
                if drive_ok:
                    _drive_stall_count = 0
                    if os.getenv("ACCOUNTING_CSV_SYNC_ENABLED", "0") == "1":
                        try:
                            from accounting_export import sync_pending_drive_exports
                            ae_written = sync_pending_drive_exports(planner_client, drive_root=DAILY_SLIPS_ROOT)
                            if ae_written:
                                print(f"[planner:{host}] Synced {ae_written} accounting CSV export(s) to Drive", flush=True)
                        except Exception as ae_exc:
                            print(f"[planner:{host}] accounting CSV drive sync skipped ({ae_exc})", flush=True)
                else:
                    _drive_stall_count = getattr(_planner_tick, "_drive_stall_count", 0) + 1
                _planner_tick._drive_stall_count = _drive_stall_count  # type: ignore[attr-defined]
                if _drive_stall_count >= 3:
                    from notify_ntfy import send_ntfy_card
                    send_ntfy_card(
                        title="Google Drive Sync Unreachable",
                        subtitle=f"DAILY_PACKING_SLIPS root unreachable for {_drive_stall_count} consecutive checks (~{_drive_stall_count}m).",
                        status="error",
                        level="alert",
                        priority="high",
                        dedupe_key="drive_stall_watchdog",
                        dedupe_sec=1800,
                    )
            except Exception as drv_exc:
                print(f"[planner:{host}] drive stall check skipped ({drv_exc})", flush=True)
            try:
                from sla_monitor import sync_all_orders_cpt_feed, load_print_schedule
                if now_ep - last_sla_feed >= SLA_FEED_INTERVAL_SEC:
                    last_sla_feed = now_ep
                    sync_all_orders_cpt_feed(fire_alarms=True)
                # 07:30 AM IST dry-run portal-selector canary (#14)
                now_ist_can = datetime.now(IST)
                if now_ist_can.strftime("%H:%M") == "07:30":
                    ckey = now_ist_can.strftime("%Y-%m-%d")
                    if getattr(_planner_tick, "_last_canary_day", "") != ckey:
                        _planner_tick._last_canary_day = ckey  # type: ignore[attr-defined]
                        try:
                            from portal_canary import run_portal_canary
                            cres = run_portal_canary(notify=True, notify_ok=False)
                            print(f"[planner:{host}] 07:30 canary ok={cres.get('ok')} issues={len(cres.get('issues') or [])}", flush=True)
                        except Exception as can_exc:
                            print(f"[planner:{host}] 07:30 canary skipped ({can_exc})", flush=True)
                # 00:45 IST missed Midnight Reset watchdog (#18)
                if now_ist_can.strftime("%H:%M") == "00:45":
                    rkey = now_ist_can.strftime("%Y-%m-%d")
                    if getattr(_planner_tick, "_last_reset_check_day", "") != rkey:
                        _planner_tick._last_reset_check_day = rkey  # type: ignore[attr-defined]
                        try:
                            day_start_utc = now_ist_can.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
                            chk = (
                                planner_client.table("ads_budget_logs")
                                .select("id")
                                .eq("mode", "reset")
                                .eq("status", "success")
                                .eq("dry_run", False)
                                .gte("run_at", day_start_utc)
                                .limit(1)
                                .execute()
                            )
                            if not (chk.data or []):
                                from notify_ntfy import send_ntfy_card
                                send_ntfy_card(
                                    title=f"URGENT: Missed Midnight Ads Reset ({rkey})",
                                    subtitle="No successful reset logged between 00:00 and 00:45 IST.",
                                    status="error",
                                    level="urgent",
                                    priority="max",
                                    dedupe_key=f"missed_reset|{rkey}",
                                    dedupe_sec=3600,
                                )
                        except Exception as mr_exc:
                            print(f"[planner:{host}] missed reset check skipped ({mr_exc})", flush=True)
                # 19:30 IST Day-Close summary notification (#18)
                if now_ist_can.strftime("%H:%M") == "19:30":
                    dkey = now_ist_can.strftime("%Y-%m-%d")
                    if getattr(_planner_tick, "_last_dayclose_day", "") != dkey:
                        _planner_tick._last_dayclose_day = dkey  # type: ignore[attr-defined]
                        try:
                            from print_queue import scan_print_queue
                            pq = scan_print_queue(dkey)
                            pending_files = len(pq.get("to_print") or [])
                            printed_files = len(pq.get("printed") or [])
                            if pending_files > 0:
                                from notify_ntfy import send_ntfy_card
                                send_ntfy_card(
                                    title=f"Day-Close Summary ({dkey})",
                                    subtitle=f"TO_PRINT remaining: {pending_files} | PRINTED today: {printed_files}",
                                    status="warning",
                                    level="ops",
                                    priority="low",
                                    metrics=[("Pending", str(pending_files)), ("Printed", str(printed_files))],
                                    dedupe_key=f"dayclose|{dkey}",
                                    dedupe_sec=3600,
                                )
                        except Exception as dc_exc:
                            print(f"[planner:{host}] day-close summary skipped ({dc_exc})", flush=True)
                psched = load_print_schedule()
                if psched.get("enabled"):
                    now_ist_pa = datetime.now(IST)
                    day_s = now_ist_pa.strftime("%Y-%m-%d")
                    hhmm_s = now_ist_pa.strftime("%H:%M")
                    for slot in psched.get("times") or []:
                        slot_s = str(slot).strip()
                        akey = f"{day_s}|{slot_s}"
                        if slot_s == hhmm_s and akey not in ran_print_audit_keys:
                            ran_print_audit_keys.add(akey)
                            from print_queue import audit_windows_print_events
                            audit = audit_windows_print_events(day_s)
                            print(f"[planner:{host}] Print audit {akey}: mismatches={len(audit.get('mismatches') or [])}", flush=True)
                            if psched.get("alert_on_mismatch") and audit.get("mismatches"):
                                from notify_ntfy import send_ntfy_card
                                send_ntfy_card(
                                    title=f"Print Audit Mismatch ({day_s})",
                                    subtitle="; ".join(audit["mismatches"])[:240],
                                    status="warning",
                                    level="alert",
                                    priority="high",
                                    metrics=[
                                        ("Printed", f"{audit.get('spooler_pages_printed', 0)}p"),
                                        ("Pending", f"{audit.get('to_print_pages', 0)}p"),
                                    ],
                                    dedupe_key=f"printaudit|{akey}",
                                    dedupe_sec=1800,
                                )
            except Exception as sla_exc:
                print(f"[planner:{host}] sla/print_audit tick skipped ({sla_exc})", flush=True)
        for _ in range(int(PLANNER_INTERVAL_SEC)):
            if _STOP_REQUESTED:
                break
            time.sleep(1.0)


def _lane_worker_loop(
    *,
    host: str,
    lane_name: str,
    exclude_profiles: tuple[str, ...],
    poll_sec: float = 4.0,
    once: bool = False,
    enable_planner: bool = False,
    is_primary_lane: bool = False,
) -> None:
    client = _get_client()
    if client is None:
        return
    global _RELOAD_REQUESTED, _RELOAD_REASON
    last_reap_ts = 0.0
    last_prune_ts = 0.0
    last_hb_ts = 0.0
    last_reload_chk_ts = time.time()
    baseline_fp = _code_fingerprint()
    pending_reload_since: float = 0.0

    while not _STOP_REQUESTED and not _RELOAD_REQUESTED:
        now = time.time()
        busy = probe_busy_profiles()
        if is_primary_lane:
            with _CLAIM_LOCK:
                any_active = _ACTIVE_LANE_JOBS["lane-a"] or _ACTIVE_LANE_JOBS["lane-b"]
            if now - last_hb_ts >= HEARTBEAT_INTERVAL_SEC or once:
                last_hb_ts = now
                _upsert_heartbeat(
                    client,
                    host,
                    status="busy" if any_active else "idle",
                    active_job_id=any_active,
                    busy_profiles=busy,
                )
            # Idle zero-UAC self-reload whenever watched scraper/*.py files update via Drive sync
            if not once and not any_active and now - last_reload_chk_ts >= 30.0:
                last_reload_chk_ts = now
                changed, changed_files = _check_code_updated(baseline_fp)
                if changed:
                    if pending_reload_since <= 0.0:
                        pending_reload_since = now
                        with _LOG_LOCK:
                            print(
                                f"[ops_worker:{host}] Detected updated module(s) {changed_files}; "
                                "waiting 10s debounce before self-reload...",
                                flush=True,
                            )
                    elif now - pending_reload_since >= 10.0:
                        _RELOAD_REASON = f"updated files: {', '.join(changed_files)}"
                        _RELOAD_REQUESTED = True
                        break
                else:
                    pending_reload_since = 0.0
            if enable_planner and once:
                _planner_tick(client, host)

            if now - last_reap_ts >= 60.0:
                last_reap_ts = now
                try:
                    from ops_journal import promote_stale_retrying
                    prom = promote_stale_retrying(soft_minutes=10, hard_minutes=20, client=client)
                    if prom:
                        with _LOG_LOCK:
                            print(f"[ops_worker:{host}] Promoted {len(prom)} stale retrying alert(s) to open.", flush=True)
                except Exception as p_exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] promote_stale_retrying skipped ({p_exc})", flush=True)
                try:
                    from ops_journal import reconcile_open_attention, reconcile_false_positive_runs
                    rec_rows = reconcile_open_attention(client=client)
                    fp_rows = reconcile_false_positive_runs(client=client)
                    if rec_rows or fp_rows:
                        with _LOG_LOCK:
                            print(
                                f"[ops_worker:{host}] reconcile closed {len(rec_rows)} alert(s) + {len(fp_rows)} false-positive run(s).",
                                flush=True,
                            )
                except Exception as r_exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] reconcile_open_attention skipped ({r_exc})", flush=True)
                try:
                    reap_res = client.rpc("reap_stale_ops_jobs", {"p_stale_sec": 900}).execute()
                    reaped_cnt = int(reap_res.data or 0)
                    if reaped_cnt > 0:
                        with _LOG_LOCK:
                            print(f"[ops_worker:{host}] Reaped {reaped_cnt} stale running job(s).", flush=True)
                except Exception as exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] reap_stale_ops_jobs skipped ({exc})", flush=True)

            if now - last_prune_ts >= 86400.0:
                last_prune_ts = now
                pruned = prune_old_ops_runs(30)
                if pruned > 0:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] Pruned {pruned} finished ops_runs row(s) >30d.", flush=True)
                try:
                    cutoff_60d = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
                    j_res = (
                        client.table("ops_jobs")
                        .delete()
                        .in_("status", ["ok", "partial", "error", "cancelled", "missed"])
                        .lt("finished_at", cutoff_60d)
                        .execute()
                    )
                    a_res = (
                        client.table("ops_attention")
                        .delete()
                        .eq("status", "handled")
                        .lt("handled_at", cutoff_60d)
                        .execute()
                    )
                    pj_cnt = len(j_res.data or [])
                    pa_cnt = len(a_res.data or [])
                    if pj_cnt or pa_cnt:
                        with _LOG_LOCK:
                            print(f"[ops_worker:{host}] Pruned >60d: {pj_cnt} ops_jobs, {pa_cnt} ops_attention.", flush=True)
                except Exception as prune_exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{host}] 60d table prune skipped ({prune_exc})", flush=True)

        claimed_job: dict[str, Any] | None = None
        try:
            with _CLAIM_LOCK:
                busy_for_lane = sorted(set(probe_busy_profiles()) | set(exclude_profiles))
                claim_res = client.rpc(
                    "claim_next_ops_job",
                    {"p_host": host, "p_busy_profiles": busy_for_lane},
                ).execute()
                if claim_res.data and isinstance(claim_res.data, list) and isinstance(claim_res.data[0], dict):
                    claimed_job = claim_res.data[0]
                    _ACTIVE_LANE_JOBS[lane_name] = int(claimed_job["id"])
        except Exception as exc:
            with _LOG_LOCK:
                print(f"[ops_worker:{host}:{lane_name}] claim_next_ops_job error ({exc})", flush=True)

        if claimed_job is not None:
            with _LOG_LOCK:
                print(
                    f"[ops_worker:{host}:{lane_name}] Claimed job #{claimed_job['id']} "
                    f"({claimed_job.get('type')}/{claimed_job.get('channel') or '-'}, prio={claimed_job.get('priority')})",
                    flush=True,
                )
            try:
                _execute_claimed_job(client, host, claimed_job)
            finally:
                with _CLAIM_LOCK:
                    _ACTIVE_LANE_JOBS[lane_name] = None
            if once:
                break
            continue

        if once:
            break
        time.sleep(max(1.0, poll_sec))


def run_worker_loop(*, host: str, poll_sec: float = 4.0, once: bool = False, enable_planner: bool = True) -> int:
    load_office_env(ROOT_DIR / ".env")
    client = _get_client()
    if client is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 2

    now_restart = _now_iso()
    try:
        client.table("ops_jobs").update(
            {"status": "error", "finished_at": now_restart}
        ).eq("worker_host", host).eq("status", "running").execute()
    except Exception as exc:
        print(f"[ops_worker:{host}] startup ops_jobs cleanup skipped ({exc})", flush=True)
    try:
        client.table("ops_runs").update(
            {
                "status": "error",
                "current_step": "worker restarted",
                "error_summary": "Worker restarted",
                "finished_at": now_restart,
            }
        ).eq("runner_host", host).eq("status", "running").execute()
    except Exception as exc:
        print(f"[ops_worker:{host}] startup ops_runs cleanup skipped ({exc})", flush=True)

    try:
        max_lanes = max(1, min(2, int(os.getenv("OPS_WORKER_LANES", "2") or "2")))
    except Exception:
        max_lanes = 2
    use_two_lanes = (not once) and (max_lanes >= 2)

    print(
        f"[ops_worker:{host}] Started {2 if use_two_lanes else 1}-lane worker (poll={poll_sec:.1f}s, locks={LOCKS_DIR}, planner={enable_planner})",
        flush=True,
    )
    if enable_planner and not once:
        threading.Thread(target=_planner_loop, args=(host,), daemon=True, name=f"planner-{host}").start()

    lane_b_thread: threading.Thread | None = None
    if use_two_lanes:
        lane_b_thread = threading.Thread(
            target=_lane_worker_loop,
            kwargs={
                "host": host,
                "lane_name": "lane-b",
                "exclude_profiles": LANE_A_PROFILES,
                "poll_sec": poll_sec,
                "once": False,
                "enable_planner": False,
                "is_primary_lane": False,
            },
            daemon=True,
            name=f"lane-b-{host}",
        )
        lane_b_thread.start()

    reload_spawn_failed = False
    try:
        _lane_worker_loop(
            host=host,
            lane_name="lane-a",
            exclude_profiles=LANE_B_PROFILES if use_two_lanes else (),
            poll_sec=poll_sec,
            once=once,
            enable_planner=enable_planner,
            is_primary_lane=True,
        )
    finally:
        with _PROC_LOCK:
            procs = list(_ACTIVE_PROCS)
        for p in procs:
            _terminate_proc_tree(p)
        if lane_b_thread is not None:
            lane_b_thread.join(timeout=5.0)
        if _RELOAD_REQUESTED and not _STOP_REQUESTED:
            _upsert_heartbeat(client, host, status="idle", active_job_id=None, busy_profiles=[])
            print(f"[ops_worker:{host}] Self-reloading ({_RELOAD_REASON})...", flush=True)
            try:
                creationflags = 0
                if os.name == "nt":
                    creationflags = (
                        getattr(subprocess, "DETACHED_PROCESS", 0)
                        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | _SUBPROC_NO_WINDOW
                    )
                subprocess.Popen(
                    [sys.executable, *sys.argv],
                    cwd=str(ROOT_DIR),
                    close_fds=(os.name != "nt"),
                    creationflags=creationflags,
                )
            except Exception as exc:
                print(f"[ops_worker:{host}] Self-reload spawn failed ({exc})", flush=True)
                _upsert_heartbeat(client, host, status="offline", active_job_id=None, busy_profiles=[])
                reload_spawn_failed = True
        else:
            _upsert_heartbeat(client, host, status="offline", active_job_id=None, busy_profiles=[])
            print(f"[ops_worker:{host}] Stopped cleanly.", flush=True)
    return 1 if reload_spawn_failed else 0


def _execute_sniper_print_job(client: Any, host: str, job: dict[str, Any]) -> None:
    """Execute a print_queue job with per-printer serialization and structured latency logging."""
    job_id = int(job["id"])
    params_fast = job.get("params") if isinstance(job.get("params"), dict) else {}
    queued_at = str(job.get("created_at") or _now_iso())
    claimed_at = _now_iso()
    claimed_ep = time.time()
    try:
        queued_ep = datetime.fromisoformat(queued_at.replace("Z", "+00:00")).timestamp()
    except Exception:
        queued_ep = claimed_ep

    printer_key = str(
        params_fast.get("printer")
        or params_fast.get("label_printer")
        or params_fast.get("mrp_printer")
        or "default"
    ).strip()

    _upsert_heartbeat(client, host, status="busy", active_job_id=job_id)
    run_id = _create_run_row(client, job, host)
    final_st = "error"
    err_msg = ""
    pq_res: dict[str, Any] = {}
    t_print_start = time.time()
    try:
        with _get_printer_lock(printer_key):
            from print_queue import execute_print_queue_action
            pq_params = dict(params_fast)
            pq_params["requested_by"] = str(job.get("requested_by") or "portal")
            pq_res = execute_print_queue_action(pq_params)
        if isinstance(pq_res, dict) and (pq_res.get("error") or pq_res.get("ok") is False):
            final_st = "error"
            err_msg = str(pq_res.get("error") or "print action returned ok=False")[:400]
        else:
            final_st = "ok"
    except Exception as exc:
        err_msg = str(exc)[:400]

    printed_at = _now_iso()
    t_done = time.time()
    latency = {
        "lane": "sniper_print",
        "printer": printer_key,
        "queued_at": queued_at,
        "claimed_at": claimed_at,
        "printed_at": printed_at,
        "queue_wait_ms": max(0, int((claimed_ep - queued_ep) * 1000)),
        "print_duration_ms": max(0, int((t_done - t_print_start) * 1000)),
        "total_latency_ms": max(0, int((t_done - queued_ep) * 1000)),
    }
    if isinstance(pq_res, dict):
        pq_res = {**pq_res, "sniper_latency": latency}
    else:
        pq_res = {"result": pq_res, "sniper_latency": latency}

    with _LOG_LOCK:
        print(
            f"[sniper_print:{host}] job #{job_id} {final_st.upper()} printer={printer_key} "
            f"wait={latency['queue_wait_ms']}ms dur={latency['print_duration_ms']}ms "
            f"total={latency['total_latency_ms']}ms"
            + (f" err={err_msg}" if err_msg else ""),
            flush=True,
        )

    if run_id is not None:
        _update_run_row(
            client,
            run_id,
            {
                "status": final_st,
                "current_step": f"print_queue {params_fast.get('print_action') or 'scan'} ({latency['total_latency_ms']}ms)",
                "error_summary": err_msg,
                "progress_json": pq_res,
                "finished_at": printed_at,
                "heartbeat_at": printed_at,
            },
        )
    try:
        client.table("ops_jobs").update({"status": final_st, "finished_at": printed_at}).eq("id", job_id).execute()
    except Exception:
        pass
    _upsert_heartbeat(client, host, status="idle", active_job_id=None)


def run_print_sniper_loop(*, host: str, poll_sec: float = 1.5, once: bool = False) -> int:
    """Dedicated fast-path worker polling only `scan/print_queue` jobs so prints bypass long runs."""
    load_office_env(ROOT_DIR / ".env")
    client = _get_client()
    if client is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 2

    sniper_host = host if host.endswith(":print") else f"{host}:print"
    print(f"[sniper_print:{sniper_host}] Started dedicated fast-path print lane (poll={poll_sec:.1f}s)", flush=True)
    last_hb = 0.0
    supa_backoff_step = 0
    cur_poll = max(0.5, poll_sec)
    max_idle_poll = LANE_IDLE_MAX_POLL_SEC.get("print", 6.0)
    try:
        while not _STOP_REQUESTED:
            now_t = time.time()
            if now_t - last_hb >= HEARTBEAT_INTERVAL_SEC:
                _upsert_heartbeat(client, sniper_host, status="idle", active_job_id=None, busy_profiles=[], lane="print")
                last_hb = now_t

            claimed: dict[str, Any] | None = None
            try:
                res = (
                    client.table("ops_jobs")
                    .select("*")
                    .eq("type", "scan")
                    .eq("channel", "print_queue")
                    .eq("status", "queued")
                    .order("priority", desc=True)
                    .order("id", desc=False)
                    .limit(1)
                    .execute()
                )
                rows = res.data or []
                if rows:
                    cand = rows[0]
                    upd = (
                        client.table("ops_jobs")
                        .update({"status": "running", "worker_host": sniper_host, "started_at": _now_iso()})
                        .eq("id", cand["id"])
                        .eq("status", "queued")
                        .execute()
                    )
                    if upd.data:
                        claimed = upd.data[0]
                supa_backoff_step = 0
            except Exception as exc:
                with _LOG_LOCK:
                    print(f"[sniper_print:{sniper_host}] poll error ({_fmt_supa_err(exc)})", flush=True)
                if _is_transient_supa_error(exc) and not once:
                    wait_s = _SUPA_BACKOFF_STEPS[min(supa_backoff_step, len(_SUPA_BACKOFF_STEPS) - 1)]
                    supa_backoff_step += 1
                    time.sleep(wait_s)
                    continue

            if claimed is not None:
                cur_poll = max(0.5, poll_sec)
                _execute_sniper_print_job(client, sniper_host, claimed)
                if once:
                    break
                continue

            if once:
                break
            time.sleep(cur_poll)
            cur_poll = min(max_idle_poll, round(cur_poll * 1.5, 2))
    finally:
        _upsert_heartbeat(client, sniper_host, status="offline", active_job_id=None, busy_profiles=[])
        print(f"[sniper_print:{sniper_host}] Stopped cleanly.", flush=True)
    return 0


def _claim_next_job_for_lane(
    client: Any,
    lane_host: str,
    lane: str,
    *,
    locks_dir: Path | None = None,
    max_browsers: int | None = None,
) -> tuple[dict[str, Any], TrafficLease] | None:
    """
    Fetch queued jobs in priority order, non-blockingly try-acquire required
    portal/browser locks BEFORE flipping `status='running'`, and atomically claim
    the first runnable job matching `lane`. Jobs whose locks are busy stay cleanly
    in `queued` instead of showing a fake `running` status.
    """
    res = (
        client.table("ops_jobs")
        .select("*")
        .eq("status", "queued")
        .order("priority", desc=True)
        .order("id", desc=False)
        .limit(20)
        .execute()
    )
    rows = res.data or []
    is_bg_lane = lane not in ("orders", "orders_oms2", "flex_pick", "print")
    orders_only = is_orders_only_mode(client) if is_bg_lane else False
    yield_to_orders = (
        _has_active_order_job(client)
        if (is_bg_lane and not orders_only and not (lane == "sync_oms" and is_oms_only_mode()))
        else False
    )
    for cand in rows:
        if not isinstance(cand, dict):
            continue
        if classify_job_lane(cand) != lane:
            continue
        cand_ch = str(cand.get("channel") or "").strip().lower()
        cand_type = str(cand.get("type") or "").strip().lower()
        is_admin_fast = cand_type == "scan" and cand_ch in _ADMIN_FAST_PATH_CHANNELS
        is_ads_api = cand_type == "ads" and cand_ch == "amazon_ads"
        if is_bg_lane and not is_admin_fast and not is_ads_api and (orders_only or yield_to_orders):
            now_t = time.time()
            log_key = f"yield:{lane_host}"
            if now_t - _YIELD_LOG_LAST.get(log_key, 0.0) >= 30.0:
                _YIELD_LOG_LAST[log_key] = now_t
                why = "Orders Only mode ON" if orders_only else "active pick/process order job"
                with _LOG_LOCK:
                    print(
                        f"[ops_worker:{lane_host}] Yielding {cand_type}/{cand_ch or '-'} #{cand.get('id')} ({why}).",
                        flush=True,
                    )
            continue
        lease = try_acquire_job_locks(
            cand,
            lane=lane,
            owner=lane_host,
            max_browsers=max_browsers,
            locks_dir=locks_dir,
            browser_timeout_sec=get_browser_timeout_sec(),
        )
        if lease is None:
            continue
        try:
            upd = (
                client.table("ops_jobs")
                .update({"status": "running", "worker_host": lane_host, "started_at": _now_iso()})
                .eq("id", cand["id"])
                .eq("status", "queued")
                .execute()
            )
            if upd.data and isinstance(upd.data[0], dict):
                return upd.data[0], lease
            lease.release()
        except Exception:
            lease.release()
            raise
    return None


def _requeue_job_cleanly(client: Any, job_id: int) -> bool:
    """Requeue a running job back to `queued` safely (without nulling NOT NULL columns) and log any error."""
    try:
        client.table("ops_jobs").update({"status": "queued"}).eq("id", job_id).eq("status", "running").execute()
        return True
    except Exception as exc:
        with _LOG_LOCK:
            print(f"[ops_worker] ERROR: failed to requeue job #{job_id}: {exc}", flush=True)
        return False


def run_lane_worker_loop(
    *,
    host: str,
    lane: str,
    poll_sec: float | None = None,
    once: bool = False,
    enable_planner: bool = True,
) -> int:
    """Run a dedicated single-lane worker process heartbeating as `<host>:<lane>`."""
    norm_lane = str(lane or "").strip().lower()
    if norm_lane not in LANE_NAMES:
        print(f"ERROR: Unsupported lane '{lane}'. Expected one of {LANE_NAMES}.", file=sys.stderr)
        return 2

    if norm_lane == "print":
        return run_print_sniper_loop(
            host=host,
            poll_sec=poll_sec if poll_sec is not None else LANE_POLL_SEC["print"],
            once=once,
        )

    load_office_env(ROOT_DIR / ".env")
    client = _get_client()
    if client is None:
        print("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", file=sys.stderr)
        return 2

    effective_poll = float(poll_sec if poll_sec is not None else LANE_POLL_SEC[norm_lane])
    base_host = host.split(":", 1)[0]
    lane_host = f"{base_host}:{norm_lane}"
    browser_timeout_sec = get_browser_timeout_sec()

    # Clean up any stale rows previously owned by this exact lane_host
    now_restart = _now_iso()
    try:
        client.table("ops_jobs").update(
            {"status": "error", "finished_at": now_restart}
        ).eq("worker_host", lane_host).eq("status", "running").execute()
    except Exception as exc:
        print(f"[ops_worker:{lane_host}] startup ops_jobs cleanup skipped ({exc})", flush=True)
    try:
        client.table("ops_runs").update(
            {
                "status": "error",
                "current_step": "worker restarted",
                "error_summary": "Worker restarted",
                "finished_at": now_restart,
            }
        ).eq("runner_host", lane_host).eq("status", "running").execute()
    except Exception as exc:
        print(f"[ops_worker:{lane_host}] startup ops_runs cleanup skipped ({exc})", flush=True)

    run_planner = bool(enable_planner and lane_owns_planner(norm_lane) and not once)
    print(
        f"[ops_worker:{lane_host}] Started lane='{norm_lane}' "
        f"(poll={effective_poll:.1f}s, max_browsers={get_max_concurrent_browsers()}, "
        f"browser_timeout={browser_timeout_sec:.0f}s, planner={run_planner})",
        flush=True,
    )
    if run_planner:
        threading.Thread(
            target=_planner_loop,
            args=(base_host,),
            daemon=True,
            name=f"planner-{lane_host}",
        ).start()

    last_hb = 0.0
    last_reap = 0.0
    last_prune = 0.0
    last_ghost_reconcile = 0.0
    cur_poll = max(0.5, effective_poll)
    max_idle_poll = LANE_IDLE_MAX_POLL_SEC.get(norm_lane, 30.0)
    try:
        while not _STOP_REQUESTED and not _RELOAD_REQUESTED:
            now_t = time.time()
            if now_t - last_hb >= HEARTBEAT_INTERVAL_SEC or once:
                _upsert_heartbeat(
                    client,
                    lane_host,
                    status="idle",
                    active_job_id=None,
                    busy_profiles=probe_busy_profiles(),
                    lane=norm_lane,
                )
                last_hb = now_t

            if lane_owns_planner(norm_lane) and not once and now_t - last_reap >= 60.0:
                last_reap = now_t
                try:
                    reap_res = client.rpc("reap_stale_ops_jobs", {"p_stale_sec": 900}).execute()
                    reaped_cnt = int(reap_res.data or 0)
                    if reaped_cnt > 0:
                        with _LOG_LOCK:
                            print(f"[ops_worker:{lane_host}] Reaped {reaped_cnt} stale running job(s).", flush=True)
                except Exception as exc:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{lane_host}] reap_stale_ops_jobs skipped ({exc})", flush=True)

            if norm_lane == "background" and not once and now_t - last_prune >= 86400.0:
                last_prune = now_t
                pruned = prune_old_ops_runs(30)
                if pruned > 0:
                    with _LOG_LOCK:
                        print(f"[ops_worker:{lane_host}] Pruned {pruned} finished ops_runs row(s) >30d.", flush=True)

            if norm_lane == "background" and not once and now_t - last_ghost_reconcile >= 900.0:
                last_ghost_reconcile = now_t
                if _is_network_reachable():
                    try:
                        from ghost_batch_reconciler import reconcile_ghost_batches

                        gr = reconcile_ghost_batches(client)
                        if gr.get("ghosts"):
                            with _LOG_LOCK:
                                print(
                                    f"[ops_worker:{lane_host}] Ghost-batch reconciler: "
                                    f"checked={gr['checked']} ghosts={len(gr['ghosts'])} "
                                    f"enqueued={len(gr['enqueued'])} escalated={len(gr['escalated'])}",
                                    flush=True,
                                )
                    except Exception as gr_exc:
                        with _LOG_LOCK:
                            print(f"[ops_worker:{lane_host}] ghost_batch_reconciler skipped ({gr_exc})", flush=True)

            if not _is_network_reachable():
                log_key = f"net:{lane_host}"
                if now_t - _YIELD_LOG_LAST.get(log_key, 0.0) >= 30.0:
                    _YIELD_LOG_LAST[log_key] = now_t
                    with _LOG_LOCK:
                        print(
                            f"[ops_worker:{lane_host}] Outage gate open ({_NET_OK_CACHE.get('reason') or 'offline'}); "
                            "holding lane until OMS DNS/HTTPS recovers.",
                            flush=True,
                        )
                if once:
                    break
                time.sleep(max(2.0, effective_poll))
                continue

            claimed_pair: tuple[dict[str, Any], TrafficLease] | None = None
            try:
                claimed_pair = _claim_next_job_for_lane(client, lane_host, norm_lane)
                _SUPA_CLAIM_BACKOFF[lane_host] = 0
            except Exception as exc:
                with _LOG_LOCK:
                    print(f"[ops_worker:{lane_host}] claim error ({_fmt_supa_err(exc)})", flush=True)
                if _is_transient_supa_error(exc) and not once:
                    step = _SUPA_CLAIM_BACKOFF.get(lane_host, 0)
                    wait_s = _SUPA_BACKOFF_STEPS[min(step, len(_SUPA_BACKOFF_STEPS) - 1)]
                    _SUPA_CLAIM_BACKOFF[lane_host] = step + 1
                    time.sleep(wait_s)
                    continue

            if claimed_pair is not None:
                cur_poll = max(0.5, effective_poll)
                claimed, lease = claimed_pair
                job_id = int(claimed["id"])
                job_settled = False
                with _LOG_LOCK:
                    print(
                        f"[ops_worker:{lane_host}] Claimed job #{job_id} "
                        f"({claimed.get('type')}/{claimed.get('channel') or '-'}, prio={claimed.get('priority')}, "
                        f"slot={lease.browser_slot}, portals={lease.portals})",
                        flush=True,
                    )
                try:
                    _upsert_heartbeat(
                        client,
                        lane_host,
                        status="busy",
                        active_job_id=job_id,
                        busy_profiles=probe_busy_profiles(),
                        lane=norm_lane,
                    )
                    _execute_claimed_job(client, lane_host, claimed)
                    job_settled = True
                except Exception as exc:
                    with _LOG_LOCK:
                        print(
                            f"[ops_worker:{lane_host}] Unexpected error executing job #{job_id}: {exc}",
                            flush=True,
                        )
                finally:
                    if not job_settled:
                        now_err = _now_iso()
                        try:
                            client.table("ops_jobs").update(
                                {"status": "error", "finished_at": now_err}
                            ).eq("id", job_id).eq("status", "running").execute()
                        except Exception as upd_exc:
                            with _LOG_LOCK:
                                print(
                                    f"[ops_worker:{lane_host}] ERROR: failed marking job #{job_id} error: {upd_exc}",
                                    flush=True,
                                )
                        try:
                            client.table("ops_runs").update(
                                {
                                    "status": "error",
                                    "current_step": "interrupted",
                                    "error_summary": "Worker exited unexpectedly before job finished",
                                    "finished_at": now_err,
                                }
                            ).eq("job_id", job_id).eq("status", "running").execute()
                        except Exception:
                            pass
                    with _PROC_LOCK:
                        procs = list(_ACTIVE_PROCS)
                    for p in procs:
                        _terminate_proc_tree(p)
                    if lease is not None:
                        lease.release()
                    _upsert_heartbeat(
                        client,
                        lane_host,
                        status="idle",
                        active_job_id=None,
                        busy_profiles=probe_busy_profiles(),
                        lane=norm_lane,
                    )

                if once:
                    break
                continue

            if once:
                break
            time.sleep(cur_poll)
            cur_poll = min(max_idle_poll, round(cur_poll * 1.5, 2))
    finally:
        with _PROC_LOCK:
            procs = list(_ACTIVE_PROCS)
        for p in procs:
            _terminate_proc_tree(p)
        _upsert_heartbeat(
            client,
            lane_host,
            status="offline",
            active_job_id=None,
            busy_profiles=[],
            lane=norm_lane,
        )
        print(f"[ops_worker:{lane_host}] Stopped cleanly.", flush=True)
    return 0


def main() -> None:
    load_office_env(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Local Windows Supabase queue worker for eHomeKart Sales Pulse.")
    parser.add_argument("--host", default="", help="Override worker hostname (default: RUNNER_NAME / COMPUTERNAME)")
    parser.add_argument(
        "--lane",
        choices=LANE_NAMES,
        default="",
        help=(
            "Run as dedicated functional lane: print | orders | audit | "
            "sync_amazon | sync_flipkart | sync_firstcry | sync_oms | background"
        ),
    )
    parser.add_argument("--poll-interval", type=float, default=None, help="Poll interval in seconds")
    parser.add_argument("--once", action="store_true", help="Claim/run at most one iteration and exit")
    parser.add_argument("--no-planner", action="store_true", help="Disable scheduled slot planner ticks")
    parser.add_argument("--print-only", action="store_true", help="Alias for --lane print (zero-browser TSPL print lane)")
    args = parser.parse_args()
    host = _resolve_host(args.host)
    lane = "print" if args.print_only else str(args.lane or "").strip().lower()
    if lane:
        rc = run_lane_worker_loop(
            host=host,
            lane=lane,
            poll_sec=args.poll_interval,
            once=args.once,
            enable_planner=not args.no_planner,
        )
    else:
        rc = run_worker_loop(
            host=host,
            poll_sec=args.poll_interval if args.poll_interval is not None else 5.0,
            once=args.once,
            enable_planner=not args.no_planner,
        )
    sys.exit(rc)


if __name__ == "__main__":
    main()
