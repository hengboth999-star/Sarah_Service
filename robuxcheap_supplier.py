"""Robuxcheap supplier integration for automatic Roblox order fulfillment."""
import os
import threading
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from urllib.parse import quote

import requests
from flask import current_app, jsonify


API_BASE = "https://robuxcheap-supplier.onrender.com/api/v1"


class RobuxcheapError(Exception):
    def __init__(self, message, status=0, code="supplier_error"):
        self.message = str(message or "Robuxcheap request failed.")
        self.status = int(status or 0)
        self.code = str(code or "supplier_error")
        super().__init__(self.message)


def _key():
    return os.getenv("ROBUXCHEAP_API_KEY", "").strip()


def _request(method, path, *, params=None, payload=None):
    key = _key()
    if not key:
        raise RobuxcheapError("Robuxcheap API key is not configured.", 503, "not_configured")
    headers = {"Authorization": "Bearer " + key, "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        response = requests.request(
            method, API_BASE + path, headers=headers, params=params,
            json=payload, timeout=25
        )
    except requests.RequestException as exc:
        raise RobuxcheapError("Could not connect to Robuxcheap.", 0, "network_error") from exc
    try:
        data = response.json()
    except ValueError as exc:
        raise RobuxcheapError("Robuxcheap returned an invalid response.", response.status_code, "invalid_response") from exc
    if not isinstance(data, dict):
        raise RobuxcheapError("Robuxcheap returned an invalid response.", response.status_code, "invalid_response")
    if response.status_code not in (200, 201) or data.get("ok") is False:
        err = data.get("error")
        if isinstance(err, dict):
            message = err.get("message") or err.get("detail") or err.get("code")
            code = err.get("code") or "supplier_error"
        else:
            message = err or data.get("message") or "Robuxcheap rejected the request."
            code = data.get("code") or "supplier_error"
        raise RobuxcheapError(message, response.status_code, code)
    return data


def _object(data, key):
    value = data.get(key)
    return value if isinstance(value, dict) else data


def _db(db_path):
    import database as sqlite3
    con = sqlite3.connect(db_path, timeout=20)
    con.row_factory = sqlite3.Row
    return con


