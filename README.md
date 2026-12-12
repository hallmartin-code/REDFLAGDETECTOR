# IC Screening One-Pager

Ingests an investor pitch deck plus supporting documents - individually, or as
a single `.zip` - runs a skeptical investment-committee review against the
Claude API, and emits:

| File | What it is |
|---|---|
| `<company>_onepager.pdf` | One page, print-ready. Never two. |
| `<company>_analysis.json` | Complete structured findings — a superset of the PDF |
| `<company>_lead.json` / `.csv` | TEN Capital lead intelligence record |

Each completed run also emails the result — verdict, findings, gaps, lead status and all four files attached — to the configured inbox.

The reviewer is an IC member, not a coach. It looks for reasons the deal fails,
states them plainly, and grounds every one in a quote from the source.

---

## The guarantees

These are enforced by tests, not by intention.

**Every finding is quotable.** Each carries at least one verbatim quote with its
file and page/slide locator. After the model responds, a validator re-checks
every quote against the extraction index. A quote that cannot be located drops
the finding from the PDF and writes it to `dropped_findings` with the reason.

**Absence is reported, never inferred.** If the deck does not disclose churn,
the output says `Not disclosed` and raises a disclosure gap. It never estimates,
benchmarks-as-fact, or back-fills. Outside context may appear only in
`analyst_context`, which is JSON-only and never reaches the page.

**The model does no arithmetic.** Runway, burn, growth, margin, CAC/LTV,
payback, dilution, cap-table totals and implied multiples are computed in Python
and handed to the model as facts. A number in the model's prose that traces to
neither a computed fact nor a source document is flagged in
`validator_report.unverified_numbers`.

**Consent is recorded, never assumed.** `consent_status` defaults to
`not_obtained` and is only set from an explicit operator input or a
machine-readable field in the materials. That a deck was shared is not consent.
Anything short of `obtained` puts the lead on `hold`.

The web form no longer asks for consent, so **every web-submitted run reports
`not_obtained` and its lead goes to `hold`**. The two remaining ways to record
it are the CLI's `--consent` flag and a `consent_to_share: obtained` line in the
materials themselves.

**Email never costs you a review.** The notification is the last step and is
wrapped so it cannot raise. If Resend is unreachable, misconfigured, or rate
limited, the artifacts are still written and the reason is recorded on the run
and shown as a warning. The message also states the consent position and lead
urgency in the header block, so a reader learns a lead is on hold without
opening an attachment.

**One page, always.** The renderer measures before it draws and walks a fixed
reduction ladder until the content fits. Every reduction is recorded in
`omitted_from_pdf`. Body text never drops below 8.5pt, nothing below 7pt,
margins are never reduced, and there is never a second page.

---

## Install

```bash
python -m pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...        # or put it in .env
```

On the web form the deck may be `.pdf`, `.pptx`, `.ppt`, or a `.zip` holding one.
Supporting documents may also be `.xlsx`, `.xlsm`, `.csv`, or `.docx`. Word files
carry no page numbers, so their findings are cited as "part 1", "part 2" and so
on, and tracked changes are read as accepted.

An archive is
expanded before anything else: the primary deck is chosen from its contents
(a presentation beats a spreadsheet, a deck-sounding filename beats a generic
one) and everything else becomes supporting material. The choice is recorded in
the run warnings, so "which file did it treat as the deck" always has an answer.

Archives are treated as hostile input: path traversal is refused, members are
flattened into one directory, nested archives are not recursed, and expansion is
bounded by member count, total size, and per-member compression ratio
(`IC_ARCHIVE_MAX_FILES`, `IC_ARCHIVE_MAX_TOTAL_MB`, `IC_ARCHIVE_MAX_RATIO`).

Python 3.11+. Optional extras:

* **OCR** for scanned decks needs the `tesseract` and `poppler` binaries. Without
  them, image-only pages are reported as unreadable rather than silently blank.
* **Legacy `.ppt`** needs LibreOffice on `PATH`; without it the run fails with an
  actionable message rather than producing an empty deck.

---

## CLI

```bash
ic-onepager review DECK [SUPPORTING...] \
  --out DIR                 # default ./output
  --company NAME            # override the detected company name
  --submitter "Name <email>"
  --source-channel TEXT     # "inbound email", "referral: <name>", "event"
  --consent {obtained,verbal_only,not_obtained,declined,unknown}   # default not_obtained
  --consent-source TEXT
  --owner NAME
  --model TEXT              # default from config
  --max-flags INT           # default 8
  --strict                  # non-zero exit if any finding fails the citation gate
  --no-ocr
  --no-email                # skip the result email for this run
  --debug                   # dump every intermediate artifact to the workdir
  --workdir DIR

ic-onepager inspect FILE [--facts]   # extraction / computed-facts debugging
ic-onepager schema                   # print the JSON schema
```

Exit codes: `0` success · `1` bad input or unreadable source · `2` validation
failure under `--strict` · `3` API/model failure. On any failure the artifacts
that exist are still written and the failing stage is named.

`--debug` writes every intermediate to the workdir — inventory, computed facts,
the exact prompt, the raw model JSON, the validator report — so any finding can
be traced back to the input the model saw.

---

## Deploying to Railway

The repo carries `nixpacks.toml`, `railway.json`, `Procfile` and
`requirements.txt`, so Railway needs no build configuration.

**1. Create the service**

```bash
railway init          # or connect the repo in the Railway dashboard
railway up
```

**2. Set the service variables** (Railway → your service → Variables)

