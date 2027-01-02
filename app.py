
import os, sqlite3, secrets, string, json, urllib.request, urllib.parse, urllib.error, hmac, hashlib, html, re, threading
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort, send_from_directory, jsonify
from dotenv import load_dotenv
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DB_PATH = BASE_DIR / "sarah_store.db"
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
GAME_IMAGE_DIR = BASE_DIR / "static" / "game-uploads"
GAME_IMAGE_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "CHANGE_THIS_SECRET_KEY_BEFORE_DEPLOYING")

# Keep customer browser sessions for up to one year.
app.permanent_session_lifetime = timedelta(days=365)

app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = str(UPLOAD_DIR)

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
CONTACT_HANDLE = os.getenv("CONTACT_HANDLE", "sarah168hd")
STORE_NAME = "SARAH SERVICE"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
DALO_BASE_URL = os.getenv("DALO_BASE_URL", "https://dalodesk.com").rstrip("/")
DALO_API_KEY = os.getenv("DALO_API_KEY", "").strip()
DALO_WEBHOOK_SECRET = os.getenv("DALO_WEBHOOK_SECRET", "").strip()
DALO_CONFIGURED = bool(DALO_API_KEY and DALO_WEBHOOK_SECRET)
KHQRPAY_BASE_URL = "https://khqrpay.dev"
KHQRPAY_SECRET_KEY = os.getenv("KHQRPAY_SECRET_KEY", "").strip()
KHQRPAY_WEBHOOK_SECRET = os.getenv("KHQRPAY_WEBHOOK_SECRET", "").strip()
KHQRPAY_ENVIRONMENT = os.getenv("KHQRPAY_ENVIRONMENT", "production").strip().lower()
KHQRPAY_CONFIGURED = bool(KHQRPAY_SECRET_KEY and KHQRPAY_WEBHOOK_SECRET)
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "pdf"}
NOW = lambda: datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def column_exists(con, table, column):
    return any(r["name"] == column for r in con.execute(f"PRAGMA table_info({table})"))


def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, order_code TEXT UNIQUE NOT NULL,
            game TEXT NOT NULL, product TEXT NOT NULL, amount TEXT NOT NULL, price REAL NOT NULL,
            customer_name TEXT NOT NULL, contact TEXT NOT NULL, game_username TEXT NOT NULL,
            payment_method TEXT NOT NULL, payment_status TEXT NOT NULL DEFAULT 'PENDING',
            order_status TEXT NOT NULL DEFAULT 'WAITING_PAYMENT', payment_reference TEXT DEFAULT '',
            payment_proof TEXT DEFAULT '', delivery_url TEXT DEFAULT '', admin_note TEXT DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")

        con.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('aba_instructions','សូមទាក់ទង Admin ដើម្បីទទួលបានព័ត៌មានបង់ប្រាក់។')")
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('store_closed','0')")
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('store_closed_reason','Add stock')")

        con.execute("""CREATE TABLE IF NOT EXISTS games (
            id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
            description TEXT DEFAULT '', image TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL)""")

        con.execute("""CREATE TABLE IF NOT EXISTS packages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, game_id INTEGER NOT NULL, name TEXT NOT NULL,
            amount INTEGER NOT NULL, price REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER DEFAULT 0, FOREIGN KEY(game_id) REFERENCES games(id))""")

        con.execute("""CREATE TABLE IF NOT EXISTS game_stock (
            game_id INTEGER PRIMARY KEY, quantity INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL, FOREIGN KEY(game_id) REFERENCES games(id))""")

        con.execute("""CREATE TABLE IF NOT EXISTS stock_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, game_id INTEGER NOT NULL, change_amount INTEGER NOT NULL,
            balance_after INTEGER NOT NULL, note TEXT DEFAULT '', created_at TEXT NOT NULL)""")

        if not column_exists(con, "orders", "stock_deducted"):
            con.execute("ALTER TABLE orders ADD COLUMN stock_deducted INTEGER NOT NULL DEFAULT 0")
        if not column_exists(con, "orders", "coupon_code"):
            con.execute("ALTER TABLE orders ADD COLUMN coupon_code TEXT DEFAULT ''")
        if not column_exists(con, "orders", "discount_amount"):
            con.execute("ALTER TABLE orders ADD COLUMN discount_amount REAL NOT NULL DEFAULT 0")
        con.execute("""CREATE TABLE IF NOT EXISTS promotions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL,
            discount_type TEXT NOT NULL, discount_value REAL NOT NULL,
            applies_to TEXT NOT NULL DEFAULT 'all', expires_on TEXT DEFAULT '',
            usage_limit INTEGER NOT NULL DEFAULT 0, used_count INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS coupon_redemptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, promotion_id INTEGER NOT NULL,
            order_code TEXT UNIQUE NOT NULL, customer_id INTEGER,
            discount_amount REAL NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY(promotion_id) REFERENCES promotions(id)
        )""")

        for column, definition in [
            ("roblox_user_id", "TEXT DEFAULT ''"),
            ("roblox_avatar", "TEXT DEFAULT ''"),
            ("customer_token", "TEXT DEFAULT ''"),
            ("customer_id", "INTEGER"),
            ("telegram_payment_notified", "INTEGER NOT NULL DEFAULT 0"),
            ("payment_verified_at", "TEXT DEFAULT ''"),
            ("paylink_tran_id", "TEXT DEFAULT ''"),
            ("paylink_qr_string", "TEXT DEFAULT ''"),
            ("paylink_deep_link", "TEXT DEFAULT ''"),
            ("paylink_currency", "TEXT DEFAULT ''"),
            ("paylink_amount", "TEXT DEFAULT ''"),
            ("paylink_status", "TEXT DEFAULT ''"),
            ("khqrpay_attempt", "INTEGER NOT NULL DEFAULT 0"),
            ("khqrpay_idempotency_key", "TEXT DEFAULT ''"),
            ("khqrpay_payment_id", "TEXT DEFAULT ''"),
            ("khqrpay_status", "TEXT DEFAULT ''"),
            ("khqrpay_qr_string", "TEXT DEFAULT ''"),
            ("khqrpay_checkout_url", "TEXT DEFAULT ''"),
            ("khqrpay_expires_at", "TEXT DEFAULT ''"),
            ("khqrpay_amount", "TEXT DEFAULT ''"),
            ("khqrpay_currency", "TEXT DEFAULT ''"),
            ("khqrpay_settlement_amount", "TEXT DEFAULT ''"),
            ("khqrpay_settlement_currency", "TEXT DEFAULT ''"),
            ("khqrpay_requested_amount", "TEXT DEFAULT ''"),
            ("khqrpay_requested_currency", "TEXT DEFAULT ''"),
            ("khqrpay_conversion_rate", "TEXT DEFAULT ''"),
            ("khqrpay_paid_event_id", "TEXT DEFAULT ''")
        ]:
            if not column_exists(con, "orders", column):
                con.execute(f"ALTER TABLE orders ADD COLUMN {column} {definition}")

        con.execute("""CREATE TABLE IF NOT EXISTS khqrpay_events (
            event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, payment_id TEXT DEFAULT '',
            payload TEXT NOT NULL, received_at TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0
        )""")

        for column, definition in [
            ("dalo_payment_id", "TEXT DEFAULT ''"), ("dalo_status", "TEXT DEFAULT ''"),
            ("dalo_checkout_url", "TEXT DEFAULT ''"), ("dalo_qr_string", "TEXT DEFAULT ''"),
            ("dalo_qr_image_url", "TEXT DEFAULT ''"), ("dalo_expires_at", "TEXT DEFAULT ''"),
            ("dalo_attempt", "INTEGER NOT NULL DEFAULT 0")
        ]:
            if not column_exists(con, "orders", column):
                con.execute(f"ALTER TABLE orders ADD COLUMN {column} {definition}")
        con.execute("""CREATE TABLE IF NOT EXISTS dalo_events (
            delivery_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, event_type TEXT NOT NULL,
            payment_id TEXT DEFAULT '', payload TEXT NOT NULL, received_at TEXT NOT NULL,
            processed INTEGER NOT NULL DEFAULT 0)""")

        # Seed games only once; existing catalog records are never overwritten.
        con.execute(
            "INSERT OR IGNORE INTO games(slug,name,description,image,active,created_at) VALUES(?,?,?,?,1,?)",
            ("roblox", "Roblox", "Robux Top-Up", "roblox-logo.png", NOW())
        )
        con.execute(
            "INSERT OR IGNORE INTO games(slug,name,description,image,active,created_at) VALUES(?,?,?,?,1,?)",
            ("efootball", "eFootball 2026", "eFootball Coins", "efootball-logo.png", NOW())
        )

        roblox_id = con.execute("SELECT id FROM games WHERE slug='roblox'").fetchone()["id"]

        if con.execute("SELECT COUNT(*) FROM packages WHERE game_id=?", (roblox_id,)).fetchone()[0] == 0:
            defaults = [
                (50, .50), (55, .55), (60, .60), (65, .65), (70, .70),
                (75, .75), (80, .80), (85, .85), (90, .90), (95, .95),
                (100, 1.00), (150, 1.13), (200, 1.50), (250, 1.88),
                (300, 2.25), (350, 2.63), (400, 3.00), (450, 3.38),
                (500, 3.75), (550, 4.13), (600, 4.50), (650, 4.88),
                (700, 5.25), (750, 5.63), (800, 6.00), (850, 6.38),
                (900, 6.75), (950, 7.13), (1000, 7.75)
            ]
            con.executemany(
                "INSERT INTO packages(game_id,name,amount,price,active,sort_order) VALUES(?,?,?,?,1,?)",
                [(roblox_id, f"{a} Robux", a, p, i) for i, (a, p) in enumerate(defaults)]
            )

        # One-time catalog migration: update existing installations as well as fresh installs.
        # Keep old orders intact by disabling the removed 25 Robux package instead of deleting its row.
        package_migration_key = "roblox_packages_update_20261218"
        migrated = con.execute(
            "SELECT value FROM settings WHERE key=?", (package_migration_key,)
        ).fetchone()
        if not migrated:
            con.execute(
                "UPDATE packages SET active=0 WHERE game_id=? AND amount=25",
                (roblox_id,)
            )
            updated_packages = [
                (55, .55), (60, .60), (70, .70), (75, .75),
                (85, .85), (90, .90), (95, .95), (150, 1.13),
                (250, 1.88), (350, 2.63), (450, 3.38), (550, 4.13),
                (650, 4.88), (750, 5.63), (850, 6.38), (950, 7.13)
            ]
            for amount, price in updated_packages:
                existing = con.execute(
                    "SELECT id FROM packages WHERE game_id=? AND amount=? ORDER BY id LIMIT 1",
                    (roblox_id, amount)
                ).fetchone()
                if existing:
                    con.execute(
                        """UPDATE packages SET name=?,price=?,active=1,sort_order=?
                           WHERE id=?""",
                        (f"{amount} Robux", price, amount, existing["id"])
                    )
                    # Prevent duplicate active package amounts if old records were duplicated.
                    con.execute(
                        """UPDATE packages SET active=0 WHERE game_id=? AND amount=?
                           AND id!=?""",
                        (roblox_id, amount, existing["id"])
                    )
                else:
                    con.execute(
                        """INSERT INTO packages(game_id,name,amount,price,active,sort_order)
                           VALUES(?,?,?,?,1,?)""",
                        (roblox_id, f"{amount} Robux", amount, price, amount)
                    )
            con.execute(
                "INSERT INTO settings(key,value) VALUES(?,?)",
                (package_migration_key, NOW())
            )

        # One-time Roblox price update: 1,000 Robux = $7.50.
        # Apply the same proportional rate to every currently active package.
        robux_price_migration_key = "roblox_price_rate_1000_750_20261223"
        price_migrated = con.execute(
            "SELECT value FROM settings WHERE key=?", (robux_price_migration_key,)
        ).fetchone()
        if not price_migrated:
            active_robux_packages = con.execute(
                "SELECT id,amount FROM packages WHERE game_id=? AND active=1",
                (roblox_id,)
            ).fetchall()
            for package in active_robux_packages:
                amount = int(package["amount"])
                price_cents = (amount * 3 + 2) // 4
                con.execute(
                    "UPDATE packages SET price=? WHERE id=?",
                    (price_cents / 100, package["id"])
                )
            con.execute(
                "INSERT INTO settings(key,value) VALUES(?,?)",
                (robux_price_migration_key, NOW())
            )

        for g in con.execute("SELECT id FROM games").fetchall():
            initial = 500 if con.execute(
                "SELECT slug FROM games WHERE id=?", (g["id"],)
            ).fetchone()["slug"] == "roblox" else 0

            con.execute(
                "INSERT OR IGNORE INTO game_stock(game_id,quantity,updated_at) VALUES(?,?,?)",
                (g["id"], initial, NOW())
            )


