"""Shared stdlib-only helpers for Amazon Ads API (India / EU) tooling.

Design invariants:
- Python stdlib only (no third-party dependencies).
- Credentials are read from process environment variables first, with an
  optional local --env-file fallback for manual testing.
- No secrets are ever printed, logged, or included in exception messages.
- All monetary values use Decimal (never float) for arithmetic and validation.
- All HTTP calls implement exponential backoff with jitter for 429 / 5xx errors
  and fail closed on ambiguous or error responses.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import os
import random
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_ENV_FILE = ""
DEFAULT_TOKEN_URL = "https://api.amazon.co.uk/auth/o2/token"
DEFAULT_API_HOST = "https://advertising-api-eu.amazon.com"
DEFAULT_SELLER_PROFILE_ID = "2708673347457029"
DEFAULT_VENDOR_PROFILE_ID = "3109588773752510"

SP_CAMPAIGN_MEDIA_TYPE = "application/vnd.spCampaign.v3+json"
SB_CAMPAIGN_MEDIA_TYPE = "application/vnd.sbcampaignresource.v4+json"

BUMPABLE_SERVING_STATUS = "CAMPAIGN_OUT_OF_BUDGET"
ALLOWED_BUMPABLE_DETAILS = frozenset(
    {
        "CAMPAIGN_OUT_OF_BUDGET",
        "CAMPAIGN_OUT_OF_BUDGET_DETAIL",
    }
)
NON_BUMPABLE_OOB_TOKENS = ("PORTFOLIO", "ACCOUNT", "PREPAY")
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

TWO_DP = Decimal("0.01")


class AdsApiError(RuntimeError):
    """Raised when an Amazon Ads API call fails closed."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ConfigError(RuntimeError):
    """Raised when required configuration or CLI input is missing or invalid."""


