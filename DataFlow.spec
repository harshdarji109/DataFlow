# -*- mode: python ; coding: utf-8 -*-
# Windows one-directory distribution; build with the project's Python 3.13 venv.
from pathlib import Path

root = Path(SPECPATH)
a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[(str(root / "dataflow" / "ui" / "styles.qss"), "dataflow/ui"),
           (str(root / "dataflow" / "ui" / "controls"), "dataflow/ui/controls"),
           (str(root / "samples"), "samples")],
    hiddenimports=["duckdb", "_duckdb", "openpyxl", "networkx", "PySide6.QtPrintSupport"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "pytestqt", "ruff", "PyInstaller", "pandas", "numpy", "pyarrow", "pyqtgraph", "apscheduler", "matplotlib", "IPython", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="DataFlow", debug=False,
          bootloader_ignore_signals=False, strip=False, upx=False, console=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="DataFlow")
