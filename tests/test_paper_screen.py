"""Unit tests for paper-screen V2.0 core modules."""
from __future__ import annotations

import sys
from pathlib import Path

SKILL_SCRIPTS = Path(__file__).resolve().parent.parent / ".agents" / "skills" / "paper-screen" / "scripts"
sys.path.insert(0, str(SKILL_SCRIPTS))

from config_loader import load_config
from downloader import build_safe_pdf_filename, validate_pdf_file
from exporter import export_deliverables, status_label_for_record
from models import PaperRecord, classify_paper_category, normalize_doi
from query_builder import build_query_plan, evaluate_ast_on_text, node_from_dict, parse_boolean_query
from snowball import (
    build_preferred_journal_set,
    deduplicate_records,
    is_preferred_journal,
    score_plant_relevance,
    select_balanced_seeds,
)
from sources.wos import _parse_bib, _parse_ris, _parse_wos_plaintext


def test_boolean_ast_and_or_not():
    q = '("ABC transporter" OR ABCG) AND ("medicinal plant" OR "Salvia miltiorrhiza") NOT (cancer OR tumor)'
    ast = parse_boolean_query(q)
    assert evaluate_ast_on_text(ast, "ABCG transporters regulate tanshinone secretion in Salvia miltiorrhiza")
    assert not evaluate_ast_on_text(ast, "ABCG2 drives multidrug resistance in breast cancer patients")
    assert not evaluate_ast_on_text(ast, "WRKY transcription factor in Salvia miltiorrhiza")


def test_natural_query_with_inline_acronym_and_ampersand():
    plan = build_query_plan(
        "ATP-Binding Cassette (ABC) Transporters & Medicinal Plants",
        year_from=2016,
        year_to=2026,
        expand_synonyms=True,
    )
    ast = node_from_dict(plan["ast"])
    assert "TS=(" in plan["compiled"]["wos"]
    assert "AND PY=(2016-2026)" in plan["compiled"]["wos"]
    assert '"ATP-Binding Cassette Transporters"[mh]' in plan["compiled"]["pubmed"]
    assert '"Plants, Medicinal"[mh]' in plan["compiled"]["pubmed"]
    assert 'SRC:PPR AND (PUBLISHER:"bioRxiv" OR DOI:10.1101*)' in plan["compiled"]["biorxiv_europepmc"]
    assert evaluate_ast_on_text(
        ast, "Functional analysis of ABC transporters in medicinal plants for alkaloid accumulation"
    )


def test_unparenthesized_or_and_natural_query():
    plan = build_query_plan(
        "ABC or ATP-Binding Cassette Transporters and Medicinal Plants",
        year_from=2016,
        year_to=2026,
        expand_synonyms=True,
    )
    ast = node_from_dict(plan["ast"])
    # Must require BOTH ABC-transporter concept AND medicinal plant concept
    assert evaluate_ast_on_text(
        ast, "ABCG transporters regulate secondary metabolites in medicinal plants"
    )
    assert not evaluate_ast_on_text(
        ast, "ABC model of flower development in Arabidopsis petals"
    )
    assert not evaluate_ast_on_text(
        ast, "ABC transporter expression in human breast cancer cells"
    )


def test_plant_relevance_penalizes_clinical_oncology():
    plan = build_query_plan("ATP-Binding Cassette (ABC) Transporters & Medicinal Plants", 2016, 2026)
    ast = node_from_dict(plan["ast"])
    plant_vocab = ["plant", "medicinal plant", "salvia", "alkaloid", "vacuole", "secondary metabolite"]
    clinical_vocab = ["breast cancer", "chemotherapy", "carcinoma", "clinical trial", "patients with"]

    good = PaperRecord(
        title="ABCG transporters mediate secondary metabolite transport in medicinal plant Salvia miltiorrhiza",
        abstract="Vacuolar sequestration of alkaloids in plants.",
        journal="The Plant Cell",
        year=2024,
        sources=["WoS", "PubMed", "OpenAlex"],
        cited_by_count=45,
    )
    bad = PaperRecord(
        title="ABC transporter ABCB1 and chemotherapy resistance in patients with breast cancer",
        abstract="Retrospective clinical trial of carcinoma patients.",
        journal="Journal of Oncology",
        year=2024,
        sources=["OpenAlex"],
        cited_by_count=80,
    )
    s_good = score_plant_relevance(good, ast, plan["positive_terms"], plan["negative_terms"], plant_vocab, clinical_vocab)
    s_bad = score_plant_relevance(bad, ast, plan["positive_terms"], plan["negative_terms"], plant_vocab, clinical_vocab)
    assert s_good > 70.0
    assert s_bad < 25.0


