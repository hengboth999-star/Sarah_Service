# SARAH STORE — KHQRPay Deployment Notes

## Render settings

- Build: `pip install -r requirements.txt`
- Start: `gunicorn app:app`
- Webhook: `https://YOUR-RENDER-DOMAIN/khqrpay/webhook`

## Environment Variables

- `KHQRPAY_SECRET_KEY`: `kp_test_...` for staging; `kp_live_...` only for production.
- `KHQRPAY_WEBHOOK_SECRET`: complete endpoint signing secret, including `whsec_`.
- `KHQRPAY_ENVIRONMENT`: `staging` for a test endpoint; `production` for a live endpoint.
- Keep `SECRET_KEY`, admin password and Telegram credentials configured as before.

## Safe rollout

1. Deploy with a KHQRPay test API key and test webhook endpoint.
2. Set `KHQRPAY_ENVIRONMENT=staging` so simulated test payments can exercise the order code. Dashboard events marked `test: true` are always ignored for fulfilment.
3. Test paid, scanned, expired, failed, duplicate and late-payment events.
4. Confirm only `payment.completed` changes the order to `PAID`.
5. Before accepting real payments, configure a live endpoint and `kp_live_` key, then set `KHQRPAY_ENVIRONMENT=production`.
6. Do not cancel or release stock for an expired payment until 70 minutes after `expires_at`, then retrieve the payment and require `status=expired` and `monitoring_gap` not true.

## Security

Never commit `.env` or expose either KHQRPay secret to browser/mobile code. Webhook signatures are checked against the raw body before JSON parsing. If the endpoint is behind Cloudflare or another firewall, allow POST requests to `/khqrpay/webhook` through the firewall while retaining signature verification.

## Database persistence

SQLite data and uploaded files need persistent storage across Render restarts and deploys. Verify the configured disk/database and backups before production use.
