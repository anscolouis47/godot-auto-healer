"""Build the desktop app with PyInstaller.   python build.py
PyInstaller cannot cross-compile: run this on each OS you ship for (the GitHub workflow does)."""
import os
import sys
from pathlib import Path

import PyInstaller.__main__ as pyi

here = Path(__file__).resolve().parent
os.chdir(here)
args = ["dashboard.py", "--name", "Anscolouis", "--noconfirm", "--clean", "--windowed", "--onedir",
        "--collect-all", "webview", "--collect-submodules", "keyring", "--hidden-import", "corefallback", "--hidden-import", "server", "--hidden-import", "register"]
for src, dst in (("ui.html", "."), ("bench.gd", "."), ("assets", "assets"), ("licenses", "licenses")):
    args += ["--add-data", f"{here / src}{os.pathsep}{dst}"]
if sys.platform == "win32":
    try:
        from PIL import Image
        Image.open("assets/icon-256.png").save("assets/icon.ico", sizes=[(256, 256), (64, 64), (32, 32), (16, 16)])
        args += ["--icon", "assets/icon.ico"]
    except Exception as e:
        print("No icon:", e)
if Path("core.py").is_file():
    args += ["--hidden-import", "core"]
pyi.run(args)
print("Built:", here / "dist" / "Anscolouis")
