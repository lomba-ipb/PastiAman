"""Required photo angles in guided capture order."""

from typing import Literal, get_args

ShoeAngle = Literal["front", "back", "left", "right", "top", "sole"]
REQUIRED_ANGLES = {"shoes": get_args(ShoeAngle)}
