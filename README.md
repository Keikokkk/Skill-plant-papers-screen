# paper-screen (V2.0) — Plant Science Automated Literature Retrieval, Snowballing & Verification Skill

An agent skill (compatible with Google Antigravity and standalone Python CLI) for comprehensive, zero-hallucination literature retrieval in **Plant Science**:

**Structured 4-Database Boolean API Search + Bidirectional Citation Snowballing + Mandatory 3-Way Metadata Verification + EndNote-Native RIS Export**

---

## Key Features | 核心特性

- **4 Authoritative Databases | 四大权威数据库覆盖**
  - **Web of Science**: Clarivate WoS Starter / Expanded API (`X-ApiKey`), plus zero-key local export ingestion (`.txt` / `.tsv` / `.ris` / `.bib`).
  - **PubMed**: NCBI E-utilities (`esearch` + `efetch` XML with MeSH mapping, PMID, PMCID, and retraction flags).
  - **bioRxiv**: Dual-channel retrieval combining Europe PMC full-history Boolean search + official `api.biorxiv.org` recent `plant_biology` sweep + single-DOI version/published-journal resolution.
  - **OpenAlex**: 2026 API-key authentication, automatic subquery chunking for long `OR` lists, cursor pagination, and full citation graph backbone.
- **Native Multi-Keyword Boolean AST | 原生多关键词布尔逻辑**
  - Supports arbitrary `AND` / `OR` / `NOT` expressions, parentheses `(...)`, quoted exact phrases `"..."`, and `&` / `|` connectors, compiled natively for all four databases.
- **Plant Science Specialization | 植物科学特化设计**
  - **Plant gene nomenclature matching**: Automatically recognizes species-prefixed gene names (e.g., `SmABCG1`, `AtABCG25`, `OsABCB14`, `SlWRKY33`) during scoring and filtering.
  - **52 curated Plant Science & top journals** (exact normalized full-name + ISO/NLM abbreviation matching, zero cross-domain false positives).
  - **Optional custom noise filtering**: Ships with an empty `custom_noise_terms: []` list by default so it applies cleanly across all Plant Science subfields; pass domain-specific noise terms via `--noise-terms`, `--noise-file`, `config.yaml`, or Boolean `NOT (...)`.
- **Bidirectional Citation Snowballing | 双向引文网络滚雪球**
  - Pure-plant balanced seed selection (classics + reviews + recent frontier) + optional `--seed-dois` manual seed injection.
  - Unbounded backward snowballing (all co-cited references + newest-first round-robin up to 600 refs) + dual-track forward snowballing (top cited + newest publications) + PubMed abstract enrichment for abstract-less OpenAlex entries.
- **Zero-Hallucination 3-Way Verification Gate | 强制三方元数据校验**
  - Every reference traces directly to raw cached API payloads (`work/raw/`) and is cross-verified against **Crossref + OpenAlex + PubMed (+ bioRxiv)** for DOI resolution, title similarity (`≥ 88%`), year alignment, author surname match, and retraction/corrigendum rejection (`work/rejected.log`).
- **EndNote-First Delivery | EndNote 原生无缝对接**
  - Exports **`references.ris`** containing all verified papers with full abstracts and EndNote **`Label` (`LB`) / `Keywords` (`KW`)** tags distinguishing **`Review`** vs. **`Research Paper`**, ready for one-click institutional **Find Full Text**.
  - Also outputs compact **`paper_list.txt`** (`[No] [Review|Research Paper] Title | Year / Journal | DOI | Link | Status`), **`paper_list.md`**, **`paper_list.csv`** (Excel UTF-8 BOM), **`references.bib`**, and **`run_report.md`**.
  - Optional `--download-pdfs` opt-in for legal OA PDF downloading (PMC / bioRxiv / Unpaywall / OpenAlex with `%PDF-` & `pypdf` integrity verification, sorted into `pdfs/review/` and `pdfs/research/`).

---

## Repository Layout | 目录结构

```text
.
├── .agents/skills/paper-screen/   # Installable Antigravity Skill package
│   ├── SKILL.md                   # Skill trigger & workflow instructions
│   ├── config.yaml                # Default window (20 yrs), 52 journals, custom_noise_terms
│   ├── requirements.txt           # Lightweight pure-Python dependencies
│   ├── references/                # API setup & Boolean query guides
│   └── scripts/                   # Modular Python pipeline & 4-DB adapters
└── tests/
    └── test_paper_screen.py       # Unit test suite (pytest)
```

---

## Installation | 安装指南

