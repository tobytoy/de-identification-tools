#!/usr/bin/env python3
"""
老舊 PDF 原生 /ToUnicode CMap 修復與無損合併工具
- 原理：不重繪底圖、不跑逐頁 OCR！直接提取 PDF 內嵌字型（FontFile2），補上臨時 cmap 交由 FreeType 光柵化每個相異 CID，
  再以 RapidOCR PP-OCRv5 單字辨識（use_det=False）建立「字型家族 × CID -> Unicode」全域對照表，
  最後直接將標準 /ToUnicode CMap 寫回原 PDF 物件並無損合併為單一 PDF。
- 速度：整本 984 頁年鑑僅需 ~1~2 分鐘（比逐頁 OCR 快 60~100 倍），100% 保留原版面、圖表、表格線與原檔體積。
"""
from __future__ import annotations

import io
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
import tiktoken
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._c_m_a_p import cmap_format_4
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

WEIRD_RE = re.compile(r"[\u0500-\u05ff\u0e00-\u0e7f\u1400-\u167f\u1700-\u177f\ufffd\ue000-\uf8ff]|\(cid:\d+\)")
SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")


def natural_sort_key(path: Path) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", path.name)]


def clean_font_family(basefont: str) -> str:
    return SUBSET_PREFIX_RE.sub("", basefont or "")


def core_font_family(basefont: str) -> str:
    return re.sub(r"-Identity-[HV]$", "", clean_font_family(basefont))


def parse_existing_tounicode(stream_text: str) -> dict[int, str]:
    """解析原本 /ToUnicode 內既有的有效 ASCII/數字對照（如 0-9、空白、英文字母），避免覆寫時弄丟數字。"""
    existing: dict[int, str] = {}
    for m in re.finditer(r"beginbfchar(.*?)endbfchar", stream_text, re.S):
        for cm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", m.group(1)):
            cid = int(cm.group(1), 16)
            try:
                ch = bytes.fromhex(cm.group(2)).decode("utf-16-be")
                existing[cid] = ch
            except Exception:
                pass
    for m in re.finditer(r"beginbfrange(.*?)endbfrange", stream_text, re.S):
        for rm in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", m.group(1)):
            s_cid, e_cid, start_u = int(rm.group(1), 16), int(rm.group(2), 16), int(rm.group(3), 16)
            for off in range(e_cid - s_cid + 1):
                existing[s_cid + off] = chr(start_u + off)
    return existing


def is_tounicode_broken(
    doc: pymupdf.Document,
    font_xref: int,
    has_weird_chars: bool = False,
) -> tuple[bool, int | None, dict[int, str]]:
    """檢查 Type0 Identity-H/V 字型的 /ToUnicode 是否為空或缺少中文區對照（含 Ghostscript 僅含少數 ASCII/偶發單一漢字的殘缺表）。"""
    fobj = doc.xref_object(font_xref)
    if "/Subtype /Type0" not in fobj and "/Subtype/Type0" not in fobj:
        return False, None, {}
    if "Identity-H" not in fobj and "Identity-V" not in fobj:
        return False, None, {}
    m = re.search(r"/ToUnicode\s+(\d+)\s+0\s+R", fobj)
    if not m:
        return True, None, {}
    tu_xref = int(m.group(1))
    try:
        stream = doc.xref_stream(tu_xref).decode("latin1", errors="ignore")
    except Exception:
        return True, tu_xref, {}
    existing = parse_existing_tounicode(stream)
    cjk_mapped = sum(1 for ch in existing.values() if "\u4e00" <= ch <= "\u9fff")
    # 1. 完全沒有任何中文對照；或 2. 該字型在文件中實際出現亂碼字元且既有中文對照極少（< 20）
    broken = (cjk_mapped == 0) or (has_weird_chars and cjk_mapped < 20)
    # 僅保留有效 ASCII 對照，避免保留 Ghostscript 殘缺表中的異常單字
    ascii_existing = {cid: ch for cid, ch in existing.items() if len(ch) == 1 and 0x20 <= ord(ch) <= 0x7E}
    return broken, tu_xref, ascii_existing


