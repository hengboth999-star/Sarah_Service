# apisara Python conversion

This directory contains a Python/Flask conversion of the original Node.js Paylink demo server.

## Run locally

From this directory:

```powershell
python -m pip install Flask requests qrcode[pil]
$env:PAYLINK_API_KEY="YOUR_NEW_PAYLINK_API_KEY"
$env:PAYLINK_WEBHOOK_SECRET="YOUR_NEW_WEBHOOK_SECRET"
python app.py
```

Open `http://localhost:3000/`.

## API routes

- `POST /api/generate-qr` — JSON body: `{"amount": 1.00, "currency": "USD"}`
- `GET /api/payment-status/<tranId>` — checks the Paylink v2 status endpoint
- `POST /api/webhook` — verifies HMAC-SHA256 webhook signatures

The API credentials must be supplied through environment variables. Do not commit `.env`, API keys, webhook secrets, or payment credentials. This conversion does not include the original Node `node_modules` directory.

This is a standalone Python conversion of the demo server. It does not replace or automatically route the existing SARAH SERVICE checkout flows.
