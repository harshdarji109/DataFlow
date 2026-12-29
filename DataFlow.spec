# -*- mode: python ; coding: utf-8 -*-
# Windows one-directory distribution; build with the project's Python 3.12-3.14 (64-bit) venv.
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

pg_data, pg_bins, pg_hidden = collect_all("psycopg_binary")
defusedxml_hidden = collect_submodules("defusedxml")

root = Path(SPECPATH)
a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=pg_bins,
    datas=[(str(root / "dataflow" / "ui" / "styles.qss"), "dataflow/ui"),
           (str(root / "dataflow" / "ui" / "controls"), "dataflow/ui/controls"),
           (str(root / "samples"), "samples")] + pg_data,
    hiddenimports=[
        "duckdb",
        "_duckdb",
        "openpyxl",
        "defusedxml",
        "networkx",
        "PySide6.QtPrintSupport",
        "psycopg",
    ] + defusedxml_hidden + pg_hidden,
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
