import os
import re
import json
import hmac
import hashlib
import html
import secrets
import sqlite3
import urllib.request
import urllib.parse
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone
from io import BytesIO

from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect, render_template,
    request, session, url_for
)


def register_customer_accounts(app, db_path, csrf_check, csrf_getter, telegram_notify=None, notify_paid_order=None):
    bp = Blueprint("customer", __name__)
    bot_token = os.getenv("CUSTOMER_TELEGRAM_BOT_TOKEN", "").strip()
    bot_username = os.getenv("CUSTOMER_TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
    webhook_secret = os.getenv("CUSTOMER_TELEGRAM_WEBHOOK_SECRET", "").strip()
    paylink_secret = os.getenv("PAYLINK_WEBHOOK_SECRET", "").strip()
    try:
        khr_rate = Decimal(os.getenv("PAYLINK_KHR_PER_USD", "4100"))
    except InvalidOperation:
        khr_rate = Decimal("4100")

    def db():
        con = sqlite3.connect(db_path, timeout=20)
        con.row_factory = sqlite3.Row
        return con

    def now():
        return datetime.now(timezone.utc)

    def stamp(value=None):
        return (value or now()).strftime("%Y-%m-%d %H:%M:%S UTC")

    def api(method, fields):
        if not bot_token:
            raise RuntimeError("Customer Telegram bot is not configured.")
        payload = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{bot_token}/{method}",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        with urllib.request.urlopen(req, timeout=12) as response:
            data = json.loads(response.read().decode())
        if not data.get("ok"):
            raise RuntimeError("Telegram API rejected the request.")
        return data.get("result")

    def paylink(path, payload=None, method="POST"):
        from paylink_client import request as paylink_request
        return paylink_request(path, payload, method)

    def ensure_tables():
        with db() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id TEXT UNIQUE NOT NULL,
                username TEXT DEFAULT '',
                first_name TEXT DEFAULT '',
                last_name TEXT DEFAULT '',
                balance_usd TEXT NOT NULL DEFAULT '0.00',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS customer_login_requests (
                token_hash TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'PENDING',
                telegram_id TEXT DEFAULT '',
                customer_id INTEGER,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS wallet_topups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topup_code TEXT UNIQUE NOT NULL,
                customer_id INTEGER NOT NULL,
                amount_usd TEXT NOT NULL,
                tran_id TEXT DEFAULT '',
                qr_string TEXT DEFAULT '',
                payment_status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT NOT NULL,
                paid_at TEXT DEFAULT '',
                FOREIGN KEY(customer_id) REFERENCES customers(id)
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS wallet_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL,
                topup_code TEXT UNIQUE NOT NULL,
                amount_usd TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(customer_id) REFERENCES customers(id)
            )""")
            if not any(r["name"] == "customer_id" for r in con.execute("PRAGMA table_info(orders)")):
                con.execute("ALTER TABLE orders ADD COLUMN customer_id INTEGER")
            con.execute("CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders(customer_id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_login_expiry ON customer_login_requests(expires_at)")
            con.execute("""CREATE TABLE IF NOT EXISTS wallet_spends (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_code TEXT UNIQUE NOT NULL,
                customer_id INTEGER NOT NULL,
                amount_usd TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(customer_id) REFERENCES customers(id)
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS wallet_adjustments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id INTEGER NOT NULL,
                admin_username TEXT NOT NULL,
                adjustment_usd TEXT NOT NULL,
                balance_before TEXT NOT NULL,
                balance_after TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(customer_id) REFERENCES customers(id)
            )""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_wallet_adjustments_customer ON wallet_adjustments(customer_id, id DESC)")

    @bp.before_app_request
    def prepare_customer_tables():
        ensure_tables()

    @bp.app_context_processor
    def inject_customer_context():
        customer = None
        customer_id = session.get("customer_id")
        if customer_id:
            with db() as con:
                row = con.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
                customer = dict(row) if row else None
        return {
            "signed_in_customer": customer,
            "customer_bot_ready": bool(bot_token and bot_username and webhook_secret),
            "customer_csrf": csrf_getter
        }

    @bp.get("/language/<language>")
    def set_language(language):
        if language not in ("km", "en"):
            abort(404)
        session["language"] = language
        target = request.referrer or url_for("home")
        if not target.startswith("/") or target.startswith("//"):
            target = url_for("home")
        return redirect(target)

    @bp.get("/account")
    def account():
        customer_id = session.get("customer_id")
        customer = None
        orders = []
        if customer_id:
            with db() as con:
                customer = con.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
                orders = con.execute(
                    "SELECT * FROM orders WHERE customer_id=? ORDER BY id DESC LIMIT 100",
                    (customer_id,)
                ).fetchall()
        return render_template("customer_account.html", customer=customer, orders=orders)

    @bp.post("/account/login/start")
    def login_start():
        csrf_check()
        if not bot_token or not bot_username or not webhook_secret:
            return jsonify(ok=False, error="The store Telegram login bot is not configured yet."), 503
        token = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        expiry = now() + timedelta(minutes=10)
        with db() as con:
            con.execute("DELETE FROM customer_login_requests WHERE expires_at < ?", (stamp(now()-timedelta(days=1)),))
            con.execute(
                "INSERT INTO customer_login_requests(token_hash,status,expires_at,created_at) VALUES(?,?,?,?)",
                (token_hash, "PENDING", stamp(expiry), stamp())
            )
        return jsonify(
            ok=True,
            token=token,
            bot_url=f"https://t.me/{bot_username}?start=login_{token}",
            expires_in=600
        )

    @bp.get("/api/customer/login-status/<token>")
    def login_status(token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,60}", token):
            abort(404)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with db() as con:
            row = con.execute(
                "SELECT * FROM customer_login_requests WHERE token_hash=?",
                (token_hash,)
            ).fetchone()
            if not row:
                return jsonify(ok=False, status="NOT_FOUND"), 404
            if row["status"] == "PENDING" and row["expires_at"] < stamp():
                con.execute("UPDATE customer_login_requests SET status='EXPIRED' WHERE token_hash=?", (token_hash,))
                return jsonify(ok=True, status="EXPIRED")
            if row["status"] != "APPROVED" or not row["customer_id"]:
                return jsonify(ok=True, status=row["status"])
            customer = con.execute("SELECT * FROM customers WHERE id=?", (row["customer_id"],)).fetchone()
            if not customer:
                return jsonify(ok=False, status="NOT_FOUND"), 404
            browser_token = session.get("customer_token")
            language = session.get("language", "km")
            session.clear()
            session.permanent = True
            session["language"] = language
            session["customer_id"] = customer["id"]
            if browser_token:
                session["customer_token"] = browser_token
                con.execute(
                    "UPDATE orders SET customer_id=? WHERE customer_token=? AND (customer_id IS NULL OR customer_id=?)",
                    (customer["id"], browser_token, customer["id"])
                )
            con.execute("UPDATE customer_login_requests SET status='CONSUMED' WHERE token_hash=?", (token_hash,))
            return jsonify(ok=True, status="APPROVED", redirect=url_for("customer.account"))

    @bp.post("/account/logout")
    def logout():
        csrf_check()
        session.pop("customer_id", None)
        flash("You have signed out.", "success")
        return redirect(url_for("home"))

    @bp.post("/telegram/customer/webhook")
    def telegram_webhook():
        if not webhook_secret or request.headers.get("X-Telegram-Bot-Api-Secret-Token", "") != webhook_secret:
            abort(403)
        update = request.get_json(silent=True) or {}
        message = update.get("message") or {}
        callback = update.get("callback_query") or {}

        if message:
            chat = message.get("chat") or {}
            user = message.get("from") or {}
            if chat.get("type") != "private" or str(chat.get("id")) != str(user.get("id")):
                return jsonify(ok=True)
            text = str(message.get("text") or "")
            match = re.match(r"^/start(?:@\w+)?\s+login_([A-Za-z0-9_-]{20,60})$", text)
            if not match:
                api("sendMessage", {
                    "chat_id": str(chat["id"]),
                    "text": "Welcome to SARAH SERVICE login. Please start the login from the store website."
                })
                return jsonify(ok=True)
            token = match.group(1)
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            with db() as con:
                login = con.execute(
                    "SELECT * FROM customer_login_requests WHERE token_hash=? AND status='PENDING'",
                    (token_hash,)
                ).fetchone()
            if not login or login["expires_at"] < stamp():
                api("sendMessage", {"chat_id": str(chat["id"]), "text": "This login request has expired. Return to SARAH SERVICE and try again."})
                return jsonify(ok=True)
            keyboard = {
                "inline_keyboard": [[
                    {"text": "Yes, log me in", "callback_data": "login_yes:" + token},
                    {"text": "No", "callback_data": "login_no:" + token}
                ]]
            }
            api("sendMessage", {
                "chat_id": str(chat["id"]),
                "text": "Confirm that you want to sign in to SARAH SERVICE on the browser that requested this login.",
                "reply_markup": json.dumps(keyboard)
            })
            return jsonify(ok=True)

        if callback:
            data = str(callback.get("data") or "")
            user = callback.get("from") or {}
            message_obj = callback.get("message") or {}
            chat = message_obj.get("chat") or {}
            if chat.get("type") != "private" or str(chat.get("id")) != str(user.get("id")):
                api("answerCallbackQuery", {"callback_query_id": callback.get("id", ""), "text": "Please use the private bot chat."})
                return jsonify(ok=True)
            match = re.fullmatch(r"login_(yes|no):([A-Za-z0-9_-]{20,60})", data)
            if not match:
                return jsonify(ok=True)
            decision, token = match.groups()
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            if decision == "no":
                with db() as con:
                    con.execute(
                        "UPDATE customer_login_requests SET status='DENIED' WHERE token_hash=? AND status='PENDING'",
                        (token_hash,)
                    )
                api("answerCallbackQuery", {"callback_query_id": callback.get("id", ""), "text": "Login cancelled."})
                api("editMessageText", {
                    "chat_id": str(chat["id"]),
                    "message_id": str(message_obj.get("message_id")),
                    "text": "Login request cancelled. You are not signed in."
                })
                return jsonify(ok=True)

            with db() as con:
                login = con.execute(
                    "SELECT * FROM customer_login_requests WHERE token_hash=? AND status='PENDING'",
                    (token_hash,)
                ).fetchone()
                if not login or login["expires_at"] < stamp():
                    api("answerCallbackQuery", {"callback_query_id": callback.get("id", ""), "text": "This login request expired."})
                    return jsonify(ok=True)
                telegram_id = str(user.get("id"))
                username = str(user.get("username") or "")[:64]
                first_name = str(user.get("first_name") or "")[:100]
                last_name = str(user.get("last_name") or "")[:100]
                con.execute(
                    """INSERT INTO customers(telegram_id,username,first_name,last_name,created_at,updated_at)
                       VALUES(?,?,?,?,?,?)
                       ON CONFLICT(telegram_id) DO UPDATE SET username=excluded.username,
                       first_name=excluded.first_name,last_name=excluded.last_name,updated_at=excluded.updated_at""",
                    (telegram_id, username, first_name, last_name, stamp(), stamp())
                )
                customer = con.execute("SELECT id FROM customers WHERE telegram_id=?", (telegram_id,)).fetchone()
                con.execute(
                    "UPDATE customer_login_requests SET status='APPROVED',telegram_id=?,customer_id=? WHERE token_hash=? AND status='PENDING'",
                    (telegram_id, customer["id"], token_hash)
                )
            api("answerCallbackQuery", {"callback_query_id": callback.get("id", ""), "text": "Login approved."})
            api("editMessageText", {
                "chat_id": str(chat["id"]),
                "message_id": str(message_obj.get("message_id")),
                "text": "✅ SARAH SERVICE login approved. You can return to the website."
            })
            return jsonify(ok=True)

        return jsonify(ok=True)

    @bp.get("/leaderboard")
    def leaderboard():
        with db() as con:
            rows = con.execute("""
                SELECT c.first_name,c.username,COUNT(o.id) order_count,COALESCE(SUM(o.price),0) total_spent
                FROM customers c JOIN orders o ON o.customer_id=c.id
                WHERE o.payment_status='PAID'
                GROUP BY c.id ORDER BY total_spent DESC,order_count DESC LIMIT 20
            """).fetchall()
        return render_template("leaderboard.html", leaders=rows)

    @bp.get("/search")
    def search():
        q = request.args.get("q", "").strip()[:80]
        games = []
        packages = []
        if q:
            like = "%" + q + "%"
            with db() as con:
                games = con.execute(
                    "SELECT * FROM games WHERE active=1 AND (name LIKE ? OR description LIKE ?) ORDER BY name LIMIT 20",
                    (like, like)
                ).fetchall()
                packages = con.execute(
                    """SELECT p.*,g.name game_name,g.slug FROM packages p JOIN games g ON g.id=p.game_id
                       WHERE p.active=1 AND g.active=1 AND (p.name LIKE ? OR g.name LIKE ?)
                       ORDER BY g.name,p.amount LIMIT 30""",
                    (like, like)
                ).fetchall()
        return render_template("store_search.html", q=q, games=games, packages=packages)

    @bp.get("/admin/customers")
    def admin_customers():
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login"))
        q = request.args.get("q", "").strip()[:80]
        with db() as con:
            if q:
                like = "%" + q + "%"
                rows = con.execute("""
                    SELECT c.*,COUNT(o.id) order_count,COALESCE(SUM(CASE WHEN o.payment_status='PAID' THEN o.price ELSE 0 END),0) paid_total
                    FROM customers c LEFT JOIN orders o ON o.customer_id=c.id
                    WHERE c.username LIKE ? OR c.first_name LIKE ? OR c.telegram_id LIKE ?
                    GROUP BY c.id ORDER BY c.id DESC LIMIT 200
                """, (like, like, like)).fetchall()
            else:
                rows = con.execute("""
                    SELECT c.*,COUNT(o.id) order_count,COALESCE(SUM(CASE WHEN o.payment_status='PAID' THEN o.price ELSE 0 END),0) paid_total
                    FROM customers c LEFT JOIN orders o ON o.customer_id=c.id
                    GROUP BY c.id ORDER BY c.id DESC LIMIT 200
                """).fetchall()
        with db() as con:
            adjustments = con.execute("""
                SELECT a.*,c.first_name,c.last_name,c.username,c.telegram_id
                FROM wallet_adjustments a JOIN customers c ON c.id=a.customer_id
                ORDER BY a.id DESC LIMIT 100
            """).fetchall()
        return render_template("admin_customers.html", customers=rows, q=q, adjustments=adjustments)

    @bp.post("/admin/customers/<int:customer_id>/balance")
    def admin_adjust_customer_balance(customer_id):
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login"))
        csrf_check()
        raw_amount = (request.form.get("adjustment_usd") or "").strip()
        reason = (request.form.get("reason") or "").strip()
        try:
            adjustment = Decimal(raw_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if adjustment == 0 or abs(adjustment) > Decimal("10000.00"):
                raise InvalidOperation()
        except (InvalidOperation, ValueError):
            flash("Enter a non-zero adjustment between -$10,000 and $10,000.", "error")
            return redirect(url_for("customer.admin_customers", q=request.form.get("q", "")))
        if len(reason) < 5 or len(reason) > 250:
            flash("Enter a reason between 5 and 250 characters.", "error")
            return redirect(url_for("customer.admin_customers", q=request.form.get("q", "")))

        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            customer = con.execute(
                "SELECT id,balance_usd FROM customers WHERE id=?", (customer_id,)
            ).fetchone()
            if not customer:
                con.rollback()
                abort(404)
            before = Decimal(str(customer["balance_usd"] or "0.00")).quantize(Decimal("0.01"))
            after = (before + adjustment).quantize(Decimal("0.01"))
            if after < 0:
                con.rollback()
                flash("The adjustment cannot make the customer's wallet balance negative.", "error")
                return redirect(url_for("customer.admin_customers", q=request.form.get("q", "")))
            created_at = stamp()
            con.execute(
                "UPDATE customers SET balance_usd=?,updated_at=? WHERE id=?",
                (str(after), created_at, customer_id)
            )
            con.execute(
                """INSERT INTO wallet_adjustments
                   (customer_id,admin_username,adjustment_usd,balance_before,balance_after,reason,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    customer_id, str(session.get("admin_username") or "admin")[:80],
                    str(adjustment), str(before), str(after), reason, created_at
                )
            )
            con.commit()
        flash(
            "Wallet updated: " + ("+" if adjustment > 0 else "") + f"${adjustment:.2f}. New balance: ${after:.2f}.",
            "success"
        )
        return redirect(url_for("customer.admin_customers", q=request.form.get("q", "")))

    @bp.post("/wallet/top-up")
    def create_topup():
        csrf_check()
        customer_id = session.get("customer_id")
        if not customer_id:
            return redirect(url_for("customer.account"))
        raw_amount = (request.form.get("custom_amount") or request.form.get("preset_amount") or "").strip()
        try:
            amount = Decimal(raw_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if amount < Decimal("1.00") or amount > Decimal("500.00"):
                raise InvalidOperation()
        except (InvalidOperation, ValueError):
            flash("Choose a top-up amount between $1 and $500.", "error")
            return redirect(url_for("customer.topup"))
        code = "WAL-" + secrets.token_hex(5).upper()
        with db() as con:
            con.execute(
                "INSERT INTO wallet_topups(topup_code,customer_id,amount_usd,created_at) VALUES(?,?,?,?)",
                (code, customer_id, str(amount), stamp())
            )
        try:
            result = paylink("/api/v2/payment/generate-qr", {
                "amount": float(amount),
                "currency": "USD",
                "billNumber": code,
                "description": "SARAH SERVICE wallet top-up"
            })
            tran_id = str(result.get("tranId") or result.get("transactionId") or "")
            qr_string = str(result.get("qrString") or "")
            if result.get("success") is False or not tran_id or not qr_string:
                raise RuntimeError("Payment provider did not return a valid QR and transaction ID.")
            with db() as con:
                con.execute(
                    "UPDATE wallet_topups SET tran_id=?,qr_string=? WHERE topup_code=? AND payment_status='PENDING'",
                    (tran_id, qr_string, code)
                )
        except Exception:
            current_app.logger.exception("Wallet top-up QR creation failed for %s", code)
            with db() as con:
                con.execute("UPDATE wallet_topups SET payment_status='PAYMENT_ERROR' WHERE topup_code=?", (code,))
            flash("Could not create the payment QR. Please try again or contact support.", "error")
            return redirect(url_for("customer.topup"))
        return redirect(url_for("customer.topup_payment", code=code))

    @bp.get("/wallet")
    def topup():
        customer_id = session.get("customer_id")
        if not customer_id:
            return redirect(url_for("customer.account"))
        with db() as con:
            customer = con.execute("SELECT * FROM customers WHERE id=?", (customer_id,)).fetchone()
            transactions = con.execute(
                "SELECT * FROM wallet_transactions WHERE customer_id=? ORDER BY id DESC LIMIT 50",
                (customer_id,)
            ).fetchall()
            spends = con.execute(
                "SELECT * FROM wallet_spends WHERE customer_id=? ORDER BY id DESC LIMIT 50",
                (customer_id,)
            ).fetchall()
        return render_template("wallet_topup.html", customer=customer, transactions=transactions, spends=spends)

    @bp.get("/wallet/payment/<code>")
    def topup_payment(code):
        customer_id = session.get("customer_id")
        with db() as con:
            topup = con.execute(
                "SELECT * FROM wallet_topups WHERE topup_code=? AND customer_id=?",
                (code.upper(), customer_id or -1)
            ).fetchone()
        if not topup:
            abort(404)
        return render_template("wallet_payment.html", topup=topup)

    def settle_topup(code, payment):
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            topup = con.execute("SELECT * FROM wallet_topups WHERE topup_code=?", (code,)).fetchone()
            if not topup:
                con.rollback()
                return False, False
            if topup["payment_status"] == "PAID":
                con.commit()
                return True, False
            tran_id = str(payment.get("tranId") or payment.get("transactionId") or "")
            if not tran_id or tran_id != str(topup["tran_id"]):
                con.rollback()
                return False, False
            try:
                amount = Decimal(str(payment.get("amount"))).quantize(Decimal("0.01"))
                expected = Decimal(str(topup["amount_usd"])).quantize(Decimal("0.01"))
            except (InvalidOperation, TypeError, ValueError):
                con.rollback()
                return False, False
            currency = str(payment.get("currency") or "").upper()
            if amount != expected or currency != "USD":
                con.rollback()
                return False, False
            paid_at = stamp()
            updated = con.execute(
                "UPDATE wallet_topups SET payment_status='PAID',paid_at=? WHERE topup_code=? AND payment_status='PENDING'",
                (paid_at, code)
            ).rowcount
            if updated:
                customer = con.execute(
                    "SELECT balance_usd FROM customers WHERE id=?", (topup["customer_id"],)
                ).fetchone()
                current_balance = Decimal(str(customer["balance_usd"] if customer else "0.00"))
                new_balance = (current_balance + expected).quantize(Decimal("0.01"))
                con.execute(
                    "UPDATE customers SET balance_usd=?,updated_at=? WHERE id=?",
                    (str(new_balance), paid_at, topup["customer_id"])
                )
                con.execute(
                    "INSERT OR IGNORE INTO wallet_transactions(customer_id,topup_code,amount_usd,created_at) VALUES(?,?,?,?)",
                    (topup["customer_id"], code, str(expected), paid_at)
                )
            con.commit()
            return True, bool(updated)

    def notify_wallet_topup_paid(code):
        if not telegram_notify:
            return
        try:
            with db() as con:
                row = con.execute(
                    """SELECT w.topup_code,w.amount_usd,w.paid_at,c.first_name,c.username,c.telegram_id
                       FROM wallet_topups w JOIN customers c ON c.id=w.customer_id
                       WHERE w.topup_code=? AND w.payment_status='PAID'""",
                    (code,)
                ).fetchone()
            if not row:
                return
            message = (
                "✅ <b>SARAH SERVICE — WALLET TOP-UP RECEIVED</b>\n"
                "<b>Top-up:</b> <code>" + html.escape(str(row["topup_code"])) + "</code>\n"
                "<b>Customer:</b> " + html.escape(str(row["first_name"] or row["username"] or "Customer")) + "\n"
                "<b>Telegram ID:</b> " + html.escape(str(row["telegram_id"] or "N/A")) + "\n"
                "<b>Amount:</b> $" + html.escape(str(row["amount_usd"])) + " USD\n"
                "<b>Paid time:</b> " + html.escape(str(row["paid_at"] or "")) + "\n"
                "<b>Status:</b> PAID ✓"
            )
            telegram_notify(message)
        except Exception:
            current_app.logger.exception("Wallet top-up Telegram notification failed for %s", code)

    @bp.get("/api/wallet/payment-status/<code>")
    def topup_status(code):
        customer_id = session.get("customer_id")
        with db() as con:
            topup = con.execute(
                "SELECT * FROM wallet_topups WHERE topup_code=? AND customer_id=?",
                (code.upper(), customer_id or -1)
            ).fetchone()
        if not topup:
            abort(404)
        if topup["payment_status"] == "PAID":
            return jsonify(ok=True, paid=True)
        if not topup["tran_id"]:
            return jsonify(ok=True, paid=False)
        try:
            result = paylink("/api/v2/payment/check", {"tranId": topup["tran_id"]}, "GET")
            status = str(result.get("status") or result.get("orderStatus") or result.get("paymentStatus") or "").upper()
            if status in ("PAID", "SUCCESS", "COMPLETED", "SETTLED", "APPROVED"):
                result.setdefault("tranId", topup["tran_id"])
                settled, newly_paid = settle_topup(code.upper(), result)
                if settled:
                    if newly_paid:
                        notify_wallet_topup_paid(code.upper())
                    return jsonify(ok=True, paid=True)
        except Exception:
            current_app.logger.warning("Wallet top-up payment check failed for %s", code)
        return jsonify(ok=True, paid=False)

    @bp.post("/paylink/wallet/webhook")
    def wallet_webhook():
        raw = request.get_data(cache=False, as_text=False)
        if len(raw) > 32768:
            return jsonify(ok=False), 413
        if not paylink_secret:
            return jsonify(ok=False, error="not_configured"), 503
        signature = (request.headers.get("X-Signature") or request.headers.get("X-Paylink-Signature") or request.headers.get("X-Webhook-Signature") or "").strip().removeprefix("sha256=")
        expected = hmac.new(paylink_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(signature, expected):
            return jsonify(ok=False), 401
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return jsonify(ok=False), 400
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        payment = data.get("payment") if isinstance(data.get("payment"), dict) else data
        code = str(event.get("orderId") or event.get("order_id") or data.get("orderId") or data.get("order_id") or payment.get("orderId") or payment.get("order_id") or "")
        status = str(event.get("status") or event.get("event") or payment.get("status") or payment.get("orderStatus") or "").upper()
        if not code or not any(word in status for word in ("PAID", "SUCCESS", "COMPLETED", "SETTLED")):
            return jsonify(ok=True, ignored=True)
        settled, newly_paid = settle_topup(code.upper(), payment)
        if not settled:
            return jsonify(ok=False, error="payment_not_verified"), 409
        if newly_paid:
            notify_wallet_topup_paid(code.upper())
        return jsonify(ok=True, paid=True)

    @bp.get("/api/wallet/qr/<code>.png")
    def topup_qr(code):
        from flask import send_file
        customer_id = session.get("customer_id")
        with db() as con:
            topup = con.execute(
                "SELECT qr_string FROM wallet_topups WHERE topup_code=? AND customer_id=?",
                (code.upper(), customer_id or -1)
            ).fetchone()
        if not topup or not topup["qr_string"]:
            abort(404)
        import qrcode
        image = qrcode.make(topup["qr_string"])
        output = BytesIO()
        image.save(output, format="PNG")
        output.seek(0)
        return send_file(output, mimetype="image/png", max_age=0)

    @bp.post("/wallet/pay-order/<code>")
    def wallet_pay_order(code):
        csrf_check()
        customer_id = session.get("customer_id")
        if not customer_id:
            flash("Please sign in before using your wallet.", "error")
            return redirect(url_for("customer.account"))

        order_code = str(code or "").upper()
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            order = con.execute(
                "SELECT * FROM orders WHERE order_code=? AND customer_id=?",
                (order_code, customer_id)
            ).fetchone()
            if not order:
                con.rollback()
                abort(404)
            if order["payment_status"] == "PAID":
                con.commit()
                flash("This order has already been paid.", "info")
                return redirect(url_for("order_detail", code=order_code))
            if order["payment_status"] != "PENDING":
                con.rollback()
                flash("This order cannot be paid from the wallet in its current status.", "error")
                return redirect(url_for("order_detail", code=order_code))

            amount = Decimal(str(order["price"])).quantize(Decimal("0.01"))
            customer = con.execute(
                "SELECT balance_usd FROM customers WHERE id=?", (customer_id,)
            ).fetchone()
            balance = Decimal(str(customer["balance_usd"] if customer else "0.00")).quantize(Decimal("0.01"))
            if balance < amount:
                con.rollback()
                flash("Your wallet balance is insufficient. Please top up first.", "error")
                return redirect(url_for("customer.topup"))

            paid_at = stamp()
            new_balance = (balance - amount).quantize(Decimal("0.01"))
            con.execute(
                "UPDATE customers SET balance_usd=?,updated_at=? WHERE id=?",
                (str(new_balance), paid_at, customer_id)
            )
            con.execute(
                """INSERT INTO wallet_spends(order_code,customer_id,amount_usd,created_at)
                   VALUES(?,?,?,?)""",
                (order_code, customer_id, str(amount), paid_at)
            )
            changed = con.execute(
                """UPDATE orders SET payment_status='PAID',payment_method='Wallet',
                   payment_verified_at=?,order_status='PROCESSING',updated_at=?
                   WHERE order_code=? AND customer_id=? AND payment_status='PENDING'""",
                (paid_at, paid_at, order_code, customer_id)
            ).rowcount
            if changed != 1:
                con.rollback()
                flash("Payment could not be completed. Please refresh and try again.", "error")
                return redirect(url_for("order_detail", code=order_code))
            con.commit()

        if notify_paid_order:
            try:
                notify_paid_order(order_code)
            except Exception:
                current_app.logger.exception("Wallet-paid order Telegram notification failed for %s", order_code)

        flash("Wallet payment successful. Your order is now processing.", "success")
        return redirect(url_for("order_detail", code=order_code))

    app.register_blueprint(bp)
