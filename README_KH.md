# SARAH STORE

Website លក់ Roblox Robux និង eFootball Coins សម្រាប់អតិថិជននៅកម្ពុជា។ Backend ប្រើ Python Flask និង SQLite ហើយអាច Deploy លើ Render ដោយ Gunicorn។

## មុខងារដែលរក្សាទុក

- Storefront ជាភាសាខ្មែរ និង package catalog សម្រាប់ Roblox / eFootball
- Roblox username lookup និង avatar
- Stock management, stock logs និង admin dashboard
- Order tracking និង delivery status
- Telegram new-order និង payment-confirmed notifications
- KHQRPay automatic KHQR checkout និង signed webhooks

## Local setup

```bash
python -m venv .venv
# Windows PowerShell
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
python app.py
```

បំពេញ `.env` ដោយប្រើ `kp_test_` API key និង test webhook signing secret ជាមុនសិន។ សេចក្ដីណែនាំលម្អិតនៅ `KHQRPAY_SETUP_KH.md`។

## Render deployment

- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app`
- Set `SECRET_KEY`, `ADMIN_PASSWORD`, Telegram credentials, `KHQRPAY_SECRET_KEY`, `KHQRPAY_WEBHOOK_SECRET`, `KHQRPAY_ENVIRONMENT` in Render Environment Variables.
- Register the HTTPS webhook URL `https://YOUR-RENDER-DOMAIN/khqrpay/webhook` in KHQRPay Dashboard.
- Use `KHQRPAY_ENVIRONMENT=staging` with a test key and test endpoint. Switch to `production` with a `kp_live_` key and live endpoint only after tests pass.

## Payment safety

- Package prices are USD. The server requests USD and verifies webhook `requested_amount` and `requested_currency` against the order. `amount` and `currency` are stored separately as the amount/currency the customer pays on the connected ABA link.
- Only a verified `payment.completed` event can mark an order paid. Browser redirects and client-side polling never prove payment.
- Webhook verification uses the raw request bytes, the entire `whsec_` signing secret, HMAC-SHA256, constant-time comparison, and a ±5-minute timestamp check.
- Events are deduplicated by event ID. Late `payment.completed` events are honoured; an expired event cannot undo a paid order.
- After an expired QR, the website waits 70 minutes and retrieves the payment before allowing another payment attempt or an admin cancellation. If status is not `expired` or `monitoring_gap` is true, check the ABA Merchant App.
- Never put API keys or webhook signing secrets in frontend code or GitHub.

## Tests

```bash
pytest -q
```

The webhook tests cover valid and invalid signatures, missing/malformed headers, empty signing secrets, stale/future timestamps, duplicate events, dashboard test events, late approvals and out-of-order expiry.

## Database / storage warning

The project currently uses SQLite and local uploads. Make sure Render has persistent storage or migrate to a managed database before relying on this as a production order database. Keep regular backups.
