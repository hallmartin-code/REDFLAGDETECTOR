# IC Screening One-Pager — Document Structure Template

The authoritative structure for every `<company>_onepager.pdf` the application
emits. It carries **no company data**: every value is a placeholder bound at
render time from the `Analysis` object. `templates/onepager_template.json` is
the machine-readable form that `render/onepager.py` loads; this file is the
human-readable specification of the same structure. Change both together.

Placeholders are `{{dotted.path}}` into `Analysis`. A path that resolves to
`None` renders its declared `fallback`, never a blank and never a zero.

---

## Page frame

| Property | Value |
|---|---|
| Page size | US Letter portrait, 612 × 792 pt |
| Margins | 0.5 in on all four sides (36 pt) |
| Pages | Exactly 1. Never 2, under any circumstance. |
| Font | Inter if available, else Helvetica |
| Body size | 8.5–9 pt. Never reduced below 8.5 pt. |
| Locator size | 7 pt. No text below 7 pt anywhere. |
| Colour source | `config.BrandTokens` only. No hex literals in the renderer. |

---

## Zone order

```
┌──────────────────────────────────────────────────────────────────────┐
│ 1  HEADER BAND                                                       │
│    {{company.company_name}}                        {{brand.wordmark}}│
│    {{company.sector}} · {{company.stage}} · {{company.location}}     │
│    {{run.run_date}}                                                  │
├──────────────────────────────────────────────────────────────────────┤
│ 2  VERDICT BLOCK                            ← visual anchor          │
│    [ {{verdict.recommendation}} ]  {{verdict.one_line}}              │
│                          Confidence {{verdict.confidence}}           │
│                          Data coverage {{data_coverage_pct}}%        │
├──────────────────────────────────────────────────────────────────────┤
│ 3  METRIC STRIP                                                      │
│  ┌────────┬────────┬────────┬────────┬────────┬────────┐             │
│  │ Raise  │Pre-mny │ARR/Rev │ Growth │ Runway │  Burn  │             │
│  │ {{…}}  │ {{…}}  │ {{…}}  │ {{…}}  │ {{…}}  │ {{…}}  │             │
│  └────────┴────────┴────────┴────────┴────────┴────────┘             │
├──────────────────────────────────────────────────────────────────────┤
│ 4  RED FLAGS  ← dominant zone, one row per finding, priority order   │
│  ┌──────┬────────────────────────────────────────────┬────────────┐  │
│  │ SEV  │ {{finding.title}}                          │ {{locator}}│  │
│  │      │ {{finding.concern}} — {{quantification}}   │            │  │
│  └──────┴────────────────────────────────────────────┴────────────┘  │
│                                          … 6–8 rows, then “+N more”  │
├──────────────────────────────────────────────────────────────────────┤
│ 5  DISCLOSURE GAPS   {{blocking items first, marked}}, {{others}}    │
├──────────────────────────────────────────────────────────────────────┤
│ 6  DILIGENCE ASKS    1. {{…}}  2. {{…}}  3. {{…}}                    │
├──────────────────────────────────────────────────────────────────────┤
│ 7  FOOTER  lead · sources · model · timestamp · disclaimer           │
└──────────────────────────────────────────────────────────────────────┘
```

---

## Zone 1 — Header band

| Field | Source | Fallback |
|---|---|---|
| `company_name` | `company.company_name` | required; run fails without it |
| `descriptor` | `company.sector` · `company.stage` · `company.location` | omit each missing part and its separator |
| `run_date` | `run.run_timestamp` (date portion) | required |
| `wordmark` | `brand.logo_path`, else `brand.wordmark` as text | neutral text wordmark |

Rules: `company_name` truncates with an ellipsis at one line, never wraps to
two. The descriptor renders only the parts that exist — a company with no
disclosed location shows `sector · stage` with no trailing separator.

---

## Zone 2 — Verdict block

The visual anchor. Nothing else on the page competes with it for weight.

