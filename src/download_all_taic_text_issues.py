#!/usr/bin/env python3
"""
批次從 TAIC 後臺下載所有「無法複製／擷取文字」異常資料集的原始檔案（僅下載解壓，不執行 OCR）：
- 89～98 年度交通年鑑（10 冊） -> datas/01_raw/交通年鑑_TAIC修復/<年度>/
- 其他機關 11 筆異常 PDF     -> datas/01_raw/其他異常PDF_TAIC修復/<識別碼>_<名稱>/
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import time
import zipfile
from pathlib import Path

OC = "/home/toby/.nvm/versions/node/v24.18.0/bin/opencli"
INV_JSON = Path("/home/toby/projects/Github/de-identification-tools/TMP/編碼問題/taic_rejected_inventory.json")
YB_RAW_ROOT = Path("/home/toby/projects/Github/de-identification-tools/datas/01_raw/交通年鑑_TAIC修復")
OTHER_RAW_ROOT = Path("/home/toby/projects/Github/de-identification-tools/datas/01_raw/其他異常PDF_TAIC修復")


def oeval(js: str, timeout: int = 90) -> dict:
    r = subprocess.run([OC, "browser", "default", "eval", js], capture_output=True, text=True, timeout=timeout)
    out = r.stdout
    s, e = out.find("{"), out.rfind("}")
    if s < 0 or e <= s:
        raise RuntimeError(f"opencli eval failed: {out[:250]} {r.stderr[:200]}")
    return json.loads(out[s : e + 1])


def sanitize(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\r\n\t\s]+', "_", name).strip("_")[:50]


def download_one(label: str, uuid: str, zip_path: Path, extract_dir: Path) -> dict:
    if extract_dir.exists() and any(extract_dir.rglob("*.pdf")):
        cnt = len(list(extract_dir.rglob("*.pdf")))
        mb = round(sum(p.stat().st_size for p in extract_dir.rglob("*.pdf")) / (1024 * 1024), 2)
        print(f"[SKIP] {label}: 已存在 {cnt} 份 PDF ({mb} MB)", flush=True)
        return {"label": label, "status": "exists", "pdfs": cnt, "size_mb": mb}

    page_url = f"https://cms.taic.moda.gov.tw/corpus/dataset/view-data/{uuid}"
    print(f"\n[DL] {label} ({uuid})...", flush=True)
    subprocess.run([OC, "browser", "default", "open", page_url], capture_output=True, text=True, timeout=60)
    time.sleep(3.0)

    trig = oeval(
        """(async()=>{
          window.__taicZipBuf = null;
          window.__taicZipName = '';
          window.__taicZipDone = false;
          window.__taicOrigCreate = window.__taicOrigCreate || URL.createObjectURL.bind(URL);
          window.__taicOrigClick = window.__taicOrigClick || HTMLAnchorElement.prototype.click;
          URL.createObjectURL = (blob) => {
            const u = window.__taicOrigCreate(blob);
            blob.arrayBuffer().then(ab => {
              window.__taicZipBuf = new Uint8Array(ab);
              window.__taicZipDone = true;
            });
            return u;
          };
          HTMLAnchorElement.prototype.click = function() {
            if (this.download) window.__taicZipName = this.download;
          };
          // 優先點「下載全部檔案」，若單檔無此按鈕則點第一顆 PDF 按鈕
          let btn = [...document.querySelectorAll('button')].find(el => el.innerText.includes('下載全部檔案'));
          if (!btn) {
            btn = [...document.querySelectorAll('button.data-link-chip, button')].find(el => el.innerText.trim() === 'PDF');
          }
          if (!btn) return {ok:false, reason:'no_download_button'};
          btn.click();
          return {ok:true, btn: btn.innerText.trim()};
        })()""",
        timeout=60,
    )
    if not trig.get("ok"):
        print(f"  [ERR] {label}: {trig}", flush=True)
        return {"label": label, "status": "error", "error": str(trig)}

    meta = {"ok": False}
    for _ in range(72):  # 最長等 6 分鐘
        time.sleep(5)
        st = oeval(
            "({done: !!window.__taicZipDone, size: window.__taicZipBuf ? window.__taicZipBuf.length : 0, name: window.__taicZipName || ''})",
            timeout=30,
        )
        if st.get("done") and st.get("size", 0) > 0:
            meta = {"ok": True, "size": st["size"], "name": st["name"]}
            break

    oeval(
        "(()=>{ if(window.__taicOrigCreate) URL.createObjectURL=window.__taicOrigCreate; if(window.__taicOrigClick) HTMLAnchorElement.prototype.click=window.__taicOrigClick; return {ok:true}; })()",
        timeout=30,
    )
    if not meta.get("ok"):
        print(f"  [ERR] {label}: timeout waiting blob", flush=True)
        return {"label": label, "status": "timeout"}

    total_size = int(meta["size"])
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    chunk_size = 4 * 1024 * 1024
    with zip_path.open("wb") as f:
        for off in range(0, total_size, chunk_size):
            end = min(total_size, off + chunk_size)
            b64 = oeval(
                f"(()=>{{const sub=window.__taicZipBuf.subarray({off},{end});let s='';for(let i=0;i<sub.length;i+=0x8000)s+=String.fromCharCode(...sub.subarray(i,i+0x8000));return {{b64:btoa(s)}};}})()",
                timeout=60,
            )["b64"]
            f.write(base64.b64decode(b64))
    oeval("(()=>{ window.__taicZipBuf = null; return {ok:true}; })()", timeout=30)

    extract_dir.mkdir(parents=True, exist_ok=True)
    pdf_cnt = 0
    raw_head = zip_path.read_bytes()[:4]
    if raw_head == b"%PDF":
        # 單檔直接就是 PDF
        fname = sanitize(meta.get("name") or label) + ".pdf"
        if fname.endswith(".pdf.pdf"):
            fname = fname[:-4]
        (extract_dir / fname).write_bytes(zip_path.read_bytes())
        zip_path.unlink(missing_ok=True)
        pdf_cnt = 1
    else:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                fname = info.filename
                if not (info.flag_bits & 0x800):
                    try:
                        fname = fname.encode("cp437").decode("utf-8")
                    except Exception:
                        try:
                            fname = fname.encode("cp437").decode("big5", errors="ignore")
                        except Exception:
                            pass
                if not fname.lower().endswith(".pdf"):
                    continue
                (extract_dir / Path(fname).name).write_bytes(zf.read(info))
                pdf_cnt += 1

    mb = round(sum(p.stat().st_size for p in extract_dir.rglob("*.pdf")) / (1024 * 1024), 2)
    print(f"  [OK] {label}: {pdf_cnt} 份 PDF ({mb} MB) -> {extract_dir}", flush=True)
    return {"label": label, "status": "ok", "pdfs": pdf_cnt, "size_mb": mb, "dir": str(extract_dir)}


def main() -> None:
    data = json.loads(INV_JSON.read_text(encoding="utf-8"))
    items = [r for r in data["items"] if r.get("is_text_copy_issue")]

    # 先抓交通年鑑（89～98 年度），再抓其他機關 11 筆
    ybs = [r for r in items if r.get("is_yearbook")]
    others = [r for r in items if not r.get("is_yearbook")]

    results = []
    for r in ybs:
        m = re.search(r"(\d+)年度", r["title"])
        yr = f"{int(m.group(1)):03d}年度" if m else sanitize(r["title"])
        res = download_one(
            label=f"年鑑_{yr}",
            uuid=r["pid"],
            zip_path=YB_RAW_ROOT / f"{yr}.zip",
            extract_dir=YB_RAW_ROOT / yr,
        )
        res["dataset_id"] = r["name"]
        res["title"] = r["title"]
        results.append(res)

    for r in others:
        folder = f"{r['name']}_{sanitize(r['title'])}"
        res = download_one(
            label=folder,
            uuid=r["pid"],
            zip_path=OTHER_RAW_ROOT / f"{folder}.zip",
            extract_dir=OTHER_RAW_ROOT / folder,
        )
        res["dataset_id"] = r["name"]
        res["title"] = r["title"]
        results.append(res)

    summary_path = INV_JSON.parent / "taic_downloaded_summary.json"
    summary_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    ok = [x for x in results if x["status"] in ("ok", "exists")]
    print(f"\n=== 全部下載完成：{len(ok)}/{len(results)} 筆成功，共 {sum(x.get('pdfs', 0) for x in ok):,} 份 PDF ===")


if __name__ == "__main__":
    main()
