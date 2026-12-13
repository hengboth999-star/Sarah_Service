# Paylink setup (SARAH SERVICE)

This project uses the same Paylink API credentials for two separate order flows.

## Render environment variables

Set these in the SARAH SERVICE Render service. Never put live values in GitHub or browser code.

- `PAYLINK_API_BASE_URL` = `https://paylinkapibank.com`
- `PAYLINK_API_KEY` = your newly rotated private API key
- `PAYLINK_WEBHOOK_SECRET` = your newly rotated webhook secret
- `PAYLINK_KHR_PER_USD` = `4100` (1 USD = 4,100 KHR; this is the selected rate for Robux KHR checkout)

The integration defaults to 4,100 KHR per USD. The Render service environment variable is also set to `4100`; change it in Render if you later choose a different rate.

## Webhook endpoints

Configure the Paylink merchant webhook to send the same signed raw-body HMAC-SHA256 event to both paths if the provider supports multiple callback URLs:

- Free Fire MOD: `https://YOUR-RENDER-DOMAIN/mods/webhook`
- Roblox / Robux: `https://YOUR-RENDER-DOMAIN/paylink/robux/webhook`

Both endpoints verify the `X-Signature` header using `PAYLINK_WEBHOOK_SECRET`. They are separate so a MOD event cannot fulfill a Robux order.

## Customer flow

- Roblox / Robux: customer chooses USD or KHR, pays the generated ABA PayWay QR, and the app marks the order PAID only after the gateway response includes a matching transaction ID, amount, and currency. Admin manually fulfills the Robux order.
- Free Fire MOD: customer chooses USD or KHR, pays the QR, and the MOD flow assigns one available license key and displays its install link after successful verification.

## Before production

1. Rotate any API key or webhook secret that was included in a PDF, chat, screenshot, or public repository.
2. Put only the replacement credentials in Render Environment Variables.
3. Confirm the KHR exchange rate remains 4,100 KHR per USD.
4. Ask Paylink to confirm the exact webhook event shape and that the payment-check response includes `tranId`, `amount`, and `currency`. The app refuses to mark Robux paid if these cannot be matched to the stored order.
5. Test a small USD order and a small KHR order before announcing the payment method.