def preflight(username, amount, selling_price):
    catalog = _object(_request("GET", "/robux"), "robux")
    if not catalog.get("online", True) or not catalog.get("open", True):
        raise RobuxcheapError("Robux delivery is temporarily unavailable.", 409, "offline")
    try:
        amount = int(amount)
        stock = int(catalog.get("stock") or 0)
        minimum = int(catalog.get("min_order") or 50)
        maximum = min(int(catalog.get("max_order") or 5000), 5000)
        rate = Decimal(str(catalog.get("rate")))
        sale = Decimal(str(selling_price)).quantize(Decimal("0.01"))
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise RobuxcheapError("Could not read current Robuxcheap stock and rate.", 502, "invalid_catalog") from exc
    if amount < minimum or amount > maximum:
        raise RobuxcheapError(f"Robuxcheap accepts {minimum} to {maximum} Robux per order.", 400, "amount_out_of_range")
    if stock < amount:
        raise RobuxcheapError("Robuxcheap does not have enough Robux stock.", 409, "out_of_stock")
    cost = (Decimal(amount) * rate / Decimal(1000)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if cost < Decimal("0.01") or sale < cost:
        raise RobuxcheapError("This package price is lower than the current supplier cost. Please contact the store.", 409, "price_not_profitable")
    balance_data = _object(_request("GET", "/balance"), "balance")
    try:
        balance = Decimal(str(balance_data.get("balance"))).quantize(Decimal("0.01"))
    except (TypeError, ValueError, InvalidOperation) as exc:
        raise RobuxcheapError("Could not read your Robuxcheap reseller balance.", 502, "invalid_balance") from exc
    if balance < cost:
        raise RobuxcheapError(f"Robuxcheap reseller balance is too low. Required: ${cost:.2f}; available: ${balance:.2f}.", 402, "insufficient_balance")
    user_data = _request("GET", "/robux/users", params={"username": username})
    player = _object(user_data, "user")
    if not player.get("id") or not player.get("username"):
        raise RobuxcheapError("Robuxcheap could not verify this Roblox username.", 502, "invalid_user")
    return {
        "player": {
            "id": str(player["id"]),
            "name": str(player["username"]),
            "display_name": str(player.get("display_name") or player.get("displayName") or player["username"]),
        },
        "rate": str(rate),
        "supplier_cost": str(cost),
    }


def register_robuxcheap(app, db_path):
    columns = [
        ("robuxcheap_order_id", "TEXT DEFAULT ''"),
        ("robuxcheap_status", "TEXT DEFAULT 'NOT_STARTED'"),
        ("robuxcheap_error", "TEXT DEFAULT ''"),
        ("robuxcheap_last_check", "TEXT DEFAULT ''"),
    ]
    with _db(db_path) as con:
        existing = {row["name"] for row in con.execute("PRAGMA table_info(orders)")}
        for name, definition in columns:
            if name not in existing:
                con.execute(f"ALTER TABLE orders ADD COLUMN {name} {definition}")

    def load(code):
        with _db(db_path) as con:
            row = con.execute("SELECT * FROM orders WHERE order_code=?", (str(code).upper(),)).fetchone()
            return dict(row) if row else None

    def save(code, **fields):
        allowed = {name for name, _ in columns}
        if any(name not in allowed for name in fields):
            raise ValueError("Unexpected Robuxcheap order field.")
        if not fields:
            return
        fields["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sets = ", ".join(f"{name}=?" for name in fields)
        with _db(db_path) as con:
            con.execute(f"UPDATE orders SET {sets} WHERE order_code=?", (*fields.values(), str(code).upper()))

    def send_order(order):
        code = str(order["order_code"]).upper()
        current = load(code)
        if not current or current.get("robuxcheap_order_id") or current.get("robuxcheap_status") in ("SUBMITTING", "FAILED"):
            return
        if current.get("payment_status") != "PAID" or str(current.get("game") or "").strip().lower() != "roblox":
            return
        save(code, robuxcheap_status="SUBMITTING", robuxcheap_error="")
        try:
            result = _request("POST", "/robux/orders", payload={
                "username": str(current["game_username"]),
                "amount": int(current["amount"]),
                "external_id": code,
            })
            supplier_order = _object(result, "order")
            order_id = str(supplier_order.get("id") or supplier_order.get("order_id") or "")
            status = str(supplier_order.get("status") or "PENDING").upper()
            if not order_id:
                raise RobuxcheapError("Robuxcheap did not return an order ID.", 502, "invalid_response")
            save(code, robuxcheap_order_id=order_id, robuxcheap_status=status, robuxcheap_error="")
            if status in ("DELIVERED", "COMPLETED"):
                with _db(db_path) as con:
                    con.execute("UPDATE orders SET order_status='DELIVERED' WHERE order_code=?", (code,))
        except RobuxcheapError as exc:
            save(code, robuxcheap_status="FAILED", robuxcheap_error=f"{exc.code}: {exc.message}"[:500])
            current_app.logger.error("Robuxcheap order %s failed (%s): %s", code, exc.code, exc.message)
        except Exception:
            current_app.logger.exception("Robuxcheap order submission failed for %s", code)
            save(code, robuxcheap_status="FAILED", robuxcheap_error="Unexpected supplier integration error.")

    def process(code):
        order = load(code)
        if not order:
            return {"ok": False, "message": "Order not found."}, 404
        if str(order.get("game") or "").strip().lower() != "roblox":
            return {"ok": True, "applicable": False}
        if order.get("payment_status") != "PAID":
            return {"ok": True, "status": "WAITING_PAYMENT"}
        if not order.get("robuxcheap_order_id"):
            if order.get("robuxcheap_status") != "FAILED":
                send_order(order)
            order = load(code)
        elif order.get("robuxcheap_status") not in ("DELIVERED", "COMPLETED", "CANCELLED", "FAILED"):
            try:
                result = _request("GET", "/robux/orders/" + quote(str(order["robuxcheap_order_id"]), safe=""))
                supplier_order = _object(result, "order")
                status = str(supplier_order.get("status") or order.get("robuxcheap_status") or "PENDING").upper()
                save(code, robuxcheap_status=status, robuxcheap_error="")
                if status in ("DELIVERED", "COMPLETED"):
                    with _db(db_path) as con:
                        con.execute("UPDATE orders SET order_status='DELIVERED' WHERE order_code=?", (str(code).upper(),))
                order = load(code)
            except RobuxcheapError as exc:
                current_app.logger.warning("Robuxcheap status check failed for %s: %s", code, exc.code)
        return {
            "ok": True, "applicable": True, "paid": True,
            "supplier": "Robuxcheap",
            "supplier_order_id": order.get("robuxcheap_order_id") or "",
            "status": order.get("robuxcheap_status") or "NOT_STARTED",
            "message": order.get("robuxcheap_error") or "Robuxcheap order status updated.",
        }

    @app.get("/api/order/<code>/fulfillment-status")
    def robuxcheap_status(code):
        result = process(code.upper())
        if isinstance(result, tuple):
            return jsonify(result[0]), result[1]
        if result.get("applicable") and result.get("paid"):
            status = str(result.get("status") or "NOT_STARTED").upper()
            final = status in ("DELIVERED", "COMPLETED", "CANCELLED", "FAILED")
            return jsonify({
                "ok": True,
                "applicable": True,
                "paid": True,
                "status": status,
                "final": final,
                "delivered": int(result.get("delivered") or 0),
                "amount": int(result.get("amount") or 0),
                "message": result.get("message") or "Robuxcheap order status updated.",
                "reason": result.get("message") or "",
                "supplier": "Robuxcheap",
            })
        return jsonify(result)

    def trigger_async(code):
        def run():
            with app.app_context():
                try:
                    send_order(load(code) or {})
                except Exception:
                    current_app.logger.exception("Robuxcheap background fulfillment failed for %s", code)
        threading.Thread(target=run, daemon=True).start()

    app.extensions["robuxcheap_fulfill"] = trigger_async
    app.logger.info("Robuxcheap supplier integration registered; API key configured=%s", bool(_key()))
