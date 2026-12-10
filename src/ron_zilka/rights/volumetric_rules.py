"""Per-plan rules for estimating floor area under volumetric (נפחי) plans.

Only plans whose regulations were checked are listed. Values printed on a parcel's own rights
sheet (building lines, floors, density factor) always take precedence over these defaults.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class VolumetricRules:
    plan: str
    density_factor_sqm: float
    coverage_cap_share: float
    coverage_cap_min_lot_sqm: float
    ground_floor_front_strip_m: float
    roof_front_setback_m: float
    roof_rear_setback_m: float
    roof_second_front_setback_m: float
    low_rise_max_floors: int
    low_rise_roof_front_setback_m: float
    low_rise_roof_second_front_setback_m: float
    default_front_line_m: float
    default_side_line_m: float
    default_rear_line_m: float
    roof_floors: int = 1


# תא/3729/א (רובע 4), sections 4.1.2 and chapter 5:
# - area above ground = coverage between building lines x typical floors, plus the ground floor
#   (3 m open strip at the front) and the partial roof floor (4.1.2א(2), 5(1));
# - the floor count includes the ground floor, plus one roof floor (4.1.2ב(2));
# - coverage is capped at 50% of lots of 750 m² or more (4.1.2א(2)ב);
# - roof setbacks 3 m front and 2 m rear; corner lots 3 m from one front and 2 m from the
#   other; low-rise lots 2 m and 1.2 m (4.1.2י);
# - units = above-ground area / density factor, halves rounded up (4.1.2ג); 90 m² unless the
#   sheet states another factor (e.g. 65 on יהודה המכבי).
RULES: dict[str, VolumetricRules] = {
    "3729א": VolumetricRules(
        plan="3729א",
        density_factor_sqm=90.0,
        coverage_cap_share=0.5,
        coverage_cap_min_lot_sqm=750.0,
        ground_floor_front_strip_m=3.0,
        roof_front_setback_m=3.0,
        roof_rear_setback_m=2.0,
        roof_second_front_setback_m=2.0,
        low_rise_max_floors=4,
        low_rise_roof_front_setback_m=2.0,
        low_rise_roof_second_front_setback_m=1.2,
        default_front_line_m=4.0,
        default_side_line_m=3.0,
        default_rear_line_m=5.0,
    ),
}


def rules_for(plan: str | None) -> VolumetricRules | None:
    return RULES.get(plan) if plan else None
