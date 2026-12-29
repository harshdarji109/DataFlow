"""Load the shared stylesheet and centralized semantic UI/chart color tokens."""

from pathlib import Path

_DIRECTORY = Path(__file__).resolve().parent
STYLESHEET = (_DIRECTORY / "styles.qss").read_text(encoding="utf-8").replace(
    "@controls@", (_DIRECTORY / "controls").as_posix()
)

CHART_PALETTE = {
    "empty": "#52637a",
    "bar_axis": "#cbd5dd",
    "vertical_axis": "#a7bac4",
    "label": "#17394a",
    "value": "#52637a",
    "positive": "#007867",
    "negative": "#8194a9",
}

SQL_KEYWORD_COLOR = "#075aa4"
SQL_STRING_COLOR = "#007362"
SQL_COMMENT_COLOR = "#64758a"

WORKFLOW_NODE_FILL = "#e8f0f5"
WORKFLOW_NODE_SELECTED_FILL = "#d3ebe4"
WORKFLOW_NODE_BORDER = "#728b9d"
WORKFLOW_NODE_SELECTED_BORDER = "#006c5e"
WORKFLOW_EDGE_COLOR = "#71869b"

LINEAGE_BG = "#f5f7fa"
LINEAGE_CARD_FILL = "#ffffff"
LINEAGE_CARD_BORDER = "#a5b3c2"
LINEAGE_HEADING = "#006c5e"
LINEAGE_TEXT = "#18283a"
LINEAGE_ARROW = "#007362"