def load_env_file(path: str = DEFAULT_ENV_FILE) -> Dict[str, str]:
    """Read KEY=VALUE pairs from an optional local .env file without mutating os.environ.

    Never logs or prints any key value. Empty path or missing file returns {}.
    """
    values: Dict[str, str] = {}
    if not path or not os.path.isfile(path):
        return values

    with open(path, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key:
                values[key] = val
    return values


def resolve_setting(
    key: str,
    env_map: Dict[str, str],
    default: Optional[str] = None,
    required: bool = False,
) -> str:
    """Look up a setting from process environment first, then env_map, then default."""
    raw = os.environ.get(key)
    if raw is None or raw.strip() == "":
        raw = env_map.get(key)
    if raw is None or raw.strip() == "":
        if default is not None:
            return default
        if required:
            raise ConfigError(f"Missing required setting: {key}")
        return ""
    return raw.strip()


def load_ads_config(env_file: str = DEFAULT_ENV_FILE) -> Dict[str, str]:
    """Load Amazon Ads API configuration (env vars first, optional --env-file fallback)."""
    env_map = load_env_file(env_file)
    return {
        "token_url": resolve_setting("ADS_TOKEN_URL", env_map, DEFAULT_TOKEN_URL),
        "api_host": resolve_setting("ADS_API_HOST", env_map, DEFAULT_API_HOST).rstrip("/"),
        "client_id": resolve_setting("ADS_CLIENT_ID", env_map, required=True),
        "client_secret": resolve_setting("ADS_CLIENT_SECRET", env_map, required=True),
        "refresh_token": resolve_setting("ADS_REFRESH_TOKEN", env_map, required=True),
        "seller_profile_id": resolve_setting(
            "ADS_SELLER_PROFILE_ID", env_map, DEFAULT_SELLER_PROFILE_ID
        ),
        "vendor_profile_id": resolve_setting(
            "ADS_VENDOR_PROFILE_ID", env_map, DEFAULT_VENDOR_PROFILE_ID
        ),
        "supabase_url": resolve_setting("SUPABASE_URL", env_map, "").rstrip("/"),
        "supabase_key": resolve_setting("SUPABASE_SERVICE_ROLE_KEY", env_map, ""),
    }


def get_profiles(config: Dict[str, str], selected: str = "all") -> List[Tuple[str, str]]:
    """Return list of (label, profile_id) tuples for the requested selector."""
    mapping = {
        "seller": config["seller_profile_id"],
        "vendor": config["vendor_profile_id"],
    }
    choice = (selected or "all").strip().lower()
    if choice == "all":
        return [("seller", mapping["seller"]), ("vendor", mapping["vendor"])]
    if choice in mapping:
        return [(choice, mapping[choice])]
    raise ConfigError(f"Unsupported profile selector: {selected!r} (use all, seller, or vendor)")


def parse_money(value: Any, field_name: str = "amount", allow_zero: bool = False) -> Decimal:
    """Parse a numeric or string monetary value strictly as a quantized Decimal.

    Rejects booleans, NaN, Infinity, non-numeric strings, and negative values.
    """
    if isinstance(value, bool) or value is None:
        raise ConfigError(f"Invalid {field_name}: must be a decimal number")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ConfigError(f"Invalid {field_name}: {value!r}") from exc

    if not dec.is_finite():
        raise ConfigError(f"Invalid {field_name}: must be finite")
    if dec < Decimal("0"):
        raise ConfigError(f"Invalid {field_name}: must not be negative")
    if not allow_zero and dec == Decimal("0"):
        raise ConfigError(f"Invalid {field_name}: must be greater than zero")

    return dec.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def format_inr(amount: Optional[Decimal]) -> str:
    """Format a Decimal amount as INR (e.g. 'INR 1,250.00')."""
    if amount is None:
        return "N/A"
    return f"INR {amount:,.2f}"


def sanitize_error_text(text: str, max_len: int = 300) -> str:
    """Strip newlines and truncate error text so responses stay concise and safe."""
    cleaned = " ".join((text or "").split())
    for marker in ("Atza|", "Atzr|", "client_secret", "refresh_token", "access_token"):
        if marker in cleaned:
            return f"[redacted response containing sensitive marker: {marker}]"
    if len(cleaned) > max_len:
        return cleaned[:max_len] + "..."
    return cleaned


def _parse_retry_after(headers: Any) -> Optional[float]:
    if not headers:
        return None
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(str(raw).strip())
        return max(0.0, min(val, 60.0))
    except ValueError:
        return None


def encode_json_with_exact_decimals(obj: Any) -> bytes:
    """Serialize a Python structure to JSON bytes with exact Decimal numeric literals."""

    def _convert(value: Any) -> Any:
        if isinstance(value, Decimal):
            return f"__DEC__:{value}"
        if isinstance(value, dict):
            return {k: _convert(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_convert(v) for v in value]
        return value

    raw = json.dumps(_convert(obj))
    raw = re.sub(r'"__DEC__:(-?\d+(?:\.\d+)?)"', r"\1", raw)
    return raw.encode("utf-8")


def http_request_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    body_bytes: Optional[bytes] = None,
    accepted_statuses: Iterable[int] = (200, 207),
    max_retries: int = 4,
    base_delay: float = 0.5,
    timeout: int = 30,
    opener: Optional[Callable[..., Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> Tuple[int, Any]:
    """Execute an HTTP request returning (status_code, parsed_json) with retries."""
    open_fn = opener or urllib.request.urlopen
    accepted = set(accepted_statuses)
    last_error: Optional[str] = None

    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url=url, data=body_bytes, headers=headers, method=method)
        try:
            with open_fn(req, timeout=timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                raw_body = resp.read().decode("utf-8", errors="replace")
                if status in accepted:
                    if not raw_body.strip():
                        return status, {}
                    try:
                        return status, json.loads(raw_body)
                    except json.JSONDecodeError as exc:
                        raise AdsApiError(
                            f"Malformed JSON from {method} {url} (HTTP {status})",
                            status_code=status,
                        ) from exc
                if status in RETRYABLE_STATUS_CODES and attempt < max_retries:
                    delay = _parse_retry_after(getattr(resp, "headers", None))
                    if delay is None:
                        delay = base_delay * (2 ** attempt) + jitter_fn(0.0, 0.25)
                    sleep_fn(delay)
                    continue
                raise AdsApiError(
                    f"HTTP {status} from {method} {url}: {sanitize_error_text(raw_body)}",
                    status_code=status,
                )
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw_body = ""
            try:
                raw_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                raw_body = ""
            if status in accepted:
                try:
                    return status, json.loads(raw_body) if raw_body.strip() else {}
                except json.JSONDecodeError as jexc:
                    raise AdsApiError(
                        f"Malformed JSON from {method} {url} (HTTP {status})",
                        status_code=status,
                    ) from jexc
            if status in RETRYABLE_STATUS_CODES and attempt < max_retries:
                delay = _parse_retry_after(exc.headers)
                if delay is None:
                    delay = base_delay * (2 ** attempt) + jitter_fn(0.0, 0.25)
                sleep_fn(delay)
                continue
            raise AdsApiError(
                f"HTTP {status} from {method} {url}: {sanitize_error_text(raw_body)}",
                status_code=status,
            ) from exc
        except urllib.error.URLError as exc:
            last_error = str(exc.reason)
            if attempt < max_retries:
                delay = base_delay * (2 ** attempt) + jitter_fn(0.0, 0.25)
                sleep_fn(delay)
                continue
            raise AdsApiError(
                f"Network error calling {method} {url}: {sanitize_error_text(last_error)}"
            ) from exc

    raise AdsApiError(f"Exhausted retries calling {method} {url}: {last_error or 'unknown error'}")


def fetch_ads_access_token(
    config: Dict[str, str],
    opener: Optional[Callable[..., Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> str:
    """Exchange LWA refresh token for a short-lived Amazon Ads access token.

    Never prints or logs the token or client secret.
    """
    form = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": config["refresh_token"],
            "client_id": config["client_id"],
            "client_secret": config["client_secret"],
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "Accept": "application/json",
    }
    _, payload = http_request_json(
        method="POST",
        url=config["token_url"],
        headers=headers,
        body_bytes=form,
        accepted_statuses=(200,),
        opener=opener,
        sleep_fn=sleep_fn,
    )
    if not isinstance(payload, dict):
        raise AdsApiError("OAuth token endpoint returned non-object JSON payload")
    token = payload.get("access_token")
    if not token or not isinstance(token, str):
        raise AdsApiError("OAuth token response missing access_token")
    return token


def build_ads_headers(
    client_id: str,
    access_token: str,
    profile_id: str,
    accept: str,
    content_type: Optional[str] = None,
) -> Dict[str, str]:
    """Build standard Amazon Ads API request headers."""
    headers = {
        "Amazon-Advertising-API-ClientId": client_id,
        "Authorization": f"Bearer {access_token}",
        "Amazon-Advertising-API-Scope": profile_id,
        "Accept": accept,
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def extract_status_details_names(extended_data: Optional[Dict[str, Any]]) -> List[str]:
    """Extract normalized status names from extendedData.servingStatusDetails if present."""
    if not isinstance(extended_data, dict):
        return []
    details = extended_data.get("servingStatusDetails")
    if not isinstance(details, list):
        return []
    names: List[str] = []
    for item in details:
        if isinstance(item, dict) and item.get("name"):
            names.append(str(item["name"]).strip().upper())
        elif isinstance(item, str) and item.strip():
            names.append(item.strip().upper())
    return names


def is_out_of_budget_status(serving_status: Optional[str], detail_names: Optional[List[str]] = None) -> bool:
    """Return True if servingStatus or any detail indicates an out-of-budget condition."""
    candidates = []
    if serving_status:
        candidates.append(str(serving_status).strip().upper())
    if detail_names:
        candidates.extend(str(d).strip().upper() for d in detail_names if d)
    return any(("OUT_OF_BUDGET" in c or "OUT_OF_PREPAY" in c) for c in candidates)


def is_bumpable_serving_status(
    serving_status: Optional[str],
    detail_names: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """Strict safety check: allow budget bumps ONLY for CAMPAIGN_OUT_OF_BUDGET.

    Allows companion CAMPAIGN_OUT_OF_BUDGET / CAMPAIGN_OUT_OF_BUDGET_DETAIL in
    servingStatusDetails. Fails closed on any other servingStatus or detail
    (portfolio, account, prepay, ended, paused, incomplete, unknown).
    """
    normalized = (serving_status or "").strip().upper()
    details = [str(d).strip().upper() for d in (detail_names or []) if d]

    if not normalized:
        return False, "missing servingStatus"

    for token in NON_BUMPABLE_OOB_TOKENS:
        if token in normalized:
            return False, f"non-bumpable servingStatus: {normalized}"
        for d in details:
            if token in d:
                return False, f"non-bumpable servingStatusDetail: {d}"

    if normalized != BUMPABLE_SERVING_STATUS:
        return False, f"servingStatus is {normalized}, expected {BUMPABLE_SERVING_STATUS}"

    for d in details:
        if d not in ALLOWED_BUMPABLE_DETAILS:
            return False, f"additional blocking servingStatusDetail: {d}"

    return True, "CAMPAIGN_OUT_OF_BUDGET confirmed"
