import hashlib
import re
import secrets
import sqlite3
from datetime import datetime, timezone

from flask import abort, jsonify, redirect, render_template, request, session, url_for


def register_live_chat(app, db_path, csrf_getter):
    """Simple persisted customer/admin live chat using the existing Flask session."""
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
            con.execute("CREATE INDEX IF NOT EXISTS idx_live_chat_messages_conversation ON live_chat_messages(conversation_id,id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_live_chat_conversations_updated ON live_chat_conversations(updated_at)")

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
            customer_id = session.get("customer_id")
            con.execute(
                """INSERT INTO live_chat_conversations
                   (visitor_token,customer_id,display_name,status,created_at,updated_at,last_message_at)
                   VALUES(?,?,?,'OPEN',?,?,?)""",
                (token, customer_id, name or "Customer", stamp(), stamp(), stamp())
            )
            row = con.execute(
                "SELECT * FROM live_chat_conversations WHERE visitor_token=?",
                (token,)
            ).fetchone()
            return dict(row)

    @app.context_processor
    def inject_live_chat():
        return {
            "live_chat_enabled": not bool(session.get("admin_logged_in")),
            "live_chat_csrf": csrf_getter(),
            "live_chat_token": conversation_token()
        }

    def check_csrf(data):
        if not isinstance(data, dict) or data.get("csrf_token") != session.get("csrf"):
            abort(400, "Invalid request. Refresh the page and try again.")

    @app.get("/api/live-chat/messages")
    def live_chat_customer_messages():
        conv = current_conversation(create=False)
        if not conv:
            return jsonify(ok=True, messages=[], status="OPEN")
        after = request.args.get("after", "0")
        try:
            after_id = max(0, int(after))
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
        return jsonify(
            ok=True,
            status=conv["status"],
            messages=[dict(row) for row in rows]
        )

    @app.post("/api/live-chat/messages")
    def live_chat_customer_send():
        data = request.get_json(silent=True) or {}
        check_csrf(data)
        message = str(data.get("message") or "").strip()
        name = re.sub(r"[\\r\\n\\t]+", " ", str(data.get("name") or "Customer")).strip()[:60] or "Customer"
        if not message or len(message) > 1000:
            return jsonify(ok=False, error="Please enter a message up to 1,000 characters."), 400
        conv = current_conversation(create=True, name=name)
        if conv["status"] != "OPEN":
            with db() as con:
                con.execute(
                    "UPDATE live_chat_conversations SET status='OPEN',display_name=?,updated_at=? WHERE id=?",
                    (name, stamp(), conv["id"])
                )
        else:
            with db() as con:
                con.execute(
                    "UPDATE live_chat_conversations SET display_name=? WHERE id=? AND display_name='Customer'",
                    (name, conv["id"])
                )
        with db() as con:
            recent = con.execute(
                """SELECT created_at FROM live_chat_messages
                   WHERE conversation_id=? AND sender='CUSTOMER' ORDER BY id DESC LIMIT 1""",
                (conv["id"],)
            ).fetchone()
            if recent and recent["created_at"] == stamp():
                return jsonify(ok=False, error="Please wait a moment before sending again."), 429
            now = stamp()
            con.execute(
                "INSERT INTO live_chat_messages(conversation_id,sender,message,created_at) VALUES(?,'CUSTOMER',?,?)",
                (conv["id"], message, now)
            )
            con.execute(
                """UPDATE live_chat_conversations SET updated_at=?,last_message_at=?,
                   admin_unread=admin_unread+1,status='OPEN' WHERE id=?""",
                (now, now, conv["id"])
            )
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
                   (SELECT message FROM live_chat_messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) last_message
                   FROM live_chat_conversations c ORDER BY c.updated_at DESC LIMIT 100"""
            ).fetchall()
        return jsonify(ok=True, conversations=[dict(row) for row in rows])

    @app.get("/api/admin/live-chat/conversations/<int:conversation_id>/messages")
    def admin_live_chat_messages(conversation_id):
        if not session.get("admin_logged_in"):
            abort(403)
        after = request.args.get("after", "0")
        try:
            after_id = max(0, int(after))
        except (TypeError, ValueError):
            after_id = 0
        with db() as con:
            conv = con.execute(
                "SELECT id FROM live_chat_conversations WHERE id=?",
                (conversation_id,)
            ).fetchone()
            if not conv:
                abort(404)
            rows = con.execute(
                """SELECT id,sender,message,created_at FROM live_chat_messages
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
        now = stamp()
        with db() as con:
            exists = con.execute(
                "SELECT id FROM live_chat_conversations WHERE id=?",
                (conversation_id,)
            ).fetchone()
            if not exists:
                abort(404)
            con.execute(
                "INSERT INTO live_chat_messages(conversation_id,sender,message,created_at) VALUES(?,'ADMIN',?,?)",
                (conversation_id, message, now)
            )
            con.execute(
                """UPDATE live_chat_conversations SET updated_at=?,last_message_at=?,
                   customer_unread=customer_unread+1,status='OPEN' WHERE id=?""",
                (now, now, conversation_id)
            )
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