def save_game_image(file):
    if not file or not file.filename:
        return ""

    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""

    if ext not in {"png", "jpg", "jpeg", "webp"}:
        raise ValueError("រូប Logo ត្រូវជា PNG, JPG ឬ WEBP។")

    filename = secure_filename(f"game_{secrets.token_hex(8)}.{ext}")
    file.save(GAME_IMAGE_DIR / filename)
    return "game-uploads/" + filename


def make_code():
    return "SS-" + "".join(
        secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8)
    )


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


@app.context_processor
def inject_globals():
    return {
        "store_name": STORE_NAME,
        "contact_handle": CONTACT_HANDLE,
        "csrf_token": csrf_token,
        "admin_logged_in": session.get("admin_logged_in", False)
    }


@app.before_request
def ensure_db():
    # Keep authenticated customer sessions persistent across browser restarts.
    # Anonymous visitors and signed-out sessions remain browser-session cookies.
    session.permanent = bool(session.get("customer_id"))
    init_db()


def get_store_status():
    with db() as con:
        rows = {
            row["key"]: row["value"]
            for row in con.execute(
                "SELECT key,value FROM settings WHERE key IN ('store_closed','store_closed_reason')"
            ).fetchall()
        }
    return {
        "closed": rows.get("store_closed", "0") == "1",
        "reason": rows.get("store_closed_reason", "Add stock")
    }


@app.before_request
def enforce_store_open():
    # Keep the public maintenance page visible while allowing admins, assets,
    # and payment/webhook callbacks to continue working.
    path = request.path
    allowed_prefixes = (
        "/admin", "/static/", "/uploads/", "/webhook", "/webhooks/",
        "/khqrpay/webhook", "/paylink/callback", "/payway/callback",
        "/telegram/", "/service-worker.js", "/manifest.json", "/favicon.ico", "/health"
    )
    if path.startswith(allowed_prefixes):
        return None
    if session.get("admin_logged_in"):
        return None
    status = get_store_status()
    if status["closed"]:
        response = app.make_response(render_template(
            "store_closed.html", store_closed_reason=status["reason"]
        ))
        response.status_code = 503
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response
    return None


def require_admin(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    return wrapper


def verify_csrf():
    if request.form.get("csrf_token") != session.get("csrf"):
        abort(400, "សំណើមិនត្រឹមត្រូវ។ សូម Refresh ហើយសាកល្បងម្ដងទៀត។")


def telegram_api(method, fields=None, photo_url=None):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False

    try:
        payload = dict(fields or {})
        payload["chat_id"] = TELEGRAM_CHAT_ID

        if photo_url:
            payload["photo"] = photo_url

        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}",
            data=urllib.parse.urlencode(payload).encode()
        )

        with urllib.request.urlopen(req, timeout=12) as response:
            return json.loads(response.read().decode()).get("ok", False)

    except Exception as exc:
        app.logger.warning("Telegram %s failed: %s", method, exc)
        return False


def notify_telegram(message):
    return telegram_api("sendMessage", {"text": message, "parse_mode": "HTML"})


def notify_order(order):
    caption = (
        "🛒 <b>NEW SARAH STORE ORDER</b>\n"
        f"<b>Order:</b> <code>{html.escape(str(order['order_code']))}</code>\n"
        f"<b>Customer:</b> {html.escape(str(order['customer_name']))}\n"
        f"<b>Contact:</b> {html.escape(str(order['contact']))}\n"
        f"<b>Game:</b> {html.escape(str(order['game']))}\n"
        f"<b>Package:</b> {html.escape(str(order['product']))}\n"
        f"<b>Username:</b> {html.escape(str(order['game_username']))}\n"
        f"<b>Roblox User ID:</b> {order['roblox_user_id'] or 'N/A'}\n"
        f"<b>Amount:</b> {order['amount']}\n"
        f"<b>Price:</b> ${order['price']:.2f}\n"
        f"<b>Payment:</b> {order['payment_method']}\n"
        f"<b>Payment Status:</b> {order['payment_status']}\n"
        f"<b>Order Status:</b> {order['order_status']}"
    )

    avatar = order["roblox_avatar"] if "roblox_avatar" in order.keys() else ""

    if avatar and telegram_api("sendPhoto", {"caption": caption, "parse_mode": "HTML"}, avatar):
        return True

    return notify_telegram(caption)


class KHQRPayAPIError(RuntimeError):
    def __init__(self, code, http_status, retry_after=None, read_budget_remaining=None):
        self.code = code
        self.http_status = http_status
        self.retry_after = retry_after
        self.read_budget_remaining = read_budget_remaining
        suffix = f"; wait {retry_after} seconds before retrying" if retry_after else ""
        super().__init__(f"KHQRPay error: {code}{suffix}")


def khqrpay_request(method, path, payload=None, idempotency_key=None):
    """Call KHQRPay over HTTPS. API secrets remain server-side."""
    if not KHQRPAY_SECRET_KEY:
        raise RuntimeError("KHQRPay API key is not configured.")

    headers = {
        "Authorization": f"Bearer {KHQRPAY_SECRET_KEY}",
        "Accept": "application/json",
    }

    data = None

    if payload is not None:
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"

    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    req = urllib.request.Request(
        KHQRPAY_BASE_URL + path,
        data=data,
        headers=headers,
        method=method
    )

    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            return json.loads(response.read().decode("utf-8"))

    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")

        try:
            error_data = json.loads(body)
        except (ValueError, TypeError):
            error_data = {"error": "http_error"}

        code = str(error_data.get("error", "http_error"))
        app.logger.warning("KHQRPay request failed: HTTP %s, code=%s", exc.code, code)

        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        read_budget_remaining = exc.headers.get("X-ReadBudget-Remaining") if exc.headers else None

        raise KHQRPayAPIError(
            code, exc.code, retry_after, read_budget_remaining
        ) from exc

    except urllib.error.URLError as exc:
        app.logger.error(
            "KHQRPay connection failed: %s",
            getattr(exc, "reason", "unknown")
        )
        raise RuntimeError("Could not connect to KHQRPay.") from exc


def create_khqrpay_payment(order):
    """Create/replay one USD-priced order payment using its persisted attempt key."""
    if not KHQRPAY_CONFIGURED:
        raise RuntimeError("KHQRPay API key or webhook signing secret is not configured.")

    order_id = order["id"]

    with db() as con:
        current = con.execute(
            "SELECT * FROM orders WHERE id=?", (order_id,)
        ).fetchone()

        if not current:
            raise RuntimeError("Order not found.")

        current = dict(current)

    if current["payment_status"] == "PAID":
        return current

    old_payment_id = str(current.get("khqrpay_payment_id") or "")
    old_idem = str(current.get("khqrpay_idempotency_key") or "").strip()
    expiry = parse_iso_datetime(current.get("khqrpay_expires_at"))
    now_utc = datetime.now(timezone.utc)

    if old_payment_id:
        if not expiry:
            raise RuntimeError(
                "The previous payment has no readable expires_at; contact the store admin before retrying."
            )

        if expiry > now_utc:
            return current

        # Late approvals may arrive for up to 60 minutes after expires_at.
        # Do not create another charge until the 70-minute safety window ends.
        if now_utc < expiry + timedelta(minutes=70):
            return current

        latest = khqrpay_request(
            "GET",
            "/v1/payments/" + urllib.parse.quote(old_payment_id, safe="")
        )

        if latest.get("status") != "expired" or latest.get("monitoring_gap") is True:
            raise RuntimeError(
                "Previous payment is not safely confirmed expired. Check your ABA Merchant App before another payment attempt."
            )

    # Allocate an attempt atomically, but never hold a SQLite transaction open
    # while calling KHQRPay. Concurrent checkout requests share the same key.
    with db() as con:
        latest_order = con.execute(
            "SELECT * FROM orders WHERE id=?", (order_id,)
        ).fetchone()

        if not latest_order:
            raise RuntimeError("Order not found.")

        latest_order = dict(latest_order)

        if latest_order["payment_status"] == "PAID":
            return latest_order

        current_payment_id = str(latest_order.get("khqrpay_payment_id") or "")

        if current_payment_id and current_payment_id != old_payment_id:
            return latest_order

        attempt = int(latest_order.get("khqrpay_attempt") or 0)
        idem = str(latest_order.get("khqrpay_idempotency_key") or "").strip()
        allocate_new = bool(current_payment_id) or not idem

        if allocate_new:
            attempt += 1
            idem = f"{latest_order['order_code']}-attempt-{attempt}"

            changed = con.execute(
                """UPDATE orders SET khqrpay_attempt=?, khqrpay_idempotency_key=?,
                   khqrpay_payment_id='', khqrpay_status='', khqrpay_qr_string='',
                   khqrpay_checkout_url='', khqrpay_expires_at='', updated_at=?
                   WHERE id=? AND payment_status!='PAID' AND khqrpay_payment_id=?
                   AND khqrpay_idempotency_key=?""",
                (
                    attempt, idem, NOW(), order_id, current_payment_id,
                    str(latest_order.get("khqrpay_idempotency_key") or "").strip()
                )
            ).rowcount

            if changed != 1:
                fresh = con.execute(
                    "SELECT * FROM orders WHERE id=?", (order_id,)
                ).fetchone()
                return dict(fresh)

        amount = f"{float(latest_order['price']):.2f}"
        order_code = str(latest_order["order_code"])

    try:
        result = khqrpay_request(
            "POST",
            "/v1/payments",
            {
                "amount": amount,
                "currency": "USD",
                "reference_id": order_code,
                "metadata": {"order_code": order_code, "store": "SARAH STORE"},
            },
            idempotency_key=idem
        )

    except KHQRPayAPIError as exc:
        rotate_key = (
            (exc.code == "rate_limited" and exc.read_budget_remaining == "0")
            or exc.code in {
                "idempotency_conflict",
                "payment_link_disabled",
                "payment_link_not_found"
            }
        )

        if rotate_key:
            with db() as con:
                con.execute(
                    "UPDATE orders SET khqrpay_idempotency_key='' WHERE id=? AND khqrpay_idempotency_key=?",
                    (order_id, idem)
                )

        raise

    payment = result

    if not isinstance(payment, dict) or not payment.get("id"):
        raise RuntimeError("KHQRPay returned an incomplete payment response.")

    with db() as con:
        con.execute(
            """UPDATE orders SET khqrpay_payment_id=?, khqrpay_status=?,
               khqrpay_qr_string=?, khqrpay_checkout_url=?, khqrpay_expires_at=?,
               khqrpay_amount=?, khqrpay_currency=?, khqrpay_settlement_amount=?,
               khqrpay_settlement_currency=?, khqrpay_requested_amount=?, khqrpay_requested_currency=?,
               khqrpay_conversion_rate=?, updated_at=? WHERE id=? AND payment_status!='PAID'
               AND khqrpay_idempotency_key=?""",
            (
                str(payment.get("id") or ""),
                str(payment.get("status") or "pending"),
                str(payment.get("qr_string") or ""),
                str(payment.get("checkout_url") or ""),
                str(payment.get("expires_at") or ""),
                str(payment.get("amount") or ""),
                str(payment.get("currency") or ""),
                str(payment.get("settlement_amount") or ""),
                str(payment.get("settlement_currency") or ""),
                str(payment.get("requested_amount") or amount),
                str(payment.get("requested_currency") or "USD"),
                str(payment.get("conversion_rate") if payment.get("conversion_rate") is not None else ""),
                NOW(), order_id, idem
            )
        )

        saved = con.execute(
            "SELECT * FROM orders WHERE id=?", (order_id,)
        ).fetchone()

    return dict(saved)


