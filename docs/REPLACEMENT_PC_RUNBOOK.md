# eHomeKart Sales Pulse — Replacement PC Cold-Start DR Runbook

Use this 1-page runbook if `office-pc` dies mid-day so packing, printing, and order sync resume quickly on a spare Windows PC (`office-pc-2` or replacement).

## 1. Prerequisites (10 min)
1. Install **Python 3.11+**, **Google Drive for Desktop**, **Git**, and **SumatraPDF** (`winget install --id SumatraPDF.SumatraPDF -e`).
2. Confirm Google Drive mounts at **`G:\My Drive\ORDERS\DAILY_PACKING_SLIPS`** (if Drive mounts on another letter, set `DAILY_PACKING_SLIPS_ROOT` in `C:\ehomekart-runner\.env`).
3. Install both printers in Windows **Printers & Scanners** with exact names:
   - Thermal labels: `TSC DA310`
   - A5 / A4 invoices: `HP LaserJet Pro MFP M126 plus series`
4. Enable Windows Print Audit log (optional):
   `wevtutil sl Microsoft-Windows-PrintService/Operational /e:true`

## 2. Secrets & Local Folders (5 min)
1. Create `C:\ehomekart-runner\` and `C:\ehomekart-bot-profiles\logs\` (kept **outside** Google Drive).
2. Restore `C:\ehomekart-runner\.env` from your password manager / encrypted backup (never email or put in Drive).
3. Lock down `.env` ACLs immediately:
   ```powershell
   icacls C:\ehomekart-runner\.env /inheritance:r /grant:r "${env:USERNAME}:(M)" "BUILTIN\Administrators:(F)" "NT AUTHORITY\SYSTEM:(F)"
   ```
4. Set `OPS_WORKER_HOST=office-pc-2`, `OPS_WORKER_LANES=1`, `SINGLE_BROWSER_MODE=1` if the spare PC has ≤ 8 GB RAM (switch to `OPS_WORKER_LANES=2` only if ≥ 16 GB RAM).

## 3. Portal Sessions & Extension (10 min)
1. Run `pip install -r scraper\requirements.txt` and `python -m playwright install chromium`.
2. Re-login once in each persistent browser profile under `C:\ehomekart-bot-profiles\`:
   - `omsguru` (install OMSGURU Chrome extension in Profile 1 if needed)
   - `sellerflex` (keep TOTP phone ready)
   - `flipkart` (OTP login)
   - `amazon_ads_sc` (TOTP login)
3. Verify each sync script runs cleanly (`py scraper/sync_flipkart.py`, etc.).

## 4. Start Worker & Emergency Controls (5 min)
1. Register & start the scheduled task `eHomeKartOpsWorker` pointing to `C:\ehomekart-runner\start_ops_worker.vbs` (or run `python scraper/ops_worker.py` in a dedicated window).
2. Confirm the **Orders** tab shows the worker heartbeat **Online**.
3. **If you need to pause Ads while recovering:** open the **Ads** tab as Owner and disable scheduled rules or set budgets to minimum manually inside Seller Central.
4. **If Drive is down:** temporarily copy PDFs from Supabase / browser downloads into a local `TO_PRINT\` folder and print directly via SumatraPDF or Adobe Acrobat.

## 5. Verification Checklist
- [ ] `OPS_WORKER` heartbeat green on the portal
- [ ] One test label printed to `TSC DA310` and one A5 invoice to `HP LaserJet Pro MFP M126 plus series`
- [ ] Next scheduled `oms_sync` completes with `status = ok`
- [ ] `C:\ehomekart-runner\.env` ACLs verified (no `Users` or `Authenticated Users`)
- [ ] Old dead PC revoked from Seller Central / Supabase / Google Workspace sessions
