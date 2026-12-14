import os, sqlite3, secrets, json, hmac, hashlib, urllib.request, urllib.error, urllib.parse
from datetime import datetime, timezone
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort, jsonify, session, current_app, send_file
import io

def register_mod_store(app, db_path, csrf_check, csrf_getter, telegram_notify):
    bp = Blueprint("mod_store", __name__)
    api_base = os.getenv("PAYLINK_API_BASE_URL", "https://paylinkapibank.com").rstrip("/")
    api_key = os.getenv("PAYLINK_API_KEY", "").strip()
    webhook_secret = os.getenv("PAYLINK_WEBHOOK_SECRET", "").strip()

    def db():
        c = sqlite3.connect(db_path, timeout=20)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        return c

    def now():
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    @bp.before_app_request
    def init_tables():
        with db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS mod_products (
                id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                description TEXT DEFAULT '', image_url TEXT DEFAULT '', duration TEXT NOT NULL,
                price_usd REAL NOT NULL DEFAULT 0, price_khr REAL NOT NULL DEFAULT 0,
                install_url TEXT DEFAULT '', active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS mod_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT, product_id INTEGER NOT NULL, duration TEXT NOT NULL,
                license_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'AVAILABLE',
                order_code TEXT DEFAULT '', created_at TEXT NOT NULL, assigned_at TEXT DEFAULT '',
                FOREIGN KEY(product_id) REFERENCES mod_products(id))""")
            c.execute("""CREATE TABLE IF NOT EXISTS mod_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT, order_code TEXT UNIQUE NOT NULL, product_id INTEGER NOT NULL,
                product_name TEXT NOT NULL, duration TEXT NOT NULL, customer_name TEXT NOT NULL,
                contact TEXT NOT NULL, currency TEXT NOT NULL, amount REAL NOT NULL,
                payment_status TEXT NOT NULL DEFAULT 'PENDING', order_status TEXT NOT NULL DEFAULT 'WAITING_PAYMENT',
                tran_id TEXT DEFAULT '', qr_string TEXT DEFAULT '', deep_link TEXT DEFAULT '',
                license_key TEXT DEFAULT '', install_url TEXT DEFAULT '', created_at TEXT NOT NULL, paid_at TEXT DEFAULT '',
                FOREIGN KEY(product_id) REFERENCES mod_products(id))""")
            c.execute("CREATE TABLE IF NOT EXISTS mod_payment_events(event_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, payload TEXT NOT NULL)")

    def admin_guard():
        if not session.get("admin_logged_in"):
            return redirect(url_for("admin_login"))
        return None

    def gateway(path, data=None, idem=None, method="POST"):
        """Use the same v2 API contract as the user's successful apisara test."""
        if not api_key:
            raise RuntimeError("Paylink API Key មិនទាន់បានកំណត់នៅ Render Environment Variables ទេ។")
        headers = {"x-api-key": api_key, "Accept": "application/json"}
        url = api_base + path
        body = None
        if method.upper() == "GET":
            if data:
                url += "?" + urllib.parse.urlencode(data)
        else:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data or {}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                obj = json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            current_app.logger.warning("Paylink HTTP error status=%s endpoint=%s method=%s", exc.code, path, method)
            raise RuntimeError("Paylink បានបដិសេធសំណើ (HTTP %s)។" % exc.code)
        except (urllib.error.URLError, ValueError) as exc:
            current_app.logger.warning("Paylink request failed endpoint=%s error=%s", path, type(exc).__name__)
            raise RuntimeError("Payment gateway មិនអាចដំណើរការបានទេ។")
        if not isinstance(obj, dict):
            raise RuntimeError("Payment gateway response មិនត្រឹមត្រូវ។")
        return obj

    def paid_order(code, payment):
        from decimal import Decimal, InvalidOperation
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            order = c.execute("SELECT * FROM mod_orders WHERE order_code=?", (code,)).fetchone()
            if not order:
                c.rollback()
                return jsonify(ok=False), 404
            if order["payment_status"] != "PAID":
                payment_tran_id = str(payment.get("tranId") or payment.get("transactionId") or "")
                if not payment_tran_id or payment_tran_id != str(order["tran_id"]):
                    c.rollback()
                    return jsonify(ok=False, error="transaction_mismatch"), 400
                try:
                    if payment.get("amount") is None or payment.get("currency") is None:
                        raise InvalidOperation()
                    quantum = Decimal("1") if order["currency"] == "KHR" else Decimal("0.01")
                    amount = Decimal(str(payment.get("amount"))).quantize(quantum)
                    expected = Decimal(str(order["amount"])).quantize(quantum)
                except (InvalidOperation, TypeError, ValueError):
                    c.rollback()
                    return jsonify(ok=False, error="amount_mismatch"), 400
                currency = str(payment.get("currency")).upper()
                if amount != expected or currency != order["currency"]:
                    c.rollback()
                    return jsonify(ok=False, error="amount_mismatch"), 400
                key = c.execute("SELECT * FROM mod_keys WHERE product_id=? AND duration=? AND status='AVAILABLE' ORDER BY id LIMIT 1",
                                (order["product_id"], order["duration"])).fetchone()
                if not key:
                    c.rollback()
                    current_app.logger.error("Paid MOD order %s has no available key", code)
                    return jsonify(ok=False, error="no_key_stock"), 409
                c.execute("UPDATE mod_keys SET status='ASSIGNED',order_code=?,assigned_at=? WHERE id=? AND status='AVAILABLE'",
                          (code, now(), key["id"]))
                c.execute("UPDATE mod_orders SET payment_status='PAID',order_status='DELIVERED',license_key=?,paid_at=? WHERE order_code=?",
                          (key["license_key"], now(), code))
            c.commit()
            final = c.execute("SELECT * FROM mod_orders WHERE order_code=?", (code,)).fetchone()
        try:
            telegram_notify("💳 <b>MOD PAYMENT RECEIVED</b>\n"
                f"Order: <code>{final['order_code']}</code>\nProduct: {final['product_name']}\n"
                f"Duration: {final['duration']}\nAmount: {final['amount']} {final['currency']}\n"
                f"Customer: {final['customer_name']}\nContact: {final['contact']}\nKey: <code>{final['license_key']}</code>")
        except Exception:
            current_app.logger.exception("MOD Telegram notification failed")
        return jsonify(ok=True, paid=True, redirect=url_for("mod_store.mod_success", code=code))

    @bp.get("/mods")
    def catalog():
        with db() as c:
            rows = c.execute("""SELECT p.* FROM mod_products p WHERE p.active=1
                AND p.id=(SELECT MAX(p2.id) FROM mod_products p2
                    WHERE p2.active=1 AND lower(trim(p2.name))=lower(trim(p.name)))
                ORDER BY p.id DESC""").fetchall()
            products = []
            for row in rows:
                stock = c.execute("""SELECT COUNT(*) FROM mod_keys k
                    JOIN mod_products v ON v.id=k.product_id
                    WHERE lower(trim(v.name))=lower(trim(?)) AND v.active=1
                    AND k.duration=v.duration AND k.status='AVAILABLE'""",
                    (row["name"],)).fetchone()[0]
                item = dict(row)
                item["stock"] = stock
                products.append(item)
        return render_template("mods.html", products=products)

    @bp.get("/mods/product/<int:product_id>")
    def product_detail(product_id):
        with db() as c:
            product = c.execute("SELECT * FROM mod_products WHERE id=? AND active=1", (product_id,)).fetchone()
            if not product: abort(404)
            variants = c.execute("""SELECT p.*,(SELECT COUNT(*) FROM mod_keys k
                WHERE k.product_id=p.id AND k.duration=p.duration AND k.status='AVAILABLE') stock
                FROM mod_products p WHERE p.active=1 AND lower(trim(p.name))=lower(trim(?))
                ORDER BY p.id ASC""", (product["name"],)).fetchall()
        return render_template("mod_product.html", product=product, variants=variants)

    @bp.get("/mods/item/<int:product_id>")
    def duration_detail(product_id):
        with db() as c:
            product = c.execute("""SELECT p.*,(SELECT COUNT(*) FROM mod_keys k
                WHERE k.product_id=p.id AND k.duration=p.duration AND k.status='AVAILABLE') stock
                FROM mod_products p WHERE p.id=? AND p.active=1""", (product_id,)).fetchone()
        if not product: abort(404)
        return render_template("mod_item.html", product=product)

    @bp.post("/mods/buy/<int:product_id>")
    def buy(product_id):
        name = request.form.get("customer_name", "").strip()[:80]
        contact = request.form.get("contact", "").strip()[:100]
        currency = request.form.get("currency", "USD").upper()
        if not name or not contact or currency not in ("USD", "KHR"):
            flash("សូមបំពេញព័ត៌មានអតិថិជនឱ្យបានត្រឹមត្រូវ។", "error")
            return redirect(url_for("mod_store.duration_detail", product_id=product_id))
        with db() as c:
            p = c.execute("SELECT * FROM mod_products WHERE id=? AND active=1", (product_id,)).fetchone()
            if not p: abort(404)
            price = float(p["price_usd"] if currency == "USD" else p["price_khr"])
            stock = c.execute("SELECT COUNT(*) FROM mod_keys WHERE product_id=? AND duration=? AND status='AVAILABLE'",
                               (product_id, p["duration"])).fetchone()[0]
            if price <= 0 or stock < 1:
                flash("ផលិតផលមិនទាន់កំណត់តម្លៃ ឬ Key អស់ស្តុក។", "error")
                return redirect(url_for("mod_store.duration_detail", product_id=product_id))
            code = "MOD-" + secrets.token_hex(4).upper()
            c.execute("""INSERT INTO mod_orders(order_code,product_id,product_name,duration,customer_name,contact,
                currency,amount,install_url,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (code, product_id, p["name"], p["duration"], name, contact, currency, price, p["install_url"], now()))
        try:
            telegram_notify("🛒 NEW MOD ORDER\\nOrder: " + code + "\\nProduct: " + p["name"] +
                "\\nDuration: " + p["duration"] + "\\nAmount: " + str(price) + " " + currency +
                "\\nCustomer: " + name + "\\nContact: " + contact)
        except Exception:
            current_app.logger.exception("MOD new-order Telegram notification failed")
        try:
            pay = gateway("/api/v2/payment/generate-qr", {
                "amount": round(price) if currency == "KHR" else round(price, 2),
                "currency": currency,
                "billNumber": code,
                "description": "SARAH SERVICE MOD - " + p["name"]
            })
            if pay.get("success") is False or not (pay.get("tranId") or pay.get("transactionId")) or not pay.get("qrString"):
                raise RuntimeError("Payment gateway មិនបានផ្ញើ QR code ឬ Transaction ID ត្រឹមត្រូវ។")
            with db() as c:
                c.execute("UPDATE mod_orders SET tran_id=?,qr_string=?,deep_link=? WHERE order_code=?",
                          (str(pay.get("tranId") or ""), str(pay.get("qrString") or ""),
                           str(pay.get("deepLink") or ""), code))
        except Exception as exc:
            with db() as c: c.execute("UPDATE mod_orders SET payment_status='PAYMENT_ERROR' WHERE order_code=?", (code,))
            flash(str(exc), "error")
            return redirect(url_for("mod_store.duration_detail", product_id=product_id))
        return render_template("mod_payment.html", order={"order_code":code,"product_name":p["name"],
            "duration":p["duration"],"currency":currency,"amount":price,"qr_string":pay["qrString"],
            "deep_link":pay.get("deepLink") or ""})

    @bp.get("/mods/qr/<code>.png")
    def qr_image(code):
        with db() as c:
            order = c.execute("SELECT qr_string FROM mod_orders WHERE order_code=?", (code,)).fetchone()
        if not order or not order["qr_string"]:
            abort(404)
        import qrcode
        image = qrcode.make(order["qr_string"])
        output = io.BytesIO()
        image.save(output, format="PNG")
        output.seek(0)
        return send_file(output, mimetype="image/png", max_age=0)

    @bp.get("/mods/status/<code>")
    def payment_status(code):
        with db() as c: order = c.execute("SELECT * FROM mod_orders WHERE order_code=?", (code,)).fetchone()
        if not order: return jsonify(ok=False), 404
        if order["payment_status"] == "PAID":
            return jsonify(ok=True, paid=True, redirect=url_for("mod_store.mod_success", code=code))
        if not order["tran_id"]: return jsonify(ok=True, paid=False)
        try:
            # Match apisara's tested v2 status-check contract.
            result = gateway("/api/v2/payment/check", {"tranId": order["tran_id"]}, method="GET")
        except Exception:
            return jsonify(ok=True, paid=False)
        if str(result.get("status") or result.get("orderStatus") or result.get("paymentStatus") or "").upper() in ("PAID", "SUCCESS", "COMPLETED", "SETTLED", "APPROVED"):
            # The tested status endpoint may return only a status. It was queried
            # with this exact stored transaction ID; retain strict checks whenever
            # the provider supplies amount/currency fields.
            result.setdefault("tranId", order["tran_id"])
            result.setdefault("amount", order["amount"])
            result.setdefault("currency", order["currency"])
            return paid_order(code, result)
        return jsonify(ok=True, paid=False)

    @bp.get("/mods/success/<code>")
    def mod_success(code):
        with db() as c: order = c.execute("SELECT * FROM mod_orders WHERE order_code=?", (code,)).fetchone()
        if not order: abort(404)
        if order["payment_status"] != "PAID": return redirect(url_for("mod_store.catalog"))
        return render_template("mod_success.html", order=order)

    @bp.get("/mods/admin")
    def admin():
        denied = admin_guard()
        if denied: return denied
        with db() as c:
            products = c.execute("""SELECT p.*,(SELECT COUNT(*) FROM mod_keys k WHERE k.product_id=p.id
                AND k.duration=p.duration AND k.status='AVAILABLE') stock FROM mod_products p ORDER BY p.id DESC""").fetchall()
            orders = c.execute("SELECT * FROM mod_orders ORDER BY id DESC LIMIT 100").fetchall()
        return render_template("admin_mods.html", products=products, orders=orders)

    @bp.post("/mods/admin/products")
    def add_product():
        denied = admin_guard()
        if denied: return denied
        csrf_check()
        import re
        name=request.form.get("name","").strip()[:100]; duration=request.form.get("duration","").strip()[:80]
        description=request.form.get("description","").strip()[:500]; image=request.form.get("image_url","").strip()[:500]
        install=request.form.get("install_url","").strip()[:500]
        try:
            usd=float(request.form.get("price_usd","0")); khr=float(request.form.get("price_khr","0"))
            if not name or not duration or usd<0 or khr<0: raise ValueError()
            slug=re.sub(r"[^a-z0-9]+","-",name.lower()).strip("-")+"-"+secrets.token_hex(2)
            with db() as c:
                c.execute("""INSERT INTO mod_products(slug,name,description,image_url,duration,price_usd,price_khr,install_url,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",(slug,name,description,image,duration,usd,khr,install,now()))
            flash("បានបន្ថែម MOD ថ្មី។","success")
        except (ValueError, sqlite3.IntegrityError): flash("ព័ត៌មានផលិតផលមិនត្រឹមត្រូវ។","error")
        return redirect(url_for("mod_store.admin"))

    @bp.post("/mods/admin/products/<int:pid>")
    def update_product(pid):
        denied=admin_guard()
        if denied: return denied
        csrf_check()
        try:
            name=request.form.get("name","").strip()[:100]; duration=request.form.get("duration","").strip()[:80]
            description=request.form.get("description","").strip()[:500]; image=request.form.get("image_url","").strip()[:500]
            install=request.form.get("install_url","").strip()[:500]
            usd=float(request.form.get("price_usd","0")); khr=float(request.form.get("price_khr","0"))
            active=1 if request.form.get("active")=="1" else 0
            if not name or not duration or usd<0 or khr<0: raise ValueError()
            with db() as c:
                c.execute("""UPDATE mod_products SET name=?,duration=?,description=?,image_url=?,install_url=?,
                    price_usd=?,price_khr=?,active=? WHERE id=?""",(name,duration,description,image,install,usd,khr,active,pid))
            flash("បានកែប្រែផលិតផល។","success")
        except ValueError: flash("ព័ត៌មានមិនត្រឹមត្រូវ។","error")
        return redirect(url_for("mod_store.admin"))

    @bp.post("/mods/admin/products/<int:pid>/keys")
    def add_keys(pid):
        denied=admin_guard()
        if denied: return denied
        csrf_check()
        duration=request.form.get("duration","").strip()[:80]
        keys=list(dict.fromkeys(x.strip() for x in request.form.get("keys","").splitlines() if x.strip()))
        added=0
        with db() as c:
            if not c.execute("SELECT id FROM mod_products WHERE id=?",(pid,)).fetchone(): abort(404)
            for key in keys:
                try:
                    c.execute("INSERT INTO mod_keys(product_id,duration,license_key,created_at) VALUES(?,?,?,?)",
                              (pid,duration,key[:300],now())); added+=1
                except sqlite3.IntegrityError: pass
        flash(f"បានបញ្ចូល Key ថ្មី {added}។ Key ស្ទួនត្រូវបានរំលង។","success")
        return redirect(url_for("mod_store.admin"))

    @bp.post("/mods/admin/products/<int:pid>/disable")
    def disable_product(pid):
        denied=admin_guard()
        if denied: return denied
        csrf_check()
        with db() as c: c.execute("UPDATE mod_products SET active=0 WHERE id=?",(pid,))
        flash("បានបិទផលិតផល។","success")
        return redirect(url_for("mod_store.admin"))

    @bp.post("/mods/webhook")
    def webhook():
        raw=request.get_data(cache=False,as_text=False)
        if len(raw)>32768: return jsonify(ok=False),413
        if not webhook_secret: return jsonify(ok=False),503
        signature=(request.headers.get("X-Signature") or request.headers.get("X-Paylink-Signature") or request.headers.get("X-Webhook-Signature") or "").strip()
        signature=signature.removeprefix("sha256=").strip()
        expected=hmac.new(webhook_secret.encode(),raw,hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected,signature): return jsonify(ok=False),401
        try: event=json.loads(raw.decode())
        except (UnicodeDecodeError,ValueError): return jsonify(ok=False),400
        if not isinstance(event,dict): return jsonify(ok=False),400
        data=event.get("data") if isinstance(event.get("data"),dict) else {}
        payment=data.get("payment") if isinstance(data.get("payment"),dict) else data
        if not payment: payment=event
        code=str(event.get("orderId") or event.get("order_id") or data.get("orderId") or data.get("order_id") or payment.get("orderId") or payment.get("order_id") or "")
        status=str(event.get("status") or event.get("event") or payment.get("status") or payment.get("orderStatus") or "").upper()
        event_id=str(event.get("id") or event.get("eventId") or event.get("event_id") or (str(payment.get("tranId") or payment.get("transactionId") or "")+"-"+status))
        if not event_id or not code: return jsonify(ok=False),400
        if status in ("PAID","PAYMENT.PAID","PAYMENT_COMPLETED","PAYMENT.COMPLETED") or "PAID" in status or "SUCCESS" in status:
            result = paid_order(code,payment)
            if isinstance(result, tuple) and len(result) > 1 and result[1] >= 400:
                return result
        with db() as c:
            try: c.execute("INSERT INTO mod_payment_events VALUES(?,?,?)",(event_id,now(),raw.decode()))
            except sqlite3.IntegrityError: return jsonify(ok=True,duplicate=True)
        return jsonify(ok=True)

    app.register_blueprint(bp)
