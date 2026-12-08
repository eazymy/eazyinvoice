"""Prepare a GitHub release after build.ps1.

Creates dist/release/ with:
  Eazy-Invoice.exe   - the app (upload as a release asset)
  latest.json        - version + download link + SHA-256 (upload as a release asset too)

Every installed copy reads .../releases/latest/download/latest.json, so publishing a new release with these
two files is all it takes to push the update to everyone.

Usage:  python build-tools/make_release.py ["What's new in this version"]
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
notes = sys.argv[1] if len(sys.argv) > 1 else f"Eazy Invoice {version}"
manifest = {
    "version": version,
    "url": f"https://github.com/{repo}/releases/download/v{version}/Eazy-Invoice.exe",
    "sha256": sha,
    "notes": notes,
}
with open(os.path.join(out, "latest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
print(json.dumps(manifest, indent=2, ensure_ascii=False))
print(f"\nNext: create a GitHub release with tag v{version} and upload both files from {out}")
