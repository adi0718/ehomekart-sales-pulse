"""
amazon_session_store.py - Shared Amazon session loader/saver using Supabase private Storage.

Priority for loading Playwright storage_state:
  1. Supabase private bucket 'bot-sessions/amazon_session_slim.json' (rolling cloud state)
  2. Environment variable AMAZON_ADS_SESSION_JSON / AMAZON_SESSION_JSON
  3. Local fallback file paths (amazon_session_slim.json / amazon_session.json)
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BUCKET_NAME = "bot-sessions"
OBJECT_NAME = "amazon_session_slim.json"


def _normalize_same_site(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in ("strict",):
        return "Strict"
    if s in ("none", "no_restriction"):
        return "None"
    return "Lax"


def slim_storage_state(raw_state: dict[str, Any] | list[dict[str, Any]]) -> dict[str, Any]:
    """Normalize Playwright storage_state or Cookie-Editor JSON array to slim Amazon cookies."""
    cookies_in = raw_state if isinstance(raw_state, list) else raw_state.get("cookies", [])
    cleaned: list[dict[str, Any]] = []
    for c in cookies_in:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain") or "")
        if "amazon." not in domain.lower():
            continue
        item: dict[str, Any] = {
            "name": str(c.get("name") or ""),
            "value": str(c.get("value") or ""),
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", True)),
            "sameSite": _normalize_same_site(c.get("sameSite")),
        }
        exp = c.get("expires", c.get("expirationDate"))
        if isinstance(exp, (int, float)) and exp > 0:
            item["expires"] = exp
        else:
            item["expires"] = -1
        if item["name"]:
            cleaned.append(item)
    return {"cookies": cleaned, "origins": []}


def _get_supabase_client():
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return None
    from supabase import create_client

    return create_client(url, key)


def load_amazon_session(local_fallbacks: list[Path], tmp_out: Path) -> tuple[str, str]:
    """Resolve Amazon storage_state JSON path cleanly across cloud bucket, env, and local files."""
    client = _get_supabase_client()
    if client is not None:
        try:
            raw_bytes = client.storage.from_(BUCKET_NAME).download(OBJECT_NAME)
            if raw_bytes:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(parsed, dict) and parsed.get("cookies"):
                    tmp_out.parent.mkdir(parents=True, exist_ok=True)
                    tmp_out.write_bytes(raw_bytes)
                    return str(tmp_out), f"supabase:{BUCKET_NAME}/{OBJECT_NAME}"
        except Exception as exc:
            print(f"Note: could not load {BUCKET_NAME}/{OBJECT_NAME} from Supabase ({exc}); trying fallback.")

    for env_key in ("AMAZON_ADS_SESSION_JSON", "AMAZON_SESSION_JSON"):
        env_json = os.getenv(env_key, "").strip()
        if env_json:
            parsed = json.loads(env_json)
            slim = slim_storage_state(parsed)
            tmp_out.parent.mkdir(parents=True, exist_ok=True)
            tmp_out.write_text(json.dumps(slim, separators=(",", ":")), encoding="utf-8")
            return str(tmp_out), f"env:{env_key}"

    for candidate in local_fallbacks:
        if candidate.exists():
            return str(candidate), f"file:{candidate.name}"

    raise FileNotFoundError(
        "Amazon session not found in Supabase bot-sessions, env AMAZON_SESSION_JSON, or local files."
    )


def save_amazon_session_to_supabase(state_or_path: dict[str, Any] | Path) -> int:
    """Slim and upload refreshed Amazon cookies to private Supabase Storage bucket."""
    if isinstance(state_or_path, Path):
        raw = json.loads(state_or_path.read_text(encoding="utf-8"))
    else:
        raw = state_or_path

    slim = slim_storage_state(raw)
    if not slim["cookies"]:
        raise ValueError("No Amazon cookies present to save.")
    payload = json.dumps(slim, separators=(",", ":")).encode("utf-8")

    client = _get_supabase_client()
    if client is None:
        return 0

    buckets = [b.name for b in client.storage.list_buckets()]
    if BUCKET_NAME not in buckets:
        client.storage.create_bucket(BUCKET_NAME, options={"public": False})

    client.storage.from_(BUCKET_NAME).upload(
        OBJECT_NAME,
        payload,
        {"content-type": "application/json", "upsert": "true"},
    )
    return len(payload)
