from dataclasses import dataclass


@dataclass(frozen=True)
class CoverageResult:
    is_complete: bool
    required_count: int
    covered_count: int
    missing_angles: tuple[str, ...]
