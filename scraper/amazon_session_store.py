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
from profile_lock import ProfileLock

BUCKET_NAME = "bot-sessions"
OBJECT_NAME = "amazon_session_slim.json"
OMS_OBJECT_NAME = "oms_session_slim.json"
SELLERFLEX_OBJECT_NAME = "sellerflex_session_slim.json"
AMAZON_DF_OBJECT_NAME = "amazon_df_session_slim.json"
FIRSTCRY_OBJECT_NAME = "firstcry_session_slim.json"
FLIPKART_OBJECT_NAME = "flipkart_session_slim.json"
ORDER_CONFIG_OBJECT = "order_automation_config.json"
ORDER_SCHEDULES_OBJECT = "order_schedules.json"
KPI_SELLERFLEX_OBJECT = "kpi_sellerflex.json"
KPI_OMS_OBJECT = "kpi_oms_new.json"
LAST_RAN_SLOTS_OBJECT = "last_ran_slots.json"
STUCK_BATCHES_OBJECT = "stuck_batches.json"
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
    *,
    preserve_origins: bool = False,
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
    origins_out: list[dict[str, Any]] = []
    if preserve_origins and isinstance(raw_state, dict):
        for orig in raw_state.get("origins") or []:
            if not isinstance(orig, dict):
                continue
            ourl = str(orig.get("origin") or "")
            if flt and flt not in ourl.lower():
                continue
            ls = [
                e for e in (orig.get("localStorage") or [])
                if isinstance(e, dict) and len(str(e.get("value") or "")) <= 100_000
            ]
            if ls:
                origins_out.append({"origin": ourl, "localStorage": ls})
    return {"cookies": cleaned, "origins": origins_out}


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
    *,
    source: str = "runner_sync",
    preserve_origins: bool | None = None,
) -> int:
    """Slim and upload refreshed cookies to private Supabase Storage bucket."""
    if isinstance(state_or_path, Path):
        raw = json.loads(state_or_path.read_text(encoding="utf-8"))
    else:
        raw = state_or_path

    keep_origins = bool(object_name == FIRSTCRY_OBJECT_NAME) if preserve_origins is None else bool(preserve_origins)
    slim = slim_storage_state(raw, domain_filter=domain_filter, preserve_origins=keep_origins)
    if not slim["cookies"]:
        raise ValueError(f"No '{domain_filter}' cookies present to save.")
    slim["source"] = source
    if source == "manual_relogin":
        slim["manual_relogin_ts"] = int(time.time())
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
                "times": ["09:05"],
                "dates": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
            },
            "df": {
                "enabled": True,
                "times": ["09:10", "13:00", "13:45"],
                "dates": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
            },
            "flipkart": {
                "enabled": True,
                "times": ["09:15", "11:30", "13:45"],
                "dates": {"today": True, "tomorrow": True, "future": False, "future_date": ""},
            },
        },
        "kpi_snapshot": {"updated_at": None, "sellerflex": {}, "oms_new": {}},
        "last_ran_slots": {},
        "updated_at": None,
        "updated_by": None,
    }


def _download_json_obj(client: Any, object_name: str) -> dict[str, Any] | None:
    try:
        raw = client.storage.from_(BUCKET_NAME).download(object_name)
        if raw:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                return parsed
    except Exception:
        pass
    return None


def _upload_json_obj(client: Any, object_name: str, payload_dict: dict[str, Any]) -> None:
    buckets = [b.name for b in client.storage.list_buckets()]
    if BUCKET_NAME not in buckets:
        client.storage.create_bucket(BUCKET_NAME, options={"public": False})
    payload = json.dumps(payload_dict, separators=(",", ":")).encode("utf-8")
    client.storage.from_(BUCKET_NAME).upload(
        object_name,
        payload,
        {"content-type": "application/json", "upsert": "true"},
    )


def _merge_schedule_into_config(base: dict[str, Any], parsed: dict[str, Any] | None) -> None:
    if not isinstance(parsed, dict):
        return
    if isinstance(parsed.get("sellerflex_dates"), dict):
        base["sellerflex_dates"] = {**base.get("sellerflex_dates", {}), **parsed["sellerflex_dates"]}
    if isinstance(parsed.get("channels"), dict):
        for ck, cdef in base["channels"].items():
            if isinstance(parsed["channels"].get(ck), dict):
                merged = {**cdef, **parsed["channels"][ck]}
                if isinstance(parsed["channels"][ck].get("dates"), dict):
                    merged["dates"] = {**cdef["dates"], **parsed["channels"][ck]["dates"]}
                base["channels"][ck] = merged
    for scalar in ("updated_at", "updated_by"):
        if scalar in parsed and parsed[scalar] is not None:
            base[scalar] = parsed[scalar]


