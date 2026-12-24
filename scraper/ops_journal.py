"""
ops_journal.py - Fail-safe live execution journal for Supabase `public.ops_runs`.

Tracks real-time step progression, heartbeats, progress counts/Drive filenames,
failure summaries, and recent console log tails with atexit/crash protection.
"""

from __future__ import annotations

import atexit
from collections import deque
from datetime import datetime, timedelta, timezone
import os
import re
import socket
import sys
import threading
import traceback
from typing import Any

_ACTIVE_RUNS: list["OpsRunJournal"] = []
_LOG_CAPTURE_INSTALLED = False
_LOG_TAIL_BUF: deque[str] = deque(maxlen=40)
_LAST_UNHANDLED_ERR: str = ""
_EXCEPTHOOK_INSTALLED = False
_MISSING_TABLE_WARNED = False
_CLIENT_TLS = threading.local()

_SECRET_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._\-]+|eyJ[A-Za-z0-9._\-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"(?:password|passwd|secret|token|service_role_key|cookie)\s*[:=]\s*['\"]?[^\s'\",;}{]+)",
    re.I,
)


def _sanitize_text(txt: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", txt or "")


class _TailTeeStream:
    """Mirror writes to original stdout/stderr while keeping a compact line ring buffer."""

    def __init__(self, wrapped: Any, buf: deque[str]) -> None:
        self._wrapped = wrapped
        self._buf = buf
        self._partial = ""

    def write(self, data: str) -> int:
        written = 0
        try:
            written = self._wrapped.write(data)
        except Exception:
            written = len(data)
        try:
            text = self._partial + str(data)
            lines = text.splitlines(keepends=True)
            self._partial = ""
            for line in lines:
                if line.endswith(("\n", "\r")):
                    clean = _sanitize_text(line.rstrip("\r\n").strip())
                    if clean:
                        self._buf.append(clean[:300])
                else:
                    self._partial = line[-300:]
        except Exception:
            pass
        return written

    def flush(self) -> None:
        try:
            self._wrapped.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        try:
            return bool(self._wrapped.isatty())
        except Exception:
            return False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)


def _install_capture_hooks() -> None:
    global _LOG_CAPTURE_INSTALLED, _EXCEPTHOOK_INSTALLED
    if not _LOG_CAPTURE_INSTALLED and os.getenv("EHK_NO_LOG_CAPTURE", "") != "1":
        _LOG_CAPTURE_INSTALLED = True
        try:
            if sys.stdout is not None and not isinstance(sys.stdout, _TailTeeStream):
                sys.stdout = _TailTeeStream(sys.stdout, _LOG_TAIL_BUF)  # type: ignore[assignment]
            if sys.stderr is not None and not isinstance(sys.stderr, _TailTeeStream):
                sys.stderr = _TailTeeStream(sys.stderr, _LOG_TAIL_BUF)  # type: ignore[assignment]
        except Exception:
            pass

    if not _EXCEPTHOOK_INSTALLED:
        _EXCEPTHOOK_INSTALLED = True
        orig_hook = sys.excepthook

        def _hook(exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
            global _LAST_UNHANDLED_ERR
            try:
                msg = "".join(traceback.format_exception_only(exc_type, exc_val)).strip()
                _LAST_UNHANDLED_ERR = msg[:400]
            except Exception:
                pass
            return orig_hook(exc_type, exc_val, exc_tb)

        sys.excepthook = _hook


def _get_client() -> Any | None:
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return None
    cached_client = getattr(_CLIENT_TLS, "client", None)
    cached_key = getattr(_CLIENT_TLS, "key", None)
    if cached_client is not None and cached_key == (url, key):
        return cached_client
    try:
        from supabase import create_client

        client = create_client(url, key)
        _CLIENT_TLS.client = client
        _CLIENT_TLS.key = (url, key)
        return client
    except Exception:
        return None


def prune_old_ops_runs(days: int = 30) -> int:
    """Delete finished ops_runs rows older than `days` so long-running history stays lean."""
    client = _get_client()
    if client is None:
        return 0
    try:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).isoformat()
        res = client.table("ops_runs").delete().lt("finished_at", cutoff).execute()
        return len(res.data or [])
    except Exception as exc:
        _warn_db_error("prune", exc)
        return 0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_runner_host() -> str:
    return (
        os.getenv("RUNNER_NAME", "").strip()
        or os.getenv("COMPUTERNAME", "").strip()
        or socket.gethostname()
        or "local"
    )


