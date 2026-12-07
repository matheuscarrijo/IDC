# Monthly Update Pipeline

This document is written for automated agents executing the IDC monthly update. It contains every detail needed to reproduce the full pipeline without human intervention.

## When to run

**Days 27–31 of each month, with retries on days 1–7 of the next month.** The Banco Central do Brasil (BCB) usually publishes the monthly *Estatísticas Monetárias e de Crédito* release during the last week of the nominal release month, but publication can slip into the first days of the following month. Late-month runs use the current nominal month; early-month retries continue using only the previous nominal month.

## What the pipeline does

1. Downloads the new monthly BCB release (XLSX table + PDF report) from the BCB website.
2. Refreshes the SCR.data aggregates (only the yearly ZIPs that changed) in `data/processed/scr/`.
3. Rebuilds all three IDC components (C, I, Q) and the aggregate index from scratch, and the **IDC for the low-income population** (income up to 2 minimum wages, including no income) when the SCR.data supports it.
4. Saves processed CSVs and a consolidated Excel workbook to `data/processed/`.
5. Regenerates the eight PNG figures in `outputs/figures/` (with the low-income lines when available), including the IDC figure from dez-2022 (both Desenrola programs) and the figure of the last 12 months with the value of every month.
6. Updates the auto-managed tables and the latest-release narrative in `README.md`.
7. **Generates the monthly update report** as matching `.tex`, `.pdf`, and editable `.docx` files in `outputs/report/update-YYYYMM/` (see [Report generation](#5-generate-the-monthly-report)). The report presents the two indices, IDC Geral and IDC Baixa Renda; its text is generated from the data, and only a comment sent by the authors for the edition is added by hand.
8. **Generates the statistical appendix** as separate `.tex`, `.pdf`, and editable `.docx` files when the SCR.data supports it.
9. Runs PDF and DOCX content/style/layout reviews for the report and appendix and fixes any issues before committing.
10. Creates a git commit with the updated data, figures, documentation, the final monthly PDF and the appendix PDF. Report sources, build files, DOCX files, copied images, revision audits, and templates stay local and are ignored by Git.

## Release period

The BCB filenames use the **nominal release month**, not necessarily the actual calendar day when the files become available and not the month the IDC data refers to (there is typically a ~2-month data lag). Runs on days 27–31 use the current month in `YYYYMM` format. Retry runs on days 1–7 use only the previous calendar month, keeping every retry in the same release cycle. If that release already exists locally, the cycle has succeeded and the automation stops without attempting another period.

Examples:
- Running on 2026-05-31 → period `202605`
- Running on 2026-06-30 → period `202606`
- Running on 2026-07-02 → period `202606`; stop if that release already exists

The preflight checks the release XLSX under `data/raw/PERIOD/` in the freshly fetched `origin/main`. If the file is present, report that the cycle is complete and stop. If it is absent, attempt the download in a new isolated checkout. An HTTP 404 means the same period should be retried on the next scheduled date.

## Python environment

The project requires **Python ≥ 3.11** with `pandas`, `openpyxl`, `matplotlib`, `numpy`, and `python-docx`. There is no system-level Python with these packages pre-installed; use `uv` (available at `/opt/homebrew/bin/uv`) to manage the local virtual environment.

```bash
# Create the environment once, then synchronize dependencies on every run:
[ -d .venv ] || uv venv
uv pip install -r requirements.txt
source .venv/bin/activate
```

The `.venv` directory is in `.gitignore` and will not be committed.

The editable appendix also requires the `pandoc` executable on `PATH`, to convert its LaTeX formulas into editable Word equations. Install Pandoc separately from the Python dependencies before building the appendix.

## Step-by-step commands

### 0. Fetch `main` and prepare an isolated worktree

Run this preflight from the primary IDC checkout, where the local master template and logo are stored. The initial fetch must succeed. Pin the commit of `origin/main` and use the version of the helper from that same commit so the preflight works even when the primary checkout is on another branch:

```bash
PRIMARY_CHECKOUT=$(git rev-parse --show-toplevel) || exit 1
git fetch --prune origin main || exit 1
BASE=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}') || exit 1
PREFLIGHT=$(git show "${BASE}:scripts/prepare_monthly_update.py") || exit 1
python3 - "$BASE" <<< "$PREFLIGHT"
```

The helper reads the release calendar in `America/Sao_Paulo`: on days 27–31 it selects the current month, on days 1–7 it selects the previous month, and otherwise it returns `outside_schedule`. It prints one JSON object. Handle the other possible results as follows:

- `already_published`: the exact official workbook is tracked in the fetched commit. Stop without creating a worktree, downloading data, or changing reports.
- `branch_exists`: the update branch already exists locally or on GitHub. Check the existing branch and PR status and report it. Resume the existing publication only if it was previously verified and needs a push or PR. Never reset or overwrite the branch.
- `ready`: set `PERIOD` and `WORKTREE` to the returned `period` and `worktree`, keep the preflight shell variables, and change to the absolute `WORKTREE` directory for **all remaining pipeline work**. It starts detached at the fetched commit, with a private index and copies of `template.tex` and `logo.png`. The helper checks that this new worktree is clean after copying the templates.

The primary checkout may contain edits, staged changes, or untracked files. The preflight never switches its branch or touches those files, and it does not move local `main`. Do not use `stash`, `git clean`, or a reset to prepare either checkout. A failed fetch or preflight is an error; stop and report it rather than running in the primary checkout or from a stale commit.

The worktrees live under the ignored `outputs/report/.idc-runs/` directory. Each attempt gets a new directory, so an interrupted attempt's files cannot affect a retry. After HTTP 404, step 1 automatically removes the current run's unused worktree if it still matches the freshly fetched commit and has no artifacts besides unchanged copies of the two template files. Preserve worktrees with intermediate or reviewed local artifacts for inspection, and include the worktree path in the run summary. In particular, the filled TeX, editable DOCX and revision audit stay there after publication.

### 1. Download the BCB release

Both downloaders use Python's standard library. Run this before creating the virtual environment so a 404 leaves no environment to clean up.

```bash
set -o pipefail
export PYTHONDONTWRITEBYTECODE=1
DOWNLOAD_LOG=$(mktemp) || exit 1

finish_unavailable() {
    rm -f "$DOWNLOAD_LOG"
    echo "Release not available yet: $PERIOD"
    # Run from the primary checkout so the current directory is not removed.
    (
        cd "$PRIMARY_CHECKOUT" &&
        python3 - "$BASE" --discard-unused "$WORKTREE" <<< "$PREFLIGHT"
    ) || echo "Could not remove the unused worktree: $WORKTREE" >&2
    exit 0
}

if python3 -m src.download_bcb_release "$PERIOD" 2>&1 | tee "$DOWNLOAD_LOG"; then
    rm -f "$DOWNLOAD_LOG"
elif grep -q "HTTP 404" "$DOWNLOAD_LOG"; then
    finish_unavailable
else
    echo "Direct BCB download failed; trying the GitHub Actions bridge."
    if ! gh auth status >/dev/null 2>&1; then
        rm -f "$DOWNLOAD_LOG"
        echo "Direct download failed and gh is not authenticated; aborting."
        exit 1
    fi

    if python3 -m src.download_bcb_via_github "$PERIOD" 2>&1 | tee -a "$DOWNLOAD_LOG"; then
        rm -f "$DOWNLOAD_LOG"
    elif grep -q "HTTP 404" "$DOWNLOAD_LOG"; then
        finish_unavailable
    else
        rm -f "$DOWNLOAD_LOG"
        echo "Both direct and GitHub Actions downloads failed for a non-404 reason."
        exit 1
    fi
fi

echo "Selected release period: $PERIOD"
```

This downloads two files into `data/raw/$PERIOD/`:
- `${PERIOD}_Tabelas_de_estatisticas_monetarias_e_de_credito.xlsx`
- `${PERIOD}_Texto_de_estatisticas_monetarias_e_de_credito.pdf`

**If a download fails with HTTP 404:** report that the release is unavailable and retry the same period on the next scheduled run. Record whether the unused worktree was discarded or retained. The cleanup preserves the worktree if it contains any changed, untracked, or ignored file other than the two unchanged template copies. This includes an XLSX successfully downloaded before the PDF returned 404.

**If the direct downloader cannot reach the BCB for a non-404 network reason:** use `python3 -m src.download_bcb_via_github PERIOD`. This dispatches `.github/workflows/fetch-bcb-release.yml` on `main`, downloads the untouched official files on a GitHub-hosted runner, validates their XLSX/PDF signatures, and copies the workflow artifact into `data/raw/PERIOD/`. The bridge requires an authenticated `gh` session and the workflow must already exist on the selected GitHub ref. It must not be used to reinterpret an actual HTTP 404 as a network failure.

When manually resuming an isolated run, verify any existing local downloads before reusing them. Only the workbook tracked in the fetched `main` counts as a published cycle. Use `--overwrite` only for a deliberate manual recovery outside the scheduled task.

### 2. Ensure the Python environment exists

```bash
if [ ! -d ".venv" ]; then
    uv venv
fi
uv pip install -r requirements.txt
source .venv/bin/activate
```

### 3. Audit and refresh source data

#### 3a. Audit revisions between BCB releases

Before rebuilding the index, compare the new workbook with the immediately preceding
release already stored in `data/raw/`. The comparator distinguishes changes inside
the preceding release's historical coverage — revisions and retroactive backfills —
from genuinely new observations:

```bash
python3 -m src.compare_releases "$PERIOD"
```

The output identifies every revised raw observation and lists every overlapping
reference month whose IDC changes when recalculated under the current vintage, with
the prior value, recalculated value, and difference. Preserve this complete output as
the technical audit; public-disclosure materiality is a separate downstream decision.
If there is no preceding workbook, state that the revision audit is unavailable for
that cycle; do not describe the absence of a comparison as evidence that the BCB made
no revisions.

For month-over-month analysis, always compare the last two IDC observations rebuilt
from the **current** workbook, so both months use one internally consistent vintage.
Never raise the audit tolerance to implement editorial materiality.

For public disclosure, apply the strict two-part rule implemented by
`quantify_revision_magnitude` and `assess_revision_materiality`:

1. A routine revision must change at least one IDC value by **0.010 point** or more,
   measured either against the immediately preceding vintage or as a net cumulative
   change since the last vintage whose revisions were publicly disclosed.
2. It must also affect an element actually discussed in the report: the current
   month-over-month comparison, a cited record, a sequence, a component attribution,
   the historical trajectory described in prose, or the conclusion.

Do not use a relative-percentage trigger. A small revision is not public merely because
the current monthly movement is also small. Qualitative overrides may independently
require disclosure when a revision reverses the reported sign, creates or removes a
record, invalidates a published statement, changes the IDC methodology, changes the
source definition or coverage, or corrects a relevant error. A broad source
reprocessing is not automatically public: disclose it
when its effect on the final IDC meets the magnitude rule and materially changes the
trajectory or interpretation.
Treat a record override as a change to a record that is actually cited or relevant to
the interpretation; a normalized component merely touching `1.000` mechanically is not
by itself a public-disclosure trigger.

The following executable pattern keeps the consecutive and cumulative checks explicit.
Set the editorial flags only after reviewing the current draft and prior public claims;
`LAST_DISCLOSED_PERIOD` is the vintage named in the most recent earlier report that
actually contained a public `Revisões dos dados` section:

```python
from src.compare_releases import (
    RevisionEditorialContext,
    assess_revision_materiality,
    compare_release_vintages,
    compare_releases,
    idc_revision_deltas_by_date,
    quantify_revision_magnitude,
)

PERIOD = "YYYYMM"
LAST_DISCLOSED_PERIOD = "YYYYMM"

consecutive = compare_releases(PERIOD)
cumulative = compare_release_vintages(LAST_DISCLOSED_PERIOD, PERIOD)
facts = quantify_revision_magnitude(
    consecutive,
    cumulative_idc_deltas_since_last_disclosure=(
        idc_revision_deltas_by_date(cumulative)
    ),
)
context = RevisionEditorialContext(
    affects_relevant_element=False,  # change only when report evidence supports it
)
decision = assess_revision_materiality(facts, context)

print("consecutive_max=", facts.largest_current_absolute_delta)
print("cumulative_max=", facts.largest_cumulative_absolute_delta)
print("publicly_material=", decision.is_publicly_material)
print("routine_rule_met=", decision.routine_rule_met)
print("qualitative_overrides=", decision.qualitative_overrides)
```

If no revision has ever been publicly disclosed, use the earliest comparable stored
vintage as the cumulative baseline and document that choice in the technical audit.
The cumulative check is unnecessary only when there is no earlier comparable workbook.

If the decision is publicly material, add a short `Revisões dos dados` section. Its
table contains only the material reference months and any additional comparison-base
row strictly needed to explain the current-vintage monthly change. Show public values
with three decimal places; retain all raw and IDC revisions at full precision in the
technical audit. If the decision is not material, omit the section entirely; the fixed
methodological note under `Notas` explains that the published series still incorporates
every revision.

#### 3b. Refresh the SCR.data aggregates

The IDC for the low-income population and the statistical appendix use the BCB's SCR.data (aggregated credit operations; ODbL license). The command downloads only the yearly ZIPs whose `Last-Modified` changed, validates each download (body length, ZIP central directory, CRC of every month) and rewrites `data/processed/scr/`:

```bash
python3 -m src.scr_data refresh
```

The first run on a machine downloads every year (about 1.3 GB, roughly ten minutes); later runs download the current year and any year the BCB regenerated. The BCB regenerates the monthly files continuously, so the numbers of a given month can change between editions; `data/processed/scr/scr_vintage.csv` records when each file was generated. `--full` downloads everything again and `--years 2025 2026` restricts the check.

**If the refresh fails** (network, BCB server error, a truncated ZIP that stays invalid after retries), do not abort the pipeline: report the failure and go on. `main.py` marks the low-income IDC as unavailable when the aggregates do not cover the reference month, and the general IDC does not depend on the SCR.data. Retry the refresh on the next scheduled run of the same cycle; if the aggregates were already stored and only the HEAD check failed, the stored aggregates are kept.

### 4. Rebuild the index and all outputs

```bash
python3 main.py
```

Expected console output ends with a summary like:

```
Índice de Desconforto de Crédito — último dado: <Mmm-YYYY>
     Atual    Média  Desvpad      Mín      Máx
  --------------------------------------------
     X.XXX    X.XXX   X.XXX   X.XXX   X.XXX
```

Verify that "último dado" matches the expected reference month (typically two months before the release month).

Between the index summary and the file list, `main.py` also prints the status of the **IDC for the low-income population** (`Status: ok ...`, or `Status: sem_cobertura|bloqueio|sem_dados` with the reason). It writes `data/processed/low_income_idc.csv` and `data/processed/low_income_status.json` and draws the low-income lines in six of the eight figures. When the status is not `ok`, the report is written with a single sentence saying that the index was not updated in the edition (step 5a); in particular:

- `sem_cobertura`: the SCR.data does not yet cover the reference month (the file of that month is normally available about 38 days after it ends). Retry `python3 -m src.scr_data refresh` and `python3 main.py` on the next scheduled run of the cycle.
- `bloqueio`: the SCR.data national I or Q differs from the official series by more than 0.75 p.p. (level or 12-month change). Do not publish the low-income index until the cause is understood; the numbers are in `low_income_status.json`.
- `sem_dados`: no usable aggregates; run step 3b.

The status `ok` can carry a reconciliation *alert* (difference above 0.25 p.p.); the index is published, and the appendix documents the alert.

#### 4a. Review the README narrative

`python3 main.py` updates the two managed README tables, but the agent must also review and update the surrounding narrative by hand. Before generating the report, inspect `README.md` and ensure that:

- The managed block between `<!-- IDC_LOW_INCOME_START -->` and `<!-- IDC_LOW_INCOME_END -->` shows the latest low-income values (or why they were not updated); the sentence above it, which describes the index, must stay accurate.
- The latest-release heading is succinct and names both the BCB publication month and the IDC reference month, e.g. `## Atualização maio/2026 — competência mar/2026`.
- The paragraph immediately below it names the current BCB release month and the latest calculable IDC month.
- The explanatory paragraph below `<!-- IDC_LATEST_END -->` describes the current IDC value and comparison with the previous month; it must not keep stale text from the prior release.
- Reproduction examples and repository tree examples use the current `PERIOD` when they are intended to illustrate the latest release.
- No stale prior-period strings remain in top-level README prose, except where they are explicitly used as historical comparison or generic examples.

### 5. Generate the monthly report

The monthly report is filled **by code**, not written by the agent. `src.fill_report` copies the local template, fills the date macros and writes every block of text that changes from month to month, generated by `src.report_text` from the processed data with fixed rules that apply to any edition. After the filled `.tex` is reviewed, the PDF is compiled with LuaLaTeX and the editable DOCX is generated deterministically from that same `.tex`. The filled LaTeX file is the monthly content source of truth; do not maintain an independent Word copy by hand.

Report generation requires the local master template at `outputs/report/template-latex/template.tex` and its `logo.png`. Templates and all report auxiliaries are intentionally absent from GitHub. Supply these files locally when setting up a fresh clone; preserve them on the pipeline host. Publish the reviewed monthly note and statistical appendix PDFs together in `outputs/report/update-YYYYMM/` in the same release PR (steps 5f and 6).

#### 5a. Fill the report

```bash
python3 -m src.fill_report "$PERIOD"
REPORT_DIR="outputs/report/update-${PERIOD}"
```

The command:

1. refuses to run unless `data/processed/release.json` names `PERIOD` and the checksum of its workbook in `data/raw/PERIOD/` (`main.py` writes this stamp only after all its outputs, and removes it when a run starts), or when an already filled report names another reference month (`\mesref`): numbers of another release never enter a report, even when a new workbook was downloaded and `main.py` has not run on it yet;
2. creates `$REPORT_DIR`, copies `template.tex` to `idc-update-${PERIOD}.tex` **only if that file does not exist yet**, and refreshes `logo.png`, `index.png`, `index_since_2022.png`, `index_12m.png` and `components_raw.png` in the directory;
3. fills `\mesreferencia`, `\mesref`, `\mesanterior`, `\competencia`, `\mespublicacao` and `\reportdate` (nominal release month, `Mês de AAAA`, never today's date);
4. regenerates every block between `% >>> IDC (name)` and `% <<< IDC (name)`, and validates the result.

Running it again regenerates the blocks in place and keeps what was added by hand (the optional `Revisões dos dados` section and the optional comment of the authors). A report filled before the 202610 layout has none of the blocks; start it again from the template. `python3 -m src.fill_report "$PERIOD" --check` validates the current file without writing.

| Block | Where | Content |
|---|---|---|
| `apresentacao` | end of the first paragraph of `Resumo` | Presents the IDC Baixa Renda: the launch wording in 202610 (`src.report_text.LANCAMENTO_BAIXA_RENDA`), a fixed sentence afterwards; empty when the index is unavailable |
| `resumo` | `Resumo` | Level of the IDC Geral and of the IDC Baixa Renda against the previous month, rank among the valid observations; closeness to the maximum (normalised value ≥ `PROXIMO_DO_MAXIMO` = 0,900) and the comparison of the raw I and Q of the two groups. The meaning of the [0, 1] scale is in the fixed note `Sobre o IDC Geral` |
| `tabela` | `Resultados` | Results table (two indices side by side with a two-level header, or the IDC Geral alone) and its source |
| `geral` | `Resultados` | `IDC Geral — Componentes`: one item per component (change, rounding qualifier when needed, record of the raw series up to the reference month, normalised value; credit for the monthly change when a single component moved on the normalised scale) |
| `baixa-renda` | `Resultados` | `IDC Baixa Renda — Componentes` and the comparison with the IDC Geral, or the single sentence saying why the index was not updated |
| `trajetoria` | `Trajetória dos índices` | The monthly values of both indices in the latest 7 months (`MESES_TABELA`), the presentation of Figures 1–4 (with the events marked in Figure 2, from `KEY_EVENTS` in `src/plot.py`) and the table of those 7 months (`tab:meses`) |
| `nota-baixa-renda` | `Notas` | `Sobre o IDC Baixa Renda` (method, windows, SCR.data); empty when unavailable |
| `anexo` | `Anexo de figuras` | The four figures — full history, from dez-2022, last 12 months, raw components — with captions and sources |

The wording of the generated text follows the model of the report approved by the coauthors (October 2026 edition), generalised to any month; it departs from that model only to fix errors (e.g. a rounding qualifier when the printed levels and change disagree). Change it only with the coauthors' agreement.

**Style of the generated text** (enforced by `validate`): formal Brazilian Portuguese; decimal comma; no bold in running text except the labels of the component items (`Comprometimento de renda (C):`, `Inadimplência (I):`, `Participação do crédito oneroso (Q):`); the IDC values in the results table are bold. Months are written in full in `Resumo` and `Resultados` (`agosto de 2026`) and abbreviated in `Trajetória dos índices`, tables and captions (`ago-2026`). The names are always `IDC Geral` and `IDC Baixa Renda`. The report never mentions the statistical appendix.

#### 5b. Review the report and add what is not automated

The agent reviews the generated text (wording and style) but must not change its numbers: if a number is wrong, fix the data or `src/report_text.py` (and its tests) and run `src.fill_report` again. Two parts are never generated:

- **`Revisões dos dados`** is absent by default. Add it between `Resultados` and `Trajetória dos índices` only when the strict public-materiality decision of step 3a is positive. Name the compared BCB releases and explain the material effect on the IDC. The table contains only material months and any indispensable comparison-base row, with prior-vintage IDC, current-vintage recalculation, difference, and three decimal places. When the section is present, distinguish the homogeneous current-vintage monthly change from a comparison with the value printed in the preceding report. When the decision is negative, omit the section and any “no revisions” boilerplate.
- **Comment of the authors.** Interpretations of the moment and value judgments (for example, on the effect of a public policy) are never written by the agent and never carried over from an earlier edition. When the authors send a comment for the edition, copy it between `\begin{quote}` and `\end{quote}` at the end of `Trajetória dos índices` (where the template's comment marks the place), correcting only typing and punctuation. In the Word report the comment sits in the box of the coauthors' model (2 pt border in `#FFC42F`); the PDF shows it as an indented quotation. Without a comment from the authors, the section ends with the generated text.

**Format rules for the whole report:**
- Do not invent or extrapolate beyond the numerical data available in the repo.
- Normalised values range [0, 1]: 1,000 = worst in history, 0,000 = best; the generated summary always states it.
- A month-over-month figure must use two observations from the current BCB vintage. Never mix vintages. Explain the difference from the value printed in the prior report only when the revision is publicly material and `Revisões dos dados` is present; otherwise the fixed methodological note is sufficient.
- The report subtitle follows `Nota Técnica de Atualização --- divulgação em <mês de publicação>; competência <mês de referência>`; the cover date (`\reportdate`) agrees with `\mespublicacao`, even when the report is generated during a retry in the following month.
- Keep every figure's source note inside the same `figure` environment as its `\caption{...}`.
- Preserve the template's annex structure: the main body contains the narrative, table, trajectory discussion and notes; `\clearpage` then starts `Anexo de figuras`. Keep `[H]` on the four figures and `\clearpage` between them so each annex page contains exactly one full-width figure.
- The report has no fixed page count. Let the main body use as many pages as its content requires; never reduce type below the template sizes merely to meet a page target.
- Keep `Notas` at `\footnotesize` in LaTeX (9 pt in the 11 pt document class) and at no less than 9 pt in the generated DOCX. `\tiny`, `\scriptsize`, and explicit font sizes below 9 pt are forbidden in that section.
- Let `Notas` break naturally between body pages. Do not force the whole section onto a new page or keep it as an indivisible block.
- Keep report figures at `width=\linewidth`. Do not shrink a chart merely to make it fit. If a full-width chart cannot fit on its annex page with its caption and source, correct the chart's aspect ratio in the plotting code and regenerate it.
- Keep `index.png` approximately square so Figure 1 uses the annex page vertically. The report regression test requires at least 130 mm of rendered height at the fixed 150 mm width.
- `index_since_2022.png` is `index.png` from dez-2022 (`RECENT_START` in `src/plot.py`, six months before the Programa Desenrola), with the same size, title, colors and event lines. Its vertical scale fits the period (ticks only within [0, 1]) and its horizontal axis has slanted month ticks, one per quarter while the window has up to four years (then per half-year). In the latest six months only the points that are hard to read are labelled (`_hard_to_read`): the last month, the event months and the months where a series turns, where the lines zigzag and cross. They sit on a ladder: the higher value of a month above the series and the lower one below, in staggered rows joined to their points by vertical leader lines. Before them, the first month, the event months and the turning points of each series (`turning_points`) are labelled where there is room. Values of 1,000 and 0,000 are read on their gridlines and never labelled. Its start is fixed, so the window grows every month; if the ladder itself cannot fit, `main.py` stops with `LabelLayoutError`.
- Number format of every figure: decimal comma, as in the text; three decimals for the IDC values and one for the percentages of the components. The value labels of the index figures and of the component figures (`components_raw*.png`) use the color of their series and never cover a line (the dashed low-income ones included), a marker, the legend, an event name or another label (`_strict_value_labels`, `src/plot_recent.py`); a label without a free place is left out.
- In the component figures, two labelled points too close to be told apart by their labels (less than `_COMPONENT_MIN_SEPARATION_PT` = 45 pt) keep only the more important one (`_drop_crowded_specs`): the last month, then the first month, then the minimum after an event, then the month that marks an event. In 202610 this drops the Novo Desenrola month (next to the last month) and the pandemic month (next to the minimum after it).
- `index_12m.png` (`src/plot_recent.py`) writes the value of every month of both indices. Each label is placed clear of the other labels, the markers, the lines, the legend and the axes border, with a thin leader line when it sits away from its point; the figure height is chosen among a few fixed heights. If no layout is free, `main.py` stops with `LabelLayoutError` instead of saving an unreadable chart: inspect the window and adjust the candidate positions in `src/plot_recent.py`.
- The main text refers to every figure by `\ref{...}` and describes what it shows (the `trajetoria` block does it).

#### 5c. Compile the PDF (if lualatex is available)

```bash
cd "$REPORT_DIR"
if command -v lualatex &> /dev/null; then
    lualatex -interaction=nonstopmode "idc-update-${PERIOD}.tex"
    lualatex -interaction=nonstopmode "idc-update-${PERIOD}.tex"   # second pass for references
    echo "PDF compiled: idc-update-${PERIOD}.pdf"
else
    echo "lualatex not found — .tex file created but PDF not compiled."
fi
cd -
```

If compilation fails, save the `.tex` and report the error. Do not abort the whole pipeline.

#### 5d. Generate the editable DOCX

Generate the Word report only after the filled LaTeX source has no placeholders. The converter supports the commands and report structure in `outputs/report/template-latex/template.tex`; it preserves the same cover, headings, table, prose emphasis, bullets, figures, captions, source notes, notes, and citation as editable Word content.

```bash
python3 -m src.build_report_docx \
    "$REPORT_DIR/idc-update-${PERIOD}.tex" \
    "$REPORT_DIR/idc-update-${PERIOD}.docx" \
    --assets-dir "$REPORT_DIR" \
    --require-filled
```

The local reusable Word template at `outputs/report/template-docx/template.docx` is generated from the local LaTeX template with:

```bash
python3 -m src.build_report_docx \
    outputs/report/template-latex/template.tex \
    outputs/report/template-docx/template.docx \
    --assets-dir outputs/report/template-latex
```

Regenerate the Word template whenever `template.tex`, the logo, or `src/build_report_docx.py` changes. Do not edit the generated template independently; otherwise it can drift from the LaTeX design.

#### 5e. Report style and layout review

After the PDF and DOCX are created, Codex must perform a dedicated style and layout review before any commit. This pass is separate from the data-writing pass: the agent should treat the final `.tex`, LaTeX log, rendered PDF, editable DOCX, and a DOCX-to-PDF render as publication artifacts, inspect them directly, and make any layout or style corrections itself.

The reviewing agent must read the `.tex`, inspect the LaTeX log, render every PDF page, render every DOCX page to PNG, and inspect all pages at 100% zoom. LibreOffice is installed on the pipeline host for this (`brew install --cask libreoffice`):

```bash
RENDER_DIR=$(mktemp -d)
/Applications/LibreOffice.app/Contents/MacOS/soffice --headless --convert-to pdf --outdir "$RENDER_DIR" "$REPORT_DIR/idc-update-${PERIOD}.docx"
pdftoppm -r 100 -png "$RENDER_DIR/idc-update-${PERIOD}.pdf" "$RENDER_DIR/page"
```

LibreOffice may substitute fonts and space digit groups differently from Word; judge layout (clipping, overlaps, pagination, tables, figures, the box of the authors' comment), not glyph-level typography. Fix the `.tex` first when the content is wrong; regenerate the DOCX after every `.tex` change. Fix `src/build_report_docx.py` only when the editable Word rendering is wrong. Repeat until all of the following are true:

- `\textbf{}` appears only around the labels of the component items and the IDC values of the results table.
- Figures do not float through the report body: the explicit annex, `[H]`, and inter-figure `\clearpage` keep exactly one full-width figure on each annex page.
- Every figure is referenced coherently in the main text.
- Each figure keeps its chart, caption, and source note together.
- No source note is duplicated, stranded after a float, or separated from its figure.
- Captions and source notes do not collide with text.
- No figure has been reduced below full text width to conceal a pagination problem; an over-tall figure is corrected at its source instead.
- The LaTeX log contains no `! LaTeX Error`.
- Any `Overfull \hbox` warning in the report body or tables has been inspected by Codex and fixed when it affects the rendered layout.
- The results table shows the IDC Geral and the IDC Baixa Renda side by side with a two-level header, in the PDF and in the DOCX (merged group headers, no clipped column), and the text never mentions the statistical appendix.
- Figure 3 (`index_12m.png`) shows the value of every month of both indices with no label overlapping another label, a line or a marker.
- The DOCX contains the same title, subtitle, authors, dates, section text, numerical values, table rows, bullets, captions, sources, notes, and citation as the filled `.tex` and PDF.
- The DOCX is genuinely editable: body text remains Word paragraphs, the results remain a Word table, and charts remain embedded images rather than full-page screenshots.
- The DOCX uses A4 pages and lets the report body flow across as many pages as necessary without reducing the prescribed font sizes. `Anexo de figuras` always starts on a new page, even if it could fit after `Notas`; explicit page breaks keep one full-width figure on each annex page. Figure paragraphs, captions, and source notes use Word keep-with-next/keep-together controls.
- The DOCX render has no clipped or overlapping text, broken table rows, missing glyphs, cropped charts, incorrect page numbers, or misplaced headers/footers.
- The final `.docx` is non-empty, opens successfully, and contains no red template placeholders.

If the review changes the `.tex`, compile twice again, regenerate the DOCX, and repeat both reviews. Do not commit, push, or open a PR until the PDF and DOCX review passes are clean.

#### 5f. Build and review the statistical appendix

The statistical appendix is a separate document in PDF and editable Word formats, written for readers who want the statistics behind the report (decompositions, income classes, quality tests, methodology). It is built from the data, with its text generated from the numbers, after the report is final (it reuses the report's preamble, cover data, `logo.png` and `index.png`, and generates its own components figure):

```bash
appendix_status=0
python3 -m src.build_appendix "$PERIOD" || appendix_status=$?
case "$appendix_status" in
    0|3) ;;
    *) exit "$appendix_status" ;;
esac
```

It writes `idc-apendice-${PERIOD}.tex`, `.pdf`, and editable `.docx` into `$REPORT_DIR` (and five extra figures `apendice_*.png`). The figures are collected in the final section and referenced from the text. The DOCX is generated automatically from the same appendix source; `--no-pdf` writes the `.tex` and `.docx` without compiling the PDF. The command calls the SGS API (modalities, 2-decimal series) and refuses to mix vintages: if the API values differ from the workbook of the release by more than the workbook's rounding it stops with a message (the API was revised after the release; run the appendix in the cycle of the period). Exit codes:

- `0`: review the PDF and DOCX as below. The reviewed `idc-apendice-${PERIOD}.pdf` is required in the release PR.
- `3`: the source data cannot support an appendix for this edition. This is the only case in which the release PR may contain just the note. Record the generator's reason in the PR and run summary. Keep this operational detail out of the monthly note.
- `1`: error. Fix it (missing report or figures, vintage mismatch, LaTeX error) and run again.

Review the appendix like the report: render every PDF and DOCX page and inspect each at 100%. Check that the Word file opens, remains editable, and matches the PDF and generated content, including tables, figures, captions, and source notes; check both formats for clipped or overlapping content. Tables must fit the text width and keep their source note together; every `\ref` must resolve (the command reports undefined references and `Overfull \hbox` warnings); the numbers in the text must agree with the tables; the cover must name the same publication and reference months as the report; and no template wording or `nan` may appear. Do not edit the generated text by hand: it is regenerated from the data. If the wording itself needs a change, change `src/appendix_text.py` (and its tests), not the `.tex`; regenerate and review both formats after changes.

---

### 6. Commit

After all verification passes, create the release branch **inside the isolated worktree**. If the branch was created by another attempt in the meantime, stop and inspect that attempt.

```bash
git switch -c "idc-update-${PERIOD}" || exit 1
```

Stage exactly these files — do **not** use `git add .` as it may pick up unintended artefacts:

```bash
git add README.md \
        data/processed/series_raw.csv \
        data/processed/components_raw.csv \
        data/processed/index.csv \
        data/processed/idc_data.xlsx \
        outputs/figures/components_raw.png \
        outputs/figures/components_raw_c.png \
        outputs/figures/components_raw_i.png \
        outputs/figures/components_raw_q.png \
        outputs/figures/components_normalized.png \
        outputs/figures/index.png \
        outputs/figures/index_since_2022.png \
        outputs/figures/index_12m.png \
        data/processed/low_income_idc.csv \
        data/processed/low_income_status.json \
        data/processed/sgs_snapshot.csv \
        data/processed/release.json \
        data/processed/scr/

# Only the two official BCB inputs are force-added from the ignored raw folder.
git add -f data/raw/"$PERIOD"/"${PERIOD}_Tabelas_de_estatisticas_monetarias_e_de_credito.xlsx" \
           data/raw/"$PERIOD"/"${PERIOD}_Texto_de_estatisticas_monetarias_e_de_credito.pdf"

# Use the exit code recorded in step 5f to determine the required PDFs.
report_pdfs=("outputs/report/update-${PERIOD}/idc-update-${PERIOD}.pdf")
case "${appendix_status:?Missing appendix build result from step 5f}" in
    0) report_pdfs+=("outputs/report/update-${PERIOD}/idc-apendice-${PERIOD}.pdf") ;;
    3) ;;
    *) exit 1 ;;
esac
for pdf in "${report_pdfs[@]}"; do
    if [ ! -s "$pdf" ]; then
        echo "Missing or empty reviewed PDF: $pdf" >&2
        exit 1
    fi
done
git add -- "${report_pdfs[@]}" || exit 1
diff -u <(printf '%s\n' "${report_pdfs[@]}" | LC_ALL=C sort) \
        <(git diff --cached --name-only -- outputs/report/ | LC_ALL=C sort) || exit 1
```

Never force-add a report directory or its auxiliaries. Inspect `git diff --cached --name-only -- outputs/report/` before committing: report additions and modifications must be the final monthly PDF and the appendix PDF only. Keep the `.tex`, `.docx`, LaTeX build files, `logo.png`, `index.png`, `index_since_2022.png`, `index_12m.png`, `components_raw.png`, revision audits, and all templates local.

Also stage `main.py` only if `git diff main.py` shows changes.

Commit message format:

```
data: update IDC to <PERIOD> BCB release (<Mmm-YYYY>)

<one sentence describing the new index value and any notable change>
```

Example:

```
data: update IDC to 202605 BCB release (Mar-2026)

IDC reaches 0.954 (vs 1.000 in Feb-2026); all three components retreated.
```

---

## Verification checklist

After `python3 main.py` completes, verify:

- [ ] "último dado" in the console summary is the expected reference month.
- [ ] `data/processed/index.csv` — last row date matches the reference month.
- [ ] `outputs/figures/index.png` — file modification timestamp is today.
- [ ] `data/processed/low_income_status.json` — `status` is `ok` and `mes_referencia` equals the IDC reference month (or the reason for another status is understood and reported); `data/processed/low_income_idc.csv` ends in the same month.
- [ ] `README.md` — the managed block between `<!-- IDC_LOW_INCOME_START/END -->` shows the new date and values (or the reason why the index was not updated).
- [ ] `README.md` — the two auto-managed tables (between `<!-- IDC_LATEST_START/END -->` and `<!-- IDC_STATS_START/END -->`) show the new date and values.
- [ ] `README.md` — the latest-release narrative around the managed tables has been manually reviewed and updated for the new release/reference month.
- [ ] `python3 -m src.compare_releases PERIOD` — revision audit completed against the immediately preceding BCB workbook; newly added observations were not misclassified as revisions.
- [ ] `python3 -m src.fill_report PERIOD --check` passes; the results table of the report shows the IDC Geral and the IDC Baixa Renda; the report never mentions the statistical appendix.
- [ ] A comment of the authors (`quote`) is present only if the authors sent it for this edition, and its text is theirs.
- [ ] `outputs/report/update-PERIOD/idc-apendice-PERIOD.pdf` and `.docx` — built and reviewed page by page; Word content is editable and matches the PDF (or `python3 -m src.build_appendix PERIOD` exited with code 3 and the reason is reported).
- [ ] The technical audit retains every revision at full precision, and the public-materiality decision is recorded separately. A routine section exists only when `|revision| >= 0.010` **and** the report's interpretation is affected, unless an explicit qualitative override applies. The table contains only material or indispensable comparison-base rows at three decimal places.
- [ ] The fixed note beginning `Revisões dos dados. Os valores históricos do IDC...` is present under `Notas`, whether or not the optional public section exists.
- [ ] `outputs/report/update-PERIOD/idc-update-PERIOD.tex` — no `\placeholder{...}` commands remain.
- [ ] `outputs/report/update-PERIOD/idc-update-PERIOD.pdf` — PDF compiled successfully (if lualatex available).
- [ ] `outputs/report/update-PERIOD/idc-update-PERIOD.docx` — editable Word report generated from the filled `.tex`, non-empty, and opens successfully.
- [ ] Codex style review of the filled `.tex` passes: bold is restricted to the labels of the component items and to the IDC values of the results table.
- [ ] Codex layout review of the final PDF passes: figures are referenced coherently from the text, captions and source notes are together, no source note is duplicated, and no visually relevant LaTeX overfull warning remains.
- [ ] Codex content/layout review of the rendered DOCX passes: content matches the `.tex`/PDF, all pages were inspected, charts are uncropped, the table remains editable, and no layout defect or template placeholder remains.
- [ ] Only the final monthly PDF and the appendix PDF under `outputs/report/` are staged for publication; templates and report auxiliaries remain local and ignored.
- [ ] After pushing, verify that the GitHub PR lists both reviewed PDFs at their canonical paths for this edition, or only the monthly note with the data limitation from step 5f documented in the PR.

Tests that require local report sources or assets explicitly skip when those files are absent, as in a fresh GitHub clone. On the report-generation host, keep those local files available so the complete report checks run.

## Repository layout (relevant paths)

```
IDC/
├── main.py                          # Full pipeline orchestrator (one command)
├── scripts/prepare_monthly_update.py # Clean worktree based on the fetched remote main
├── requirements.txt                 # pandas, openpyxl, matplotlib, numpy, python-docx
├── src/
│   ├── build_report_docx.py         # Filled IDC LaTeX report → editable DOCX
│   ├── compare_releases.py           # Consecutive BCB vintages → revision audit
│   ├── download_bcb_release.py      # BCB HTTP downloader
│   ├── load_data.py                 # find_latest_bcb_table() auto-detects newest raw dir
│   ├── build_index.py               # C, I, Q components + expanding min-max normalisation
│   ├── normalize.py                 # Expanding min-max (no lookahead)
│   ├── plot.py, plot_overlay.py     # Generates the PNGs (+ low-income lines when available)
│   ├── scr_data.py                  # SCR.data download/validation/aggregation (python3 -m src.scr_data refresh)
│   ├── low_income.py                # IDC Baixa Renda: series, quality gate, facts of the appendix
│   ├── report_text.py               # Monthly report text generated from the data (fixed rules)
│   ├── fill_report.py               # Fills the report .tex from the template and the data (step 5a)
│   ├── plot_recent.py               # index_12m.png: last 12 months with every value labelled
│   ├── build_appendix.py            # Statistical appendix PDF and DOCX (step 5f); appendix_*.py, exhibits.py, extras.py,
│   │                                #   lenses.py, anatomy.py, income_idc.py, ref_check.py, sgs_api.py, plot_extras.py,
│   │                                #   pt_format.py, workbook_tables.py are its building blocks
├── data/
│   ├── raw/YYYYMM/                  # One dir per BCB release, auto-detected by load_data.py
│   ├── external/                    # Static inputs (CRI by income class, REF Apr/2025)
│   └── processed/                   # Generated: *.csv, idc_data.xlsx, low_income_*.{csv,json}, sgs_snapshot.csv, scr/
├── outputs/figures/                 # Generated: 8 PNGs
└── outputs/report/
    ├── template-latex/              # Local only: LaTeX template and logo
    │   ├── template.tex             # Master template: fixed text and the generated-block markers
    │   └── logo.png                 # FGV logo
    ├── template-docx/               # Local only: Word mirror of template.tex
    │   ├── template.docx            # Editable A4 Word template
    │   └── README.md                # Regeneration and fidelity notes
    └── update-YYYYMM/               # Only the final report and appendix PDFs are committed
        ├── idc-update-YYYYMM.tex    # Local filled LaTeX source
        ├── idc-update-YYYYMM.pdf    # Reviewed final PDF (committed)
        ├── idc-update-YYYYMM.docx   # Local editable Word report
        ├── idc-apendice-YYYYMM.tex  # Local LaTeX source of the statistical appendix (generated)
        ├── idc-apendice-YYYYMM.pdf  # Reviewed appendix PDF (committed)
        ├── idc-apendice-YYYYMM.docx # Local editable Word appendix
        ├── apendice_*.png          # Local figures of the appendix
        ├── logo.png                # Local copy of the logo
        ├── index.png               # Local copy of the main IDC chart
        ├── index_since_2022.png    # Local copy of the IDC chart from dez-2022
        ├── index_12m.png           # Local copy of the chart of the last 12 months
        ├── components_raw.png      # Local copy of the components chart
        └── revision-audit-YYYYMM.txt # Local full-precision revision audit
```

## How `load_data.py` picks the right file

`find_latest_bcb_table()` scans `data/raw/` for subdirectories matching `\d{6}`, sorts them lexicographically, and picks the last one. No configuration needed — downloading a new `PERIOD` directory is sufficient for it to be picked up automatically on the next `python3 main.py` run.

## Error scenarios

| Symptom | Likely cause | Action |
|---|---|---|
| A new isolated worktree is dirty before the pipeline starts | Checkout or template setup produced unexpected files | Stop and inspect the isolated path reported by the helper |
| Fetch from `origin` fails | Network or authentication failure | Stop and report the exact failure; never use a stale base |
| HTTP 404 on download | A scheduled BCB release file is unavailable | Discard the unused worktree if safe and retry the same period on the next scheduled run |
| `python3 -m src.scr_data refresh` fails | Network failure, BCB server error, or a ZIP that stays truncated after retries | Report it and continue; the low-income IDC is then unavailable if the aggregates do not cover the reference month. Retry on the next scheduled run of the cycle |
| `low_income_status.json` has `bloqueio` | SCR.data national I or Q differs from the official series by more than 0.75 p.p. | Do not publish the low-income index; inspect `conciliacao` in the JSON, run the refresh again, and report the numbers |
| `fill_report` says `o relatório trata de X, mas os dados processados terminam em Y`, `os dados processados são da divulgação …` or `release.json ausente` | The processed data belong to another release than the report (for example the report of an older period after `main.py` ran for a newer one) | Run `python3 main.py` with the release of the report, or fill the report of the current period; never edit the month by hand |
| `fill_report` says `bloco gerado ausente` | The report lost a generated block, or it was filled before the 202610 layout | Restore the block markers from the template (or start the `.tex` again from the template, keeping any authors' comment and revision section) and run again |
| `build_appendix` says the SGS series are not from the same vintage as the workbook | The SGS API was revised after the release being processed | Build the appendix in the cycle of the release; `--ignore-vintage` exists only for tests |
| `build_appendix` exits with code 3 | SCR.data or SGS series cannot support the appendix in this edition | Publish the report without an appendix and say nothing about it in the report |
| DNS or socket failure reaching BCB | Local runner has no outbound access | If `gh auth status` succeeds, run `python3 -m src.download_bcb_via_github PERIOD`; otherwise report the infrastructure blocker |
| `ModuleNotFoundError: No module named 'pandas'` | `.venv` missing or not activated | Run `uv venv && uv pip install -r requirements.txt` |
| `ModuleNotFoundError: No module named 'docx'` | Updated requirements were not installed | Run `uv pip install -r requirements.txt` in the active environment |
| DOCX generation rejects `\placeholder{...}` | The monthly `.tex` is still an unfilled template | Run `python3 -m src.fill_report PERIOD`, rerun the LaTeX checks, then regenerate the DOCX |
| `main.py` stops with `LabelLayoutError` | No free position for a value label of `index_12m.png` at any of the fixed heights | Inspect the 12-month window and widen the candidate offsets in `src/plot_recent.py`; never let labels overlap |
| DOCX chart is clipped or pagination differs unexpectedly | Word/LibreOffice layout needs review | Render the DOCX to PNG, fix only genuine clipping, overlap, or grouping defects, regenerate, and inspect every page. Accept additional body pages and never compress `Notas` below the 9 pt floor |
| Revision section appears for immaterial noise, is missing for a material change, or mixes bases | Audit and editorial materiality were conflated | Keep the complete `compare_releases` audit, assess the `0.010` threshold and editorial context separately, check cumulative net changes since the last public disclosure, and always use current-vintage values for month-over-month analysis |
| Figure is too tall at full width | The source chart aspect ratio cannot fit its annex page | Adjust the figure dimensions in `src/plot.py` and regenerate the PNG; do not reduce the figure until labels become hard to read |
| `RuntimeError: Bloco automático do IDC não encontrado no README.md` | README markers were accidentally removed | Restore `<!-- IDC_LATEST_START -->` / `<!-- IDC_LATEST_END -->` and `<!-- IDC_STATS_START -->` / `<!-- IDC_STATS_END -->` markers in README.md |
| Index value unchanged from prior month | The new observation may be unchanged, or revisions may offset it | Run `python3 -m src.compare_releases PERIOD`, inspect the current-vintage components, and flag unexplained equality for human review; file size alone is not evidence |
