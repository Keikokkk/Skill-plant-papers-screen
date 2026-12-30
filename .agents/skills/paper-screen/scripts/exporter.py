"""Deliverable exporter (compact paper_list.txt, .md, .csv, .bib, run_report.md) + Gate 3 QA."""
from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from models import PaperRecord, classify_paper_category


def category_label_for_record(rec: PaperRecord) -> str:
    """Human-readable paper type tag for all list outputs."""
    return "Review" if classify_paper_category(rec) == "review" else "Research Paper"


def status_label_for_record(rec: PaperRecord) -> str:
    """User-locked V2.0 status label specification."""
    if rec.download_status == "DOWNLOADED":
        if rec.verification_status == "PREPRINT_ONLY":
            return "[已下载][Preprint]"
        return "[已下载]"
    if rec.download_status == "PREPRINT_FALLBACK":
        return "【未下载（正式版受限；已下载预印本备阅）】"
    return "【未下载】"


def _bibtex_key(rec: PaperRecord, idx: int) -> str:
    surname = re.sub(r"[^a-zA-Z0-9]", "", rec.first_author_surname() or "anon")
    year = str(rec.year or "xxxx")
    first_word = re.sub(r"[^a-zA-Z0-9]", "", (rec.title.split() or ["paper"])[0]).lower()[:10]
    return f"{surname}{year}{first_word}_{idx:03d}"


def _format_ris_entries(records: List[PaperRecord]) -> str:
    """Format records as EndNote-native UTF-8 RIS with Label (LB) & Keyword (KW) Review/Research Paper tags."""
    blocks: List[str] = []
    for rec in records:
        cat = category_label_for_record(rec)
        lines = ["TY  - JOUR"]
        lines.append(f"TI  - {(rec.title or '').replace(chr(10), ' ').strip()}")
        for au in rec.authors:
            au_clean = au.replace("\n", " ").strip()
            if au_clean:
                lines.append(f"AU  - {au_clean}")
        if rec.year:
            lines.append(f"PY  - {rec.year}")
        if rec.journal:
            j_clean = rec.journal.replace("\n", " ").strip()
            lines.append(f"JO  - {j_clean}")
            lines.append(f"T2  - {j_clean}")
        if rec.doi:
            lines.append(f"DO  - {rec.doi}")
        link = rec.canonical_link()
        if link:
            lines.append(f"UR  - {link}")
        if rec.pmid:
            lines.append(f"AN  - PMID:{rec.pmid}")
        if rec.abstract:
            lines.append(f"AB  - {rec.abstract.replace(chr(10), ' ').strip()}")
        lines.append(f"LB  - {cat}")
        lines.append(f"KW  - {cat}")
        lines.append(f"N1  - [{cat}] | Sources: {', '.join(rec.sources)} ({rec.discovery_round}) | Score: {rec.relevance_score}")
        lines.append("ER  - ")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _bib_escape(text: str) -> str:
    return (text or "").replace("{", "\\{").replace("}", "\\}").replace("\n", " ").strip()


