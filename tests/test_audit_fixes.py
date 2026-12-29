"""Black-box regression tests covering all R1, R2, and R3 audit fixes."""

import ast
import csv
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import zipfile
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from pathlib import Path

import duckdb
import pytest
from openpyxl import Workbook
from PySide6.QtWidgets import QMessageBox

from dataflow.engine.analysis import parse_numeric, summarize
from dataflow.engine.bulk_import import inspect_bulk, plan_bulk, publish_bulk
from dataflow.engine.dataset import Dataset, load_dataset
from dataflow.engine.dataset_diff import VersionChoice, compare
from dataflow.engine.excel_reader import open_excel
from dataflow.engine.extra_readers import open_json
from dataflow.engine.joins import join_datasets, join_sources, save_join
from dataflow.engine.pipeline import Step
from dataflow.engine.profiling import profile_dataset, valid_type
from dataflow.engine.readers import ReaderError, ReadOptions, fingerprint
from dataflow.engine.rules.common import RuleError, number
from dataflow.engine.rules.transformation import apply as apply_transform
from dataflow.engine.rules.validation import apply as apply_validation
from dataflow.engine.runner import execute
from dataflow.engine.schema_guard import inspect_schema, save_mapped_version
from dataflow.engine.sql_workspace import QueryResult
from dataflow.engine.workflow import Node
from dataflow.reports.dashboard_report import (
    chart_png,
    export_dashboard,
    finalize_dashboard_export,
    prepare_dashboard_export,
)
from dataflow.reports.exporters import export_query, export_run
from dataflow.reports.pdf_report import _apply_style_font, report_font, write_pdf
from dataflow.reports.quality_report import (
    finalize_quality_report,
    prepare_quality_report,
)
from dataflow.reports.scheduled_report import (
    finalize_scheduled_report,
    prepare_scheduled_report,
    scheduled_report,
)
from dataflow.shared import parse_key_value_lines
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.analytics import _type as analytics_type
from dataflow.storage.connections import SSL_MODES, Connection, ConnectionStore, redact_secret
from dataflow.storage.dashboards import Dashboard, DashboardStore, calculate, drilldown
from dataflow.storage.metadata import ProjectError, ProjectStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.recovery import ProjectBusy, execution_lease
from dataflow.storage.schedules import ScheduleStore
from dataflow.storage.source_revisions import RevisionStore
from dataflow.storage.sources import SourceStore
from dataflow.storage.workflows import WorkflowStore

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_csv(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def _make_run_project(tmp_path, name="Audit"):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project(name, "", tmp_path / "projects")
    src_path = tmp_path / "data.csv"
    _write_csv(
        src_path,
        ("ID", "Group", "Amount", "Day"),
        [
            ("1", "A", "1", "2026-01-01"),
            ("2", "A", "2", "2026-01-02"),
            ("3", "B", "2", "2026-01-03"),
        ],
    )
    source = SourceStore(project).save(
        src_path, ReadOptions(), fingerprint(src_path), ("ID", "Group", "Amount", "Day")
    )
    steps = [
        Step("cast_amt", "transformation", {"mode": "cast", "column": "Amount", "type": "Decimal"}),
        Step(
            "cast_day",
            "transformation",
            {"mode": "cast", "column": "Day", "type": "Date", "date_format": "%Y-%m-%d"},
        ),
    ]
    version = PipelineStore(project).save("Basic", source.source_id, steps)
    run = execute(project, version.version_id)
    assert run.status == "completed", run.error
    return catalog, project, source, version, run


# --- R1.1: GUI-thread PDF/chart rendering & off-thread SchedulePage polling ---


def test_r1_1_gui_thread_guards_and_prepare_finalize_split(qapp, tmp_path):
    _catalog, project, _source, _version, run = _make_run_project(tmp_path)
    store = AnalyticsStore(project)
    dash = DashboardStore(project).save(
        Dashboard("Chart", run.run_id, group="Group", measure="Amount", operation="sum")
    )
    dash_result = calculate(project, dash)

    errors = []

    def worker_gui_calls():
        for fn in (
            lambda: report_font(),
            lambda: write_pdf(tmp_path / "worker.pdf", "<html><body>Hi</body></html>"),
            lambda: chart_png(dash, dash_result),
        ):
            try:
                fn()
            except ProjectError as exc:
                errors.append(str(exc))

    thread = threading.Thread(target=worker_gui_calls)
    thread.start()
    thread.join(timeout=10)
    assert len(errors) == 3
    assert all("GUI thread" in msg for msg in errors)

    # prepare_* must succeed off the GUI thread; finalize_* renders on GUI thread.
    prepared = {}

    def worker_prepare():
        prepared["dash"] = prepare_dashboard_export(project, dash, tmp_path / "dash.pdf")
        prepared["qual"] = prepare_quality_report(
            store, run.run_id, tmp_path / "qual.pdf", dashboard=dash
        )
        prepared["sched"] = prepare_scheduled_report(project, run.run_id, False, "pdf")

    prep_thread = threading.Thread(target=worker_prepare)
    prep_thread.start()
    prep_thread.join(timeout=10)
    assert set(prepared) == {"dash", "qual", "sched"}

    assert finalize_dashboard_export(prepared["dash"]).read_bytes().startswith(b"%PDF")
    assert finalize_quality_report(prepared["qual"]).read_bytes().startswith(b"%PDF")
    assert finalize_scheduled_report(prepared["sched"]).read_bytes().startswith(b"%PDF")


def test_r1_1_schedule_page_poll_defers_pdf_and_persists_detail(qtbot, tmp_path):
    from dataflow.ui.main_window import MainWindow

    catalog, project, _source, version, _run = _make_run_project(tmp_path)
    ScheduleStore(project).save(version.version_id, datetime.now(UTC), report_format="pdf")
    window = MainWindow(catalog, tmp_path / "default_ws")
    qtbot.addWidget(window)
    page = window._pages["schedules"]
    page.timer.stop()
    page.poll()
    qtbot.waitUntil(lambda: not page.busy, timeout=20000)

    hist = ScheduleStore(project).history()
    assert len(hist) == 1
    assert hist[0][1] == "completed"
    assert hist[0][3].startswith("Report: report-")
    assert len(list((project.workspace / "scheduled-reports").glob("*.pdf"))) == 1


# --- R1.3: DuckDB read_only=True for reads ---


def test_r1_3_duckdb_read_only_allows_concurrent_readers_and_blocks_writes(tmp_path):
    _catalog, project, _source, _version, run = _make_run_project(tmp_path)
    store = AnalyticsStore(project)
    with store.connect() as db1, store.connect() as db2:
        assert db1.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
        assert db2.execute("SELECT status FROM runs WHERE run_id=?", [run.run_id]).fetchone()[0] == "completed"
        with pytest.raises(duckdb.Error):
            db1.execute("CREATE TABLE illegal_write (x INTEGER)")


# --- R1.4: Secret redaction, sslmode, URI/conninfo injection, ConnectionPage._publish ---


@pytest.mark.parametrize(
    "raw,password,expected_absent,expected_present",
    [
        ("postgresql://alice:s3cr3t@db.local:5432/prod", "", ["s3cr3t"], ["[redacted]"]),
        ("conn failed password='my pass' host=h", "", ["my pass"], ["password='[redacted]'"]),
        ('conn failed password="my pass" host=h', "", ["my pass"], ['password="[redacted]"']),
        ("conn failed password=raw_secret port=5432", "", ["raw_secret"], ["password=[redacted]"]),
        ("error with p%40ss%21 and p+ss", "p@ss!", ["p%40ss%21"], ["[redacted]"]),
        ("bad ab in table", "ab", [" bad ab "], ["table", "[redacted]"]),
    ],
)
def test_r1_4_redact_secret(raw, password, expected_absent, expected_present):
    redacted = redact_secret(raw, password)
    for token in expected_absent:
        assert token not in redacted
    for token in expected_present:
        assert token in redacted


def test_r1_4_connection_sslmode_and_injection_validation(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("ConnSec", "", tmp_path / "projects")
    store = ConnectionStore(project)

    assert "require" in SSL_MODES
    with pytest.raises(ValueError):
        store.save(Connection("BadSSL", "PostgreSQL", "appdb", "localhost", 5432, "u", sslmode="bogus"))

    for bad in ("appdb password=evil", "postgresql://u:p@h/db", "db\nname", "db\x00name"):
        with pytest.raises(ValueError):
            store.save(Connection("InjectedDB", "PostgreSQL", bad, "localhost", 5432, "u"))
        with pytest.raises(ValueError):
            store.save(Connection("InjectedHost", "PostgreSQL", "appdb", bad, 5432, "u"))
        with pytest.raises(ValueError):
            store.save(Connection("InjectedUser", "PostgreSQL", "appdb", "localhost", 5432, bad))

    saved = store.save(Connection("ValidPG", "PostgreSQL", "appdb", "db.local", 5432, "u", sslmode="verify-full"))
    assert saved.sslmode == "verify-full"


def test_r1_4_connection_page_publish_redacts_password(qtbot, tmp_path, monkeypatch):
    from dataflow.ui.main_window import MainWindow

    catalog, _project, source, _version, _run = _make_run_project(tmp_path)
    window = MainWindow(catalog, tmp_path / "default_ws")
    qtbot.addWidget(window)
    window.navigate("connections")
    page = window._pages["connections"]

    def explode(*_args, **_kwargs):
        raise RuntimeError("postgresql://u:TopSecret99@localhost/db password=TopSecret99")

    monkeypatch.setattr(ConnectionStore, "publish", explode)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    page.kind.setCurrentText("PostgreSQL")
    page.name.setText("PG")
    page.database.setText("db")
    page.host.setText("localhost")
    page.user.setText("u")
    page.password.setText("TopSecret99")
    page.destination.setText("dest_table")
    idx = next(
        i
        for i in range(page.source.count())
        if page.source.itemData(i) and page.source.itemData(i).source_id == source.source_id
    )
    page.source.setCurrentIndex(idx)
    assert page.publish.isEnabled()
    page.publish.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=10000)

    notice = page.notice.text()
    assert "TopSecret99" not in notice
    assert "[redacted]" in notice


# --- R1.7: CSV formula injection neutralization across all 8 sites ---


def test_r1_7_csv_formula_injection_all_call_sites(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("CSVFormula", "", tmp_path / "projects")
    headers = ("=HEAD", "Text", "Neg")
    rows = [
        ("=1+1", "+cmd|calc", "-5.25"),
        ("@SUM(1,1)", "\t=2+2", "-1e-5"),
        ("-cmd|calc", "\r=3+3", "10"),
    ]
    left_path = _write_csv(tmp_path / "left.csv", headers, rows)
    right_path = _write_csv(tmp_path / "right.csv", ("=HEAD", "Note"), [("=1+1", "+note")])
    left = SourceStore(project).save(left_path, ReadOptions(), fingerprint(left_path), headers)
    right = SourceStore(project).save(right_path, ReadOptions(), fingerprint(right_path), ("=HEAD", "Note"))

    # 1. Pipeline run -> export_run + export_query + export_dashboard + restore_run
    ver = PipelineStore(project).save(
        "Pass",
        left.source_id,
        [Step("t", "transformation", {"mode": "text", "columns": ["Text"], "operation": "trim"})],
    )
    run = execute(project, ver.version_id)
    assert run.status == "completed", run.error
    store = AnalyticsStore(project)

    run_csv = export_run(store, run.run_id, tmp_path / "out_run.csv")
    query_csv = export_query(
        project,
        QueryResult(headers, ("VARCHAR", "VARCHAR", "VARCHAR"), [tuple(r) for r in rows], 3, False),
        tmp_path / "out_query.csv",
    )
    dash = DashboardStore(project).save(Dashboard("FormulaDash", run.run_id, group="=HEAD"))
    dash_csv = export_dashboard(project, dash, tmp_path / "out_dash.csv")

    for csv_path in (run_csv, query_csv):
        with csv_path.open(encoding="utf-8-sig", newline="") as f:
            parsed = list(csv.reader(f))
        assert parsed[0][0] == "'=HEAD"
        assert parsed[1][0] == "'=1+1"
        assert parsed[1][1] == "'+cmd|calc"
        assert parsed[1][2] == "-5.25"
        assert parsed[2][2] == "-1e-5"
        assert parsed[3][0] == "'-cmd|calc"
    with dash_csv.open(encoding="utf-8-sig", newline="") as f:
        dash_text = f.read()
    assert "'=1+1" in dash_text and "'@SUM(1,1)" in dash_text

    # 2. RevisionStore.restore_run preserves managed-source header consistency
    restored = RevisionStore(project).restore_run(run.run_id)
    assert restored.columns[0] == "'=HEAD"
    assert load_dataset(restored.path, restored.options, expected_columns=restored.columns).rows[0].values[0] == "'=1+1"

    # 3. joins.save_join
    joined = join_sources(left, right, ["=HEAD"], ["=HEAD"], "inner")
    join_src, _join_manifest = save_join(project, joined, left, right, ["=HEAD"], ["=HEAD"], "inner")
    assert join_src.columns[0] == "'=HEAD"
    assert load_dataset(join_src.path, join_src.options, expected_columns=join_src.columns).rows[0].values[0] == "'=1+1"

    # 4. bulk_import.publish_bulk
    plan = plan_bulk(inspect_bulk([(left_path, ReadOptions())]))
    bulk_src = publish_bulk(project, plan, "Formula bulk")
    assert bulk_src.columns[0] == "'=HEAD"
    assert load_dataset(bulk_src.path, bulk_src.options, expected_columns=bulk_src.columns).rows[0].values[2] == "-5.25"

    # 5. ConnectionStore.extract (SQLite source with formula cells/header)
    ext_db = tmp_path / "ext.sqlite"
    with closing(sqlite3.connect(ext_db)) as db, db:
        db.execute('CREATE TABLE items ("=Col" TEXT, val TEXT, neg TEXT)')
        db.execute("INSERT INTO items VALUES ('=1+1', '+payload', '-5.25')")
    conn_store = ConnectionStore(project)
    prof = conn_store.save(Connection("ExtSQLite", "SQLite", str(ext_db)))
    ext_src, ext_count = conn_store.extract(prof, "main", "items")
    assert ext_count == 1
    assert ext_src.columns[0] == "'=Col"
    ext_loaded = load_dataset(ext_src.path, ext_src.options, expected_columns=ext_src.columns)
    assert ext_loaded.rows[0].values == ("'=1+1", "'+payload", "-5.25")

    # 6. WorkflowStore.run_locked
    wf = WorkflowStore(project).save(
        "FormulaWF",
        [
            Node("s", "source", "Src", params={"source_id": left.source_id}),
            Node("o", "output", "Out", ("s",)),
        ],
    )
    _, _, outputs = WorkflowStore(project).run(wf.version_id)
    wf_csv = project.workspace / outputs["o"]["path"]
    with wf_csv.open(encoding="utf-8-sig", newline="") as f:
        wf_rows = list(csv.reader(f))
    assert wf_rows[0][0] == "'=HEAD"
    assert wf_rows[1][0] == "'=1+1"
    assert wf_rows[1][2] == "-5.25"


# --- R1.8: release_check.py has zero asserts & passes under python -O ---


def test_r1_8_release_check_no_asserts_and_passes_python_O(tmp_path):
    for rel in ("dataflow/release_check.py", "dataflow/engine/demo.py"):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        assert not [n for n in ast.walk(tree) if isinstance(n, ast.Assert)], rel

    report = tmp_path / "release_O.json"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    proc = subprocess.run(
        [sys.executable, "-O", str(REPO_ROOT / "main.py"), "--release-test", "--verification-report", str(report)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["status"] == "passed"
    assert len(payload["checks"]) >= 17


# --- R2.1: Cross-project UI state resets, case-insensitive TYPES, mappings, HTML/PDF ---


def test_r2_1_cross_project_ui_resets_and_report_fixes(qtbot, tmp_path):
    from dataflow.ui.main_window import MainWindow

    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    p1 = catalog.create_project("Project One", "", tmp_path / "ws1")
    p1_csv = _write_csv(tmp_path / "p1.csv", ("ID", "Amt"), [("1", "10")])
    s1 = SourceStore(p1).save(p1_csv, ReadOptions(), fingerprint(p1_csv), ("ID", "Amt"))
    v1 = PipelineStore(p1).save(
        "Pipe1",
        s1.source_id,
        [Step("t", "transformation", {"mode": "text", "columns": ["ID"], "operation": "trim"})],
    )
    wf1 = WorkflowStore(p1).save(
        "WF1", [Node("s", "source", "S", params={"source_id": s1.source_id}), Node("o", "output", "O", ("s",))]
    )
    ScheduleStore(p1, workflow=True).save(wf1.version_id, datetime.now(UTC))
    ConnectionStore(p1).save(Connection("C1", "SQLite", str(p1.database_path)))
    execute(p1, v1.version_id)

    p2 = catalog.create_project("Project Two", "", tmp_path / "ws2")

    window = MainWindow(catalog, tmp_path / "default_ws")
    qtbot.addWidget(window)
    window._pages["schedules"].timer.stop()

    catalog.activate(p1.project_id)
    for key in ("schedules", "connections", "history"):
        window.navigate(key)
    conn_page = window._pages["connections"]
    conn_page.name.setText("DirtyName")
    conn_page.database.setText("dirty_db")
    conn_page.user.setText("dirty_user")
    conn_page.password.setText("dirty_pw")
    conn_page.destination.setText("dirty_dest")

    sched_page = window._pages["schedules"]
    assert sched_page.workflow_ids and sched_page.workflow_schedules
    hist_page = window._pages["history"]
    prev_gen = hist_page.generation
    assert hist_page.runs and hist_page.pipeline_versions

    # Switch to empty project p2 and visit each page.
    catalog.activate(p2.project_id)
    window.navigate("schedules")
    assert not sched_page.workflow_ids and not sched_page.workflow_schedules and not sched_page.triggers
    window.navigate("connections")
    assert conn_page.name.text() == ""
    assert conn_page.database.text() == ""
    assert conn_page.user.text() == ""
    assert conn_page.password.text() == ""
    assert conn_page.destination.text() == ""
    assert conn_page.tables.count() == 0
    window.navigate("history")
    assert hist_page.generation > prev_gen
    assert not hist_page.runs and not hist_page.workflow_runs and not hist_page.pipeline_versions

    # Scheduled workflow HTML includes <meta charset="utf-8">.
    wf_run_id, _, _ = WorkflowStore(p1).run(wf1.version_id)
    html_report = scheduled_report(p1, wf_run_id, True, "html")
    assert "<meta charset=\"utf-8\">" in html_report.read_text(encoding="utf-8").lower()

    # pdf_report._apply_style_font only rewrites <style> blocks, never body text.
    sample_html = (
        "<html><style>body{font-family:Arial,sans-serif;}</style>"
        "<body><td>Arial,sans-serif literal</td></body></html>"
    )
    rewritten = _apply_style_font(sample_html, "Liberation Sans")
    assert "font-family:\"Liberation Sans\"" in rewritten
    assert "<td>Arial,sans-serif literal</td>" in rewritten


def test_r2_1_case_insensitive_type_overrides_and_mapping_validation(qtbot, tmp_path):
    from dataflow.ui.profile_page import ProfilePage

    csv_path = _write_csv(tmp_path / "types.csv", ("ID", "Amt"), [("1", "10"), ("2", "bad")])
    prof = profile_dataset(csv_path, ReadOptions(), overrides={"Amt": {"type": "integer"}})
    amt_col = next(c for c in prof.columns if c.name == "Amt")
    assert amt_col.selected_type == "Integer"

    page = ProfilePage(lambda _: None)
    qtbot.addWidget(page)
    page.overrides = {"Amt": {"type": "integer"}}
    page.report = prof
    page._show_report(1)
    assert page.kind.currentText() == "Integer"

    assert parse_key_value_lines("A=B\nC=D") == {"A": "B", "C": "D"}
    for bad in ("no_equals", "=missing_key", "missing_val=", "A=B\nA=C"):
        with pytest.raises(ValueError):
            parse_key_value_lines(bad)


# --- R2.2: Data types, joins, diff, Decimal bounds, Excel negative padding ---


def test_r2_2_types_joins_diff_bounds_and_excel_padding(tmp_path):
    # Outer join pads unmatched cells and source rows with None.
    left = Dataset.from_rows(("ID", "L"), [("1", "a"), ("2", "b")])
    right = Dataset.from_rows(("ID", "R"), [("1", "x"), ("3", "y")])
    joined = join_datasets(left, right, ["ID"], ["ID"], "full")
    rows_by_id = {r.values[0]: r.values for r in joined.dataset.rows}
    assert rows_by_id["2"] == ("2", "b", None, None, "2", None)
    assert rows_by_id[None] == (None, None, "3", "y", None, "2")

    # dataset_diff treats "" vs None after cast as Unchanged.
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("DiffNull", "", tmp_path / "projects")
    p = _write_csv(tmp_path / "blank.csv", ("ID", "Val"), [("1", ""), ("2", "10")])
    src = SourceStore(project).save(p, ReadOptions(), fingerprint(p), ("ID", "Val"))
    rev = RevisionStore(project).capture(src.source_id, enable=True)
    ver = PipelineStore(project).save(
        "Cast", src.source_id, [Step("c", "transformation", {"mode": "cast", "column": "Val", "type": "Integer"})]
    )
    run = execute(project, ver.version_id)
    diff = compare(
        project,
        VersionChoice("revision", rev.revision_id, "rev", src.columns),
        VersionChoice("run", run.run_id, "run", run.columns),
        "ID",
    )
    assert diff.counts.get("Modified", 0) == 0
    assert diff.counts["Unchanged"] == 2

    # Dataset.from_rows & analytics._type reject/fallback bool, datetime, NaN, Infinity.
    for bad_cell in (True, datetime(2026, 1, 1, 12, 0), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(ReaderError):
            Dataset.from_rows(("A",), [(bad_cell,)])
        assert analytics_type([bad_cell]) == "VARCHAR"
    assert analytics_type([date(2026, 1, 1)]) == "DATE"

    # Unified Decimal bounds (38 digits, exp 308).
    over_digits = "1" * 39
    over_exp = "1e309"
    exact_38 = "1" * 38
    assert valid_type(exact_38, "Decimal")
    assert not valid_type(over_digits, "Decimal")
    assert not valid_type(over_exp, "Decimal")
    assert parse_numeric(exact_38) == Decimal(exact_38)
    assert parse_numeric(over_digits) is None
    assert parse_numeric(over_exp) is None
    with pytest.raises(RuleError):
        number(over_digits)
    with pytest.raises(RuleError):
        number(over_exp)

    # Typed date cast and compare with %d/%m/%Y.
    d_set = Dataset.from_rows(("D1", "D2"), [(date(2026, 1, 15), "20/01/2026")])
    casted = apply_transform(
        d_set, {"mode": "cast", "column": "D1", "type": "Date", "date_format": "%d/%m/%Y"}
    )
    assert casted.dataset.rows[0].values[0] == date(2026, 1, 15)
    compared = apply_validation(
        casted.dataset,
        {"column": "D1", "check": "compare", "other_column": "D2", "comparison": "lt", "comparison_type": "Date", "date_format": "%d/%m/%Y"},
    )
    assert len(compared.dataset.rows) == 1

    # Negative Excel integer zero-padding.
    wb_path = tmp_path / "neg.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(["Code"])
    ws.append([-7])
    ws["A2"].number_format = "0000"
    wb.save(wb_path)
    wb.close()
    with open_excel(wb_path, ReadOptions(sheet="Sheet1")) as (_cols, xl_rows):
        assert list(xl_rows) == [("-0007",)]


# --- R2.3: Atomic DB init, migrations, v0.27 ro, prune, leases, headless worker, paths ---


def test_r2_3_atomic_init_migrations_and_v027_ro(phase0_legacy_workspace, tmp_path):
    # v0.27.0 workspace opens cleanly in ro without altering files.
    _leg_cat, leg_proj = phase0_legacy_workspace
    before_bytes = leg_proj.database_path.read_bytes()
    assert len(AnalyticsStore(leg_proj).list_runs()) >= 1
    assert leg_proj.database_path.read_bytes() == before_bytes

    # Atomic ProjectStore init does not leave 0-byte file on failure.
    bad_cat = tmp_path / "fail_cat.sqlite"
    from unittest.mock import patch

    with (
        patch("dataflow.storage.metadata.ensure_sqlite_migrations", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError),
    ):
        ProjectStore(bad_cat)
    assert not bad_cat.exists()

    # schema_migrations populated in catalog, project, and analytics.duckdb.
    catalog, project, src, _ver, _run = _make_run_project(tmp_path / "mig")
    with closing(sqlite3.connect(catalog.catalog_path)) as db:
        assert db.execute("SELECT migration_id FROM schema_migrations").fetchall()
    with closing(sqlite3.connect(project.database_path)) as db:
        assert db.execute("SELECT migration_id FROM schema_migrations").fetchall()
    with AnalyticsStore(project).connect() as ddb:
        assert ddb.execute("SELECT migration_id FROM schema_migrations").fetchall()

    # WorkflowStore.save() on a pre-migration DB (missing schema_migrations) succeeds and populates it.
    with closing(sqlite3.connect(project.database_path)) as db, db:
        db.execute("DROP TABLE schema_migrations")
    wf = WorkflowStore(project).save(
        "PreMigWF",
        [
            Node("s", "source", "Src", params={"source_id": src.source_id}),
            Node("o", "output", "Out", ("s",)),
        ],
    )
    assert wf.version_no == 1
    with closing(sqlite3.connect(project.database_path)) as db:
        assert ("0001_project_baseline",) in db.execute(
            "SELECT migration_id FROM schema_migrations"
        ).fetchall()


def test_r2_3_prune_leases_schedules_and_relativize(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("Persist", "", tmp_path / "p1")
    csv_path = tmp_path / "src.csv"
    _write_csv(csv_path, ("ID", "Name"), [("1", "A")])
    source = SourceStore(project).save(csv_path, ReadOptions(), fingerprint(csv_path), ("ID", "Name"))

    # Capture 3 revisions, prune oldest 2, verify no nested transaction error and clean file removal.
    revs = RevisionStore(project)
    r1 = revs.capture(source.source_id, enable=True)
    _write_csv(csv_path, ("ID", "Name"), [("1", "B")])
    source = SourceStore(project).save(
        csv_path, ReadOptions(), fingerprint(csv_path), ("ID", "Name"), source_id=source.source_id
    )
    _write_csv(csv_path, ("ID", "Name"), [("1", "C")])
    source = SourceStore(project).save(
        csv_path, ReadOptions(), fingerprint(csv_path), ("ID", "Name"), source_id=source.source_id
    )
    candidates = revs.prune_candidates(source.source_id, keep=1)
    assert len(candidates) == 2 and any(c.revision_id == r1.revision_id for c in candidates)
    removed, freed = revs.prune(source.source_id, 1, [c.revision_id for c in candidates])
    assert removed == 2 and freed > 0 and not r1.source.path.exists()

    # save_join and save_mapped_version respect execution_lease.
    joined = join_sources(source, source, ["ID"], ["ID"], "inner")
    with execution_lease(project), pytest.raises(ProjectBusy):
        save_join(project, joined, source, source, ["ID"], ["ID"], "inner")
    cand_csv = _write_csv(tmp_path / "cand.csv", ("ID", "FullName"), [("1", "C")])
    ver = PipelineStore(project).save(
        "V",
        source.source_id,
        [Step("t", "transformation", {"mode": "text", "columns": ["Name"], "operation": "trim"})],
    )
    rep = inspect_schema(project, source, cand_csv)
    with execution_lease(project), pytest.raises(ProjectBusy):
        save_mapped_version(project, ver.version_id, rep, {"FullName": "Name"})

    # Workflow schedule recover_interrupted enforces terminal status.
    wf = WorkflowStore(project).save(
        "W", [Node("s", "source", "S", params={"source_id": source.source_id}), Node("o", "output", "O", ("s",))]
    )
    ws = ScheduleStore(project, workflow=True)
    ws.save(wf.version_id, datetime.now(UTC))
    _occ, _ = ws.claim_due(datetime.now(UTC))
    assert ws.recover_interrupted({"nonterminal": {"status": "publishing", "error": None}}) == 1
    assert ws.history()[0][1] == "failed"

    # Relativize paths across tables with POSIX separators after workspace move.
    old_ws = project.workspace
    new_ws = tmp_path / "moved_ws"
    # Close handles, move workspace, and register_existing.
    shutil.move(str(old_ws), str(new_ws))
    moved = catalog.register_existing(new_ws / "project.sqlite")
    with closing(sqlite3.connect(moved.database_path)) as db:
        for (p,) in db.execute("SELECT managed_path FROM managed_revisions"):
            assert "\\" not in p


def test_r2_3_headless_worker_no_qtwidgets_catalog_validation_and_atomic_report(tmp_path):
    catalog, project, _src, _ver, _run = _make_run_project(tmp_path)
    report = tmp_path / "sub" / "worker-report.json"

    # Idle --worker-once must NOT import PySide6.QtWidgets.
    probe = (
        "import json, sys; "
        "from dataflow.app import main; "
        f"rc = main(['--worker-once', '--catalog', {str(catalog.catalog_path)!r}, "
        f"'--project-db', {str(project.database_path)!r}, '--worker-report', {str(report)!r}]); "
        "print('QTWIDGETS=' + str('PySide6.QtWidgets' in sys.modules)); "
        "sys.exit(rc)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "QTWIDGETS=False" in proc.stdout
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "idle"

    # Missing --catalog alongside --project-db must fail (never silently create).
    missing_cat = tmp_path / "does_not_exist.sqlite"
    bad = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "main.py"),
            "--worker-once",
            "--catalog",
            str(missing_cat),
            "--project-db",
            str(project.database_path),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert bad.returncode == 1 and not missing_cat.exists()


# --- R2.4: Security & I/O guards (ReDoS, oversized cell, zip-bomb/DTD, JSON guard, Parquet lock) ---


@pytest.mark.parametrize("bad_pattern", ["(a+)+", "(a|aa)+", "([a-z]+)*"])
def test_r2_4_redos_pattern_rejected_with_rule_error(bad_pattern):
    ds = Dataset.from_rows(("A",), [("aaa",)])
    with pytest.raises(RuleError):
        apply_validation(ds, {"column": "A", "check": "regex", "pattern": bad_pattern})


def test_r2_4_oversized_cell_fails_row_without_crashing():
    ds = Dataset.from_rows(("A",), [("ok",), ("x" * 10_001,)])
    flagged = apply_validation(
        ds, {"column": "A", "check": "regex", "pattern": r"[a-z]+", "on_failure": "flag"}
    )
    assert len(flagged.dataset.rows) == 2 and len(flagged.review) == 1
    excluded = apply_validation(
        ds, {"column": "A", "check": "regex", "pattern": r"[a-z]+", "on_failure": "exclude"}
    )
    assert [r.values for r in excluded.dataset.rows] == [("ok",)]


def test_r2_4_xlsx_zip_bomb_and_doctype_rejection(tmp_path):
    # High compression ratio (>100x and >1 MiB uncompressed).
    bomb_xlsx = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", b"<sst>" + (b" " * (2 * 1024 * 1024)) + b"</sst>")
    with pytest.raises(ReaderError, match="compression ratio"), open_excel(bomb_xlsx):
        pass

    # XML DOCTYPE / ENTITY rejection.
    dtd_xlsx = tmp_path / "dtd.xlsx"
    with zipfile.ZipFile(dtd_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bar">]><Types/>',
        )
    with pytest.raises(ReaderError), open_excel(dtd_xlsx):
        pass


def test_r2_4_json_recursion_and_size_guards(tmp_path, monkeypatch):
    deep_json = tmp_path / "deep.json"
    deep_json.write_text(("[" * 1200) + "1" + ("]" * 1200), encoding="utf-8")
    with pytest.raises(ReaderError), open_json(deep_json, ReadOptions()):
        pass

    small_json = tmp_path / "big.json"
    small_json.write_text('[{"A": "1"}]', encoding="utf-8")
    from dataflow.engine import extra_readers

    monkeypatch.setattr(extra_readers, "_MAX_JSON_BYTES", 2)
    with pytest.raises(ReaderError, match="size limit"), open_json(small_json, ReadOptions()):
        pass


def test_r2_4_export_query_parquet_locked_duckdb(tmp_path):
    catalog = ProjectStore(tmp_path / "catalog.sqlite")
    project = catalog.create_project("ExportQ", "", tmp_path / "projects")
    out = export_query(
        project,
        QueryResult(("ID", "Val"), ("VARCHAR", "INTEGER"), [("1", 42)], 1, False),
        tmp_path / "q.parquet",
    )
    loaded = load_dataset(out)
    assert loaded.columns == ("ID", "Val") and loaded.rows[0].values == ("1", "42")


# --- R2.5 & R3: Performance, SQL pushdown AVG precision, icon cache, safe dirty prompts ---


def test_r2_5_and_r3_ui_perf_sql_pushdown_and_icon_cache(qtbot, tmp_path, monkeypatch):
    from dataflow.ui import import_page
    from dataflow.ui.icons import icon
    from dataflow.ui.main_window import MainWindow

    catalog, project, _source, _version, run = _make_run_project(tmp_path)

    # R3: Icon cache returns identical cached QIcon for same key.
    assert icon("overview", "#abbdd1", 20) is icon("overview", "#abbdd1", 20)

    # R2.5 & R3: SQLite WAL mode + single-row AnalyticsStore.get().
    with closing(sqlite3.connect(project.database_path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    store = AnalyticsStore(project)
    assert store.get(run.run_id).run_id == run.run_id

    # R3: Exact Decimal AVG via DuckDB pushdown (1 + 2 + 2) / 3 with prec=38.
    with localcontext() as ctx:
        ctx.prec = 38
        expected_avg = Decimal(5) / Decimal(3)
    dash = Dashboard("AvgCheck", run.run_id, measure="Amount", operation="average")
    res = calculate(project, dash)
    assert isinstance(res.aggregate, Decimal)
    assert res.aggregate == expected_avg
    assert drilldown(project, dash, offset=0, limit=2)[2] == 3

    # R3: summarize() engine parity.
    matched, skipped, total, _ = summarize(
        ("Amount",), [("1",), ("2",), ("2",)], group=None, measure="Amount", operation="average"
    )
    assert (matched, skipped, total) == (3, 0, expected_avg)

    window = MainWindow(catalog, tmp_path / "default_ws")
    qtbot.addWidget(window)
    sched = window._pages["schedules"]
    sched.timer.stop()

    # R2.5: SchedulePage._timer_poll does not flash busy=True when idle.
    busy_states = []
    orig_start_poll = sched._start_poll
    monkeypatch.setattr(sched, "_start_poll", lambda *a, **kw: (busy_states.append(True), orig_start_poll(*a, **kw)))
    sched._timer_poll()
    if sched._probe_task is not None:
        qtbot.waitUntil(lambda: sched._probe_task is None, timeout=5000)
    assert not busy_states and not sched.busy

    # R2.5: ImportPage.update_controls() does not call bulk_manifest().
    calls = {"n": 0}
    monkeypatch.setattr(import_page, "bulk_manifest", lambda *a, **kw: (calls.__setitem__("n", calls["n"] + 1), None)[1])
    window.navigate("import")
    imp = window._pages["import"]
    calls["n"] = 0
    imp.update_controls()
    assert calls["n"] == 0

    # R2.5: BulkImportDialog async XLSX sheet loading.
    xlsx_path = tmp_path / "sheets.xlsx"
    wb = Workbook()
    wb.active.title = "FirstSheet"
    wb.active.append(["ID"])
    wb.active.append(["1"])
    wb.save(xlsx_path)
    wb.close()
    imp.bulk_button.click()
    dlg = imp.bulk_dialog
    dlg.add_paths([str(xlsx_path)])
    qtbot.waitUntil(lambda: not dlg._sheet_tasks and dlg.file_table.cellWidget(0, 1).isEnabled(), timeout=10000)
    assert dlg.file_table.cellWidget(0, 1).currentText() == "FirstSheet"
    dlg.close_button.click()
    qtbot.waitUntil(lambda: imp.bulk_dialog is None, timeout=5000)

    # R2.5: MainWindow.navigate() uses active_project_id() lazily without calling active_project() repeatedly.
    ap_calls = {"n": 0}
    orig_ap = catalog.active_project
    monkeypatch.setattr(catalog, "active_project", lambda: (ap_calls.__setitem__("n", ap_calls["n"] + 1), orig_ap())[1])
    window.navigate("profile")
    window.navigate("joins")
    assert ap_calls["n"] == 0


def test_r3_safe_unsaved_edit_prompts_never_block_empty_or_close(qtbot, tmp_path, monkeypatch):
    from dataflow.ui.main_window import MainWindow

    catalog, _project, source, _version, _run = _make_run_project(tmp_path)
    window = MainWindow(catalog, tmp_path / "default_ws")
    qtbot.addWidget(window)
    window._pages["schedules"].timer.stop()

    prompts = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args: (prompts.append(args[1]), QMessageBox.StandardButton.No)[1],
    )

    # PipelinePage: empty steps never prompt; non-empty dirty steps prompt on _new and cancel preserves steps.
    window.navigate("pipelines")
    pipe = window._pages["pipelines"]
    pipe.name.setText("OnlyName")
    pipe.new.click()
    assert not prompts
    pipe.steps = [Step("s1", "transformation", {"mode": "text", "columns": ["ID"], "operation": "trim"})]
    pipe.dirty = True
    pipe.new.click()
    assert len(prompts) == 1 and len(pipe.steps) == 1

    # WorkflowPage: empty nodes never prompt; non-empty dirty nodes prompt on _new and cancel preserves nodes.
    window.navigate("workflow")
    wf = window._pages["workflow"]
    wf.name.setText("OnlyWFName")
    wf.new.click()
    assert len(prompts) == 1
    wf.nodes = [Node("s", "source", "S", params={"source_id": source.source_id})]
    wf.dirty = True
    wf.new.click()
    assert len(prompts) == 2 and len(wf.nodes) == 1

    # SqlPage: empty editor never prompts; dirty non-empty editor prompts on _insert_select.
    window.navigate("sql")
    sql_p = window._pages["sql"]
    sql_p.editor.clear()
    sql_p.insert.click()
    assert len(prompts) == 2
    sql_p.editor.setPlainText("SELECT 1;")
    sql_p.dirty = True
    sql_p.insert.click()
    assert len(prompts) == 3 and sql_p.editor.toPlainText() == "SELECT 1;"

    # closeEvent NEVER prompts.
    assert window.close()
    assert len(prompts) == 3
