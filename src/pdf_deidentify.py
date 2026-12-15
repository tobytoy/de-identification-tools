#!/usr/bin/env python3
"""
PyMuPDF (pymupdf / fitz) 原始 PDF 直接去識別化工具
同時支援：
  - 兩套去識別化引擎：--engine native（自研規則引擎）或 --engine presidio（Microsoft Presidio 框架）
  - 兩種輸出模式：
      1. --mode redact     ：保留原 PDF 圖表與排版，直接在底層刪除原個資文字並填入合成假資料／遮蔽色塊（不可反選複製），同步清除 PDF Metadata
      2. --mode clean-text ：高速抽取純文字、接合中文硬斷行、去識別化後輸出純淨 Markdown（最適合 LLM 訓練）

使用範例：
  python src/pdf_deidentify.py --input report.pdf --output report_redacted.pdf --engine presidio --mode redact --max-pages 30
  python src/pdf_deidentify.py --input report.pdf --output report_clean.md --engine native --mode clean-text
"""
import argparse
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path
import pymupdf

# 關閉 MuPDF C 層直接輸出至 stderr 的繪圖語法雜訊（不影響純文字層與去識別化）
pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
from pii_native import SyntheticPIIAnonymizer
from pii_presidio import PresidioTaiwanAnonymizer

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def reflow_cjk_text(raw: str) -> str:
    raw = re.sub(r"\r\n|\r", "\n", raw or "")
    lines = [re.sub(r"[ \t\u3000]+", " ", ln).strip() for ln in raw.splitlines()]
    paras: list[str] = []
    buf = ""
    for ln in lines:
        if not ln:
            if buf:
                paras.append(buf)
                buf = ""
            continue
        if re.match(r"^(?:第?\s*\d+\s*頁|-\s*\d+\s*-|\d+\s*/\s*\d+)$", ln):
            continue
        if not buf:
            buf = ln
        elif buf[-1] in "。！？：；」』）》" or re.match(r"^(?:[一二三四五六七八九十]+、|\d+[\.\、]|\(\d+\)|（[一二三四五六七八九十\d]+）)", ln):
            paras.append(buf)
            buf = ln
        else:
            if CJK_RE.search(buf[-1]) and CJK_RE.search(ln[0]):
                buf += ln
            else:
                buf += " " + ln
    if buf:
        paras.append(buf)
    return "\n\n".join(paras).strip()


def find_pii_pairs_native(text: str, anon: SyntheticPIIAnonymizer) -> list[tuple[str, str]]:
    """從原生規則引擎找出 (原文個資字串, 合成替換字串) 配對供 PDF 原地紅塗替換。"""
    pairs: list[tuple[str, str]] = []
    seen = set()
    for pat, kind in [
        (anon.re_tw_id, "tw_id"),
        (anon.re_mobile, "mobile"),
        (anon.re_email, "email"),
    ]:
        for m in pat.finditer(text):
            raw = m.group(0)
            if raw not in seen:
                seen.add(raw)
                pairs.append((raw, anon.anonymize(raw)))
    # 語境人名、市話、車牌：只取核心敏感片段避免蓋掉整段職稱
    for pat in (anon.re_contact_prefix, anon.re_title_before):
        for m in pat.finditer(text):
            name = m.group(3)
            if anon._is_plausible_person_name(name) and name not in seen:
                seen.add(name)
                pairs.append((name, anon._fake_name(name)))
    for m in anon.re_title_after.finditer(text):
        name = m.group(1)
        if anon._is_plausible_person_name(name) and name not in seen:
            seen.add(name)
            pairs.append((name, anon._fake_name(name)))
    for m in anon.re_contact_landline.finditer(text):
        full = m.group(0)
        pre = m.group(1)
        phone = full[len(pre):]
        if phone and phone not in seen:
            seen.add(phone)
            rep_full = anon.anonymize(full)
            pairs.append((phone, rep_full[len(pre):]))
    for m in anon.re_plate.finditer(text):
        plate = m.group(2)
        if plate not in seen:
            seen.add(plate)
            rep_full = anon.anonymize(m.group(0))
            pairs.append((plate, rep_full[len(m.group(1)):]))
    return pairs


def find_pii_pairs_presidio(text: str, engine: PresidioTaiwanAnonymizer) -> list[tuple[str, str]]:
    """從 Presidio 偵測結果抽出 (原文個資字串, 合成替換字串) 配對。"""
    pairs: list[tuple[str, str]] = []
    seen = set()
    for r in engine.analyze_spans(text):
        raw = text[r.start : r.end]
        if raw and raw not in seen:
            seen.add(raw)
            pairs.append((raw, engine._synth_value(r.entity_type, raw)))
    return pairs


