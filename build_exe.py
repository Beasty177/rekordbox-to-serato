# -*- coding: utf-8 -*-
"""Build the desktop program. The exe lands on the Desktop."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DESKTOP = Path.home() / "Desktop"
NAME = "Rekordbox to Serato"


def main() -> int:
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--onefile",
        "--name",
        NAME,
        "--icon",
        str(ROOT / "assets" / "beasty.ico"),
        "--distpath",
        str(DESKTOP),
        "--workpath",
        str(ROOT / "build"),
        "--specpath",
        str(ROOT),
        "--add-data",
        str(ROOT / "assets" / "beasty.png") + ";.",
        "--add-data",
        str(ROOT / "assets" / "beasty.ico") + ";.",
        "--hidden-import",
        "sqlcipher3",
        "--hidden-import",
        "sqlcipher3.dbapi2",
        "--hidden-import",
        "sqlalchemy.dialects.sqlite.pysqlcipher",
        "--collect-all",
        "pyrekordbox",
        "--collect-all",
        "pyserato",
        "--collect-all",
        "sqlcipher3",
        "--collect-submodules",
        "mutagen",
        str(ROOT / "app.py"),
    ]
    return subprocess.call(command, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
