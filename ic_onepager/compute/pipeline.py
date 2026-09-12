"""Bundle the whole deterministic stage: figures, metrics, cap table, conflicts."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..extract.figures import Figure, harvest
from ..ingest.index import ExtractionIndex
from .captable import compute_cap_table
from .consistency import Contradiction, detect_all
from .facts import ComputedFact
from .metrics import compute_metrics


@dataclass
class ComputeBundle:
    figures: list[Figure] = field(default_factory=list)
    facts: list[ComputedFact] = field(default_factory=list)
    contradictions: list[Contradiction] = field(default_factory=list)

    def fact(self, key: str) -> ComputedFact | None:
        return next((f for f in self.facts if f.key == key), None)

    @property
    def available_facts(self) -> list[ComputedFact]:
        return [f for f in self.facts if f.available]

    def to_dict(self) -> dict:
        return {
            "facts": [f.to_dict() for f in self.facts],
            "contradictions": [c.to_dict() for c in self.contradictions],
            "figures": [
                {
                    "metric": f.metric,
                    "value": f.value,
                    "unit": f.unit,
                    "period": f.period,
                    "source_file": f.source_file,
                    "locator": f.locator,
                    "quote": f.raw_text,
                }
                for f in self.figures
            ],
        }


def compute_all(index: ExtractionIndex) -> ComputeBundle:
    figures = harvest(index)
    facts = compute_metrics(figures)
    facts.extend(compute_cap_table(index, figures))
    contradictions = detect_all(index, figures, facts)
    return ComputeBundle(figures=figures, facts=facts, contradictions=contradictions)