| Variable | Required | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | yes | From console.anthropic.com → Settings → API keys |
| `IC_MODEL` | no | Default `claude-opus-5` |
| `IC_EFFORT` | no | `low`…`max`, default `high` |
| `IC_MAX_UPLOAD_MB` | no | Default 25 |
| `IC_MAX_FILES` | no | Default 6 |
| `IC_OWNERS` | no | Comma-separated names for the Owner dropdown; unset leaves it free text. Visible to anyone with the URL |
| `RESEND_API_KEY` | for email | From resend.com → API Keys |
| `IC_EMAIL_TO` | no | Default `Info@tencapital.group`; comma-separated for several |
| `IC_EMAIL_FROM` | no | Must be on a domain verified in Resend |
| `IC_EMAIL_ENABLED` | no | `false` turns notifications off |
| `IC_EMAIL_ATTACH` | no | `false` sends the summary without attachments |

**3. Open the URL** and upload a deck.

`GET /healthz` reports whether the API key and email are configured, and is
used as the Railway healthcheck.

### Operational notes

* **The app is open.** There is no sign-in: anyone who can reach the URL can
  start a review, which spends API budget and mails the result to
  `IC_EMAIL_TO`. This is deliberate, at the owner's instruction. The only
  limits are structural — 25MB per file, 6 files per run, two concurrent runs
  per container. Treat the URL itself as the only thing standing between an
  outsider and your Anthropic bill.
* **Runs take minutes.** The request returns `202` immediately with a job id and
  the browser polls; nothing depends on a long-held HTTP connection.
* **Storage is ephemeral.** Uploads and outputs live in the container's temp
  directory and are swept after six hours or on restart. Download what you need.
  Nothing is persisted to a database. Data leaves the container in exactly two
  places: the analysis call to Anthropic, and the result email to Resend.
* **Concurrency** is capped at two simultaneous runs per container.

---

## Email notifications

Every completed run emails `Info@tencapital.group` (override with `IC_EMAIL_TO`)
via Resend. The message carries the verdict and one-line, the lead's urgency and
consent status, the metric strip, the ranked findings with their locators, the
disclosure gaps, the diligence asks, and the citation-gate counts — with the
PDF, analysis JSON and both lead files attached.

**The sending domain must be verified in Resend** (Resend → Domains → Add
Domain). `tencapital.group` is already verified on the current account. Until a
domain is verified, `onboarding@resend.dev` works for testing. An unverified
domain returns a 403 whose message names the fix.

Turn it off per-run with `ic-onepager review ... --no-email`, or globally with
`IC_EMAIL_ENABLED=false`.

Because the mail contains confidential founder material, it goes only to the
configured internal recipients, carries a do-not-forward notice, and is sent
regardless of consent state — consent governs outreach to the founder, not
internal circulation, and the email states the consent position prominently so
the recipient knows a lead is on hold.

---

## Repo layout

```
ic_onepager/
  cli.py  config.py  models.py  pipeline.py
  ingest/    router, pdf, pptx, xlsx, csv_file, docx_file, ocr, index (ExtractionIndex)
  extract/   figures, normalize
  compute/   metrics, captable, consistency, facts, pipeline
  analyze/   prompt, client, rank, validate
  render/    onepager, components, overflow, fonts
  lead/      build, writers
  notify.py  Resend email notification
webapp/      app, jobs, templates, static (brand + favicons)
tools/       make_icons.py
prompts/     ic_reviewer.md, rubric.json
templates/   onepager_template.md, onepager_template.json
tests/       fixtures (generated), unit + golden
```

`prompts/rubric.json` carries every threshold and tolerance — the priority
weights, the concentration and runway bands, the contradiction tolerances.
Tune the rubric there, not in code.

The favicon set in `webapp/static/` is generated from `logo.png`. After
replacing that file, run `python tools/make_icons.py` to rebuild every size.

`templates/onepager_template.*` defines the document structure. A test walks
every field path in it and fails if one stops resolving against the models, so
the template cannot drift from the code.

---

## Tests

```bash
python -m pytest            # unit + golden, no API calls
IC_LIVE_TEST=1 python -m pytest tests/test_client.py -k live   # one live call
```

Three synthetic fixtures are generated by `tests/fixtures/generate.py` — they
contain no real company's data:

* **clean** — coherent and well-evidenced; few findings, no contradictions.
* **messy** — sparse and vague; disclosure gaps and low confidence, and
  critically **no invented numbers**: every metric reports its own absence.
* **adversarial** — deliberately self-contradicting: ARR differs between deck
  and model, the cap table sums to 103%, a 4-month runway against an 18-month
  milestone, 61% customer concentration, uncapped stacked SAFEs, and a market
  claim citing the wrong geography.

Regenerate with `python tests/fixtures/generate.py`.

---

## Deviations from the original specification

Three, each deliberate:

1. **`temperature` is not sent on the current model generation.** The parameter
   was removed from the API on Opus 5 and sending it is a 400. Depth is
   controlled with `output_config.effort` instead. Determinism comes from the
   fixed prompt assets, the computed facts and the total ordering in `rank.py`.
2. **Strict tool use is off.** The API refuses this schema in strict mode
   ("the compiled grammar is too large"). Enforcement stays with pydantic plus a
   single retry in the tool protocol's own shape.
3. **pandas is not a dependency.** Nothing used it — `openpyxl` does the
   spreadsheet work — and it is ~50MB of build time on every deploy.
4. **There is now a second outbound network call**, to Resend, for the result
   email. The spec said "no network calls other than the Anthropic API"; the
   notification was added later at the owner's request.

The spec also said "no web UI"; the web app was added later at the owner's
explicit request and is a thin shell over the same `run_review` the CLI calls.
