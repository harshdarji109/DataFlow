"""Load the shared stylesheet from the packaged application resources."""

from pathlib import Path

_DIRECTORY = Path(__file__).resolve().parent
STYLESHEET = (_DIRECTORY / "styles.qss").read_text(encoding="utf-8").replace(
    "@controls@", (_DIRECTORY / "controls").as_posix()
)
