"""Prepare a GitHub release after build.ps1.

Creates dist/release/ with:
  Eazy-Invoice.exe   - the app (upload as a release asset)
  eazy-invoice-web.zip - the web version, if build_web.py made it (release asset)
  latest.json        - version + download links + SHA-256 (upload as a release asset too)

Every installed copy reads .../releases/latest/download/latest.json, so publishing a new release with these
two files is all it takes to push the update to everyone.

Usage:  python build-tools/make_release.py ["What's new in this version"]

The notes may hold more than one language: English first, then "### 中文" and/or "### Bahasa Melayu" parts.
latest.json then gets "notes" (English, which every version reads) plus "notes_i18n": {"zh": ..., "ms": ...}.
"""
import hashlib
import json
import os
import re
import shutil
import sys

here = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(here)
src = open(os.path.join(root, "eazy_invoice.py"), encoding="utf-8").read()
version = re.search(r'^APP_VERSION = "([\d.]+)"', src, re.M).group(1)
repo = re.search(r'^UPDATE_REPO = "([^"]+)"', src, re.M).group(1)
exe = os.path.join(root, "dist", "Eazy Invoice.exe")
if not os.path.isfile(exe):
    sys.exit("dist/Eazy Invoice.exe not found - run build-tools/build.ps1 first.")
out = os.path.join(root, "dist", "release")
os.makedirs(out, exist_ok=True)
asset = os.path.join(out, "Eazy-Invoice.exe")
shutil.copy2(exe, asset)
sha = hashlib.sha256(open(asset, "rb").read()).hexdigest()
LANG_HEADINGS = {"中文": "zh", "chinese": "zh", "bahasa melayu": "ms", "melayu": "ms", "malay": "ms"}


def split_notes(text):
    """English part (before the first "### " heading) and {lang: text} for the language headings after it."""
    parts = re.split(r"^###[ \t]+(.+?)[ \t]*$", text, flags=re.M)
    english, i18n = parts[0].strip(), {}
    for head, body in zip(parts[1::2], parts[2::2]):
        lang = LANG_HEADINGS.get(head.strip().lower())
        if lang and body.strip():
            i18n[lang] = body.strip()
        elif body.strip():  # some other heading: keep it with the English text
            english += f"\n\n### {head}\n{body.strip()}"
    return english.strip(), i18n


notes = sys.argv[1] if len(sys.argv) > 1 else f"Eazy Invoice {version}"
english, i18n = split_notes(notes)
manifest = {
    "version": version,
    "url": f"https://github.com/{repo}/releases/download/v{version}/Eazy-Invoice.exe",
    "sha256": sha,
    "notes": english or f"Eazy Invoice {version}",
}
web = os.path.join(root, "dist", "eazy-invoice-web.zip")
if os.path.isfile(web):  # copies of the web version update from this
    shutil.copy2(web, out)
    manifest["web"] = {"url": f"https://github.com/{repo}/releases/download/v{version}/eazy-invoice-web.zip",
                       "sha256": hashlib.sha256(open(web, "rb").read()).hexdigest()}
if i18n:
    manifest["notes_i18n"] = i18n
with open(os.path.join(out, "latest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
print(json.dumps(manifest, indent=2, ensure_ascii=False))
print(f"\nNext: create a GitHub release with tag v{version} and upload all files from {out}")
