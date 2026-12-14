# Free Fire MOD Store setup

## Admin
- Open `/admin` and sign in with the existing SARAH STORE admin account.
- Select **Free Fire MOD / Keys** or open `/mods/admin`.
- Add each MOD as its own product (for example REZZX, PHANTOM, PRIME MOD).
- Set its duration, USD and KHR prices, image URL, and its own Telegram installation channel URL.
- Paste activation keys in the inventory box, one key per line. Duplicate keys are skipped.
- Keep enough keys in stock before enabling checkout.

## Customer pages
- MOD catalog: `/mods`
- Payment QR page is created after checkout.
- The success page displays the allocated key and the button text **លីងសម្រាប់ដំឡើង MOD** for that product's saved install URL.

## Render environment variables
Set these in the Render service Environment tab. Do not put secrets in GitHub or send them in chat:
- `PAYLINK_API_BASE_URL=https://paylinkapibank.com`
- `PAYLINK_API_KEY` = your private API key
- `PAYLINK_WEBHOOK_SECRET` = your private webhook secret

Webhook URL, if the provider enables webhooks:
`https://YOUR-RENDER-DOMAIN/mods/webhook`

The MOD checkout currently uses the documented PaylinkApi paths:
- `POST /api/payment/generate-qr` with `amount`, `currency`, `orderId`
- `POST /api/payment/check` with `tranId`, `orderId`

A key is issued only after a gateway response reports `PAID` and its amount and currency match the order. Keep the provider's webhook signature configured exactly as documented by the provider.

## Important before accepting real customer payments
The integration document supplied by the store owner is not proof that this gateway is an official ABA-operated or ABA-authorized API. Confirm the provider and settlement arrangement directly with ABA and the gateway provider. First run a small controlled test payment and verify the actual settlement in ABA Merchant App. Do not launch live sales until this is confirmed.

The existing Roblox routes and database tables are kept separate from the new MOD tables.


## Telegram order notifications
The app sends two separate messages to your private Telegram group:
- **New MOD order:** sent after Paylink successfully creates the payment QR; status is shown as PENDING.
- **Payment received:** sent only after the Paylink webhook verifies the payment and the order is marked PAID.

Configure these Render Environment variables (never commit real values to GitHub):
- `TELEGRAM_BOT_TOKEN` = token created with Telegram's official `@BotFather`.
- `TELEGRAM_CHAT_ID` = chat ID of your private notification group. Add the bot to that group and make sure it is allowed to send messages.

After saving both variables, manually redeploy the Render service if it does not deploy automatically. Do not paste the bot token or private chat ID into a public GitHub file, screenshot, or chat message.
