"""Build the web version: dist/web/eazy-invoice/ and dist/eazy-invoice-web.zip.

The PHP side lives in web/. The screens, texts, default settings and table layout are taken from eazy_invoice.py here,
so they are written only once and both versions always match.

Usage:  python build-tools/build_web.py
"""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile

here = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(here)
os.environ["EAZY_DATA_DIR"] = tempfile.mkdtemp()  # importing the app creates its data folder: not the real one
sys.path.insert(0, root)
sys.dont_write_bytecode = True
import eazy_invoice as app  # noqa: E402

shutil.rmtree(os.environ["EAZY_DATA_DIR"], ignore_errors=True)


def tables():
    c = sqlite3.connect(":memory:")
    c.executescript(app.SCHEMA)
    out = {}
    for t in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", app.SCHEMA):
        unique = {c.execute(f"PRAGMA index_info({i[1]})").fetchone()[2] for i in c.execute(f"PRAGMA index_list({t})").fetchall() if i[3] == "u"}
        cols = {}
        for _, name, typ, notnull, default, pk in c.execute(f"PRAGMA table_info({t})"):
            if default is not None and default != "CURRENT_TIMESTAMP":
                default = default[1:-1] if default.startswith("'") else (float(default) if typ == "REAL" else int(default))
            cols[name] = {"type": typ, "default": default, "notnull": bool(notnull), "pk": bool(pk), "unique": name in unique}
        fks = [{"col": f[3], "table": f[2], "cascade": f[6] == "CASCADE"} for f in c.execute(f"PRAGMA foreign_key_list({t})")]
        out[t] = {"columns": cols, "fks": fks}
    return out


def php(x):
    if isinstance(x, dict):
        return "[" + ",".join(f"{php(k)}=>{php(v)}" for k, v in x.items()) + "]"
    if isinstance(x, (list, tuple)):
        return "[" + ",".join(php(v) for v in x) + "]"
    if x is None or isinstance(x, bool):
        return {None: "null", True: "true", False: "false"}[x]
    if isinstance(x, (int, float)):
        return repr(x)
    return "'" + str(x).replace("\\", "\\\\").replace("'", "\\'") + "'"


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def build():
    out = os.path.join(root, "dist", "web", "eazy-invoice")
    shutil.rmtree(os.path.dirname(out), ignore_errors=True)
    shutil.copytree(os.path.join(root, "web"), out, ignore=shutil.ignore_patterns("data", "*.new"))
    shutil.copy2(os.path.join(root, "LICENSE"), os.path.join(out, "LICENSE"))
    data = {
        "version": app.APP_VERSION, "repo": app.UPDATE_REPO, "update_url": app.UPDATE_URL, "releases_page": app.RELEASES_PAGE,
        "feedback_email": app.FEEDBACK_EMAIL, "schema": app.SCHEMA, "tables": tables(), "settings": app.DEFAULT_SETTINGS,
        "public_keys": app.PUBLIC_SETTING_KEYS, "share_text": app.SHARE_TEXT, "doc_text": app.DOC_TEXT, "doc_defaults": app.DOC_DEFAULTS,
        "months_ms": app.MONTHS_MS, "month_names": app.MONTH_NAMES, "id_types": app.ID_TYPES, "mail_servers": app.MAIL_SERVERS,
        "logo": re.search(r"^const LOGO='(.+)';$", app.APP_HTML, re.M).group(1),
    }
    write(os.path.join(out, "app", "data.php"),
          "<?php\n// Made by build-tools/build_web.py from eazy_invoice.py. Do not edit.\ndefined('EZ_ROOT') || exit;\nreturn " + php(data) + ";\n")
    write(os.path.join(out, "app", "doc.html"), app.DOC_TPL.template)
    page = app.APP_HTML.replace("<head>", "<head><script>window.EZ_WEB=1</script>", 1)
    assert "EZ_WEB=1" in page
    write(os.path.join(out, "app", "app.html"), page)

    target = os.path.join(root, "dist", "eazy-invoice-web.zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for folder, dirs, files in os.walk(out):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(folder, f)
                z.write(p, os.path.relpath(p, os.path.dirname(out)).replace(os.sep, "/"))
    print(f"{target}  {os.path.getsize(target) / 1e6:.1f} MB  version {app.APP_VERSION}")
    return out


if __name__ == "__main__":
    build()
