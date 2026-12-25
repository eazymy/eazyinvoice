"""Check the web version against the desktop app.

Starts eazy_invoice.py and the built web version (php -S), sends both the same requests and compares every answer:
totals, numbering, statuses, reports, messages in three languages, previews, CSV files and backups.

Usage:  python build-tools/build_web.py && python build-tools/test_web.py
MySQL:  set EAZY_TEST_MYSQL=host|database|user|password to run the same checks on MySQL / MariaDB too (uses a random table prefix;
        the tables of a sample Crater are made in the same database: never use a database with a real Crater).
        Several servers: separate them with a space.
"""
import base64
import contextlib
import csv
import http.cookiejar
import io
import json
import os
import random
import re
import shutil
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
tmp = tempfile.mkdtemp(prefix="ez-test-")
procs, failures, checks = [], [], 0
PASSWORD = "correct horse"
LOGO = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    def __init__(self, name, base, web):
        self.name, self.base, self.web = name, base, web
        self.jar = http.cookiejar.CookieJar()
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar)).open

    def raw(self, method, path, data=None, headers=None):
        h = {"X-Eazy": "1", "Content-Type": "application/json", **(headers or {})}
        url = self.base + path
        if self.web:
            url = self.base + "/?r=" + path.replace("?", "&", 1)
            if method in ("PUT", "DELETE"):
                h["X-Eazy-Method"], method = method, "POST"
        if data is None and method == "POST":
            data = b""
        try:
            with self.open(urllib.request.Request(url, data=data, headers=h, method=method), timeout=60) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def __call__(self, method, path, body=None):
        code, data, _ = self.raw(method, path, None if body is None else json.dumps(body).encode())
        try:
            return code, json.loads(data)
        except ValueError:
            return code, data.decode("utf-8", "replace")[:3000]


def ok(cond, what):
    global checks
    checks += 1
    if not cond:
        failures.append(what)
        print("  FAIL", what)


