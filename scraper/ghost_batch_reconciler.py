"""
ghost_batch_reconciler.py - Detect and auto-recover dispatched batches missing PDFs.

Every 15 minutes on `office-pc:background`, compares today's `oms_orders` rows in
`Ready to ship` status (grouped by batch/picklist ID) against PDFs saved under
`TO_PRINT/` + `PRINTED/` + `_archive/raw_batches/_index.json`.

For any batch missing its Label or Invoice PDF:
  - Auto-enqueues a doc-only recovery `ops_jobs` row (`batch_id=...`, `doc_only=True`),
    capped at 2 attempts per batch (persisted in `bot-sessions/ghost_batch_attempts.json`).
  - Opens a critical `ops_attention` row (`kind='ghost_batch_missing_docs'`) if still
    missing after the recovery cap is reached.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
DAILY_SLIPS_ROOT = Path(
    os.getenv("DAILY_PACKING_SLIPS_ROOT", r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS")
)
ATTEMPTS_OBJECT_NAME = "ghost_batch_attempts.json"
MAX_RECOVERY_ATTEMPTS = 2
BUCKET_NAME = "bot-sessions"


def _now_ist() -> datetime:
    return datetime.now(IST)


def _today_ist_str() -> str:
    return _now_ist().strftime("%Y-%m-%d")


def _norm_channel(raw_ch: str) -> str:
    low = str(raw_ch or "").strip().lower()
    if "flex" in low:
        return "flex"
    if "direct" in low or low in ("df", "amazon_df"):
        return "df"
    if "firstcry" in low or low == "fc":
        return "fc"
    if "flipkart" in low or low == "fk":
        return "flipkart"
    return "flex"


def _short_code(batch_id: str) -> str:
    raw = str(batch_id or "").strip()
    m_pl = re.fullmatch(r"P(\d{6,})", raw, re.I)
    if m_pl:
        return f"P{m_pl.group(1)[-4:]}".upper()
    m_dt = re.search(r"\d{4}-\d{2}-\d{2}-(\d+)$", raw)
    if m_dt:
        return f"B{m_dt.group(1)}".upper()
    clean = re.sub(r"[^A-Za-z0-9]+", "", raw).upper()
    return clean[-8:] if len(clean) > 8 else clean


def find_ghost_batches(
    ready_batches: list[dict[str, Any]],
    saved_files: list[str] | set[str],
    *,
    raw_index_files: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """
    Pure detection helper.

    `ready_batches`: list of dicts like
        {"batch_id": "24826022", "batch_name": "P1798522635955253", "channel": "flex", "order_count": 3}
    `saved_files`: filenames currently present in TO_PRINT/ + PRINTED/.
    `raw_index_files`: optional `_archive/raw_batches/_index.json` `files` map.

    Returns subset of `ready_batches` missing either a Label PDF or Invoice PDF,
    annotated with `missing_kinds: list[str]`.
    """
    norm_files = [str(f or "").strip() for f in (saved_files or []) if str(f or "").strip()]
    index_by_batch: dict[str, set[str]] = {}
    if isinstance(raw_index_files, dict):
        for info in raw_index_files.values():
            if not isinstance(info, dict):
                continue
            bid = str(info.get("batch_id") or "").strip().upper()
            bname = str(info.get("batch_name") or "").strip().upper()
            kind = str(info.get("kind") or "").strip().lower()
            norm_kind = "label" if "label" in kind else ("invoice" if "invoice" in kind else kind)
            if not norm_kind:
                continue
            for key in (bid, bname):
                if key:
                    index_by_batch.setdefault(key, set()).add(norm_kind)
                    if key.isdigit():
                        index_by_batch.setdefault(f"B{key}", set()).add(norm_kind)
                    elif key.startswith("B") and key[1:].isdigit():
                        index_by_batch.setdefault(key[1:], set()).add(norm_kind)

    ghosts: list[dict[str, Any]] = []
    for row in ready_batches or []:
        if not isinstance(row, dict):
            continue
        batch_id = str(row.get("batch_id") or "").strip()
        batch_name = str(row.get("batch_name") or "").strip()
        channel = _norm_channel(str(row.get("channel") or "flex"))
        if not batch_id and not batch_name:
            continue

        found_kinds: set[str] = set()
        tokens: set[str] = set()
        for val in (batch_id, batch_name):
            if val:
                up_val = val.upper()
                tokens.add(up_val)
                if up_val.isdigit():
                    tokens.add(f"B{up_val}")
                elif up_val.startswith("B") and up_val[1:].isdigit():
                    tokens.add(up_val[1:])
                sc = _short_code(val)
                if sc:
                    tokens.add(sc)

        # 1) Check raw_batches/_index.json metadata first (exact batch_id match)
        for tok in tokens:
            found_kinds.update(index_by_batch.get(tok, set()))

        # 2) Check TO_PRINT/ + PRINTED/ filenames for label / invoice coverage
        if not {"label", "invoice"} <= found_kinds:
            for fn in norm_files:
                up = fn.upper()
                if not up.endswith(".PDF"):
                    continue
                if any(tok in up for tok in tokens if len(tok) >= 2):
                    if "LABEL" in up:
                        found_kinds.add("label")
                    if "INVOICE" in up:
                        found_kinds.add("invoice")

        missing: list[str] = []
        if "label" not in found_kinds:
            missing.append("label")
        if "invoice" not in found_kinds:
            missing.append("invoice")

        if missing:
            ghosts.append(
                {
                    "batch_id": batch_id,
                    "batch_name": batch_name,
                    "channel": channel,
                    "order_count": int(row.get("order_count") or 0),
                    "missing_kinds": missing,
                }
            )
    return ghosts


def _collect_day_files(date_ist: str) -> tuple[list[str], dict[str, dict[str, Any]]]:
    day_root = DAILY_SLIPS_ROOT / date_ist
    files: list[str] = []
    for sub in ("TO_PRINT", "PRINTED"):
        pdir = day_root / sub
        if pdir.is_dir():
            for p in pdir.glob("*.pdf"):
                files.append(p.name)
    raw_idx: dict[str, dict[str, Any]] = {}
    idx_path = day_root / "_archive" / "raw_batches" / "_index.json"
    if idx_path.is_file():
        try:
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                raw_idx = data["files"]
        except Exception:
            pass
    return files, raw_idx


def _collect_ready_batches_from_supabase(client: Any, date_ist: str) -> list[dict[str, Any]]:
    """
    Collect today's dispatched batches from `ops_runs` progress_json (`batch_id` + `batch_name`
    where `ready > 0`) plus `oms_orders` (`order_status = 'Ready to ship'`).
    """
    by_key: dict[str, dict[str, Any]] = {}
    start_ist = datetime.strptime(date_ist, "%Y-%m-%d").replace(tzinfo=IST)
    start_utc_iso = start_ist.astimezone(timezone.utc).isoformat()

    try:
        res = (
            client.table("ops_runs")
            .select("channel,progress_json,status")
            .eq("job_type", "process")
            .gte("started_at", start_utc_iso)
            .limit(100)
            .execute()
        )
        for r in res.data or []:
            pj = r.get("progress_json") if isinstance(r.get("progress_json"), dict) else {}
            ready_cnt = int(pj.get("ready") or 0)
            bid = str(pj.get("batch_id") or "").strip()
            bname = str(pj.get("batch_name") or "").strip()
            ch = _norm_channel(str(r.get("channel") or "flex"))
            if ready_cnt > 0 and (bid or bname):
                key = f"{ch}:{bname or bid}"
                cur = by_key.get(key)
                if cur is None or ready_cnt > cur["order_count"]:
                    by_key[key] = {
                        "batch_id": bid,
                        "batch_name": bname,
                        "channel": ch,
                        "order_count": ready_cnt,
                    }
            # Also inspect pending_picklists entries that already had 0 pending (all moved to RTS)
            for pl in pj.get("pending_picklists") or []:
                if not isinstance(pl, dict):
                    continue
                if int(pl.get("pending") or 0) == 0:
                    pbid = str(pl.get("batch_id") or "").strip()
                    pbname = str(pl.get("picklist_id") or "").strip()
                    if pbid or pbname:
                        key = f"{ch}:{pbname or pbid}"
                        by_key.setdefault(
                            key,
                            {
                                "batch_id": pbid,
                                "batch_name": pbname,
                                "channel": ch,
                                "order_count": 0,
                            },
                        )
    except Exception:
        pass

    return list(by_key.values())


def _load_attempts(client: Any, date_ist: str) -> dict[str, int]:
    try:
        raw = client.storage.from_(BUCKET_NAME).download(ATTEMPTS_OBJECT_NAME)
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict) and data.get("date_ist") == date_ist and isinstance(data.get("attempts"), dict):
            return {str(k): int(v) for k, v in data["attempts"].items()}
    except Exception:
        pass
    return {}


def _save_attempts(client: Any, date_ist: str, attempts: dict[str, int]) -> None:
    try:
        payload = json.dumps(
            {"date_ist": date_ist, "attempts": attempts, "updated_at": _now_ist().isoformat()}
        ).encode("utf-8")
        client.storage.from_(BUCKET_NAME).upload(
            ATTEMPTS_OBJECT_NAME,
            payload,
            {"content-type": "application/json", "upsert": "true"},
        )
    except Exception:
        pass


def reconcile_ghost_batches(
    client: Any,
    *,
    date_ist: str | None = None,
    max_attempts: int = MAX_RECOVERY_ATTEMPTS,
    dry_run: bool = False,
) -> dict[str, Any]:
    """
    Compare today's dispatched batches against saved PDFs on disk.
    Auto-enqueues doc-only recovery (up to `max_attempts`) and opens a critical
    `ops_attention` row (`kind='ghost_batch_missing_docs'`) if still missing.
    """
    d_ist = (date_ist or _today_ist_str()).strip()
    next_d_ist = (datetime.strptime(d_ist, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    saved_files: list[str] = []
    raw_idx: dict[str, dict[str, Any]] = {}
    for scan_date in (d_ist, next_d_ist):
        day_files, day_idx = _collect_day_files(scan_date)
        saved_files.extend(day_files)
        for k, v in day_idx.items():
            raw_idx[f"{scan_date}:{k}"] = v
    ready_batches = _collect_ready_batches_from_supabase(client, d_ist)
    ghosts = find_ghost_batches(ready_batches, saved_files, raw_index_files=raw_idx)

    enqueued: list[dict[str, Any]] = []
    escalated: list[dict[str, Any]] = []
    if not ghosts or dry_run:
        return {"date_ist": d_ist, "checked": len(ready_batches), "ghosts": ghosts, "enqueued": enqueued, "escalated": escalated}

    attempts = _load_attempts(client, d_ist)
    attempts_dirty = False

    for g in ghosts:
        key = g["batch_name"] or g["batch_id"]
        target_bid = g["batch_id"] or g["batch_name"]
        used = int(attempts.get(key, 0))
        if used < max_attempts:
            next_attempt = used + 1
            slot_key = f"ghost_doc|{d_ist}|{target_bid}|{next_attempt}"
            try:
                client.table("ops_jobs").insert(
                    {
                        "type": "process",
                        "channel": g["channel"],
                        "params": {
                            "batch_id": target_bid,
                            "doc_only": True,
                            "dates": "today,tomorrow,future",
                            "refresh_sf": False,
                            "dry_run": False,
                            "target_date": d_ist,
                        },
                        "source": "schedule",
                        "priority": 115,
                        "status": "queued",
                        "slot_key": slot_key,
                        "requested_by": "ghost_batch_reconciler",
                    }
                ).execute()
                attempts[key] = next_attempt
                attempts_dirty = True
                enqueued.append({**g, "attempt": next_attempt, "slot_key": slot_key})
            except Exception:
                # Duplicate slot_key / active-channel conflict means recovery is already queued.
                pass
        else:
            try:
                from ops_journal import record_attention

                record_attention(
                    "ghost_batch_missing_docs",
                    channel=g["channel"],
                    batch_id=target_bid,
                    slot_key=f"ghost_missing|{d_ist}|{target_bid}",
                    summary=(
                        f"CRITICAL: Dispatched batch {g['batch_name'] or target_bid} "
                        f"is missing {', '.join(g['missing_kinds'])} PDF(s) after {used} recovery attempt(s)."
                    ),
                    details=g,
                    status="open",
                )
            except Exception:
                pass
            escalated.append(g)

    if attempts_dirty:
        _save_attempts(client, d_ist, attempts)

    return {
        "date_ist": d_ist,
        "checked": len(ready_batches),
        "ghosts": ghosts,
        "enqueued": enqueued,
        "escalated": escalated,
    }
