"""Write build-tools/version.txt (the Windows file properties) from APP_VERSION in eazy_invoice.py."""
import os
import re

here = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(here, "..", "eazy_invoice.py"), encoding="utf-8").read()
ver = re.search(r'^APP_VERSION = "([\d.]+)"', src, re.M).group(1)
nums = (ver.split(".") + ["0"] * 4)[:4]
tpl = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({', '.join(nums)}), prodvers=({', '.join(nums)}), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Eazy Invoice'),
      StringStruct('FileDescription', 'Eazy Invoice'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'Eazy Invoice'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'Eazy Invoice.exe'),
      StringStruct('ProductName', 'Eazy Invoice'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
open(os.path.join(here, "version.txt"), "w", encoding="utf-8").write(tpl)
print("version.txt ->", ver)
