# DPDP Data Inventory — eHomeKart Sales Pulse

*Prepared for India's Digital Personal Data Protection (DPDP) Act readiness (core fiduciary obligations slated for May 2027). Last updated: `2026-12-23`.*

## 1. Roles
- **Data Fiduciary:** `ARK TRADERS` / `eHomeKart`
- **Data Processors:** Supabase (Postgres DB, Auth, private Storage), Vercel (web app & serverless API), Google Drive (packing slip archive), Resend (owner access-request emails), `ntfy.sh` (operational alerts — PII scrubbed via `_scrub_ntfy_text()`).

## 2. Personal Data Stored & Locations

| Data Category | Examples | Where Stored | Who Can Access | Retention / Action |
|---|---|---|---|---|
| **Buyer order info** | Name, city, state, PIN, order ID, tracking ID | Supabase `oms_orders` (RLS `is_allowed_user()`), Google Drive packing slips/invoices | Owner & approved staff (`allowed_users`) | Invoices retained per GST law; keep `My Drive` sharing strictly off (named users only). |
| **Operational logs** | Job statuses, batch IDs, error summaries | Supabase `ops_jobs`, `ops_runs`, `ops_attention` | Owner & approved staff | `ops_runs` pruned >30d; `ops_jobs` / handled `ops_attention` pruned >60d. |
| **Push alerts** | Channel, order ID, SLA minutes left | `ntfy.sh` (private random topics) | Subscribed staff phones | Emails, phone numbers, and `₹` revenue amounts scrubbed automatically before PNG render. |
| **Staff / owner accounts** | Email, auth hash, role | Supabase Auth + `allowed_users` | Owner (admin), Supabase Auth | Invite-only (`Confirm email = ON`, `Allow new users = OFF`). Revoke on offboarding. |
| **Marketplace session cookies** | OMSGuru, Seller Flex, Amazon SC/Ads, Flipkart | Supabase private bucket `bot-sessions` (`public = false`) + local `C:\ehomekart-bot-profiles\` | Worker (`service_role`) & local bot user only | Rotate/re-login on expiry or suspected exposure. |
| **Credentials & TOTP seeds** | Portal passwords, TOTP secrets | Local `C:\ehomekart-runner\.env` (NTFS ACL: `SYSTEM`, `Administrators`, bot user only) | Local bot user only | Never committed to git; never synced to Google Drive. |

## 3. Baseline Security Controls
- Row-Level Security enabled across all 10 app tables; `anon` privileges revoked.
- `bot-sessions` Storage bucket confirmed private (`public = false`).
- `C:\ehomekart-runner\.env` ACLs locked down (no `BUILTIN\Users` or `Authenticated Users` access).
- Temporary VNC re-login links capped at `<= 10 min` TTL, fail-closed expiration, and owner-only API.
- GitHub Actions pinned to exact commit SHAs across all 5 workflows.
- `ntfy` cards automatically scrub emails, phone numbers, and currency amounts.
- Deployments should originate from GitHub `main` (not local CLI) to preserve audit trail.

## 4. Offboarding Checklist (When Staff Leaves)
1. Revoke email in **Access Requests** modal (removes from `allowed_users` & `allowed_emails.json`).
2. Rotate any shared `ntfy` topics if staff had the links.
3. Confirm Google Drive packing-slip folder access is removed.
