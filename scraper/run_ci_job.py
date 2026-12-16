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

from amazon_session_store import load_office_env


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
        dry_run = os.getenv("INPUT_DRY_RUN", "true").strip().lower() != "false"
        include_prepull = os.getenv("INPUT_INCLUDE_PREPULL", "false").strip().lower() == "true"
        args: list[str] = []
        if dry_run:
            args.append("--dry-run")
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

        oms_rc = _run_py("sync_oms.py", ["--days", days])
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


def _get_auto_order_config() -> dict:
    """Read order_automation_config.json from Supabase Storage."""
    cfg = {"auto_enabled": True, "include_prepull": False}
    try:
        from amazon_session_store import BUCKET_NAME, _get_supabase_client

        client = _get_supabase_client()
        if not client:
            return cfg
        raw = client.storage.from_(BUCKET_NAME).download("order_automation_config.json")
        if raw:
            import json

            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                if "auto_enabled" in parsed:
                    cfg["auto_enabled"] = bool(parsed["auto_enabled"])
                if "include_prepull" in parsed:
                    cfg["include_prepull"] = bool(parsed["include_prepull"])
    except Exception:
        pass
    return cfg


def job_oms_process() -> int:
    try:
        ev_name = os.getenv("GITHUB_EVENT_NAME", "").strip()
        auto_cfg = _get_auto_order_config()
        if ev_name == "schedule" and not auto_cfg.get("auto_enabled", True):
            print("Auto Order Processing is paused in Order Processing tab. Skipping scheduled run.")
            return 0

        dry_run = os.getenv("INPUT_DRY_RUN", "false").strip().lower() == "true"
        activate_sf = os.getenv("INPUT_ACTIVATE_SELLERFLEX", "true").strip().lower() == "true"
        include_prepull = (
            auto_cfg.get("include_prepull", False)
            if ev_name == "schedule"
            else os.getenv("INPUT_INCLUDE_PREPULL", "false").strip().lower() == "true"
        )
        batch_id = os.getenv("INPUT_BATCH_ID", "").strip()
        channel = os.getenv("INPUT_CHANNEL", "flex").strip() or "flex"

        sf_rc = 0
        if activate_sf and not batch_id:
            sf_args: list[str] = []
            if dry_run:
                sf_args.append("--dry-run")
            if include_prepull:
                sf_args.append("--include-prepull")
            sf_rc = _run_py("sellerflex_pick_bot.py", sf_args)

        oms_args = ["--channel", channel if channel == "flex" else "flex"]
        if batch_id:
            oms_args.extend(["--batch-id", batch_id])
        if dry_run:
            oms_args.append("--dry-run")
        elif activate_sf and sf_rc == 0 and not batch_id:
            oms_args.extend(["--wait-seconds", "45"])

        oms_rc = _run_py("oms_process_orders.py", oms_args)
        if sf_rc == 2 and oms_rc == 0:
            return 0
        return oms_rc if oms_rc != 0 else sf_rc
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