| Field | Source | Notes |
|---|---|---|
| `recommendation` | `verdict.recommendation` | filled chip; one of `pass`, `watch`, `advance_with_conditions`, `advance` |
| `one_line` | `verdict.one_line` | ≤ 160 chars, set beside the chip |
| `confidence` | `verdict.confidence` | `low` / `medium` / `high`, right-aligned |
| `data_coverage_pct` | `data_coverage_pct` | share of the twelve domains assessable |
| `conditions` | `verdict.conditions` | rendered only when recommendation is `advance_with_conditions` |

Chip fills come from brand tokens and vary in **density as well as hue**, so the
recommendation survives greyscale printing.

---

## Zone 3 — Metric strip

Exactly six cells in this fixed order. A cell whose value is not disclosed shows
`Not disclosed` in muted grey — **never `0`, never blank, never an estimate**.

| Cell | Source key in `computed_facts` | Format |
|---|---|---|
| 1 Raise | `raise_target` | currency, abbreviated |
| 2 Pre-money | `pre_money` | currency, abbreviated |
| 3 ARR / Revenue | `current_revenue` | currency; label follows the fact |
| 4 Growth | `revenue_growth_pct` | percentage, 1 dp |
| 5 Runway | `runway_months` | months, 1 dp |
| 6 Burn | `burn_monthly` | currency, abbreviated |

Under overflow step 3 the strip drops to four cells: **Raise, Runway, Revenue,
Growth** — in that priority order.

---

## Zone 4 — Red flags table

The dominant zone. One row per `Finding`, ordered by `priority` descending, ties
broken by domain order then `id`. Target 6–8 rows.

| Column | Source | Style |
|---|---|---|
| Severity chip | `finding.severity` | colour + fill density by severity |
| Title | `finding.title` | semibold, ≤ 80 chars |
| Concern | `finding.concern` | body; first sentence only under overflow step 2 |
| Quantification | `finding.quantification` | appended to the concern; omitted when `None` |
| Evidence locator | `finding.evidence[0].source_file` + `.locator` | 7 pt, right-aligned, muted |

Rules:
- A finding reaches this table only after passing the citation gate. Anything
  dropped appears in `analysis.json` under `dropped_findings`, never here.
- Only the **first** evidence locator is printed; the full evidence list lives in
  the JSON.
- Severity colours must hold 4.5:1 contrast against their background.

---

## Zone 5 — Disclosure gaps

A compact comma-run of `disclosure_gaps[].item`. Entries with
`blocks_stage = true` sort first and are marked (for example with a leading `•`
or bold weight). Under overflow step 4 this collapses to a count plus the
blocking items only.

---

## Zone 6 — Diligence asks

The top three `finding.diligence_ask` values, taken in priority order, rendered
as a single numbered line. One ask per finding; never a list of lists.

---

## Zone 7 — Footer

Single line, 7 pt, muted:

```
{{lead.lead_id}} · {{run.deck_file}} (N pp) [, {{supporting}} (N pp)] ·
{{run.model}} · {{run.run_timestamp}}
{{brand.footer_note}}
```

`brand.footer_note` defaults to:
`Analysis generated from founder-supplied materials. Not investment advice.`

---

## Fit-to-one-page policy

`render/overflow.py` measures before drawing and reduces in this fixed order,
never past a step's floor. Every reduction is recorded in
`analysis.omitted_from_pdf` with its reason.

1. Drop findings with `priority < 20`, lowest first.
2. Compress `concern` to its first sentence.
3. Reduce the metric strip from six cells to four.
4. Collapse disclosure gaps to a count plus `blocks_stage` items only.
5. Truncate the flags table and print `+N additional findings in the full
   analysis JSON`.

Body text is never shrunk below 8.5 pt and margins are never reduced.

---

## Fields deliberately absent

These do not appear on the one-pager in any form:

- Any **strengths** or positive-framing section. The founder's deck is that case;
  this document is the other half.
- Founder or investor **contact blocks, emails, personal addresses**. Those
  belong in the lead record only.
- Any **`analyst_context`** value. External context is JSON-only so it can never
  be mistaken for evidence about this company.
- Any figure the model produced that `compute/` could have derived.