def _recent_log_tail(max_lines: int = 40) -> str:
    lines = list(_LOG_TAIL_BUF)[-max_lines:]
    return _sanitize_text("\n".join(lines))[-4000:]


def _warn_db_error(op: str, exc: Exception) -> None:
    global _MISSING_TABLE_WARNED
    msg = str(exc)
    if "PGRST205" in msg or "ops_runs" in msg and ("does not exist" in msg or "Could not find the table" in msg):
        if not _MISSING_TABLE_WARNED:
            _MISSING_TABLE_WARNED = True
            print(f"[ops_journal] ops_runs table not yet created in Supabase; running without live journal ({op}).")
        return
    print(f"[ops_journal] {op} skipped ({exc})")


class OpsRunJournal:
    """Mutable handle tracking a single `public.ops_runs` row."""

    def __init__(
        self,
        *,
        run_id: int | None,
        job_type: str,
        channel: str,
        runner_host: str,
        progress: dict[str, Any] | None = None,
    ) -> None:
        self.run_id = run_id
        self.job_type = job_type
        self.channel = channel
        self.runner_host = runner_host
        self.progress: dict[str, Any] = dict(progress or {})
        self.current_step: str = str(self.progress.get("steps", [{}])[-1].get("step") or "queued") if self.progress.get("steps") else "queued"
        self.finished = False

    def __enter__(self) -> "OpsRunJournal":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        if not self.finished:
            if exc_val is not None:
                self.finish_run(
                    status="error",
                    error_summary=f"{type(exc_val).__name__}: {str(exc_val)[:360]}",
                )
            else:
                self.finish_run(status="ok")
        return False

    def _patch(self, fields: dict[str, Any]) -> None:
        if self.run_id is None:
            return
        client = _get_client()
        if client is None:
            return
        try:
            client.table("ops_runs").update(fields).eq("id", self.run_id).execute()
        except Exception as exc:
            _warn_db_error("update", exc)

    def step(
        self,
        step_name: str,
        progress: dict[str, Any] | None = None,
        *,
        status: str | None = None,
    ) -> None:
        if self.finished:
            return
        ts = _now_iso()
        steps: list[dict[str, str]] = list(self.progress.get("steps") or [])
        if steps and steps[-1].get("step") == step_name:
            steps[-1]["ts"] = ts
        else:
            steps.append({"step": step_name, "ts": ts})
        self.progress["steps"] = steps[-25:]
        if progress:
            for k, v in progress.items():
                if v is not None:
                    self.progress[k] = v
        self.current_step = step_name
        payload: dict[str, Any] = {
            "current_step": step_name,
            "progress_json": self.progress,
            "heartbeat_at": ts,
        }
        if status:
            payload["status"] = status
        self._patch(payload)

    def heartbeat(self, progress: dict[str, Any] | None = None) -> None:
        if self.finished:
            return
        ts = _now_iso()
        payload: dict[str, Any] = {"heartbeat_at": ts}
        if progress:
            for k, v in progress.items():
                if v is not None:
                    self.progress[k] = v
            payload["progress_json"] = self.progress
        self._patch(payload)

    def finish_run(
        self,
        *,
        status: str = "ok",
        current_step: str | None = None,
        progress: dict[str, Any] | None = None,
        error_summary: str = "",
        log_tail: str = "",
    ) -> None:
        if self.finished:
            return
        self.finished = True
        ts = _now_iso()
        if current_step:
            steps: list[dict[str, str]] = list(self.progress.get("steps") or [])
            if not (steps and steps[-1].get("step") == current_step):
                steps.append({"step": current_step, "ts": ts})
            self.progress["steps"] = steps[-25:]
            self.current_step = current_step
        if progress:
            for k, v in progress.items():
                if v is not None:
                    self.progress[k] = v

        captured_tail = _sanitize_text((log_tail or _recent_log_tail()).strip())[-4000:]
        payload: dict[str, Any] = {
            "status": status,
            "current_step": self.current_step,
            "progress_json": self.progress,
            "error_summary": _sanitize_text(error_summary or "")[:500],
            "log_tail": captured_tail,
            "heartbeat_at": ts,
            "finished_at": ts,
        }
        self._patch(payload)
        try:
            _ACTIVE_RUNS.remove(self)
        except ValueError:
            pass


