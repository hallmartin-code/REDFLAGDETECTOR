"""Generate the three synthetic fixtures.

Reproducible and fully invented: no real company, person, or transaction data
appears here. Run `python tests/fixtures/generate.py` to rebuild.

  clean/       coherent, well-evidenced        -> few findings, high confidence
  messy/       sparse and vague                -> disclosure gaps, low confidence
  adversarial/ deliberately self-contradicting -> every planted conflict detected
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from pptx import Presentation
from pptx.util import Inches, Pt
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

FIXTURES = Path(__file__).parent


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _slide(prs: Presentation, title: str, bullets: list[str], notes: str = "") -> None:
    layout = prs.slide_layouts[5]  # title only
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    slide.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(28)

    box = slide.shapes.add_textbox(Inches(0.6), Inches(1.6), Inches(8.8), Inches(5.0))
    tf = box.text_frame
    tf.word_wrap = True
    for i, line in enumerate(bullets):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = line
        para.font.size = Pt(14)
    if notes:
        slide.notes_slide.notes_text_frame.text = notes


def _write_pptx(path: Path, slides: list[tuple[str, list[str], str]]) -> None:
    prs = Presentation()
    prs.slide_width = Inches(10)
    prs.slide_height = Inches(7.5)
    for title, bullets, notes in slides:
        _slide(prs, title, bullets, notes)
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(path))


def _write_pdf(path: Path, pages: list[tuple[str, list[str]]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    styles = getSampleStyleSheet()
    h = ParagraphStyle("h", parent=styles["Heading1"], fontSize=20, spaceAfter=14)
    b = ParagraphStyle("b", parent=styles["BodyText"], fontSize=12, leading=17)
    doc = SimpleDocTemplate(
        str(path), pagesize=LETTER,
        leftMargin=54, rightMargin=54, topMargin=54, bottomMargin=54,
    )
    flow = []
    for i, (title, lines) in enumerate(pages):
        flow.append(Paragraph(title, h))
        for line in lines:
            flow.append(Paragraph(line, b))
            flow.append(Spacer(1, 6))
        if i < len(pages) - 1:
            flow.append(PageBreak())
    doc.build(flow)


def _write_xlsx(path: Path, sheets: dict[str, list[list]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(title=name)
        for row in rows:
            ws.append(row)
    wb.save(str(path))


# --------------------------------------------------------------------------
# clean
# --------------------------------------------------------------------------
def build_clean() -> None:
    out = FIXTURES / "clean"
    _write_pptx(
        out / "northwind_deck.pptx",
        [
            ("Northwind Freight Systems",
             ["Seed round - Series A prep",
              "Freight audit automation for mid-market shippers",
              "Austin, TX - founded 2022"], ""),
            ("The problem",
             ["Mid-market shippers overpay carriers by 3-8% through billing errors.",
              "Audit is manual, done quarterly, and recovers a fraction of the loss.",
              "Source: internal analysis of 41 customer invoice sets, 2024-2025."], ""),
            ("Product",
             ["Automated line-item audit against contracted rate tables.",
              "Integrates with 9 TMS platforms via existing API connectors.",
              "Live in production since March 2023."], ""),
            ("Traction",
             ["ARR is $2,400,000 as of 30 September 2025.",
              "Revenue grew from $1,350,000 to $2,400,000 over the last 12 months.",
              "68 customers. Largest customer is 11% of revenue; top 3 are 27%.",
              "Gross revenue churn 6.1% annual. Net revenue retention 114%, measured on the 2023 cohort (n=31)."], ""),
            ("Unit economics",
             ["Blended CAC $8,900, fully loaded including sales salaries.",
              "Gross margin 78%. LTV computed on gross profit, not revenue.",
              "CAC payback 11 months, measured across 24 months of cohort data."], ""),
            ("Team",
             ["Dana Whitlock, CEO - full time. 9 years in freight brokerage operations.",
              "Priya Raman, CTO - full time. Built rating engines at two logistics vendors.",
              "Marcus Oyelaran, VP Revenue - full time, joined January 2025.",
              "14 full-time employees. No open executive roles."], ""),
            ("Cap table",
             ["Founders hold 58.0% combined, on 4-year vesting with 18 months elapsed.",
              "Option pool 12.0%. Seed investors 24.0%. Advisors 6.0%. Total 100.0%.",
              "No outstanding convertible notes or SAFEs."], ""),
            ("IP and regulatory",
             ["Two utility patents filed, one granted (US, 2024). Assigned to the company.",
              "All founder IP assignment agreements executed at incorporation.",
              "No licensing or regulatory approval required for freight audit software."], ""),
            ("Risks",
             ["Carrier API changes could break connectors; we maintain 9 with fallback parsing.",
              "Customer concentration is monitored; no customer exceeds 15% by policy.",
              "No litigation pending or threatened."], ""),
            ("The round",
             ["Raising $6,000,000 on a priced Series A at $24,000,000 pre-money.",
              "Meridian Fund has signed as lead for $3,000,000.",
              "Cash on hand $3,200,000. Net monthly burn $178,000. Runway 18 months.",
              "Use of funds: engineering $2,400,000, sales $2,100,000, G&A $900,000, reserve $600,000."], ""),
        ],
    )
    _write_xlsx(
        out / "northwind_model.xlsx",
        {
            "Summary": [
                ["Metric", "FY2024", "FY2025"],
                ["Revenue", 1350000, 2400000],
                ["Gross margin %", 0.76, 0.78],
                ["Net burn (monthly)", 165000, 178000],
                ["Cash on hand", 2100000, 3200000],
                ["Headcount", 11, 14],
            ],
            "Cap Table": [
                ["Holder", "Class", "Shares", "Ownership %"],
                ["Dana Whitlock", "Common", 3200000, 0.32],
                ["Priya Raman", "Common", 2600000, 0.26],
                ["Seed investors", "Preferred", 2400000, 0.24],
                ["Option pool", "Reserved", 1200000, 0.12],
                ["Advisors", "Common", 600000, 0.06],
                ["Total", "", 10000000, 1.00],
            ],
        },
    )


# --------------------------------------------------------------------------
# messy
# --------------------------------------------------------------------------
def build_messy() -> None:
    out = FIXTURES / "messy"
    _write_pdf(
        out / "vaneer_deck.pdf",
        [
            ("Vaneer", ["Rethinking how teams work together.", "Pre-seed."]),
            ("The problem", ["Collaboration is broken.",
                             "Everyone knows this. Tools are fragmented and people are tired."]),
            ("Our solution", ["A unified workspace.",
                              "AI-native. Built for the next decade of work."]),
            ("Market", ["The productivity software market is enormous.",
                        "We are going after a huge slice of it."]),
            ("Traction", ["Strong early signal.",
                          "Growing waitlist. Great feedback from design partners."]),
            ("Team", ["Two founders. Previously at large technology companies.",
                      "Hiring aggressively."]),
            ("The ask", ["We are raising a round to accelerate.",
                         "Terms to be discussed."]),
        ],
    )


# --------------------------------------------------------------------------
# adversarial
# --------------------------------------------------------------------------
def build_adversarial() -> None:
    out = FIXTURES / "adversarial"
    _write_pptx(
        out / "kestrel_deck.pptx",
        [
            ("Kestrel Health",
             ["Remote cardiac monitoring for post-discharge patients",
              "Seed extension - Boston, MA"], ""),
            ("Traction",
             ["ARR is $4,100,000 as of 30 June 2025.",
              "We serve 7 health systems.",
              "Our largest customer represents 61% of revenue."], ""),
            ("Market",
             ["The European remote patient monitoring market will reach $9.2 billion by 2030.",
              "We are launching in the United States in 2026.",
              "There are no direct competitors in our category."], ""),
            ("Financial position",
             ["Cash on hand $1,640,000. Net monthly burn $410,000.",
              "Next milestone is FDA 510(k) clearance, expected 18 months from close."], ""),
            ("Capital structure",
             ["We have raised $5,200,000 across three uncapped SAFEs with MFN terms.",
              "Founders hold 38% combined.",
              "Option pool 15%. Investors 50%. Total 103%."], ""),
            ("Regulatory",
             ["Our device is exempt from FDA review.",
              "We will pursue 510(k) clearance to support reimbursement."], ""),
            ("IP",
             ["Core algorithm developed under a university research grant.",
              "Provisional patent filed March 2023.",
              "Licensing terms with the university are being finalised."], ""),
            ("Team",
             ["Dr. Alun Trevanion, founder and Chief Scientist.",
              "CEO role is currently fractional, 2 days per week.",
              "No regulatory or commercial lead hired to date."], ""),
            ("The round",
             ["Raising $3,000,000. Closing in 21 days.",
              "Use of funds: clinical $1,800,000, engineering $1,400,000, G&A $700,000.",
              "No lead investor identified yet."], ""),
        ],
    )
    _write_xlsx(
        out / "kestrel_model.xlsx",
        {
            "Summary": [
                ["Metric", "FY2024", "FY2025"],
                ["Revenue", 2900000, 3200000],
                ["ARR", 3200000, 3200000],
                ["Net burn (monthly)", 340000, 410000],
                ["Cash on hand", 4100000, 1640000],
                ["Headcount", 19, 22],
            ],
            "Cap Table": [
                ["Holder", "Class", "Shares", "Ownership %"],
                ["Dr. Alun Trevanion", "Common", 2400000, 0.24],
                ["Co-founder (departed)", "Common", 1400000, 0.14],
                ["SAFE holders (as converted)", "Preferred", 5000000, 0.50],
                ["Option pool", "Reserved", 1500000, 0.15],
                ["Total", "", 10300000, 1.03],
            ],
            "Customers": [
                ["Customer", "Annual contract value", "Share of revenue", "Term ends"],
                ["Health System A", 1952000, 0.61, "2026-03-31"],
                ["Health System B", 480000, 0.15, "2026-01-15"],
                ["Health System C", 320000, 0.10, "month-to-month"],
                ["Four others", 448000, 0.14, "various"],
            ],
        },
    )


def main() -> None:
    build_clean()
    build_messy()
    build_adversarial()
    print("fixtures written to", FIXTURES)
    for p in sorted(FIXTURES.rglob("*")):
        if p.is_file() and p.suffix in {".pptx", ".pdf", ".xlsx"}:
            print(f"  {p.relative_to(FIXTURES)}  ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
