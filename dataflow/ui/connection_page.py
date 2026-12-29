"""Database profile editor and explicit snapshot and publication controls."""

import json
from dataclasses import replace

from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QSpinBox,
)

from dataflow.storage.connections import (
    SSL_MODES,
    Connection,
    ConnectionStore,
    inspect_columns,
    inspect_tables,
    redact_secret,
)
from dataflow.storage.sources import SourceStore
from dataflow.ui.data_widgets import DataPage, data_table, fill_table
from dataflow.ui.pages import PAGES, fields, label, make_button


class ConnectionPage(DataPage):
    def __init__(self):
        super().__init__(PAGES["connections"])
        self.profiles = QComboBox()
        self.name = QLineEdit()
        self.kind = QComboBox()
        self.kind.addItems(("SQLite", "PostgreSQL", "DuckDB"))
        self.database = QLineEdit()
        self.host = QLineEdit("localhost")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(5432)
        self.user = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.sslmode = QComboBox()
        self.sslmode.addItems(SSL_MODES)
        self.sslmode.setCurrentText("prefer")
        self.content.addLayout(
            fields(
                ("Saved connection", self.profiles),
                ("Profile name", self.name),
                ("Engine", self.kind),
            )
        )
        self.content.addLayout(
            fields(
                ("Database name or SQLite path", self.database),
                ("Host", self.host),
                ("Port", self.port),
            )
        )
        self.content.addLayout(
            fields(
                ("User", self.user),
                ("Password (session only)", self.password),
                ("SSL mode", self.sslmode),
            )
        )
        self.browse = make_button("Browse database file", "databaseBrowse", self._browse)
        self.save = make_button("Save profile", "databaseSave", self._save)
        self.test = make_button("Test & browse tables", "databaseTest", self._test, primary=True)
        row = QHBoxLayout()
        for button in (self.browse, self.save, self.test):
            row.addWidget(button)
        self.content.addLayout(row)
        self.content.addWidget(
            label(
                "Database inspection and extraction use read-only transactions. Passwords are never saved.",
                "cardText",
                True,
            )
        )
        self.tables = QComboBox()
        self.refresh = QComboBox()
        self.content.addLayout(
            fields(("Table / view", self.tables), ("Earlier snapshot to refresh", self.refresh))
        )
        self.columns = make_button("Inspect columns", "databaseColumns", self._columns)
        self.extract = make_button(
            "Extract managed source", "databaseExtract", self._extract, primary=True
        )
        self.impact = make_button("Check schema changes", "databaseImpact", self._impact)
        row = QHBoxLayout()
        for button in (self.columns, self.extract, self.impact):
            row.addWidget(button)
        self.content.addLayout(row)
        self.table = data_table("databaseColumns")
        self.content.addWidget(self.table)
        self.content.addWidget(
            label(
                "Publish a registered source to an explicitly selected database table",
                "sectionHeading",
            )
        )
        self.source = QComboBox()
        self.schema = QLineEdit("main")
        self.destination = QLineEdit()
        self.mode = QComboBox()
        self.mode.addItems(("Create new table", "Append to existing table"))
        self.content.addLayout(
            fields(
                ("Source", self.source),
                ("Schema", self.schema),
                ("Table", self.destination),
                ("Mode", self.mode),
            )
        )
        self.publish = make_button("Publish to database", "databasePublish", self._publish)
        self.content.addWidget(self.publish)
        self.content.addWidget(self.notice)
        self.publication_history = make_button(
            "Publication history", "databasePublicationHistory", self._publications
        )
        self.content.addWidget(self.publication_history)
        self.content.addStretch()
        self.profiles.currentIndexChanged.connect(self._load)
        self.kind.currentTextChanged.connect(self._kind)
        self.tables.currentIndexChanged.connect(self._refresh_options)
        self.refresh.currentIndexChanged.connect(self.update_controls)
        self.source.currentIndexChanged.connect(self.update_controls)
        self.set_project(None)

    def set_project(self, project):
        if self.project and project and self.project.project_id == project.project_id:
            self.project = project
            return
        self.generation += 1
        self.project = project
        for w in (self.profiles, self.kind, self.tables, self.refresh, self.source, self.mode):
            w.blockSignals(True)
        try:
            self.name.clear()
            self.kind.setCurrentText("SQLite")
            self.database.clear()
            self.host.setText("localhost")
            self.port.setValue(5432)
            self.user.clear()
            self.password.clear()
            self.sslmode.setCurrentText("prefer")
            self.schema.setText("main")
            self.destination.clear()
            self.mode.setCurrentIndex(0)
            self.tables.clear()
            self.refresh.clear()
            fill_table(self.table, (), ())
            self.notice.clear()
        finally:
            for w in (self.profiles, self.kind, self.tables, self.refresh, self.source, self.mode):
                w.blockSignals(False)
        self.refresh_sources()

    def _profile_index(self, profile):
        if profile:
            for index in range(1, self.profiles.count()):
                item = self.profiles.itemData(index)
                if item and item.connection_id == profile.connection_id:
                    return index
        return 0

    def refresh_sources(self):
        if self.busy:
            return
        selected = self.profiles.currentData()
        self.profiles.blockSignals(True)
        self.profiles.clear()
        self.profiles.addItem("New connection", None)
        self.source.clear()
        self.source.addItem("Choose source", None)
        if self.project:
            for profile in ConnectionStore(self.project).list():
                self.profiles.addItem(profile.name, profile)
            for source in SourceStore(self.project).list_sources():
                self.source.addItem(source.title, source)
        self.profiles.setCurrentIndex(self._profile_index(selected))
        self.profiles.blockSignals(False)
        self._refresh_options()

    def _kind(self):
        self.schema.setText("main" if self.kind.currentText() != "PostgreSQL" else "public")
        self.tables.clear()
        self.update_controls()

    def _load(self):
        profile = self.profiles.currentData()
        self.password.clear()
        self.tables.clear()
        if profile:
            self.name.setText(profile.name)
            self.kind.setCurrentText(profile.kind)
            self.database.setText(profile.database)
            self.host.setText(profile.host)
            self.port.setValue(profile.port)
            self.user.setText(profile.user)
            self.sslmode.setCurrentText(
                profile.sslmode if profile.sslmode in SSL_MODES else "prefer"
            )
        self._refresh_options()

    def _profile(self):
        current = self.profiles.currentData()
        return Connection(
            self.name.text().strip(),
            self.kind.currentText(),
            self.database.text().strip(),
            self.host.text().strip(),
            self.port.value(),
            self.user.text().strip(),
            current.connection_id if current else "",
            self.sslmode.currentText(),
        )

    def _browse(self):
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Select database file",
            "",
            "Database (*.db *.sqlite *.sqlite3 *.duckdb);;All files (*)",
        )
        if filename:
            self.database.setText(filename)

    def _save(self):
        try:
            profile = ConnectionStore(self.project).save(self._profile())
            self.refresh_sources()
            self.profiles.setCurrentIndex(self._profile_index(profile))
            self.notice.setText("Saved connection profile.")
        except Exception as exc:  # noqa: BLE001 - report operation failure
            self.notice.setText(str(exc))

    @staticmethod
    def _protected(operation, password):
        try:
            return operation()
        except Exception as exc:  # noqa: BLE001 - redact credentials at the UI boundary
            raise ValueError(redact_secret(exc, password)) from None

    def _test(self):
        profile, password = self._profile(), self.password.text()

        def ready(tables):
            self.tables.clear()
            for schema, table in tables:
                self.tables.addItem(f"{schema}.{table}", (schema, table))
            self.notice.setText(f"Connection succeeded. {len(tables)} accessible tables and views.")
            self._refresh_options()

        self.run_task(
            lambda: self._protected(lambda: inspect_tables(profile, password), password),
            ready,
            "Connecting…",
        )

    def _refresh_options(self):
        self.refresh.clear()
        self.refresh.addItem("New snapshot", None)
        profile, target = self.profiles.currentData(), self.tables.currentData()
        if self.project and profile and target:
            seen = set()
            for item in ConnectionStore(self.project).extraction_history():
                if (
                    item["connection_id"] == profile.connection_id
                    and (item["schema_name"], item["table_name"]) == tuple(target)
                    and item["source_id"] not in seen
                ):
                    self.refresh.addItem(
                        f"{item['created_at']} · {item['source_id'][:8]}", item["source_id"]
                    )
                    seen.add(item["source_id"])
        self.update_controls()

    def _columns(self):
        profile, password = self._profile(), self.password.text()
        schema, table = self.tables.currentData()
        self.run_task(
            lambda: self._protected(
                lambda: inspect_columns(profile, schema, table, password), password
            ),
            lambda result: fill_table(self.table, ("Column", "Database type"), result),
            "Inspecting schema…",
        )

    def _impact(self):
        profile, password = self._profile(), self.password.text()
        schema, table = self.tables.currentData()
        source_id = self.refresh.currentData()
        project = self.project

        def compare():

            from dataflow.engine.dataset import Dataset
            from dataflow.engine.pipeline import validate_pipeline
            from dataflow.engine.schema_guard import compare_columns
            from dataflow.engine.workflow import evaluate
            from dataflow.storage.pipelines import PipelineStore
            from dataflow.storage.workflows import WorkflowStore

            baseline = next(
                i
                for i in ConnectionStore(project).extraction_history()
                if i["source_id"] == source_id
            )
            old = dict(json.loads(baseline["columns_json"]))
            current = dict(inspect_columns(profile, schema, table, password))
            changes, _ = compare_columns(tuple(old), tuple(current))
            rows = [(c.kind, c.column, c.detail) for c in changes]
            rows.extend(
                ("Type changed", c, f"{old[c]} → {current[c]}")
                for c in old.keys() & current.keys()
                if old[c] != current[c]
            )
            for version in PipelineStore(project).list_versions():
                if version.source_id == source_id:
                    try:
                        validate_pipeline(Dataset.from_rows(current, []), version.steps)
                        detail = "Candidate passes rule preflight"
                    except ValueError as exc:
                        detail = str(exc)
                    rows.append(
                        ("Pipeline impact", f"{version.name} v{version.version_no}", detail)
                    )
            candidate = next(
                (
                    source
                    for source in SourceStore(project).list_sources()
                    if source.source_id == source_id
                ),
                None,
            )
            for version in WorkflowStore(project).list_versions():
                affected = [
                    n
                    for n in version.nodes
                    if n.kind == "source" and n.params.get("source_id") == source_id
                ]
                if affected and candidate:
                    trial = [
                        replace(n, params={k: v for k, v in n.params.items() if k != "revision"})
                        if n in affected
                        else n
                        for n in version.nodes
                    ]
                    try:
                        evaluate(
                            project,
                            trial,
                            schema_only=True,
                            source_overrides={
                                source_id: replace(candidate, columns=tuple(current))
                            },
                        )
                        detail = "Candidate passes workflow preflight"
                    except ValueError as exc:
                        detail = str(exc)
                    rows.append(
                        ("Workflow impact", f"{version.name} v{version.version_no}", detail)
                    )
            return rows

        self.run_task(
            lambda: self._protected(compare, password),
            lambda rows: fill_table(self.table, ("Change", "Column / version", "Detail"), rows),
            "Comparing live schema…",
        )

    def _extract(self):
        profile, password, project = self._profile(), self.password.text(), self.project
        schema, table = self.tables.currentData()
        refresh = self.refresh.currentData()
        if not profile.connection_id:
            self.notice.setText("Save the connection profile before extracting.")
            return

        def ready(result):
            self.notice.setText(f"Registered {result[1]} rows as {result[0].title}.")
            self.task.finished.connect(self.refresh_sources)

        self.run_task(
            lambda: self._protected(
                lambda: ConnectionStore(project).extract(
                    profile, schema, table, password, refresh_source_id=refresh
                ),
                password,
            ),
            ready,
            "Extracting database snapshot…",
        )

    def _publish(self):
        profile, password, project = self._profile(), self.password.text(), self.project
        source = self.source.currentData()
        schema, table, append = (
            self.schema.text(),
            self.destination.text(),
            self.mode.currentIndex() == 1,
        )
        if not table.strip():
            self.notice.setText("Enter a destination table.")
            return
        if (
            QMessageBox.question(
                self,
                "Confirm database publication",
                f"{self.mode.currentText()} {schema}.{table} in {profile.database}?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.run_task(
            lambda: self._protected(
                lambda: ConnectionStore(project).publish(
                    profile, schema, table, source, password, append=append
                ),
                password,
            ),
            lambda count: self.notice.setText(f"Committed {count} rows to {schema}.{table}."),
            "Publishing in a database transaction…",
        )

    def _publications(self):
        rows = ConnectionStore(self.project).publications()
        fill_table(
            self.table,
            ("Time", "Table", "Status", "Rows", "Detail"),
            [
                (
                    r["created_at"],
                    f"{r['schema_name']}.{r['table_name']}",
                    r["status"],
                    r["rows"],
                    r["detail"] or "",
                )
                for r in rows
            ],
        )

    def update_controls(self, *_):
        enabled = bool(self.project and not self.busy)
        postgres = self.kind.currentText() == "PostgreSQL"
        for widget in (
            self.profiles,
            self.name,
            self.kind,
            self.database,
            self.save,
            self.test,
            self.tables,
            self.refresh,
            self.source,
            self.schema,
            self.destination,
            self.mode,
        ):
            widget.setEnabled(enabled)
        for widget in (self.host, self.port, self.user, self.password, self.sslmode):
            widget.setEnabled(enabled and postgres)
        self.browse.setEnabled(enabled and not postgres)
        target = bool(enabled and self.tables.currentData())
        self.columns.setEnabled(target)
        self.extract.setEnabled(target and self.profiles.currentData() is not None)
        self.impact.setEnabled(target and self.refresh.currentData() is not None)
        self.publication_history.setEnabled(enabled)
        self.publish.setEnabled(enabled and self.source.currentData() is not None)
