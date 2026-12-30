---
name: paper-screen
description: >-
  Plant biology automated literature retrieval, citation snowballing, mandatory metadata
  verification, and EndNote RIS export workflow (V2.0). Activate whenever the user provides
  one or more plant biology search keywords (supporting AND / OR / NOT boolean expressions,
  parentheses, and quoted phrases) and wants comprehensive, verified, non-hallucinated references
  from Web of Science, PubMed, bioRxiv, and OpenAlex, packaged into an EndNote-native
  references.ris (with Review/Research Paper Label & Keyword tags for institutional Find Full Text),
  a compact paper_list.txt (Type | Title | Year/Journal | DOI | Link | Status), Markdown/CSV
  inventories, and BibTeX.
---

# paper screen (V2.0 — Plant Biology Literature Retrieval, Verification & EndNote Export)

Run a reproducible, zero-hallucination plant biology literature pipeline using pure Windows Python
(no WSL required): **4-database structured Boolean API search (Web of Science, PubMed, bioRxiv,
OpenAlex; default 20-year window + 30 medicinal plant species + 52 curated plant/top journals) →
plant-aware scoring & pure-plant balanced seed selection (optional `--seed-dois`) → bidirectional
citation snowballing (unbounded backward + dual-track forward + PubMed abstract enrichment) →
automatic relevance cutoff (`≥ 60.0`) & mandatory 3-way metadata verification & retraction/corrigendum
gate → EndNote-native `references.ris` (ALL verified papers with `LB`/`KW` Review/Research Paper tags,
no automatic PDF download by default so the user pulls full texts cleanly via EndNote Find Full Text
on campus network) + compact `paper_list.txt` + `.md`/`.csv`/`.bib`**.

Resolve `<skill-root>` relative to this `SKILL.md`. Prefer the skill's isolated Python
(`~/.config/paper-screen/venv/Scripts/python.exe` on Windows or `~/.config/paper-screen/venv/bin/python`
on macOS/Linux, `<skill-root>\.venv\Scripts\python.exe`, or `<workspace>\.venv\Scripts\python.exe`)
when present, otherwise fall back to system `python`.

---

## 1. Required Inputs & Slot Check

Extract from the user's request:
- **Query (`--query`)** *(required)*: One or more keywords in English or Chinese. Natively supports:
  - Multiple keywords with **`AND`**, **`OR`**, **`NOT`** (case-insensitive), **`&`** (= `AND`), **`|`** (= `OR`)
  - Parentheses grouping `(...)` and exact phrases `"..."`
  - Example: `ATP-Binding Cassette (ABC) Transporters & Medicinal Plants`
  - Example: `("ABC transporter" OR ABCG) AND ("medicinal plant" OR "Salvia miltiorrhiza") NOT (cancer OR tumor)`
- **Optional Overrides**:
  - `--output-dir "<PATH>"` (default: `./paper_screen_<topic_slug>_<YYYYMMDD>`)
  - `--per-db-limit N` (default: `500` records per database in Round 0)
  - `--min-score S` (default: `60.0` — automatically retain all verified papers scoring ≥ 60.0; pass `0` to disable score cutoff)
  - `--max-papers N` (default: `500` safety upper cap for score-based cutoff)
  - `--years N` or `--year-from YYYY --year-to YYYY` (default: last `20` years for Round 0; backward citation snowballing has **no year floor** so foundational classics are preserved)
  - `--wos-export "<FILE>"` (optional Clarivate WoS web export `.txt`/`.bib`/`.ris`/`.tsv` for zero-key ingestion)
  - `--seed-dois "<DOI1,DOI2>"` (optional manual seed DOI(s) guaranteed priority in citation snowballing alongside auto-selected plant-clean seeds)
  - `--noise-terms "<term1,term2>"` (optional custom noise terms to penalize during scoring & seed selection; empty by default so the skill works broadly across all Plant Science subfields)
  - `--noise-file "<PATH>"` (optional UTF-8 text file of custom noise terms, one per line; `#` comments ignored)
  - `--preprint-fallback-mode B|A` (default: `B` — when a paywalled journal paper has a legal bioRxiv preprint, download the preprint into `pdfs/preprint_fallbacks/` and mark `【未下载（正式版受限；已下载预印本备阅）】`)
  - `--no-expand` (disable automatic plant synonym expansion when the user wants literal exact Boolean terms only)
  - `--auto` (skip Gate 1 pause only when the user explicitly requests zero-pause execution)

