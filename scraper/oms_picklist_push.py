"""
oms_picklist_push.py - Direct Seller Flex -> OMSGuru `savePicklist` pusher.

Mirrors the exact `fetchPicklist()` -> `POST /channel_api/savePicklist` wire format
from the OMSGURU Chrome extension (`C:\\OMSguru extansion v244\\release\\background.js`)
using an already-authenticated Playwright Seller Flex `BrowserContext`.

Strictly NEVER calls `/channel_api/login`, `/channel_api/logout`,
`/channel_api/ping`, or `/channel_api/fetchCommands`.

Usage:
  python scraper/oms_picklist_push.py --dry-run
  python scraper/oms_picklist_push.py --push-live
"""

from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

import requests
from playwright.sync_api import BrowserContext, sync_playwright

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import (
    BUCKET_NAME,
    OMS_OBJECT_NAME,
    SELLERFLEX_OBJECT_NAME,
    _get_supabase_client,
    close_portal_context,
    load_office_env,
    open_portal_context,
)
from ops_journal import record_attention

OMSGURU_SAVE_PICKLIST_URL = "https://client.omsguru.com/channel_api/savePicklist"
SELLERFLEX_ACTIVE_LISTS_URL = "https://sellerflex.amazon.in/api/pick/lists/active"
SELLERFLEX_TASK_DETAILS_URL = "https://sellerflex.amazon.in/pick/pickTaskDetails?pickTaskId="

LOCAL_SESSION_FILE = SCRAPER_DIR / "sellerflex_session.json"
LOCAL_SLIM_FILE = SCRAPER_DIR / "sellerflex_session_slim.json"
TMP_SESSION_FILE = SCRAPER_DIR / "_tmp_sellerflex_push_session.json"

_HANDLEBARS_RE = re.compile(
    r'<script[^>]*\bid=["\']handlebars-page-content["\'][^>]*>(.*?)</script>',
    re.I | re.S,
)


