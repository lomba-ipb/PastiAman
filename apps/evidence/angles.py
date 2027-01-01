"""Required photo angles in guided capture order."""

from typing import Literal, get_args

ShoeAngle = Literal["front", "back", "left", "right", "top", "sole"]
REQUIRED_ANGLES = {"shoes": get_args(ShoeAngle)}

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