### 1. Install the Skill (Antigravity Global or Workspace)
Copy `.agents/skills/paper-screen/` into either:
- **Global skills directory**: `~/.gemini/config/skills/paper-screen/` (Windows: `%USERPROFILE%\.gemini\config\skills\paper-screen\`)
- **Project workspace**: `<your-project>/.agents/skills/paper-screen/`

### 2. Create an Isolated Python Virtual Environment (Python 3.10+)

```powershell
# Windows (PowerShell)
python -m venv "$env:USERPROFILE\.config\paper-screen\venv"
& "$env:USERPROFILE\.config\paper-screen\venv\Scripts\python.exe" -m pip install -r ".agents\skills\paper-screen\requirements.txt"
```

```bash
# macOS / Linux
python3 -m venv ~/.config/paper-screen/venv
~/.config/paper-screen/venv/bin/pip install -r .agents/skills/paper-screen/requirements.txt
```

### 3. Configure Private API Credentials (Never Commit!)
Create `~/.config/paper-screen/secrets.env` (Windows: `%USERPROFILE%\.config\paper-screen\secrets.env`):

```dotenv
# Strongly recommended (free) — 10x OpenAlex daily budget & deep pagination:
# https://openalex.org/settings/api
OPENALEX_API_KEY=your_openalex_api_key

# Strongly recommended — required for Unpaywall OA & polite Crossref/NCBI headers:
USER_EMAIL=your_real_email@university.edu

# Optional — Clarivate Web of Science Starter API (https://developer.clarivate.com/):
# WOS_API_KEY=your_wos_starter_api_key

# Optional — NCBI API key (raises PubMed limit from 3 req/s to 10 req/s):
# NCBI_API_KEY=your_ncbi_api_key
```

---

## Quick Start | 快速使用

### Option A: Use Directly Inside Antigravity Chat
Simply ask the agent in natural language:
- *"Use `paper-screen` to search `("WRKY" OR "MYB") AND (Arabidopsis OR rice)` and save results to `./wrky_lit`."*
- *"Use `paper-screen` to search `(ABC OR "ATP-binding cassette") AND (plant OR plants)` with custom noise terms `cancer,chemotherapy,biofilm` and seed DOI `10.1111/jipb.13806`."*

### Option B: Run via CLI

```powershell
# 1. Preflight check
python .agents/skills/paper-screen/scripts/pipeline.py preflight

# 2. Stage 1: Plan & inspect compiled 4-database queries (Gate 1)
python .agents/skills/paper-screen/scripts/pipeline.py plan `
  --query "(ABC OR ATP-binding cassette) AND (plant OR plants)" `
  --output-dir "./abc_in_plants" `
  --noise-terms "cancer,chemotherapy,biofilm"

# 3. Execute Stages 2–7 after confirming Gate 1
python .agents/skills/paper-screen/scripts/pipeline.py run `
  --output-dir "./abc_in_plants" --confirm
```

#### Useful Optional Flags
- `--years 10` or `--year-from 2015 --year-to 2026` (default: last 20 years for Round 0; backward snowballing has no year floor)
- `--min-score 60.0` / `--max-papers 500` (automatic relevance score cutoff)
- `--seed-dois "10.1073/pnas.0134257100,10.1111/jipb.13806"` (manual seed priority)
- `--noise-terms "term1,term2"` or `--noise-file ./noise.txt` (custom noise terms)
- `--wos-export ./savedrecs.txt` (merge local Clarivate WoS `.txt`/`.tsv`/`.ris`/`.bib` export without an API key)
- `--download-pdfs` (opt-in legal OA PDF download into `pdfs/review/` and `pdfs/research/`)

---

## Importing into EndNote | 导入 EndNote 拉取全文

1. In EndNote, go to **File → Import → File...**, choose `references.ris`.
2. Set **Import Option** to **`Reference Manager (RIS)`** and **Text Translation** to **`Unicode (UTF-8)`**.
3. Sort or create Smart Groups by **`Label`** (`Review` vs. `Research Paper`).
4. On your campus network/VPN (with your university library's **OpenURL Path** configured under `Preferences → Find Full Text`), select references in batches of 50–80 and right-click **Find Full Text**.

---

## Running Tests | 运行测试

```powershell
pytest -v tests/test_paper_screen.py
```

---

## Legal & Ethical Compliance | 合规声明

This tool strictly uses official scholarly APIs and respectful rate limiting. Optional PDF downloads use only legal Open Access endpoints (PMC / Europe PMC, bioRxiv, Unpaywall, OpenAlex/Crossref) and never bypass paywalls, CAPTCHAs, or anti-bot protections.
