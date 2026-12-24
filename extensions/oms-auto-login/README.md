# OMSGuru Auto-Login (Chrome Extension, MV3)

Keeps `https://client.omsguru.com` signed in automatically on an IST schedule (`07:45`, `08:28`, and every 30 minutes from `08:30` to `17:00 IST`) with a hard loop guard (max 2 login attempts per 15 minutes).

## Install (3 steps)

1. Open `chrome://extensions` in Chrome and toggle **Developer mode** ON (top right).
2. Click **Load unpacked** and select this folder: `extensions/oms-auto-login/`.
3. Click the extension icon in the toolbar, enter your OMSGuru email & password **once**, click **Save**, and click **Check & Login Now**.

Credentials are stored only in `chrome.storage.local` on this machine and are never committed or sent anywhere other than `https://client.omsguru.com`.