def redact_pdf_inplace(
    input_pdf: str,
    output_pdf: str,
    engine_name: str,
    max_pages: int = 0,
    fill_text: bool = True,
    salt: str | None = None,
    use_spacy_ner: bool = False,
) -> dict:
    t0 = time.time()
    doc = pymupdf.open(input_pdf)
    total_pages = len(doc)
    limit = min(total_pages, max_pages) if max_pages > 0 else total_pages

    native_eng = (
        SyntheticPIIAnonymizer(salt=salt) if salt else SyntheticPIIAnonymizer()
    ) if engine_name == "native" else None
    presidio_eng = (
        PresidioTaiwanAnonymizer(salt=salt, use_spacy_ner=use_spacy_ner)
        if salt
        else PresidioTaiwanAnonymizer(use_spacy_ner=use_spacy_ner)
    ) if engine_name == "presidio" else None

    redacted_boxes = 0
    pages_touched = 0
    unique_hits = 0

    for pno in range(limit):
        page = doc[pno]
        txt = page.get_text("text") or ""
        if len(txt.strip()) < 10:
            continue
        pairs = (
            find_pii_pairs_native(txt, native_eng)
            if engine_name == "native"
            else find_pii_pairs_presidio(txt, presidio_eng)
        )
        if not pairs:
            continue

        page_boxes = 0
        for raw, repl in pairs:
            rects = page.search_for(raw)
            if not rects:
                continue
            unique_hits += 1
            for rect in rects:
                # 若替換字串過長或含中文，採用乾淨白底遮蔽＋置中填字（或黑框純塗黑）
                if fill_text:
                    # 為避免 CJK 字型缺字，純 ASCII（電話/Email/ID/車牌）直接填合成字；中文人名以 [已去識別] 或等長遮蔽
                    disp = repl if repl.isascii() else "***"
                    page.add_redact_annot(rect, text=disp, fontsize=8, fill=(0.95, 0.95, 0.95), text_color=(0.1, 0.1, 0.1))
                else:
                    page.add_redact_annot(rect, fill=(0, 0, 0))
                page_boxes += 1

        if page_boxes > 0:
            # 真正從 PDF 內容流移除底層文字（images=0 保留圖表）
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
            redacted_boxes += page_boxes
            pages_touched += 1

    # 清除 PDF Metadata（作者、標題等可能含承辦人姓名）
    doc.set_metadata({})
    os.makedirs(os.path.dirname(os.path.abspath(output_pdf)), exist_ok=True)
    doc.save(output_pdf, garbage=4, deflate=True)
    doc.close()

    return {
        "mode": "redact",
        "engine": engine_name,
        "pages_processed": limit,
        "total_pages": total_pages,
        "pages_touched": pages_touched,
        "unique_pii_hits": unique_hits,
        "redacted_boxes": redacted_boxes,
        "elapsed_sec": round(time.time() - t0, 2),
        "output": output_pdf,
    }


def extract_clean_text(
    input_pdf: str,
    output_md: str,
    engine_name: str,
    max_pages: int = 0,
    salt: str | None = None,
    use_spacy_ner: bool = False,
) -> dict:
    t0 = time.time()
    doc = pymupdf.open(input_pdf)
    total_pages = len(doc)
    limit = min(total_pages, max_pages) if max_pages > 0 else total_pages
    pages_txt = [(doc[pno].get_text("text") or "") for pno in range(limit)]
    doc.close()

    reflowed = reflow_cjk_text("\n\n".join(pages_txt))
    if engine_name == "native":
        eng = SyntheticPIIAnonymizer(salt=salt) if salt else SyntheticPIIAnonymizer()
        cleaned = eng.anonymize(reflowed)
        counts = dict(eng.counts)
    else:
        eng = (
            PresidioTaiwanAnonymizer(salt=salt, use_spacy_ner=use_spacy_ner)
            if salt
            else PresidioTaiwanAnonymizer(use_spacy_ner=use_spacy_ner)
        )
        cleaned = eng.anonymize(reflowed)
        counts = dict(eng.counts)

    os.makedirs(os.path.dirname(os.path.abspath(output_md)), exist_ok=True)
    Path(output_md).write_text(cleaned, encoding="utf-8")
    return {
        "mode": "clean-text",
        "engine": engine_name,
        "pages_processed": limit,
        "total_pages": total_pages,
        "chars": len(cleaned),
        "pii_counts": counts,
        "elapsed_sec": round(time.time() - t0, 2),
        "output": output_md,
    }


def main():
    p = argparse.ArgumentParser(description="PyMuPDF 原始 PDF 去識別化工具（支援 Native 與 Presidio 雙引擎）")
    p.add_argument("--input", required=True, help="輸入原始 PDF 路徑")
    p.add_argument("--output", required=True, help="輸出 PDF（redact）或 Markdown（clean-text）路徑")
    p.add_argument("--engine", choices=["native", "presidio"], default="presidio", help="去識別化引擎")
    p.add_argument("--mode", choices=["redact", "clean-text"], default="redact", help="處理模式")
    p.add_argument("--max-pages", type=int, default=0, help="最多處理幾頁（0=全部）")
    p.add_argument("--blackout", action="store_true", help="redact 模式下採純黑框塗黑（不填字）")
    args = p.parse_args()

    if args.mode == "redact":
        res = redact_pdf_inplace(args.input, args.output, args.engine, max_pages=args.max_pages, fill_text=not args.blackout)
    else:
        res = extract_clean_text(args.input, args.output, args.engine, max_pages=args.max_pages)
    print("[PyMuPDF-PII]", res)


if __name__ == "__main__":
    main()