def _atexit_finalize() -> None:
    for jr in list(_ACTIVE_RUNS):
        if not jr.finished:
            err = _LAST_UNHANDLED_ERR or "Process exited before finishing run"
            jr.finish_run(
                status="error",
                current_step=jr.current_step or "aborted",
                error_summary=err,
            )


atexit.register(_atexit_finalize)


def start_run(
    job_type: str,
    *,
    channel: str = "",
    job_id: int | None = None,
    runner_host: str = "",
    initial_step: str = "queued",
    progress: dict[str, Any] | None = None,
) -> OpsRunJournal:
    """Create (or attach via EHK_OPS_RUN_ID) a live `public.ops_runs` row."""
    if os.getenv("EHK_OPS_DISABLE_CHILD_JOURNAL", "").strip() == "1":
        noop = OpsRunJournal(
            run_id=None,
            job_type=job_type,
            channel=channel,
            runner_host=runner_host or "worker",
            progress=dict(progress or {}),
        )
        noop.finished = True
        return noop
    _install_capture_hooks()
    host = runner_host or _default_runner_host()
    if job_id is None:
        raw_jid = os.getenv("EHK_OPS_JOB_ID", "").strip()
        if raw_jid.isdigit():
            job_id = int(raw_jid)

    ts = _now_iso()
    prog: dict[str, Any] = dict(progress or {})
    prog["steps"] = [{"step": initial_step, "ts": ts}]

    run_id: int | None = None
    attach_id = os.getenv("EHK_OPS_RUN_ID", "").strip()
    client = _get_client()

    if attach_id.isdigit():
        run_id = int(attach_id)
        if client is not None:
            try:
                client.table("ops_runs").update(
                    {
                        "status": "running",
                        "runner_host": host,
                        "current_step": initial_step,
                        "progress_json": prog,
                        "heartbeat_at": ts,
                    }
                ).eq("id", run_id).execute()
            except Exception as exc:
                _warn_db_error("attach", exc)
    elif client is not None:
        try:
            row: dict[str, Any] = {
                "job_type": job_type,
                "channel": channel,
                "runner_host": host,
                "status": "running",
                "current_step": initial_step,
                "progress_json": prog,
                "started_at": ts,
                "heartbeat_at": ts,
            }
            if job_id is not None:
                row["job_id"] = job_id
            res = client.table("ops_runs").insert(row).execute()
            if res.data and isinstance(res.data[0], dict) and res.data[0].get("id"):
                run_id = int(res.data[0]["id"])
        except Exception as exc:
            _warn_db_error("insert", exc)

    jr = OpsRunJournal(
        run_id=run_id,
        job_type=job_type,
        channel=channel,
        runner_host=host,
        progress=prog,
    )
    _ACTIVE_RUNS.append(jr)
    return jr


def step(
    journal: OpsRunJournal | None,
    step_name: str,
    progress: dict[str, Any] | None = None,
    *,
    status: str | None = None,
) -> None:
    if journal is not None:
        journal.step(step_name, progress, status=status)


def heartbeat(journal: OpsRunJournal | None, progress: dict[str, Any] | None = None) -> None:
    if journal is not None:
        journal.heartbeat(progress)