def read_order_config() -> dict[str, Any]:
    """Read unified view by composing split race-free JSON blobs over legacy order_automation_config.json."""
    base = default_order_config()
    client = _get_supabase_client()
    if client is None:
        return base
    legacy = _download_json_obj(client, ORDER_CONFIG_OBJECT)
    if legacy:
        _merge_schedule_into_config(base, legacy)
        for key in ("kpi_snapshot", "last_ran_slots"):
            if isinstance(legacy.get(key), dict):
                base[key] = {**base.get(key, {}), **legacy[key]}

    sched = _download_json_obj(client, ORDER_SCHEDULES_OBJECT)
    _merge_schedule_into_config(base, sched)

    sf_kpi = _download_json_obj(client, KPI_SELLERFLEX_OBJECT)
    oms_kpi = _download_json_obj(client, KPI_OMS_OBJECT)
    if sf_kpi or oms_kpi:
        snap = dict(base.get("kpi_snapshot") or {})
        if sf_kpi:
            snap["sellerflex"] = sf_kpi
            if sf_kpi.get("updated_at"):
                snap["updated_at"] = sf_kpi["updated_at"]
        if oms_kpi:
            snap["oms_new"] = oms_kpi.get("data", oms_kpi)
            if oms_kpi.get("updated_at"):
                snap["updated_at"] = oms_kpi["updated_at"]
        base["kpi_snapshot"] = snap

    last_ran = _download_json_obj(client, LAST_RAN_SLOTS_OBJECT)
    if last_ran:
        base["last_ran_slots"] = {**base.get("last_ran_slots", {}), **last_ran}
    return base


def write_order_config(cfg: dict[str, Any]) -> None:
    """Persist schedule/last_ran_slots cleanly (never overwrites split KPI blobs)."""
    client = _get_supabase_client()
    if client is None:
        return
    try:
        if isinstance(cfg.get("last_ran_slots"), dict):
            _upload_json_obj(client, LAST_RAN_SLOTS_OBJECT, cfg["last_ran_slots"])
    except Exception as exc:
        print(f"Note: could not update {LAST_RAN_SLOTS_OBJECT} ({exc})")


def update_last_ran_slot(slot_updates: dict[str, str]) -> dict[str, str]:
    """Atomically patch last_ran_slots.json under a local lock without touching schedules or KPIs."""
    client = _get_supabase_client()
    if client is None or not slot_updates:
        return {}
    try:
        with ProfileLock("state_last_ran", timeout_sec=30.0):
            cur = _download_json_obj(client, LAST_RAN_SLOTS_OBJECT) or {}
            if not cur:
                legacy = _download_json_obj(client, ORDER_CONFIG_OBJECT) or {}
                if isinstance(legacy.get("last_ran_slots"), dict):
                    cur = dict(legacy["last_ran_slots"])
            cur.update(slot_updates)
            _upload_json_obj(client, LAST_RAN_SLOTS_OBJECT, cur)
            return cur
    except Exception as exc:
        print(f"Note: could not patch {LAST_RAN_SLOTS_OBJECT} ({exc})")
        return {}


def update_order_kpi_snapshot(section: str, data: dict[str, Any]) -> None:
    """Write strictly to kpi_sellerflex.json or kpi_oms_new.json — never overwrites schedules or other sections."""
    client = _get_supabase_client()
    if client is None:
        return
    ts = datetime.now(timezone.utc).isoformat()
    try:
        if section == "sellerflex":
            payload = {**data, "updated_at": data.get("updated_at") or ts}
            _upload_json_obj(client, KPI_SELLERFLEX_OBJECT, payload)
        else:
            payload = {"updated_at": ts, "data": data}
            _upload_json_obj(client, KPI_OMS_OBJECT, payload)
    except Exception as exc:
        print(f"Note: could not update KPI section '{section}' ({exc})")


def read_stuck_batches() -> dict[str, float]:
    client = _get_supabase_client()
    if client is None:
        return {}
    raw = _download_json_obj(client, STUCK_BATCHES_OBJECT) or {}
    now_ts = time.time()
    return {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float)) and float(v) > now_ts}


def mark_batch_cooldown(key: str, cooldown_minutes: int = 60) -> None:
    client = _get_supabase_client()
    if client is None or not key:
        return
    try:
        with ProfileLock("state_stuck_batches", timeout_sec=20.0):
            cur = read_stuck_batches()
            cur[str(key)] = time.time() + cooldown_minutes * 60
            _upload_json_obj(client, STUCK_BATCHES_OBJECT, cur)
    except Exception as exc:
        print(f"Note: could not save stuck batch cooldown ({exc})")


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