def clean(x):
    """Leave out what is meant to differ (times, passwords, texts about the place of storage)."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items() if k not in ("created_at", "updated_at", "sent_at", "can_self_update", "db_path", "username", "has_password", "storage")}
    if isinstance(x, list):
        return [clean(v) for v in x]
    return round(x, 9) if isinstance(x, float) else x


def diff(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k} only in {'desktop' if k in a else 'web'}"
            if d := diff(a[k], b[k], f"{path}.{k}"):
                return d
        return ""
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{path} has {len(a)} / {len(b)} entries"
        return next((d for i, (x, y) in enumerate(zip(a, b)) if (d := diff(x, y, f"{path}[{i}]"))), "")
    return "" if a == b else f"{path}: {str(a)[:300]!r} != {str(b)[:300]!r}"


def start(cmd, port, cwd=None, env=None):
    log = open(os.path.join(tmp, f"{port}.log"), "wb")
    procs.append(subprocess.Popen(cmd, stdout=log, stderr=log, cwd=cwd, env=env))
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.3).close()
            return
        except OSError:
            time.sleep(0.1)
    sys.exit(f"{cmd[0]} did not start")


def start_desktop():
    port = free_port()
    start([sys.executable, os.path.join(root, "eazy_invoice.py"), "--no-browser", "--port", str(port), "--data-dir", os.path.join(tmp, f"desk{port}")], port)
    return Client("desktop", f"http://127.0.0.1:{port}", False)


def start_web(name, mysql=None):
    """Install in a subfolder, like a normal upload, through the real set-up page."""
    port = free_port()
    top = os.path.join(tmp, name)
    shutil.copytree(os.path.join(root, "dist", "web", "eazy-invoice"), os.path.join(top, "invoice"))
    start(["php", "-S", f"127.0.0.1:{port}", "-t", top], port)
    c = Client(name, f"http://127.0.0.1:{port}/invoice", True)
    c.dir = os.path.join(top, "invoice")
    form = {"password": "short", "lang": "en", "tz": os.environ.get("TZ") or "UTC", "driver": "sqlite"}
    if mysql:
        form.update(zip(("host", "name", "user", "pass"), mysql), driver="mysql", prefix=f"t{random.randrange(10**6)}_")
    post = lambda f: c.raw("POST", "", urllib.parse.urlencode(f).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    c.web = False
    ok(b"no spaces" in post({**form, "password": PASSWORD, "username": "a b"})[1], f"{name}: username with a space refused")
    ok(b"at least 8" in post(form)[1] and not os.path.exists(c.dir + "/data/config.php"), f"{name}: short password refused")
    code, page, _ = post({**form, "password": PASSWORD, "username": "Boss.陈"})
    c.web = True
    ok(code == 200 and b"EZ_WEB=1" in page, f"{name}: set-up page")
    return c


def compare(both, method, path, body=None):
    res = [c(method, path, body) for c in both]
    a, b = (([code, clean(x)]) for code, x in res)
    d = diff(a, b)
    ok(not d, f"{both[1].name}: {method} {path} {d}")
    return res[1][1]


def scenario(desk, web):
    rnd = random.Random(7)
    both = (desk, web)
    go = lambda *a: compare(both, *a)
    go("POST", "/api/onboard", {"company_name": " "})
    go("POST", "/api/onboard", {"company_name": "Kedai Maju & Söhne", "company_address": "12, Jalan 1\n50000 KL", "company_phone": "012-345 6789",
                                "company_email": "hi@example.com", "logo": LOGO, "payment_info": "Maybank 1234", "doc_style": "bold"})
    go("POST", "/api/onboard", {"company_name": "Again"})
    for i, n in enumerate(("Ali bin Abu", "陈大文", "beta <b>Sdn Bhd</b>", "Zed'; DROP TABLE x;--")):
        go("POST", "/api/customers", {"name": n, "company": n if i % 2 else "Co", "phone": "012-1", "email": f"c{i}@example.com", "address": "a\nb", "tax_id": "C1", "id_type": "BRN"})
    go("POST", "/api/customers", {"name": ""})
    go("PUT", "/api/customers/1", {"name": "Ali", "id_no": "123"})
    go("POST", "/api/products", {"name": "Item", "price": 1050.4, "unit": "pcs", "class_code": "00312345678"})
    go("PUT", "/api/products/1", {"name": "Item 2", "price": -5})
    go("GET", "/api/products")

    def doc(n, **kw):
        day = lambda a, b: time.strftime("%Y-%m-%d", time.localtime(time.time() + 86400 * rnd.randint(a, b)))
        items = [{"description": rnd.choice(["Tea", "tea", "清洁服务", "Cleaning"]), "details": rnd.choice(["", "two\nlines"]), "qty": rnd.choice([1, 2.5, 0.333, 3, 1.005, 12.3456789]),
                  "unit_price": rnd.randint(1, 99999)} for _ in range(rnd.randint(1, 5))]
        return {"number": n, "customer_id": rnd.randint(1, 4), "issue_date": day(-70, 0), "due_date": day(-40, 20), "valid_until": day(-5, 20), "items": items,
                "discount_type": rnd.choice(["percent", "fixed"]), "discount_value": rnd.choice([0, 5, 12.5, 33.33, 250]), "tax_label": "SST", "tax_rate": rnd.choice([0, 6, 8, 7.25]),
                "notes": "Thanks", "terms": rnd.choice(["", "30 days"]), "status": rnd.choice(["draft", "sent"]), **kw}

    for i in range(1, 26):
        go("GET", "/api/next-number")
        go("POST", "/api/invoices", doc(f"INV-{i:04}"))
    go("POST", "/api/invoices", doc("INV-0001"))
    go("POST", "/api/invoices", doc("INV-0100", payment_info="Cash only"))
    r = go("POST", "/api/invoices", doc("inv-0100"))  # only the capitals differ: the same number
    ok("already used" in str(r), f"{web.name}: inv-0100 is refused when INV-0100 exists {r}")
    r = go("PUT", "/api/invoices/3", doc("inv-0004"))
    ok("already used" in str(r), f"{web.name}: changing a number to one in use")
    go("POST", "/api/invoices", doc("inv-0101"))
    ok(go("GET", "/api/next-number")["number"] == "INV-0102", f"{web.name}: the next number skips inv-0101")
    go("GET", "/api/next-number")
    today = time.strftime("%Y-%m-%d")
    go("POST", "/api/invoices", doc("CASE-1", issue_date=today, status="sent", items=[{"description": d, "qty": 1, "unit_price": 9 * 10**7 + i} for i, d in enumerate(("tea", "Tea", "TEA", "茶", "🍵", "🍕"))]))
    go("GET", f"/api/reports?from={today}&to={today}")
    for bad in ({"number": ""}, {"customer_id": 99}, {"items": []}, {"items": [{"description": "", "unit_price": 5}]}, {"issue_date": "2026-02-31"}):
        go("POST", "/api/invoices", {**doc("X1"), **bad})
    go("PUT", "/api/invoices/3", doc("INV-0003", status="sent"))
    go("PUT", "/api/invoices/999", doc("INV-0999"))
    for i in range(1, 9):
        go("POST", "/api/quotes", doc(f"QT-{i:04}"))
    ok("already used" in str(go("POST", "/api/quotes", doc("qt-0001"))), f"{web.name}: qt-0001 is refused")
    go("PUT", "/api/quotes/2", doc("QT-0002", status="sent"))
    for i, st in ((3, "accepted"), (4, "declined"), (5, "draft"), (6, "bad")):
        go("POST", f"/api/quotes/{i}/status", {"status": st})
    go("POST", "/api/quotes/1/convert")
    go("POST", "/api/quotes/1/convert")
    go("POST", "/api/quotes/1/duplicate")
    go("POST", "/api/quotes/7/shared")
    go("GET", "/api/next-number?kind=quote")
    for i in range(1, 27):
        for _ in range(rnd.randint(0, 2)):
            go("POST", f"/api/invoices/{i}/payments", {"amount": rnd.choice([100, 5000, 10**7]), "date": time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * rnd.randint(0, 60))),
                                                       "method": rnd.choice(["Cash", "DuitNow", ""]), "note": "ref"})
    go("POST", "/api/invoices/1/payments", {"amount": 0})
    go("DELETE", "/api/payments/2")
    go("DELETE", "/api/payments/2")
    go("POST", "/api/invoices/5/status", {"status": "void"})
    go("POST", "/api/invoices/5/payments", {"amount": 5})
    go("POST", "/api/invoices/6/duplicate")
    go("POST", "/api/invoices/8/shared")
    go("DELETE", "/api/invoices/9")
    go("DELETE", "/api/customers/1")
    for p in ("dashboard", "customers", "invoices", "invoices?customer=2", "quotes", "quotes?customer=2", "invoices/9", "reports?from=2026-01-01&to=2026-12-31",
              "reports?from=x", "nothing", "companies"):
        if p != "companies":
            go("GET", "/api/" + p)
    d30, d5 = (time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * n)) for n in (45, 3))
    go("GET", f"/api/reports?from={d30}&to={d5}")
    go("PUT", "/api/settings", {"einvoice_enabled": "1", "company_msic": "47711", "nonsense": "1", "password_hash": "x"})
    go("POST", "/api/guide", {"dismissed": True})
    pays = [p["id"] for i in range(1, 27) for p in (web("GET", f"/api/invoices/{i}")[1].get("payments") or [])]
    ok(len(pays) > 5, "some payments")
    for lang in ("en", "ms", "zh"):
        go("PUT", "/api/settings", {"doc_lang": lang})
        for i in range(1, 28):
            go("GET", f"/api/invoices/{i}")
            go("GET", f"/api/invoices/{i}/share")
            go("GET", f"/api/invoices/{i}/share?remind=1")
            go("GET", f"/doc/invoice/{i}")
        for i in range(1, 10):
            go("GET", f"/api/quotes/{i}")
            go("GET", f"/api/quotes/{i}/share?remind=1")
            go("GET", f"/doc/quote/{i}")
        for i in range(1, 5):
            go("GET", f"/api/customers/{i}/statement/share")
        for i in pays[:6]:
            go("GET", f"/api/payments/{i}/share")
        for path in ("/api/invoices/2/pdf", "/api/invoices/2/do", f"/api/payments/{pays[0]}/receipt", "/api/quotes/2/pdf", "/api/customers/2/statement"):
            code, data, h = web.raw("GET", path)
            dcode, _, dh = desk.raw("GET", path)
            name = lambda x: (re.search(r"filename\*=UTF-8''([^;]+)", x.get("Content-Disposition", "")) or [None, x.get("Content-Disposition")])[1]
            ok(code == dcode and (code != 200 or data[:5] == b"%PDF-" and b"%%EOF" in data[-10:]), f"{web.name}: {path} {code}/{dcode} {data[:200] if code != 200 else ''}")
            ok(code != 200 or name(h) == name(dh), f"{web.name}: file name {name(h)} / {name(dh)}")
    for k in ("invoices", "items", "payments", "customers"):
        num = lambda v: float(v) if re.fullmatch(r"-?\d+(\.\d+)?", v) else v
        a, b = ([[num(v) for v in r] for r in csv.reader(io.StringIO(c.raw("GET", f"/api/export/{k}")[1].decode("utf-8-sig")))] for c in both)
        ok(not (d := diff(a, b)), f"{web.name}: export {k}{d}")
    s = web("GET", "/api/settings")[1]
    ok(not any(k in s for k in ("password_hash", "smtp_pass", "password_salt")), "no secrets in settings")
    d = diff(clean(desk("GET", "/api/settings")[1]), clean(s))
    ok(not d, f"{web.name}: settings {d}")

    # a backup made by one version restores in the other
    snap = lambda c: [clean(c("GET", p)[1]) for p in ("/api/invoices", "/api/customers", "/api/quotes", "/api/dashboard", "/api/invoices/2")]
    before = snap(web)
    code, backup, _ = web.raw("GET", "/api/backup")
    ok(code == 200 and backup[:15] == b"SQLite format 3", f"{web.name}: backup {code} {backup[:200] if code != 200 else ''}")
    _, desk_backup, _ = desk.raw("GET", "/api/backup")
    for c, data in ((desk, backup), (web, desk_backup), (web, backup)):
        c("DELETE", "/api/invoices/2")
        code, out, _ = c.raw("POST", "/api/restore", data)
        ok(code == 200, f"{web.name}: restore into {c.name}: {out[:300]}")
        ok(not (d := diff(before, snap(c))), f"{web.name}: after restore into {c.name}: {d}")
    old = os.path.join(tmp, web.name + "-old.db")  # a backup from before this rule can hold INV-0100 and inv-0100
    with open(old, "wb") as f:
        f.write(backup)
    with contextlib.closing(sqlite3.connect(old)) as db, db:
        db.execute("UPDATE invoices SET number='inv-0100' WHERE number='INV-0003'")
    for c in both:
        ok(c.raw("POST", "/api/restore", open(old, "rb").read())[0] == 200, f"{web.name}: restore old data with inv-0100 into {c.name}")
    ok(go("PUT", "/api/invoices/3", doc("inv-0100", status="sent")).get("number") == "inv-0100", f"{web.name}: it can still be edited")
    ok("already used" in str(go("PUT", "/api/invoices/3", doc("Inv-0100"))), f"{web.name}: but not given another taken number")
    for c in both:
        ok(c.raw("POST", "/api/restore", backup)[0] == 200, f"{web.name}: back to the first backup")
    ok(web.raw("POST", "/api/restore", b"not a database")[0] == 400, "a wrong backup file is refused")
    go("GET", "/api/next-number")

    # companies
    first = web("GET", "/api/companies")[1]["active"]
    second = web("POST", "/api/companies")[1]["id"]
    ok(web("GET", "/api/invoices")[1] == [], f"{web.name}: a new company is empty")
    web("POST", "/api/onboard", {"company_name": "Second"})
    web("POST", "/api/companies/switch", {"id": first})
    ok(len(web("GET", "/api/invoices")[1]) == len(before[0]), f"{web.name}: switching back")
    ok(web("POST", f"/api/companies/{first}/delete", {"name": "wrong"})[0] == 400, "delete needs the name")
    code, r = web("POST", f"/api/companies/{first}/delete", {"name": "Kedai Maju & Söhne"})
    ok(code == 200 and r["active"] == second, f"{web.name}: delete company {r}")
    web("POST", "/api/companies")
    found = web("GET", "/api/found-data")[1]["found"]
    ok(len(found) == 1 and found[0]["invoices"] == len(before[0]), f"{web.name}: deleted company is kept {found}")
    code, r = web("POST", "/api/found-data/import", {"folder": found[0]["folder"]})
    ok(code == 200 and not (d := diff(before, snap(web))), f"{web.name}: bring a company back {r}")
    code, r = web("POST", "/api/reset", {"confirm": "RESET"})
    ok(code == 200 and web("GET", "/api/status")[1]["onboarded"] is False and len(web("GET", "/api/found-data")[1]["found"]) == 2, f"{web.name}: reset {r}")


def crater(desk, web, server):
    """Import a sample Crater database (crater_sample.php) and check every invoice."""
    host, port = (server[0] + ":3306").split(":")[:2]
    db, keep = os.environ.get("EAZY_TEST_CRATER", ""), ["keep"]  # a database made by Crater itself
    if not db:
        db, keep = server[1], []
    r = subprocess.run(["php", os.path.join(root, "build-tools", "crater_sample.php"), f"mysql:host={host};port={port};dbname={db}", server[2], server[3], *keep], capture_output=True, text=True)
    ok(r.stdout.startswith("{"), f"{web.name}: crater sample {r.stdout[:500]} {r.stderr[:500]}")
    want = json.loads(r.stdout)
    env = f"APP_KEY=x\nDB_CONNECTION=mysql\nDB_HOST={host}\nDB_PORT={port}\nDB_DATABASE={db}  # comment\r\nDB_USERNAME={server[2]}\nDB_PASSWORD=\"{server[3]}\"\n"
    web("POST", "/api/companies")
    for bad in ("", "hello", env.replace(f"DB_USERNAME={server[2]}", "DB_USERNAME=nobody"), env.replace("CONNECTION=mysql", "CONNECTION=sqlite")):
        code, r = web("POST", "/api/crater/check", {"env": bad})
        ok(code == 400 and "server" not in r["error"][:30], f"{web.name}: crater, wrong login {code} {r}")
    code, r = web("POST", "/api/crater/check", {"env": env})
    ok(code == 200 and [c["name"] for c in r["companies"]] == ["Movus Test", "Movus Test (USD)", "Second Biz"] and r["into_open"], f"{web.name}: crater check {str(r)[:500]}")
    main_co = r["companies"][0]
    ok(main_co["next"] == f"INV-{want['next'] - 2:06}" and main_co["customers"] == 5 and main_co["quotes"] == 30 and main_co["products"] == 1, f"{web.name}: crater counts {main_co}")
    code, r = web("POST", "/api/crater/import", {"env": env})
    ok(code == 200, f"{web.name}: crater import {str(r)[:500]}")
    main_id = r["companies"][0]["id"]
    ok(r["companies"][0]["renamed"] == ["INV-000002-2"] and r["companies"][0]["unlinked"] == 1 and r["companies"][0]["skipped"]["expenses"] == 1, f"{web.name}: crater report")
    for got, exp in zip(r["companies"], (want["main"], want["usd"], want["second"])):
        ok(got["same"] and not got["check"] and (got["invoices"], got["total"], got["due"]) == (exp["invoices"], exp["total"], exp["due"]), f"{web.name}: crater totals {str(got)[:600]}")
        web("POST", "/api/companies/switch", {"id": got["id"]})
        rows = {i["number"]: i for i in web("GET", "/api/invoices")[1]}
        wrong = [d for d in exp["docs"] if d["number"] != "INV-000002" and (rows[d["number"]]["total"], rows[d["number"]]["balance"]) != (d["total"], d["due"])
                 or rows[d["number"]]["status"] != ("draft" if d["state"] == "draft" else "sent")]
        ok(not wrong, f"{web.name}: crater invoices {wrong[:3]}")
    web("POST", "/api/companies/switch", {"id": r["companies"][1]["id"]})
    s = web("GET", "/api/settings")[1]
    ok((s["currency"], s["currency_symbol"], s["invoice_prefix"], s["number_padding"]) == ("USD", "$", "INV-", "6"), f"{web.name}: crater USD company {s['currency']}")
    web("POST", "/api/companies/switch", {"id": main_id})
    s = web("GET", "/api/settings")[1]
    ok(s["company_address"] == "1, Jalan Ujian\n50000 Kuala Lumpur\nWP\nMalaysia" and s["default_due_days"] == "21" and s["quote_prefix"] == "EST-" and s["next_quote"] == "31", f"{web.name}: crater settings {s}")
    first = next(i for i in web("GET", "/api/invoices")[1] if i["number"] == "INV-000001")
    inv = web("GET", f"/api/invoices/{first['id']}")[1]
    ok(inv["notes"].startswith("Hi 陈记茶室, pay & enjoy A-1\n- one\n- two\nBye") and "PO number: A-1" in inv["notes"] and inv["due_date"] is None
       and inv["customer"]["address"] == "Shop 5\n123 Town" and inv["payments"][0]["method"] == "Bank Transfer" and inv["payments"][0]["note"] == "Thanks", f"{web.name}: crater notes {inv}")
    ok(any("9 Orchard Road\n123 Town\nSingapore" in c["notes"] for c in web("GET", "/api/customers")[1]), f"{web.name}: crater shipping address")
    # opening an old invoice and saving it again keeps its total (at most a rounding cent per line)
    moved = []
    for i in list(rows_all := web("GET", "/api/invoices")[1])[:60]:
        d = web("GET", f"/api/invoices/{i['id']}")[1]
        n = web("PUT", f"/api/invoices/{i['id']}", d)[1]
        if abs(n.get("total", -99) - d["total"]) > max(1, len(d["items"])):
            moved.append((d["number"], d["total"], n))
    ok(rows_all and not moved, f"{web.name}: crater, saving again {str(moved[:2])[:900]}")
    # the Windows app opens it too, with the same pages
    code, backup, _ = web.raw("GET", "/api/backup")
    ok(desk.raw("POST", "/api/restore", backup)[0] == 200, f"{web.name}: crater data into the desktop app")
    for path in ("invoices", "quotes", "customers", "dashboard", "reports?from=2023-01-01&to=2026-12-31", f"invoices/{first['id']}"):
        compare((desk, web), "GET", "/api/" + path)
    for path in [f"/api/invoices/{i['id']}/pdf" for i in rows_all[:12]] + [f"/api/invoices/{first['id']}/pdf"]:
        ok(web.raw("GET", path)[1][:5] == b"%PDF-", f"{web.name}: {path}")
    compare((desk, web), "GET", f"/doc/invoice/{first['id']}")
    # a second import never touches what is here
    code, r = web("POST", "/api/crater/import", {"env": env})
    cos = web("GET", "/api/companies")[1]["companies"]
    ok(code == 200 and all(c["same"] for c in r["companies"]) and main_id not in [c["id"] for c in r["companies"]] and len(cos) == 6, f"{web.name}: crater twice {str(r)[:300]}")


def security(web):
    anon = Client("anon", web.base, True)
    for p in ("/api/dashboard", "/api/settings", "/api/backup", "/doc/invoice/1", "/api/companies", "/api/ping"):
        ok(anon.raw("GET", p)[0] == 401, f"{p} needs a login")
    st = anon("GET", "/api/status")[1]
    ok(set(st) == {"onboarded", "locked", "lang", "accent", "can_reset"} and st["locked"], f"status without login {st}")
    ok(web.raw("POST", "/api/guide", b"{}", {"X-Eazy": ""})[0] == 403, "writes need the X-Eazy header")
    ok(anon.raw("POST", "/api/password-reset", b'{"password":"newpassword"}')[0] == 403, "no reset without the file")
    anon.web = False
    ok(b"EZ_WEB=1" in anon.raw("GET", "/?lang=zh")[1] and b"EZ_WEB=1" in anon.raw("POST", "/", b"password=another1&driver=sqlite", {"Content-Type": "application/x-www-form-urlencoded"})[1],
       "set-up runs only once")
    for f in ("data/config.php", "app/data.php", "app/main.php", "app/setup.php", "app/setup-page.php", "app/api.php"):
        ok(anon.raw("GET", "/" + f)[1] == b"", f"{f} shows nothing")
    anon.web = True
    for u in (None, "", "admin", "eazy-invoice"):
        ok(anon("POST", "/api/login", {"password": PASSWORD, "username": u})[0] == 401, f"wrong username {u}")
    ok(anon("POST", "/api/login", {"password": PASSWORD, "username": " boss.陈 "})[0] == 200 and anon.raw("GET", "/api/ping")[0] == 200, "login")
    ok(web("GET", "/api/settings")[1]["username"] == "Boss.陈", "username in settings")
    ok(web("POST", "/api/username", {"current": "x", "username": "new"})[0] == 400 and web("POST", "/api/username", {"current": PASSWORD, "username": "<b>"})[0] == 400, "username is not changed")
    ok(web("POST", "/api/username", {"current": PASSWORD, "username": "owner@example.com"})[0] == 200 and Client("c", web.base, True)("POST", "/api/login", {"password": PASSWORD, "username": "Owner@example.com"})[0] == 200, "change username")
    cfg = os.path.join(web.dir, "data", "config.php")  # a site from before usernames: admin, and what browsers saved then
    text = open(cfg, encoding="utf-8").read()
    open(cfg, "w", encoding="utf-8").write(text.replace("'username' => 'owner@example.com',", ""))
    time.sleep(2.1)  # PHP may keep the old file for 2 seconds
    old = Client("old", web.base, True)
    ok(old("GET", "/api/status")[1].get("username") == "admin", "an older site shows that it is admin")
    for u in ("admin", "eazy-invoice"):
        ok(old("POST", "/api/login", {"password": PASSWORD, "username": u})[0] == 200, f"an older site logs in as {u}")
    ok(old("POST", "/api/login", {"password": PASSWORD, "username": "x"})[0] == 401, "but not as someone else")
    ok(web("POST", "/api/password", {"current": "x", "new": "another password"})[0] == 400, "changing needs the current password")
    ok(web("POST", "/api/password", {"current": PASSWORD, "new": "short"})[0] == 400, "short new password")
    ok(web("POST", "/api/password", {"current": PASSWORD, "new": "another password"})[0] == 200 and web.raw("GET", "/api/ping")[0] == 200, "change password")
    ok(anon.raw("GET", "/api/ping")[0] == 401, "other browsers are logged out")
    reset = os.path.join(web.dir, "data", "reset-password.txt")
    open(reset, "w").close()
    ok(anon("GET", "/api/status")[1]["can_reset"] and anon("GET", "/api/status")[1]["username"] == "admin" and anon("POST", "/api/password-reset", {"password": "third password"})[0] == 200 and not os.path.exists(reset), "forgotten password")
    ok(web.raw("GET", "/api/ping")[0] == 401, "reset logs the others out")
    anon("POST", "/api/logout")
    ok(anon.raw("GET", "/api/ping")[0] == 401, "log out")
    codes = [anon("POST", "/api/login", {"password": "no", "username": "admin"})[0] for _ in range(12)]
    ok(codes[:10] == [401] * 10 and codes[10:] == [429] * 2, f"login limit {codes}")
    ok(anon("POST", "/api/login", {"password": "third password", "username": "admin"})[0] == 429, "limit also stops the right password")


class MailServer(threading.Thread):
    """A small mail server on this computer (TLS from the start, like port 465) that knows one password."""

    def __init__(self, cert):
        super().__init__(daemon=True)
        self.sock, self.mails, self.logins, self.answer = socket.create_server(("127.0.0.1", 0)), [], [], "535 5.7.8 Authentication failed"
        self.port = self.sock.getsockname()[1]
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert)
        self.start()

    def run(self):
        while True:
            threading.Thread(target=self.serve, args=(self.sock.accept()[0],), daemon=True).start()

    def serve(self, conn):
        try:
            with self.ctx.wrap_socket(conn, server_side=True) as c, c.makefile("rwb") as f:
                def say(x):
                    f.write(x.encode() + b"\r\n")
                    f.flush()
                say("220 test")
                while line := f.readline().decode().strip():
                    cmd = line.upper()
                    if cmd.startswith("EHLO"):
                        say("250-test\r\n250 AUTH PLAIN")
                    elif cmd.startswith("AUTH PLAIN"):
                        word = line.split()[2:]
                        if not word:
                            say("334 ")
                            word = [f.readline().decode().strip()]
                        login = base64.b64decode(word[0]).decode().split("\0")[1:]
                        self.logins.append(login)
                        say("235 ok" if login[1] == "abcdefgh" else self.answer)
                    elif cmd == "DATA":
                        say("354 go")
                        mail = b""
                        while (x := f.readline()) != b".\r\n":
                            mail += x
                        self.mails.append(mail.decode())
                        say("250 ok")
                    else:
                        say("250 ok")
                        if cmd == "QUIT":
                            return
        except OSError:
            pass


def connect_mail(web):
    """The Connect e-mail button, in both versions, with the provider's address replaced by the test server."""
    cert = os.path.join(tmp, "mail.pem")
    if not os.path.exists(cert):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                        "-keyout", cert + ".key", "-out", cert + ".crt"], check=True, capture_output=True)
        with open(cert, "w") as f:
            f.write(open(cert + ".key").read() + open(cert + ".crt").read())
    env = {**os.environ, "SSL_CERT_FILE": cert + ".crt"}
    srv = MailServer(cert)
    dead = free_port()
    port = free_port()
    start([sys.executable, "-c", f"""
import sys; sys.path.insert(0, {root!r}); sys.dont_write_bytecode = True
import smtplib, eazy_invoice as app
app.MAIL_SERVERS['zoho'] = {{'hosts': ['localhost', 'localhost'], 'ports': [{srv.port}]}}
app.MAIL_SERVERS['gmail'] = {{'hosts': ['localhost'], 'ports': [{dead}, {srv.port}]}}
app.MAIL_SERVERS['titan'] = {{'hosts': ['localhost'], 'ports': [{dead}]}}
app.MAIL_SERVERS['microsoft'] = {{'hosts': ['localhost'], 'ports': [{srv.port}]}}
app.MAIL_SERVERS['hostinger'] = {{'hosts': ['127.0.0.1'], 'ports': [{srv.port}]}}
def smtp_connect(host, port, timeout):
    return smtplib.SMTP_SSL(host, port, timeout=timeout, context=app.ssl.create_default_context())
app.smtp_connect = smtp_connect
app.main()
""", "--no-browser", "--port", str(port), "--data-dir", os.path.join(tmp, f"mail{port}")], port, env=env)
    desk = Client("desktop", f"http://127.0.0.1:{port}", False)
    # the web version: a copy of the installed one, with test servers in data.php and "TLS from the start" on every port
    top = os.path.join(tmp, web.name + "-mail")
    shutil.copytree(os.path.dirname(web.dir), top)
    app = os.path.join(top, "invoice", "app")
    data = open(app + "/data.php", encoding="utf-8").read()
    servers = f"""'mail_servers'=>['zoho'=>['hosts'=>['localhost','localhost'],'ports'=>[{srv.port}]],'gmail'=>['hosts'=>['localhost'],'ports'=>[{dead},{srv.port}]],
        'titan'=>['hosts'=>['localhost'],'ports'=>[{dead}]],'microsoft'=>['hosts'=>['localhost'],'ports'=>[{srv.port}]],'hostinger'=>['hosts'=>['127.0.0.1'],'ports'=>[{srv.port}]],'old'=>["""
    ok(data.count("'mail_servers'=>[") == 1, "mail servers in data.php")
    with open(app + "/data.php", "w", encoding="utf-8") as f:
        f.write(data.replace("'mail_servers'=>[", servers).replace("'own'=>['hosts'=>['mail.{domain}','smtp.{domain}','{domain}'],'ports'=>[465,587]]", "'own'=>['hosts'=>[],'ports'=>[]]]", 1))
    mail = open(app + "/mail.php", encoding="utf-8").read()
    ok(mail.count("$port === 465 ? 'ssl' : 'tls'") == 1, "TLS choice in mail.php")
    with open(app + "/mail.php", "w", encoding="utf-8") as f:
        f.write(mail.replace("$port === 465 ? 'ssl' : 'tls'", "'ssl'"))
    port = free_port()
    start(["php", "-S", f"127.0.0.1:{port}", "-t", top], port, env=env)
    copy = Client(web.name + "-mail", f"http://127.0.0.1:{port}/invoice", True)
    code, x = copy("POST", "/api/login", {"password": PASSWORD, "username": "Boss.陈"})
    ok(code == 200, f"log in to the copy {x}")
    for c in (desk, copy):
        go = lambda provider, email="me@shop.my", password="abcd efgh", **k: c("POST", "/api/email/connect", {"provider": provider, "email": email, "password": password, **k})
        saved = lambda: {k: v for k, v in c("GET", "/api/settings")[1].items() if "smtp" in k}
        before = saved()
        n = f"{c.name}: connect"
        for args, text in ((("nope",), "Choose your"), (("zoho", "me"), "valid e-mail"), (("zoho", "me@shop.my", ""), "Enter the password"),
                           (("microsoft", "me@hotmail.com"), "no longer lets"), (("zoho", "me@shop.my", "bad"), "app password made"),
                           (("microsoft", "me@shop.my", "bad"), "Check the e-mail address"), (("titan",), "could not be reached"),
                           (("hostinger", "me@shop.my", "abcdefgh"), "security certificate of 127.0.0.1")):
            code, x = go(*args)
            ok(code == 400 and text in str(x), f"{n} {args} {x}")
        srv.answer = "535 5.7.139 Authentication unsuccessful, SmtpClientAuthentication is disabled"
        ok("Authenticated SMTP" in str(go("microsoft", "me@shop.my", "bad")[1]), f"{n} switched off at Microsoft")
        srv.answer = "535 5.7.8 Authentication failed"
        ok(saved() == before and not srv.mails, f"{n}: nothing saved or sent when it fails")
        srv.logins.clear()
        go("microsoft", "me@shop.my", "bad")
        ok(len(srv.logins) == 1, f"{n}: a wrong password is tried once {srv.logins}")
        code, x = go("gmail", from_name="Kedai 陈")
        ok(code == 200 and (x["smtp_host"], x["smtp_port"], x["smtp_user"], x["has_smtp_pass"], x["smtp_from_name"]) == ("localhost", str(srv.port), "me@shop.my", True, "Kedai 陈"), f"{n} {code} {x}")
        ok(len(srv.mails) == 1 and "me@shop.my" in srv.mails[0] and "smtp_pass" not in x and "abcdefgh" not in json.dumps(x), f"{n}: test e-mail")
        ok(go("gmail", password="")[0] == 200, f"{n}: again with the saved password")
        ok(c("POST", "/api/email/test", {"to": "a@b.my"})[0] == 200 and len(srv.mails) == 3, f"{n}: later e-mails")
        srv.mails.clear()


