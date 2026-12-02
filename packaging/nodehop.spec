# PyInstaller spec: a standalone NodeHop folder (macOS: also NodeHop.app). See README.md here.
import os
import sys
from importlib import metadata

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

ROOT = os.path.dirname(SPECPATH)

datas = [
    (os.path.join(ROOT, "assets"), "assets"),
    (os.path.join(ROOT, "LICENSE"), "."),
    (os.path.join(ROOT, "THIRD_PARTY_NOTICES.md"), "."),
]
# Package metadata: keyring finds its vaults through it, and it holds the license texts
BUILD_ONLY = {"pyinstaller", "pyinstaller-hooks-contrib", "pip", "setuptools", "wheel", "altgraph",
              "macholib", "pefile", "pillow"}
for dist in metadata.distributions():
    name = dist.metadata["Name"]
    if name and name.lower() not in BUILD_ONLY:
        datas += copy_metadata(name)

hiddenimports = collect_submodules("keyring.backends") + collect_submodules("nodehop")
if sys.platform == "win32":
    hiddenimports += collect_submodules("winpty")

a = Analysis([os.path.join(ROOT, "main.py")], pathex=[ROOT], datas=datas, hiddenimports=hiddenimports,
             excludes=["tkinter"])
pyz = PYZ(a.pure)
icon = os.path.join(ROOT, "assets", "icons", "nodehop.ico" if sys.platform == "win32" else "nodehop-512.png")
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="NodeHop", console=False, upx=False,
          icon=icon if sys.platform == "win32" else None)
coll = COLLECT(exe, a.binaries, a.datas, name="NodeHop", upx=False)

if sys.platform == "darwin":
    app = BUNDLE(coll, name="NodeHop.app", bundle_identifier="io.github.tugbey89.nodehop", icon=icon,
                 info_plist={"NSHighResolutionCapable": True,
                             "CFBundleShortVersionString": os.environ.get("NODEHOP_VERSION", "0")})
