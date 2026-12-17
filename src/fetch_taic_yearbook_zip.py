#!/usr/bin/env python3
"""透過已登入的 opencli Chrome 工作階段下載 TAIC 資料集整包 ZIP 並解壓 PDF。"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import zipfile
from pathlib import Path

OC = "/home/toby/.nvm/versions/node/v24.18.0/bin/opencli"
RAW_ROOT = Path("/home/toby/projects/Github/de-identification-tools/datas/01_raw/交通年鑑_TAIC修復")


def oeval(js: str, timeout: int = 180) -> dict:
    r = subprocess.run([OC, "browser", "default", "eval", js], capture_output=True, text=True, timeout=timeout)
    out = r.stdout
    s, e = out.find("{"), out.rfind("}")
    if s < 0 or e <= s:
        raise RuntimeError(f"opencli eval failed: {out[:300]} {r.stderr[:200]}")
    return json.loads(out[s : e + 1])


def download_dataset_zip(year_label: str, uuid: str) -> Path:
    RAW_ROOT.mkdir(parents=True, exist_ok=True)
    zip_path = RAW_ROOT / f"{year_label}.zip"
    extract_dir = RAW_ROOT / year_label

    if extract_dir.exists() and any(extract_dir.rglob("*.pdf")):
        cnt = len(list(extract_dir.rglob("*.pdf")))
        print(f"[{year_label}] 已存在 {cnt} 份 PDF，跳過下載。")
        return extract_dir

    page_url = f"https://cms.taic.moda.gov.tw/corpus/dataset/view-data/{uuid}"
    print(f"[{year_label}] 開啟檢視頁並觸發「下載全部檔案」({uuid})...", flush=True)
    subprocess.run([OC, "browser", "default", "open", page_url], capture_output=True, text=True, timeout=60)

    # 1. 掛勾 URL.createObjectURL 並觸發按鈕（立即返回，不卡在 CDP 單次 eval 115s 逾時）
    trig = oeval(
        """(async()=>{
          await new Promise(r => setTimeout(r, 2500));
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
          const btn = [...document.querySelectorAll('button')].find(el => el.innerText.includes('下載全部檔案'));
          if (!btn) return {ok:false, reason:'button_not_found'};
          btn.click();
          return {ok:true};
        })()""",
        timeout=60,
    )
    if not trig.get("ok"):
        raise RuntimeError(f"Trigger failed: {trig}")

    # 2. 由 Python 端每 5 秒輪詢一次狀態（最長等 5 分鐘）
    import time as _time
    meta = {"ok": False}
    for _ in range(60):
        _time.sleep(5)
        st = oeval("({done: !!window.__taicZipDone, size: window.__taicZipBuf ? window.__taicZipBuf.length : 0, name: window.__taicZipName || ''})", timeout=30)
        if st.get("done") and st.get("size", 0) > 0:
            meta = {"ok": True, "size": st["size"], "name": st["name"]}
            break
    oeval("(()=>{ if(window.__taicOrigCreate) URL.createObjectURL=window.__taicOrigCreate; if(window.__taicOrigClick) HTMLAnchorElement.prototype.click=window.__taicOrigClick; return {ok:true}; })()", timeout=30)
    if not meta.get("ok"):
        raise RuntimeError(f"Download timed out for {year_label}")

    total_size = int(meta["size"])
    print(f"[{year_label}] 下載完成（{meta.get('name')}），大小 {total_size / (1024 * 1024):.2f} MB，開始分塊寫檔...", flush=True)

    chunk_size = 3 * 1024 * 1024  # 3 MB per chunk
    with zip_path.open("wb") as f:
        for offset in range(0, total_size, chunk_size):
            end = min(total_size, offset + chunk_size)
            res = oeval(
                f"""(()=>{{
                  const sub = window.__taicZipBuf.subarray({offset}, {end});
                  let bin = '';
                  const step = 0x8000;
                  for (let i = 0; i < sub.length; i += step) bin += String.fromCharCode(...sub.subarray(i, i + step));
                  return {{b64: btoa(bin)}};
                }})()""",
                timeout=60,
            )
            f.write(base64.b64decode(res["b64"]))

    # 釋放瀏覽器記憶體
    oeval("(()=>{ window.__taicZipBuf = null; return {ok:true}; })()", timeout=30)

    extract_dir.mkdir(parents=True, exist_ok=True)
    pdf_cnt = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            fname = info.filename
            # 修正 ZIP 內常見 CP437/UTF-8 檔名編碼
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
            safe_name = Path(fname).name
            dest = extract_dir / safe_name
            dest.write_bytes(zf.read(info))
            pdf_cnt += 1

    print(f"[{year_label}] ✅ 已解壓 {pdf_cnt} 份 PDF 至 {extract_dir}", flush=True)
    return extract_dir


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python src/fetch_taic_yearbook_zip.py <year_label> <uuid>")
        raise SystemExit(1)
    download_dataset_zip(sys.argv[1], sys.argv[2])
