"""Application startup, dependency diagnostics and a headless launch check."""

import argparse
import importlib
import os
import sqlite3
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

DEPENDENCIES = (
    ("PySide6", "PySide6"),
    ("duckdb", "duckdb"),
    ("openpyxl", "openpyxl"),
    ("defusedxml", "defusedxml"),
    ("networkx", "networkx"),
    ("pytest", "pytest"),
    ("pytest-qt", "pytestqt"),
    ("Ruff", "ruff"),
    ("PyInstaller", "PyInstaller"),
    ("SQLite", "sqlite3"),
    ("PostgreSQL connector", "psycopg"),
)


def default_catalog_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "DataFlow" / "catalog.sqlite"


def check_environment():
    """Return a nonzero status if the agreed development environment is incomplete."""
    bits = struct.calcsize("P") * 8
    print(f"Python {sys.version.split()[0]} ({bits}-bit)")
    print(f"Interpreter: {sys.executable}")
    ready = (3, 12) <= sys.version_info[:2] <= (3, 14) and bits == 64
    if not ready:
        print("DataFlow development requires 64-bit Python 3.12-3.14.")
    for name, module_name in DEPENDENCIES:
        try:
            importlib.import_module(module_name)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            print(f"[FAIL] {name}: {exc}")
            ready = False
        else:
            print(f"[ OK ] {name}")
    print("Environment ready." if ready else "Environment check failed.")
    return 0 if ready else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="DataFlow desktop application")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check-environment", action="store_true", help="Check Python and imports")
    group.add_argument("--smoke-test", action="store_true", help="Launch and close a Qt window")
    group.add_argument(
        "--release-test", action="store_true", help="Run isolated packaged acceptance checks"
    )
    group.add_argument("--worker-once", action="store_true", help="Poll scheduled and file-triggered jobs without a window")
    parser.add_argument("--project-db", help="Limit headless worker to one project.sqlite")
    parser.add_argument("--catalog", help="Use this project catalog for headless worker")
    parser.add_argument("--worker-report", help="Write worker outcome to a new JSON file")
    parser.add_argument("--verification-report", help="Write release-test results to a JSON file")
    args = parser.parse_args(argv)

    if args.check_environment:
        return check_environment()
    if args.smoke_test or args.release_test or args.worker_once:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    if args.worker_once:
        import json

        from dataflow.engine.scheduler import poll_projects
        from dataflow.shared import atomic_write_file
        from dataflow.storage.metadata import ProjectError, ProjectStore

        def _ensure_report_gui():
            from PySide6.QtGui import QGuiApplication

            qt_app = QGuiApplication.instance()
            if qt_app is None:
                qt_app = QGuiApplication([sys.argv[0]])
            qt_app.setApplicationName("DataFlow")
            return qt_app

        try:
            if args.catalog and args.project_db:
                catalog_path = Path(args.catalog).expanduser().resolve()
                if not catalog_path.is_file():
                    raise ProjectError("The specified catalog file does not exist.")
                store = ProjectStore(catalog_path)
                target = ProjectStore.read_project(args.project_db)
                registered = store.get(target.project_id)
                if registered.workspace.resolve() != target.workspace.resolve():
                    raise ProjectError("The project workspace does not match the catalog entry.")
                projects = [target]
            elif args.project_db:
                projects = [ProjectStore.read_project(args.project_db)]
            elif args.catalog:
                projects = ProjectStore(args.catalog).list_projects()
            else:
                projects = ProjectStore(default_catalog_path()).list_projects()
            if args.worker_report:
                from dataflow.reports.exporters import protect_destination

                for project in projects:
                    if project.available:
                        protect_destination(project, args.worker_report)
                if Path(args.worker_report).exists():
                    raise ValueError("Choose a new worker report path.")
            result = poll_projects(projects, before_report=_ensure_report_gui)
            payload = json.dumps(
                {"status": "processed" if result else "idle", "result": result},
                default=str,
                indent=2,
            )
            if args.worker_report:
                report_path = Path(args.worker_report)
                report_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_file(
                    report_path,
                    lambda temp: temp.write_text(payload, encoding="utf-8"),
                    overwrite=True,
                )
            print(payload)
            return 0
        except Exception as exc:  # noqa: BLE001 - worker command boundary
            print(f"Worker failed: {exc}", file=sys.stderr)
            return 1

    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except ImportError as exc:
        print(f"Cannot launch DataFlow: {exc}", file=sys.stderr)
        print("Run setup.ps1 or install requirements.txt in the project .venv.", file=sys.stderr)
        return 1

    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName("DataFlow")
    if args.release_test:
        from dataflow.release_check import release_check

        return release_check(app, args.verification_report)
    if args.smoke_test:
        from dataflow.storage.metadata import ProjectStore
        from dataflow.ui.main_window import MainWindow

        # Startup checks must never create or modify the user's project catalog.
        with TemporaryDirectory(prefix="dataflow-smoke-") as folder:
            store = ProjectStore(Path(folder) / "catalog.sqlite")
            window = MainWindow(store, Path(folder) / "projects")
            window.show()
            app.processEvents()
            success = window.isVisible() and window.windowTitle() == "DataFlow"
            window.close()
            app.processEvents()
        print("DataFlow launch check passed." if success else "DataFlow launch check failed.")
        return 0 if success else 1

    from PySide6.QtCore import QStandardPaths

    from dataflow.ui.startup import StartupScreen

    splash = StartupScreen()
    splash.show()
    app.processEvents()
    from dataflow.storage.metadata import ProjectError, ProjectStore
    from dataflow.storage.recovery import recover_catalog
    from dataflow.ui.main_window import MainWindow

    try:
        splash.status.setText("Opening workspace…")
        app.processEvents()
        catalog_dir = QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation
        )
        store = ProjectStore(Path(catalog_dir) / "catalog.sqlite")
        recovered, errors = recover_catalog(store)
        window = MainWindow(store)
        if recovered or errors:
            window.statusBar().showMessage(
                f"Recovered {recovered} unfinished records. "
                + (
                    f"{len(errors)} workspaces could not be checked."
                    if errors
                    else "Review Run history and Schedules."
                ),
                15000,
            )
        if errors:
            print("Recovery warnings: " + "; ".join(errors), file=sys.stderr)
    except (ProjectError, OSError, sqlite3.Error) as exc:
        splash.close()
        QMessageBox.critical(None, "DataFlow could not open its project catalog", str(exc))
        return 1
    splash.close_after_first_paint(window)
    window.show()
    return app.exec()