def test_doi_normalization_and_dedup():
    assert normalize_doi("https://doi.org/10.1093/PLCELL/KOAE123.") == "10.1093/plcell/koae123"
    r1 = PaperRecord(title="Plant ABCG", doi="10.1093/plcell/koae123", sources=["WoS"], year=2024)
    r2 = PaperRecord(title="Plant ABCG", doi="10.1093/plcell/koae123", sources=["PubMed"], pmid="12345678", pmcid="PMC9999")
    merged = deduplicate_records([r1, r2])
    assert len(merged) == 1
    assert set(merged[0].sources) == {"WoS", "PubMed"}
    assert merged[0].pmcid == "PMC9999"


def test_wos_local_export_parsers():
    pt = (
        "FN Clarivate Analytics Web of Science\n"
        "VR 1.0\n"
        "PT J\n"
        "AU Zhang, Y\n"
        "TI Plant ABCG transporters in medicinal herbs\n"
        "SO PLANT PHYSIOLOGY\n"
        "PY 2024\n"
        "DI 10.1093/plphys/kiae001\n"
        "TC 12\n"
        "ER\n"
    )
    recs = _parse_wos_plaintext(pt, "savedrecs.txt")
    assert len(recs) == 1
    assert recs[0].doi == "10.1093/plphys/kiae001"
    assert recs[0].cited_by_count == 12

    ris = "TY  - JOUR\nTI  - Alkaloid transport in Catharanthus\nAU  - Li, M\nPY  - 2023\nDO  - 10.1111/nph.18900\nER  -\n"
    assert len(_parse_ris(ris, "a.ris")) == 1

    bib = "@article{li2023, title={Alkaloid transport}, author={Li, M}, journal={New Phytol}, year={2023}, doi={10.1111/nph.18900}}"
    assert len(_parse_bib(bib, "a.bib")) == 1


def test_pdf_validation_rejects_html_paywall(tmp_path: Path):
    fake_pdf = tmp_path / "paywall.pdf"
    fake_pdf.write_bytes(b"<html><body>Please sign in to access this article</body></html>" * 500)
    ok, reason = validate_pdf_file(fake_pdf, min_bytes=100)
    assert not ok
    assert "%PDF-" in reason


def test_smabcg1_smabcg24_plant_gene_regex_and_30_medicinal_species():
    plan = build_query_plan(
        "ABC or ATP-Binding Cassette Transporters and Medicinal Plants",
        year_from=2016,
        year_to=2026,
        expand_synonyms=True,
    )
    ast = node_from_dict(plan["ast"])
    chunks = plan["compiled"]["openalex_chunks"]
    # 30 medicinal plant species + semantic terms -> chunked into multiple compact OpenAlex subqueries
    assert len(chunks) >= 3
    assert "Salvia miltiorrhiza" in plan["compiled"]["pubmed"]
    assert "Dioscorea polystachya" in plan["compiled"]["wos"]

    # Both benchmark papers MUST match the AST even from title alone (Elsevier empty-abstract case!)
    assert evaluate_ast_on_text(
        ast, "The ABC transporter SmABCG1 mediates tanshinones export from the peridermic cells of Salvia miltiorrhiza root"
    )
    assert evaluate_ast_on_text(
        ast, "Identification and functional characterization of SmABCG24 regulating tanshinone transport in Salvia miltiorrhiza"
    )