def finish_run(
    journal: OpsRunJournal | None,
    *,
    status: str = "ok",
    current_step: str | None = None,
    progress: dict[str, Any] | None = None,
    error_summary: str = "",
    log_tail: str = "",
) -> None:
    if journal is not None:
        journal.finish_run(
            status=status,
            current_step=current_step,
            progress=progress,
            error_summary=error_summary,
            log_tail=log_tail,
        )


_SENSITIVE_DETAIL_KEY_RE = re.compile(
    r"cookie|auth|token|secret|password|passwd|session|bearer|api[_-]?key|raw_?http|http_?body|response_?body|request_?body|headers?",
    re.I,
)


def _redact_details(obj: Any, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and sanitize strings in details_json."""
    if depth > 6:
        return "[TRUNCATED]"
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if _SENSITIVE_DETAIL_KEY_RE.search(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = _redact_details(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [_redact_details(item, depth + 1) for item in list(obj)[:100]]
    if isinstance(obj, str):
        return _sanitize_text(obj)[:500]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return _sanitize_text(str(obj))[:500]


_NON_RETRYABLE_ATTN_KINDS = {"session_expired", "hazmat_unavailable", "worker_error", "pack_failed"}


def record_attention(
    kind: str,
    *,
    channel: str = "",
    batch_id: str = "",
    shipment_id: str = "",
    order_id: str = "",
    slot_key: str = "",
    summary: str,
    details: dict[str, Any] | None = None,
    run_id: int | None = None,
    status: str = "open",
) -> bool:
    """Fail-safe helper to insert an open/retrying item into `public.ops_attention` (deduped by uq_ops_attention_open)."""
    client = _get_client()
    if client is None:
        return False
    if run_id is None:
        raw_rid = os.getenv("EHK_OPS_RUN_ID", "").strip()
        if raw_rid.isdigit():
            run_id = int(raw_rid)
    clean_details = _redact_details(details or {})
    eff_status = status if status in ("open", "retrying") else "open"
    # Safety invariant: never defer/suppress non-retryable alerts, DO NOT PACK items, or AWB mismatches.
    if (
        kind in _NON_RETRYABLE_ATTN_KINDS
        or bool(clean_details.get("do_not_ship_order_ids"))
        or bool(clean_details.get("awb_mismatch"))
    ):
        eff_status = "open"
    payload: dict[str, Any] = {
        "kind": kind,
        "channel": (channel or "")[:64],
        "batch_id": (batch_id or "")[:64],
        "shipment_id": (shipment_id or "")[:64],
        "order_id": (order_id or "")[:64],
        "slot_key": (slot_key or "")[:96],
        "summary": _sanitize_text(summary or kind)[:500],
        "details_json": clean_details,
        "status": eff_status,
    }
    if run_id is not None:
        payload["run_id"] = run_id
    try:
        client.table("ops_attention").insert(payload).execute()
        return True
    except Exception as exc:
        msg = str(exc)
        if "23505" in msg or "duplicate key" in msg.lower():
            return False
        # Graceful fallback before 008_reliability_and_shipment_docs.sql is applied
        if eff_status == "retrying" and ("23514" in msg or "ops_attention_status_check" in msg):
            payload["status"] = "open"
            try:
                client.table("ops_attention").insert(payload).execute()
                return True
            except Exception as exc2:
                if "23505" in str(exc2) or "duplicate key" in str(exc2).lower():
                    return False
                _warn_db_error("attention", exc2)
                return False
        _warn_db_error("attention", exc)
        return False


_ATTN_CHANNEL_ALIASES: dict[str, set[str]] = {
    "fc": {"fc", "firstcry", "first cry"},
    "firstcry": {"fc", "firstcry", "first cry"},
    "first cry": {"fc", "firstcry", "first cry"},
    "df": {"df", "amazon df", "amazon direct fulfillment", "direct fulfillment"},
    "amazon df": {"df", "amazon df", "amazon direct fulfillment", "direct fulfillment"},
    "amazon direct fulfillment": {"df", "amazon df", "amazon direct fulfillment", "direct fulfillment"},
    "direct fulfillment": {"df", "amazon df", "amazon direct fulfillment", "direct fulfillment"},
    "flex": {"flex", "amazon flex"},
    "amazon flex": {"flex", "amazon flex"},
    "flipkart": {"flipkart", "fk"},
    "fk": {"flipkart", "fk"},
    "sellerflex": {"sellerflex", "seller flex", "seller_flex"},
    "seller flex": {"sellerflex", "seller flex", "seller_flex"},
    "omsguru": {"omsguru"},
}


def format_manual_picklist_card(picklists: list[dict[str, Any]]) -> str:
    """Format one consolidated needs_human card listing every unfinished and untested picklist."""
    total_orders = sum(int(p.get("pending") or p.get("orders") or 0) for p in picklists)
    lines = [f"Pack manually: {total_orders} orders in {len(picklists)} picklists"]
    for p in picklists:
        pid = str(p.get("picklist_id") or "").strip()
        bid = str(p.get("batch_id") or p.get("oms_batch_id") or "").strip()
        cnt = int(p.get("pending") or p.get("orders") or 0)
        short_cnt = int(p.get("short") or 0)
        suffix = f", short {short_cnt}" if short_cnt > 0 else ""
        lines.append(f"{pid} ({bid}): {cnt} orders{suffix}")
    return "\n".join(lines)


def resolve_attention(
    *,
    channel: str = "",
    kinds: tuple[str, ...] | None = None,
    batch_id: str = "",
    order_ids: list[str] | set[str] | tuple[str, ...] | None = None,
    resolved_by: str = "auto_resolved",
) -> int:
    """Auto-resolve matching open `public.ops_attention` cards once a subsequent run succeeds."""
    client = _get_client()
    if client is None:
        return 0
    try:
        res = (
            client.table("ops_attention")
            .select("id,kind,channel,batch_id,details_json")
            .in_("status", ["open", "retrying"])
            .limit(100)
            .execute()
        )
        rows = res.data or []
        if not rows:
            return 0

        ch_norm = (channel or "").strip().lower()
        ch_variants = _ATTN_CHANNEL_ALIASES.get(ch_norm, {ch_norm}) if ch_norm else set()
        batch_norm = (batch_id or "").strip().lower()
        kind_set = {k.strip().lower() for k in kinds} if kinds else None
        packed_set = {str(x).strip() for x in order_ids if str(x).strip()} if order_ids is not None else None

        match_ids: list[int] = []
        for r in rows:
            rk = str(r.get("kind") or "").strip().lower()
            rc = str(r.get("channel") or "").strip().lower()
            rb = str(r.get("batch_id") or "").strip().lower()
            r_oms_bid = str((r.get("details_json") or {}).get("oms_batch_id") or "").strip().lower()
            if kind_set is not None and rk not in kind_set:
                continue
            if ch_variants and rc not in ch_variants:
                continue
            if batch_norm and batch_norm not in (rb, r_oms_bid):
                continue
            if packed_set is not None:
                details = r.get("details_json") or {}
                row_oids = [str(x).strip() for x in (details.get("order_ids") or []) if str(x).strip()]
                if not row_oids or not set(row_oids).issubset(packed_set):
                    continue
            if r.get("id"):
                match_ids.append(int(r["id"]))

        if not match_ids:
            return 0

        now_iso = datetime.now(timezone.utc).isoformat()
        eff_resolved_by = str(resolved_by or "auto_resolved").strip()
        if eff_resolved_by == "auto_resolved":
            env_jid = os.getenv("EHK_OPS_JOB_ID", "").strip()
            if env_jid.isdigit():
                eff_resolved_by = f"auto_resolved:job_{env_jid}"
        client.table("ops_attention").update(
            {
                "status": "handled",
                "handled_at": now_iso,
                "handled_by": eff_resolved_by[:120],
            }
        ).in_("id", match_ids).execute()
        return len(match_ids)
    except Exception as exc:
        _warn_db_error("resolve_attention", exc)
        return 0


def _parse_iso_ist(raw_ts: str | None) -> datetime | None:
    if not raw_ts:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=5, minutes=30)))
    except Exception:
        return None


def _is_false_positive_complete_docs(summary: str) -> bool:
    """True when summary says invoice_only_missing_label despite X inv / X lbl (expected X) and emitted/skipped docs."""
    import re as _re

    s = summary or ""
    if "invoice_only_missing_label" not in s:
        return False
    m = _re.search(r"(\d+)\s+inv\s*/\s*(\d+)\s+lbl\s*\(expected\s+(\d+)\)", s, _re.I)
    if not m:
        return False
    inv_n, lbl_n, exp_n = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if exp_n < 1 or inv_n != exp_n or lbl_n != exp_n:
        return False
    emitted_ok = bool(_re.search(rf"\+{exp_n}\s+lbl\s*/\s*\+{exp_n}\s+inv", s, _re.I))
    skipped_ok = bool(_re.search(rf"skipped\s+{2 * exp_n}\s+already\s+emitted", s, _re.I))
    return emitted_ok or skipped_ok


def reconcile_open_attention(
    *,
    client: Any = None,
    now_ist: datetime | None = None,
) -> list[dict[str, Any]]:
    """Idempotent self-healing sweep: auto-mark open/retrying ops_attention rows handled ONLY when provably resolved."""
    import re as _re

    sb = client or _get_client()
    if sb is None:
        return []
    resolved: list[dict[str, Any]] = []
    try:
        rows = (
            sb.table("ops_attention")
            .select("id,kind,channel,batch_id,summary,status,created_at,details_json")
            .in_("status", ["open", "retrying"])
            .limit(100)
            .execute()
            .data
            or []
        )
        if not rows:
            return []

        ok_runs: list[dict[str, Any]] = []
        try:
            ok_runs = (
                sb.table("ops_runs")
                .select("id,job_id,channel,status,finished_at,started_at,progress_json,log_tail")
                .eq("status", "ok")
                .order("id", desc=True)
                .limit(120)
                .execute()
                .data
                or []
            )
        except Exception:
            ok_runs = []

        now_utc_iso = datetime.now(timezone.utc).isoformat()
        for r in rows:
            aid = r.get("id")
            if not aid:
                continue
            kind = str(r.get("kind") or "").strip().lower()
            ch = str(r.get("channel") or "").strip().lower()
            summary = str(r.get("summary") or "")
            summary_l = summary.lower()
            batch_id = str(r.get("batch_id") or "").strip()
            details = r.get("details_json") or {}
            oms_bid = str(details.get("oms_batch_id") or "").strip()
            created_ist = _parse_iso_ist(r.get("created_at"))
            created_raw = str(r.get("created_at") or "")

            # Safety guard: NEVER auto-close auth/captcha/session or awb_mismatch failures.
            if kind in ("session_expired", "auth_failed", "captcha_required") or bool(details.get("awb_mismatch")):
                continue
            if any(tok in summary_l for tok in ("captcha", "auth_failed", "session expired", "awb_mismatch")):
                continue

            reason = ""
            # (c) Flipkart portal_truth mismatch timestamped at/after 14:00 IST (next-day CPT rollover)
            if kind == "portal_oms_mismatch" and ch == "flipkart" and created_ist is not None and created_ist.hour >= 14:
                reason = "auto_fk_post_2pm_cpt"

            # (b) False-positive invoice_only_missing_label with complete X/X (expected X) and emitted/skipped 2*X docs
            if not reason and _is_false_positive_complete_docs(summary):
                reason = "auto_reconciled"

            # (a) Newer ops_runs row with status == 'ok' for the same channel + batch_id (or oms_batch_id)
            if not reason and (batch_id or oms_bid):
                ch_variants = _ATTN_CHANNEL_ALIASES.get(ch, {ch}) if ch else set()
                tokens = {t for t in (batch_id, oms_bid) if t}
                for okr in ok_runs:
                    ok_ch = str(okr.get("channel") or "").strip().lower()
                    if ch_variants and ok_ch not in ch_variants:
                        continue
                    ok_ts = str(okr.get("finished_at") or okr.get("started_at") or "")
                    if created_raw and ok_ts and ok_ts < created_raw:
                        continue
                    prog_s = str(okr.get("progress_json") or "")
                    tail_s = str(okr.get("log_tail") or "")
                    if any(tok in prog_s or tok in tail_s for tok in tokens):
                        reason = "auto_reconciled"
                        break

            # Also allow explicit retry chain marker "Fixed ... by #N"
            if not reason and _re.search(r"\bfixed\b.*\bby\s*#\d+", summary, _re.I):
                reason = "auto_reconciled"

            if not reason:
                continue

            sb.table("ops_attention").update(
                {
                    "status": "handled",
                    "handled_at": now_utc_iso,
                    "handled_by": reason[:120],
                }
            ).eq("id", aid).in_("status", ["open", "retrying"]).execute()
            resolved.append({"id": aid, "kind": kind, "channel": ch, "batch_id": batch_id, "reason": reason})
        return resolved
    except Exception as exc:
        _warn_db_error("reconcile_open_attention", exc)
        return []


def reconcile_false_positive_runs(
    *,
    client: Any = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Idempotent sweep: flip false-positive complete-docs invoice_only_missing_label ops_runs/ops_jobs from error/partial to ok (Fixed)."""
    sb = client or _get_client()
    if sb is None:
        return []
    reconciled: list[dict[str, Any]] = []
    try:
        runs = (
            sb.table("ops_runs")
            .select("id,job_id,channel,status,current_step,error_summary,progress_json")
            .in_("status", ["error", "partial"])
            .order("id", desc=True)
            .limit(limit)
            .execute()
            .data
            or []
        )
        if not runs:
            return []

        now_utc_iso = datetime.now(timezone.utc).isoformat()
        for r in runs:
            rid = r.get("id")
            if not rid:
                continue
            err_sum = str(r.get("error_summary") or "")
            if not _is_false_positive_complete_docs(err_sum):
                continue
            # Safety guard: NEVER flip real auth/captcha/session or awb_mismatch failures.
            err_l = err_sum.lower()
            if any(tok in err_l for tok in ("session expired", "auth_failed", "captcha", "awb_mismatch")):
                continue

            prog = dict(r.get("progress_json") or {}) if isinstance(r.get("progress_json"), dict) else {}
            if not prog.get("orig_error_summary"):
                prog["orig_error_summary"] = err_sum
            prog["auto_reconciled"] = True
            prog["reconciled_reason"] = "shippingzpl_false_positive"
            prog["reconciled_at"] = now_utc_iso

            sb.table("ops_runs").update(
                {
                    "status": "ok",
                    "current_step": "auto-reconciled (complete docs)",
                    "error_summary": "",
                    "progress_json": prog,
                }
            ).eq("id", rid).in_("status", ["error", "partial"]).execute()

            jid = r.get("job_id")
            if jid:
                try:
                    jrows = (
                        sb.table("ops_jobs")
                        .select("id,status,params")
                        .eq("id", jid)
                        .limit(1)
                        .execute()
                        .data
                        or []
                    )
                    if jrows:
                        jrow = jrows[0]
                        if str(jrow.get("status") or "") in ("error", "partial"):
                            jparams = dict(jrow.get("params") or {}) if isinstance(jrow.get("params"), dict) else {}
                            if not jparams.get("orig_error_summary"):
                                jparams["orig_error_summary"] = err_sum
                            jparams["resolved_by_job_id"] = int(jid)
                            jparams["resolved_at"] = now_utc_iso
                            jparams["reconciled_reason"] = "shippingzpl_false_positive"
                            sb.table("ops_jobs").update(
                                {
                                    "status": "ok",
                                    "params": jparams,
                                }
                            ).eq("id", jid).in_("status", ["error", "partial"]).execute()
                except Exception as j_exc:
                    _warn_db_error("reconcile_false_positive_runs.ops_jobs", j_exc)

            reconciled.append(
                {
                    "run_id": int(rid),
                    "job_id": int(jid) if jid else None,
                    "channel": str(r.get("channel") or ""),
                    "orig_error_summary": err_sum,
                }
            )
        return reconciled
    except Exception as exc:
        _warn_db_error("reconcile_false_positive_runs", exc)
        return []


def promote_stale_retrying(
    *,
    soft_minutes: int = 10,
    hard_minutes: int = 20,
    client: Any = None,
) -> list[dict[str, Any]]:
    """Promote stale `retrying` alerts to `open` (single conditional UPDATE so ntfy fires once)."""
    sb = client or _get_client()
    if sb is None:
        return []
    promoted: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    try:
        rows = (
            sb.table("ops_attention")
            .select("id,kind,channel,batch_id,summary,created_at,details_json")
            .eq("status", "retrying")
            .limit(50)
            .execute()
            .data
            or []
        )
        for r in rows:
            created_raw = str(r.get("created_at") or "").replace("Z", "+00:00")
            if not created_raw:
                continue
            try:
                age_min = (now - datetime.fromisoformat(created_raw)).total_seconds() / 60.0
            except Exception:
                continue
            if age_min < soft_minutes:
                continue
            retry_active = False
            details = r.get("details_json") or {}
            retry_jid = details.get("retry_job_id")
            if age_min < hard_minutes:
                if retry_jid:
                    try:
                        rj = sb.table("ops_jobs").select("status").eq("id", int(retry_jid)).limit(1).execute().data or []
                        if rj and str(rj[0].get("status") or "") in ("queued", "running"):
                            retry_active = True
                    except Exception:
                        pass
                else:
                    # Fallback: check if any retry job for this channel is currently queued/running
                    try:
                        rch = str(r.get("channel") or "").strip().lower()
                        r_vars = list(_ATTN_CHANNEL_ALIASES.get(rch, {rch})) if rch else []
                        if r_vars:
                            aj = (
                                sb.table("ops_jobs")
                                .select("id,channel,status,params")
                                .in_("channel", r_vars)
                                .in_("status", ["queued", "running"])
                                .limit(5)
                                .execute()
                                .data
                                or []
                            )
                            rb = str(r.get("batch_id") or "").strip().lower()
                            r_oms = str(details.get("oms_batch_id") or "").strip().lower()
                            for j in aj:
                                jb = str((j.get("params") or {}).get("batch_id") or "").strip().lower()
                                if not (rb or r_oms) or not jb or jb in (rb, r_oms):
                                    retry_active = True
                                    break
                    except Exception:
                        pass
            if retry_active and age_min < hard_minutes:
                continue
            upd = (
                sb.table("ops_attention")
                .update({"status": "open"})
                .eq("id", r["id"])
                .eq("status", "retrying")
                .execute()
            )
            if upd.data:
                promoted.append(r)
                try:
                    from notify_ntfy import send_ntfy_card
                    send_ntfy_card(
                        title=f"Needs Attention: {r.get('channel') or r.get('kind')}",
                        subtitle=str(r.get("summary") or "")[:220],
                        status="error",
                        level="alert",
                        priority="high",
                        dedupe_key=f"promoted_attn|{r['id']}",
                        dedupe_sec=3600,
                    )
                except Exception:
                    pass
    except Exception as exc:
        msg = str(exc)
        if "22P02" not in msg and "ops_attention_status_check" not in msg:
            _warn_db_error("promote_stale_retrying", exc)
    return promoted


def stamp_parent_job_resolved(
    parent_job_id: int | None,
    resolved_by_job_id: int,
    *,
    client: Any = None,
) -> bool:
    """Stamp resolved_by_job_id + resolved_at on a recovered parent ops_jobs row."""
    if not parent_job_id:
        return False
    sb = client or _get_client()
    if sb is None:
        return False
    try:
        sb.table("ops_jobs").update(
            {
                "resolved_by_job_id": int(resolved_by_job_id),
                "resolved_at": datetime.now(timezone.utc).isoformat(),
            }
        ).eq("id", int(parent_job_id)).execute()
        return True
    except Exception as exc:
        msg = str(exc)
        if "42703" not in msg and "resolved_by_job_id" not in msg:
            _warn_db_error("stamp_parent_job_resolved", exc)
        return False