def main():
    targets = [("sqlite", None)]
    for i, server in enumerate(os.environ.get("EAZY_TEST_MYSQL", "").split()):
        targets.append((f"mysql{i or ''}", server.split("|")))
    every = targets
    if len(sys.argv) > 1:
        targets = [t for t in targets if t[0] == sys.argv[1]]
    try:
        for name, mysql in targets:
            t = time.time()
            desk, web = start_desktop(), start_web(name, mysql)
            if mysql:
                sql = f'$p = new PDO("mysql:host={mysql[0].replace(":", ";port=")}", "{mysql[2]}", "{mysql[3]}"); echo $p->query("SELECT VERSION()")->fetchColumn();'
                print(f"{name}: server {subprocess.run(['php', '-r', sql], capture_output=True, text=True).stdout}")
            scenario(desk, web)
            if server := mysql or next((m for _, m in every if m), None):
                crater(desk, web, server)
            connect_mail(web)
            security(web)
            log = open(os.path.join(tmp, web.base.split(":")[2].split("/")[0] + ".log"), "rb").read().decode("utf-8", "replace")
            noise = [x for x in log.splitlines() if re.search(r"PHP |Eazy Invoice|Warning|Deprecated|Notice", x) and "Development Server" not in x]
            ok(not noise, f"{name}: PHP messages {noise[:4]}")
            print(f"{name}: {time.time() - t:.0f}s")
    finally:
        for p in procs:
            p.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{checks} checks, {len(failures)} failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
