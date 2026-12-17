#!/usr/bin/env python3
"""
de-identification-tools 統一進入點（Hydra + Rich 雙輸出）

使用範例（請在 conda toby 環境下執行）：
  python main.py task=audit dataset=motc_case2
  python main.py task=audit task.max_files=10
  python main.py task=pdf_deidentify engine=native task.mode=clean-text task.max_files=5
  python main.py task=pdf_deidentify engine=presidio task.mode=redact task.max_pages=10
  python main.py task=text_deidentify task.demo=true
  python main.py task=corpus_pipeline task.no_pdf=true task.only="[08_中央氣象署]"
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

import hydra
from hydra.core.hydra_config import HydraConfig
from omegaconf import DictConfig, OmegaConf
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from logger import DualConsole, setup_dual_logger
from pdf_audit import audit_one_pdf
from pdf_deidentify import extract_clean_text, redact_pdf_inplace
from pdf_ocr_merge import repair_and_merge_folder
from pii_native import SyntheticPIIAnonymizer
from pii_presidio import PresidioTaiwanAnonymizer


def _build_anonymizer(cfg: DictConfig):
    engine_name = cfg.engine.name
    salt = str(cfg.engine.salt)
    if engine_name == "native":
        return SyntheticPIIAnonymizer(salt=salt)
    if engine_name == "presidio":
        use_spacy = bool(cfg.engine.get("use_spacy_ner", False))
        return PresidioTaiwanAnonymizer(salt=salt, use_spacy_ner=use_spacy)
    raise ValueError(f"不支援的去識別化引擎: {engine_name}（支援 native / presidio）")


# =====================================================================
# Task 1: PDF 品質與 Token 稽核
# =====================================================================
def run_audit(cfg: DictConfig, logger, console: DualConsole) -> None:
    input_dir = Path(cfg.task.input_dir)
    if not input_dir.exists():
        raise FileNotFoundError(f"找不到待稽核資料夾: {input_dir}")

    pdf_files = sorted(str(p) for p in input_dir.rglob("*.pdf"))
    max_files = int(cfg.task.get("max_files", 0) or 0)
    if max_files > 0:
        pdf_files = pdf_files[:max_files]

    workers = int(cfg.task.get("workers", min(8, os.cpu_count() or 4)))
    logger.info(
        f"開始 PDF 品質與 Token 稽核：來源=[path]{input_dir}[/path]，共 [bold]{len(pdf_files)}[/bold] 份 PDF（{workers} 核心）"
    )
    if not pdf_files:
        logger.warning("資料夾中未找到任何 .pdf 檔案。")
        return

    t0 = time.time()
    results: list[dict[str, Any]] = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TextColumn("({task.completed}/{task.total})"),
        TimeElapsedColumn(),
        console=console.term,
    ) as progress:
        ptask = progress.add_task("[cyan]掃描 PDF...", total=len(pdf_files))
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(audit_one_pdf, f) for f in pdf_files]
            for i, fut in enumerate(as_completed(futs), 1):
                results.append(fut.result())
                progress.advance(ptask)
                if i % 50 == 0 or i == len(pdf_files):
                    cl = sum(
                        x["tokens_cl100k"]
                        for x in results
                        if x["grade"] in ("A_high_quality", "B_mixed_charts")
                    )
                    logger.info(
                        f"稽核進度 {i}/{len(pdf_files)}（可用繁中 cl100k Tokens: [bold green]{cl:,}[/bold green]）"
                    )

    by_grade: dict[str, list[dict[str, Any]]] = {}
    for item in results:
        by_grade.setdefault(item["grade"], []).append(item)

    table = Table(title="PDF 品質與 Token 稽核摘要", header_style="bold cyan")
    table.add_column("品質分級", style="bold")
    table.add_column("PDF 數", justify="right")
    table.add_column("總字元數", justify="right")
    table.add_column("cl100k Tokens", justify="right", style="green")
    table.add_column("o200k Tokens", justify="right", style="magenta")

    for grade, grp in sorted(by_grade.items()):
        table.add_row(
            grade,
            f"{len(grp):,}",
            f"{sum(x['non_ws_chars'] for x in grp):,}",
            f"{sum(x['tokens_cl100k'] for x in grp):,}",
            f"{sum(x['tokens_o200k'] for x in grp):,}",
        )
    console.print(table)

    output_json = cfg.task.get("output_json")
    if output_json:
        out_p = Path(output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "audited_at": datetime.now().isoformat(),
            "input_dir": str(input_dir),
            "total_files": len(results),
            "elapsed_sec": round(time.time() - t0, 2),
            "items": results,
        }
        out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info(f"[success]稽核明細已寫入：[/success][path]{out_p}[/path]（耗時 {payload['elapsed_sec']}s）")


# =====================================================================
# Task 2: 原始 PDF 去識別化（單檔或批次資料夾）
# =====================================================================
def run_pdf_deidentify(cfg: DictConfig, logger, console: DualConsole) -> None:
    input_path = Path(cfg.task.input_path)
    output_dir = Path(cfg.task.output_dir)
    mode = str(cfg.task.mode)
    engine_name = str(cfg.engine.name)
    salt = str(cfg.engine.salt)
    use_spacy = bool(cfg.engine.get("use_spacy_ner", False))
    max_pages = int(cfg.task.get("max_pages", 0) or 0)
    max_files = int(cfg.task.get("max_files", 0) or 0)
    blackout = bool(cfg.task.get("blackout", False))

    if not input_path.exists():
        raise FileNotFoundError(f"找不到輸入路徑: {input_path}")

    if input_path.is_file():
        pdf_files = [input_path]
        base_root = input_path.parent
    else:
        pdf_files = sorted(input_path.rglob("*.pdf"))
        base_root = input_path

    if max_files > 0:
        pdf_files = pdf_files[:max_files]

    logger.info(
        f"開始 PDF 去識別化：引擎=[accent]{engine_name}[/accent] | 模式=[accent]{mode}[/accent] | 檔案數=[bold]{len(pdf_files)}[/bold]"
    )
    if not pdf_files:
        logger.warning("未找到任何待處理的 PDF 檔案。")
        return

    output_dir.mkdir(parents=True, exist_ok=True)
    summaries: list[dict[str, Any]] = []
    t0 = time.time()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("({task.completed}/{task.total})"),
        TimeElapsedColumn(),
        console=console.term,
    ) as progress:
        ptask = progress.add_task("[cyan]處理 PDF...", total=len(pdf_files))
        for pdf_f in pdf_files:
            rel = pdf_f.relative_to(base_root)
            suffix = ".pdf" if mode == "redact" else ".md"
            out_file = (output_dir / rel).with_suffix(suffix)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            try:
                if mode == "redact":
                    res = redact_pdf_inplace(
                        str(pdf_f),
                        str(out_file),
                        engine_name=engine_name,
                        max_pages=max_pages,
                        fill_text=not blackout,
                        salt=salt,
                        use_spacy_ner=use_spacy,
                    )
                else:
                    res = extract_clean_text(
                        str(pdf_f),
                        str(out_file),
                        engine_name=engine_name,
                        max_pages=max_pages,
                        salt=salt,
                        use_spacy_ner=use_spacy,
                    )
                res["status"] = "ok"
                res["source"] = str(pdf_f)
                summaries.append(res)
                logger.info(f"[success]完成[/success] {pdf_f.name} -> {out_file.name}（{res['elapsed_sec']}s）")
            except Exception as exc:
                logger.exception(f"[error]處理失敗[/error] {pdf_f}: {exc}")
                summaries.append({"status": "error", "source": str(pdf_f), "error": str(exc)})
            progress.advance(ptask)

    ok_cnt = sum(1 for s in summaries if s.get("status") == "ok")
    err_cnt = len(summaries) - ok_cnt
    table = Table(title="PDF 去識別化執行摘要", header_style="bold cyan")
    table.add_column("項目", style="bold")
    table.add_column("數值", justify="right")
    table.add_row("引擎 / 模式", f"{engine_name} / {mode}")
    table.add_row("成功 / 失敗", f"[green]{ok_cnt}[/green] / [red]{err_cnt}[/red]")
    table.add_row("輸出目錄", str(output_dir))
    table.add_row("總耗時", f"{round(time.time() - t0, 2)}s")
    console.print(table)


# =====================================================================
# Task 3: 純文字 / Markdown 去識別化（支援 demo / 單檔 / 資料夾）
# =====================================================================
DEMO_TEXT = (
    "交通部公路局新聞稿：本案承辦人王小明先生（聯絡電話：02-2307-0123，手機 0912-345-678，"
    "信箱 ming.wang@thb.gov.tw）表示，車號 ABC-1234 之駕駛人陳大華（身分證字號 A123456789）"
    "已由科長林美玲協助辦理後續事宜，再次聯繫王小明先生確認無誤。"
)


def run_text_deidentify(cfg: DictConfig, logger, console: DualConsole) -> None:
    anon = _build_anonymizer(cfg)
    engine_name = str(cfg.engine.name)

    if bool(cfg.task.get("demo", False)):
        logger.info(f"執行內建繁中個資範例測試（引擎：[accent]{engine_name}[/accent]）")
        cleaned = anon.anonymize(DEMO_TEXT)
        table = Table(title=f"去識別化範例對照（{engine_name}）", header_style="bold cyan", show_lines=True)
        table.add_column("階段", style="bold", width=10)
        table.add_column("內容")
        table.add_row("原文", DEMO_TEXT)
        table.add_row("去識別化", f"[green]{cleaned}[/green]")
        table.add_row("統計計次", json.dumps(dict(anon.counts), ensure_ascii=False))
        console.print(table)
        return

    raw_input = cfg.task.get("input_path")
    if not raw_input:
        raise ValueError("請指定 task.input_path（檔案或資料夾），或設定 task.demo=true 執行範例測試。")

    in_path = Path(raw_input)
    out_path = Path(cfg.task.output_path)
    if not in_path.exists():
        raise FileNotFoundError(f"找不到輸入路徑: {in_path}")

    if in_path.is_file():
        files = [in_path]
        base_root = in_path.parent
        single_file_out = out_path if out_path.suffix else out_path / in_path.name
    else:
        pattern = str(cfg.task.get("glob_pattern", "*.md"))
        files = sorted(in_path.rglob(pattern))
        base_root = in_path
        single_file_out = None

    logger.info(
        f"開始文字去識別化：引擎=[accent]{engine_name}[/accent] | 檔案數=[bold]{len(files)}[/bold]"
    )
    t0 = time.time()
    for fpath in files:
        text = fpath.read_text(encoding="utf-8")
        cleaned = anon.anonymize(text)
        target = single_file_out if single_file_out else (out_path / fpath.relative_to(base_root))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(cleaned, encoding="utf-8")
        logger.info(f"[success]完成[/success] {fpath.name} -> [path]{target}[/path]")

    logger.info(
        f"[success]全部完成！[/success]共 {len(files)} 檔，耗時 {round(time.time() - t0, 2)}s | 統計：{dict(anon.counts)}"
    )


# =====================================================================
# Task 4: 四大來源語料合併清洗、去識別化與 PDF 渲染管線
# =====================================================================
def run_corpus_pipeline(cfg: DictConfig, logger, console: DualConsole) -> None:
    import corpus_pipeline as cp

    raw_root = str(cfg.task.raw_root)
    cleaned_md_dir = str(cfg.task.cleaned_md_dir)
    output_pdf_dir = str(cfg.task.output_pdf_dir)
    reports_dir = str(cfg.task.reports_dir)
    only_list = list(cfg.task.get("only", []) or [])
    no_pdf = bool(cfg.task.get("no_pdf", True))
    max_chars_per_pdf = int(cfg.task.get("max_chars_per_pdf", 400000))

    # 動態將路徑導向 Hydra 規劃的四層結構（不修改 01_raw）
    cp.PROJECT_ROOT = raw_root
    cp.CLEANED_MD_DIR = cleaned_md_dir
    cp.OUT_PDF_DIR = output_pdf_dir
    cp.REPORTS_DIR = reports_dir
    if cfg.dataset.get("corpus_raw_dirs"):
        cp.RAW_DIRS = list(cfg.dataset.corpus_raw_dirs)

    t0 = time.time()
    logger.info(
        f"啟動四大語料管線：來源=[path]{raw_root}[/path] | 引擎=[accent]{cfg.engine.name}[/accent] | no_pdf={no_pdf}"
    )
    sources = cp.load_latest_raw_sources()
    logger.info(f"載入最新原始語料來源：共 [bold]{len(sources)}[/bold] 組")

    anon = _build_anonymizer(cfg)
    grouped: dict[str, dict[str, Any]] = {}
    for sid, d in sorted(sources.items()):
        gid, agency, cat_label, style = cp.GROUP_MAP[sid]
        if only_list and not any(k in gid for k in only_list):
            continue
        if gid not in grouped:
            grouped[gid] = {
                "agency": agency,
                "cat_label": cat_label,
                "style": style,
                "recs": [],
                "seen": set(),
                "dups_removed": 0,
            }
        recs = cp.normalize_records(sid, d, style, anon)
        for r in recs:
            fp = hashlib.md5(f"{r['title']}|{r['body'][:200]}".encode("utf-8")).hexdigest()
            if fp in grouped[gid]["seen"]:
                grouped[gid]["dups_removed"] += 1
                continue
            grouped[gid]["seen"].add(fp)
            grouped[gid]["recs"].append(r)

    summary_rows = []
    total_recs = 0
    total_chars = 0
    total_pdfs = 0

    pw = None
    pw_browser = None
    if not no_pdf:
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        pw_browser = pw.chromium.launch(headless=True)

    try:
        for gid in sorted(grouped.keys()):
            g = grouped[gid]
            recs = g["recs"]
            if not recs:
                continue
            md_path, ch = cp.write_group_markdown(gid, g["agency"], g["cat_label"], g["style"], recs)
            pdf_files = []
            if not no_pdf:
                pdf_files = cp.render_group_pdfs(
                    gid, g["agency"], g["cat_label"], g["style"], recs, max_chars_per_pdf, pw_browser=pw_browser
                )
            total_recs += len(recs)
            total_chars += ch
            total_pdfs += len(pdf_files)
            summary_rows.append(
                {
                    "group_id": gid,
                    "agency": g["agency"],
                    "category": g["cat_label"],
                    "record_count": len(recs),
                    "dups_removed": g["dups_removed"],
                    "total_chars": ch,
                    "md_file": os.path.basename(md_path),
                    "pdf_files": [os.path.basename(p) for p in pdf_files],
                }
            )
            pdf_info = f" -> {len(pdf_files)} PDF" if pdf_files else ""
            logger.info(
                f"[{gid}] [success]完成[/success] {len(recs):,} 筆 / {ch:,} 字元（去重 {g['dups_removed']}）{pdf_info}"
            )
    finally:
        if pw_browser:
            pw_browser.close()
        if pw:
            pw.stop()

    os.makedirs(reports_dir, exist_ok=True)
    summary_path = Path(reports_dir) / "processing_summary.json"
    summary = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "engine": str(cfg.engine.name),
        "elapsed_seconds": round(time.time() - t0, 1),
        "group_count": len(summary_rows),
        "total_records": total_recs,
        "total_chars": total_chars,
        "total_pdfs": total_pdfs,
        "pii_synthetic_replacements": dict(anon.counts),
        "groups": summary_rows,
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    table = Table(title="四大語料清洗與去識別化總結", header_style="bold cyan")
    table.add_column("指標", style="bold")
    table.add_column("結果", justify="right", style="green")
    table.add_row("處理分組數", f"{len(summary_rows):,}")
    table.add_row("有效筆數", f"{total_recs:,}")
    table.add_row("總字元數", f"{total_chars:,}")
    table.add_row("輸出 PDF 數", f"{total_pdfs:,}")
    table.add_row("耗時", f"{summary['elapsed_seconds']}s")
    table.add_row("統計報告", str(summary_path))
    console.print(table)
    logger.info(f"隱私合成取代統計（僅計次、無原個資）：{dict(anon.counts)}")


# =====================================================================
# Task 5: 老舊 PDF 編碼修復（PP-OCRv5）與多檔合併為單一可搜尋雙層 PDF
# =====================================================================
def run_pdf_ocr_merge(cfg: DictConfig, logger, console: DualConsole) -> None:
    input_dir = Path(cfg.task.input_dir)
    output_pdf = Path(cfg.task.output_pdf)
    cache_dir = Path(cfg.task.cache_dir)
    workers = int(cfg.task.get("workers", 4))
    dpi = int(cfg.task.get("dpi", 300))
    bg_dpi = int(cfg.task.get("bg_dpi", 120))
    jpg_quality = int(cfg.task.get("jpg_quality", 65))
    font_file = str(cfg.task.get("font_file", "/mnt/c/Windows/Fonts/msjh.ttc"))
    title = str(cfg.task.get("title", output_pdf.stem))

    logger.info(
        f"啟動老舊 PDF 編碼修復與合併：來源=[path]{input_dir}[/path] | 輸出=[path]{output_pdf}[/path] | workers={workers}, dpi={dpi}, bg_dpi={bg_dpi}"
    )

    def _cb(done: int, total: int, meta: dict[str, Any]) -> None:
        if done % 20 == 0 or done == total:
            tag = "快取" if meta.get("from_cache") else f"{meta['elapsed_sec']}s"
            logger.info(
                f"進度 {done}/{total} | {meta['source']} (OCR={meta['ocr_pages']}p, 保留={meta['kept_pages']}p, {tag})"
            )

    summary = repair_and_merge_folder(
        input_dir=input_dir,
        output_pdf=output_pdf,
        cache_dir=cache_dir,
        title=title,
        dpi=dpi,
        bg_dpi=bg_dpi,
        jpg_quality=jpg_quality,
        workers=workers,
        font_file=font_file,
        progress_cb=_cb,
    )

    table = Table(title=f"PDF 修復與合併驗收摘要（{title}）", header_style="bold cyan")
    table.add_column("項目", style="bold")
    table.add_column("結果", justify="right", style="green")
    table.add_row("來源檔案 / 總頁數", f"{summary['source_files']:,} 檔 / {summary['total_pages']:,} 頁")
    table.add_row("OCR 修復頁 / 保留原頁", f"{summary['ocr_pages']:,} 頁 / {summary['kept_pages']:,} 頁")
    table.add_row("合併後大小", f"{summary['size_mb']} MB")
    table.add_row("PyMuPDF / pypdf 抽取字數", f"{summary['pymupdf_chars']:,} / {summary['pypdf_chars']:,}")
    table.add_row("異常亂碼字元數", f"{summary['weird_chars']}")
    table.add_row("cl100k / o200k Tokens", f"{summary['tokens_cl100k']:,} / {summary['tokens_o200k']:,}")
    table.add_row("總耗時", f"{summary['elapsed_sec']}s")
    console.print(table)


TASK_REGISTRY = {
    "audit": run_audit,
    "pdf_deidentify": run_pdf_deidentify,
    "text_deidentify": run_text_deidentify,
    "corpus_pipeline": run_corpus_pipeline,
    "pdf_ocr_merge": run_pdf_ocr_merge,
}


@hydra.main(version_base="1.3", config_path="configs", config_name="config")
def main(cfg: DictConfig) -> None:
    run_dir = Path(HydraConfig.get().runtime.output_dir)
    log_file = run_dir / "run.log"
    logger, console = setup_dual_logger(
        log_file=log_file,
        level=str(cfg.logging.get("level", "INFO")),
        rich_tracebacks=bool(cfg.logging.get("rich_tracebacks", True)),
    )

    task_name = str(cfg.task.name)
    console.banner(
        title=f"de-identification-tools | task={task_name}",
        subtitle=f"dataset={cfg.dataset.name} | engine={cfg.engine.name} | log={log_file}",
    )
    logger.debug("Resolved Hydra Config:\n" + OmegaConf.to_yaml(cfg))

    handler = TASK_REGISTRY.get(task_name)
    if handler is None:
        logger.error(f"未知的 task: {task_name}，可用清單：{list(TASK_REGISTRY.keys())}")
        raise SystemExit(1)

    try:
        handler(cfg, logger, console)
        logger.info(f"[success]任務完成！完整執行日誌已留存於：[/success][path]{log_file}[/path]")
    except Exception:
        logger.exception(f"[error]任務 {task_name} 執行發生未預期錯誤[/error]")
        raise


if __name__ == "__main__":
    main()