---

## 2. Non-Negotiable Scientific, Legal & Engineering Rules

1. **Preflight First**: Run `scripts/preflight.py` before launching a new retrieval job to verify Python dependencies and credential status (`OPENALEX_API_KEY`, `WOS_API_KEY`, `NCBI_API_KEY`, `USER_EMAIL` in `~/.config/paper-screen/secrets.env`).
2. **Gate 1 Human Confirmation (Default Pause)**: Always run `pipeline.py plan` first, present the compiled 4-database Boolean queries, active database status (including whether WoS uses Starter API, local export, or is skipped), year window, cutoff rule (`500/DB → relevance ≥ 60.0, cap 500`), and target output directory, and **wait for explicit user confirmation** before running `pipeline.py run --output-dir "<OUTPUT_DIR>" --confirm` (unless `--auto` was explicitly requested).
3. **Zero-Hallucination Policy**: Never invent or cite any reference from model memory. Every entry in `paper_list.txt`, `.md`, `.csv`, and `.bib` must trace directly to cached API payloads under `<OUTPUT_DIR>/work/raw/` and pass Crossref + OpenAlex + PubMed (+ bioRxiv) verification in Stage 5.
4. **Retraction & Integrity Gate**: Automatically drop any record flagged retracted/withdrawn by OpenAlex, PubMed, Crossref, or bioRxiv, logging full audit reasons to `work/rejected.log`.
5. **EndNote-First Full-Text Delivery (Default: No Auto PDF Download)**: By default (`download.enabled: false`), do **NOT** auto-download PDFs. Package **ALL** verified papers into `references.ris` (UTF-8 EndNote-native RIS with `LB`/`KW` tags for `Review` vs `Research Paper`) so the user double-clicks `references.ris` into EndNote and uses campus-network **Find Full Text** in one unified library. Only run the 5-tier legal OA PDF downloader (`pdfs/review/` + `pdfs/research/`) when `--download-pdfs` is explicitly requested (and never bypass paywalls or anti-bot checks).
6. **Compact `paper_list.txt` Field Order**: Strictly output each item in the user-locked order with explicit paper-type tag (`[Review]` / `[Research Paper]`):
   `[NNN] [Review|Research Paper] 名称 | 年份 / 期刊 | DOI: ... | Link: ... | 状态/【未下载】`
   followed by a dedicated `【未下载正式版文献 DOI 汇总】` block at the bottom.

---

## 3. Execution Steps

### Step 1: Preflight Check

```powershell
& "<skill-root>\.venv\Scripts\python.exe" "<skill-root>\scripts\pipeline.py" preflight
```

### Step 2: Plan & Pause at Gate 1

```powershell
& "<skill-root>\.venv\Scripts\python.exe" "<skill-root>\scripts\pipeline.py" plan --query "<BOOLEAN_OR_KEYWORD_QUERY>" --output-dir "<TARGET_DIR>"
```

Present the printed Gate 1 summary clearly to the user (including the exact compiled WoS / PubMed / bioRxiv / OpenAlex Boolean queries and credential status) and pause for confirmation.

### Step 3: Execute Full Pipeline After Confirmation

```powershell
& "<skill-root>\.venv\Scripts\python.exe" "<skill-root>\scripts\pipeline.py" run --output-dir "<TARGET_DIR>" --confirm
```

(If interrupted mid-run, resume from cached checkpoints with `pipeline.py resume --output-dir "<TARGET_DIR>"`.)

---

## 4. Completion Report Format

After Gate 3 passes, present concisely in chat:
- Pipeline funnel table: `WoS / PubMed / bioRxiv / OpenAlex fetched → deduplicated → snowballed → verified (VERIFIED / PREPRINT_ONLY) → rejected → downloaded / preprint fallback / 【未下载】`.
- Clickable local file links (`file:///...`) to `paper_list.txt`, `paper_list.md`, `paper_list.csv`, `references.bib`, `run_report.md`, and `pdfs/`.
- Reminder of how to batch-import the bottom `【未下载文献 DOI 汇总】` block into Zotero/EndNote on campus network.

## Progressive Reference Docs

Read only when needed:
- [API Key Setup & Credential Guide](./references/api-setup-guide.md)
- [Plant Biology Query Disambiguation & Boolean Examples](./references/plant-disambiguation.md)
