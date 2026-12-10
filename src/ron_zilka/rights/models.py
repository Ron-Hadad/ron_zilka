"""Typed records for approved building rights read from municipal rights sheets."""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class PlanScope(StrEnum):
    LOCAL = "local"
    CITYWIDE = "citywide"
    NATIONAL = "national"


class PlanStatus(StrEnum):
    IN_FORCE = "in_force"
    IN_PLANNING = "in_planning"


class RightsModel(StrEnum):
    """How the governing plan expresses floor area."""

    PERCENT = "percent"
    VOLUMETRIC = "volumetric"
    MIXED = "mixed"
    UNKNOWN = "unknown"


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True)


class SheetOption(_Record):
    """One report variant offered for a parcel, e.g. "בנין חדש" or "בנין קיים"."""

    code: str
    label: str


class SheetIndex(_Record):
    """The options page of a parcel's rights sheet."""

    gush: int
    helka: int
    migrash: int | None = None
    gush_status: str | None = None
    status_code: str = "0"
    options: list[SheetOption] = Field(default_factory=list)

    @property
    def report_helka(self) -> int:
        """Lots made of several parcels are reported under the lot (migrash) number."""
        return self.migrash or self.helka


class PlanEntry(_Record):
    number: str
    scope: PlanScope
    status: PlanStatus
    name: str | None = None
    mavat_number: str | None = None
    deposited_on: date | None = None
    approved_on: date | None = None
    section_77_on: date | None = None
    section_78_on: date | None = None
    publication: str | None = None


class PolicyEntry(_Record):
    number: str
    name: str | None = None
    decision: str | None = None
    approved_on: date | None = None


class Alert(_Record):
    name: str
    plan: str | None = None
    height: str | None = None
    restrictions: str | None = None
    note: str | None = None


class RightItem(_Record):
    """One row of the "פירוט זכויות" table, with the note printed under it."""

    position: int
    right: str
    structure: str | None = None
    floor: str | None = None
    location: str | None = None
    value_text: str | None = None
    value: float | None = None
    unit: str | None = None
    qualifier: str | None = None
    use: str | None = None
    plan: str | None = None
    note: str | None = None


class ParsedSheet(_Record):
    """Everything read from one rights PDF."""

    parser_version: int
    option_label: str | None = None
    produced_on: date | None = None
    gush_status: str | None = None
    street: str | None = None
    street_code: int | None = None
    house_number: str | None = None
    road_width_m: float | None = None
    front_line_m: float | None = None
    migrash: str | None = None
    lot_area_sqm: float | None = None
    rights_area_sqm: float | None = None
    lot_notes: list[str] = Field(default_factory=list)
    alerts: list[Alert] = Field(default_factory=list)
    plans: list[PlanEntry] = Field(default_factory=list)
    policies: list[PolicyEntry] = Field(default_factory=list)
    land_uses: list[str] = Field(default_factory=list)
    items: list[RightItem] = Field(default_factory=list)
    sections: dict[str, str] = Field(
        default_factory=dict,
        description="Free-text sections such as permitted uses and permit conditions.",
    )


class ParcelContext(_Record):
    """Facts about a parcel and what stands on it today, from the municipal GIS.

    Geometry is WKT in Israeli TM Grid (EPSG:2039), so coordinates are metres.
    """

    polygon_wkt: str | None = None
    streets_wkt: str | None = None
    registered_area_sqm: float | None = None
    existing_buildings: int | None = None
    existing_max_floors: int | None = None
    existing_year_built: int | None = None
    existing_footprint_sqm: float | None = None
    existing_built_sqm: float | None = None
    permits_count: int | None = None
    last_permit_on: date | None = None
    last_permit_number: str | None = None
    last_permit_units: int | None = None
    has_tama38_permit: bool | None = None
    preservation: bool | None = None
    preservation_name: str | None = None
    white_city_zone: str | None = None
    tama38_zone: str | None = None


class RightsSummary(_Record):
    """Headline numbers derived from a parsed sheet (and, when needed, the parcel shape)."""

    rights_model: RightsModel = RightsModel.UNKNOWN
    rights_plan: str | None = None
    max_floors: int | None = None
    max_units: int | None = None
    total_area_pct: float | None = None
    total_area_sqm: float | None = None
    area_is_estimate: bool = False
    estimate_method: str | None = None
    estimate_confidence: str | None = None
    density_factor_sqm: float | None = None
    side_line_m: float | None = None
    rear_line_m: float | None = None
    assumptions: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    governing_plans: list[str] = Field(default_factory=list)
