"""
amazon_session_store.py - Shared cloud session loader/saver using Supabase private Storage.

Priority for loading Playwright storage_state:
  1. Supabase private bucket 'bot-sessions/<object_name>' (rolling cloud state)
  2. Environment variable fallbacks (e.g., AMAZON_SESSION_JSON / OMS_SESSION_JSON)
  3. Local fallback file paths
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from dotenv import load_dotenv

BUCKET_NAME = "bot-sessions"
OBJECT_NAME = "amazon_session_slim.json"
OMS_OBJECT_NAME = "oms_session_slim.json"
SELLERFLEX_OBJECT_NAME = "sellerflex_session_slim.json"
FLIPKART_OBJECT_NAME = "flipkart_session_slim.json"
ORDER_CONFIG_OBJECT = "order_automation_config.json"
OFFICE_ENV_FILE = Path(r"C:\ehomekart-runner\.env")
OFFICE_PROFILES_ROOT = Path(r"C:\ehomekart-bot-profiles")


def load_office_env(repo_env: Path | None = None) -> None:
    """Force UTF-8 stdio on Windows runners and load repo .env + C:\\ehomekart-runner\\.env."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if repo_env and repo_env.exists():
        load_dotenv(repo_env)
    else:
        load_dotenv()
    if OFFICE_ENV_FILE.exists():
        load_dotenv(OFFICE_ENV_FILE)


