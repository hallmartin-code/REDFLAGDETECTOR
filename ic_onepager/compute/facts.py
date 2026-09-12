"""ComputedFact: a number the application derived, with its full provenance.

Every fact carries either a value with the inputs and formula that produced it,
or an explicit reason it is unavailable. There is no third state - a metric is
never silently absent, because the model must be able to tell the difference
between "zero" and "the founder did not say".
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from ..config import PROMPTS_DIR


@dataclass(frozen=True)
class FactInput:
    """One harvested figure that fed a computation."""

    label: str
    display: str
    source_file: str
    locator: str
    quote: str

    @property
    def citation(self) -> str:
        return f"{self.source_file} {self.locator}"


@dataclass
class ComputedFact:
    key: str
    label: str
    unit: str
    value: float | None = None
    display: str = "Not disclosed"
    formula: str | None = None
    inputs: list[FactInput] = field(default_factory=list)
    unavailable_reason: str | None = None
    note: str | None = None

    @property
    def available(self) -> bool:
        return self.value is not None

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "unit": self.unit,
            "value": self.value,
            "display": self.display,
            "formula": self.formula,
            "note": self.note,
            "unavailable_reason": self.unavailable_reason,
            "inputs": [
                {
                    "label": i.label,
                    "display": i.display,
                    "source_file": i.source_file,
                    "locator": i.locator,
                    "quote": i.quote,
                }
                for i in self.inputs
            ],
        }


def unavailable(key: str, label: str, unit: str, reason: str) -> ComputedFact:
    return ComputedFact(
        key=key, label=label, unit=unit, value=None,
        display="Not disclosed", unavailable_reason=reason,
    )


@lru_cache(maxsize=1)
def load_rubric(path: str | None = None) -> dict:
    target = Path(path) if path else PROMPTS_DIR / "rubric.json"
    if not target.exists():
        raise FileNotFoundError(
            f"rubric.json not found at {target}. It carries every threshold and "
            f"tolerance; the pipeline will not run without it."
        )
    return json.loads(target.read_text(encoding="utf-8"))


def thresholds() -> dict:
    return load_rubric()["thresholds"]


def tolerances() -> dict:
    return load_rubric()["consistency_tolerances"]


def ranking_weights() -> dict:
    return load_rubric()["ranking"]
