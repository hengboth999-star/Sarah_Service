"""BuySellRobux server-side automatic Robux fulfillment integration."""
import os
import database as sqlite3
import threading
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import quote

import requests
from flask import abort, current_app, jsonify


API_BASE = "https://buysellrobux.com/api/v1"
API_KEY_ENV = "BUYSELLROBUX_API_KEY"


class BuySellRobuxError(Exception):
    def __init__(self, code, message, status=0, retry_after=None):
        self.code = str(code or "unknown")
        self.message = str(message or "BuySellRobux request failed.")
        self.status = int(status or 0)
        self.retry_after = retry_after
        super().__init__(self.message)


def api_key():
    return os.getenv(API_KEY_ENV, "").strip()


def is_configured():
    return bool(api_key())


def _request(method, path, *, params=None, payload=None):
    key = api_key()
    if not key:
        raise BuySellRobuxError("not_configured", "BuySellRobux API key is not configured.", 503)

    headers = {
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"

    try:
        response = requests.request(
            method,
            API_BASE + path,
            headers=headers,
            params=params,
            json=payload,
            timeout=20,
        )
    except requests.RequestException as exc:
        raise BuySellRobuxError("network_error", "Could not reach BuySellRobux.", 0) from exc

    try:
        body = response.json()
    except ValueError as exc:
        raise BuySellRobuxError("invalid_response", "BuySellRobux returned an invalid response.", response.status_code) from exc

    if not isinstance(body, dict):
        raise BuySellRobuxError("invalid_response", "BuySellRobux returned an invalid response.", response.status_code)

    if response.status_code not in (200, 201) or body.get("ok") is not True:
        error = body.get("error") if isinstance(body.get("error"), dict) else {}
        retry_after = response.headers.get("Retry-After", "")
        raise BuySellRobuxError(
            error.get("code") or "http_" + str(response.status_code),
            error.get("message") or "BuySellRobux refused the request.",
            response.status_code,
            int(retry_after) if str(retry_after).isdigit() else None,
        )

    return body


def get_catalog():
    body = _request("GET", "/robux")
    return body.get("robux") or {}


def get_balance():
    body = _request("GET", "/balance")
    if str(body.get("currency") or "").upper() != "USDT":
        raise BuySellRobuxError("invalid_balance", "Supplier balance currency is not USDT.", 502)
    try:
        return Decimal(str(body.get("balance")))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise BuySellRobuxError("invalid_balance", "Could not read supplier balance.", 502) from exc


def lookup_player(username):
    body = _request("GET", "/robux/users", params={"username": username})
    user = body.get("user")
    if not isinstance(user, dict) or not user.get("id") or not user.get("username"):
        raise BuySellRobuxError("invalid_response", "BuySellRobux did not return a verified Roblox player.", 502)
    return {
        "id": str(user["id"]),
        "name": str(user["username"]),
        "display_name": str(user.get("display_name") or user["username"]),
    }


def preflight(username, amount, selling_price):
    """Verify provider availability, player identity, package limits and gross margin before checkout."""
    catalog = get_catalog()
    if not catalog.get("online") or not catalog.get("open"):
        raise BuySellRobuxError("offline", "Robux delivery is temporarily unavailable. Please try again later.", 409)

    try:
        amount = int(amount)
        minimum = int(catalog.get("min_order") or 0)
        maximum = min(int(catalog.get("max_order") or 5000), 5000)
        stock = int(catalog.get("stock") or 0)
        rate = Decimal(str(catalog.get("rate")))
        sale_price = Decimal(str(selling_price)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (TypeError, ValueError, InvalidOperation):
        raise BuySellRobuxError("invalid_catalog", "Could not read current supplier prices.", 502)

    if not minimum or rate <= 0:
        raise BuySellRobuxError("not_on_sale", "Robux are not currently available from the supplier.", 409)
    if amount < minimum or amount > maximum:
        raise BuySellRobuxError("amount_out_of_range", f"Supplier accepts {minimum} to {maximum} Robux per order.", 400)
    if stock < amount:
        raise BuySellRobuxError("out_of_stock", "Supplier stock is currently too low for this package.", 409)

    supplier_cost = (Decimal(amount) / Decimal(1000) * rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    if supplier_cost < Decimal("0.01") or supplier_cost > sale_price:
        raise BuySellRobuxError(
            "price_not_profitable",
            "This package price is currently lower than the supplier cost. Please contact the store.",
            409,
        )

    if get_balance() < supplier_cost:
        raise BuySellRobuxError(
            "insufficient_balance",
            "Automatic Robux delivery is temporarily unavailable. Please contact the store.",
            402,
        )

    player = lookup_player(username)
    return {
        "player": player,
        "rate": str(rate),
        "supplier_cost": str(supplier_cost),
        "catalog": catalog,
    }


def _db(db_path):
    con = sqlite3.connect(db_path, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def register_buysellrobux(app, db_path, telegram_notify):
    """Register DB migrations and the customer-safe fulfillment status endpoint."""
    columns = [
        ("buysell_external_id", "TEXT DEFAULT ''"),
        ("buysell_order_number", "TEXT DEFAULT ''"),
        ("buysell_status", "TEXT DEFAULT 'NOT_STARTED'"),
        ("buysell_final", "INTEGER NOT NULL DEFAULT 0"),
        ("buysell_delivered", "INTEGER NOT NULL DEFAULT 0"),
        ("buysell_rate", "TEXT DEFAULT ''"),
        ("buysell_price", "TEXT DEFAULT ''"),
        ("buysell_charged", "TEXT DEFAULT ''"),
        ("buysell_refunded", "TEXT DEFAULT ''"),
        ("buysell_reason", "TEXT DEFAULT ''"),
        ("buysell_message", "TEXT DEFAULT ''"),
        ("buysell_error_code", "TEXT DEFAULT ''"),
        ("buysell_error_message", "TEXT DEFAULT ''"),
        ("buysell_last_action_at", "TEXT DEFAULT ''"),
        ("buysell_next_attempt_at", "TEXT DEFAULT ''"),
        ("buysell_last_poll_at", "TEXT DEFAULT ''"),
        ("buysell_notified", "INTEGER NOT NULL DEFAULT 0"),
    ]
    with _db(db_path) as con:
        existing = {row["name"] for row in con.execute("PRAGMA table_info(orders)")}
        for name, definition in columns:
            if name not in existing:
                con.execute(f"ALTER TABLE orders ADD COLUMN {name} {definition}")

    def load_order(code):
        with _db(db_path) as con:
            return con.execute(
                "SELECT * FROM orders WHERE order_code=?",
                (str(code).upper(),),
            ).fetchone()

    def save_fields(code, **fields):
        if not fields:
            return
        allowed = {name for name, _ in columns} | {"order_status"}
        if any(name not in allowed for name in fields):
            raise ValueError("Unexpected BuySellRobux database field.")
        assignments = ", ".join(f"{name}=?" for name in fields)
        values = list(fields.values()) + [str(code).upper()]
        with _db(db_path) as con:
            con.execute(
                f"UPDATE orders SET {assignments}, updated_at=? WHERE order_code=?",
                list(fields.values()) + [_utc_now(), str(code).upper()],
            )

    def notify_admin_once(code, order, status, message):
        with _db(db_path) as con:
            con.execute("BEGIN IMMEDIATE")
            current = con.execute(
                "SELECT buysell_notified FROM orders WHERE order_code=?",
                (str(code).upper(),),
            ).fetchone()
            if not current or current["buysell_notified"]:
                con.commit()
                return
            con.execute(
                "UPDATE orders SET buysell_notified=1, updated_at=? WHERE order_code=?",
                (_utc_now(), str(code).upper()),
            )
            con.commit()
        try:
            telegram_notify(
                "⚠️ <b>SARAH SERVICE — ROBUX SUPPLIER UPDATE</b>\n"
                f"<b>Order:</b> <code>{str(code)}</code>\n"
                f"<b>Roblox:</b> {str(order['game_username'])}\n"
                f"<b>Package:</b> {str(order['amount'])} Robux\n"
                f"<b>Supplier status:</b> {status}\n"
                f"<b>Details:</b> {message or 'Please review this order.'}\n"
                "<i>Customer refund, if needed, must be handled separately.</i>"
            )
        except Exception:
            current_app.logger.exception("BuySellRobux admin notification failed for %s", code)

    def store_supplier_order(code, supplier_order):
        status = str(supplier_order.get("status") or "in_line")
        final = bool(supplier_order.get("final"))
        fields = {
            "buysell_order_number": str(supplier_order.get("number") or ""),
            "buysell_external_id": str(supplier_order.get("external_id") or code),
            "buysell_status": status,
            "buysell_final": 1 if final else 0,
            "buysell_delivered": int(supplier_order.get("delivered") or 0),
            "buysell_rate": str(supplier_order.get("rate") or ""),
            "buysell_price": str(supplier_order.get("price") or ""),
            "buysell_charged": str(supplier_order.get("charged") or ""),
            "buysell_refunded": str(supplier_order.get("refunded") or ""),
            "buysell_reason": str(supplier_order.get("reason") or ""),
            "buysell_message": str(supplier_order.get("message") or ""),
            "buysell_error_code": "",
            "buysell_error_message": "",
            "buysell_next_attempt_at": "",
        }
        if status == "delivered" and final:
            fields["order_status"] = "DELIVERED"
        save_fields(code, **fields)
        if final and status in ("partly_delivered", "not_delivered"):
            notify_admin_once(code, load_order(code), status, fields["buysell_message"] or fields["buysell_reason"])

    def set_error(code, error, *, retry=False):
        now = _utc_now()
        delay = error.retry_after or (15 if error.status in (0, 500, 503) else 60)
        next_attempt = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds").replace("+00:00", "Z")
        fields = {
            "buysell_status": "RETRY_WAIT" if retry else "FAILED",
            "buysell_error_code": error.code,
            "buysell_error_message": error.message[:500],
            "buysell_last_action_at": now,
            "buysell_next_attempt_at": next_attempt if retry else "",
        }
        save_fields(code, **fields)
        if not retry or error.code == "insufficient_balance":
            notify_admin_once(code, load_order(code), ("RETRY_WAIT: " if retry else "FAILED: ") + error.code, error.message)

    def recover_by_external_id(external_id):
        body = _request(
            "GET",
            "/robux/orders",
            params={"external_id": external_id},
        )
        orders = body.get("orders") or []
        return orders[0] if orders else None

    def submit_order(order):
        code = str(order["order_code"])
        now = _utc_now()
        next_attempt = _parse_time(order["buysell_next_attempt_at"])
        if next_attempt and next_attempt > datetime.now(timezone.utc):
            return

        # Mark the attempt before the network call. Repeating the same external_id is safe
        # according to the provider's idempotency contract, including after a lost response.
        save_fields(
            code,
            buysell_external_id=code,
            buysell_status="SUBMITTING",
            buysell_last_action_at=now,
            buysell_error_code="",
            buysell_error_message="",
            buysell_next_attempt_at=(datetime.now(timezone.utc) + timedelta(seconds=15)).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
        try:
            catalog = get_catalog()
            if not catalog.get("open") or not catalog.get("online"):
                raise BuySellRobuxError("offline", "Supplier delivery is offline or closed.", 409)
            amount = int(order["amount"])
            rate = Decimal(str(catalog.get("rate")))
            minimum = int(catalog.get("min_order") or 0)
            maximum = min(int(catalog.get("max_order") or 5000), 5000)
            if amount < minimum or amount > maximum or int(catalog.get("stock") or 0) < amount:
                raise BuySellRobuxError("out_of_stock", "Supplier does not currently have enough Robux.", 409)
            cost = (Decimal(amount) / Decimal(1000) * rate).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            if cost > Decimal(str(order["price"])).quantize(Decimal("0.01")):
                raise BuySellRobuxError("price_not_profitable", "Supplier cost is now higher than the customer's paid price.", 409)
            if get_balance() < cost:
                raise BuySellRobuxError(
                    "insufficient_balance",
                    "Supplier USDT balance is not enough to fulfill this order.",
                    402,
                )

            payload = {
                "username": str(order["game_username"]),
                "user_id": str(order["roblox_user_id"]),
                "amount": amount,
                "external_id": code,
                "rate": str(rate),
            }
            body = _request("POST", "/robux/orders", payload=payload)
            supplier_order = body.get("order")
            if not isinstance(supplier_order, dict) or not supplier_order.get("number"):
                raise BuySellRobuxError("invalid_response", "Supplier did not return an order number.", 502)
            store_supplier_order(code, supplier_order)
        except BuySellRobuxError as error:
            if error.code == "external_id_used":
                try:
                    recovered = recover_by_external_id(code)
                    if recovered and recovered.get("number"):
                        store_supplier_order(code, recovered)
                        return
                except BuySellRobuxError:
                    pass
            retryable = error.code in {
                "network_error", "server_error", "busy", "out_of_stock",
                "offline", "too_many_waiting", "rate_limited", "rate_changed", "http_429",
                "http_500", "http_503", "insufficient_balance",
            } or error.status in (0, 429, 500, 503)
            set_error(code, error, retry=retryable)
        except Exception as error:
            current_app.logger.exception("BuySellRobux order submission failed for %s", code)
            set_error(
                code,
                BuySellRobuxError("internal_error", "The supplier order could not be submitted."),
                retry=True,
            )

    def poll_order(order):
        code = str(order["order_code"])
        number = str(order["buysell_order_number"] or "")
        if not number:
            return
        status = str(order["buysell_status"] or "")
        if status in ("checking",):
            interval = 180
        else:
            interval = 5
        last_poll = _parse_time(order["buysell_last_poll_at"])
        if last_poll and (datetime.now(timezone.utc) - last_poll).total_seconds() < interval:
            return

        save_fields(code, buysell_last_poll_at=_utc_now())
        try:
            body = _request("GET", "/robux/orders/" + quote(number, safe=""))
            supplier_order = body.get("order")
            if isinstance(supplier_order, dict):
                store_supplier_order(code, supplier_order)
        except BuySellRobuxError as error:
            if error.code in ("order_not_found", "unauthorized", "api_not_allowed"):
                set_error(code, error, retry=False)
            else:
                current_app.logger.warning("BuySellRobux status check failed for %s: %s", code, error.code)

    def process_order(code):
        order = load_order(code)
        if not order:
            abort(404)
        if str(order["game"] or "").strip().lower() != "roblox":
            return {"ok": True, "applicable": False}
        if order["payment_status"] != "PAID":
            return {"ok": True, "paid": False, "status": "WAITING_PAYMENT"}
        if not is_configured():
            return {"ok": False, "paid": True, "status": "NOT_CONFIGURED", "message": "Automatic delivery is not configured. Please contact the store."}

        if not order["buysell_order_number"] and order["buysell_status"] != "FAILED":
            submit_order(order)
            order = load_order(code)
        elif order["buysell_order_number"] and not order["buysell_final"] and order["buysell_status"] != "FAILED":
            poll_order(order)
            order = load_order(code)

        status = str(order["buysell_status"] or "NOT_STARTED")
        final = bool(order["buysell_final"])
        if status == "delivered" and final and order["telegram_chat_id"]:
            with _db(db_path) as notify_con:
                notify_con.execute("BEGIN IMMEDIATE")
                row = notify_con.execute("SELECT telegram_delivery_notified FROM orders WHERE order_code=?", (code,)).fetchone()
                send_delivery = bool(row and not row["telegram_delivery_notified"])
                if send_delivery: notify_con.execute("UPDATE orders SET telegram_delivery_notified=1 WHERE order_code=? AND telegram_delivery_notified=0", (code,))
            if send_delivery:
                sender = current_app.extensions.get("customer_telegram_send")
                if callable(sender):
                    try:
                        sender(order["telegram_chat_id"], "✅ Robux has been Delivered / Robux បានផ្ញើរួចរាល់.")
                        sender(order["telegram_chat_id"], "🙏 Thank you for using our service.")
                    except Exception:
                        current_app.logger.exception("Customer Telegram delivery notification failed for %s", code)
        if status == "delivered" and final:
            customer_message = "Robux has been Delivered / Robux បានផ្ញើរួចរាល់."
        elif status in ("partly_delivered", "not_delivered", "FAILED"):
            customer_message = "There is a supplier issue. SARAH SERVICE has been notified and will review your order."
        elif status == "checking":
            customer_message = "The supplier is checking this order manually. Please wait."
        elif status == "in_line":
            customer_message = "Your Robux order is in the supplier queue."
        elif status == "sending":
            customer_message = "Robux are being sent to your Roblox account."
        elif status == "RETRY_WAIT":
            customer_message = "The supplier is temporarily busy. Your order will be retried automatically."
        elif status == "SUBMITTING":
            customer_message = "Your order is being sent to the supplier."
        else:
            customer_message = "Your payment is confirmed. Automatic Robux delivery is starting."
        return {
            "ok": True,
            "applicable": True,
            "paid": True,
            "status": status,
            "final": final,
            "delivered": int(order["buysell_delivered"] or 0),
            "amount": int(order["amount"] or 0),
            "message": customer_message,
            "reason": str(order["buysell_reason"] or ""),
        }

    @app.get("/api/order/<code>/fulfillment-status")
    def buysellrobux_fulfillment_status(code):
        return jsonify(process_order(code.upper()))

    def trigger_async(code):
        def run():
            with app.app_context():
                try:
                    process_order(code)
                except Exception:
                    current_app.logger.exception("BuySellRobux background fulfillment failed for %s", code)
        threading.Thread(target=run, daemon=True).start()

    app.extensions["buysellrobux_fulfill"] = trigger_async

    app.logger.info(
        "BuySellRobux integration registered; API key configured=%s",
        is_configured(),
    )
