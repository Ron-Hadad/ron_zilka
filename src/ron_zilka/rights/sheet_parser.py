"""Parse a municipal rights sheet PDF into a `ParsedSheet`.

The sheet is a sequence of sections, each opening with a full-width grey heading. Tables
start with a header row whose cell x-ranges define the columns for every following row
(including rows continued on later pages). Rights rows are followed by an optional
"הערה לזכות" label and a note box; long notes spill onto the next page without a frame.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date

from ron_zilka.rights.models import (
    Alert,
    ParsedSheet,
    PlanEntry,
    PlanScope,
    PlanStatus,
    PolicyEntry,
    RightItem,
)
from ron_zilka.rights.pdf_layout import Block, read_blocks

PARSER_VERSION = 2

SECTION_MIN_WIDTH_PT = 400.0
ROW_TOLERANCE_PT = 1.5
COLUMN_EDGE_TOLERANCE_PT = 3.0

LOT = "פרטי קרקע"
ALERTS = "התראות"
PLANS_IN_FORCE = "תכניות בתוקף"
PLANS_IN_PLANNING = "תכניות בתכנון"
POLICIES = "מסמכי מדיניות"
LAND_USE = "יעוד קרקע"
RIGHTS = "פירוט זכויות"

_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_FOOTER_CODE = re.compile(r"^\d{14,}_\d+$")
_STREET = re.compile(
    r"^(?:רחוב\s+)?(?P<street>.+?)\s*\(\s*(?P<code>\d+)\s*\)\s*(?P<house>[0-9]+\S*)?"
)
_ROAD_WIDTH = re.compile(r"רוחב דרך\s*(\d+(?:\.\d+)?)")
_BUILDING_LINE = re.compile(r"קו בניין\s*(\d+(?:\.\d+)?)")
_GUSH_STATUS = re.compile(r"^\d+\s+(\D.*)$")
_NOTE_LABELS = frozenset({"הערהלזכות", "הערהלהתראה", "הערהלמגרש"})

Row = list[Block]


def _norm(text: str) -> str:
    """Header text without quotes, backticks and spaces, for robust comparisons."""
    return re.sub(r"[\s`'\"״׳]", "", text)


def _parse_date(text: str | None) -> date | None:
    if not text or not (match := _DATE.search(text)):
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _parse_number(text: str | None) -> float | None:
    if not text:
        return None
    match = _NUMBER.fullmatch(text.strip())
    return float(match.group(0)) if match else None


def _rows(blocks: Iterable[Block]) -> list[Row]:
    rows: list[Row] = []
    for block in blocks:
        if (
            rows
            and block.framed
            and rows[-1][0].framed
            and rows[-1][0].page == block.page
            and abs(rows[-1][0].top - block.top) < ROW_TOLERANCE_PT
        ):
            rows[-1].append(block)
        else:
            rows.append([block])
    for row in rows:
        row.sort(key=lambda b: -b.x1)
    return rows


@dataclass(frozen=True)
class _Column:
    key: str
    x0: float
    x1: float


def _overlap(block: Block, column: _Column) -> float:
    return min(block.x1, column.x1) - max(block.x0, column.x0)


def _assign(row: Row, columns: list[_Column]) -> dict[str, str]:
    values: dict[str, str] = {}
    for block in row:
        column = max(columns, key=lambda c: _overlap(block, c))
        if _overlap(block, column) <= 0:
            continue
        previous = values.get(column.key)
        values[column.key] = f"{previous} {block.text}" if previous else block.text
    return values


def _plan_column(header: str) -> str:
    text = _norm(header)
    if "מבא" in text:
        return "mavat_number"
    if "77" in text:
        return "section_77_on"
    if "78" in text:
        return "section_78_on"
    if "מתן" in text and "תוקף" in text:
        return "approved_on"
    if "הפקדה" in text or "העברהלהערות" in text:
        return "deposited_on"
    if "ילקוט" in text or "י.פ" in text:
        return "publication"
    if text.startswith("שם"):
        return "name"
    return "number"


_RIGHTS_COLUMNS = {
    "זכות": "right",
    "מבנה": "structure",
    "קומה": "floor",
    "מיקום": "location",
    "ערך": "value_text",
    "יחידה": "unit",
    "מאפיין": "qualifier",
    "שימוש": "use",
    "תוכנית": "plan",
}


def _lot_column(header: str) -> str:
    text = _norm(header)
    if "לחישוב" in text:
        return "rights_area"
    if text.startswith("שטח"):
        return "lot_area"
    return {"גוש": "gush", "חלקה": "helka", "מגרש": "migrash"}.get(text, text)


def _alert_column(header: str) -> str:
    text = _norm(header)
    if text.startswith("תוכנית"):
        return "plan"
    if text.startswith("גובה"):
        return "height"
    if text.startswith("הגבלות"):
        return "restrictions"
    return "name"


def _policy_column(header: str) -> str:
    text = _norm(header)
    if text.startswith("שם"):
        return "name"
    if "החלטה" in text:
        return "decision"
    if "תאריך" in text:
        return "approved_on"
    return "number"


def _land_use_column(header: str) -> str:
    return "plan" if "תכנית" in _norm(header) else "land_use"


# Each table's header row starts (on the right) with one of these texts.
_HEADER_STARTS = {
    LOT: ("גוש", _lot_column),
    ALERTS: ("התראה", _alert_column),
    PLANS_IN_FORCE: ("מסתוכנית", _plan_column),
    PLANS_IN_PLANNING: ("מסתוכנית", _plan_column),
    POLICIES: ("מסמדיניות", _policy_column),
    LAND_USE: ("יעודקרקע", _land_use_column),
    RIGHTS: ("זכות", lambda header: _RIGHTS_COLUMNS.get(_norm(header), _norm(header))),
}


def _plan_scope(title: str) -> PlanScope | None:
    if "מקומיות" in title:
        return PlanScope.LOCAL
    if "כלל עירוניות" in title:
        return PlanScope.CITYWIDE
    if "ארציות" in title or "מחוזיות" in title:
        return PlanScope.NATIONAL
    return None


@dataclass
class _ItemDraft:
    values: dict[str, str]
    notes: list[str] = field(default_factory=list)


@dataclass
class _State:
    section: str | None = None
    columns: list[_Column] | None = None
    plan_scope: PlanScope | None = None

    option_label: str | None = None
    produced_on: date | None = None
    gush_status: str | None = None
    street_line: str | None = None
    lot_values: dict[str, str] = field(default_factory=dict)
    lot_notes: list[str] = field(default_factory=list)
    alerts: list[_ItemDraft] = field(default_factory=list)
    plans: list[PlanEntry] = field(default_factory=list)
    policies: list[PolicyEntry] = field(default_factory=list)
    land_uses: list[str] = field(default_factory=list)
    items: list[_ItemDraft] = field(default_factory=list)
    sections: dict[str, list[str]] = field(default_factory=dict)


def _is_section_heading(row: Row) -> bool:
    return len(row) == 1 and row[0].shaded and row[0].x1 - row[0].x0 >= SECTION_MIN_WIDTH_PT


def _header_columns(row: Row, section: str) -> list[_Column] | None:
    spec = _HEADER_STARTS.get(section)
    if spec is None or not row[0].framed:
        return None
    start, column_key = spec
    if _norm(row[0].text) != start:
        return None
    return [_Column(column_key(block.text), block.x0, block.x1) for block in row]


def _handle_header_area(state: _State, row: Row) -> None:
    for block in row:
        text = block.text
        if text.startswith("תאריך הפקה"):
            state.produced_on = _parse_date(text)
        elif text.startswith("אופציה מבוקשת"):
            state.option_label = text.split(":", 1)[-1].strip() or None
        elif block.shaded and (match := _GUSH_STATUS.match(text)):
            state.gush_status = match.group(1).strip()


def _is_data_row(state: _State, row: Row) -> bool:
    """Data rows fill the table's first (rightmost) column; note boxes stop short of it."""
    return (
        state.columns is not None
        and row[0].framed
        and abs(row[0].x1 - state.columns[0].x1) <= COLUMN_EDGE_TOLERANCE_PT
    )


