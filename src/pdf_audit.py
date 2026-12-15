#!/usr/bin/env python3
"""
PyMuPDF + tiktoken 純文字品質與精確 Token 稽核工具（高速多核心版）
- 嚴格只計算「可抽取純文字」（自動抓出掃描影像、亂碼與非繁中 PDF 並排除）
- 同時以 cl100k_base（GPT-4 / GPT-3.5 標準）與 o200k_base（GPT-4o 新世代標準）實測 Token 數

使用範例：
  python src/pdf_audit.py --input-dir /path/to/pdfs --output-report output/audit_report.md
"""
import argparse
import json
import os
import re
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
import pymupdf
import tiktoken

# 關閉 MuPDF C 層直接輸出至 stderr 的繪圖語法雜訊（如 stitching function 漸層色塊上限）
# 避免打斷 Rich 進度條；若需除錯可透過 pymupdf.TOOLS.mupdf_warnings() 讀取
pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
GARBLE_RE = re.compile(r"[\ufffd\ue000-\uf8ff]|\(cid:\d+\)")
WS_RE = re.compile(r"\s+")

_ENC_CL100K = None
_ENC_O200K = None


def _get_encs():
    global _ENC_CL100K, _ENC_O200K
    if _ENC_CL100K is None:
        _ENC_CL100K = tiktoken.get_encoding("cl100k_base")
        _ENC_O200K = tiktoken.get_encoding("o200k_base")
    return _ENC_CL100K, _ENC_O200K


def audit_one_pdf(fpath_str: str) -> dict:
    fpath = Path(fpath_str)
    size_mb = round(fpath.stat().st_size / (1024 * 1024), 2)
    rec = {
        "folder": fpath.parent.name,
        "filename": fpath.name,
        "size_mb": size_mb,
        "pages": 0,
        "text_pages": 0,
        "non_ws_chars": 0,
        "cjk_chars": 0,
        "cjk_ratio": 0.0,
        "garble_ratio": 0.0,
        "chars_per_page": 0.0,
        "tokens_cl100k": 0,
        "tokens_o200k": 0,
        "grade": "error",
        "note": "",
    }
    try:
        doc = pymupdf.open(str(fpath))
        n_pages = len(doc)
        rec["pages"] = n_pages
        if n_pages == 0:
            doc.close()
            rec["grade"] = "empty"
            return rec

        texts = []
        text_pages = 0
        for pg in doc:
            t = pg.get_text("text") or ""
            if len(WS_RE.sub("", t)) >= 20:
                text_pages += 1
            if t.strip():
                texts.append(t)
        doc.close()

        full_text = "\n".join(texts)
        non_ws_all = WS_RE.sub("", full_text)
        n_chars = len(non_ws_all)
        n_cjk = len(CJK_RE.findall(non_ws_all))
        n_garble = len(GARBLE_RE.findall(full_text))

        rec["text_pages"] = text_pages
        rec["non_ws_chars"] = n_chars
        rec["cjk_chars"] = n_cjk
        rec["cjk_ratio"] = round(n_cjk / max(1, n_chars), 4)
        rec["garble_ratio"] = round(n_garble / max(1, n_chars), 4)
        rec["chars_per_page"] = round(n_chars / max(1, n_pages), 1)
        page_ratio = text_pages / max(1, n_pages)

        if n_chars < 500 or rec["chars_per_page"] < 30 or page_ratio < 0.20:
            rec["grade"] = "scanned_image"
            rec["note"] = "掃描影像或無文字層（不可直接訓練）"
        elif rec["garble_ratio"] >= 0.08:
            rec["grade"] = "garbled"
            rec["note"] = "字型編碼異常／大量亂碼（不可直接訓練）"
        elif rec["cjk_ratio"] < 0.25:
            rec["grade"] = "english_or_numeric"
            rec["note"] = "英文為主或純數據表格（非繁中長文）"
        elif page_ratio >= 0.65 and rec["chars_per_page"] >= 150 and rec["cjk_ratio"] >= 0.45:
            rec["grade"] = "A_high_quality"
            rec["note"] = "A 級：純文字高品質繁中長文"
        else:
            rec["grade"] = "B_mixed_charts"
            rec["note"] = "B 級：圖文／表格混合繁中報告（正文可抽）"

        if rec["grade"] in ("A_high_quality", "B_mixed_charts", "english_or_numeric"):
            enc_cl, enc_o2 = _get_encs()
            clean_for_tok = re.sub(r"[ \t\u3000]+", " ", full_text)
            clean_for_tok = re.sub(r"\n{3,}", "\n\n", clean_for_tok)
            rec["tokens_cl100k"] = len(enc_cl.encode(clean_for_tok, disallowed_special=()))
            rec["tokens_o200k"] = len(enc_o2.encode(clean_for_tok, disallowed_special=()))
        return rec
    except Exception as e:
        rec["grade"] = "error"
        rec["note"] = str(e)[:80]
        return rec


def main():
    p = argparse.ArgumentParser(description="PyMuPDF + tiktoken PDF 純文字品質與 Token 稽核工具")
    p.add_argument("--input-dir", required=True, help="待掃描 PDF 資料夾路徑（支援遞迴子資料夾）")
    p.add_argument("--output-json", help="輸出 JSON 稽核明細路徑")
    p.add_argument("--workers", type=int, default=min(10, os.cpu_count() or 4), help="並行核心數")
    args = p.parse_args()

    pdf_files = sorted(str(x) for x in Path(args.input_dir).rglob("*.pdf"))
    print(f"[pdf_audit] 掃描 {len(pdf_files)} 份 PDF（{args.workers} 核心）...", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        for i, fut in enumerate(as_completed([ex.submit(audit_one_pdf, f) for f in pdf_files]), 1):
            results.append(fut.result())
            if i % 50 == 0 or i == len(pdf_files):
                cl = sum(x["tokens_cl100k"] for x in results if x["grade"] in ("A_high_quality", "B_mixed_charts"))
                print(f"[pdf_audit] 進度 {i}/{len(pdf_files)}（可用繁中 cl100k Tokens: {cl:,}）", flush=True)

    by_grade = {}
    for x in results:
        by_grade.setdefault(x["grade"], []).append(x)
    print("\n=== AUDIT SUMMARY ===")
    for g, grp in sorted(by_grade.items()):
        print(f"  {g:18s}: {len(grp):4d} PDFs | chars={sum(x['non_ws_chars'] for x in grp):11,d} | cl100k={sum(x['tokens_cl100k'] for x in grp):11,d} | o200k={sum(x['tokens_o200k'] for x in grp):11,d}")

    if args.output_json:
        out_p = Path(args.output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps({"audited_at": datetime.now().isoformat(), "items": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[pdf_audit] 明細已寫入：{out_p}")


if __name__ == "__main__":
    main()