class DaloAPIError(RuntimeError):
    def __init__(self, code, status, message=""):
        self.code = code
        self.status = status
        self.message = message or ""

        super().__init__(
            f"Dalo API error ({status}): {code} - {self.message}"
        )

def dalo_request(method, path, payload=None, idempotency_key=None):
    if not DALO_API_KEY:
        raise RuntimeError("DALO_API_KEY is not configured.")

    headers = {
        "Authorization": f"Bearer {DALO_API_KEY}",
        "Accept": "application/json"
    }

    data = None

    if payload is not None:
        data = json.dumps(
            payload,
            separators=(",", ":")
        ).encode("utf-8")

        headers["Content-Type"] = "application/json"

    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    req = urllib.request.Request(
        DALO_BASE_URL + path,
        data=data,
        headers=headers,
        method=method
    )

    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.loads(
                response.read().decode("utf-8")
            )

    except urllib.error.HTTPError as exc:
        body = exc.read().decode(
            "utf-8",
            errors="replace"
        )

        try:
            details = json.loads(body)

            if not isinstance(details, dict):
                details = {}

        except (ValueError, TypeError):
            details = {}

        code = str(
            details.get("error")
            or details.get("code")
            or "api_error"
        )

        message = str(
            details.get("message")
            or details.get("detail")
            or "No additional error message provided."
        )

        app.logger.error(
            "Dalo API HTTP %s: code=%s, message=%s",
            exc.code,
            code,
            message
        )

        retry_after = (
            exc.headers.get("Retry-After")
            if exc.headers else None
        )

        raise DaloAPIError(
            code,
            exc.code,
            message
        ) from exc

    except urllib.error.URLError as exc:
        app.logger.error(
            "Dalo connection failed: %s",
            getattr(exc, "reason", "unknown")
        )

        raise RuntimeError(
            "Could not connect to Dalo."
        ) from exc


def create_dalo_payment(order):
    with db() as con:
        current = con.execute("SELECT * FROM orders WHERE id=?", (order["id"],)).fetchone()
        if not current: raise RuntimeError("Order not found.")
        current = dict(current)
    if current["payment_status"] == "PAID": return current
    if current.get("dalo_checkout_url") and current.get("dalo_status") in {"pending", "scanned"}:
        return current
    attempt = int(current.get("dalo_attempt") or 0) + 1
    idem = f"{current['order_code']}-dalo-{attempt}"
    with db() as con:
        con.execute("UPDATE orders SET dalo_attempt=?,dalo_status='creating',updated_at=? WHERE id=? AND payment_status!='PAID'",
                    (attempt, NOW(), current["id"]))
    payment = dalo_request("POST", "/v1/payments", {
        "amount": f"{float(current['price']):.2f}", "currency": "USD",
        "reference_id": current["order_code"],
        "success_url": url_for("order_detail", code=current["order_code"], _external=True)
    }, idem)
    if not isinstance(payment, dict) or not payment.get("id") or not payment.get("checkout_url"):
        raise RuntimeError("Dalo returned an incomplete payment response.")
    with db() as con:
        con.execute("""UPDATE orders SET dalo_payment_id=?,dalo_status=?,dalo_checkout_url=?,
            dalo_qr_string=?,dalo_qr_image_url=?,dalo_expires_at=?,updated_at=?
            WHERE id=? AND payment_status!='PAID'""",
            (str(payment.get("id") or ""), str(payment.get("status") or "pending"),
             str(payment.get("checkout_url") or ""), str(payment.get("qr_string") or ""),
             str(payment.get("qr_image_url") or ""), str(payment.get("expires_at") or ""),
             NOW(), current["id"]))
        return dict(con.execute("SELECT * FROM orders WHERE id=?", (current["id"],)).fetchone())


def _valid_dalo_signature(raw, header, secret, now=None):
    if not secret or not header: return False
    m = re.fullmatch(r"t=(\d+),v1=([0-9a-f]{64})", header.strip())
    if not m: return False
    ts = int(m.group(1))
    current = int(now if now is not None else datetime.now(timezone.utc).timestamp())
    if abs(current-ts) > 300: return False
    digest = hmac.new(secret.encode(), str(ts).encode()+b"."+raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, m.group(2))


def _dalo_amount_matches(payment, order):
    from decimal import Decimal, InvalidOperation
    try:
        return (Decimal(str(payment.get("amount"))).quantize(Decimal("0.01")) ==
                Decimal(str(order["price"])).quantize(Decimal("0.01")) and
                str(payment.get("currency") or "").upper() == "USD")
    except (InvalidOperation, TypeError, ValueError):
        return False


@app.post("/webhooks/dalo")
def dalo_webhook():
    raw = request.get_data(cache=False, as_text=False)
    if len(raw) > 32768: return jsonify(ok=False), 413
    if not DALO_WEBHOOK_SECRET: return jsonify(ok=False, error="not_configured"), 503
    if not _valid_dalo_signature(raw, request.headers.get("X-KHQR-Signature",""), DALO_WEBHOOK_SECRET):
        return jsonify(ok=False, error="invalid_signature"), 401
    try: event = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError): return jsonify(ok=False, error="invalid_json"), 400
    if not isinstance(event,dict) or not event.get("id") or not event.get("type"):
        return jsonify(ok=False, error="invalid_event"), 400
    payment = (event.get("data") or {}).get("payment")
    if not isinstance(payment,dict): return jsonify(ok=False,error="invalid_payment"),400
    etype = str(event["type"]); delivery = request.headers.get("X-KHQR-Delivery","")
    if not delivery or request.headers.get("X-KHQR-Event","") != etype:
        return jsonify(ok=False,error="invalid_headers"),400
    pid = str(payment.get("id") or ""); notify_code = None
    with db() as con:
        try:
            con.execute("""INSERT INTO dalo_events(delivery_id,event_id,event_type,payment_id,payload,received_at,processed)
                VALUES(?,?,?,?,?,?,0)""",(delivery,str(event["id"]),etype,pid,raw.decode(),NOW()))
        except sqlite3.IntegrityError: return jsonify(ok=True,duplicate=True),200
        live = event.get("livemode") is True and payment.get("livemode") is True and request.headers.get("X-KHQR-Livemode","").lower()=="true"
        if etype != "payment.completed" or not live or payment.get("test") is True or payment.get("status")!="paid":
            con.execute("UPDATE dalo_events SET processed=1 WHERE delivery_id=?",(delivery,))
            return jsonify(ok=True,ignored=True),200
        ref = str(payment.get("reference_id") or "")
        order = con.execute("SELECT * FROM orders WHERE order_code=?",(ref,)).fetchone()
        if not order:
            con.execute("UPDATE dalo_events SET processed=1 WHERE delivery_id=?",(delivery,))
            return jsonify(ok=True,ignored=True),200
        if (pid and order["dalo_payment_id"] and pid != order["dalo_payment_id"]) or not _dalo_amount_matches(payment,order):
            con.execute("UPDATE dalo_events SET processed=1 WHERE delivery_id=?",(delivery,))
            return jsonify(ok=True,ignored=True,reason="payment_mismatch"),200
        if order["payment_status"] != "PAID":
            con.execute("""UPDATE orders SET payment_status='PAID',payment_verified_at=?,dalo_status='paid',
                dalo_payment_id=?,updated_at=? WHERE id=? AND payment_status!='PAID'""",(NOW(),pid,NOW(),order["id"]))
            notify_code = ref
        con.execute("UPDATE dalo_events SET processed=1 WHERE delivery_id=?",(delivery,))
    if notify_code:
        threading.Thread(target=_notify_verified_paid_order,args=(notify_code,),daemon=True).start()
    return jsonify(ok=True),200


def parse_iso_datetime(value):
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        return parsed.astimezone(timezone.utc)

    except (TypeError, ValueError):
        return None