_GLOBAL_BROWSER_LOCK: ProfileLock | None = None
_GLOBAL_BROWSER_DEPTH = 0


def _acquire_global_browser_lock(timeout_sec: float = 360.0) -> bool:
    """Serialize Chromium launches across all local bot processes when SINGLE_BROWSER_MODE=1."""
    global _GLOBAL_BROWSER_LOCK, _GLOBAL_BROWSER_DEPTH
    if os.name != "nt":
        return False
    sbm_raw = os.getenv("SINGLE_BROWSER_MODE", "").strip().lower()
    runner_env = Path(r"C:\ehomekart-runner\.env")
    if runner_env.exists():
        try:
            for _ln in runner_env.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
                _s = _ln.strip()
                if _s.startswith("SINGLE_BROWSER_MODE=") and not _s.startswith("#"):
                    sbm_raw = _s.split("=", 1)[1].strip().strip('"').strip("'").lower()
        except Exception:
            pass
    if sbm_raw not in ("1", "true", "yes"):
        return False
    if _GLOBAL_BROWSER_DEPTH > 0:
        _GLOBAL_BROWSER_DEPTH += 1
        return True
    lock = ProfileLock("global_browser", timeout_sec=timeout_sec)
    try:
        # Fast non-blocking check first just to log cleanly when waiting
        fast = ProfileLock("global_browser", timeout_sec=0.0)
        try:
            fast.acquire()
            _GLOBAL_BROWSER_LOCK = fast
            _GLOBAL_BROWSER_DEPTH = 1
            return True
        except TimeoutError:
            print(f"[SINGLE_BROWSER_MODE] Waiting up to {timeout_sec:.0f}s for active browser job to finish...", flush=True)
        lock.acquire()
        _GLOBAL_BROWSER_LOCK = lock
        _GLOBAL_BROWSER_DEPTH = 1
        return True
    except Exception as exc:
        print(f"[SINGLE_BROWSER_MODE] global_browser lock error ({exc}); proceeding without global lock.", flush=True)
        return False


def _release_global_browser_lock() -> None:
    global _GLOBAL_BROWSER_LOCK, _GLOBAL_BROWSER_DEPTH
    if _GLOBAL_BROWSER_DEPTH <= 0:
        return
    _GLOBAL_BROWSER_DEPTH -= 1
    if _GLOBAL_BROWSER_DEPTH == 0 and _GLOBAL_BROWSER_LOCK is not None:
        lk = _GLOBAL_BROWSER_LOCK
        _GLOBAL_BROWSER_LOCK = None
        lk.release()


