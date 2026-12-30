# Plant Biology Boolean Queries & Disambiguation Guide

## Supported Boolean Syntax
`paper-screen` parses arbitrary multi-keyword Boolean queries into a unified AST and compiles them natively for Web of Science, PubMed, OpenAlex, and bioRxiv:

- **Operators (case-insensitive)**: `AND`, `OR`, `NOT` (plus `&` → `AND`, `|` → `OR`)
- **Grouping**: parentheses `(...)`
- **Exact phrases**: `"..."`
- **Parenthetical abbreviations**: e.g., `ATP-Binding Cassette (ABC) Transporters & Medicinal Plants` automatically recognizes `ATP-Binding Cassette` + `ABC` as an `OR` synonym cluster `AND`-joined with `Medicinal Plants`.

## Examples
1. `ATP-Binding Cassette (ABC) Transporters & Medicinal Plants`
2. `("ABC transporter" OR ABCG OR ABCC) AND ("medicinal plant" OR "Salvia miltiorrhiza" OR "Catharanthus roseus")`
3. `("abscisic acid" OR ABA) AND ("stomatal closure" OR drought) AND (Arabidopsis OR crop) NOT ("applied behavior analysis" OR autism)`

## Custom Noise Terms (Optional)
By default, `config.yaml` ships with an empty `custom_noise_terms: []` list so the skill applies cleanly across all Plant Science subfields (molecular biology, physiology, plant-microbe interactions, agronomy, genomics, specialized metabolism).

Whenever a topic shares acronyms or terms with non-plant disciplines (e.g., `ABA` vs. Applied Behavior Analysis, `ABC` vs. oncology multidrug resistance, `ROS` vs. Robot Operating System, or plant-extract antimicrobial assays), pass custom noise terms in any of three ways:
1. Inline CLI flag: `--noise-terms "cancer,chemotherapy,biofilm,candida glabrata"`
2. Reusable text file (one term per line): `--noise-file ./my_noise_terms.txt`
3. Persistent defaults in `config.yaml` under `plant_domain.custom_noise_terms`
4. Or hard Boolean exclusions directly in `--query` using `NOT (...)`.