def build_tounicode_cmap(cid_to_char: dict[int, str]) -> bytes:
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    items = sorted((int(cid), ch) for cid, ch in cid_to_char.items() if ch)
    for i in range(0, len(items), 100):
        chunk = items[i : i + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for cid, ch in chunk:
            uhex = ch.encode("utf-16-be").hex().upper()
            lines.append(f"<{cid:04X}> <{uhex}>")
        lines.append("endbfchar")
    lines += [
        "endcmap",
        "CMapName currentdict /CMap defineresource pop",
        "end",
        "end",
    ]
    return "\n".join(lines).encode("ascii")


def recognize_missing_cids(
    font_buf: bytes,
    missing_cids: list[int],
    ocr: RapidOCR,
) -> dict[int, str]:
    """用 FreeType 光柵化缺失的 CID 並送 PP-OCRv5 單字辨識（跳過文字偵測）。"""
    if not missing_cids:
        return {}
    ef = TTFont(io.BytesIO(font_buf))
    gorder = ef.getGlyphOrder()
    valid_cids = [cid for cid in missing_cids if 0 <= cid < len(gorder)]
    if not valid_cids:
        return {}

    hmtx = newTable("hmtx")
    hmtx.metrics = {g: (1024, 0) for g in gorder}
    ef["hmtx"] = hmtx
    ef["hhea"].numberOfHMetrics = len(gorder)

    # cmap_format_4 上限單批最多約 6000 字，安全起見分批 2000 個 CID
    result_map: dict[int, str] = {}
    batch_size = 2000
    for b_start in range(0, len(valid_cids), batch_size):
        batch = valid_cids[b_start : b_start + batch_size]
        cmap_tbl = newTable("cmap")
        cmap_tbl.tableVersion = 0
        sub = cmap_format_4(4)
        sub.platformID, sub.platEncID, sub.language = 3, 1, 0
        sub.cmap = {0xE000 + i: gorder[cid] for i, cid in enumerate(batch)}
        cmap_tbl.tables = [sub]
        ef["cmap"] = cmap_tbl

        bio = io.BytesIO()
        ef.save(bio)
        bio.seek(0)
        pil_emb = ImageFont.truetype(bio, 48)

        for i, cid in enumerate(batch):
            im = Image.new("RGB", (72, 72), (255, 255, 255))
            dr = ImageDraw.Draw(im)
            ch = chr(0xE000 + i)
            try:
                bbox = dr.textbbox((0, 0), ch, font=pil_emb)
            except Exception:
                continue
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if w <= 0 or h <= 0:
                # 子集字型中未嵌入該字形（空輪廓），切勿寫入空白污染全域對照表
                continue
            dr.text(((72 - w) // 2 - bbox[0], 10), ch, fill=(0, 0, 0), font=pil_emb)
            res = ocr(np.asarray(im))
            txt = res.txts[0] if (res and res.txts) else ""
            if txt:
                c = txt[0]
                # 針對 CJK 全形標點常見 CID（高於 ASCII 範圍且佔全形寬度）保留中文標點
                if cid >= 900:
                    if c == ",":
                        c = "，"
                    elif c == ";":
                        c = "；"
                    elif c == ":":
                        c = "："
                result_map[cid] = c
    return result_map


def repair_and_merge_tounicode(
    input_dir: Path,
    output_pdf: Path,
    cid_cache_json: Path,
    title: str = "",
) -> dict[str, Any]:
    t0 = time.time()
    pdf_files = sorted(input_dir.rglob("*.pdf"), key=natural_sort_key)
    if not pdf_files:
        raise FileNotFoundError(f"找不到任何 PDF：{input_dir}")

    # 載入既有全域對照表並以 core_font_family（去 -Identity-H/V）正規化，過濾空字元/空白避免子集空輪廓污染
    global_map: dict[str, dict[str, str]] = {}
    if cid_cache_json.exists():
        raw_cache = json.loads(cid_cache_json.read_text(encoding="utf-8"))
        for k, v in raw_cache.items():
            ck = core_font_family(k)
            clean_v = {cid_k: ch for cid_k, ch in v.items() if ch and ch.strip()}
            global_map.setdefault(ck, {}).update(clean_v)

    print(f"=== 啟動原生 /ToUnicode 修復與無損合併：{len(pdf_files)} 份 PDF ===", flush=True)
    ocr = RapidOCR(
        params={
            "Global.use_det": False,
            "Global.use_cls": False,
            "Global.use_rec": True,
            "Rec.lang_type": LangRec.CH,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
        }
    )

    merged = pymupdf.open()
    fonts_repaired = 0
    new_cids_recognized = 0
    files_repaired = 0

    for idx, pf in enumerate(pdf_files, 1):
        doc = pymupdf.open(str(pf))
        # 先掃描 rawdict，統計每個 core 字型實際使用的字元碼點與是否出現亂碼
        used_by_core: dict[str, set[int]] = {}
        weird_cores: set[str] = set()
        for pg in doc:
            rd = pg.get_text("rawdict")
            for blk in rd.get("blocks", []):
                for ln in blk.get("lines", []):
                    for sp in ln.get("spans", []):
                        core = core_font_family(sp.get("font", ""))
                        if not core:
                            continue
                        chars = sp.get("chars", [])
                        if not chars:
                            continue
                        s_set = used_by_core.setdefault(core, set())
                        txt_chars = []
                        for ch_obj in chars:
                            c = ch_obj.get("c", "")
                            if c:
                                s_set.add(ord(c))
                                txt_chars.append(c)
                        if core not in weird_cores and WEIRD_RE.search("".join(txt_chars)):
                            weird_cores.add(core)

        # 收集本檔所有頁面上的 Type0 殘缺 ToUnicode 字型（同 core 的橫排/直排全部納入）
        checked_xrefs: set[int] = set()
        broken_fonts: list[tuple[int, str, int | None, dict[int, str]]] = []
        for pg in doc:
            for f_info in pg.get_fonts(full=True):
                xref, basefont = f_info[0], f_info[3]
                if xref in checked_xrefs:
                    continue
                checked_xrefs.add(xref)
                core = core_font_family(basefont)
                broken, tu_xref, existing = is_tounicode_broken(doc, xref, has_weird_chars=(core in weird_cores))
                if broken:
                    broken_fonts.append((xref, core, tu_xref, existing))

        if broken_fonts:
            files_repaired += 1
            for xref, core, tu_xref, existing in broken_fonts:
                is_cidfont_generic = core.startswith("CIDFont+")
                buf: bytes | None = None
                if is_cidfont_generic:
                    # 針對 Microsoft Print to PDF / Skia 的 CIDFont+F*：
                    # 直接以 TrueType 檔頭指紋（numGlyphs/upm/created/modified）作為跨物件共享鍵，
                    # 並直接從 glyf 表讀取所有非空輪廓 CID（不依賴 rawdict，可修補字元變成空白的情況）
                    try:
                        _, _, _, buf = doc.extract_font(xref)
                        if not buf:
                            continue
                        ef = TTFont(io.BytesIO(buf))
                        gorder = ef.getGlyphOrder()
                        head = ef["head"]
                        fp_key = f"TT_{len(gorder)}_{head.unitsPerEm}_{head.created}_{head.modified}"
                        fam_map = global_map.setdefault(fp_key, {})
                        glyf = ef["glyf"]
                        used_cids = [
                            i for i, g in enumerate(gorder)
                            if i > 0 and i not in existing and glyf[g].numberOfContours != 0
                        ]
                    except Exception as e:
                        print(f"  [WARN] {pf.name} font xref={xref} ({core}) 解析失敗: {e}", flush=True)
                        continue
                else:
                    fam_map = global_map.setdefault(core, {})
                    used_cids = sorted(cid for cid in used_by_core.get(core, set()) if cid > 127 and cid not in existing)

                missing = [cid for cid in used_cids if str(cid) not in fam_map]
                if missing:
                    try:
                        if buf is None:
                            _, _, _, buf = doc.extract_font(xref)
                        if buf:
                            newly = recognize_missing_cids(buf, missing, ocr)
                            for cid, ch in newly.items():
                                fam_map[str(cid)] = ch
                            new_cids_recognized += len(newly)
                    except Exception as e:
                        print(f"  [WARN] {pf.name} font xref={xref} ({core}) 提取失敗: {e}", flush=True)

                # 合併「原本有效的 ASCII/數字對照」＋「新修復的中文 CID 對照」
                local_cid_map = dict(existing)
                for cid in used_cids:
                    if str(cid) in fam_map:
                        local_cid_map[cid] = fam_map[str(cid)]
                if local_cid_map:
                    cmap_bytes = build_tounicode_cmap(local_cid_map)
                    if tu_xref is not None:
                        doc.update_stream(tu_xref, cmap_bytes)
                    else:
                        new_tu = doc.get_new_xref()
                        doc.update_object(new_tu, "<<>>")
                        doc.update_stream(new_tu, cmap_bytes)
                        doc.xref_set_key(xref, "ToUnicode", f"{new_tu} 0 R")
                    fonts_repaired += 1

        # 直接將原生修復好的 PDF 無損併入總冊
        merged.insert_pdf(doc)
        doc.close()

        if idx % 30 == 0 or idx == len(pdf_files):
            print(
                f"  進度 {idx}/{len(pdf_files)} | 已修復字型={fonts_repaired} | 新增辨識 CID={new_cids_recognized:,} | 耗時 {time.time() - t0:.1f}s",
                flush=True,
            )

    # 儲存全域 CID 對照表（供後續 89~98 年度直接秒復用！）
    cid_cache_json.parent.mkdir(parents=True, exist_ok=True)
    cid_cache_json.write_text(json.dumps(global_map, ensure_ascii=False, indent=2), encoding="utf-8")

    output_pdf.parent.mkdir(parents=True, exist_ok=True)
    merged.set_metadata(
        {
            "title": title or output_pdf.stem,
            "producer": "de-identification-tools (Native ToUnicode CMap Repair)",
        }
    )
    merged.save(str(output_pdf), garbage=4, deflate=True)
    merged.close()

    # 交叉驗收（PyMuPDF + pypdf + tiktoken）
    d1 = pymupdf.open(str(output_pdf))
    t1 = "\n".join(p.get_text("text") or "" for p in d1)
    total_pages = len(d1)
    d1.close()

    r2 = PdfReader(str(output_pdf))
    t2 = "\n".join((p.extract_text() or "") for p in r2.pages)

    enc_cl = tiktoken.get_encoding("cl100k_base")
    enc_o2 = tiktoken.get_encoding("o200k_base")
    summary = {
        "generated_at": datetime.now().isoformat(),
        "mode": "native_tounicode_repair",
        "input_dir": str(input_dir),
        "output_pdf": str(output_pdf),
        "size_mb": round(output_pdf.stat().st_size / (1024 * 1024), 2),
        "source_files": len(pdf_files),
        "files_repaired": files_repaired,
        "fonts_repaired": fonts_repaired,
        "unique_cids_total": sum(len(m) for m in global_map.values()),
        "new_cids_recognized": new_cids_recognized,
        "total_pages": total_pages,
        "pymupdf_chars": len(re.sub(r"\s+", "", t1)),
        "pypdf_chars": len(re.sub(r"\s+", "", t2)),
        "weird_chars_pymupdf": len(WEIRD_RE.findall(t1)),
        "weird_chars_pypdf": len(WEIRD_RE.findall(t2)),
        "tokens_cl100k": len(enc_cl.encode(t1, disallowed_special=())),
        "tokens_o200k": len(enc_o2.encode(t1, disallowed_special=())),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    output_pdf.with_suffix(".verify.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== 原生 /ToUnicode 修復合併驗收完成 ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    in_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("datas/01_raw/交通年鑑_TAIC修復/099年度")
    out_pdf = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("TMP/編碼問題/處理完成_交通年鑑/交通部99年度交通年鑑_ToUnicode原生修復合併版.pdf")
    cache_json = Path(sys.argv[3]) if len(sys.argv) > 3 else Path("assets/tounicode_cid_map.json")
    repair_and_merge_tounicode(in_dir, out_pdf, cache_json, title=out_pdf.stem)
