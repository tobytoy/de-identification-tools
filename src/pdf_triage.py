#!/usr/bin/env python3
"""
PDF 編碼異常一鍵前置體檢與分流工具（對應 docs/PDF_REPAIR_SOP.md Stage 1）

自動掃描單份 PDF 或整個資料夾，依字數、CJK 中文密度、亂碼率、影像頁數與 Type0 /ToUnicode 狀態，
分類為：
  - Type A｜正常可複製文字（跳過修復，直接進去識別化／上傳）
  - Type B｜缺／殘缺 /ToUnicode（優先走 src/pdf_tounicode_repair.py 原生秒修）
  - Type C｜中文已轉向量外框／假正常（須轉送雙層 OCR）
  - Type D｜純掃描圖片（須轉送 120 DPI 雙層 OCR）

使用方式：
  python src/pdf_triage.py datas/01_raw/其他異常PDF_TAIC修復
  python src/pdf_triage.py datas/01_raw/交通年鑑_TAIC修復/099年度 --sample 10
  python src/pdf_triage.py some_report.pdf --output TMP/triage.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf
from rich.console import Console
from rich.table import Table

# 確保可直接以 `python src/pdf_triage.py` 執行
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.pdf_tounicode_repair import (  # noqa: E402
    WEIRD_RE,
    core_font_family,
    is_tounicode_broken,
    natural_sort_key,
)

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")

TYPE_LABELS = {
    "Type A": ("正常可複製", "green", "直接進去識別化 / 上傳"),
    "Type B": ("缺 /ToUnicode", "cyan", "原生修復 (pdf_tounicode_repair.py)"),
    "Type C": ("中文外框化/假正常", "yellow", "轉送雙層 OCR"),
    "Type D": ("純掃描圖片", "red", "轉送 120 DPI 雙層 OCR"),
}


def triage_pdf(pdf_path: Path) -> dict[str, Any]:
    """對單一 PDF 進行編碼與掃描類型體檢。"""
    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as e:
        return {
            "file": str(pdf_path),
            "name": pdf_path.name,
            "type": "ERROR",
            "reason": f"無法開啟 PDF: {e}",
        }

    pages = len(doc)
    total_chars = 0
    cjk_chars = 0
    weird_chars = 0
    image_only_pages = 0
    weird_cores: set[str] = set()
    broken_fonts: Counter[str] = Counter()
    checked_xrefs: set[int] = set()

    for pg in doc:
        text = pg.get_text("text") or ""
        non_ws = re.sub(r"\s+", "", text)
        total_chars += len(non_ws)
        cjk_chars += len(CJK_RE.findall(non_ws))
        w = len(WEIRD_RE.findall(non_ws))
        weird_chars += w
        if len(non_ws) < 5 and pg.get_images():
            image_only_pages += 1
        if w > 0:
            rd = pg.get_text("rawdict")
            for blk in rd.get("blocks", []):
                for ln in blk.get("lines", []):
                    for sp in ln.get("spans", []):
                        st = "".join(c.get("c", "") for c in sp.get("chars", []))
                        if WEIRD_RE.search(st):
                            weird_cores.add(core_font_family(sp.get("font", "")))

    for pg in doc:
        for f_info in pg.get_fonts(full=True):
            xref, basefont = f_info[0], f_info[3]
            if xref in checked_xrefs:
                continue
            checked_xrefs.add(xref)
            core = core_font_family(basefont)
            broken, _, _ = is_tounicode_broken(doc, xref, has_weird_chars=(core in weird_cores))
            if broken:
                broken_fonts[core] += 1

    doc.close()

    chars_per_page = total_chars / max(pages, 1)
    cjk_per_page = cjk_chars / max(pages, 1)
    cjk_ratio = cjk_chars / max(total_chars, 1)
    weird_ratio = weird_chars / max(total_chars, 1)

    # 4 類判定邏輯（對齊 docs/PDF_REPAIR_SOP.md Stage 1）
    has_named_broken = any(not f.startswith("CIDFont+") for f in broken_fonts)
    if total_chars < 20 or (chars_per_page < 10 and image_only_pages > 0 and not broken_fonts):
        ptype = "Type D"
        reason = f"無可擷取文字（{total_chars} 字、純圖頁 {image_only_pages}/{pages}）"
    elif broken_fonts and (weird_ratio >= 0.005 or (has_named_broken and cjk_ratio < 0.25)):
        ptype = "Type B"
        reason = f"內嵌 Type0 字型缺 /ToUnicode（亂碼 {weird_chars:,} 字 / {weird_ratio*100:.1f}%，字型: {', '.join(k for k, _ in broken_fonts.most_common(3))}）"
    elif (cjk_ratio < 0.15 or cjk_per_page < 20) and pages >= 3:
        ptype = "Type C"
        reason = f"有英數字但中文密度極低（CJK 占比 {cjk_ratio*100:.1f}%、{cjk_per_page:.1f} 字/頁，疑似中文外框化）"
    elif weird_ratio >= 0.005:
        ptype = "Type B"
        reason = f"亂碼率偏高（{weird_ratio*100:.2f}%，建議進一步檢查字型編碼）"
    else:
        ptype = "Type A"
        reason = f"文字正常可複製（{cjk_per_page:.0f} 中文字/頁、亂碼率 {weird_ratio*100:.2f}%）"

    return {
        "file": str(pdf_path),
        "name": pdf_path.name,
        "pages": pages,
        "chars": total_chars,
        "cjk_chars": cjk_chars,
        "cjk_ratio": round(cjk_ratio, 4),
        "weird_chars": weird_chars,
        "weird_ratio": round(weird_ratio, 4),
        "image_only_pages": image_only_pages,
        "broken_fonts": dict(broken_fonts.most_common(5)),
        "type": ptype,
        "reason": reason,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="PDF 編碼異常一鍵前置體檢與分流工具（SOP Stage 1）")
    parser.add_argument("target", type=Path, help="單一 PDF 檔案或包含 PDF 的資料夾路徑")
    parser.add_argument("--sample", type=int, default=0, help="若資料夾內檔案眾多，僅抽檢前 N 份（0 代表全部）")
    parser.add_argument("--output", "-o", type=Path, default=None, help="選填：輸出 JSON 體檢報告路徑")
    args = parser.parse_args()

    console = Console()
    target: Path = args.target
    if not target.exists():
        console.print(f"[red]錯誤：找不到路徑 {target}[/red]")
        sys.exit(1)

    if target.is_file():
        pdfs = [target]
    else:
        pdfs = sorted(target.rglob("*.pdf"), key=natural_sort_key)
        if args.sample > 0:
            pdfs = pdfs[: args.sample]

    if not pdfs:
        console.print(f"[yellow]未在 {target} 找到任何 PDF 檔案。[/yellow]")
        sys.exit(0)

    console.print(f"[bold]開始體檢 {len(pdfs)} 份 PDF：{target}[/bold]")
    results = [triage_pdf(pf) for pf in pdfs]

    table = Table(title=f"PDF 前置體檢分流報告（共 {len(results)} 份）", show_lines=False)
    table.add_column("檔案名稱", overflow="fold", max_width=44)
    table.add_column("頁數", justify="right")
    table.add_column("總字數", justify="right")
    table.add_column("中文占比", justify="right")
    table.add_column("亂碼數", justify="right")
    table.add_column("判定類型", justify="center")
    table.add_column("建議處置")

    counts = Counter()
    for r in results:
        ptype = r["type"]
        counts[ptype] += 1
        label, color, action = TYPE_LABELS.get(ptype, (ptype, "white", r.get("reason", "")))
        table.add_row(
            r["name"],
            str(r.get("pages", "-")),
            f"{r.get('chars', 0):,}",
            f"{r.get('cjk_ratio', 0)*100:.1f}%",
            f"{r.get('weird_chars', 0):,}",
            f"[{color}]{ptype} {label}[/{color}]",
            action,
        )

    console.print(table)
    summary_parts = [f"{k}: {v} 份" for k, v in sorted(counts.items())]
    console.print(f"[bold]分流統計：[/bold]" + " ｜ ".join(summary_parts))

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        console.print(f"[green]已儲存 JSON 報告至：{args.output}[/green]")


if __name__ == "__main__":
    main()