def _handle_note(state: _State, row: Row) -> None:
    """Note labels, note boxes and note text spilled onto the next page."""
    text = "\n".join(block.paragraph for block in row)
    if len(row) == 1 and _norm(text) in _NOTE_LABELS:
        return
    if state.section == LOT:
        if state.columns is None:
            state.street_line = state.street_line or row[0].text
        else:
            state.lot_notes.append(text)
        return
    drafts = state.items if state.section == RIGHTS else state.alerts
    if drafts:
        drafts[-1].notes.append(text)


def _handle_table_row(state: _State, row: Row) -> None:
    section = state.section
    assert section is not None
    if len(row) == 1 and section in (PLANS_IN_FORCE, PLANS_IN_PLANNING, POLICIES):
        title = row[0].text
        if (scope := _plan_scope(title)) is not None:
            state.plan_scope = scope
            state.columns = None
            return
        if "לחץ כאן" in title or not row[0].framed:
            return
    if (columns := _header_columns(row, section)) is not None:
        state.columns = columns
        return
    if section in (ALERTS, RIGHTS, LOT) and not _is_data_row(state, row):
        _handle_note(state, row)
        return
    if state.columns is None:
        return
    values = _assign(row, state.columns)
    if section == LOT:
        # Some lots add a plot table ("מס' מגרש בתוכנית") under the lot row, in the same columns.
        if values.get("gush") and not state.lot_values:
            state.lot_values = values
    elif section == ALERTS and values.get("name"):
        state.alerts.append(_ItemDraft(values))
    elif section == RIGHTS and values.get("right"):
        state.items.append(_ItemDraft(values))
    elif section in (PLANS_IN_FORCE, PLANS_IN_PLANNING) and values.get("number"):
        state.plans.append(_plan(values, section, state.plan_scope))
    elif section == POLICIES and values.get("number"):
        state.policies.append(
            PolicyEntry(
                number=values["number"],
                name=values.get("name"),
                decision=values.get("decision"),
                approved_on=_parse_date(values.get("approved_on")),
            )
        )
    elif section == LAND_USE and values.get("land_use"):
        state.land_uses.append(values["land_use"])