def test_custom_noise_terms_default_empty_and_cli_custom_filtering(tmp_path: Path):
    cfg = load_config()
    plant_cfg = cfg["plant_domain"]
    # Built-in noise list MUST be empty by default for general Plant Science sharing
    assert plant_cfg.get("custom_noise_terms") == []
    assert "negative_clinical_terms" not in plant_cfg

    plan = build_query_plan("ABC or ATP-Binding Cassette Transporters and Medicinal Plants", 2006, 2026)
    ast = node_from_dict(plan["ast"])

    yeast_plant_assay = PaperRecord(
        title="Identification and functional characterization of SmABCG24 regulating tanshinone transport in Salvia miltiorrhiza",
        abstract="Heterologous expression in Saccharomyces cerevisiae demonstrated that SmABCG24-expressing yeast cells efficiently exported tanshinone IIA in specialized metabolite transport.",
        journal="International journal of biological macromolecules",
        year=2026,
        sources=["PubMed", "OpenAlex"],
    )
    candida_extract = PaperRecord(
        title="Modulation of the Antifungal Activity of New Medicinal Plant Extracts Active on Candida glabrata by the Major Transporters and Regulators of the Pleiotropic Drug-Resistance Network in Saccharomyces cerevisiae",
        abstract="Antifungal activity of medicinal plant extracts tested on Candida glabrata and yeast multidrug efflux pumps.",
        journal="Antimicrobial Agents and Chemotherapy",
        year=2009,
        sources=["PubMed", "OpenAlex"],
    )

    custom_noise = ["candida glabrata", "antifungal activity", "medicinal plant extracts"]
    s_plant = score_plant_relevance(
        yeast_plant_assay,
        ast,
        plan["positive_terms"],
        plan["negative_terms"],
        plant_cfg["positive_terms"],
        custom_noise,
        preferred_journals=plant_cfg["preferred_journals"],
    )
    s_candida = score_plant_relevance(
        candida_extract,
        ast,
        plan["positive_terms"],
        plan["negative_terms"],
        plant_cfg["positive_terms"],
        custom_noise,
        preferred_journals=plant_cfg["preferred_journals"],
    )
    assert s_plant >= 80.0
    assert s_candida < 50.0

    # Verify CLI --noise-terms and --noise-file persist into query_plan.json
    import json
    from pipeline import main as pipeline_main

    noise_file = tmp_path / "noise.txt"
    noise_file.write_text("# comment\nbiofilm\ncandida glabrata\n", encoding="utf-8")
    out_dir = tmp_path / "plan_out"
    rc = pipeline_main(
        [
            "plan",
            "--query",
            "WRKY AND plant",
            "--output-dir",
            str(out_dir),
            "--noise-terms",
            "cancer,chemotherapy",
            "--noise-file",
            str(noise_file),
        ]
    )
    assert rc == 0
    saved = json.loads((out_dir / "work" / "query_plan.json").read_text(encoding="utf-8"))
    assert saved["params"]["custom_noise_terms"] == [
        "cancer",
        "chemotherapy",
        "biofilm",
        "candida glabrata",
    ]


