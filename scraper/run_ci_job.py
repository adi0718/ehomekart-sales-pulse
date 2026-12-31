"""
run_ci_job.py - Cross-platform (Windows office-pc & Linux ubuntu-latest) workflow dispatcher.
Replaces bash conditionals so GitHub Actions works identically on Windows and Linux.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import load_office_env, read_order_config, update_last_ran_slot
from ops_journal import _get_client, finish_run, start_run, step
from profile_lock import ProfileLock

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_LIVE_OPS_LOG_PATH = Path(
    r"G:\My Drive\STOCK MARKET TRADING\5% GROUP\CLAUDE APPS\ANTIGRAVITY-CLAUDE-EXCHANGE\EHOMEKART_SALES_PULSE_REVIEW\live_ops_log.txt"
)
_ENTRY_SEP = "\n=== ["
_FEED_MARKER = "--- ROLLING RUN FEED (NEWEST FIRST, MAX 30) ---"
_MAX_LOG_ENTRIES = 30
_MAX_LOG_BYTES = 120 * 1024
_RUN_RECORDS: list[dict[str, Any]] = []
CHILD_TIMEOUT_SEC = int(os.getenv("CHILD_TIMEOUT_SEC", "420") or "420")


def _run_py(script_name: str, args: list[str], *, timeout_sec: int | None = None) -> int:
    cmd = [sys.executable, str(SCRAPER_DIR / script_name), *args]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    cmd_str = " ".join(cmd)
    print("+", cmd_str, flush=True)

    t0 = time.time()
    eff_timeout = max(30, int(timeout_sec if timeout_sec is not None else CHILD_TIMEOUT_SEC))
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
    )

    def _drain_stdout() -> None:
        if proc.stdout is None:
            return
        for raw_line in proc.stdout:
            try:
                sys.stdout.write(raw_line)
                sys.stdout.flush()
            except UnicodeEncodeError:
                sys.stdout.write(raw_line.encode("ascii", errors="replace").decode("ascii"))
                sys.stdout.flush()
            stripped = raw_line.rstrip("\r\n")
            if stripped.strip():
                tail_buf.append(stripped)

    reader_t = threading.Thread(target=_drain_stdout, daemon=True)
    reader_t.start()
    try:
        rc = proc.wait(timeout=eff_timeout)
    except subprocess.TimeoutExpired:
        print(f"TIMEOUT: {script_name} exceeded {eff_timeout}s; terminating child process.", flush=True)
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        tail_buf.append(f"TIMEOUT: {script_name} killed after {eff_timeout}s")
        rc = 124
    reader_t.join(timeout=3.0)
    _RUN_RECORDS.append(
        {
            "script": script_name,
            "cmd": cmd_str,
            "rc": rc,
            "duration": round(time.time() - t0, 1),
            "tail": list(tail_buf)[-35:],
        }
    )
    return rc


def _format_dir_files(dir_path: Path) -> str:
    if not dir_path.exists():
        return "  (folder missing)"
    items = sorted([p for p in dir_path.iterdir() if p.is_file()], key=lambda p: p.name.lower())
    if not items:
        return "  (empty)"
    lines = []
    for p in items[:30]:
        sz = p.stat().st_size
        sz_str = f"{sz / 1024:.1f} KB" if sz >= 1024 else f"{sz} B"
        lines.append(f"  - {p.name} ({sz_str})")
    if len(items) > 30:
        lines.append(f"  ... (+{len(items) - 30} more)")
    return "\n".join(lines)


def _write_live_ops_log(job_name: str, rc: int, duration_sec: float) -> None:
    """Non-blocking atomic mirror of latest operational runs to Google Drive review folder."""
    try:
        ran_orders = any(
            r.get("script") in ("sellerflex_pick_bot.py", "oms_process_orders.py") for r in _RUN_RECORDS
        )
        # Skip routine green oms_sync runs (keep errors and any run that triggered scheduled order processing)
        if job_name == "oms_sync" and rc == 0 and not ran_orders:
            return

        # Collect all available Google Drive mirror targets (review folder + mounted DAILY_PACKING_SLIPS)
        target_paths: list[Path] = []
        seen_resolved: set[str] = set()
        env_target = os.getenv("LIVE_OPS_LOG_PATH", "").strip()
        primary_path = Path(env_target) if env_target else DEFAULT_LIVE_OPS_LOG_PATH
        if primary_path.parent.exists():
            key = str(primary_path.resolve()).lower()
            seen_resolved.add(key)
            target_paths.append(primary_path)

        try:
            from drive_docs import get_daily_slips_root_with_status

            slips_root, is_mounted = get_daily_slips_root_with_status()
            if is_mounted and slips_root.exists():
                slips_log = slips_root / "live_ops_log.txt"
                key = str(slips_log.resolve()).lower()
                if key not in seen_resolved:
                    seen_resolved.add(key)
                    target_paths.append(slips_log)
        except Exception:
            pass

        if not target_paths:
            return

        now_dt = datetime.now(IST)
        host = os.getenv("RUNNER_NAME", "").strip() or socket.gethostname()
        day_str = now_dt.strftime("%Y-%m-%d")

        # Build live header snapshot
        cfg_summary = ""
        try:
            cfg = read_order_config()
            last_ran = cfg.get("last_ran_slots") or {}
            kpi = cfg.get("kpi_snapshot") or {}
            sf_kpi = kpi.get("sellerflex") or {}
            oms_kpi = kpi.get("oms_new") or {}
            cfg_summary = (
                f"last_ran_slots : {last_ran}\n"
                f"SellerFlex KPI : today={sf_kpi.get('today', 0)}, tmr={sf_kpi.get('tomorrow', 0)}, "
                f"future={sf_kpi.get('future', 0)}, total={sf_kpi.get('total', 0)} "
                f"(last_act={sf_kpi.get('last_activated_count', 0)})\n"
                f"OMSGuru New KPI: "
                + ", ".join(
                    f"{k}={(oms_kpi.get(k) or {}).get('total', 0)}"
                    for k in ("flex", "df", "fc", "flipkart")
                )
            )
        except Exception as cfg_exc:
            cfg_summary = f"Config/KPI read note: {cfg_exc}"

        drive_listing = ""
        try:
            from drive_docs import ensure_day_layout

            layout = ensure_day_layout(date_ist=day_str)
            drive_listing = (
                f"TO_PRINT ({layout['to_print']}):\n{_format_dir_files(layout['to_print'])}\n"
                f"PRINTED  ({layout['printed']}):\n{_format_dir_files(layout['printed'])}"
            )
        except Exception as drv_exc:
            drive_listing = f"Drive layout read note: {drv_exc}"

        header_block = (
            f"=== eHomeKart Sales Pulse Live Ops Log ===\n"
            f"Last Updated (IST): {now_dt.strftime('%Y-%m-%d %H:%M:%S IST')}\n"
            f"Runner Hostname   : {host}\n"
            f"{cfg_summary}\n"
            f"{drive_listing}\n\n"
            f"{_FEED_MARKER}\n"
        )

        # Build current run entry
        entry_lines = [
            f"=== [{now_dt.strftime('%Y-%m-%d %H:%M:%S IST')}] job={job_name} host={host} rc={rc} duration={duration_sec:.1f}s ==="
        ]
        if _RUN_RECORDS:
            for rec in _RUN_RECORDS:
                entry_lines.append(f"$ {rec['cmd']}  [rc={rec['rc']}, {rec['duration']}s]")
                for ln in rec["tail"]:
                    entry_lines.append(f"  {ln}")
        else:
            entry_lines.append("  (skipped — no due slot / no child scripts executed)")
        new_entry = "\n".join(entry_lines).strip()

        has_work = bool(_RUN_RECORDS) or rc != 0
        with ProfileLock("live_ops_log", timeout_sec=15.0):
            for log_path in target_paths:
                try:
                    existing_entries: list[str] = []
                    if log_path.exists():
                        prev_raw = log_path.read_text(encoding="utf-8", errors="replace")
                        if _FEED_MARKER in prev_raw:
                            feed_body = prev_raw.split(_FEED_MARKER, 1)[1].strip()
                        else:
                            feed_body = prev_raw.strip()
                        if feed_body:
                            chunks = feed_body.split(_ENTRY_SEP)
                            for idx, ch in enumerate(chunks):
                                part = ch.strip()
                                if not part:
                                    continue
                                if idx > 0 or not part.startswith("=== ["):
                                    part = "=== [" + part.lstrip("= [")
                                existing_entries.append(part)

                    all_entries = (
                        [new_entry] + existing_entries[: _MAX_LOG_ENTRIES - 1]
                        if has_work
                        else existing_entries[:_MAX_LOG_ENTRIES]
                    )
                    kept_entries: list[str] = []
                    header_bytes = len(header_block.encode("utf-8", errors="replace"))
                    used_bytes = header_bytes
                    for ent in all_entries:
                        ent_block = ent + "\n\n"
                        ent_bytes = len(ent_block.encode("utf-8", errors="replace"))
                        if kept_entries and used_bytes + ent_bytes > _MAX_LOG_BYTES:
                            break
                        kept_entries.append(ent)
                        used_bytes += ent_bytes

                    final_text = header_block + "\n" + "\n\n".join(kept_entries).rstrip() + "\n"
                    tmp_path = log_path.with_name(f".{log_path.name}.{os.getpid()}.tmp")
                    tmp_path.write_text(final_text, encoding="utf-8", errors="replace")
                    os.replace(tmp_path, log_path)
                except Exception as target_exc:
                    print(f"Note: could not mirror live_ops_log to {log_path} ({target_exc})")
    except Exception as exc:
        print(f"Note: live_ops_log mirror skipped ({exc})")


def _cleanup_temp_files() -> None:
    targets = [
        SCRAPER_DIR / "oms_session.json",
        SCRAPER_DIR / "amazon_session.json",
        SCRAPER_DIR / "flipkart_session.json",
        SCRAPER_DIR / "_tmp_ads_session.json",
        SCRAPER_DIR / "_tmp_sc_session.json",
        SCRAPER_DIR / "_tmp_oms_session.json",
        SCRAPER_DIR / "_tmp_oms_process_session.json",
        SCRAPER_DIR / "_tmp_flipkart_session.json",
        SCRAPER_DIR / "_tmp_sellerflex_session.json",
    ]
    for p in targets:
        try:
            if p.exists():
                p.unlink()
        except Exception:
            pass


def _log_sync_failure_throttled(summary: str, *, action: str = "Sync Failed") -> None:
    try:
        from supabase import create_client

        url = os.getenv("SUPABASE_URL", "").strip()
        key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        if not url or not key:
            return
        c = create_client(url, key)
        latest = (
            c.table("ads_budget_logs")
            .select("id,mode,status,run_at")
            .eq("mode", "oms_alert")
            .order("id", desc=True)
            .limit(1)
            .execute()
            .data
        )
        if latest and latest[0].get("status") == "error":
            dt_prev = datetime.fromisoformat(str(latest[0]["run_at"]).replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - dt_prev < timedelta(hours=2):
                return
        ist = datetime.now(IST)
        c.table("ads_budget_logs").insert(
            {
                "run_at": datetime.now(timezone.utc).isoformat(),
                "run_date_ist": ist.strftime("%Y-%m-%d"),
                "account_name": "OMSGuru",
                "mode": "oms_alert",
                "rule_label": "OMSGuru Sync Alert",
                "budget_action": action,
                "campaigns_count": 0,
                "status": "error",
                "message": summary[:450],
                "dry_run": False,
            }
        ).execute()
        try:
            from notify_ntfy import send_ntfy_card

            send_ntfy_card(
                title=f"Sales Sync Alert: {action}",
                subtitle="Background sync failure",
                status="error",
                metrics=[("Status", "ERROR")],
                rows=[("Detail", summary[:180], "Check GitHub Actions")],
                footer="Throttled to max once per 2 hours",
                click_url="https://ehomekart-sales-pulse.vercel.app/",
                priority="high",
            )
        except Exception:
            pass
    except Exception as exc:
        print(f"Note: could not log sync alert ({exc})")


def _log_oms_expiry_throttled() -> None:
    _log_sync_failure_throttled(
        "OMSGuru session expired — open Phone Re-Login -> OMSGuru to sign in.",
        action="Session Expired",
    )


def job_sellerflex() -> int:
    try:
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()
        is_sched = ev_name == "schedule"
        dry_run = True if is_sched else (os.getenv("INPUT_DRY_RUN", "true").strip().lower() != "false")
        dates_arg = "today,tomorrow,future" if is_sched else (os.getenv("INPUT_DATES", "today").strip() or "today")
        future_date = "" if is_sched else os.getenv("INPUT_FUTURE_DATE", "").strip()
        include_prepull = os.getenv("INPUT_INCLUDE_PREPULL", "false").strip().lower() == "true"

        args: list[str] = ["--dates", dates_arg]
        if dry_run:
            args.append("--dry-run")
        if future_date:
            args.extend(["--future-date", future_date])
        if include_prepull:
            args.append("--include-prepull")
        return _run_py("sellerflex_pick_bot.py", args)
    finally:
        _cleanup_temp_files()


def job_ads() -> int:
    try:
        allow_fallback = os.getenv("INPUT_ALLOW_FALLBACK", "false").strip().lower() == "true"
        if not allow_fallback:
            print("[REFUSED] GitHub Ads fallback requires allow_fallback=true (local ops_worker owns Ads runs).")
            return 1

        try:
            c = _get_client()
            if c is not None:
                active = (
                    c.table("ops_jobs")
                    .select("id,status,worker_host,channel")
                    .eq("type", "ads")
                    .in_("channel", ["ads", "amazon_ads"])
                    .in_("status", ["queued", "running"])
                    .limit(1)
                    .execute()
                    .data
                    or []
                )
                if active:
                    print(f"[REFUSED] Active ops_jobs Ads row already exists ({active[0]}); refusing CI Ads run.")
                    return 1
        except Exception as exc:
            print(f"[WARN] Could not check ops_jobs for active Ads job ({exc})")

        mode = os.getenv("INPUT_MODE", "auto").strip() or "auto"
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()
        dry_run = os.getenv("INPUT_DRY_RUN", "false").strip().lower() == "true"

        if mode == "reset" and ev_name != "workflow_dispatch":
            mode = "auto"

        ad_types = "portfolios" if mode == "portfolio" else "all"
        eff_mode = "boost" if mode == "portfolio" else mode

        args = [
            "--mode", eff_mode,
            "--profile", "both",
            "--ad-types", ad_types,
            "--max-daily-budget", "5000",
        ]
        if eff_mode == "reset" and ev_name == "workflow_dispatch":
            args.append("--force-reset")
        if dry_run:
            args.append("--record-log")
        else:
            args.append("--apply")

        rc = _run_py("ads_bot_api.py", args)
        if rc == 0 and not dry_run:
            sc_rc = _run_py("sync_amazon_sc.py", ["--days", "3", "--max-orders", "500"])
            if sc_rc != 0:
                print(f"[WARN] Seller Central sync exited with {sc_rc} (non-fatal)")
        return rc
    finally:
        _cleanup_temp_files()


def job_oms() -> int:
    jr = start_run("sync", channel="OMSGuru + Flipkart", initial_step="queued")
    try:
        input_days = os.getenv("INPUT_DAYS", "").strip()
        schedule_expr = os.getenv("GITHUB_SCHEDULE", "").strip()
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()

        if input_days:
            days = input_days
        elif schedule_expr in ("0 20,22,0,2 * * *", "7 20,22,0,2 * * *"):
            days = "7"
        else:
            days = "1"

        # Piggyback on reliable 5-min cron-job.org oms_sync ticks when not manually overridden with days
        sched_rc = 0
        if not input_days:
            sched_rc = _run_scheduled_order_cycle(quiet_if_none=True)

        step(jr, "syncing OMSGuru", {"days": days})
        oms_rc = _run_py("sync_oms.py", ["--days", days, "--scan-counts"])
        if oms_rc != 0:
            print(f"[WARN] OMSGuru sync failed (exit {oms_rc}); Flipkart sync will still run.")
            if oms_rc == 2:
                _log_oms_expiry_throttled()

        sc_rc = 0
        if ev_name == "workflow_dispatch":
            step(jr, "syncing Seller Central")
            sc_rc = _run_py("sync_amazon_sc.py", ["--days", "3", "--max-orders", "500"])
            if sc_rc != 0:
                print(f"[WARN] Manual Seller Central sync exited with {sc_rc}")

        step(jr, "syncing Flipkart", {"oms_rc": oms_rc, "sc_rc": sc_rc})
        fk_rc = _run_py("sync_flipkart.py", [])
        if fk_rc != 0:
            print(f"[WARN] Flipkart sync exited with {fk_rc}")

        failed_parts: list[str] = []
        if oms_rc != 0:
            failed_parts.append(f"OMSGuru (exit {oms_rc})")
        if fk_rc != 0:
            failed_parts.append(f"Flipkart (exit {fk_rc})")
        if failed_parts:
            summary = f"Sync failed for: {', '.join(failed_parts)}"
            _log_sync_failure_throttled(summary)
            finish_run(jr, status="error", current_step="sync failed", error_summary=summary)
            return 1
        finish_run(jr, status="ok" if sched_rc == 0 else "partial", current_step="synced portals")
        return sched_rc
    except Exception as exc:
        finish_run(jr, status="error", current_step="sync crashed", error_summary=str(exc)[:400])
        raise
    finally:
        _cleanup_temp_files()


def _dates_dict_to_arg(dates_dict: dict | None) -> tuple[str, str]:
    d = dates_dict or {}
    parts = [k for k in ("today", "tomorrow", "future") if d.get(k)]
    if not parts:
        parts = ["today"]
    return ",".join(parts), str(d.get("future_date") or "").strip()


def _find_due_prepick_slots(cfg: dict, now_dt: datetime) -> list[tuple[str, str, str]]:
    """Return [(slot_hhmm, dates_arg, future_date)] when Amazon Flex fulfillment is ~10 mins away (T-15m..T-1m)."""
    due: list[tuple[str, str, str]] = []
    ch = (cfg.get("channels") or {}).get("flex") or {}
    if not ch.get("enabled", True):
        return due
    today_str = now_dt.strftime("%Y-%m-%d")
    last_ran = cfg.get("last_ran_slots") or {}
    dates_arg, future_date = _dates_dict_to_arg(ch.get("dates"))
    for hhmm in ch.get("times") or []:
        try:
            hh, mm = [int(x) for x in str(hhmm).strip().split(":")]
            slot_dt = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
        except Exception:
            continue
        mins_before = (slot_dt - now_dt).total_seconds() / 60.0
        slot_token = f"{today_str} {hh:02d}:{mm:02d}"
        if 1.0 <= mins_before <= 15.0 and last_ran.get("flex_prepick") != slot_token:
            due.append((f"{hh:02d}:{mm:02d}", dates_arg, future_date))
            break
    return due


def _run_sellerflex_prepick(dates_arg: str, future_date: str) -> int:
    sf_args = ["--dates", dates_arg]
    if future_date:
        sf_args.extend(["--future-date", future_date])
    return _run_py("sellerflex_pick_bot.py", sf_args)


def _find_due_channels(cfg: dict, now_dt: datetime) -> list[tuple[str, str, str, str]]:
    """Return [(channel_key, slot_hhmm, dates_arg, future_date)] due within a 20m catch-up window."""
    due: list[tuple[str, str, str, str]] = []
    today_str = now_dt.strftime("%Y-%m-%d")
    last_ran = cfg.get("last_ran_slots") or {}
    channels_cfg = cfg.get("channels") or {}

    for ch_key in ("flex", "fc", "df", "flipkart"):
        ch = channels_cfg.get(ch_key) or {}
        if not ch.get("enabled", True):
            continue
        times = ch.get("times") or []
        dates_arg, future_date = _dates_dict_to_arg(ch.get("dates"))
        for hhmm in times:
            try:
                hh, mm = [int(x) for x in str(hhmm).strip().split(":")]
                slot_dt = now_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
            except Exception:
                continue
            diff_sec = (now_dt - slot_dt).total_seconds()
            slot_token = f"{today_str} {hh:02d}:{mm:02d}"
            if 0 <= diff_sec <= 20 * 60 and last_ran.get(ch_key) != slot_token:
                due.append((ch_key, f"{hh:02d}:{mm:02d}", dates_arg, future_date))
                break
    return due


def _run_scheduled_order_cycle(*, quiet_if_none: bool = False) -> int:
    """Check due T-10m Flex prepick, bounded pending-sync Flex retry, & channel slots under ProfileLock."""
    ist = datetime.now(IST)
    cfg = read_order_config()
    prepick_due = _find_due_prepick_slots(cfg, ist)
    due = _find_due_channels(cfg, ist)
    pending_sync_raw = str((cfg.get("last_ran_slots") or {}).get("flex_pending_sync") or "").strip()
    if not prepick_due and not due and not pending_sync_raw:
        if not quiet_if_none:
            print(f"No pre-pick (T-10m) or channel slot due near {ist.strftime('%H:%M IST')}. Skipping cleanly (<1s).")
        return 0

    try:
        sched_lock = ProfileLock("order_scheduler", timeout_sec=0)
        sched_lock.acquire()
    except TimeoutError:
        print("Order scheduler already running on sibling runner; skipping duplicate slot execution.")
        return 0

    try:
        # Re-read config after acquiring lock so we don't repeat a slot just completed by sibling runner
        ist = datetime.now(IST)
        cfg = read_order_config()
        last_ran = dict(cfg.get("last_ran_slots") or {})
        today_str = ist.strftime("%Y-%m-%d")
        overall_rc = 0

        # Step 0: Bounded 90-min catch-up check for previously activated Seller Flex picklists not yet in OMSGuru
        pending_sync_raw = str(last_ran.get("flex_pending_sync") or "").strip()
        if pending_sync_raw:
            parts = pending_sync_raw.split("|")
            pend_token = parts[0] if len(parts) >= 1 else ""
            pend_ts = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else int(time.time())
            pend_cnt = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 1
            age_sec = max(0, int(time.time()) - pend_ts)
            if last_ran.get("flex") == pend_token and pend_token:
                last_ran["flex_pending_sync"] = ""
                update_last_ran_slot({"flex_pending_sync": ""})
            elif age_sec > 90 * 60 or not pend_token.startswith(today_str):
                print(f"[TIMEOUT] Flex pending sync '{pend_token}' ({pend_cnt} ord) exceeded 90m; clearing and alerting.")
                last_ran["flex_pending_sync"] = ""
                update_last_ran_slot({"flex_pending_sync": ""})
                try:
                    from notify_ntfy import send_ntfy_card

                    send_ntfy_card(
                        title="Flex Picklist Sync Timeout (90m)",
                        subtitle=f"Slot {pend_token} • {pend_cnt} activated order(s)",
                        status="error",
                        metrics=[("Slot", pend_token), ("Activated", str(pend_cnt))],
                        rows=[("Issue", "OMSGuru", "Picklist never appeared on OMSGuru within 90m")],
                        footer="Open OMSGuru & Seller Flex manually to verify",
                        click_url="https://ehomekart-sales-pulse.vercel.app/",
                        priority="high",
                    )
                except Exception:
                    pass
            else:
                flex_dates_arg, flex_future = _dates_dict_to_arg(((cfg.get("channels") or {}).get("flex") or {}).get("dates"))
                print(f"[Flex Pending Sync] Fast non-blocking check for {pend_token} ({pend_cnt} ord, age={age_sec // 60}m/90m)...")
                chk_args = ["--channel", "flex", "--dates", flex_dates_arg, "--wait-seconds", "0", "--expect-batches"]
                if flex_future:
                    chk_args.extend(["--future-date", flex_future])
                chk_rc = _run_py("oms_process_orders.py", chk_args)
                if chk_rc == 0:
                    last_ran["flex"] = pend_token
                    last_ran["flex_pending_sync"] = ""
                    update_last_ran_slot({"flex": pend_token, "flex_pending_sync": ""})
                elif chk_rc != 3:
                    overall_rc = chk_rc

        prepick_due = _find_due_prepick_slots(cfg, ist)
        due = _find_due_channels(cfg, ist)

        # Phase 1: Activate Seller Flex picklist FIRST (~20s) so OMSGuru sync starts immediately in background.
        sf_activated_slots: dict[str, tuple[float, int]] = {}  # slot_token -> (activation ts, act_cnt)
        flex_due_item = next((item for item in due if item[0] == "flex"), None)

        for slot_hhmm, dates_arg, future_date in prepick_due:
            print(f"T-10m Pre-Pick due for Flex {slot_hhmm} IST (dates={dates_arg}) — creating Seller Flex picklist...")
            sf_rc = _run_sellerflex_prepick(dates_arg, future_date)
            if sf_rc == 0:
                prepick_token = f"{today_str} {slot_hhmm}"
                last_ran["flex_prepick"] = prepick_token
                cfg_after = read_order_config()
                act_cnt = int(((cfg_after.get("kpi_snapshot") or {}).get("sellerflex") or {}).get("last_activated_count") or 0)
                slot_patch: dict[str, str] = {"flex_prepick": prepick_token}
                if act_cnt > 0:
                    pending_val = f"{prepick_token}|{int(time.time())}|{act_cnt}"
                    last_ran["flex_pending_sync"] = pending_val
                    slot_patch["flex_pending_sync"] = pending_val
                    sf_activated_slots[prepick_token] = (time.time(), act_cnt)
                update_last_ran_slot(slot_patch)
            else:
                overall_rc = sf_rc

        if flex_due_item:
            _, flex_hhmm, _, _ = flex_due_item
            flex_token = f"{today_str} {flex_hhmm}"
            if last_ran.get("flex_prepick") != flex_token and flex_token not in sf_activated_slots:
                print(f"On-time Flex auto-prepick for {flex_hhmm} IST — activating Seller Flex before other channels...")
                sf_dates_arg, sf_future_date = _dates_dict_to_arg(
                    cfg.get("sellerflex_dates") or ((cfg.get("channels") or {}).get("flex") or {}).get("dates")
                )
                sf_rc = _run_sellerflex_prepick(sf_dates_arg, sf_future_date)
                if sf_rc == 0:
                    last_ran["flex_prepick"] = flex_token
                    cfg_after = read_order_config()
                    act_cnt = int(((cfg_after.get("kpi_snapshot") or {}).get("sellerflex") or {}).get("last_activated_count") or 0)
                    slot_patch = {"flex_prepick": flex_token}
                    if act_cnt > 0:
                        pending_val = f"{flex_token}|{int(time.time())}|{act_cnt}"
                        last_ran["flex_pending_sync"] = pending_val
                        slot_patch["flex_pending_sync"] = pending_val
                        sf_activated_slots[flex_token] = (time.time(), act_cnt)
                    update_last_ran_slot(slot_patch)
                else:
                    overall_rc = sf_rc
                    print(f"[WARN] On-time Seller Flex activation exited {sf_rc}; continuing ready channels first.")

        # Phase 2: Process all due ready channels (fc, df, flipkart) WITHOUT waiting on Seller Flex -> OMSGuru sync!
        now_phase2 = datetime.now(IST)
        due_phase2 = _find_due_channels(read_order_config(), now_phase2)
        for ch_key, slot_hhmm, dates_arg, future_date in due_phase2:
            if ch_key == "flex":
                continue
            slot_token = f"{today_str} {slot_hhmm}"
            if last_ran.get(ch_key) == slot_token:
                continue
            print(f"Scheduled slot due (non-blocking): {ch_key} @ {slot_hhmm} IST (dates={dates_arg})")
            oms_args = ["--channel", ch_key, "--dates", dates_arg]
            if future_date:
                oms_args.extend(["--future-date", future_date])
            rc = _run_py("oms_process_orders.py", oms_args)
            if rc == 0:
                last_ran[ch_key] = slot_token
                update_last_ran_slot({ch_key: slot_token})
            else:
                overall_rc = rc

        # Phase 3: Now check & wait for Amazon Flex picklists in OMSGuru (using elapsed Phase-2 time as free head start).
        for slot_hhmm, dates_arg, future_date in prepick_due:
            prepick_token = f"{today_str} {slot_hhmm}"
            if prepick_token in sf_activated_slots and last_ran.get("flex") != prepick_token:
                act_ts, _ = sf_activated_slots[prepick_token]
                elapsed = int(time.time() - act_ts)
                wait_rem = max(90, 420 - elapsed)
                print(f"Checking OMSGuru for pre-picked Flex {slot_hhmm} (wait={wait_rem}s, elapsed={elapsed}s)...")
                oms_args = [
                    "--channel", "flex", "--dates", dates_arg,
                    "--wait-seconds", str(wait_rem), "--refresh-sf", "--expect-batches",
                ]
                if future_date:
                    oms_args.extend(["--future-date", future_date])
                oms_rc = _run_py("oms_process_orders.py", oms_args)
                if oms_rc == 0:
                    last_ran["flex"] = prepick_token
                    last_ran["flex_pending_sync"] = ""
                    update_last_ran_slot({"flex": prepick_token, "flex_pending_sync": ""})
                elif oms_rc != 3:
                    overall_rc = oms_rc

        if flex_due_item:
            _, slot_hhmm, dates_arg, future_date = flex_due_item
            slot_token = f"{today_str} {slot_hhmm}"
            if last_ran.get("flex") != slot_token:
                has_activated = slot_token in sf_activated_slots or str(last_ran.get("flex_pending_sync") or "").startswith(f"{slot_token}|")
                if slot_token in sf_activated_slots:
                    act_ts, _ = sf_activated_slots[slot_token]
                    elapsed = int(time.time() - act_ts)
                    wait_sec = str(max(90, 420 - elapsed))
                else:
                    wait_sec = "90"
                print(f"Scheduled slot due: flex @ {slot_hhmm} IST (dates={dates_arg}, wait={wait_sec}s, expect_batches={has_activated})")
                oms_args = ["--channel", "flex", "--dates", dates_arg, "--wait-seconds", wait_sec, "--refresh-sf"]
                if has_activated:
                    oms_args.append("--expect-batches")
                if future_date:
                    oms_args.extend(["--future-date", future_date])
                rc = _run_py("oms_process_orders.py", oms_args)
                if rc == 0:
                    last_ran["flex"] = slot_token
                    if str(last_ran.get("flex_pending_sync") or "").startswith(f"{slot_token}|"):
                        last_ran["flex_pending_sync"] = ""
                        update_last_ran_slot({"flex": slot_token, "flex_pending_sync": ""})
                    else:
                        update_last_ran_slot({"flex": slot_token})
                elif rc != 3:
                    overall_rc = rc

        try:
            from drive_docs import rebuild_daily_merged_pdfs

            catchup = rebuild_daily_merged_pdfs(date_ist=today_str)
            if catchup.get("emitted_files"):
                print(
                    f"[TO_PRINT Catch-Up] Emitted {len(catchup['emitted_files'])} delta file(s) "
                    f"(+{catchup.get('label_pages', 0)} lbl, +{catchup.get('invoice_pages', 0)} inv)"
                )
        except Exception as cu_exc:
            print(f"[WARN] TO_PRINT catch-up check note: {cu_exc}")

        return overall_rc
    finally:
        sched_lock.release()


def job_oms_process() -> int:
    try:
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()
        scan_only = os.getenv("INPUT_SCAN_ONLY", "false").strip().lower() == "true"
        run_scheduler = os.getenv("INPUT_RUN_SCHEDULER", "false").strip().lower() == "true"

        if scan_only:
            sf_rc = _run_py("sellerflex_pick_bot.py", ["--dry-run", "--dates", "today,tomorrow,future"])
            oms_rc = _run_py("oms_process_orders.py", ["--scan-counts"])
            return oms_rc if oms_rc != 0 else sf_rc

        if ev_name == "schedule" or run_scheduler:
            return _run_scheduled_order_cycle(quiet_if_none=False)

        # Manual override execution from Web/Phone UI or GitHub workflow_dispatch
        dry_run = os.getenv("INPUT_DRY_RUN", "false").strip().lower() == "true"
        batch_id = os.getenv("INPUT_BATCH_ID", "").strip()
        channel = os.getenv("INPUT_CHANNEL", "flex").strip() or "flex"
        dates_arg = os.getenv("INPUT_DATES", "today,tomorrow").strip() or "today,tomorrow"
        future_date = os.getenv("INPUT_FUTURE_DATE", "").strip()

        oms_args = ["--channel", channel, "--dates", dates_arg]
        if batch_id:
            oms_args.extend(["--batch-id", batch_id])
        if future_date:
            oms_args.extend(["--future-date", future_date])
        if dry_run:
            oms_args.append("--dry-run")

        return _run_py("oms_process_orders.py", oms_args)
    finally:
        _cleanup_temp_files()


def main() -> None:
    load_office_env(ROOT_DIR / ".env")
    if len(sys.argv) < 2 or sys.argv[1] not in ("sellerflex", "ads", "oms", "oms_process"):
        print("Usage: python scraper/run_ci_job.py [sellerflex|ads|oms|oms_process]")
        sys.exit(2)
    job = sys.argv[1]
    job_label_map = {
        "sellerflex": "sellerflex_pick",
        "ads": "ads_budget",
        "oms": "oms_sync",
        "oms_process": "oms_process",
    }
    job_label = job_label_map[job]
    _RUN_RECORDS.clear()
    t0 = time.time()
    rc = 1
    try:
        if job == "sellerflex":
            rc = job_sellerflex()
        elif job == "ads":
            rc = job_ads()
        elif job == "oms_process":
            rc = job_oms_process()
        else:
            rc = job_oms()
    except Exception as exc:
        import traceback

        _RUN_RECORDS.append(
            {
                "script": "run_ci_job.py",
                "cmd": f"run_ci_job.py {job}",
                "rc": 1,
                "duration": round(time.time() - t0, 1),
                "tail": traceback.format_exc().splitlines()[-35:],
            }
        )
        print(f"UNHANDLED_CI_JOB_ERROR ({job}): {exc}", file=sys.stderr)
        rc = 1
    finally:
        _write_live_ops_log(job_label, rc, time.time() - t0)
    sys.exit(rc)


if __name__ == "__main__":
    main()