class _PickTaskParser(HTMLParser):
    """Parse `data-picktaskid` and `was-pick-status-card` `<a>` shipment IDs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.picklist_name: str = ""
        self.shipment_ids: list[str] = []
        self._card_depth: int = 0
        self._in_anchor: bool = False
        self._anchor_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if attr_map.get("id") == "was-pick-task-details" and attr_map.get("data-picktaskid"):
            self.picklist_name = attr_map["data-picktaskid"].strip()

        if self._card_depth > 0:
            if t == "div":
                self._card_depth += 1
            elif t == "a":
                self._in_anchor = True
                self._anchor_buf = []
            return

        if t == "div":
            classes = attr_map.get("class", "").split()
            if "was-pick-status-card" in classes:
                self._card_depth = 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._in_anchor and t == "a":
            txt = "".join(self._anchor_buf).strip()
            if txt:
                self.shipment_ids.append(txt)
            self._in_anchor = False
            self._anchor_buf = []
        if self._card_depth > 0 and t == "div":
            self._card_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_anchor:
            self._anchor_buf.append(data)


def parse_picktask_html(html: str) -> tuple[str, list[str]]:
    """Extract (picklistName, shipmentIds) from Seller Flex pickTaskDetails HTML."""
    m = _HANDLEBARS_RE.search(html or "")
    fragment = m.group(1).strip() if m else (html or "")
    parser = _PickTaskParser()
    parser.feed(fragment)
    parser.close()
    seen: set[str] = set()
    unique_shipments: list[str] = []
    for sid in parser.shipment_ids:
        if sid not in seen:
            seen.add(sid)
            unique_shipments.append(sid)
    return parser.picklist_name, unique_shipments


def _resolve_ext_version() -> str:
    """Auto-read latest installed OMSGuru extension manifest version if present."""
    env_ver = os.getenv("OMSGURU_EXT_VERSION", "").strip() or "1.0.244"
    best_tuple: tuple[int, ...] = tuple(int(x) for x in env_ver.split(".") if x.isdigit())
    best_ver = env_ver
    if os.name == "nt":
        for manifest_path in Path("C:/").glob("OMSguru extansion*/release/manifest.json"):
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
                ver = str(data.get("version") or "").strip()
                if ver:
                    vt = tuple(int(x) for x in ver.split(".") if x.isdigit())
                    if vt > best_tuple:
                        best_tuple = vt
                        best_ver = ver
            except Exception:
                continue
    return best_ver


def _load_ext_config() -> dict[str, Any] | None:
    client_id_raw = os.getenv("OMSGURU_EXT_CLIENT_ID", "").strip().strip("'\"")
    uuid_val = os.getenv("OMSGURU_EXT_UUID", "").strip()
    unique_key = os.getenv("OMSGURU_EXT_UNIQUE_KEY", "").strip()
    company_id = os.getenv("OMSGURU_EXT_COMPANY_ID", "").strip()
    if not (client_id_raw and uuid_val and unique_key and company_id):
        return None
    if not client_id_raw.isdigit() or int(client_id_raw) <= 0:
        print(
            f"[oms_picklist_push] Warning: Invalid OMSGURU_EXT_CLIENT_ID={client_id_raw!r} "
            "(must be a positive integer > 0); skipping."
        )
        return None
    return {
        "client_id": int(client_id_raw),
        "uuid": uuid_val,
        "unique_key": unique_key,
        "channel_company_id": company_id,
        "version": _resolve_ext_version(),
    }


def _fetch_active_picklist_ids(context: BrowserContext) -> list[str]:
    resp = context.request.get(
        SELLERFLEX_ACTIVE_LISTS_URL,
        headers={"Accept": "application/json, text/plain, */*"},
        timeout=25000,
    )
    if not resp.ok:
        raise RuntimeError(f"Seller Flex active picklists HTTP {resp.status}")
    body_text = resp.text()
    try:
        items = json.loads(body_text)
    except Exception as exc:
        raise RuntimeError(f"Seller Flex active picklists returned non-JSON (session expired?): {exc}")
    if not isinstance(items, list):
        raise RuntimeError(f"Unexpected active picklists payload type: {type(items).__name__}")
    ids: list[str] = []
    for item in items:
        if isinstance(item, dict) and item.get("id"):
            ids.append(str(item["id"]).strip())
    return ids


def _fetch_picklist_payload(context: BrowserContext, picklist_id: str) -> dict[str, Any] | None:
    url = f"{SELLERFLEX_TASK_DETAILS_URL}{picklist_id}"
    resp = context.request.get(
        url,
        headers={
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9"
            )
        },
        timeout=25000,
    )
    if not resp.ok:
        raise RuntimeError(f"pickTaskDetails({picklist_id}) HTTP {resp.status}")
    html = resp.text()
    picklist_name, shipment_ids = parse_picktask_html(html)
    if not picklist_name:
        print(f"[oms_picklist_push] Warning: could not parse data-picktaskid for picklist {picklist_id}; skipping.")
        return None
    return {
        "picklist_id": picklist_id,
        "picklistName": picklist_name,
        "shipmentIds": shipment_ids,
    }


def _load_omsguru_cookies() -> dict[str, str]:
    """
    Load OMSGuru session cookies (e.g. `om_client`) from Supabase cloud session
    or local fallback so `channel_api/savePicklist` authenticates without opening
    a second Chrome browser.
    """
    sources: list[dict[str, Any]] = []
    try:
        client = _get_supabase_client()
        if client is not None:
            raw = client.storage.from_(BUCKET_NAME).download(OMS_OBJECT_NAME)
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                sources.append(parsed)
    except Exception as exc:
        print(f"[oms_picklist_push] Note: cloud OMSGuru cookie load skipped ({exc})")

    for cand in (SCRAPER_DIR / "oms_session_slim.json", SCRAPER_DIR / "oms_session.json"):
        if cand.exists():
            try:
                parsed = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    sources.append(parsed)
            except Exception:
                continue

    cookies: dict[str, str] = {}
    for state in sources:
        for c in state.get("cookies") or []:
            if not isinstance(c, dict):
                continue
            dom = str(c.get("domain") or "").lower()
            name = str(c.get("name") or "").strip()
            val = str(c.get("value") or "")
            if name and "omsguru" in dom and name not in cookies:
                cookies[name] = val
    return cookies


def push_active_picklists_to_oms(
    context: BrowserContext,
    picklist_ids: list[str] | None = None,
    *,
    dry_run: bool = False,
    max_picklists: int | None = None,
) -> dict[str, Any]:
    """Fetch active Seller Flex picklists and POST each to OMSGuru `savePicklist`."""
    cfg = _load_ext_config()
    if cfg is None:
        print("[oms_picklist_push] OMSGURU_EXT_* env vars not configured; skipping OMSGuru push.")
        return {"skipped": True, "reason": "missing_config", "pushed": 0, "picklists": []}

    target_ids = list(picklist_ids) if picklist_ids is not None else _fetch_active_picklist_ids(context)
    if max_picklists is not None and max_picklists > 0:
        target_ids = target_ids[:max_picklists]

    if not target_ids:
        print("[oms_picklist_push] No active Seller Flex picklists found.")
        return {"skipped": False, "pushed": 0, "picklists": [], "responses": []}

    parsed_items: list[dict[str, Any]] = []
    for pid in target_ids:
        item = _fetch_picklist_payload(context, pid)
        if item is not None:
            parsed_items.append(item)

    if dry_run:
        return {
            "skipped": False,
            "dry_run": True,
            "config": {
                "client_id": cfg["client_id"],
                "uuid": {"set": bool(cfg["uuid"]), "len": len(str(cfg["uuid"]))},
                "unique_key": {"set": bool(cfg["unique_key"]), "len": len(str(cfg["unique_key"]))},
                "channel_company_id": cfg["channel_company_id"],
                "version": cfg["version"],
            },
            "pushed": 0,
            "picklists": parsed_items,
            "responses": [],
        }

    pushed = 0
    responses: list[dict[str, Any]] = []
    stopped_reason = ""
    oms_cookies = _load_omsguru_cookies()
    if "om_client" not in oms_cookies:
        print("[oms_picklist_push] Warning: OMSGuru 'om_client' cookie not found; savePicklist may return Invalid Client 0.")

    for item in parsed_items:
        picklist_json = json.dumps(
            {"picklistName": item["picklistName"], "shipmentIds": item["shipmentIds"]},
            separators=(",", ":"),
        )
        post_body = {
            "picklist_data": picklist_json,
            "client_id": cfg["client_id"],
            "uuid": cfg["uuid"],
            "domain": "sellerflex.amazon.in",
            "version": cfg["version"],
            "unique_key": cfg["unique_key"],
            "channel_company_id": cfg["channel_company_id"],
        }

        res = None
        last_exc: Exception | None = None
        for attempt in range(1, 4):
            try:
                res = requests.post(
                    OMSGURU_SAVE_PICKLIST_URL,
                    headers={"Content-type": "application/json;charset=UTF-8"},
                    cookies=oms_cookies,
                    json=post_body,
                    timeout=15,
                )
                last_exc = None
                break
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 3:
                    print(
                        f"[oms_picklist_push] Transient HTTP error on attempt {attempt}/3 "
                        f"({type(exc).__name__}); retrying in 2s..."
                    )
                    time.sleep(2)
        if res is None or last_exc is not None:
            stopped_reason = f"HTTP request error after 3 attempts: {last_exc}"
            print(f"[oms_picklist_push] Warning: {stopped_reason}; stopping immediately.")
            break

        if res.status_code >= 400:
            stopped_reason = f"HTTP {res.status_code}: {res.text[:250]}"
            print(f"[oms_picklist_push] Warning: OMSGuru savePicklist returned {stopped_reason}; stopping immediately.")
            break

        try:
            resp_json = res.json()
        except Exception:
            stopped_reason = f"Non-JSON response (HTTP {res.status_code}): {res.text[:250]}"
            print(f"[oms_picklist_push] Warning: {stopped_reason}; stopping immediately.")
            break

        responses.append({"picklistName": item["picklistName"], "response": resp_json})
        err_val = resp_json.get("error") if isinstance(resp_json, dict) else None

        if err_val == -0.9 or str(err_val) == "-0.9":
            stopped_reason = f"OMSGuru extension version {cfg['version']} outdated (-0.9)"
            print(f"[oms_picklist_push] ERROR: {stopped_reason}: {resp_json}")
            record_attention(
                "worker_error",
                channel="sellerflex",
                summary=f"OMSGuru savePicklist returned -0.9 (version {cfg['version']} outdated).",
                details={"response": resp_json, "version": cfg["version"]},
            )
            break

        if err_val == -0.8 or str(err_val) == "-0.8":
            stopped_reason = "OMSGuru rejected channel UUID (-0.8)"
            print(f"[oms_picklist_push] Warning: {stopped_reason}; stopping immediately without login/logout.")
            break

        if (isinstance(err_val, (int, float)) and err_val < 0) or (
            isinstance(resp_json, dict) and resp_json.get("success") is False
        ):
            stopped_reason = f"OMSGuru savePicklist error: {resp_json}"
            print(f"[oms_picklist_push] Warning: {stopped_reason}; stopping immediately.")
            break

        pushed += 1
        print(
            f"[oms_picklist_push] Pushed {item['picklistName']} ({len(item['shipmentIds'])} shipments) -> OMSGuru OK"
        )

    return {
        "skipped": False,
        "dry_run": False,
        "pushed": pushed,
        "picklists": parsed_items,
        "responses": responses,
        "stopped_reason": stopped_reason,
    }


def main() -> None:
    load_office_env(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Push active Seller Flex picklists to OMSGuru savePicklist.")
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--dry-run", action="store_true", help="Fetch & print parsed payload without POSTing.")
    mode_group.add_argument("--push-live", action="store_true", help="Send a single live savePicklist POST.")
    parser.add_argument("--picklist-ids", default="", help="Optional comma-separated Seller Flex picklist IDs.")
    parser.add_argument("--all", action="store_true", help="With --push-live, push all active picklists instead of 1.")
    args = parser.parse_args()

    explicit_ids = [x.strip() for x in args.picklist_ids.split(",") if x.strip()] if args.picklist_ids.strip() else None
    max_pl = None if (args.dry_run or args.all) else 1

    with sync_playwright() as p:
        browser = None
        ctx = None
        profile_dir = None
        try:
            browser, ctx, source, profile_dir = open_portal_context(
                p,
                profile_name="sellerflex",
                cloud_object_name=SELLERFLEX_OBJECT_NAME,
                env_keys=("SELLERFLEX_SESSION_JSON",),
                local_fallbacks=[LOCAL_SESSION_FILE, LOCAL_SLIM_FILE],
                tmp_out=TMP_SESSION_FILE,
                domain_filter="amazon.",
                headless=True,
                viewport={"width": 1280, "height": 800},
            )
            print(f"[oms_picklist_push] Loaded Seller Flex session from {source}")
            result = push_active_picklists_to_oms(
                ctx,
                picklist_ids=explicit_ids,
                dry_run=args.dry_run,
                max_picklists=max_pl,
            )
            print(json.dumps(result, indent=2, ensure_ascii=False))
        finally:
            if ctx is not None or browser is not None:
                close_portal_context(
                    browser,
                    ctx,
                    cloud_object_name=SELLERFLEX_OBJECT_NAME,
                    domain_filter="amazon.",
                    profile_dir=profile_dir,
                    persist_cloud=False,
                )


if __name__ == "__main__":
    main()
