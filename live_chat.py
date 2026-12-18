import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone

from flask import abort, jsonify, redirect, render_template, request, session, url_for


def register_live_chat(app, db_path, csrf_getter):
    """Unified website, Telegram and Facebook Messenger inbox."""
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_secret = os.getenv("TELEGRAM_LIVE_CHAT_WEBHOOK_SECRET", "").strip()
    telegram_username = os.getenv(
        "TELEGRAM_LIVE_CHAT_BOT_USERNAME",
        os.getenv("CUSTOMER_TELEGRAM_BOT_USERNAME", "")
    ).strip().lstrip("@")

    meta_page_token = os.getenv("META_PAGE_ACCESS_TOKEN", "").strip()
    meta_page_id = os.getenv("META_PAGE_ID", "").strip()
    meta_app_secret = os.getenv("META_APP_SECRET", "").strip()
    meta_verify_token = os.getenv("META_WEBHOOK_VERIFY_TOKEN", "").strip()
    meta_page_username = os.getenv("META_MESSENGER_PAGE_USERNAME", "").strip().lstrip("@")
    meta_api_version = os.getenv("META_GRAPH_API_VERSION", "v24.0").strip()

    def db():
        con = sqlite3.connect(db_path, timeout=20)
        con.row_factory = sqlite3.Row
        return con

    def stamp():
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    def ensure_tables():
        with db() as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS live_chat_conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    visitor_token TEXT UNIQUE NOT NULL,
                    customer_id INTEGER,
                    display_name TEXT NOT NULL DEFAULT 'Customer',
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_message_at TEXT NOT NULL,
                    admin_unread INTEGER NOT NULL DEFAULT 0,
                    customer_unread INTEGER NOT NULL DEFAULT 0
                )
            """)
            con.execute("""
                CREATE TABLE IF NOT EXISTS live_chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id INTEGER NOT NULL,
                    sender TEXT NOT NULL CHECK(sender IN ('CUSTOMER','ADMIN')),
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(conversation_id) REFERENCES live_chat_conversations(id)
                )
            """)
            conv_cols = {r["name"] for r in con.execute("PRAGMA table_info(live_chat_conversations)")}
            for name, definition in [
                ("channel", "TEXT NOT NULL DEFAULT 'WEBSITE'"),
                ("external_chat_id", "TEXT NOT NULL DEFAULT ''"),
                ("external_user_id", "TEXT NOT NULL DEFAULT ''")
            ]:
                if name not in conv_cols:
                    con.execute(f"ALTER TABLE live_chat_conversations ADD COLUMN {name} {definition}")
            msg_cols = {r["name"] for r in con.execute("PRAGMA table_info(live_chat_messages)")}
            for name, definition in [
                ("external_message_id", "TEXT NOT NULL DEFAULT ''"),
                ("delivery_status", "TEXT NOT NULL DEFAULT 'SENT'")
            ]:
                if name not in msg_cols:
                    con.execute(f"ALTER TABLE live_chat_messages ADD COLUMN {name} {definition}")
            con.execute("CREATE INDEX IF NOT EXISTS idx_live_chat_messages_conversation ON live_chat_messages(conversation_id,id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_live_chat_conversations_updated ON live_chat_conversations(updated_at)")
            con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_live_chat_external_chat
                            ON live_chat_conversations(channel,external_chat_id)
                            WHERE external_chat_id != ''""")
            con.execute("""CREATE TABLE IF NOT EXISTS live_chat_events (
                event_key TEXT PRIMARY KEY,
                received_at TEXT NOT NULL
            )""")

    ensure_tables()

    def conversation_token():
        token = session.get("live_chat_token")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", token):
            token = secrets.token_urlsafe(32)
            session["live_chat_token"] = token
        return token

    def current_conversation(create=False, name="Customer"):
        token = conversation_token()
        with db() as con:
            row = con.execute(
                "SELECT * FROM live_chat_conversations WHERE visitor_token=?",
                (token,)
            ).fetchone()
            if row or not create:
                return dict(row) if row else None
            now = stamp()
            con.execute(
                """INSERT INTO live_chat_conversations
                   (visitor_token,customer_id,display_name,status,created_at,updated_at,last_message_at,channel)
                   VALUES(?,?,?,'OPEN',?,?,?,'WEBSITE')""",
                (token, session.get("customer_id"), name or "Customer", now, now, now)
            )
            row = con.execute(
                "SELECT * FROM live_chat_conversations WHERE visitor_token=?",
                (token,)
            ).fetchone()
            return dict(row)

    def external_conversation(channel, chat_id, user_id, display_name):
        now = stamp()
        token = secrets.token_urlsafe(32)
        with db() as con:
            con.execute(
                """INSERT OR IGNORE INTO live_chat_conversations
                   (visitor_token,display_name,status,created_at,updated_at,last_message_at,
                    channel,external_chat_id,external_user_id)
                   VALUES(?,?,'OPEN',?,?,?, ?,?,?)""",
                (token, display_name or "Customer", now, now, now, channel, str(chat_id), str(user_id or ""))
            )
            row = con.execute(
                "SELECT * FROM live_chat_conversations WHERE channel=? AND external_chat_id=?",
                (channel, str(chat_id))
            ).fetchone()
            if row and display_name and row["display_name"] in ("Customer", "Facebook user", "Telegram user"):
                con.execute(
                    "UPDATE live_chat_conversations SET display_name=?,updated_at=? WHERE id=?",
                    (display_name[:80], now, row["id"])
                )
                row = con.execute(
                    "SELECT * FROM live_chat_conversations WHERE id=?", (row["id"],)
                ).fetchone()
            return dict(row)

    def record_event(event_key):
        if not event_key:
            return True
        with db() as con:
            try:
                con.execute(
                    "INSERT INTO live_chat_events(event_key,received_at) VALUES(?,?)",
                    (str(event_key)[:250], stamp())
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def add_message(conversation_id, sender, message, external_message_id=""):
        now = stamp()
        with db() as con:
            if external_message_id:
                existing = con.execute(
                    "SELECT id FROM live_chat_messages WHERE external_message_id=?",
                    (str(external_message_id),)
                ).fetchone()
                if existing:
                    return int(existing["id"])
            cur = con.execute(
                """INSERT INTO live_chat_messages
                   (conversation_id,sender,message,created_at,external_message_id,delivery_status)
                   VALUES(?,?,?,?,?,'SENT')""",
                (conversation_id, sender, message[:4000], now, str(external_message_id or ""))
            )
            con.execute(
                """UPDATE live_chat_conversations SET updated_at=?,last_message_at=?,
                   admin_unread=admin_unread+?,customer_unread=customer_unread+?,status='OPEN'
                   WHERE id=?""",
                (now, now, 1 if sender == "CUSTOMER" else 0,
                 1 if sender == "ADMIN" else 0, conversation_id)
            )
            return int(cur.lastrowid)

    def telegram_send(chat_id, message):
        if not telegram_token:
            raise RuntimeError("Telegram bot is not configured on the server.")
        payload = urllib.parse.urlencode({
            "chat_id": str(chat_id),
            "text": message[:4000],
            "disable_web_page_preview": "true"
        }).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{telegram_token}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        with urllib.request.urlopen(req, timeout=12) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            raise RuntimeError("Telegram could not deliver the reply.")
        return result.get("result", {})

    def messenger_send(recipient_id, message):
        if not (meta_page_token and meta_page_id):
            raise RuntimeError("Facebook Messenger is not configured on the server.")
        payload = json.dumps({
            "recipient": {"id": str(recipient_id)},
            "messaging_type": "RESPONSE",
            "message": {"text": message[:2000]}
        }).encode("utf-8")
        req = urllib.request.Request(
            f"https://graph.facebook.com/{meta_api_version}/{meta_page_id}/messages",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {meta_page_token}"
            },
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            app.logger.warning("Messenger send failed: HTTP %s", exc.code)
            raise RuntimeError("Facebook Messenger could not deliver the reply. Check the Page token and permissions.") from exc
        if result.get("error"):
            raise RuntimeError("Facebook Messenger rejected the reply.")
        return result

    @app.context_processor
    def inject_live_chat():
        return {
            "live_chat_enabled": not bool(session.get("admin_logged_in")),
            "live_chat_csrf": csrf_getter(),
            "live_chat_token": conversation_token(),
            "live_chat_telegram_url": f"https://t.me/{telegram_username}" if telegram_username else "",
            "live_chat_messenger_url": f"https://m.me/{meta_page_username}" if meta_page_username else ""
        }

    def check_csrf(data):
        if not isinstance(data, dict) or data.get("csrf_token") != session.get("csrf"):
            abort(400, "Invalid request. Refresh the page and try again.")

    @app.get("/api/live-chat/messages")
    def live_chat_customer_messages():
        conv = current_conversation(create=False)
        if not conv:
            return jsonify(ok=True, messages=[], status="OPEN")
        try:
            after_id = max(0, int(request.args.get("after", "0")))
        except (TypeError, ValueError):
            after_id = 0
        with db() as con:
            rows = con.execute(
                """SELECT id,sender,message,created_at FROM live_chat_messages
                   WHERE conversation_id=? AND id>? ORDER BY id ASC LIMIT 100""",
                (conv["id"], after_id)
            ).fetchall()
            con.execute(
                "UPDATE live_chat_conversations SET customer_unread=0 WHERE id=?",
                (conv["id"],)
            )
        return jsonify(ok=True, status=conv["status"], messages=[dict(row) for row in rows])

    @app.post("/api/live-chat/messages")
    def live_chat_customer_send():
        data = request.get_json(silent=True) or {}
        check_csrf(data)
        message = str(data.get("message") or "").strip()
        name = re.sub(r"[\r\n\t]+", " ", str(data.get("name") or "Customer")).strip()[:60] or "Customer"
        if not message or len(message) > 1000:
            return jsonify(ok=False, error="Please enter a message up to 1,000 characters."), 400
        conv = current_conversation(create=True, name=name)
        with db() as con:
            con.execute(
                "UPDATE live_chat_conversations SET display_name=?,status='OPEN',updated_at=? WHERE id=?",
                (name, stamp(), conv["id"])
            )
        add_message(conv["id"], "CUSTOMER", message)
        return jsonify(ok=True)

    @app.get("/admin/live-chat")
    def admin_live_chat():
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login"))
        return render_template("admin_live_chat.html")

    @app.get("/api/admin/live-chat/conversations")
    def admin_live_chat_conversations():
        if not session.get("admin_logged_in"):
            abort(403)
        with db() as con:
            rows = con.execute(
                """SELECT c.id,c.display_name,c.status,c.updated_at,c.admin_unread,
                   c.channel,c.external_chat_id,
                   (SELECT message FROM live_chat_messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) last_message
                   FROM live_chat_conversations c ORDER BY c.updated_at DESC LIMIT 150"""
            ).fetchall()
        return jsonify(ok=True, conversations=[dict(row) for row in rows])

    @app.get("/api/admin/live-chat/conversations/<int:conversation_id>/messages")
    def admin_live_chat_messages(conversation_id):
        if not session.get("admin_logged_in"):
            abort(403)
        try:
            after_id = max(0, int(request.args.get("after", "0")))
        except (TypeError, ValueError):
            after_id = 0
        with db() as con:
            conv = con.execute(
                "SELECT id FROM live_chat_conversations WHERE id=?", (conversation_id,)
            ).fetchone()
            if not conv:
                abort(404)
            rows = con.execute(
                """SELECT id,sender,message,created_at,delivery_status FROM live_chat_messages
                   WHERE conversation_id=? AND id>? ORDER BY id ASC LIMIT 200""",
                (conversation_id, after_id)
            ).fetchall()
            con.execute(
                "UPDATE live_chat_conversations SET admin_unread=0 WHERE id=?",
                (conversation_id,)
            )
        return jsonify(ok=True, messages=[dict(row) for row in rows])

    @app.post("/api/admin/live-chat/conversations/<int:conversation_id>/messages")
    def admin_live_chat_reply(conversation_id):
        if not session.get("admin_logged_in"):
            abort(403)
        data = request.get_json(silent=True) or {}
        check_csrf(data)
        message = str(data.get("message") or "").strip()
        if not message or len(message) > 1000:
            return jsonify(ok=False, error="Enter a message up to 1,000 characters."), 400
        with db() as con:
            conv = con.execute(
                "SELECT * FROM live_chat_conversations WHERE id=?", (conversation_id,)
            ).fetchone()
        if not conv:
            abort(404)
        try:
            if conv["channel"] == "TELEGRAM":
                telegram_send(conv["external_chat_id"], message)
            elif conv["channel"] == "MESSENGER":
                messenger_send(conv["external_chat_id"], message)
        except Exception as exc:
            app.logger.warning("Live chat outbound %s failed: %s", conv["channel"], exc)
            return jsonify(ok=False, error=str(exc)), 502
        add_message(conversation_id, "ADMIN", message)
        return jsonify(ok=True)

    @app.post("/api/admin/live-chat/conversations/<int:conversation_id>/close")
    def admin_live_chat_close(conversation_id):
        if not session.get("admin_logged_in"):
            abort(403)
        data = request.get_json(silent=True) or {}
        check_csrf(data)
        with db() as con:
            con.execute(
                "UPDATE live_chat_conversations SET status='CLOSED',updated_at=? WHERE id=?",
                (stamp(), conversation_id)
            )
        return jsonify(ok=True)

    @app.route("/telegram/live-chat/webhook", methods=["POST"])
    def telegram_live_chat_webhook():
        if not telegram_token or not telegram_secret:
            abort(503)
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token", "") != telegram_secret:
            abort(403)
        update = request.get_json(silent=True) or {}
        update_id = update.get("update_id")
        if update_id is not None and not record_event("telegram:" + str(update_id)):
            return jsonify(ok=True)
        msg = update.get("message") or update.get("edited_message") or {}
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        text = str(msg.get("text") or "").strip()
        if not text or chat.get("type") != "private" or sender.get("is_bot"):
            return jsonify(ok=True)
        chat_id = str(chat.get("id") or "")
        if not chat_id:
            return jsonify(ok=True)
        if text.startswith("/start"):
            telegram_send(chat_id, "Welcome to SARAH SERVICE support. Send your message here and our admin will reply.")
            return jsonify(ok=True)
        display_name = " ".join(x for x in [sender.get("first_name"), sender.get("last_name")] if x) or sender.get("username") or "Telegram user"
        conv = external_conversation("TELEGRAM", chat_id, sender.get("id"), display_name)
        add_message(conv["id"], "CUSTOMER", text, msg.get("message_id"))
        return jsonify(ok=True)

    @app.route("/webhooks/messenger", methods=["GET", "POST"])
    def messenger_webhook():
        if request.method == "GET":
            mode = request.args.get("hub.mode", "")
            verify = request.args.get("hub.verify_token", "")
            challenge = request.args.get("hub.challenge", "")
            if mode == "subscribe" and meta_verify_token and hmac.compare_digest(verify, meta_verify_token):
                return challenge, 200
            return "Verification failed", 403

        raw = request.get_data(cache=True, as_text=False)
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not meta_app_secret or not signature.startswith("sha256="):
            abort(403)
        expected = "sha256=" + hmac.new(meta_app_secret.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            abort(403)
        payload = request.get_json(silent=True) or {}
        if payload.get("object") != "page":
            return jsonify(ok=True)
        for entry in payload.get("entry") or []:
            for event in entry.get("messaging") or []:
                sender_id = str((event.get("sender") or {}).get("id") or "")
                if not sender_id or event.get("message", {}).get("is_echo"):
                    continue
                msg = event.get("message") or {}
                text = str(msg.get("text") or "").strip()
                if not text:
                    attachments = msg.get("attachments") or []
                    text = "[Customer sent an attachment]" if attachments else ""
                if not text:
                    continue
                mid = str(msg.get("mid") or "")
                if mid and not record_event("messenger:" + mid):
                    continue
                conv = external_conversation("MESSENGER", sender_id, sender_id, "Facebook user")
                add_message(conv["id"], "CUSTOMER", text, mid)
        return jsonify(ok=True)

    app.logger.info(
        "Live chat channels: website=on telegram=%s messenger=%s",
        bool(telegram_token and telegram_secret),
        bool(meta_page_token and meta_page_id and meta_app_secret and meta_verify_token)
    )
