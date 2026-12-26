"""Shared Playwright helpers for faster, lower-RAM headless sync jobs."""

from __future__ import annotations

from typing import Any

BLOCKED_RESOURCE_TYPES = ("image", "font", "media")


def block_heavy_assets(context: Any) -> None:
    """Abort image, font, and media requests inside headless sync contexts.

    Do NOT call this inside portal_oms_audit.py so portal proof screenshots remain intact.
    """

    def _route_handler(route: Any) -> None:
        try:
            if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
                route.abort()
                return
        except Exception:
            pass
        try:
            route.continue_()
        except Exception:
            pass

    try:
        context.route("**/*", _route_handler)
    except Exception as exc:
        print(f"[playwright_utils] warning: failed to install heavy-asset route blocker: {exc}", flush=True)