def test_preferred_52_journals_exact_matching_and_20_year_default():
    cfg = load_config()
    assert cfg["retrieval"]["default_years"] == 20
    journals = cfg["plant_domain"]["preferred_journals"]
    assert len(journals) == 52
    pref_set = build_preferred_journal_set(journals)

    # True positives (exact + normalized location/subtitle/alias variants)
    for j in (
        "Nature",
        "Science",
        "Cell",
        "Proceedings of the National Academy of Sciences",
        "PNAS",
        "The Plant Cell",
        "Plant Cell",
        "Plants (Basel, Switzerland)",
        "Plant science : an international journal of experimental plant biology",
        "aBIOTECH",
        "PloS one",
        "Medicinal Plant Biology",
        "Journal of Integrative Plant Biology",
        "J. Integr. Plant Biol.",
        "JIPB",
        "Plant J.",
        "Trends Plant Sci.",
        "Proc. Natl. Acad. Sci. U. S. A.",
        "Hortic. Plant J.",
        "Mol. Hortic.",
        "Front. Plant Sci.",
        "Nat. Plants",
        "IJMS",
        "Molecules (Basel, Switzerland)",
        "Cells (Basel, Switzerland)",
    ):
        assert is_preferred_journal(j, pref_set), f"Expected match for {j}"

    # True negatives (must NOT false-match substring lookalikes!)
    for bad_j in (
        "Nature Medicine",
        "Nature Cancer",
        "Cancer Cell",
        "Cell Death & Disease",
        "Journal of Animal Science",
        "Science of the Total Environment",
        "Blood Cells",
    ):
        assert not is_preferred_journal(bad_j, pref_set), f"Unexpected false match for {bad_j}"


def test_review_vs_research_classification_and_seed_selection():
    r_rev_title = PaperRecord(title="Plant ABC transporters: a review", journal="Planta", doc_type="article", doi="10.1000/rev1", openalex_id="W1", relevance_score=92.0, cited_by_count=40, year=2024)
    r_rev_journal = PaperRecord(title="ABC proteins in plants", journal="Trends in Plant Science", doc_type="article", doi="10.1000/rev2", openalex_id="W2", relevance_score=90.0, cited_by_count=80, year=2023)
    r_res = PaperRecord(title="Genome-wide analysis of ABCG transporters in Salvia miltiorrhiza", journal="BMC Plant Biology", doc_type="article", doi="10.1000/res1", openalex_id="W3", relevance_score=96.0, cited_by_count=25, year=2025)
    r_cancer = PaperRecord(title="Medicinal plants for cancer therapy targeting ABC transporters", abstract="Chemotherapy resistance in cancer cells", journal="Frontiers in Pharmacology", doc_type="review", doi="10.1000/can1", openalex_id="W4", relevance_score=55.0, cited_by_count=300, year=2018)
    r_manual = PaperRecord(title="CjMDR1 in Coptis japonica", journal="PNAS", doc_type="article", doi="10.1073/pnas.0134257100", openalex_id="W5", relevance_score=70.0, cited_by_count=306, year=2003)

    assert classify_paper_category(r_rev_title) == "review"
    assert classify_paper_category(r_rev_journal) == "review"
    assert classify_paper_category(r_res) == "research"

    seeds = select_balanced_seeds(
        [r_rev_title, r_rev_journal, r_res, r_cancer, r_manual],
        min_seeds=3,
        max_seeds=4,
        manual_seed_dois=["https://doi.org/10.1073/pnas.0134257100"],
        positive_terms=["ABC transporter", "medicinal plant"],
        clinical_negative_vocab=["cancer", "chemotherapy"],
        min_seed_relevance=65.0,
    )
    seed_dois = [s.doi for s in seeds]
    # Manual seed MUST be first, and cancer high-cited paper MUST be excluded from plant seeds
    assert seed_dois[0] == "10.1073/pnas.0134257100"
    assert "10.1000/can1" not in seed_dois


