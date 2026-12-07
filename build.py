"""Build a portable StoreAppHelper executable for the running Windows architecture."""
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "source"))
from core import APP_VERSION, COPYRIGHT_OWNER, COPYRIGHT_YEAR


def version_resource():
    version = tuple(map(int, APP_VERSION.split(".")))
    version += (0,) * (4 - len(version))
    copyright_text = f"Copyright © {COPYRIGHT_YEAR} {COPYRIGHT_OWNER}. All rights reserved."
    return f"""# UTF-8
VSVersionInfo(
    ffi=FixedFileInfo(
        filevers={version}, prodvers={version},
        mask=0x3F, flags=0, OS=0x40004, fileType=0x1, subtype=0, date=(0, 0)
    ),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', 'StoreAppHelper'),
            StringStruct('FileVersion', {APP_VERSION!r}),
            StringStruct('InternalName', 'StoreAppHelper'),
            StringStruct('LegalCopyright', {copyright_text!r}),
            StringStruct('OriginalFilename', 'StoreAppHelper.exe'),
            StringStruct('ProductName', 'StoreAppHelper'),
            StringStruct('ProductVersion', {APP_VERSION!r}),
        ])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])
    ]
)
"""


def main():
    if os.name != "nt":
        raise SystemExit("Build StoreAppHelper on Windows.")
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    version_file = build / "version.txt"
    version_file.write_text(version_resource(), encoding="utf-8")
    subprocess.run([
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onefile", "--windowed", "--name", "StoreAppHelper",
        "--version-file", str(version_file),
        "--distpath", str(ROOT / "dist"), "--workpath", str(build / "pyinstaller"),
        "--specpath", str(build), str(ROOT / "source" / "app.py"),
    ], cwd=ROOT, check=True)


if __name__ == "__main__":
    main()
