# API Key Setup & Credential Guide

Store all private credentials in `~/.config/paper-screen/secrets.env` (Windows: `%USERPROFILE%\.config\paper-screen\secrets.env`, never inside the skill code or output folders):

```dotenv
USER_EMAIL=your_real_email@university.edu
OPENALEX_API_KEY=your_openalex_api_key
WOS_API_KEY=your_wos_starter_api_key
NCBI_API_KEY=your_optional_ncbi_api_key
```

## 1. OpenAlex API Key (Strongly Recommended, Free)
- Register at https://openalex.org/settings/api
- Provides $1.00/day free budget (10x anonymous tier), 30 req/s, full cursor pagination, and fast batch ID lookups for citation snowballing.

## 2. Web of Science Starter API Key (Recommended for WoS)
- Register at https://developer.clarivate.com/ and subscribe an application to **Web of Science Starter API**.
- Institutional email plan: **5,000 req/day**, 5 req/s, includes Times Cited.
- Free Trial plan: **50 req/day**, 1 req/s (500 papers = 10 requests at 50/page).
- **Zero-Key Fallback**: Export results from your university Web of Science web portal as Full Record Plain Text (`savedrecs.txt`), BibTeX (`.bib`), RIS (`.ris`), or Tab-delimited (`.txt`/`.tsv`), and pass `--wos-export "<path>"`.

## 3. Real Email Address (`USER_EMAIL`, Strongly Recommended)
- Required by **Unpaywall API** to discover legal Gold/Hybrid/Green OA PDF URLs. Placeholder emails are rejected by Unpaywall.
- Also sent politely to NCBI E-utilities and Crossref API.

## 4. NCBI API Key (Optional, Free)
- Sign in to https://www.ncbi.nlm.nih.gov/account/settings/ and click **Create an API Key**.
- Raises PubMed E-utilities throughput from 3 req/s to 10 req/s.