def test_compact_paper_list_txt_exact_field_order(tmp_path: Path):
    pdfs = tmp_path / "pdfs"
    rev_dir = pdfs / "review"
    res_dir = pdfs / "research"
    fb = pdfs / "preprint_fallbacks"
    rev_dir.mkdir(parents=True)
    res_dir.mkdir(parents=True)
    fb.mkdir(parents=True)
    p1 = res_dir / "001_test.pdf"
    p1.write_bytes(b"%PDF-1.4 dummy")
    p3 = fb / "003_preprint.pdf"
    p3.write_bytes(b"%PDF-1.4 dummy")
    p4 = rev_dir / "004_review.pdf"
    p4.write_bytes(b"%PDF-1.4 dummy")

    r1 = PaperRecord(
        title="Plant ABCG paper",
        authors=["Zhang, Wei"],
        year=2024,
        journal="The Plant Cell",
        doi="10.1093/plcell/koae123",
        doc_type="article",
        sources=["WoS", "PubMed"],
        verification_status="VERIFIED",
        download_status="DOWNLOADED",
        local_pdf_path="pdfs/research/001_test.pdf",
    )
    r2 = PaperRecord(
        title="Paywalled Medicinal Plant paper",
        authors=["Li, Ming"],
        year=2023,
        journal="New Phytologist",
        doi="10.1111/nph.18900",
        doc_type="article",
        sources=["OpenAlex"],
        verification_status="VERIFIED",
        download_status="UNDOWNLOADED",
        download_note="HTTP 403",
    )
    r3 = PaperRecord(
        title="Paywalled with Preprint Fallback",
        authors=["Wang, Fang"],
        year=2025,
        journal="Nature Plants",
        doi="10.1038/s41477-025-00001-x",
        preprint_doi="10.1101/2024.09.01.111111",
        doc_type="article",
        sources=["OpenAlex", "bioRxiv"],
        verification_status="VERIFIED",
        download_status="PREPRINT_FALLBACK",
        local_pdf_path="pdfs/preprint_fallbacks/003_preprint.pdf",
    )
    r4 = PaperRecord(
        title="Medicinal Plant ABC Transporters: A Review",
        authors=["Chen, Lin"],
        year=2025,
        journal="Trends in Plant Science",
        doi="10.1016/j.tplants.2025.01.001",
        doc_type="review",
        sources=["OpenAlex"],
        verification_status="VERIFIED",
        download_status="DOWNLOADED",
        local_pdf_path="pdfs/review/004_review.pdf",
    )

    plan = build_query_plan("ATP-Binding Cassette (ABC) Transporters & Medicinal Plants", 2016, 2026)
    summary = export_deliverables([r1, r2, r3, r4], [], plan, {"wos_fetched": 1}, tmp_path)
    assert summary["qa_passed"] is True
    assert summary["counts"]["downloaded_research"] == 1
    assert summary["counts"]["downloaded_review"] == 1

    txt = (tmp_path / "paper_list.txt").read_text(encoding="utf-8")
    assert "[001] [Research Paper] Plant ABCG paper | 2024 / The Plant Cell | DOI: 10.1093/plcell/koae123 | Link: https://doi.org/10.1093/plcell/koae123 | [已下载]" in txt
    assert "[002] [Research Paper] Paywalled Medicinal Plant paper | 2023 / New Phytologist | DOI: 10.1111/nph.18900 | Link: https://doi.org/10.1111/nph.18900 | 【未下载】" in txt
    assert "[003] [Research Paper] Paywalled with Preprint Fallback | 2025 / Nature Plants | DOI: 10.1038/s41477-025-00001-x | Link: https://doi.org/10.1038/s41477-025-00001-x | 【未下载（正式版受限；已下载预印本备阅）】" in txt
    assert "[004] [Review] Medicinal Plant ABC Transporters: A Review | 2025 / Trends in Plant Science | DOI: 10.1016/j.tplants.2025.01.001 | Link: https://doi.org/10.1016/j.tplants.2025.01.001 | [已下载]" in txt
    assert "10.1111/nph.18900" in txt.split("DOI 汇总")[1]
    assert "10.1038/s41477-025-00001-x" in txt.split("DOI 汇总")[1]
    assert status_label_for_record(r2) == "【未下载】"
    assert len(str(build_safe_pdf_filename(1, r1, res_dir))) <= 180

    # Verify EndNote RIS contains ALL papers with Label (LB) and Keyword (KW) Review/Research Paper tags
    ris = (tmp_path / "references.ris").read_text(encoding="utf-8")
    assert ris.count("TY  - JOUR") == 4
    assert "LB  - Review" in ris
    assert "KW  - Review" in ris
    assert "LB  - Research Paper" in ris
    assert load_config()["download"]["enabled"] is False
