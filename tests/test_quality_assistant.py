from decimal import Decimal

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QListWidget, QPushButton

from dataflow.engine.dataset import Dataset
from dataflow.engine.pipeline import Step, run_pipeline
from dataflow.engine.profiling import profile_records
from dataflow.engine.quality_assistant import quality_score, suggestions
from dataflow.engine.runner import execute
from dataflow.storage.analytics import AnalyticsStore
from dataflow.storage.pipelines import PipelineStore
from dataflow.storage.sources import SourceStore
from dataflow.ui.main_window import MainWindow


def test_quality_score_and_suggestions():
    profile = profile_records(
        ("Quantity", "Product", "Email"),
        [
            ("2", "Mouse", "a@example.com"),
            ("2", "Mouse", "a@example.com"),
            ("bad", " mouse ", "invalid"),
            ("", "Keyboard", ""),
        ],
        {"Quantity": {"type": "Integer"}},
    )
    score = quality_score(profile, (1, 1, 1))
    assert [c["passed"] for c in score["components"]] == [10, 9, 3]
    assert [c["total"] for c in score["components"]] == [12, 10, 4]
    assert quality_score(profile, (1, 0, 0))["score"] == pytest.approx(100 * 10 / 12)
    rules = suggestions(profile)
    assert {r.operation for r in rules} >= {"duplicates", "validation", "transformation"}
    assert any(r.params.get("check") == "regex" for r in rules)


def test_statistical_replacement_and_cross_column_checks():
    data = Dataset.from_rows(
        ("Qty", "Price", "Total", "Start", "End"),
        [
            ("2", "4.50", "9.00", "2026-01-01", "2026-01-02"),
            ("4", "4.50", "18.00", "2026-01-03", "2026-01-01"),
            ("", "4.50", "2.00", "2026-01-01", "2026-01-01"),
        ],
    )
    result = run_pipeline(
        data,
        [
            Step("median", "missing_values", {"columns": ["Qty"], "action": "median"}),
            Step(
                "dates",
                "validation",
                {
                    "column": "End",
                    "check": "compare",
                    "other_column": "Start",
                    "comparison": "gte",
                    "comparison_type": "Date",
                    "date_format": "%Y-%m-%d",
                },
                ("median",),
            ),
            Step(
                "total",
                "validation",
                {
                    "column": "Total",
                    "check": "product",
                    "left": "Qty",
                    "right": "Price",
                    "on_failure": "flag",
                },
                ("dates",),
            ),
        ],
    )
    assert result.accepted_count == 2 and result.excluded_count == 1 and result.flagged_count == 1
    assert result.clean.rows[-1].values[0] == Decimal(3)
    mode = run_pipeline(
        Dataset.from_rows(("Status",), [("Open",), ("Closed",), ("Open",), ("",)]),
        [Step("mode", "missing_values", {"columns": ["Status"], "action": "mode"})],
    )
    assert mode.clean.rows[-1].values == ("Open",)


def test_quality_scores_persist_and_draft(phase0_legacy_workspace, qtbot):
    catalog, project = phase0_legacy_workspace
    (source,) = SourceStore(project).list_sources()
    (version,) = PipelineStore(project).list_versions()
    run = execute(project, version.version_id)
    assert run.status == "completed", run.error
    score = AnalyticsStore(project).quality_scores(run.run_id)
    assert score["before"]["rows"] == 6 and score["after"]["rows"] == 4
    assert score["after"]["score"] >= score["before"]["score"]
    window = MainWindow(catalog)
    qtbot.addWidget(window)
    window.show()
    window.navigate("profile")
    page = window._pages["profile"]
    page.scan.click()
    qtbot.waitUntil(lambda: not page.busy, timeout=15000)
    assert page.report and page.assistant.isEnabled()
    assert "Quality score" in page.score.text()
    def choose_rule():
        dialog = QApplication.activeModalWidget()
        items = dialog.findChild(QListWidget, "qualitySuggestionList")
        items.item(0).setCheckState(Qt.CheckState.Checked)
        dialog.findChild(QPushButton, "applyQualitySuggestions").click()

    QTimer.singleShot(50, choose_rule)
    page.assistant.click()
    pipeline = window._pages["pipelines"]
    assert window.current_page == "pipelines" and pipeline.dirty and pipeline.steps
    assert pipeline.source.currentData() == source.source_id
