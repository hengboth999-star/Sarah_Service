import os, json, hmac, hashlib, urllib.request, urllib.error, urllib.parse, io, html
import database as sqlite3
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timezone, timedelta
from flask import request, jsonify, render_template, redirect, url_for, abort, send_file, current_app

def register_robux_paylink(app, db_path, telegram_notify):
    webhook_secret = os.getenv("PAYLINK_WEBHOOK_SECRET", "").strip()
    try:
        khr_rate = Decimal(os.getenv("PAYLINK_KHR_PER_USD", "4100").strip())
        if khr_rate <= 0:
            khr_rate = None
    except (InvalidOperation, ValueError):
        khr_rate = None

    def db():
        con = sqlite3.connect(db_path, timeout=20)
        con.row_factory = sqlite3.Row
        return con

    def now():
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    def gateway(path, payload=None, idem=None, method="POST"):
        # Shared client mirrors the working Apisara Node.js v2 request contract.
        from paylink_client import request as paylink_request
        return paylink_request(path, payload, method)

    def expected_amount(order):
        usd = Decimal(str(order["price"]))
        if order["paylink_currency"] == "USD":
            return usd.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if order["paylink_currency"] == "KHR" and khr_rate:
            return (usd * khr_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        raise RuntimeError("សូមកំណត់ PAYLINK_KHR_PER_USD នៅ Render មុនប្រើ KHR។")

    def amount_matches(payment, order):
        try:
            quantum = Decimal("1") if order["paylink_currency"] == "KHR" else Decimal("0.01")
            got = Decimal(str(payment.get("amount"))).quantize(quantum)
            want = Decimal(str(order["paylink_amount"])).quantize(quantum)
            return got == want and str(payment.get("currency") or "").upper() == order["paylink_currency"]
        except (InvalidOperation, TypeError, ValueError):
            return False

    def mark_paid(code, payment):
        paid_at = now()
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            order = con.execute("SELECT * FROM orders WHERE order_code=?", (code,)).fetchone()
            if not order:
                con.rollback()
                return False
            if order["payment_status"] == "PAID":
                con.commit()
                trigger_supplier = current_app.extensions.get("buysellrobux_fulfill")
                if callable(trigger_supplier):
                    trigger_supplier(code)
                return True
            tran_id = str(payment.get("tranId") or payment.get("transactionId") or "")
            if not tran_id or tran_id != str(order["paylink_tran_id"]) or not amount_matches(payment, order):
                con.rollback()
                return False
            con.execute("""UPDATE orders SET payment_status='PAID', payment_verified_at=?,
                paylink_status='PAID', payment_reference=?, order_status='PROCESSING', updated_at=?
                WHERE order_code=? AND payment_status!='PAID'""",
                (paid_at, tran_id, paid_at, code))
            con.commit()
        trigger_supplier = current_app.extensions.get("buysellrobux_fulfill")
        if callable(trigger_supplier):
            trigger_supplier(code)
        try:
            paid_raw = paid_at
            paid_dt = datetime.strptime(paid_raw, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
            paid_time = paid_dt.astimezone(timezone(timedelta(hours=7))).strftime("%H:%M:%S")
            message = (
                "✅ <b>SARAH SERVICE — PAYMENT RECEIVED</b>\n"
                f"<b>Order:</b> <code>{html.escape(str(code))}</code>\n"
                f"<b>Customer name:</b> {html.escape(str(order['customer_name']))}\n"
                f"<b>Game / Product:</b> {html.escape(str(order['game']))}\n"
                f"<b>Product chosen:</b> {html.escape(str(order['product']))}\n"
                f"<b>Amount:</b> {html.escape(str(order['amount']))}\n"
                f"<b>Price:</b> {html.escape(str(order['paylink_amount']))} {html.escape(str(order['paylink_currency']))}\n"
                f"<b>Paid time:</b> {paid_time} (Cambodia)\n"
                "<b>Payment status:</b> PAID ✓\n"
                "<i>Robux fulfillment: automatic supplier delivery</i>"
            )
            telegram_notify(message)
        except Exception:
            current_app.logger.exception("Robux payment Telegram notification failed")
        return True

    @app.get("/paylink/robux/start/<code>")
    def robux_paylink_start(code):
        with db() as con:
            order = con.execute("SELECT * FROM orders WHERE order_code=?", (code.upper(),)).fetchone()
        if not order:
            abort(404)
        if order["payment_status"] == "PAID":
            return redirect(url_for("order_detail", code=code))
        if order["payment_method"] != "Paylink":
            abort(400)
        try:
            amount = expected_amount(order)
            if not order["paylink_tran_id"] or not order["paylink_qr_string"]:
                result = gateway("/api/v2/payment/generate-qr", {
                    "amount": int(amount) if order["paylink_currency"] == "KHR" else float(amount),
                    "currency": order["paylink_currency"],
                    "billNumber": order["order_code"],
                    "description": "SARAH SERVICE ROBUX - " + str(order["product"])
                })
                tran_id = str(result.get("tranId") or result.get("transactionId") or "")
                qr_string = str(result.get("qrString") or "")
                if result.get("success") is False or not tran_id or not qr_string:
                    raise RuntimeError("Paylink មិនបានផ្ញើ QR ឬ Transaction ID ត្រឹមត្រូវ។")
                with db() as con:
                    con.execute("""UPDATE orders SET paylink_tran_id=?, paylink_qr_string=?,
                        paylink_deep_link=?, paylink_amount=?, paylink_status='PENDING', updated_at=?
                        WHERE order_code=? AND payment_status!='PAID'""",
                        (tran_id, qr_string, str(result.get("deepLink") or ""), str(amount), now(), code.upper()))
            with db() as con:
                order = con.execute("SELECT * FROM orders WHERE order_code=?", (code.upper(),)).fetchone()
            return render_template("paylink_robux_qr.html", order=order, qr_error="")
        except Exception as exc:
            current_app.logger.exception("Robux Paylink QR creation failed for %s", code)
            return render_template("paylink_robux_qr.html", order=order, qr_error=str(exc)), 502

    @app.get("/paylink/robux/qr/<code>.png")
    def robux_paylink_qr(code):
        with db() as con:
            order = con.execute("SELECT paylink_qr_string FROM orders WHERE order_code=?", (code.upper(),)).fetchone()
        if not order or not order["paylink_qr_string"]:
            abort(404)
        import qrcode
        image = qrcode.make(order["paylink_qr_string"])
        output = io.BytesIO()
        image.save(output, format="PNG")
        output.seek(0)
        return send_file(output, mimetype="image/png", max_age=0)

    @app.get("/paylink/robux/status/<code>")
    def robux_paylink_status(code):
        with db() as con:
            order = con.execute("SELECT * FROM orders WHERE order_code=?", (code.upper(),)).fetchone()
        if not order:
            abort(404)
        if order["payment_status"] == "PAID":
            return jsonify(ok=True, paid=True)
        if not order["paylink_tran_id"]:
            return jsonify(ok=True, paid=False)
        try:
            # Match apisara's tested v2 status-check contract.
            result = gateway("/api/v2/payment/check", {"tranId": order["paylink_tran_id"]}, method="GET")
            status = str(result.get("status") or result.get("orderStatus") or result.get("paymentStatus") or "").upper()
            if status in ("PAID", "SUCCESS", "COMPLETED", "SETTLED", "APPROVED"):
                # The tested status endpoint may return only a status. The lookup
                # is for this exact stored transaction ID; validate any details
                # the provider does return against the order before settlement.
                result.setdefault("tranId", order["paylink_tran_id"])
                result.setdefault("amount", order["paylink_amount"])
                result.setdefault("currency", order["paylink_currency"])
                if mark_paid(code.upper(), result):
                    return jsonify(ok=True, paid=True)
        except Exception:
            current_app.logger.warning("Paylink payment check failed for %s", code)
        return jsonify(ok=True, paid=False)

    @app.post("/paylink/robux/webhook")
    def robux_paylink_webhook():
        raw = request.get_data(cache=False, as_text=False)
        if len(raw) > 32768:
            return jsonify(ok=False), 413
        if not webhook_secret:
            return jsonify(ok=False, error="not_configured"), 503
        signature = (request.headers.get("X-Signature") or request.headers.get("X-Paylink-Signature") or request.headers.get("X-Webhook-Signature") or "").strip()
        signature = signature.removeprefix("sha256=").strip()
        expected = hmac.new(webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected, signature):
            return jsonify(ok=False), 401
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return jsonify(ok=False), 400
        if not isinstance(event, dict):
            return jsonify(ok=False), 400
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        payment = data.get("payment") if isinstance(data.get("payment"), dict) else data
        if not payment:
            payment = event
        code = str(event.get("orderId") or event.get("order_id") or data.get("orderId") or data.get("order_id") or payment.get("orderId") or payment.get("order_id") or "")
        status = str(event.get("status") or event.get("event") or payment.get("status") or payment.get("orderStatus") or "").upper()
        if not code:
            return jsonify(ok=False), 400
        if not ("PAID" in status or "SUCCESS" in status or "COMPLETED" in status or "SETTLED" in status):
            return jsonify(ok=True, ignored=True)
        if not mark_paid(code.upper(), payment):
            return jsonify(ok=False, error="payment_not_verified"), 409
        return jsonify(ok=True, paid=True)