def _plan(values: dict[str, str], section: str, scope: PlanScope | None) -> PlanEntry:
    return PlanEntry(
        number=values["number"],
        scope=scope or PlanScope.LOCAL,
        status=PlanStatus.IN_FORCE if section == PLANS_IN_FORCE else PlanStatus.IN_PLANNING,
        name=values.get("name"),
        mavat_number=values.get("mavat_number"),
        deposited_on=_parse_date(values.get("deposited_on")),
        approved_on=_parse_date(values.get("approved_on")),
        section_77_on=_parse_date(values.get("section_77_on")),
        section_78_on=_parse_date(values.get("section_78_on")),
        publication=values.get("publication"),
    )


def _free_text(state: _State, row: Row) -> None:
    assert state.section is not None
    lines = [
        line for block in row for line in block.lines if line and not _FOOTER_CODE.fullmatch(line)
    ]
    if lines:
        state.sections.setdefault(state.section, []).append("\n".join(lines))


def _right_item(position: int, draft: _ItemDraft) -> RightItem:
    values = draft.values
    value_text = values.get("value_text")
    return RightItem(
        position=position,
        right=values["right"],
        structure=values.get("structure"),
        floor=values.get("floor"),
        location=values.get("location"),
        value_text=value_text,
        value=_parse_number(value_text),
        unit=values.get("unit"),
        qualifier=values.get("qualifier"),
        use=values.get("use"),
        plan=values.get("plan"),
        note="\n".join(draft.notes) or None,
    )


@dataclass(frozen=True)
class _StreetLine:
    """ "רחוב יהודה המכבי (502) 12 רוחב דרך 15 מ` קו בניין 4 מ`"."""

    street: str | None = None
    street_code: int | None = None
    house_number: str | None = None
    road_width_m: float | None = None
    front_line_m: float | None = None

    @classmethod
    def parse(cls, line: str | None) -> "_StreetLine":
        if not line:
            return cls()
        address = line.split("רוחב דרך", 1)[0].split("קו בניין", 1)[0].strip()
        street = _STREET.match(address)
        width = _ROAD_WIDTH.search(line)
        building_line = _BUILDING_LINE.search(line)
        return cls(
            street=street.group("street").strip() if street else None,
            street_code=int(street.group("code")) if street else None,
            house_number=street.group("house") if street else None,
            road_width_m=float(width.group(1)) if width else None,
            front_line_m=float(building_line.group(1)) if building_line else None,
        )


def parse_blocks(blocks: Iterable[Block]) -> ParsedSheet:
    state = _State()
    for row in _rows(blocks):
        if _is_section_heading(row):
            state.section = row[0].text
            state.columns = None
            state.plan_scope = None
            continue
        if state.section is None:
            _handle_header_area(state, row)
        elif state.section in _HEADER_STARTS:
            _handle_table_row(state, row)
        else:
            _free_text(state, row)

    lot = state.lot_values
    street = _StreetLine.parse(state.street_line)
    return ParsedSheet(
        parser_version=PARSER_VERSION,
        option_label=state.option_label,
        produced_on=state.produced_on,
        gush_status=state.gush_status,
        street=street.street,
        street_code=street.street_code,
        house_number=street.house_number,
        road_width_m=street.road_width_m,
        front_line_m=street.front_line_m,
        migrash=lot.get("migrash"),
        lot_area_sqm=_parse_number(lot.get("lot_area")),
        rights_area_sqm=_parse_number(lot.get("rights_area")),
        lot_notes=state.lot_notes,
        alerts=[
            Alert(
                name=draft.values["name"],
                plan=draft.values.get("plan"),
                height=draft.values.get("height"),
                restrictions=draft.values.get("restrictions"),
                note="\n".join(draft.notes) or None,
            )
            for draft in state.alerts
        ],
        plans=state.plans,
        policies=state.policies,
        land_uses=state.land_uses,
        items=[_right_item(position, draft) for position, draft in enumerate(state.items)],
        sections={title: "\n".join(parts) for title, parts in state.sections.items()},
    )


def parse_sheet(pdf_bytes: bytes) -> ParsedSheet:
    return parse_blocks(read_blocks(pdf_bytes))