def _install_fast_route_blocker(context: Any) -> None:
    """Abort heavy non-essential assets (images, video/audio, webfonts) for faster, lighter runs."""
    if os.getenv("PW_BLOCK_HEAVY_ASSETS", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    try:
        def _handler(route: Any) -> None:
            try:
                if route.request.resource_type in ("image", "media", "font"):
                    route.abort()
                    return
            except Exception:
                pass
            try:
                route.continue_()
            except Exception:
                pass

        context.route("**/*", _handler)
    except Exception:
        pass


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
    ephemeral: bool = False,
    lock_timeout_sec: float = 120.0,
) -> tuple[Any | None, Any, str, Path | None]:
    """
    Open a portal Playwright BrowserContext using:
      1. Persistent Chrome profile under C:\\ehomekart-bot-profiles\\<profile_name> (Office PC),
         protected by a cross-process ProfileLock so parallel runners never collide on SingletonLock.
      2. Isolated ephemeral context seeded from cloud storage_state (when ephemeral=True or fallback).
    """
    vp = viewport or {"width": 1366, "height": 860}
    launch_args = list(args)
    if os.name != "nt" and "--no-sandbox" not in launch_args:
        launch_args.append("--no-sandbox")

    global_lock_held = _acquire_global_browser_lock(timeout_sec=max(float(lock_timeout_sec), 360.0))
    profile_dir = OFFICE_PROFILES_ROOT / profile_name
    if not ephemeral and os.name == "nt" and profile_dir.exists():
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
        lock = ProfileLock(f"profile_{profile_name}", timeout_sec=lock_timeout_sec)
        try:
            lock.acquire()
            context = playwright.chromium.launch_persistent_context(str(profile_dir), **launch_opts)
            setattr(context, "_ehk_profile_lock", lock)
            if global_lock_held:
                setattr(context, "_ehk_global_browser_lock_held", True)
            marker = profile_dir / ".last_cloud_sync_ts"
            local_ts = float(marker.read_text(encoding="utf-8").strip()) if marker.exists() else 0.0
            client = _get_supabase_client()
            cloud_ts = 0.0
            if client is not None and cloud_object_name:
                cloud_ts = _get_cloud_object_updated_ts(client, cloud_object_name)
                if cloud_ts > local_ts + 2:
                    try:
                        raw_bytes = client.storage.from_(BUCKET_NAME).download(cloud_object_name)
                        parsed = json.loads(raw_bytes.decode("utf-8"))
                        if isinstance(parsed, dict):
                            src_tag = str(parsed.get("source") or "")
                            manual_ts = float(parsed.get("manual_relogin_ts") or 0.0)
                            cookies = parsed.get("cookies") or []
                            if src_tag == "manual_relogin" and manual_ts > local_ts + 2 and cookies:
                                context.add_cookies(cookies)
                                print(f"Injected newer manual_relogin cookies from {cloud_object_name} into {profile_name}.")
                                marker.write_text(str(max(time.time(), manual_ts, cloud_ts)), encoding="utf-8")
                            else:
                                # Skip routine runner_sync cookies from the other PC to preserve localStorage & refresh tokens,
                                # and do NOT bump .last_cloud_sync_ts so a newer manual_relogin won't be masked.
                                pass
                    except Exception as exc:
                        print(f"Note: could not sync newer cloud cookies into {profile_name}: {exc}")
            try:
                setattr(context, "_ehk_cloud_loaded_ts", float(cloud_ts))
            except Exception:
                pass
            _install_fast_route_blocker(context)
            return None, context, f"office-profile:{profile_name}", profile_dir
        except Exception as exc:
            lock.release()
            print(f"Note: persistent profile {profile_name} unavailable/locked ({exc}); using cloud session.")

    resolved_session, source = load_cloud_session(
        cloud_object_name,
        env_keys,
        local_fallbacks,
        tmp_out,
        domain_filter=domain_filter,
    )
    try:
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
    except Exception:
        if global_lock_held:
            _release_global_browser_lock()
        raise
    if global_lock_held:
        setattr(context, "_ehk_global_browser_lock_held", True)
    _install_fast_route_blocker(context)
    try:
        client = _get_supabase_client()
        loaded_ts = _get_cloud_object_updated_ts(client, cloud_object_name) if (client is not None and cloud_object_name) else 0.0
        setattr(context, "_ehk_cloud_loaded_ts", float(loaded_ts))
    except Exception:
        pass
    return browser, context, source, None


def _is_context_on_auth_page(context: Any) -> bool:
    auth_tokens = ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge", "/users/sign_in")
    try:
        for pg in getattr(context, "pages", []) or []:
            u = (getattr(pg, "url", "") or "").lower()
            if any(tok in u for tok in auth_tokens):
                return True
    except Exception:
        pass
    return False


def close_portal_context(
    browser: Any | None,
    context: Any,
    *,
    cloud_object_name: str = "",
    domain_filter: str = "amazon.",
    profile_dir: Path | None = None,
    persist_cloud: bool = True,
    allow_ephemeral_persist: bool = False,
) -> None:
    can_persist = persist_cloud and cloud_object_name and (profile_dir is not None or allow_ephemeral_persist or os.name != "nt")
    if can_persist and _is_context_on_auth_page(context):
        print(f"Skipping {cloud_object_name} upload: context is currently on an auth/sign-in page.")
        can_persist = False
    if can_persist:
        try:
            loaded_ts = float(getattr(context, "_ehk_cloud_loaded_ts", 0.0) or 0.0)
            if loaded_ts > 0:
                client = _get_supabase_client()
                if client is not None:
                    cur_cloud_ts = _get_cloud_object_updated_ts(client, cloud_object_name)
                    if cur_cloud_ts > loaded_ts + 2.0:
                        print(
                            f"Skipping {cloud_object_name} upload: cloud session is newer than run start "
                            "(preserving Phone/Web Re-Login cookies)."
                        )
                        can_persist = False
        except Exception:
            pass
    if can_persist:
        try:
            saved_bytes = save_cloud_session(cloud_object_name, context.storage_state(), domain_filter=domain_filter)
            if saved_bytes:
                print(f"Synced {cloud_object_name} ({saved_bytes} bytes) to Supabase.")
                if profile_dir and profile_dir.exists():
                    (profile_dir / ".last_cloud_sync_ts").write_text(str(time.time()), encoding="utf-8")
        except Exception as exc:
            print(f"Note: could not sync {cloud_object_name} to Supabase: {exc}")
    lock = getattr(context, "_ehk_profile_lock", None)
    global_lock_held = bool(getattr(context, "_ehk_global_browser_lock_held", False))
    try:
        try:
            context.close()
        finally:
            if browser is not None:
                browser.close()
    finally:
        if lock is not None:
            lock.release()
        if global_lock_held:
            _release_global_browser_lock()
