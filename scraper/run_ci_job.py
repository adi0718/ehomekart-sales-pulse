"""
run_ci_job.py - Cross-platform (Windows office-pc & Linux ubuntu-latest) workflow dispatcher.
Replaces bash conditionals so GitHub Actions works identically on Windows and Linux.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import load_office_env, read_order_config, update_last_ran_slot


def _run_py(script_name: str, args: list[str]) -> int:
    cmd = [sys.executable, str(SCRAPER_DIR / script_name), *args]
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    print("+", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR), env=env)
    return proc.returncode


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


def _log_oms_expiry_throttled() -> None:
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
        ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        c.table("ads_budget_logs").insert(
            {
                "run_at": datetime.now(timezone.utc).isoformat(),
                "run_date_ist": ist.strftime("%Y-%m-%d"),
                "account_name": "OMSGuru",
                "mode": "oms_alert",
                "rule_label": "OMSGuru Sync Alert",
                "budget_action": "Session Expired",
                "campaigns_count": 0,
                "status": "error",
                "message": "OMSGuru session expired — open Phone Re-Login -> OMSGuru to sign in.",
                "dry_run": False,
            }
        ).execute()
    except Exception as exc:
        print(f"Note: could not log OMSGuru alert ({exc})")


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
        mode = os.getenv("INPUT_MODE", "auto").strip() or "auto"
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()
        dry_run = os.getenv("INPUT_DRY_RUN", "false").strip().lower() == "true"

        if mode == "reset" and ev_name != "workflow_dispatch":
            mode = "auto"

        args = ["--mode", mode]
        if dry_run:
            args.append("--dry-run")
        if mode in ("auto", "boost"):
            args.append("--with-portfolio-if-due")

        rc = _run_py("ads_budget_bot.py", args)
        if rc == 0 and not dry_run:
            sc_rc = _run_py("sync_amazon_sc.py", ["--days", "3", "--max-orders", "200"])
            if sc_rc != 0:
                print(f"[WARN] Seller Central sync exited with {sc_rc} (non-fatal)")
        return rc
    finally:
        _cleanup_temp_files()


def job_oms() -> int:
    try:
        input_days = os.getenv("INPUT_DAYS", "").strip()
        schedule_expr = os.getenv("GITHUB_SCHEDULE", "").strip()
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()

        if input_days:
            days = input_days
        elif schedule_expr == "0 20,22,0,2 * * *":
            days = "7"
        else:
            days = "1"

        oms_rc = _run_py("sync_oms.py", ["--days", days, "--scan-counts"])
        if oms_rc != 0:
            print(f"[WARN] OMSGuru sync failed (exit {oms_rc}); Flipkart sync will still run.")
            if oms_rc == 2:
                _log_oms_expiry_throttled()

        if ev_name == "workflow_dispatch":
            sc_rc = _run_py("sync_amazon_sc.py", ["--days", "3", "--max-orders", "200"])
            if sc_rc != 0:
                print(f"[WARN] Manual Seller Central sync exited with {sc_rc}")

        fk_rc = _run_py("sync_flipkart.py", [])
        if fk_rc != 0:
            print(f"[WARN] Flipkart sync exited with {fk_rc}")

        # Keep job green if at least one marketplace succeeded
        if oms_rc != 0 and fk_rc != 0:
            return 1
        return 0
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


def job_oms_process() -> int:
    try:
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()
        scan_only = os.getenv("INPUT_SCAN_ONLY", "false").strip().lower() == "true"

        if scan_only:
            sf_rc = _run_py("sellerflex_pick_bot.py", ["--dry-run", "--dates", "today,tomorrow,future"])
            oms_rc = _run_py("oms_process_orders.py", ["--scan-counts"])
            return oms_rc if oms_rc != 0 else sf_rc

        if ev_name == "schedule":
            ist = datetime.now(timezone(timedelta(hours=5, minutes=30)))
            cfg = read_order_config()
            prepick_due = _find_due_prepick_slots(cfg, ist)
            due = _find_due_channels(cfg, ist)
            if not prepick_due and not due:
                print(f"No pre-pick (T-10m) or channel slot due near {ist.strftime('%H:%M IST')}. Skipping cleanly (<1s).")
                return 0

            overall_rc = 0
            completed_updates: dict[str, str] = {}
            last_ran = dict(cfg.get("last_ran_slots") or {})
            today_str = ist.strftime("%Y-%m-%d")

            for slot_hhmm, dates_arg, future_date in prepick_due:
                print(f"T-10m Pre-Pick due for Flex {slot_hhmm} IST (dates={dates_arg}) — creating Seller Flex picklist...")
                sf_rc = _run_sellerflex_prepick(dates_arg, future_date)
                if sf_rc == 0:
                    prepick_token = f"{today_str} {slot_hhmm}"
                    last_ran["flex_prepick"] = prepick_token
                    completed_updates["flex_prepick"] = prepick_token
                    update_last_ran_slot({"flex_prepick": prepick_token})
                    cfg_after = read_order_config()
                    act_cnt = int(((cfg_after.get("kpi_snapshot") or {}).get("sellerflex") or {}).get("last_activated_count") or 0)
                    if act_cnt > 0:
                        print(f"Activated {act_cnt} Seller Flex picklist(s) — hard-refreshing SF + OMSGuru until synced...")
                        oms_rc = _run_py(
                            "oms_process_orders.py",
                            ["--channel", "flex", "--dates", dates_arg, "--wait-seconds", "420", "--refresh-sf"],
                        )
                        if oms_rc == 0:
                            last_ran["flex"] = prepick_token
                            completed_updates["flex"] = prepick_token
                            update_last_ran_slot({"flex": prepick_token})
                        else:
                            overall_rc = oms_rc
                else:
                    overall_rc = sf_rc

            for ch_key, slot_hhmm, dates_arg, future_date in due:
                slot_token = f"{today_str} {slot_hhmm}"
                if last_ran.get(ch_key) == slot_token:
                    continue
                print(f"Scheduled slot due: {ch_key} @ {slot_hhmm} IST (dates={dates_arg})")
                oms_args = ["--channel", ch_key, "--dates", dates_arg]
                if ch_key == "flex":
                    wait_sec = "90"
                    if last_ran.get("flex_prepick") != slot_token:
                        print(f"On-time Flex auto-prepick fallback for {slot_hhmm} IST (missed T-10m window)...")
                        sf_dates_arg, sf_future_date = _dates_dict_to_arg(
                            cfg.get("sellerflex_dates") or ((cfg.get("channels") or {}).get("flex") or {}).get("dates")
                        )
                        sf_rc = _run_sellerflex_prepick(sf_dates_arg, sf_future_date)
                        if sf_rc == 0:
                            last_ran["flex_prepick"] = slot_token
                            completed_updates["flex_prepick"] = slot_token
                            update_last_ran_slot({"flex_prepick": slot_token})
                            cfg_after = read_order_config()
                            act_cnt = int(((cfg_after.get("kpi_snapshot") or {}).get("sellerflex") or {}).get("last_activated_count") or 0)
                            wait_sec = "420" if act_cnt > 0 else "0"
                        else:
                            overall_rc = sf_rc
                            print(f"[WARN] On-time Seller Flex fallback exited {sf_rc}; continuing OMSGuru wait ({wait_sec}s).")
                    oms_args.extend(["--wait-seconds", wait_sec, "--refresh-sf"])
                if future_date:
                    oms_args.extend(["--future-date", future_date])
                rc = _run_py("oms_process_orders.py", oms_args)
                if rc == 0:
                    last_ran[ch_key] = slot_token
                    completed_updates[ch_key] = slot_token
                    update_last_ran_slot({ch_key: slot_token})
                else:
                    overall_rc = rc

            if completed_updates:
                update_last_ran_slot(completed_updates)
            return overall_rc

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
    if job == "sellerflex":
        sys.exit(job_sellerflex())
    if job == "ads":
        sys.exit(job_ads())
    if job == "oms_process":
        sys.exit(job_oms_process())
    sys.exit(job_oms())


if __name__ == "__main__":
    main()
