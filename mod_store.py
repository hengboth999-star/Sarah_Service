import os, sqlite3, secrets, json, hmac, hashlib, urllib.request, urllib.error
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

    def gateway(path, data, idem=None):
        if not api_key:
            raise RuntimeError("Paylink API មិនទាន់បានកំណត់នៅ Render Environment Variables ទេ។")
        headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem
        req = urllib.request.Request(api_base + path, data=json.dumps(data).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                obj = json.loads(res.read().decode())
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError) as exc:
            current_app.logger.error("Paylink gateway error: %s", exc)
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
                try:
                    if payment.get("amount") is None or payment.get("currency") is None:
                        raise InvalidOperation()
                    amount = Decimal(str(payment.get("amount"))).quantize(Decimal("0.01"))
                    expected = Decimal(str(order["amount"])).quantize(Decimal("0.01"))
                except (InvalidOperation, TypeError):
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

    def brand_slug(name):
        import re
        return re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-") or "mod"

    @bp.app_context_processor
    def inject_mod_catalog_count():
        try:
            with db() as c:
                count = c.execute("SELECT COUNT(DISTINCT name) FROM mod_products WHERE active=1").fetchone()[0]
            return {"mod_brand_count": count}
        except Exception:
            return {"mod_brand_count": 0}

    @bp.get("/mods")
    def catalog():
        with db() as c:
            rows = c.execute("""SELECT p.name,MAX(p.description) description,MAX(p.image_url) image_url,
                COUNT(p.id) duration_count,
                SUM((SELECT COUNT(*) FROM mod_keys k WHERE k.product_id=p.id
                    AND k.duration=p.duration AND k.status='AVAILABLE')) stock
                FROM mod_products p WHERE p.active=1 GROUP BY p.name ORDER BY MIN(p.id) DESC""").fetchall()
        brands = []
        used = {}
        for row in rows:
            item = dict(row)
            base = brand_slug(item["name"])
            used[base] = used.get(base, 0) + 1
            item["brand_slug"] = base if used[base] == 1 else base + "-" + str(used[base])
            brands.append(item)
        return render_template("mods.html", brands=brands)

    @bp.get("/mods/brand/<brand_slug>")
    def brand_detail(brand_slug):
        with db() as c:
            rows = c.execute("""SELECT p.*,(SELECT COUNT(*) FROM mod_keys k WHERE k.product_id=p.id
                AND k.duration=p.duration AND k.status='AVAILABLE') stock
                FROM mod_products p WHERE p.active=1 ORDER BY p.id""").fetchall()
        names = sorted({p["name"] for p in rows},
            key=lambda n: max((p["id"] for p in rows if p["name"] == n), default=0), reverse=True)
        used = {}
        selected_name = None
        for name in names:
            base = brand_slug(name)
            used[base] = used.get(base, 0) + 1
            candidate = base if used[base] == 1 else base + "-" + str(used[base])
            if candidate == brand_slug:
                selected_name = name
                break
        matches = [dict(p) for p in rows if selected_name and p["name"] == selected_name]
        if not matches:
            abort(404)
        return render_template("mod_durations.html", brand_name=matches[0]["name"],
            description=matches[0]["description"], image_url=matches[0]["image_url"], products=matches)

    @bp.get("/mods/product/<int:product_id>")
    def product_detail(product_id):
        with db() as c:
            p = c.execute("""SELECT p.*,(SELECT COUNT(*) FROM mod_keys k WHERE k.product_id=p.id
                AND k.duration=p.duration AND k.status='AVAILABLE') stock
                FROM mod_products p WHERE p.id=? AND p.active=1""", (product_id,)).fetchone()
        if not p:
            abort(404)
        return render_template("mod_product.html", product=p)

    @bp.post("/mods/buy/<int:product_id>")
    def buy(product_id):
        name = request.form.get("customer_name", "").strip()[:80]
        contact = request.form.get("contact", "").strip()[:100]
        currency = request.form.get("currency", "USD").upper()
        if not name or not contact or currency not in ("USD", "KHR"):
            flash("សូមបំពេញព័ត៌មានអតិថិជនឱ្យបានត្រឹមត្រូវ។", "error")
            return redirect(url_for("mod_store.product_detail", product_id=product_id))
        with db() as c:
            p = c.execute("SELECT * FROM mod_products WHERE id=? AND active=1", (product_id,)).fetchone()
            if not p: abort(404)
            price = float(p["price_usd"] if currency == "USD" else p["price_khr"])
            stock = c.execute("SELECT COUNT(*) FROM mod_keys WHERE product_id=? AND duration=? AND status='AVAILABLE'",
                               (product_id, p["duration"])).fetchone()[0]
            if price <= 0 or stock < 1:
                flash("ផលិតផលមិនទាន់កំណត់តម្លៃ ឬ Key អស់ស្តុក។", "error")
                return redirect(url_for("mod_store.product_detail", product_id=product_id))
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
            pay = gateway("/api/payment/generate-qr", {"amount": round(price) if currency == "KHR" else round(price, 2), "currency": currency, "orderId": code}, code)
            if pay.get("success") is not True or not pay.get("qrString"):
                raise RuntimeError("Payment gateway មិនបានផ្ញើ QR code ត្រឹមត្រូវ។")
            with db() as c:
                c.execute("UPDATE mod_orders SET tran_id=?,qr_string=?,deep_link=? WHERE order_code=?",
                          (str(pay.get("tranId") or ""), str(pay.get("qrString") or ""),
                           str(pay.get("deepLink") or ""), code))
        except Exception as exc:
            with db() as c: c.execute("UPDATE mod_orders SET payment_status='PAYMENT_ERROR' WHERE order_code=?", (code,))
            flash(str(exc), "error")
            return redirect(url_for("mod_store.product_detail", product_id=product_id))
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
            result = gateway("/api/payment/check", {"tranId":order["tran_id"],"orderId":code})
        except Exception:
            return jsonify(ok=True, paid=False)
        if str(result.get("status") or result.get("paymentStatus") or "").upper() == "PAID":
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
        signature=request.headers.get("X-Signature","").strip()
        expected=hmac.new(webhook_secret.encode(),raw,hashlib.sha256).hexdigest()
        if not signature or not hmac.compare_digest(expected,signature): return jsonify(ok=False),401
        try: event=json.loads(raw.decode())
        except (UnicodeDecodeError,ValueError): return jsonify(ok=False),400
        event_id=str(event.get("id") or ""); code=str(event.get("orderId") or event.get("order_id") or "")
        if not event_id or not code: return jsonify(ok=False),400
        with db() as c:
            try: c.execute("INSERT INTO mod_payment_events VALUES(?,?,?)",(event_id,now(),raw.decode()))
            except sqlite3.IntegrityError: return jsonify(ok=True,duplicate=True)
        if str(event.get("status") or "").upper()=="PAID": return paid_order(code,event)
        return jsonify(ok=True)

    app.register_blueprint(bp)