def export_deliverables(
    records: List[PaperRecord],
    rejected: List[Tuple[PaperRecord, str]],
    query_plan: Dict[str, Any],
    funnel_stats: Dict[str, Any],
    output_dir: Path,
) -> Dict[str, Any]:
    """Write paper_list.txt, paper_list.md, paper_list.csv, references.bib, rejected.log, run_report.md."""
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_total = len(records)
    n_rev_total = sum(1 for r in records if classify_paper_category(r) == "review")
    n_res_total = n_total - n_rev_total
    n_dl = sum(1 for r in records if r.download_status == "DOWNLOADED")
    n_dl_rev = sum(
        1 for r in records if r.download_status == "DOWNLOADED" and classify_paper_category(r) == "review"
    )
    n_dl_res = n_dl - n_dl_rev
    n_fb = sum(1 for r in records if r.download_status == "PREPRINT_FALLBACK")
    n_un = sum(1 for r in records if r.download_status == "UNDOWNLOADED")

    # 1. Compact paper_list.txt (EXACT user-locked order: 名称 | 年份/期刊 | DOI | Link | 状态/【未下载】)
    if n_dl == 0 and n_fb == 0:
        summary_line = (
            f"统计摘要: 校验通过 {n_total} 篇 (Review: {n_rev_total}, Research Paper: {n_res_total}) | "
            f"已全部导出至 references.ris 供 EndNote 校园网拉取全文 (剔除异常/撤稿 {len(rejected)} 篇)"
        )
    else:
        summary_line = (
            f"统计摘要: 校验通过 {n_total} 篇 (Review: {n_rev_total}, Research Paper: {n_res_total}) | "
            f"已下载 {n_dl} 篇 (review: {n_dl_rev}, research: {n_dl_res}) | "
            f"预印本备阅 {n_fb} 篇 | 【未下载】 {n_un} 篇 (剔除异常/撤稿 {len(rejected)} 篇)"
        )
    txt_lines: List[str] = [
        "=" * 80,
        "Paper Screen 植物生物学参考文献清单",
        f"检索主题: {query_plan.get('raw_query', '')}",
        f"生成时间: {now_str}",
        summary_line,
        "=" * 80,
        "",
    ]

    undownloaded_dois: List[str] = []
    for idx, rec in enumerate(records, start=1):
        cat_tag = category_label_for_record(rec)
        year_s = str(rec.year) if rec.year else "N/A"
        journal_s = rec.journal or "Unknown Journal"
        doi_s = rec.doi if rec.doi else (f"PMID:{rec.pmid}" if rec.pmid else "N/A")
        link_s = rec.canonical_link() or "N/A"
        status_s = status_label_for_record(rec)
        txt_lines.append(
            f"[{idx:03d}] [{cat_tag}] {rec.title} | {year_s} / {journal_s} | DOI: {doi_s} | Link: {link_s} | {status_s}"
        )
        if rec.download_status in ("UNDOWNLOADED", "PREPRINT_FALLBACK") and rec.doi:
            undownloaded_dois.append(rec.doi)

    if undownloaded_dois:
        txt_lines.extend(
            [
                "",
                "-" * 80,
                f"【未下载正式版文献 DOI 汇总（共 {len(undownloaded_dois)} 篇，方便校园网 Zotero / EndNote 批量补齐）】",
                "-" * 80,
                *undownloaded_dois,
            ]
        )

    txt_path = output_dir / "paper_list.txt"
    txt_path.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

    # 2. paper_list.md (rich Markdown inventory)
    md_lines: List[str] = [
        f"# Paper Screen 文献清单 — {query_plan.get('raw_query', '')}",
        "",
        f"- **生成时间**: {now_str}",
        f"- **校验通过**: {n_total} 篇（已下载 **{n_dl}** 篇 | 预印本备阅 **{n_fb}** 篇 | `【未下载】` **{n_un}** 篇 | 剔除 **{len(rejected)}** 篇）",
        "",
        "| # | 类型 | 名称 | 年份 / 期刊 | DOI | Link | 状态 | 来源与发现轮次 | 被引 | 本地文件 / 备注 |",
        "| ---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: | :--- |",
    ]
    for idx, rec in enumerate(records, start=1):
        cat_tag = category_label_for_record(rec)
        year_j = f"{rec.year or 'N/A'} / {rec.journal or 'N/A'}"
        doi_s = f"`{rec.doi}`" if rec.doi else (f"`PMID:{rec.pmid}`" if rec.pmid else "N/A")
        link_url = rec.canonical_link()
        link_md = f"[Link]({link_url})" if link_url else "N/A"
        status_s = status_label_for_record(rec)
        src_s = f"{', '.join(rec.sources)} ({rec.discovery_round})"
        note_s = f"`{rec.local_pdf_path}`" if rec.local_pdf_path else (rec.download_note or "无开放获取权限")
        title_esc = rec.title.replace("|", "\\|")
        year_j_esc = year_j.replace("|", "\\|")
        note_esc = note_s.replace("|", "\\|")
        md_lines.append(
            f"| {idx:03d} | {cat_tag} | {title_esc} | {year_j_esc} | {doi_s} | {link_md} | {status_s} | {src_s} | {rec.cited_by_count} | {note_esc} |"
        )
    md_path = output_dir / "paper_list.md"
    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # 3. paper_list.csv (UTF-8 BOM for seamless Windows Excel opening)
    csv_path = output_dir / "paper_list.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            [
                "No",
                "Title",
                "Year",
                "Journal",
                "DOI",
                "Link",
                "Status",
                "Authors",
                "PMID",
                "PMCID",
                "DocType",
                "Sources",
                "DiscoveryRound",
                "CitedBy",
                "RelevanceScore",
                "VerificationStatus",
                "LocalPDF",
                "DownloadNote",
                "PreprintDOI",
            ]
        )
        for idx, rec in enumerate(records, start=1):
            writer.writerow(
                [
                    f"{idx:03d}",
                    rec.title,
                    rec.year or "",
                    rec.journal,
                    rec.doi,
                    rec.canonical_link(),
                    status_label_for_record(rec),
                    "; ".join(rec.authors[:10]),
                    rec.pmid,
                    rec.pmcid,
                    category_label_for_record(rec),
                    ", ".join(rec.sources),
                    rec.discovery_round,
                    rec.cited_by_count,
                    rec.relevance_score,
                    rec.verification_status,
                    rec.local_pdf_path,
                    rec.download_note,
                    rec.preprint_doi,
                ]
            )

    # 4. references.bib
    bib_entries: List[str] = []
    for idx, rec in enumerate(records, start=1):
        bkey = _bibtex_key(rec, idx)
        etype = "misc" if rec.verification_status == "PREPRINT_ONLY" else "article"
        authors_bib = " and ".join(rec.authors) if rec.authors else "Unknown"
        lines = [
            f"@{etype}{{{bkey},",
            f"  title = {{{_bib_escape(rec.title)}}},",
            f"  author = {{{_bib_escape(authors_bib)}}},",
            f"  journal = {{{_bib_escape(rec.journal or 'bioRxiv')}}}," if etype == "article" else f"  howpublished = {{bioRxiv preprint}},",
        ]
        if rec.year:
            lines.append(f"  year = {{{rec.year}}},")
        if rec.doi:
            lines.append(f"  doi = {{{rec.doi}}},")
        if rec.canonical_link():
            lines.append(f"  url = {{{rec.canonical_link()}}},")
        lines.append(f"  note = {{{status_label_for_record(rec)} | {rec.verification_status}}}")
        lines.append("}")
        bib_entries.append("\n".join(lines))
    bib_path = output_dir / "references.bib"
    bib_path.write_text("\n\n".join(bib_entries) + "\n", encoding="utf-8")

    # 4b. EndNote-native RIS file containing ALL verified papers (with Review / Research Paper Label & Keyword tags)
    ris_all_path = output_dir / "references.ris"
    ris_all_path.write_text(_format_ris_entries(records), encoding="utf-8")

    # 5. work/rejected.log
    rej_lines = [f"# Paper Screen Rejected / Retracted Audit Log ({now_str})", ""]
    for i, (r, reason) in enumerate(rejected, start=1):
        rej_lines.append(
            f"[{i:03d}] {r.title} | {r.year or 'N/A'} | DOI: {r.doi or 'N/A'} | Sources: {','.join(r.sources)} | Reason: {reason}"
        )
    rej_path = work_dir / "rejected.log"
    rej_path.write_text("\n".join(rej_lines) + "\n", encoding="utf-8")

    # 6. Gate 3 Consistency QA Check
    qa_errors: List[str] = []
    if n_total != (n_dl + n_fb + n_un):
        qa_errors.append(f"Count mismatch: total={n_total} != dl({n_dl})+fb({n_fb})+un({n_un})")
    for idx, rec in enumerate(records, start=1):
        if rec.download_status in ("DOWNLOADED", "PREPRINT_FALLBACK"):
            full_pdf = output_dir / rec.local_pdf_path
            if not rec.local_pdf_path or not full_pdf.exists():
                qa_errors.append(f"Item [{idx:03d}] marked downloaded but missing file: {rec.local_pdf_path}")

    # 7. run_report.md
    comp = query_plan.get("compiled") or {}
    report_lines = [
        f"# Paper Screen 运行报告 — {query_plan.get('raw_query', '')}",
        "",
        f"- **运行时间**: {now_str}",
        f"- **初检年份窗口**: {query_plan.get('year_from')}–{query_plan.get('year_to')}（向后引文滚雪球不限年份）",
        f"- **Gate 3 交付一致性核验**: {'✅ PASS' if not qa_errors else '❌ FAILED: ' + '; '.join(qa_errors)}",
        "",
        "## 1. 检索漏斗统计",
        "",
        "| 阶段 | 数量 | 说明 |",
        "| :--- | ---: | :--- |",
        f"| Web of Science 初检 | {funnel_stats.get('wos_fetched', 0)} | {funnel_stats.get('wos_status', '')} |",
        f"| PubMed 初检 | {funnel_stats.get('pubmed_fetched', 0)} | {funnel_stats.get('pubmed_status', '')} |",
        f"| bioRxiv 初检 | {funnel_stats.get('biorxiv_fetched', 0)} | Europe PMC + 官方近 180 天 plant_biology |",
        f"| OpenAlex 初检 | {funnel_stats.get('openalex_fetched', 0)} | API Key 结构化检索 |",
        f"| Round 0 跨库去重后 | {funnel_stats.get('round0_deduped', 0)} | DOI 主去重 + 标题模糊次去重 |",
        f"| 选中种子文献 | {funnel_stats.get('seeds_used', 0)} | 奠基 + 前沿 + 综述平衡种子 |",
        f"| 滚雪球新增保留 | {funnel_stats.get('snowball_kept', 0)} | Backward({funnel_stats.get('backward_fetched', 0)}) + Forward({funnel_stats.get('forward_fetched', 0)}) |",
        f"| 合并去重总候选池 | {funnel_stats.get('post_snowball_total', 0)} | 含预印本转正合并 {funnel_stats.get('preprints_resolved_to_journal', 0)} 篇 |",
        f"| **强制校验通过（最终清单）** | **{n_total}** | Review: {n_rev_total} 篇, Research Paper: {n_res_total} 篇（全部已写入 `references.ris`） |",
        f"| 撤稿 / 校验失败剔除 | {len(rejected)} | 详见 `work/rejected.log` |",
        f"| 自动下载 PDF（默认关闭） | {n_dl} | `pdfs/review/` ({n_dl_rev} 篇) + `pdfs/research/` ({n_dl_res} 篇) |",
        f"| 预印本备阅 | {n_fb} | 存于 `pdfs/preprint_fallbacks/` |",
        f"| `【未下载】`（交由 EndNote 拉取） | {n_un} | 双击 `references.ris` 导入 EndNote 后右键 Find Full Text |",
        "",
        "## 2. 四库编译检索式留档",
        "",
        f"- **Web of Science**: `{comp.get('wos', '')}`",
        f"- **PubMed**: `{comp.get('pubmed', '')}`",
        f"- **OpenAlex**: `{comp.get('openalex', '')}`",
        f"- **bioRxiv (Europe PMC)**: `{comp.get('biorxiv_europepmc', '')}`",
        "",
    ]
    warnings = funnel_stats.get("warnings") or []
    if warnings:
        report_lines.append("## 3. 告警与提示")
        report_lines.append("")
        for w in warnings:
            report_lines.append(f"- {w}")
        report_lines.append("")

    report_path = output_dir / "run_report.md"
    report_path.write_text("\n".join(report_lines), encoding="utf-8")

    return {
        "paper_list_txt": str(txt_path),
        "paper_list_md": str(md_path),
        "paper_list_csv": str(csv_path),
        "references_bib": str(bib_path),
        "references_ris": str(ris_all_path),
        "run_report_md": str(report_path),
        "rejected_log": str(rej_path),
        "qa_passed": len(qa_errors) == 0,
        "qa_errors": qa_errors,
        "counts": {
            "total_verified": n_total,
            "total_review": n_rev_total,
            "total_research": n_res_total,
            "downloaded": n_dl,
            "downloaded_review": n_dl_rev,
            "downloaded_research": n_dl_res,
            "preprint_fallback": n_fb,
            "undownloaded": n_un,
            "rejected": len(rejected),
        },
    }
