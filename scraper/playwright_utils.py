"""Shared Playwright helpers for faster, lower-RAM headless sync and order jobs."""

from __future__ import annotations

from typing import Any

BLOCKED_RESOURCE_TYPES = ("image", "font", "media")
ANALYTICS_HOST_SUBSTRINGS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "googlesyndication.com",
    "facebook.net",
    "connect.facebook.net",
    "hotjar.com",
    "clarity.ms",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "newrelic.com",
    "nr-data.net",
    "sentry.io",
)
NEVER_BLOCK_TYPES = ("document", "xhr", "fetch", "script", "stylesheet")
PROTECTED_URL_TOKENS = (".pdf", "/label", "/invoice", "download", "export", "zpl")


def should_block_request(resource_type: str, url: str = "", *, allow_visuals: bool = False) -> bool:
    """Return True if a request should be aborted for speed/RAM.

    Rules:
      - When `allow_visuals=True` (e.g. `portal_audit` / `portal_canary`), never block.
      - Never block `document`, `xhr`, `fetch`, `script`, or `stylesheet`.
      - Never block PDF/label/invoice/download/export URLs.
      - Otherwise block `image`, `media`, `font` and known analytics/tracking domains.
    """
    if allow_visuals:
        return False

    rtype = str(resource_type or "").strip().lower()
    low_url = str(url or "").strip().lower()

    if rtype in NEVER_BLOCK_TYPES:
        return False
    if any(tok in low_url for tok in PROTECTED_URL_TOKENS):
        return False
    if rtype in BLOCKED_RESOURCE_TYPES:
        return True
    if any(host in low_url for host in ANALYTICS_HOST_SUBSTRINGS):
        return True
    return False


def attach_fast_asset_blocking(context_or_page: Any, *, allow_visuals: bool = False) -> None:
    """Abort heavy non-essential requests on a Playwright context or page.

    Set `allow_visuals=True` for `portal_audit` / `portal_canary` so proof screenshots stay intact.
    """
    if allow_visuals:
        return

    def _route_handler(route: Any) -> None:
        try:
            req = route.request
            if should_block_request(req.resource_type, req.url, allow_visuals=False):
                route.abort()
                return
        except Exception:
            pass
        try:
            route.continue_()
        except Exception:
            pass

    try:
        context_or_page.route("**/*", _route_handler)
    except Exception as exc:
        print(f"[playwright_utils] warning: failed to install asset blocker: {exc}", flush=True)


def block_heavy_assets(context: Any) -> None:
    """Backward-compatible alias for `attach_fast_asset_blocking(context, allow_visuals=False)`."""
    attach_fast_asset_blocking(context, allow_visuals=False)
