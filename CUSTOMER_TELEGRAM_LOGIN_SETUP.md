# SARAH SERVICE Customer Telegram Login

This is a separate bot for customer accounts. Do not reuse the SARAH MIDMAN bot or the store-notification bot.

## 1. Create the bot
1. Open Telegram and chat with **@BotFather**.
2. Send `/newbot`.
3. Choose the display name **SARAH SERVICE Login**.
4. Choose a unique username ending in `bot`.
5. Copy the bot token into Render Environment Variables only. Never paste it into GitHub or this chat.

## 2. Set Render environment variables
Set these on the SARAH SERVICE web service:
- `CUSTOMER_TELEGRAM_BOT_TOKEN`: token from BotFather (secret).
- `CUSTOMER_TELEGRAM_BOT_USERNAME`: username without the @ sign.
- `CUSTOMER_TELEGRAM_WEBHOOK_SECRET`: a long random secret (at least 32 random characters).

The account pages stay in setup mode until the bot username and token are configured.

## 3. Register the webhook
After the website is deployed and the three environment variables are saved, register the Telegram webhook. Replace the placeholders locally; do not commit this command or the token to GitHub:

```bash
curl -X POST "https://api.telegram.org/bot<YOUR_BOT_TOKEN>/setWebhook" \
  -d "url=https://sarah-service-e147.onrender.com/telegram/customer/webhook" \
  -d "secret_token=<YOUR_CUSTOMER_TELEGRAM_WEBHOOK_SECRET>"
```

Telegram will send bot updates to the webhook. The endpoint checks Telegram's secret-token header. The bot only handles private chats and one-time login requests.

## 4. Test safely
1. Open the website and go to Account.
2. Start a login and open the new bot.
3. Press **Yes, log me in**.
4. Confirm the website signs in and shows your Telegram account.
5. Test **No** and an expired request too.
6. Create a small wallet top-up test only after the Paylink credentials and webhook are verified.

## Payment safety
- Wallet QR creation does not credit a balance.
- The wallet is credited once, only after the stored Paylink transaction ID, amount, currency, and successful payment status match.
- The wallet webhook uses the existing `PAYLINK_WEBHOOK_SECRET`. Confirm the provider's signature header and payload format before enabling real customer top-ups.
- This feature does not spend wallet funds on purchases yet.