def _notify_verified_paid_order(order_code):
    try:
        with db() as con:
            order = con.execute(
                "SELECT * FROM orders WHERE order_code=?", (order_code,)
            ).fetchone()

        if not order or order["payment_status"] != "PAID":
            return

        if order["telegram_chat_id"] and not order["telegram_payment_notified"]:
            sender = app.extensions.get("customer_telegram_send")
            if callable(sender):
                paid_message = (
                    "🧾 SARAH SERVICE — ORDER PAYMENT\n"
                    "Order: " + str(order["order_code"]) + "\n"
                    "Game: " + str(order["game"]) + "\n"
                    "Product: " + str(order["product"]) + "\n"
                    "Amount: " + str(order["amount"]) + "\n"
                    "Roblox Username: " + str(order["game_username"]) + "\n"
                    "Price: $" + format(float(order["price"]), ".2f") + "\n\n"
                    "សូមមេត្តារង់ចាំ"
                )
                try:
                    sender(order["telegram_chat_id"], paid_message)
                    with db() as notify_con:
                        notify_con.execute(
                            "UPDATE orders SET telegram_payment_notified=1 WHERE order_code=? AND telegram_payment_notified=0",
                            (order_code,)
                        )
                except Exception:
                    app.logger.exception("Customer Telegram payment notification failed for %s", order_code)

        trigger_supplier = app.extensions.get("buysellrobux_fulfill")
        if str(order["game"] or "").strip().lower() == "roblox" and callable(trigger_supplier):
            trigger_supplier(order_code)

        if str(order["payment_method"] or "").lower() == "wallet":
            paid_currency = "USD"
            paid_amount = f"{float(order['price']):.2f}"
        else:
            paid_currency = str(order["paylink_currency"] or "USD").upper()
            paid_amount = order["paylink_amount"] or f"{float(order['price']):.2f}"
        paid_raw = str(order["payment_verified_at"] or order["updated_at"] or "")
        try:
            if paid_raw.endswith(" UTC"):
                paid_dt = datetime.strptime(paid_raw, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
            else:
                paid_dt = datetime.fromisoformat(paid_raw.replace("Z", "+00:00"))
                if paid_dt.tzinfo is None:
                    paid_dt = paid_dt.replace(tzinfo=timezone.utc)
            paid_time = paid_dt.astimezone(timezone(timedelta(hours=7))).strftime("%H:%M:%S")
        except (TypeError, ValueError):
            paid_time = datetime.now(timezone(timedelta(hours=7))).strftime("%H:%M:%S")

        paid_caption = (
            "✅ <b>SARAH SERVICE — PAYMENT RECEIVED</b>\n"
            f"<b>Order:</b> <code>{html.escape(str(order['order_code']))}</code>\n"
            f"<b>Customer name:</b> {html.escape(str(order['customer_name']))}\n"
            f"<b>Game / Product:</b> {html.escape(str(order['game']))}\n"
            f"<b>Product chosen:</b> {html.escape(str(order['product']))}\n"
            f"<b>Amount:</b> {html.escape(str(order['amount']))}\n"
            f"<b>Price:</b> {html.escape(str(paid_amount))} {html.escape(paid_currency)}\n"
            f"<b>Paid time:</b> {paid_time} (Cambodia)\n"
            "<b>Payment status:</b> PAID ✓"
        )

        if not (
            order["roblox_avatar"]
            and telegram_api(
                "sendPhoto",
                {"caption": paid_caption, "parse_mode": "HTML"},
                order["roblox_avatar"]
            )
        ):
            notify_telegram(paid_caption)

    except Exception:
        app.logger.exception("Asynchronous KHQRPay order notification failed")


def _valid_khqr_signature(raw_body, signature_header, secret, now=None):
    """Validate t=...,v1=... using the entire whsec_ secret and raw bytes."""
    if not secret or not signature_header:
        return False

    match = re.fullmatch(
        r"t=(\d+),v1=([0-9a-fA-F]{64})",
        signature_header.strip()
    )

    if not match:
        return False

    timestamp = int(match.group(1))
    current = int((now or datetime.now(timezone.utc)).timestamp())

    if abs(current - timestamp) > 300:
        return False

    signed = str(timestamp).encode("ascii") + b"." + raw_body
    expected = hmac.new(
        secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(expected, match.group(2).lower())


def _amount_matches_order(payment, order):
    from decimal import Decimal, InvalidOperation

    try:
        requested_amount = Decimal(
            str(payment.get("requested_amount"))
        ).quantize(Decimal("0.01"))

        order_amount = Decimal(
            str(order["price"])
        ).quantize(Decimal("0.01"))

    except (InvalidOperation, TypeError, ValueError):
        return False

    requested_currency = str(
        payment.get("requested_currency") or ""
    ).upper()

    return requested_amount == order_amount and requested_currency == "USD"


@app.post("/khqrpay/webhook")
def khqrpay_webhook():
    # IMPORTANT: read raw bytes before any JSON parser touches the body.
    raw_body = request.get_data(cache=False, as_text=False)

    if len(raw_body) > 32 * 1024:
        return jsonify(ok=False, error="payload_too_large"), 413

    signature = request.headers.get("X-KHQRPay-Signature", "")

    if not re.fullmatch(r"t=(\d+),v1=([0-9a-fA-F]{64})", signature.strip()):
        return jsonify(ok=False, error="invalid_signature"), 400

    if not KHQRPAY_WEBHOOK_SECRET:
        app.logger.error("KHQRPay webhook refused: signing secret is not configured")
        return jsonify(ok=False, error="webhook_not_configured"), 503

    if not _valid_khqr_signature(raw_body, signature, KHQRPAY_WEBHOOK_SECRET):
        return jsonify(ok=False, error="invalid_signature"), 400

    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return jsonify(ok=False, error="invalid_json"), 400

    if not isinstance(event, dict) or not event.get("id") or not event.get("type"):
        return jsonify(ok=False, error="invalid_event"), 400

    if not isinstance(event.get("data"), dict) or not isinstance(event["data"].get("payment"), dict):
        return jsonify(ok=False, error="invalid_event"), 400

    header_event = request.headers.get("X-KHQRPay-Event", "")
    delivery_id = request.headers.get("X-KHQRPay-Delivery", "")

    if not header_event or not delivery_id or header_event != event.get("type"):
        return jsonify(ok=False, error="invalid_event_headers"), 400

    event_id = str(event["id"])
    event_type = str(event["type"])
    payment = ((event.get("data") or {}).get("payment") or {})
    payment_id = str(payment.get("id") or "")

    with db() as con:
        try:
            con.execute(
                """INSERT INTO khqrpay_events
                   (event_id,event_type,payment_id,payload,received_at,processed)
                   VALUES(?,?,?,?,?,0)""",
                (
                    event_id, event_type, payment_id,
                    raw_body.decode("utf-8"), NOW()
                )
            )

        except sqlite3.IntegrityError:
            return jsonify(ok=True, duplicate=True), 200

        # Test dashboard events must never fulfil. Production ignores all test-mode
        # payments. Staging may exercise simulated payments, but still ignores test=true.
        is_test_event = event.get("test") is True
        is_live = event.get("livemode") is True
        allow_test_mode = KHQRPAY_ENVIRONMENT == "staging"

        if is_test_event or (not is_live and not allow_test_mode):
            con.execute(
                "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                (event_id,)
            )
            return jsonify(ok=True, ignored_test=True), 200

        reference_id = str(payment.get("reference_id") or "")

        if not reference_id or reference_id.startswith("link:"):
            con.execute(
                "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                (event_id,)
            )
            return jsonify(ok=True, ignored=True), 200

        order = con.execute(
            "SELECT * FROM orders WHERE order_code=?", (reference_id,)
        ).fetchone()

        if not order:
            con.execute(
                "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                (event_id,)
            )
            return jsonify(ok=True, ignored=True), 200

        if event_type == "payment.completed":
            if not _amount_matches_order(payment, order):
                app.logger.error(
                    "KHQRPay payment amount/currency mismatch for order %s",
                    reference_id
                )
                con.execute(
                    "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                    (event_id,)
                )
                return jsonify(
                    ok=True,
                    ignored=True,
                    reason="amount_currency_mismatch"
                ), 200

            if order["payment_status"] != "PAID":
                con.execute(
                    """UPDATE orders SET payment_status='PAID', payment_verified_at=?,
                       khqrpay_status='paid', khqrpay_payment_id=?, khqrpay_paid_event_id=?,
                       updated_at=? WHERE id=? AND payment_status!='PAID'""",
                    (NOW(), payment_id, event_id, NOW(), order["id"])
                )

                con.execute(
                    "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                    (event_id,)
                )

                notify_code = reference_id

            else:
                con.execute(
                    "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                    (event_id,)
                )
                notify_code = None

        elif event_type in {"payment.scanned", "payment.expired", "payment.failed"}:
            # Never allow an out-of-order expiry/failure to undo a paid order.
            con.execute(
                """UPDATE orders SET khqrpay_status=?, khqrpay_payment_id=?, updated_at=?
                   WHERE id=? AND payment_status!='PAID'""",
                (
                    str(payment.get("status") or event_type.split(".", 1)[1]),
                    payment_id, NOW(), order["id"]
                )
            )

            con.execute(
                "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                (event_id,)
            )
            notify_code = None

        else:
            con.execute(
                "UPDATE khqrpay_events SET processed=1 WHERE event_id=?",
                (event_id,)
            )
            notify_code = None

    if notify_code:
        threading.Thread(
            target=_notify_verified_paid_order,
            args=(notify_code,),
            daemon=True
        ).start()

    return jsonify(ok=True), 200


def get_game(slug):
    with db() as con:
        return con.execute(
            "SELECT * FROM games WHERE slug=? AND active=1",
            (slug,)
        ).fetchone()


def get_stock_map():
    with db() as con:
        return {
            r["game_id"]: r["quantity"]
            for r in con.execute("SELECT * FROM game_stock").fetchall()
        }


@app.get("/")
def home():
    # Show the existing customer login page first to visitors who are not signed in.
    # Keep the normal store homepage for customers with an active session.
    if not session.get("customer_id"):
        return redirect(url_for("customer.account", next="/"))

    with db() as con:
        games = con.execute(
            "SELECT * FROM games WHERE active=1 ORDER BY id"
        ).fetchall()

        stocks = {
            r["game_id"]: r["quantity"]
            for r in con.execute("SELECT * FROM game_stock").fetchall()
        }

        package_counts = {
            r["game_id"]: r["n"]
            for r in con.execute(
                "SELECT game_id,COUNT(*) n FROM packages WHERE active=1 GROUP BY game_id"
            ).fetchall()
        }

    return render_template(
        "home.html",
        games=games,
        stocks=stocks,
        package_counts=package_counts
    )



@app.get("/api/recent-deliveries")
def api_recent_deliveries():
    """Public, privacy-safe feed of recently completed Roblox deliveries."""
    with db() as con:
        rows = con.execute(
            """SELECT order_code, game_username, amount, roblox_avatar, updated_at
               FROM orders
               WHERE payment_status='PAID'
                 AND order_status='DELIVERED'
                 AND game_username!=''
                 AND game='Roblox'
               ORDER BY updated_at DESC, id DESC
               LIMIT 20"""
        ).fetchall()

    deliveries = []
    for row in rows:
        username = str(row["game_username"] or "")
        if len(username) <= 2:
            masked = username[:1] + "*" * max(2, len(username) - 1)
        else:
            masked = username[:2] + "*" * min(5, len(username) - 2) + username[-1:]

        deliveries.append({
            "id": row["order_code"],
            "username": masked,
            "amount": str(row["amount"] or ""),
            "avatar": str(row["roblox_avatar"] or ""),
            "delivered_at": str(row["updated_at"] or "")
        })

    response = jsonify(ok=True, deliveries=deliveries)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@app.get("/roblox")
def roblox():
    return redirect(url_for("game_page", slug="roblox"))


@app.get("/efootball")
def efootball():
    return redirect(url_for("game_page", slug="efootball"))


@app.get("/game/<slug>")
def game_page(slug):
    game = get_game(slug)

    if not game:
        abort(404)

    with db() as con:
        packages = con.execute(
            """SELECT * FROM packages
               WHERE game_id=? AND active=1
               ORDER BY amount ASC""",
            (game["id"],)
        ).fetchall()

        stock = con.execute(
            "SELECT quantity FROM game_stock WHERE game_id=?",
            (game["id"],)
        ).fetchone()["quantity"]

    return render_template(
        "game.html",
        game=game,
        packages=packages,
        stock=stock
    )


def lookup_roblox_profile(username):
    payload = json.dumps({
        "usernames": [username],
        "excludeBannedUsers": False
    }).encode()

    req = urllib.request.Request(
        "https://users.roblox.com/v1/usernames/users",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "SARAH-STORE/1.0"
        }
    )

    with urllib.request.urlopen(req, timeout=10) as res:
        result = json.loads(res.read().decode())

    users = result.get("data", [])

    if not users:
        return None

    user = users[0]
    uid = user["id"]
    avatar = ""

    try:
        avatar_url = (
            "https://thumbnails.roblox.com/v1/users/avatar-headshot"
            "?userIds=" + str(uid) +
            "&size=150x150&format=Png&isCircular=false"
        )

        with urllib.request.urlopen(avatar_url, timeout=8) as res:
            avatar_data = json.loads(res.read().decode())

        avatar = avatar_data.get("data", [{}])[0].get("imageUrl", "")

    except Exception:
        pass

    return {
        "id": str(uid),
        "name": user.get("name", username),
        "display_name": user.get("displayName", username),
        "avatar": avatar
    }


@app.post("/api/roblox/check")
def roblox_check():
    username = request.form.get("username", "").strip()
    package_id = request.form.get("package_id", "").strip()

    if not username or len(username) > 20 or not all(
        c.isalnum() or c == "_" for c in username
    ):
        return jsonify(
            ok=False,
            error="សូមបញ្ចូល Roblox Username ឱ្យបានត្រឹមត្រូវ។"
        ), 400

    with db() as con:
        package = con.execute(
            """SELECT p.amount,p.price,g.slug FROM packages p
               JOIN games g ON g.id=p.game_id
               WHERE p.id=? AND p.active=1 AND g.active=1""",
            (package_id,)
        ).fetchone()

    if not package or package["slug"] != "roblox":
        return jsonify(ok=False, error="សូមជ្រើសរើសកញ្ចប់ Robux ជាមុនសិន។"), 400

    try:
        supplier_check = buysell_preflight(username, package["amount"], package["price"])
        profile = lookup_roblox_profile(username)
        if not profile or str(profile["id"]) != supplier_check["player"]["id"]:
            return jsonify(ok=False, error="Roblox Username មិនត្រូវគ្នានឹងគណនីដែល Supplier បានផ្ទៀងផ្ទាត់ទេ។"), 400
        profile["name"] = supplier_check["player"]["name"]
        profile["display_name"] = supplier_check["player"]["display_name"]
        telegram_token = secrets.token_urlsafe(24)
        telegram_username = os.getenv("CUSTOMER_TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        if telegram_username:
            with db() as telegram_con:
                telegram_con.execute(
                    """INSERT INTO telegram_order_links
                       (token_hash,telegram_username,game,product,amount,price,roblox_username,created_at,expires_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        hashlib.sha256(telegram_token.encode()).hexdigest(), "", "Roblox",
                        str(package["amount"]) + " Robux", str(package["amount"]),
                        str(package["price"]), profile["name"], NOW(),
                        (datetime.utcnow() + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S UTC")
                    )
                )
        else:
            telegram_token = ""
        return jsonify(
            ok=True,
            **profile,
            supplier_rate=supplier_check["rate"],
            supplier_cost=supplier_check["supplier_cost"],
            telegram_token=telegram_token,
            telegram_bot_username=telegram_username
        )
    except BuySellRobuxError as exc:
        return jsonify(ok=False, error=exc.message), 503 if exc.status in (0, 500, 502, 503) else 400
    except Exception:
        app.logger.exception("Roblox supplier username check failed")
        return jsonify(
            ok=False,
            error="មិនអាចភ្ជាប់ Roblox ឬ Supplier បានទេ។ សូមសាកល្បងម្ដងទៀត។"
        ), 502


@app.post("/checkout")
def checkout():
    verify_csrf()

    package_id = request.form.get("package_id", "")
    parental_confirmation = request.form.get("parental_confirmation", "")

    with db() as con:
        package = con.execute(
            """SELECT p.*,g.name game_name,g.slug
               FROM packages p JOIN games g ON g.id=p.game_id
               WHERE p.id=? AND p.active=1 AND g.active=1""",
            (package_id,)
        ).fetchone()

        if not package:
            abort(400)

    if package["slug"] == "roblox" and parental_confirmation != "no":
        flash("សូមបញ្ជាក់ថាគណនី Roblox មិនមាន Parental Restrictions មុនបន្ត។", "error")
        return redirect(url_for("game_page", slug="roblox"))

    telegram_token = request.form.get("telegram_token", "").strip()

    return render_template(
        "checkout.html",
        package=package,
        prefill_parental_confirmation=parental_confirmation,
        prefill_customer=request.form.get("customer_name", "").strip(),
        prefill_username=request.form.get("checked_username", "").strip() or request.form.get("game_username", "").strip(),
        prefill_contact=request.form.get("contact", "").strip(),
        telegram_token=telegram_token
    )


@app.post("/orders/create")
def create_order():
    verify_csrf()

    # Keep the order-history token only for this browser session.
    # It is not retained as a persistent login after the browser is closed.

    if "customer_token" not in session:
        session["customer_token"] = secrets.token_urlsafe(32)

    customer_token = session["customer_token"]
    customer_id = session.get("customer_id")

    package_id = request.form.get("package_id", "")
    customer = request.form.get("customer_name", "").strip()[:80]
    contact = request.form.get("contact", "").strip()[:100]
    username = (request.form.get("checked_username", "").strip() or request.form.get("game_username", "").strip())[:60]
    parental_confirmation = request.form.get("parental_confirmation", "")
    telegram_token = request.form.get("telegram_token", "").strip()
    telegram_chat_id = ""
    if telegram_token:
        token_hash = hashlib.sha256(telegram_token.encode()).hexdigest()
        with db() as telegram_con:
            telegram_link = telegram_con.execute(
                "SELECT chat_id,expires_at FROM telegram_order_links WHERE token_hash=?",
                (token_hash,)
            ).fetchone()
        if telegram_link and telegram_link["expires_at"] >= NOW():
            telegram_chat_id = str(telegram_link["chat_id"] or "")

    selected_payment = request.form.get("payment_method", "ABA").strip().upper()
    if selected_payment not in {"ABA", "WALLET"}:
        abort(400)
    if selected_payment == "WALLET" and not customer_id:
        flash("Please sign in to your customer account before choosing Wallet.", "error")
        return redirect(url_for("customer.account"))
    method = "Wallet" if selected_payment == "WALLET" else "Paylink"
    currency = request.form.get("currency", "USD").upper()
    if currency not in {"USD", "KHR"}:
        abort(400)
    coupon_code = request.form.get("coupon_code", "").strip().upper()[:32]
    if request.form.get("package_id") and parental_confirmation != "no":
        with db() as check_con:
            check_package = check_con.execute(
                "SELECT g.slug FROM packages p JOIN games g ON g.id=p.game_id WHERE p.id=?",
                (package_id,)
            ).fetchone()
        if check_package and check_package["slug"] == "roblox":
            flash("មិនអាចបន្តការបញ្ជាទិញបានទេ។ សូមបញ្ជាក់ Roblox Parental Restrictions ជាមុន។", "error")
            return redirect(url_for("game_page", slug="roblox"))

    roblox_profile = None

    with db() as con:
        package = con.execute(
            """SELECT p.*,g.name game_name,g.slug
               FROM packages p JOIN games g ON g.id=p.game_id
               WHERE p.id=? AND p.active=1 AND g.active=1""",
            (package_id,)
        ).fetchone()

        if not package:
            abort(400)

        original_price = round(float(package["price"]), 2)
        final_price = original_price
        discount_amount = 0.0
        promotion = None
        if coupon_code:
            promotion = con.execute(
                "SELECT * FROM promotions WHERE code=? AND active=1",
                (coupon_code,)
            ).fetchone()
            today = NOW()[:10]
            if (
                not promotion
                or (promotion["expires_on"] and promotion["expires_on"] < today)
                or (promotion["usage_limit"] > 0 and promotion["used_count"] >= promotion["usage_limit"])
                or promotion["applies_to"] not in ("all", package["slug"])
            ):
                flash("Coupon code is invalid, expired, or not available for this package.", "error")
                return redirect(url_for("game_page", slug=package["slug"]))
            if promotion["discount_type"] == "percentage":
                discount_amount = round(original_price * float(promotion["discount_value"]) / 100, 2)
            else:
                discount_amount = round(float(promotion["discount_value"]), 2)
            discount_amount = min(discount_amount, max(0.0, original_price - 0.01))
            final_price = round(original_price - discount_amount, 2)

        # Robux Send is fulfilled manually by the store owner and does not
        # use stock reservations. Other games keep their existing stock checks.
        stock = None
        if package["slug"] != "roblox":
            stock_row = con.execute(
                "SELECT quantity FROM game_stock WHERE game_id=?",
                (package["game_id"],)
            ).fetchone()
            stock = stock_row["quantity"] if stock_row else 0

            if stock < int(package["amount"]):
                flash("ស្តុកមិនគ្រប់គ្រាន់សម្រាប់កញ្ចប់នេះទេ។", "error")
                return redirect(url_for("game_page", slug=package["slug"]))

        if package["slug"] == "roblox":
            if not username:
                flash("សូមពិនិត្យ Roblox Username ជាមុនសិន។", "error")
                return redirect(url_for("game_page", slug=package["slug"]))
        elif not all([customer, contact, username]):
            flash("សូមបំពេញព័ត៌មានទាំងអស់។", "error")
            return redirect(url_for("game_page", slug=package["slug"]))

        if package["slug"] == "roblox" and (
            len(username) < 3
            or not all(c.isalnum() or c == "_" for c in username)
        ):
            flash("សូមបញ្ចូល Roblox Username ឱ្យបានត្រឹមត្រូវ។", "error")
            return redirect(url_for("game_page", slug=package["slug"]))

        if package["slug"] == "roblox":
            try:
                roblox_profile = lookup_roblox_profile(username)
            except Exception:
                roblox_profile = None

            if not roblox_profile:
                flash(
                    "មិនអាចផ្ទៀងផ្ទាត់ Roblox Username បានទេ។ សូមពិនិត្យម្ដងទៀត។",
                    "error"
                )
                return redirect(url_for("game_page", slug=package["slug"]))

            username = roblox_profile["name"]
            # Recheck the supplier's player identity, availability and margin before accepting payment.
            try:
                supplier_check = buysell_preflight(username, package["amount"], final_price)
                if supplier_check["player"]["id"] != str(roblox_profile["id"]):
                    raise BuySellRobuxError(
                        "user_changed",
                        "Roblox Username បានផ្លាស់ប្ដូរគណនី។ សូមពិនិត្យ Username ម្ដងទៀត។",
                        409
                    )
            except RobuxcheapError as exc:
                flash(exc.message, "error")
                return redirect(url_for("game_page", slug=package["slug"]))

            # Roblox checkout requires only the verified username.
            customer = username
            contact = ""

        wallet_due = None
        if method == "Wallet":
            # Lock and check the balance only after username verification, immediately before order creation.
            con.execute("BEGIN IMMEDIATE")
            from decimal import Decimal
            wallet_due = Decimal(str(final_price)).quantize(Decimal("0.01"))
            wallet_customer = con.execute(
                "SELECT balance_usd FROM customers WHERE id=?",
                (customer_id,)
            ).fetchone()
            wallet_balance = Decimal(
                str(wallet_customer["balance_usd"] if wallet_customer else "0.00")
            ).quantize(Decimal("0.01"))
            if wallet_balance < wallet_due:
                con.rollback()
                return render_template(
                    "checkout.html",
                    package=package,
                    prefill_customer=request.form.get("customer_name", "").strip(),
                    prefill_username=request.form.get("checked_username", "").strip() or request.form.get("game_username", "").strip(),
                    prefill_contact=request.form.get("contact", "").strip(),
                    telegram_token=telegram_token,
                    wallet_insufficient=True
                )

        code = make_code()
        now = NOW()

        # Save the browser's private token with the new order.
        con.execute(
            """INSERT INTO orders(
                   order_code,game,product,amount,price,customer_name,contact,game_username,
                   payment_method,created_at,updated_at,roblox_user_id,roblox_avatar,customer_token,
                   paylink_currency,customer_id,coupon_code,discount_amount,telegram_chat_id
               )
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                code,
                package["game_name"],
                package["name"],
                str(package["amount"]),
                final_price,
                customer,
                contact,
                username,
                method,
                now,
                now,
                roblox_profile["id"] if roblox_profile else "",
                roblox_profile["avatar"] if roblox_profile else "",
                customer_token,
                currency,
                customer_id,
                coupon_code if promotion else "",
                discount_amount,
                telegram_chat_id
            )
        )

        if promotion and discount_amount > 0:
            claimed = con.execute(
                """UPDATE promotions SET used_count=used_count+1
                   WHERE id=? AND active=1
                   AND (usage_limit=0 OR used_count<usage_limit)""",
                (promotion["id"],)
            ).rowcount
            if claimed != 1:
                con.execute("DELETE FROM orders WHERE order_code=?", (code,))
                flash("This coupon has just reached its usage limit. Please try another code.", "error")
                return redirect(url_for("game_page", slug=package["slug"]))
            con.execute(
                """INSERT INTO coupon_redemptions
                   (promotion_id,order_code,customer_id,discount_amount,created_at)
                   VALUES(?,?,?,?,?)""",
                (promotion["id"], code, customer_id, discount_amount, now)
            )

        # Reserve stock only for products that actually use inventory.
        # Robux Send has no stock limit or automatic stock deduction.
        if package["slug"] != "roblox":
            new_balance = stock - int(package["amount"])

            con.execute(
                "UPDATE game_stock SET quantity=?,updated_at=? WHERE game_id=?",
                (new_balance, now, package["game_id"])
            )

            con.execute(
                """INSERT INTO stock_logs
                   (game_id,change_amount,balance_after,note,created_at)
                   VALUES(?,?,?,?,?)""",
                (
                    package["game_id"],
                    -int(package["amount"]),
                    new_balance,
                    f"Reserved for order {code}",
                    now
                )
            )

            con.execute(
                "UPDATE orders SET stock_deducted=1 WHERE order_code=?",
                (code,)
            )

        if method == "Wallet":
            paid_at = NOW()
            new_wallet_balance = (wallet_balance - wallet_due).quantize(Decimal("0.01"))
            con.execute(
                "UPDATE customers SET balance_usd=?,updated_at=? WHERE id=?",
                (str(new_wallet_balance), paid_at, customer_id)
            )
            con.execute(
                """INSERT INTO wallet_spends(order_code,customer_id,amount_usd,created_at)
                   VALUES(?,?,?,?)""",
                (code, customer_id, str(wallet_due), paid_at)
            )
            paid_order_update = con.execute(
                """UPDATE orders SET payment_status='PAID',payment_method='Wallet',
                   payment_verified_at=?,order_status='PROCESSING',updated_at=?
                   WHERE order_code=? AND customer_id=? AND payment_status='PENDING'""",
                (paid_at, paid_at, code, customer_id)
            ).rowcount
            if paid_order_update != 1:
                raise RuntimeError("Could not mark the wallet order as paid; transaction rolled back.")

    session["last_order"] = code

    if method == "Wallet":
        try:
            _notify_verified_paid_order(code)
        except Exception:
            app.logger.exception("Wallet-paid order notification failed for %s", code)
        return redirect(url_for("wallet_order_success", code=code))

    # Send ABA customers straight to the QR page; do not show the intermediate order-details page.
    if method == "Paylink" and package["slug"] == "roblox":
        return redirect(url_for("robux_paylink_start", code=code))
    return redirect(url_for("order_detail", code=code))


@app.get("/wallet/order/success/<code>")
def wallet_order_success(code):
    customer_id = session.get("customer_id")
    if not customer_id:
        return redirect(url_for("customer.account"))

    with db() as con:
        order = con.execute(
            "SELECT * FROM orders WHERE order_code=? AND customer_id=?",
            (code.upper(), customer_id)
        ).fetchone()
        customer = con.execute(
            "SELECT balance_usd FROM customers WHERE id=?",
            (customer_id,)
        ).fetchone()

    if not order or order["payment_status"] != "PAID" or order["payment_method"] != "Wallet":
        abort(404)

    return render_template(
        "wallet_order_success.html",
        order=order,
        wallet_balance=customer["balance_usd"] if customer else "0.00"
    )


@app.get("/khqrpay/start/<code>")
def khqrpay_start(code):
    if not KHQRPAY_CONFIGURED:
        flash(
            "សូមកំណត់ KHQRPAY_SECRET_KEY និង KHQRPAY_WEBHOOK_SECRET នៅ Render Environment Variables ជាមុនសិន។",
            "error"
        )
        return redirect(url_for("order_detail", code=code))

    with db() as con:
        order = con.execute(
            "SELECT * FROM orders WHERE order_code=?", (code.upper(),)
        ).fetchone()

    if not order:
        abort(404)

    if order["payment_status"] == "PAID":
        return redirect(url_for("order_detail", code=code))

    try:
        order_data = create_khqrpay_payment(order)

        if order_data.get("khqrpay_checkout_url") and not order_data.get("khqrpay_qr_string"):
            return redirect(order_data["khqrpay_checkout_url"])

        qr_image_url = ""
        expiry = parse_iso_datetime(order_data.get("khqrpay_expires_at"))

        waiting_late_payment = bool(
            expiry and expiry <= datetime.now(timezone.utc) < expiry + timedelta(minutes=70)
        )

        if order_data.get("khqrpay_qr_string") and not waiting_late_payment:
            encoded = urllib.parse.quote(
                order_data["khqrpay_qr_string"], safe=""
            )
            qr_image_url = f"{KHQRPAY_BASE_URL}/api/render/khqr/{encoded}.svg"

        return render_template(
            "khqrpay_qr.html",
            order=order_data,
            qr_error="",
            qr_image_url=qr_image_url,
            waiting_late_payment=waiting_late_payment
        )

    except Exception as exc:
        app.logger.exception(
            "KHQRPay payment creation failed for order %s", code
        )

        return render_template(
            "khqrpay_qr.html",
            order=dict(order),
            qr_error=str(exc),
            qr_image_url="",
            waiting_late_payment=False
        ), 502


@app.get("/dalo/start/<code>")
def dalo_start(code):
    if not DALO_CONFIGURED:
        flash("Dalo API Key ឬ Webhook Secret មិនទាន់បានកំណត់នៅ Render ទេ។","error")
        return redirect(url_for("order_detail",code=code))
    with db() as con:
        order=con.execute("SELECT * FROM orders WHERE order_code=?",(code.upper(),)).fetchone()
    if not order: abort(404)
    if order["payment_status"]=="PAID": return redirect(url_for("order_detail",code=code))
    try:
        payment=create_dalo_payment(order)
        return redirect(payment["dalo_checkout_url"])
    except DaloAPIError as exc:
        app.logger.exception("Dalo payment creation failed for %s",code)
        flash("Dalo កំពុងមានបញ្ហា។ សូមសាកល្បងម្ដងទៀតបន្តិចទៀត។" if exc.status in (409,503) else "មិនអាចបង្កើតការបង់ប្រាក់បានទេ។ សូមទាក់ទង Admin។","error")
        return redirect(url_for("order_detail",code=code))
    except Exception:
        app.logger.exception("Dalo payment creation failed for %s",code)
        flash("មានបញ្ហាក្នុងការបង្កើតការបង់ប្រាក់។ សូមសាកល្បងម្ដងទៀត។","error")
        return redirect(url_for("order_detail",code=code))


@app.get("/api/order/<code>/payment-status")
def order_payment_status(code):
    with db() as con:
        order = con.execute(
            """SELECT order_code, payment_status, order_status, payment_verified_at
               FROM orders WHERE order_code=?""",
            (code.upper(),)
        ).fetchone()

    if not order:
        abort(404)

    return jsonify(
        ok=True,
        order_code=order["order_code"],
        payment_status=order["payment_status"],
        order_status=order["order_status"],
        payment_verified_at=order["payment_verified_at"] or "",
        paid=order["payment_status"] == "PAID",
        delivered=order["order_status"] == "DELIVERED"
    )


@app.get("/order/<code>")
def order_detail(code):
    with db() as con:
        order = con.execute(
            "SELECT * FROM orders WHERE order_code=?", (code.upper(),)
        ).fetchone()

    if not order:
        abort(404)

    return render_template("order.html", order=order)


# CUSTOMER ORDER HISTORY
# Customers see orders created in this browser without entering an order number
# or phone number. The random token is private to the browser session.
@app.get("/track")
def track():
    customer_token = session.get("customer_token")
    orders = []

    if customer_token:
        with db() as con:
            orders = con.execute(
                """SELECT * FROM orders
                   WHERE customer_token=?
                   ORDER BY id DESC""",
                (customer_token,)
            ).fetchall()

    return render_template("track.html", orders=orders)


@app.post("/order/<code>/proof")
def upload_proof(code):
    verify_csrf()

    with db() as con:
        order = con.execute(
            "SELECT * FROM orders WHERE order_code=?", (code.upper(),)
        ).fetchone()

    if not order:
        abort(404)

    f = request.files.get("proof")
    reference = request.form.get("payment_reference", "").strip()[:100]
    saved = order["payment_proof"]

    if f and f.filename:
        ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""

        if ext not in ALLOWED_EXTENSIONS:
            flash(
                "អាចផ្ញើបានតែរូបភាព JPG, PNG, WEBP ឬ PDF ប៉ុណ្ណោះ។",
                "error"
            )
            return redirect(url_for("order_detail", code=code))

        name = secure_filename(f"{code}_{secrets.token_hex(4)}.{ext}")
        f.save(UPLOAD_DIR / name)
        saved = name

    with db() as con:
        con.execute(
            """UPDATE orders SET payment_reference=?,payment_proof=?,updated_at=?
               WHERE order_code=?""",
            (reference, saved, NOW(), code.upper())
        )

    flash(
        "បានផ្ញើព័ត៌មានហើយ។ ការបង់ប្រាក់នឹងត្រូវផ្ទៀងផ្ទាត់ដោយ KHQRPay ប្រសិនបើបានភ្ជាប់ API។",
        "success"
    )

    return redirect(url_for("order_detail", code=code))


@app.get("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)



def robuxcheap_readonly_request(path):
    """Read-only Robuxcheap API request; never expose the reseller key."""
    api_key = os.getenv("ROBUXCHEAP_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ROBUXCHEAP_API_KEY is not configured in Render.")

    req = urllib.request.Request(
        "https://robuxcheap-supplier.onrender.com/api/v1" + path,
        headers={
            "Authorization": "Bearer " + api_key,
            "Accept": "application/json",
            "User-Agent": "SarahService-Robuxcheap-Test/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read(256 * 1024).decode("utf-8", errors="replace")
            return response.status, json.loads(raw)
    except urllib.error.HTTPError as exc:
        # Do not display the response body; it may contain sensitive diagnostics.
        raise RuntimeError("Robuxcheap returned HTTP " + str(exc.code)) from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("Could not reach Robuxcheap. Please try again.") from None
    except (ValueError, UnicodeError):
        raise RuntimeError("Robuxcheap returned an invalid JSON response.") from None


def robuxcheap_safe_result(value):
    """Remove credential-like fields before showing API responses to the admin."""
    if isinstance(value, dict):
        return {
            str(k): ("[hidden]" if any(word in str(k).lower() for word in
                    ("key", "token", "secret", "authorization", "password"))
                    else robuxcheap_safe_result(v))
            for k, v in value.items()
            if not any(word in str(k).lower() for word in
                       ("key", "token", "secret", "authorization", "password"))
        }
    if isinstance(value, list):
        return [robuxcheap_safe_result(v) for v in value[:30]]
    if isinstance(value, str):
        return value[:300]
    return value


@app.post("/admin/robuxcheap/test")
@require_admin
def admin_robuxcheap_test():
    verify_csrf()
    try:
        stock_status, stock_data = robuxcheap_readonly_request("/robux")
        balance_status, balance_data = robuxcheap_readonly_request("/balance")
        result = {
            "connection": "success",
            "stock_http_status": stock_status,
            "stock_and_rate": robuxcheap_safe_result(stock_data),
            "balance_http_status": balance_status,
            "reseller_balance": robuxcheap_safe_result(balance_data),
        }
        flash("Robuxcheap API connection successful: " +
              json.dumps(result, ensure_ascii=False)[:1800], "success")
    except Exception as exc:
        app.logger.warning("Robuxcheap read-only test failed: %s", str(exc)[:200])
        flash("Robuxcheap API test failed: " + str(exc)[:200], "error")
    return redirect(url_for("admin"))


@app.get("/admin")
@require_admin
def admin():
    q = request.args.get("q", "").strip()

    with db() as con:
        if q:
            orders = con.execute(
                """SELECT * FROM orders
                   WHERE order_code LIKE ? OR contact LIKE ? OR game_username LIKE ?
                   ORDER BY id DESC""",
                (f"%{q}%", f"%{q}%", f"%{q}%")
            ).fetchall()
        else:
            orders = con.execute(
                "SELECT * FROM orders ORDER BY id DESC LIMIT 250"
            ).fetchall()

        stats = {
            "today_revenue": con.execute("""SELECT COALESCE(SUM(price),0) FROM orders
                WHERE payment_status='PAID'
                AND date(substr(COALESCE(NULLIF(payment_verified_at,''),NULLIF(updated_at,''),created_at),1,19), '+7 hours')
                    = date('now','+7 hours')""").fetchone()[0],
            "today_orders": con.execute("""SELECT COUNT(*) FROM orders
                WHERE date(substr(created_at,1,19), '+7 hours') = date('now','+7 hours')""").fetchone()[0],
            "week_revenue": con.execute("""SELECT COALESCE(SUM(price),0) FROM orders
                WHERE payment_status='PAID'
                AND date(substr(COALESCE(NULLIF(payment_verified_at,''),NULLIF(updated_at,''),created_at),1,19), '+7 hours')
                    BETWEEN date('now','+7 hours','-6 days') AND date('now','+7 hours')""").fetchone()[0],
            "week_orders": con.execute("""SELECT COUNT(*) FROM orders
                WHERE date(substr(created_at,1,19), '+7 hours')
                    BETWEEN date('now','+7 hours','-6 days') AND date('now','+7 hours')""").fetchone()[0],
            "today_topup_customers": con.execute("""SELECT COUNT(DISTINCT customer_id) FROM wallet_topups
                WHERE payment_status='PAID'
                AND date(substr(paid_at,1,19), '+7 hours') = date('now','+7 hours')""").fetchone()[0]
                if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wallet_topups'").fetchone() else 0,
            "today_topup_amount": con.execute("""SELECT COALESCE(SUM(CAST(amount_usd AS REAL)),0) FROM wallet_topups
                WHERE payment_status='PAID'
                AND date(substr(paid_at,1,19), '+7 hours') = date('now','+7 hours')""").fetchone()[0]
                if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wallet_topups'").fetchone() else 0,
            "wallet_total": con.execute("SELECT COALESCE(SUM(CAST(balance_usd AS REAL)),0) FROM customers").fetchone()[0]
                if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customers'").fetchone() else 0,
            "total": con.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
            "pending": con.execute(
                "SELECT COUNT(*) FROM orders WHERE payment_status='PENDING'"
            ).fetchone()[0],
            "paid": con.execute(
                "SELECT COUNT(*) FROM orders WHERE payment_status='PAID'"
            ).fetchone()[0],
            "revenue": con.execute(
                "SELECT COALESCE(SUM(price),0) FROM orders WHERE payment_status='PAID'"
            ).fetchone()[0]
        }

    store_status = get_store_status()
    return render_template(
        "admin.html", orders=orders, stats=stats, q=q,
        store_closed=store_status["closed"],
        store_closed_reason=store_status["reason"]
    )


@app.post("/admin/store-status")
@require_admin
def admin_store_status():
    verify_csrf()
    action = request.form.get("action", "").strip().lower()
    reason = request.form.get("reason", "").strip()[:300]
    if action not in {"close", "open"}:
        abort(400)
    if action == "close" and not reason:
        reason = "សូមផ្អាកដំណើរការជាបណ្ដោះអាសន្នសិន"
    with db() as con:
        con.execute(
            "UPDATE settings SET value=? WHERE key='store_closed'",
            ("1" if action == "close" else "0",)
        )
        con.execute(
            "UPDATE settings SET value=? WHERE key='store_closed_reason'",
            (reason or "Add stock",)
        )
    flash(
        "បានបិទហាងជាបណ្ដោះអាសន្ន។" if action == "close" else "បានបើកហាងវិញហើយ។",
        "success"
    )
    return redirect(url_for("admin"))


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        verify_csrf()

        if not ADMIN_PASSWORD:
            flash(
                "សូមកំណត់ ADMIN_PASSWORD នៅ Environment Variables ជាមុនសិន។",
                "error"
            )

        elif (
            request.form.get("username") == ADMIN_USERNAME
            and secrets.compare_digest(
                request.form.get("password", ""), ADMIN_PASSWORD
            )
        ):
            session.clear()
            session["admin_logged_in"] = True
            return redirect(url_for("admin"))

        else:
            flash("ឈ្មោះអ្នកប្រើ ឬពាក្យសម្ងាត់មិនត្រឹមត្រូវ។", "error")

    return render_template("admin_login.html")


@app.post("/admin/logout")
@require_admin
def admin_logout():
    verify_csrf()
    session.clear()
    return redirect(url_for("home"))


@app.post("/admin/order/<int:order_id>/update")
@require_admin
def admin_update_order(order_id):
    verify_csrf()

    status = request.form.get("order_status", "WAITING_PAYMENT")

    if status not in {
        "WAITING_PAYMENT", "PROCESSING", "WAITING_LOGIN", "DELIVERED", "CANCELLED"
    }:
        abort(400)

    delivery = request.form.get("delivery_url", "").strip()[:500]
    note = request.form.get("admin_note", "").strip()[:1000]

    with db() as con:
        old = con.execute(
            "SELECT * FROM orders WHERE id=?", (order_id,)
        ).fetchone()

        if not old:
            abort(404)

        old = dict(old)

    if status in {"PROCESSING", "WAITING_LOGIN", "DELIVERED"} and old["payment_status"] != "PAID":
        flash(
            "មិនអាចចាប់ផ្ដើមដឹកជញ្ជូនបានទេ ព្រោះការបង់ប្រាក់មិនទាន់ត្រូវបាន KHQRPay ផ្ទៀងផ្ទាត់។",
            "error"
        )
        return redirect(url_for("admin"))

    if status == "CANCELLED" and old["payment_status"] == "PAID":
        flash(
            "Order ដែលបានបង់ប្រាក់រួច មិនអាច Cancel និងបញ្ចូលស្តុកវិញដោយស្វ័យប្រវត្តិបានទេ។",
            "error"
        )
        return redirect(url_for("admin"))

    if status == "CANCELLED" and old["payment_method"] == "ABA" and old["payment_status"] != "PAID":
        flash(
            "Order ចាស់ពី ABA PayWay ត្រូវពិនិត្យការទូទាត់ក្នុង ABA Merchant App មុន Cancel។",
            "error"
        )
        return redirect(url_for("admin"))

    if (
        status == "CANCELLED"
        and old["payment_method"] == "KHQRPay"
        and old["khqrpay_idempotency_key"]
        and not old["khqrpay_payment_id"]
    ):
        flash(
            "Payment request អាចបានបង្កើតនៅ KHQRPay ប៉ុន្តែ response មិនទាន់បានរក្សាទុក។ សូមបើក Payment page ដើម្បី retry ជាមួយ Idempotency-Key ដដែល មុន Cancel។",
            "error"
        )
        return redirect(url_for("admin"))

    if status == "CANCELLED" and old["khqrpay_payment_id"] and old["payment_status"] != "PAID":
        expiry = parse_iso_datetime(old["khqrpay_expires_at"])

        if not expiry or datetime.now(timezone.utc) < expiry + timedelta(minutes=70):
            flash(
                "ត្រូវរង់ចាំយ៉ាងហោចណាស់ ៧០ នាទីបន្ទាប់ពី QR ផុតកំណត់ មុនពេល Cancel Order។",
                "error"
            )
            return redirect(url_for("admin"))

        try:
            latest_payment = khqrpay_request(
                "GET",
                "/v1/payments/" + urllib.parse.quote(
                    old["khqrpay_payment_id"], safe=""
                )
            )

        except Exception:
            flash(
                "មិនអាចផ្ទៀងផ្ទាត់ KHQRPay បានទេ។ សូមពិនិត្យ ABA Merchant App មុន Cancel។",
                "error"
            )
            return redirect(url_for("admin"))

        if latest_payment.get("status") != "expired" or latest_payment.get("monitoring_gap") is True:
            flash(
                "មិនអាច Cancel បានទេ៖ Payment មិនទាន់ត្រូវបានបញ្ជាក់ថា expired ដោយសុវត្ថិភាព។ សូមពិនិត្យ ABA Merchant App។",
                "error"
            )
            return redirect(url_for("admin"))

    with db() as con:
        current = con.execute(
            "SELECT * FROM orders WHERE id=?", (order_id,)
        ).fetchone()

        if not current:
            abort(404)

        if status == "CANCELLED" and current["payment_status"] == "PAID":
            flash(
                "Order ត្រូវបានបង់ប្រាក់រួចហើយ។ មិនបាន Cancel ទេ។",
                "error"
            )
            return redirect(url_for("admin"))

        if (
            status == "CANCELLED"
            and str(current["khqrpay_payment_id"] or "")
            != str(old["khqrpay_payment_id"] or "")
        ):
            flash(
                "Payment attempt បានផ្លាស់ប្តូរ។ សូម Refresh ហើយពិនិត្យស្ថានភាពម្ដងទៀត មុន Cancel។",
                "error"
            )
            return redirect(url_for("admin"))

        con.execute(
            """UPDATE orders SET order_status=?,delivery_url=?,admin_note=?,updated_at=?
               WHERE id=?""",
            (status, delivery, note, NOW(), order_id)
        )

        if (
            status == "CANCELLED"
            and current["order_status"] != "CANCELLED"
            and current["stock_deducted"]
        ):
            game = con.execute(
                "SELECT id FROM games WHERE name=?",
                (current["game"],)
            ).fetchone()

            try:
                qty = int(current["amount"])
            except:
                qty = 0

            if game and qty > 0:
                stockrow = con.execute(
                    "SELECT quantity FROM game_stock WHERE game_id=?",
                    (game["id"],)
                ).fetchone()

                balance = stockrow["quantity"] + qty

                con.execute(
                    "UPDATE game_stock SET quantity=?,updated_at=? WHERE game_id=?",
                    (balance, NOW(), game["id"])
                )

                con.execute(
                    """INSERT INTO stock_logs
                       (game_id,change_amount,balance_after,note,created_at)
                       VALUES(?,?,?,?,?)""",
                    (
                        game["id"], qty, balance,
                        f"Restocked cancelled order {current['order_code']}",
                        NOW()
                    )
                )

                con.execute(
                    "UPDATE orders SET stock_deducted=0 WHERE id=?",
                    (order_id,)
                )

    flash("បានធ្វើបច្ចុប្បន្នភាពការបញ្ជាទិញ។", "success")
    return redirect(url_for("admin"))


@app.get("/admin/catalog")
@require_admin
def admin_catalog():
    with db() as con:
        games = con.execute(
            """SELECT g.*,COALESCE(s.quantity,0) stock
               FROM games g LEFT JOIN game_stock s ON s.game_id=g.id
               ORDER BY g.id"""
        ).fetchall()

        packages = con.execute(
            """SELECT p.*,g.name game_name
               FROM packages p JOIN games g ON g.id=p.game_id
               ORDER BY g.id,p.amount ASC"""
        ).fetchall()

        logs = con.execute(
            """SELECT l.*,g.name game_name
               FROM stock_logs l JOIN games g ON g.id=l.game_id
               ORDER BY l.id DESC LIMIT 30"""
        ).fetchall()

    return render_template(
        "admin_catalog.html",
        games=games,
        packages=packages,
        logs=logs
    )


@app.post("/admin/games/add")
@require_admin
def admin_game_add():
    verify_csrf()

    name = request.form.get("name", "").strip()[:60]
    slug = request.form.get("slug", "").strip().lower()
    desc = request.form.get("description", "").strip()[:300]
    image = request.form.get("image", "").strip()[:120]

    try:
        uploaded = save_game_image(request.files.get("game_image"))

        if uploaded:
            image = uploaded

    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin_catalog"))

    if not name or not slug or not slug.replace("-", "").isalnum():
        flash(
            "សូមបញ្ចូលឈ្មោះហ្គេម និង slug ជាអក្សរអង់គ្លេស/លេខ។",
            "error"
        )

    else:
        try:
            with db() as con:
                cur = con.execute(
                    """INSERT INTO games(slug,name,description,image,active,created_at)
                       VALUES(?,?,?,?,1,?)""",
                    (slug, name, desc, image, NOW())
                )

                con.execute(
                    "INSERT INTO game_stock(game_id,quantity,updated_at) VALUES(?,0,?)",
                    (cur.lastrowid, NOW())
                )

            flash("បានបន្ថែមហ្គេមថ្មី។", "success")

        except sqlite3.IntegrityError:
            flash("Slug នេះមានរួចហើយ។", "error")

    return redirect(url_for("admin_catalog"))


@app.post("/admin/games/<int:game_id>/update")
@require_admin
def admin_game_update(game_id):
    verify_csrf()

    name = request.form.get("name", "").strip()[:60]
    desc = request.form.get("description", "").strip()[:300]
    image = request.form.get("image", "").strip()[:120]
    active = 1 if request.form.get("active") == "1" else 0

    try:
        uploaded = save_game_image(request.files.get("game_image"))

        if uploaded:
            image = uploaded

    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("admin_catalog"))

    with db() as con:
        con.execute(
            "UPDATE games SET name=?,description=?,image=?,active=? WHERE id=?",
            (name, desc, image, active, game_id)
        )

    flash("បានកែប្រែព័ត៌មានហ្គេម។", "success")
    return redirect(url_for("admin_catalog"))


@app.post("/admin/games/<int:game_id>/delete")
@require_admin
def admin_game_delete(game_id):
    verify_csrf()

    with db() as con:
        used = con.execute(
            "SELECT COUNT(*) FROM orders WHERE game=(SELECT name FROM games WHERE id=?)",
            (game_id,)
        ).fetchone()[0]

        if used:
            con.execute(
                "UPDATE games SET active=0 WHERE id=?",
                (game_id,)
            )
        else:
            con.execute(
                "DELETE FROM packages WHERE game_id=?",
                (game_id,)
            )
            con.execute(
                "DELETE FROM game_stock WHERE game_id=?",
                (game_id,)
            )
            con.execute(
                "DELETE FROM games WHERE id=?",
                (game_id,)
            )

    flash(
        "បានបិទហ្គេម (រក្សាទុក Order ចាស់)។" if used else "បានលុបហ្គេម។",
        "success"
    )

    return redirect(url_for("admin_catalog"))


@app.post("/admin/packages/add")
@require_admin
def admin_package_add():
    verify_csrf()

    try:
        gid = int(request.form["game_id"])
        amount = int(request.form["amount"])
        price = float(request.form["price"])
        name = request.form.get("name", "").strip()[:80] or f"{amount} units"

        if amount <= 0 or price < 0:
            raise ValueError()

        with db() as con:
            con.execute(
                """INSERT INTO packages(game_id,name,amount,price,active,sort_order)
                   VALUES(?,?,?,?,1,?)""",
                (gid, name, amount, price, amount)
            )

        flash("បានបន្ថែម Package។", "success")

    except (ValueError, KeyError, sqlite3.IntegrityError):
        flash("ព័ត៌មាន Package មិនត្រឹមត្រូវ។", "error")

    return redirect(url_for("admin_catalog"))


@app.post("/admin/packages/<int:package_id>/update")
@require_admin
def admin_package_update(package_id):
    verify_csrf()

    try:
        amount = int(request.form["amount"])
        price = float(request.form["price"])
        name = request.form.get("name", "").strip()[:80] or f"{amount} units"
        active = 1 if request.form.get("active") == "1" else 0

        if amount <= 0 or price < 0:
            raise ValueError()

        with db() as con:
            con.execute(
                """UPDATE packages SET name=?,amount=?,price=?,active=?,sort_order=?
                   WHERE id=?""",
                (name, amount, price, active, amount, package_id)
            )

        flash("បានកែប្រែ Package។", "success")

    except (ValueError, KeyError):
        flash("ព័ត៌មាន Package មិនត្រឹមត្រូវ។", "error")

    return redirect(url_for("admin_catalog"))


@app.post("/admin/packages/<int:package_id>/delete")
@require_admin
def admin_package_delete(package_id):
    verify_csrf()

    with db() as con:
        con.execute(
            "UPDATE packages SET active=0 WHERE id=?",
            (package_id,)
        )

    flash("បានបិទ Package ដោយរក្សាទុក Order ចាស់។", "success")
    return redirect(url_for("admin_catalog"))


@app.post("/admin/stock/<int:game_id>")
@require_admin
def admin_stock_update(game_id):
    verify_csrf()

    try:
        change = int(request.form["change"])
        note = request.form.get("note", "").strip()[:150]

        if change == 0:
            raise ValueError()

        with db() as con:
            row = con.execute(
                "SELECT quantity FROM game_stock WHERE game_id=?",
                (game_id,)
            ).fetchone()

            if not row:
                abort(404)

            balance = row["quantity"] + change

            if balance < 0:
                raise ValueError()

            con.execute(
                "UPDATE game_stock SET quantity=?,updated_at=? WHERE game_id=?",
                (balance, NOW(), game_id)
            )

            con.execute(
                """INSERT INTO stock_logs
                   (game_id,change_amount,balance_after,note,created_at)
                   VALUES(?,?,?,?,?)""",
                (game_id, change, balance, note, NOW())
            )

        flash("បានធ្វើបច្ចុប្បន្នភាពស្តុក។", "success")

    except ValueError:
        flash("ចំនួនស្តុកមិនត្រឹមត្រូវ។", "error")

    return redirect(url_for("admin_catalog"))


@app.get("/admin/promotions")
@require_admin
def admin_promotions():
    with db() as con:
        promotions = con.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM coupon_redemptions r
               WHERE r.promotion_id=p.id) redemption_count
               FROM promotions p ORDER BY p.id DESC"""
        ).fetchall()
        games = con.execute("SELECT slug,name FROM games ORDER BY name").fetchall()
    return render_template("admin_promotions.html", promotions=promotions, games=games)


def _promotion_values(form):
    code = form.get("code", "").strip().upper()[:32]
    discount_type = form.get("discount_type", "percentage")
    applies_to = form.get("applies_to", "all").strip().lower()
    expires_on = form.get("expires_on", "").strip()
    try:
        value = float(form.get("discount_value", "0"))
        usage_limit = int(form.get("usage_limit", "0"))
    except (TypeError, ValueError):
        raise ValueError("Discount value or usage limit is invalid.")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{2,31}", code):
        raise ValueError("Coupon code must be 3–32 letters, numbers, hyphens or underscores.")
    if discount_type not in ("percentage", "fixed") or value <= 0:
        raise ValueError("Choose a valid discount type and a value above zero.")
    if discount_type == "percentage" and value > 100:
        raise ValueError("Percentage discount cannot exceed 100%.")
    if discount_type == "fixed" and value > 10000:
        raise ValueError("Fixed discount is too large.")
    if usage_limit < 0 or usage_limit > 10000000:
        raise ValueError("Usage limit must be zero (unlimited) or a positive number.")
    if expires_on:
        try:
            datetime.strptime(expires_on, "%Y-%m-%d")
        except ValueError:
            raise ValueError("Expiry date must be a valid date.")
    with db() as con:
        valid_slugs = {row["slug"] for row in con.execute("SELECT slug FROM games")}
    if applies_to != "all" and applies_to not in valid_slugs:
        raise ValueError("Selected game does not exist.")
    return code, discount_type, value, applies_to, expires_on, usage_limit


@app.post("/admin/promotions/create")
@require_admin
def admin_promotion_create():
    verify_csrf()
    try:
        values = _promotion_values(request.form)
        with db() as con:
            con.execute(
                """INSERT INTO promotions
                   (code,discount_type,discount_value,applies_to,expires_on,usage_limit,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (*values, NOW())
            )
        flash("Promotion created successfully.", "success")
    except (ValueError, sqlite3.IntegrityError) as exc:
        flash(str(exc) or "That coupon code already exists.", "error")
    return redirect(url_for("admin_promotions"))


@app.post("/admin/promotions/<int:promotion_id>/update")
@require_admin
def admin_promotion_update(promotion_id):
    verify_csrf()
    try:
        values = _promotion_values(request.form)
        active = 1 if request.form.get("active") == "1" else 0
        with db() as con:
            if not con.execute("SELECT id FROM promotions WHERE id=?", (promotion_id,)).fetchone():
                abort(404)
            con.execute(
                """UPDATE promotions SET code=?,discount_type=?,discount_value=?,applies_to=?,
                   expires_on=?,usage_limit=?,active=? WHERE id=?""",
                (*values, active, promotion_id)
            )
        flash("Promotion updated successfully.", "success")
    except (ValueError, sqlite3.IntegrityError) as exc:
        flash(str(exc) or "That coupon code already exists.", "error")
    return redirect(url_for("admin_promotions"))


@app.get("/admin/settings")
@require_admin
def admin_settings():
    with db() as con:
        instructions = con.execute(
            "SELECT value FROM settings WHERE key='aba_instructions'"
        ).fetchone()["value"]

    return render_template(
        "admin_settings.html",
        instructions=instructions
    )


@app.post("/admin/settings")
@require_admin
def save_settings():
    verify_csrf()

    instructions = request.form.get("aba_instructions", "").strip()[:1500]

    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO settings(key,value) VALUES('aba_instructions',?)",
            (instructions,)
        )

    flash("បានរក្សាទុកការកំណត់។", "success")
    return redirect(url_for("admin_settings"))


@app.get("/manifest.json")
def manifest():
    return send_from_directory(
        BASE_DIR / "static",
        "manifest.json",
        mimetype="application/manifest+json"
    )


@app.get("/service-worker.js")
def service_worker():
    return send_from_directory(
        BASE_DIR / "static",
        "sw.js",
        mimetype="application/javascript"
    )


@app.get("/health")
def health():
    return {"service": "SARAH STORE", "status": "ok"}


from mod_store import register_mod_store
register_mod_store(app, DB_PATH, verify_csrf, csrf_token, notify_telegram)

from robux_paylink import register_robux_paylink
register_robux_paylink(app, DB_PATH, notify_telegram)

from live_chat import register_live_chat
register_live_chat(app, DB_PATH, csrf_token)

from customer_accounts import register_customer_accounts
register_customer_accounts(
    app, DB_PATH, verify_csrf, csrf_token,
    telegram_notify=notify_telegram,
    notify_paid_order=_notify_verified_paid_order
)

from buysellrobux import (
    BuySellRobuxError,
    is_configured as buysellrobux_is_configured,
    preflight as buysell_preflight,
    register_buysellrobux,
)
# Ensure the base orders table exists before the supplier module adds its columns.
init_db()
register_buysellrobux(app, DB_PATH, notify_telegram)

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 5000)),
        debug=False
    )
