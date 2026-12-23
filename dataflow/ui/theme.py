"""Load the shared stylesheet from the packaged application resources."""

from pathlib import Path

STYLESHEET = Path(__file__).with_name("styles.qss").read_text(encoding="utf-8")
