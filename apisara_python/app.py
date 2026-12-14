"""Python conversion of the apisara Paylink QR demo server.

Run from this directory with: python app.py
Required environment variables: PAYLINK_API_KEY and PAYLINK_WEBHOOK_SECRET.
Optional: PAYLINK_API_BASE_URL (defaults to https://paylinkapibank.com), PORT.
"""
import base64
import hashlib
import hmac
import io
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests
import qrcode
from flask import Flask, jsonify, request

app = Flask(__name__)
BASE_URL = os.getenv("PAYLINK_API_BASE_URL", "https://paylinkapibank.com").rstrip("/")
API_KEY = os.getenv("PAYLINK_API_KEY", "").strip()
WEBHOOK_SECRET = os.getenv("PAYLINK_WEBHOOK_SECRET", "").strip()
transactions = {}


def gateway_headers(json_body=False):
    if not API_KEY:
        raise RuntimeError("PAYLINK_API_KEY is not configured")
    headers = {"x-api-key": API_KEY, "Accept": "application/json"}
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def make_qr_data_url(qr_string):
    image = qrcode.make(qr_string)
    output = io.BytesIO()
    image.save(output, format="PNG")
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return "data:image/png;base64," + encoded


@app.get("/")
def health():
    return jsonify(service="apisara-python-paylink", status="ok")


@app.post("/api/generate-qr")
def generate_qr():
    try:
        body = request.get_json(silent=True) or {}
        currency = "KHR" if str(body.get("currency", "")).upper() == "KHR" else "USD"
        try:
            amount = float(body.get("amount"))
        except (TypeError, ValueError):
            amount = 0
        if amount <= 0:
            amount = 400 if currency == "KHR" else 0.10

        bill_number = "INV-" + str(int(time.time() * 1000)) + "-" + uuid.uuid4().hex[:6]
        response = requests.post(
            BASE_URL + "/api/v2/payment/generate-qr",
            headers=gateway_headers(json_body=True),
            json={
                "amount": int(round(amount)) if currency == "KHR" else round(amount, 2),
                "currency": currency,
                "billNumber": bill_number,
                "description": "QR Payment Checkout",
            },
            timeout=25,
        )
        try:
            data = response.json()
        except ValueError:
            data = {}

        if not response.ok or not data.get("success") or not data.get("qrString"):
            return jsonify(
                success=False,
                error=data.get("error") or data.get("message") or "Paylink failed to generate QR",
            ), response.status_code if not response.ok else 400

        tran_id = str(data.get("tranId") or data.get("transactionId") or "")
        if not tran_id:
            return jsonify(success=False, error="Paylink response did not include a transaction ID"), 502

        qr_image = make_qr_data_url(data["qrString"])
        transactions[tran_id] = {
            "tranId": tran_id,
            "paid": False,
            "status": "PENDING",
            "createdAt": datetime.now(timezone.utc).isoformat(),
        }
        return jsonify(
            success=True,
            tranId=tran_id,
            md5=data.get("md5"),
            bank=data.get("bank") or "ABA",
            merchantName=data.get("merchantName") or "Merchant Store",
            amount=data.get("amount", amount),
            amountFormatted=data.get("amountFormatted") or (
                str(round(amount)) if currency == "KHR" else f"{amount:.2f}"
            ),
            currency=data.get("currency") or currency,
            qrString=data["qrString"],
            qrImage=qr_image,
        )
    except requests.RequestException:
        app.logger.exception("Paylink QR request failed")
        return jsonify(success=False, error="Could not connect to Paylink gateway"), 502
    except RuntimeError as exc:
        return jsonify(success=False, error=str(exc)), 503
    except Exception:
        app.logger.exception("QR generation failed")
        return jsonify(success=False, error="Server error generating QR"), 500


@app.get("/api/payment-status/<path:tran_id>")
def payment_status(tran_id):
    tran_id = tran_id.strip()
    if not tran_id:
        return jsonify(success=False, error="Missing transaction ID"), 400

    cached = transactions.get(tran_id)
    if cached and cached.get("paid"):
        return jsonify(success=True, tranId=tran_id, paid=True, status="PAID")

    try:
        query = urlencode({"tranId": tran_id})
        response = requests.get(
            BASE_URL + "/api/v2/payment/check?" + query,
            headers=gateway_headers(),
            timeout=20,
        )
        response.raise_for_status()
        data = response.json()
        status = str(data.get("status") or data.get("orderStatus") or "PENDING").upper()
        paid = data.get("paid") is True or status in {
            "PAID", "SUCCESS", "COMPLETED", "SETTLED", "APPROVED"
        }
        if paid and cached is not None:
            cached.update(paid=True, status="PAID")
        return jsonify(success=True, tranId=tran_id, paid=paid, status="PAID" if paid else status)
    except Exception:
        app.logger.exception("Paylink status check failed")
        return jsonify(success=True, tranId=tran_id, paid=False, status="PENDING")


@app.post("/api/webhook")
def webhook():
    raw_body = request.get_data(cache=True)
    signature = (
        request.headers.get("X-Paylink-Signature")
        or request.headers.get("X-Webhook-Signature")
        or request.headers.get("X-Signature")
        or ""
    ).strip().removeprefix("sha256=")

    # Require a valid signature; never accept an unsigned settlement event.
    if not WEBHOOK_SECRET or not signature:
        return jsonify(status="invalid_signature"), 401
    expected = hmac.new(WEBHOOK_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        return jsonify(status="invalid_signature"), 401

    payload = request.get_json(silent=True) or {}
    tran_id = str(
        payload.get("tranId") or payload.get("transactionNo") or payload.get("transactionId") or ""
    )
    event_status = str(
        payload.get("event") or payload.get("orderStatus") or payload.get("status") or ""
    ).lower()
    if tran_id and ("success" in event_status or "paid" in event_status):
        existing = transactions.setdefault(tran_id, {"tranId": tran_id})
        existing.update(
            paid=True,
            status="PAID",
            settledAt=payload.get("settledAt") or payload.get("timestamp") or datetime.now(timezone.utc).isoformat(),
        )
    return jsonify(status="received")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "3000")))