def _normalize_same_site(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in ("strict",):
        return "Strict"
    if s in ("none", "no_restriction"):
        return "None"
    return "Lax"


def slim_storage_state(
    raw_state: dict[str, Any] | list[dict[str, Any]],
    domain_filter: str = "amazon.",
) -> dict[str, Any]:
    """Normalize Playwright storage_state or Cookie-Editor JSON array keeping only target domain cookies."""
    cookies_in = raw_state if isinstance(raw_state, list) else raw_state.get("cookies", [])
    cleaned: list[dict[str, Any]] = []
    flt = domain_filter.lower()
    for c in cookies_in:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain") or "")
        if flt and flt not in domain.lower():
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
        item["expires"] = exp if isinstance(exp, (int, float)) and exp > 0 else -1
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


def load_cloud_session(
    object_name: str,
    env_keys: Sequence[str],
    local_fallbacks: Sequence[Path],
    tmp_out: Path,
    domain_filter: str = "amazon.",
) -> tuple[str, str]:
    """Resolve storage_state JSON path cleanly across Supabase bot-sessions, env vars, and local files."""
    client = _get_supabase_client()
    if client is not None:
        for attempt in range(2):
            try:
                raw_bytes = client.storage.from_(BUCKET_NAME).download(object_name)
                if raw_bytes:
                    parsed = json.loads(raw_bytes.decode("utf-8"))
                    if isinstance(parsed, dict) and parsed.get("cookies"):
                        tmp_out.parent.mkdir(parents=True, exist_ok=True)
                        tmp_out.write_bytes(raw_bytes)
                        return str(tmp_out), f"supabase:{BUCKET_NAME}/{object_name}"
                break
            except Exception as exc:
                if attempt == 0:
                    time.sleep(1.5)
                    continue
                print(f"Note: could not load {BUCKET_NAME}/{object_name} from Supabase ({exc}); trying fallback.")

    for env_key in env_keys:
        env_json = os.getenv(env_key, "").strip()
        if env_json:
            parsed = json.loads(env_json)
            slim = slim_storage_state(parsed, domain_filter=domain_filter)
            tmp_out.parent.mkdir(parents=True, exist_ok=True)
            tmp_out.write_text(json.dumps(slim, separators=(",", ":")), encoding="utf-8")
            return str(tmp_out), f"env:{env_key}"

    for candidate in local_fallbacks:
        if candidate.exists():
            return str(candidate), f"file:{candidate.name}"

    raise FileNotFoundError(
        f"Session '{object_name}' not found in Supabase bot-sessions, env {list(env_keys)}, or local files."
    )


def save_cloud_session(
    object_name: str,
    state_or_path: dict[str, Any] | Path,
    domain_filter: str = "amazon.",
) -> int:
    """Slim and upload refreshed cookies to private Supabase Storage bucket."""
    if isinstance(state_or_path, Path):
        raw = json.loads(state_or_path.read_text(encoding="utf-8"))
    else:
        raw = state_or_path

    slim = slim_storage_state(raw, domain_filter=domain_filter)
    if not slim["cookies"]:
        raise ValueError(f"No '{domain_filter}' cookies present to save.")
    payload = json.dumps(slim, separators=(",", ":")).encode("utf-8")

    client = _get_supabase_client()
    if client is None:
        return 0

    buckets = [b.name for b in client.storage.list_buckets()]
    if BUCKET_NAME not in buckets:
        client.storage.create_bucket(BUCKET_NAME, options={"public": False})

    client.storage.from_(BUCKET_NAME).upload(
        object_name,
        payload,
        {"content-type": "application/json", "upsert": "true"},
    )
    return len(payload)


def default_order_config() -> dict[str, Any]:
    return {
        "sellerflex_dates": {"today": True, "tomorrow": False, "future": False, "future_date": ""},
        "channels": {
            "flex": {
                "enabled": True,
                "times": ["09:00", "11:00", "13:00", "13:45", "14:15", "14:45", "15:30", "15:45"],
                "dates": {"today": True, "tomorrow": False, "future": False, "future_date": ""},
            },
            "fc": {
                "enabled": True,
                "times": ["09:00"],
                "dates": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
            },
            "df": {
                "enabled": True,
                "times": ["09:00", "13:00", "13:45"],
                "dates": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
            },
            "flipkart": {
                "enabled": True,
                "times": ["09:00", "11:30", "13:45"],
                "dates": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
            },
        },
        "kpi_snapshot": {"updated_at": None, "sellerflex": {}, "oms_new": {}},
        "last_ran_slots": {},
        "updated_at": None,
        "updated_by": None,
    }


def read_order_config() -> dict[str, Any]:
    base = default_order_config()
    client = _get_supabase_client()
    if client is None:
        return base
    try:
        raw = client.storage.from_(BUCKET_NAME).download(ORDER_CONFIG_OBJECT)
        if raw:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                for key in ("sellerflex_dates", "kpi_snapshot", "last_ran_slots"):
                    if isinstance(parsed.get(key), dict):
                        base[key] = {**base.get(key, {}), **parsed[key]}
                if isinstance(parsed.get("channels"), dict):
                    for ck, cdef in base["channels"].items():
                        if isinstance(parsed["channels"].get(ck), dict):
                            merged = {**cdef, **parsed["channels"][ck]}
                            if isinstance(parsed["channels"][ck].get("dates"), dict):
                                merged["dates"] = {**cdef["dates"], **parsed["channels"][ck]["dates"]}
                            base["channels"][ck] = merged
                for scalar in ("updated_at", "updated_by"):
                    if scalar in parsed:
                        base[scalar] = parsed[scalar]
    except Exception:
        pass
    return base


def write_order_config(cfg: dict[str, Any]) -> None:
    client = _get_supabase_client()
    if client is None:
        return
    try:
        buckets = [b.name for b in client.storage.list_buckets()]
        if BUCKET_NAME not in buckets:
            client.storage.create_bucket(BUCKET_NAME, options={"public": False})
        payload = json.dumps(cfg, separators=(",", ":")).encode("utf-8")
        client.storage.from_(BUCKET_NAME).upload(
            ORDER_CONFIG_OBJECT,
            payload,
            {"content-type": "application/json", "upsert": "true"},
        )
    except Exception as exc:
        print(f"Note: could not update {ORDER_CONFIG_OBJECT} ({exc})")


def update_order_kpi_snapshot(section: str, data: dict[str, Any]) -> None:
    cfg = read_order_config()
    snap = cfg.get("kpi_snapshot") or {}
    snap[section] = data
    snap["updated_at"] = datetime.now(timezone.utc).isoformat()
    cfg["kpi_snapshot"] = snap
    write_order_config(cfg)


def load_amazon_session(local_fallbacks: list[Path], tmp_out: Path) -> tuple[str, str]:
    return load_cloud_session(
        OBJECT_NAME,
        ("AMAZON_ADS_SESSION_JSON", "AMAZON_SESSION_JSON"),
        local_fallbacks,
        tmp_out,
        domain_filter="amazon.",
    )


def save_amazon_session_to_supabase(state_or_path: dict[str, Any] | Path) -> int:
    return save_cloud_session(OBJECT_NAME, state_or_path, domain_filter="amazon.")


def launch_chromium(playwright: Any, *, headless: bool = True, args: list[str] | None = None) -> Any:
    """Launch Playwright Chromium, falling back to system Chrome if Playwright cache is absent."""
    base_args = list(args or [])
    if os.name != "nt" and "--no-sandbox" not in base_args:
        base_args.append("--no-sandbox")
    try:
        return playwright.chromium.launch(headless=headless, args=base_args)
    except Exception as first_exc:
        for chrome_bin in ("/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"):
            if Path(chrome_bin).exists():
                return playwright.chromium.launch(
                    executable_path=chrome_bin,
                    headless=headless,
                    args=base_args,
                )
        raise first_exc


def _get_cloud_object_updated_ts(client: Any, object_name: str) -> float:
    try:
        items = client.storage.from_(BUCKET_NAME).list(options={"search": object_name})
        for it in items or []:
            if it.get("name") == object_name and it.get("updated_at"):
                dt = datetime.fromisoformat(str(it["updated_at"]).replace("Z", "+00:00"))
                return dt.timestamp()
    except Exception:
        pass
    return 0.0


def open_portal_context(
    playwright: Any,
    *,
    profile_name: str,
    cloud_object_name: str,
    env_keys: Sequence[str],
    local_fallbacks: Sequence[Path],
    tmp_out: Path,
    domain_filter: str = "amazon.",
    headless: bool = True,
    viewport: dict[str, int] | None = None,
    accept_downloads: bool = False,
    user_agent: str | None = None,
    args: Sequence[str] = (),
) -> tuple[Any | None, Any, str, Path | None]:
    """
    Open a portal Playwright BrowserContext using:
      1. Persistent Chrome profile under C:\\ehomekart-bot-profiles\\<profile_name> (Office PC)
         — also pulls any newer Phone/Web Re-Login cookies from Supabase Storage!
      2. Automatic fallback to cloud storage_state + launch_chromium (GitHub Cloud / laptop / locked profile).
    """
    vp = viewport or {"width": 1366, "height": 860}
    launch_args = list(args)
    if os.name != "nt" and "--no-sandbox" not in launch_args:
        launch_args.append("--no-sandbox")

    profile_dir = OFFICE_PROFILES_ROOT / profile_name
    if os.name == "nt" and profile_dir.exists():
        chrome_exe = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        launch_opts: dict[str, Any] = {
            "headless": headless,
            "viewport": vp,
            "locale": "en-IN",
            "timezone_id": "Asia/Kolkata",
            "accept_downloads": accept_downloads,
            "args": launch_args,
        }
        if user_agent:
            launch_opts["user_agent"] = user_agent
        if chrome_exe.exists():
            launch_opts["executable_path"] = str(chrome_exe)
        try:
            context = playwright.chromium.launch_persistent_context(str(profile_dir), **launch_opts)
            marker = profile_dir / ".last_cloud_sync_ts"
            local_ts = float(marker.read_text(encoding="utf-8").strip()) if marker.exists() else 0.0
            client = _get_supabase_client()
            if client is not None and cloud_object_name:
                cloud_ts = _get_cloud_object_updated_ts(client, cloud_object_name)
                if cloud_ts > local_ts + 2:
                    try:
                        raw_bytes = client.storage.from_(BUCKET_NAME).download(cloud_object_name)
                        parsed = json.loads(raw_bytes.decode("utf-8"))
                        cookies = parsed.get("cookies") if isinstance(parsed, dict) else []
                        if cookies:
                            context.add_cookies(cookies)
                            print(f"Injected newer Phone/Web session cookies from {cloud_object_name} into {profile_name}.")
                            marker.write_text(str(time.time()), encoding="utf-8")
                    except Exception as exc:
                        print(f"Note: could not sync newer cloud cookies into {profile_name}: {exc}")
            return None, context, f"office-profile:{profile_name}", profile_dir
        except Exception as exc:
            print(f"Note: persistent profile {profile_name} unavailable/locked ({exc}); using cloud session.")

    resolved_session, source = load_cloud_session(
        cloud_object_name,
        env_keys,
        local_fallbacks,
        tmp_out,
        domain_filter=domain_filter,
    )
    browser = launch_chromium(playwright, headless=headless, args=launch_args)
    ctx_opts: dict[str, Any] = {
        "storage_state": resolved_session,
        "viewport": vp,
        "locale": "en-IN",
        "timezone_id": "Asia/Kolkata",
        "accept_downloads": accept_downloads,
    }
    if user_agent:
        ctx_opts["user_agent"] = user_agent
    context = browser.new_context(**ctx_opts)
    return browser, context, source, None


def close_portal_context(
    browser: Any | None,
    context: Any,
    *,
    cloud_object_name: str = "",
    domain_filter: str = "amazon.",
    profile_dir: Path | None = None,
    persist_cloud: bool = True,
) -> None:
    if persist_cloud and cloud_object_name:
        try:
            saved_bytes = save_cloud_session(cloud_object_name, context.storage_state(), domain_filter=domain_filter)
            if saved_bytes:
                print(f"Synced {cloud_object_name} ({saved_bytes} bytes) to Supabase.")
                if profile_dir and profile_dir.exists():
                    (profile_dir / ".last_cloud_sync_ts").write_text(str(time.time()), encoding="utf-8")
        except Exception as exc:
            print(f"Note: could not sync {cloud_object_name} to Supabase: {exc}")
    try:
        context.close()
    finally:
        if browser is not None:
            browser.close()
