"""Loading screen shown while DataFlow opens the workspace."""

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QLabel, QSplashScreen, QVBoxLayout

from dataflow.ui.icons import icon


class StartupScreen(QSplashScreen):
    def __init__(self):
        background = QPixmap(420, 218)
        background.fill(QColor("#172d30"))
        super().__init__(background, Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("Starting DataFlow")
        self.setAccessibleName("Starting DataFlow")
        self.setStyleSheet("""
            QLabel { color: #b3c7c5; font-family: "Segoe UI"; font-size: 14px; }
            QLabel#startupTitle { color: #f6faf9; font-size: 28px; font-weight: 600; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo = QLabel()
        logo.setPixmap(icon("logo", "#08796b", 48).pixmap(48, 48))
        title = QLabel("DataFlow")
        title.setObjectName("startupTitle")
        self.status = QLabel("Starting DataFlow…")
        for label in (logo, title, self.status):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label)

    def mousePressEvent(self, event):
        # Keep the loading screen visible until the workspace is ready.
        event.accept()

    def close_after_first_paint(self, window):
        window.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Paint:
            watched.removeEventFilter(self)
            # Let Qt finish drawing the workspace before revealing it.
            QTimer.singleShot(0, self.close)
        return super().eventFilter(watched, event)
