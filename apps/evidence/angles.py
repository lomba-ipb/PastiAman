"""Required photo angles, regions, and Bahasa Indonesia labels for guided capture."""

from dataclasses import dataclass
from typing import Literal, get_args

DEFAULT_CATEGORY = "shoes"

ShoeAngle = Literal["front", "back", "left", "right", "top", "sole"]
REQUIRED_ANGLES: dict[str, tuple[str, ...]] = {"shoes": get_args(ShoeAngle)}

ShoeRegion = Literal[
    "TOE_BOX", "FRONT_OUTSOLE_EDGE", "HEEL_COUNTER", "REAR_OUTSOLE_EDGE",
    "TOE", "HEEL", "SIDE_PANEL", "MIDSOLE", "UPPER", "OPENING",
    "FOREFOOT_TREAD", "MIDFOOT_TREAD", "HEEL_TREAD",
]
_SIDE: tuple[ShoeRegion, ...] = ("TOE", "HEEL", "SIDE_PANEL", "MIDSOLE")
SHOE_REGIONS: dict[ShoeAngle, tuple[ShoeRegion, ...]] = {
    "front": ("TOE_BOX", "FRONT_OUTSOLE_EDGE"),
    "back": ("HEEL_COUNTER", "REAR_OUTSOLE_EDGE"),
    "left": _SIDE,
    "right": _SIDE,
    "top": ("TOE_BOX", "UPPER", "OPENING"),
    "sole": ("FOREFOOT_TREAD", "MIDFOOT_TREAD", "HEEL_TREAD"),
}


@dataclass(frozen=True)
class AngleSpec:
    code: str
    label: str
    guidance: str


ANGLE_SPECS: dict[str, tuple[AngleSpec, ...]] = {
    "shoes": (
        AngleSpec("front", "Tampak depan", "Foto bagian ujung dan depan sepatu secara penuh."),
        AngleSpec("back", "Tampak belakang", "Foto bagian tumit dan belakang sepatu secara penuh."),
        AngleSpec("left", "Sisi kiri", "Foto seluruh sisi kiri sepatu dari ujung hingga tumit."),
        AngleSpec("right", "Sisi kanan", "Foto seluruh sisi kanan sepatu dari ujung hingga tumit."),
        AngleSpec("top", "Tampak atas", "Foto bagian atas sepatu dan bukaan dari atas."),
        AngleSpec("sole", "Sol sepatu", "Foto seluruh permukaan sol bawah dengan pencahayaan jelas."),
    ),
}
ANGLE_LABELS: dict[str, str] = {
    spec.code: spec.label for specs in ANGLE_SPECS.values() for spec in specs
}
CLOSEUP_LABEL = "Detail kerusakan"


def required_angles_for(category: str = DEFAULT_CATEGORY) -> tuple[str, ...]:
    if category not in REQUIRED_ANGLES:
        raise ValueError(f"Kategori barang tidak didukung: {category}")
    return REQUIRED_ANGLES[category]


def angle_specs_for(category: str = DEFAULT_CATEGORY) -> tuple[AngleSpec, ...]:
    if category not in ANGLE_SPECS:
        raise ValueError(f"Kategori barang tidak didukung: {category}")
    return ANGLE_SPECS[category]


def angle_choices_for(category: str = DEFAULT_CATEGORY) -> tuple[tuple[str, str], ...]:
    return tuple((spec.code, spec.label) for spec in angle_specs_for(category))


def is_valid_angle(angle: str | None, category: str = DEFAULT_CATEGORY) -> bool:
    return isinstance(angle, str) and angle in required_angles_for(category)


def get_angle_label(angle: str | None) -> str:
    if angle is None:
        return CLOSEUP_LABEL
    if angle not in ANGLE_LABELS:
        raise ValueError(f"Sudut foto tidak dikenal: {angle}")
    return ANGLE_LABELS[angle]
