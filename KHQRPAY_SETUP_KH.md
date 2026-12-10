# KHQRPay Setup សម្រាប់ SARAH STORE

SARAH STORE ប្រើ KHQRPay REST API ជំនួស ABA PayWay integration ចាស់។ តម្លៃ packages ក្នុង project នេះគិតជា USD ដូច្នេះ server បង្កើត payment ដោយ `currency: USD` និង `reference_id` ជា Order Code។ KHQRPay នឹងបម្លែងទៅ currency របស់ ABA Payment Link ដែលបានភ្ជាប់នៅក្នុង KHQRPay តាម conversion rate របស់ payment នោះ។

## 1. Environment Variables

កំណត់ក្នុង `.env` នៅ local ឬ Render Environment Variables៖

- `KHQRPAY_SECRET_KEY`: ចាប់ផ្តើមដោយ `kp_test_` សម្រាប់សាកល្បង។ ប្រើ `kp_live_` តែក្នុង production បន្ទាប់ពីបានសាកល្បងរួច។
- `KHQRPAY_WEBHOOK_SECRET`: signing secret ទាំងមូលដែល KHQRPay ផ្ដល់ (`whsec_` រួមទាំង prefix)។ កុំដក prefix ចេញ។
- `KHQRPAY_ENVIRONMENT=staging` សម្រាប់ test endpoint និង simulated payments។ ប្ដូរទៅ `production` នៅពេលប្រើ live key និង live webhook endpoint។

កុំដាក់ secret key ឬ signing secret ក្នុង browser, mobile app, GitHub ឬផ្ញើក្នុង chat។

## 2. KHQRPay webhook

បង្កើត test webhook endpoint នៅ KHQRPay Dashboard ដោយប្រើ URL៖

`https://YOUR-RENDER-DOMAIN/khqrpay/webhook`

យក signing secret របស់ endpoint ដាក់ក្នុង `KHQRPAY_WEBHOOK_SECRET`។ សាកល្បងជាមួយ `kp_test_` key មុន។ Test endpoint ត្រូវភ្ជាប់ទៅ staging app; dashboard test events (`test: true`) មិនបំពេញ Order ទេ។

## 3. Checkout និងការផ្ទៀងផ្ទាត់

- Server បង្កើត payment តាម `POST https://khqrpay.dev/v1/payments`។
- `Idempotency-Key` មួយសម្រាប់ attempt នីមួយៗ៖ `<ORDER-CODE>-attempt-<number>`។
- Website បង្ហាញ KHQR card ដែល render ដោយ public KHQRPay image endpoint ឬបញ្ជូនទៅ `checkout_url` ប្រសិនបើមានតែ checkout URL។
- Browser redirect និង client-side polling មិនមែនជាភស្តុតាងនៃការបង់ប្រាក់ទេ។ Polling គ្រាន់តែបង្ហាញស្ថានភាពដែលបានរក្សាទុកពី webhook ប៉ុណ្ណោះ។
- Webhook ត្រូវ verify signature លើ raw request body មុន parse JSON; timestamp ត្រូវនៅក្នុង ±5 នាទី; event ID ត្រូវ deduplicate។
- មានតែ `payment.completed` ដែល verify ត្រឹមត្រូវ និង amount/currency ត្រូវគ្នានឹង requested USD amount ទើបប្ដូរ Order ទៅ `PAID`។
- `payment.expired` មិនអាចប្ដូរ Order ដែលបាន PAID រួចត្រឡប់ទៅ unpaid បានទេ។ `payment.completed` ដែលមាន `late: true` នៅតែត្រូវទទួលយក។
- មុន Cancel Order ដែលមាន KHQR payment ID ត្រូវរង់ចាំ 70 នាទីក្រោយ `expires_at` ហើយ retrieve payment ម្ដងទៀត; អនុញ្ញាតតែ status `expired` និង `monitoring_gap` មិនមែន true ប៉ុណ្ណោះ។

## 4. Tests

Run៖

`pytest -q`

Tests គ្របដណ្ដប់ signature ត្រឹមត្រូវ/ខុស, missing/malformed header, signing secret ទទេ, timestamp ចាស់/អនាគតលើស 5 នាទី, duplicate event, test event, late completion និង expired event ដែលមកក្រោយ paid។
