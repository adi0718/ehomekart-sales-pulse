"""
gmail_otp.py - Read-only IMAP helper to fetch recent portal OTP codes from Gmail.

Requires in `.env`:
  GMAIL_OTP_EMAIL=arktraders1@gmail.com
  GMAIL_OTP_APP_PASSWORD=<16-char Google App Password>

Never prints passwords or OTP codes.
"""

from __future__ import annotations

import email
from email.header import decode_header
from email.utils import parsedate_to_datetime
import imaplib
import os
import re
import time
from typing import Any


IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993


def _decode_str(val: str | None) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out: list[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="ignore"))
        else:
            out.append(str(chunk))
    return "".join(out)


def _extract_body_text(msg: email.message.Message) -> str:
    texts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True)
                if payload:
                    raw = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
                    if ctype == "text/html":
                        raw = re.sub(r"<[^>]+>", " ", raw)
                    texts.append(raw)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            raw = payload.decode(msg.get_content_charset() or "utf-8", errors="ignore")
            raw = re.sub(r"<[^>]+>", " ", raw)
            texts.append(raw)
    return " ".join(texts)


def extract_otp_code(subject: str, body: str) -> str | None:
    """Extract a 4-to-6-digit OTP code from an email subject/body."""
    combined = f"{subject} {body}"
    # Prefer numbers near the word OTP / code / verification
    m = re.search(
        r"(?:otp|verification\s+code|one[-\s]?time\s+password|code)\D{0,25}\b(\d{4,6})\b",
        combined,
        re.I,
    )
    if m:
        return m.group(1)
    # Also match "<OTP> is your Seller Hub login OTP"
    m_before = re.search(
        r"\b(\d{4,6})\b\s+is\s+your\s+.{0,40}\b(?:otp|verification\s+code|code)\b",
        combined,
        re.I,
    )
    if m_before:
        return m_before.group(1)
    # Fallback: standalone 6-digit code in subject or body
    m6 = re.search(r"\b(\d{6})\b", subject)
    if m6:
        return m6.group(1)
    return None


def fetch_latest_otp(
    *,
    sender_contains: str = "flipkart",
    min_epoch: float | None = None,
    wait_sec: int = 75,
    poll_interval: int = 4,
) -> str | None:
    """
    Poll Gmail INBOX over IMAP SSL for a recent OTP email matching `sender_contains`.
    Returns the OTP string or None if not found within `wait_sec`.
    """
    user = os.getenv("GMAIL_OTP_EMAIL", "").strip()
    pwd = re.sub(r"\s+", "", os.getenv("GMAIL_OTP_APP_PASSWORD", "").strip())
    if not user or not pwd:
        return None

    cutoff = (min_epoch - 30.0) if min_epoch is not None else (time.time() - 300.0)
    deadline = time.time() + max(5, int(wait_sec))
    needle = sender_contains.strip().lower()
    imap_err_retries = 0

    while time.time() < deadline:
        conn: imaplib.IMAP4_SSL | None = None
        try:
            conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=15)
            conn.login(user, pwd)
            st_sel, sel_data = conn.select("INBOX", readonly=True)
            ids: list[bytes] = []
            if st_sel == "OK" and sel_data and sel_data[0]:
                try:
                    total_msgs = int(sel_data[0])
                    start_seq = max(1, total_msgs - 24)
                    ids = [str(n).encode("ascii") for n in range(start_seq, total_msgs + 1)]
                except (TypeError, ValueError):
                    ids = []
            if not ids:
                status, data = conn.search(None, "UNSEEN")
                if status == "OK" and data and data[0]:
                    ids = data[0].split()[-25:]
            if ids:
                # Check newest 25 emails first (avoid SEARCH ALL on 100k+ message inboxes)
                for msg_id in reversed(ids):
                    st, msg_data = conn.fetch(msg_id, "(RFC822)")
                    if st != "OK" or not msg_data or not msg_data[0]:
                        continue
                    raw_bytes = msg_data[0][1] if isinstance(msg_data[0], tuple) else None
                    if not raw_bytes:
                        continue
                    msg = email.message_from_bytes(raw_bytes)
                    frm = _decode_str(msg.get("From")).lower()
                    subj = _decode_str(msg.get("Subject"))
                    if needle and needle not in frm and needle not in subj.lower():
                        continue
                    date_hdr = msg.get("Date")
                    if date_hdr:
                        try:
                            dt = parsedate_to_datetime(date_hdr)
                            if dt.timestamp() < cutoff:
                                continue
                        except Exception:
                            pass
                    body = _extract_body_text(msg)
                    code = extract_otp_code(subj, body)
                    if code:
                        return code
        except imaplib.IMAP4.error as exc:
            print(f"[gmail_otp] IMAP auth/protocol error: {type(exc).__name__}", flush=True)
            if imap_err_retries < 1:
                imap_err_retries += 1
                time.sleep(4)
                continue
            return None
        except Exception as exc:
            print(f"[gmail_otp] IMAP poll error: {type(exc).__name__}", flush=True)
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass
        if time.time() < deadline:
            time.sleep(max(2, int(poll_interval)))
    return None
