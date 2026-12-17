"""
sync_allowed_users_to_db.py - Sync approved emails from Supabase Storage `bot-sessions/allowed_emails.json`
into `public.allowed_users` before tightening RLS in `004_rls_lockdown.sql`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from amazon_session_store import BUCKET_NAME, load_office_env

OWNER_EMAIL = "adi0723@gmail.com"
ALLOWED_JSON_OBJECT = "allowed_emails.json"


def main() -> None:
    load_office_env(Path(__file__).resolve().parent.parent / ".env")
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise SystemExit("ERROR: SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    from supabase import create_client

    client = create_client(url, key)

    emails: set[str] = {OWNER_EMAIL}
    try:
        raw = client.storage.from_(BUCKET_NAME).download(ALLOWED_JSON_OBJECT)
        parsed = json.loads(raw.decode("utf-8"))
        for e in parsed.get("emails") or []:
            norm = str(e or "").strip().lower()
            if norm and "@" in norm:
                emails.add(norm)
    except Exception as exc:
        print(f"Note: could not read {BUCKET_NAME}/{ALLOWED_JSON_OBJECT} ({exc}); seeding owner only.")

    rows = [
        {
            "email": email,
            "role": "owner" if email == OWNER_EMAIL else "member",
        }
        for email in sorted(emails)
    ]

    client.table("allowed_users").upsert(rows, on_conflict="email").execute()

    print("Synced public.allowed_users:")
    for r in rows:
        print(f"  - {r['email']} ({r['role']})")


if __name__ == "__main__":
    main()
