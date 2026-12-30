"""Main CLI orchestrator for paper-screen V2.0 (preflight | plan | run | resume)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from config_loader import load_config, load_credentials, mask_secret
from downloader import download_verified_papers
from exporter import export_deliverables
from http_client import CachedAPIClient
from models import PaperRecord, normalize_doi, sanitize_filename_component
from preflight import run_preflight
from query_builder import build_query_plan, node_from_dict
from snowball import deduplicate_records, run_snowballing, score_plant_relevance, select_balanced_seeds
from sources.biorxiv import search_biorxiv
from sources.openalex import search_openalex
from sources.pubmed import search_pubmed
from sources.wos import load_wos_export_file, search_wos_starter
from verify import verify_candidates


def _default_output_dir(query: str) -> Path:
    slug = sanitize_filename_component(query, max_len=36)
    today = dt.date.today().strftime("%Y%m%d")
    return Path.cwd() / f"paper_screen_{slug}_{today}"


def _save_records(path: Path, records: List[PaperRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([r.to_dict() for r in records], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _load_records(path: Path) -> List[PaperRecord]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [PaperRecord.from_dict(x) for x in raw]


def cmd_preflight(args: argparse.Namespace) -> int:
    res = run_preflight(Path(args.config) if args.config else None)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print("=" * 72)
        print("Paper Screen V2.0 — Preflight Check")
        print("=" * 72)
        print(f"Python     : {res['python']} ({res['python_executable']})")
        print(f"Modules    : {'OK' if res['ok'] else 'MISSING ' + ', '.join(res['missing_modules'])}")
        c = res["credentials"]
        print(f"Secrets    : {c['secrets_file']} ({'存在' if c['secrets_file_exists'] else '尚未创建'})")
        print(f"  OPENALEX_API_KEY : {c['OPENALEX_API_KEY_masked']}")
        print(f"  WOS_API_KEY      : {c['WOS_API_KEY_masked']}")
        print(f"  USER_EMAIL       : {c['USER_EMAIL_value']}")
        print(f"  NCBI_API_KEY     : {c['NCBI_API_KEY_masked']}")
        if res["advisories"]:
            print("\n建议提示:")
            for a in res["advisories"]:
                print(f"  - {a}")
    return 0 if res["ok"] else 1


def cmd_plan(args: argparse.Namespace) -> int:
    cfg = load_config(Path(args.config) if args.config else None)
    creds = load_credentials(cfg)
    ret_cfg = cfg.get("retrieval") or {}
    dl_cfg = cfg.get("download") or {}

    now_year = dt.date.today().year
    year_to = args.year_to or now_year
    years = args.years or int(ret_cfg.get("default_years", 20))
    year_from = args.year_from or (year_to - years)

    per_db_limit = args.per_db_limit or int(ret_cfg.get("per_db_limit", 500))
    max_papers = args.max_papers or int(ret_cfg.get("max_papers", 500))
    min_final_relevance = (
        float(args.min_score)
        if args.min_score is not None
        else float(ret_cfg.get("min_final_relevance", 60.0))
    )
    preprint_mode = (args.preprint_fallback_mode or dl_cfg.get("preprint_fallback_mode", "B")).upper()

    out_dir = Path(args.output_dir) if args.output_dir else _default_output_dir(args.query)
    work_dir = out_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    plant_cfg = cfg.get("plant_domain") or {}
    medicinal_species = plant_cfg.get("medicinal_plant_species") or None

    plan = build_query_plan(
        raw_query=args.query,
        year_from=year_from,
        year_to=year_to,
        expand_synonyms=not args.no_expand,
        medicinal_species=medicinal_species,
    )
    seed_dois: List[str] = []
    for raw_item in args.seed_dois or []:
        for part in str(raw_item).split(","):
            norm = normalize_doi(part)
            if norm and norm not in seed_dois:
                seed_dois.append(norm)

    # Collect custom noise terms from config.yaml + --noise-terms + --noise-file
    custom_noise: List[str] = []
    cfg_noise = (
        plant_cfg.get("custom_noise_terms")
        or plant_cfg.get("negative_clinical_terms")
        or []
    )
    for t in cfg_noise:
        ts = str(t).strip()
        if ts and ts.lower() not in {x.lower() for x in custom_noise}:
            custom_noise.append(ts)
    for raw_item in args.noise_terms or []:
        for part in str(raw_item).split(","):
            ts = part.strip()
            if ts and ts.lower() not in {x.lower() for x in custom_noise}:
                custom_noise.append(ts)
    if args.noise_file:
        nf = Path(args.noise_file)
        if not nf.exists():
            print(f"错误: 指定的自定义噪声词文件不存在: {nf}", file=sys.stderr)
            return 2
        for raw_line in nf.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower() not in {x.lower() for x in custom_noise}:
                custom_noise.append(line)

    plan["params"] = {
        "output_dir": str(out_dir.resolve()),
        "per_db_limit": per_db_limit,
        "min_final_relevance": min_final_relevance,
        "max_papers": max_papers,
        "wos_export": str(Path(args.wos_export).resolve()) if args.wos_export else "",
        "seed_dois": seed_dois,
        "custom_noise_terms": custom_noise,
        "preprint_fallback_mode": preprint_mode,
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
    }

    plan_path = work_dir / "query_plan.json"
    plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    # Print Gate 1 human confirmation summary
    wos_mode = (
        f"Local Export ({args.wos_export})"
        if args.wos_export
        else (f"Starter API ({mask_secret(creds['WOS_API_KEY'])})" if creds["WOS_API_KEY"] else "未配置（将告警并跳过，可补充 WOS_API_KEY 或 --wos-export）")
    )
    print("=" * 78)
    print("【Gate 1 检索计划确认 — Paper Screen V2.0】")
    print("=" * 78)
    print(f"原始检索词   : {plan['raw_query']}")
    print(f"目标输出目录 : {plan['params']['output_dir']}")
    print(f"初检年份窗口 : {year_from}–{year_to}（向后引文滚雪球不限年份）")
    cutoff_desc = (
        f"按相关性阈值自动截断（保留全部 ≥ {min_final_relevance:.1f} 分文献，安全上限 {max_papers} 篇）"
        if min_final_relevance > 0
        else f"按固定数量保留 Top {max_papers} 篇"
    )
    print(f"检索与保留   : 每库初检上限 {per_db_limit} 篇 → 滚雪球后{cutoff_desc}")
    print(f"手动种子 DOI : {', '.join(seed_dois) if seed_dois else '(自动遴选 5–8 颗纯植物学平衡种子)'}")
    noise_preview = (
        f"{len(custom_noise)} 个 ({', '.join(custom_noise[:8])}{'...' if len(custom_noise) > 8 else ''})"
        if custom_noise
        else "(未设置，可用 --noise-terms 或 --noise-file 自定义)"
    )
    print(f"自定义噪声词 : {noise_preview}")
    dl_enabled = bool(dl_cfg.get("enabled", False))
    print(
        f"全文交付模式 : {'自动下载 OA PDF (review/research 分目录)' if dl_enabled else '不自动下载 PDF → 导出全部文献至 references.ris 供 EndNote 校园网一键拉取'}"
    )
    print("\n四库启用状态:")
    print(f"  1. Web of Science : {wos_mode}")
    print(f"  2. PubMed         : 启用 (NCBI Key: {mask_secret(creds['NCBI_API_KEY'])})")
    print(f"  3. bioRxiv        : 启用 (Europe PMC 布尔 + 官方近 {ret_cfg.get('biorxiv_recent_days', 180)} 天 plant_biology)")
    print(f"  4. OpenAlex       : 启用 (API Key: {mask_secret(creds['OPENALEX_API_KEY'])})")
    print(f"  *  Unpaywall OA   : {'启用 (' + creds['USER_EMAIL'] + ')' if creds['USER_EMAIL'] else '未配置 USER_EMAIL（建议补充真实邮箱以提高 OA 下载率）'}")
    print("\n四库编译检索式:")
    for db_k, q_val in plan["compiled"].items():
        if isinstance(q_val, list):
            print(f"  - {db_k}: ({len(q_val)} 个自动分块子查询)")
        else:
            print(f"  - {db_k}: {q_val}")
    print(f"\n已保存计划文件: {plan_path}")
    print("确认无误后执行: pipeline.py run --output-dir \"" + str(out_dir.resolve()) + "\" --confirm")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    if not args.confirm and not args.resume:
        print("错误: 请先运行 `plan` 并在 Gate 1 确认后传入 `--confirm` 执行。", file=sys.stderr)
        return 2

    cfg = load_config(Path(args.config) if args.config else None)
    creds = load_credentials(cfg)
    ret_cfg = cfg.get("retrieval") or {}
    sb_cfg = cfg.get("snowball") or {}
    ver_cfg = cfg.get("verification") or {}
    dl_cfg = cfg.get("download") or {}
    plant_cfg = cfg.get("plant_domain") or {}

    out_dir = Path(args.output_dir).resolve()
    work_dir = out_dir / "work"
    raw_dir = work_dir / "raw"
    cache_dir = work_dir / "cache"
    plan_path = work_dir / "query_plan.json"

    if not plan_path.exists():
        print(f"错误: 找不到 {plan_path}，请先运行 `plan`。", file=sys.stderr)
        return 2

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    params = plan["params"]
    per_db_limit = int(params.get("per_db_limit", 500))
    max_papers = int(params.get("max_papers", 500))
    min_final_relevance = float(params.get("min_final_relevance", ret_cfg.get("min_final_relevance", 60.0)))
    preprint_mode = str(params.get("preprint_fallback_mode", "B")).upper()
    wos_export = params.get("wos_export", "")
    manual_seed_dois = params.get("seed_dois") or []

    ast_node = node_from_dict(plan["ast"])
    pos_terms = plan.get("positive_terms") or []
    neg_terms = plan.get("negative_terms") or []
    plant_vocab = plant_cfg.get("positive_terms") or []
    cfg_noise = (
        plant_cfg.get("custom_noise_terms")
        or plant_cfg.get("negative_clinical_terms")
        or []
    )
    plan_noise = params.get("custom_noise_terms") or []
    clinical_vocab: List[str] = []
    for t in list(cfg_noise) + list(plan_noise):
        ts = str(t).strip()
        if ts and ts.lower() not in {x.lower() for x in clinical_vocab}:
            clinical_vocab.append(ts)
    preferred_journals = plant_cfg.get("preferred_journals") or None

    funnel_path = work_dir / "funnel_stats.json"
    if args.resume and funnel_path.exists():
        funnel = json.loads(funnel_path.read_text(encoding="utf-8"))
        funnel.setdefault("warnings", [])
    else:
        funnel = {"warnings": []}

    with CachedAPIClient(
        cache_dir=cache_dir,
        rate_limits=cfg.get("rate_limits_rps") or {},
        user_agent=dl_cfg.get("user_agent", "paper-screen/2.0"),
        timeout=float(dl_cfg.get("timeout_seconds", 35.0)),
    ) as client:
        # Stage 2: 4-DB Retrieval (checkpointable)
        r0_path = work_dir / "candidates_round0.json"
        if args.resume and r0_path.exists():
            print("[Stage 2] 从缓存恢复 Round 0 候选集...", flush=True)
            round0 = _load_records(r0_path)
            funnel["round0_deduped"] = len(round0)
        else:
            print("[Stage 2] 开始四库结构化检索...", flush=True)
            # 1. Web of Science
            if wos_export:
                wos_recs, wos_meta = load_wos_export_file(Path(wos_export), limit=per_db_limit)
            else:
                wos_recs, wos_meta = search_wos_starter(
                    client,
                    wos_query=plan["compiled"]["wos"],
                    api_key=creds["WOS_API_KEY"],
                    limit=per_db_limit,
                    page_size=int(ret_cfg.get("wos_page_size", 50)),
                    raw_dir=raw_dir / "wos",
                )
            funnel["wos_fetched"] = wos_meta.get("fetched", 0)
            funnel["wos_status"] = wos_meta.get("status", "ok")
            funnel["warnings"].extend(wos_meta.get("warnings") or [])
            print(f"  - Web of Science : {len(wos_recs)} 篇 ({funnel['wos_status']})", flush=True)

            # 2. PubMed
            pm_recs, pm_meta = search_pubmed(
                client,
                pubmed_query=plan["compiled"]["pubmed"],
                limit=per_db_limit,
                batch_size=int(ret_cfg.get("pubmed_batch_size", 200)),
                api_key=creds["NCBI_API_KEY"],
                email=creds["USER_EMAIL"],
                raw_dir=raw_dir / "pubmed",
            )
            funnel["pubmed_fetched"] = pm_meta.get("fetched", 0)
            funnel["pubmed_status"] = pm_meta.get("status", "ok")
            funnel["warnings"].extend(pm_meta.get("warnings") or [])
            print(f"  - PubMed         : {len(pm_recs)} 篇 ({funnel['pubmed_status']})", flush=True)

            # 3. bioRxiv
            bx_recs, bx_meta = search_biorxiv(
                client,
                europepmc_query=plan["compiled"]["biorxiv_europepmc"],
                ast_node=ast_node,
                limit=per_db_limit,
                recent_days=int(ret_cfg.get("biorxiv_recent_days", 180)),
                max_recent_pages=int(ret_cfg.get("biorxiv_max_pages", 15)),
                raw_dir=raw_dir / "biorxiv",
            )
            funnel["biorxiv_fetched"] = bx_meta.get("fetched", 0)
            funnel["warnings"].extend(bx_meta.get("warnings") or [])
            print(
                f"  - bioRxiv        : {len(bx_recs)} 篇 (EuropePMC={bx_meta.get('fetched_europepmc', 0)}, OfficialRecent={bx_meta.get('fetched_official_recent', 0)})",
                flush=True,
            )

            # 4. OpenAlex (automatically chunked when OR clause spans many medicinal plant species)
            oa_recs, oa_meta = search_openalex(
                client,
                openalex_query=plan["compiled"]["openalex"],
                positive_terms=pos_terms,
                ast_node=ast_node,
                year_from=int(plan["year_from"]),
                year_to=int(plan["year_to"]),
                limit=per_db_limit,
                page_size=int(ret_cfg.get("openalex_page_size", 200)),
                api_key=creds["OPENALEX_API_KEY"],
                email=creds["USER_EMAIL"],
                raw_dir=raw_dir / "openalex",
                openalex_chunks=plan["compiled"].get("openalex_chunks"),
            )
            funnel["openalex_fetched"] = oa_meta.get("fetched", 0)
            funnel["warnings"].extend(oa_meta.get("warnings") or [])
            print(f"  - OpenAlex       : {len(oa_recs)} 篇", flush=True)

            round0 = deduplicate_records(wos_recs + pm_recs + bx_recs + oa_recs)
            for rec in round0:
                rec.relevance_score = score_plant_relevance(
                    rec,
                    ast_node=ast_node,
                    positive_terms=pos_terms,
                    negative_terms=neg_terms,
                    plant_positive_vocab=plant_vocab,
                    clinical_negative_vocab=clinical_vocab,
                    preferred_journals=preferred_journals,
                )
            round0.sort(key=lambda r: (r.relevance_score, r.cited_by_count), reverse=True)
            _save_records(r0_path, round0)
            funnel["round0_deduped"] = len(round0)
            print(f"  => Round 0 去重合并完成: {len(round0)} 篇", flush=True)

        # Stage 3 & 4: Seed Selection + Citation Snowballing
        sb_path = work_dir / "candidates_snowballed.json"
        if args.resume and sb_path.exists():
            print("[Stage 3-4] 从缓存恢复滚雪球候选集并按最新规则重新打分...", flush=True)
            post_sb = _load_records(sb_path)
            for rec in post_sb:
                rec.relevance_score = score_plant_relevance(
                    rec,
                    ast_node=ast_node,
                    positive_terms=pos_terms,
                    negative_terms=neg_terms,
                    plant_positive_vocab=plant_vocab,
                    clinical_negative_vocab=clinical_vocab,
                    preferred_journals=preferred_journals,
                )
            post_sb.sort(key=lambda r: (r.relevance_score, r.cited_by_count), reverse=True)
            funnel["post_snowball_total"] = len(post_sb)
        else:
            print("[Stage 3] 遴选平衡种子文献...", flush=True)
            seeds = select_balanced_seeds(
                round0,
                min_seeds=int(sb_cfg.get("min_seeds", 5)),
                max_seeds=int(sb_cfg.get("max_seeds", 8)),
                manual_seed_dois=manual_seed_dois,
                client=client,
                openalex_api_key=creds["OPENALEX_API_KEY"],
                email=creds["USER_EMAIL"],
                positive_terms=pos_terms,
                clinical_negative_vocab=clinical_vocab,
                min_seed_relevance=float(sb_cfg.get("min_seed_relevance", 65.0)),
            )
            # Ensure manual seeds are also included in round0 candidate pool so they aren't dropped
            manual_extra = [s for s in seeds if s.discovery_round == "Manual-Seed"]
            if manual_extra:
                round0 = deduplicate_records(round0 + manual_extra)
            _save_records(work_dir / "seeds.json", seeds)
            print(f"  - 选中 {len(seeds)} 颗种子文献 (手动指定 {len(manual_seed_dois)} 颗)", flush=True)

            print("[Stage 4] 执行双向引文网络滚雪球与预印本转正合并...", flush=True)
            post_sb, sb_stats = run_snowballing(
                client=client,
                round0_records=round0,
                seeds=seeds,
                ast_node=ast_node,
                positive_terms=pos_terms,
                negative_terms=neg_terms,
                plant_positive_vocab=plant_vocab,
                clinical_negative_vocab=clinical_vocab,
                api_key=creds["OPENALEX_API_KEY"],
                ncbi_api_key=creds["NCBI_API_KEY"],
                email=creds["USER_EMAIL"],
                backward_max_refs=int(sb_cfg.get("backward_max_refs", 600)),
                forward_per_seed_limit=int(sb_cfg.get("forward_per_seed_limit", 60)),
                min_relevance_score=float(sb_cfg.get("min_relevance_score", 30.0)),
                min_cocited_relevance_score=float(sb_cfg.get("min_cocited_relevance_score", 20.0)),
                preferred_journals=preferred_journals,
            )
            funnel.update(sb_stats)
            funnel["post_snowball_total"] = len(post_sb)
            _save_records(sb_path, post_sb)
            print(
                f"  => 滚雪球完成: Backward={sb_stats['backward_fetched']}, Forward={sb_stats['forward_fetched']}, 新增保留={sb_stats['snowball_kept']}, 合并总池={len(post_sb)} 篇",
                flush=True,
            )

        # Stage 5: Mandatory 3-way Metadata Verification Gate
        cutoff_label = (
            f"相关性 ≥ {min_final_relevance:.1f} 分，上限 {max_papers} 篇"
            if min_final_relevance > 0
            else f"Top {max_papers} 篇"
        )
        print(f"[Stage 5] 执行强制三方元数据交叉校验与撤稿门控 ({cutoff_label})...", flush=True)
        verified, rejected = verify_candidates(
            client=client,
            candidates=post_sb,
            max_papers=max_papers,
            min_relevance_score=min_final_relevance,
            title_threshold=float(ver_cfg.get("title_similarity_threshold", 88.0)),
            year_tolerance=int(ver_cfg.get("year_tolerance", 1)),
            require_author_match=bool(ver_cfg.get("require_author_match", True)),
            openalex_api_key=creds["OPENALEX_API_KEY"],
            ncbi_api_key=creds["NCBI_API_KEY"],
            email=creds["USER_EMAIL"],
        )
        print(f"  => Gate 2 完成: 校验通过 {len(verified)} 篇 | 剔除 {len(rejected)} 篇", flush=True)

        # Stage 6: PDF Download (disabled by default — user pulls full text in EndNote via references.ris)
        do_download = bool(args.download_pdfs or dl_cfg.get("enabled", False)) and not args.skip_download
        if do_download:
            print("[Stage 6] 启动五级合法全文 PDF 下载瀑布流与物理验真...", flush=True)
            dl_counts = download_verified_papers(
                api_client=client,
                records=verified,
                output_dir=out_dir,
                email=creds["USER_EMAIL"],
                preprint_fallback_mode=preprint_mode,
                concurrency=int(dl_cfg.get("concurrency", 3)),
                timeout_seconds=float(dl_cfg.get("timeout_seconds", 35.0)),
                min_pdf_bytes=int(dl_cfg.get("min_pdf_bytes", 15360)),
                max_path_length=int(dl_cfg.get("max_path_length", 180)),
                user_agent=str(dl_cfg.get("user_agent", "paper-screen/2.0")),
                pdf_rps=float((cfg.get("rate_limits_rps") or {}).get("pdf_download", 2.0)),
            )
            print(
                f"  => 下载完成: 已下载={dl_counts['downloaded']} (review={dl_counts['downloaded_review']}, research={dl_counts['downloaded_research']}) | 预印本备阅={dl_counts['preprint_fallback']} | 【未下载】={dl_counts['undownloaded']}",
                flush=True,
            )
        else:
            print("[Stage 6] 默认跳过自动下载 PDF（全部校验通过文献将写入 references.ris 供 EndNote 校园网拉取）。", flush=True)
            for r in verified:
                r.download_status = "UNDOWNLOADED"
                r.local_pdf_path = ""
                r.download_source = ""
                r.download_note = "待导入 EndNote (references.ris) 使用校园网 Find Full Text 拉取"

        _save_records(work_dir / "verified_metadata.json", verified)
        (work_dir / "funnel_stats.json").write_text(
            json.dumps(funnel, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Stage 7: Export & Gate 3 Consistency Check
        print("[Stage 7] 生成精简 paper_list.txt、.md、.csv、.bib 与运行报告...", flush=True)
        summary = export_deliverables(
            records=verified,
            rejected=rejected,
            query_plan=plan,
            funnel_stats=funnel,
            output_dir=out_dir,
        )

    print("\n" + "=" * 78)
    print("Paper Screen V2.0 执行完成")
    print("=" * 78)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["qa_passed"] else 1


def cmd_reexport(args: argparse.Namespace) -> int:
    """Regenerate paper_list.txt/.md/.csv/.bib from saved work/verified_metadata.json without re-downloading."""
    out_dir = Path(args.output_dir).resolve()
    work_dir = out_dir / "work"
    plan_path = work_dir / "query_plan.json"
    ver_path = work_dir / "verified_metadata.json"
    if not plan_path.exists() or not ver_path.exists():
        print("错误: 缺少 query_plan.json 或 verified_metadata.json，无法 reexport。", file=sys.stderr)
        return 2
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    recs = _load_records(ver_path)
    funnel_path = work_dir / "funnel_stats.json"
    funnel = json.loads(funnel_path.read_text(encoding="utf-8")) if funnel_path.exists() else {}
    summary = export_deliverables(recs, [], plan, funnel, out_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["qa_passed"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="paper-screen", description="Plant Biology Literature Retrieval, Verification & Download CLI")
    p.add_argument("--config", default="", help="Optional path to config.yaml")
    sub = p.add_subparsers(dest="command", required=True)

    p_pre = sub.add_parser("preflight", help="Check Python environment and credentials")
    p_pre.add_argument("--json", action="store_true", help="Output JSON")
    p_pre.set_defaults(func=cmd_preflight)

    p_plan = sub.add_parser("plan", help="Stage 1: Parse Boolean query & display Gate 1 confirmation")
    p_plan.add_argument("--query", required=True, help="Search keywords or Boolean expression (AND/OR/NOT)")
    p_plan.add_argument("--output-dir", default="", help="Target folder for PDFs and paper_list.txt")
    p_plan.add_argument("--per-db-limit", type=int, default=0, help="Per-DB Round 0 cap (default 500)")
    p_plan.add_argument("--min-score", type=float, default=None, help="Minimum plant relevance score for final cutoff (default 60.0; set 0 to disable)")
    p_plan.add_argument("--max-papers", type=int, default=0, help="Safety upper cap for final verified list (default 500)")
    p_plan.add_argument("--years", type=int, default=0, help="Default recent year window (default 20)")
    p_plan.add_argument("--year-from", type=int, default=0, help="Explicit start year")
    p_plan.add_argument("--year-to", type=int, default=0, help="Explicit end year")
    p_plan.add_argument("--wos-export", default="", help="Optional local WoS export file (.txt/.tsv/.ris/.bib)")
    p_plan.add_argument(
        "--seed-dois",
        action="append",
        default=[],
        help="Optional manual seed DOI(s), comma-separated or repeated (e.g. --seed-dois 10.1073/pnas.0134257100,10.1105/tpc.19.00193)",
    )
    p_plan.add_argument(
        "--noise-terms",
        action="append",
        default=[],
        help="Optional custom noise terms to penalize, comma-separated or repeated (e.g. --noise-terms 'cancer,chemotherapy,biofilm')",
    )
    p_plan.add_argument(
        "--noise-file",
        default="",
        help="Optional UTF-8 text file of custom noise terms (one term per line, # comments allowed)",
    )
    p_plan.add_argument("--preprint-fallback-mode", choices=["A", "B"], default="", help="Preprint fallback mode (default B)")
    p_plan.add_argument("--no-expand", action="store_true", help="Disable automatic plant synonym expansion")
    p_plan.set_defaults(func=cmd_plan)

    p_run = sub.add_parser("run", help="Execute Stages 2-7 after Gate 1 confirmation")
    p_run.add_argument("--output-dir", required=True, help="Output directory initialized by `plan`")
    p_run.add_argument("--confirm", action="store_true", help="Confirm Gate 1 and start execution")
    p_run.add_argument("--resume", action="store_true", help="Resume from cached checkpoints")
    p_run.add_argument("--download-pdfs", action="store_true", help="Opt-in: auto-download legal OA PDFs locally (disabled by default)")
    p_run.add_argument("--skip-download", action="store_true", help="Skip PDF downloading (default behavior)")
    p_run.set_defaults(func=cmd_run)

    p_re = sub.add_parser("reexport", help="Regenerate paper_list.txt/.md/.csv/.bib from verified_metadata.json")
    p_re.add_argument("--output-dir", required=True, help="Output directory")
    p_re.set_defaults(func=cmd_reexport)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
