#!/usr/bin/env python3
"""
第一批高多樣性官方語料抓取工具（零個資風險、結構乾淨、CP 值最高）：
  1. 航港局 115 年版遊艇與動力小船駕駛測驗題庫（PDF）
  2. 觀光署官方旅遊電子書（PDF）
  3. 民航局遙控無人機學科測驗題庫（Playwright 下載 PDF）
  4. 公路局機械常識／危險物品運送人員題庫（Playwright 下載 PDF）
  5. 高公局＋臺灣港務 雙語專業詞彙庫（JSON + Markdown）

輸出路徑：datas/01_raw/多元語料擴充_第一批/
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import ssl
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from rich.console import Console
from rich.table import Table

ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_ROOT = ROOT_DIR / "datas" / "01_raw" / "多元語料擴充_第一批"

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

console = Console()


def http_get_bytes(url: str, timeout: int = 30) -> tuple[bytes, str]:
    # Properly percent-encode non-ASCII path characters
    parsed = urllib.parse.urlsplit(url)
    safe_path = urllib.parse.quote(parsed.path, safe="/:@!$&'()*+,;=-._~%")
    safe_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, safe_path, parsed.query, parsed.fragment))
    req = urllib.request.Request(safe_url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        ctype = resp.headers.get("Content-Type", "")
        return resp.read(), ctype


def http_get_text(url: str, timeout: int = 20) -> str:
    data, _ = http_get_bytes(url, timeout=timeout)
    return data.decode("utf-8", errors="ignore")


def sanitize_filename(name: str) -> str:
    name = re.sub(r"\[存檔或另開新視窗\]", "", name)
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")
    return name[:100] or "file"


def save_pdf_bytes(dest: Path, data: bytes) -> bool:
    if not data or not data[:5].startswith(b"%PDF"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return True


# ---------------------------------------------------------------------
# 1. 航港局 115 年版遊艇與動力小船駕駛測驗題庫（純 HTTP）
# ---------------------------------------------------------------------
def fetch_motcmpb_yacht_exams() -> list[dict[str, Any]]:
    url = "https://www.motcmpb.gov.tw/Information/Detail/b5ec011a-7ed9-4418-8e07-f6a958f65cfa?SiteId=1&NodeId=10419"
    out_dir = OUT_ROOT / "01_題庫群" / "航港局_遊艇與動力小船題庫"
    out_dir.mkdir(parents=True, exist_ok=True)
    downloaded = []

    console.print("[cyan]▶ 抓取航港局 115 年版遊艇與動力小船測驗題庫...[/cyan]")
    html = http_get_text(url)
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/ServerFile/Get/" not in href:
            continue
        title = sanitize_filename(a.get("title") or a.get_text(strip=True))
        full_url = urllib.parse.urljoin("https://www.motcmpb.gov.tw", href)
        dest = out_dir / f"{title}.pdf"
        if dest.exists() and dest.stat().st_size > 1000:
            downloaded.append({"source": "航港局", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
            continue
        try:
            data, _ = http_get_bytes(full_url, timeout=45)
            if save_pdf_bytes(dest, data):
                kb = round(len(data) / 1024, 1)
                console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                downloaded.append({"source": "航港局", "file": str(dest), "size_kb": kb})
            else:
                console.print(f"  [yellow]略過非 PDF[/yellow] {title}")
        except Exception as e:
            console.print(f"  [red]✗[/red] {title}: {e}")
    return downloaded


# ---------------------------------------------------------------------
# 2. 觀光署官方旅遊電子書 PDF（純 HTTP）
# ---------------------------------------------------------------------
def fetch_taiwan_ebooks() -> list[dict[str, Any]]:
    url = "https://www.taiwan.net.tw/m1.aspx?sNo=0043502"
    out_dir = OUT_ROOT / "02_觀光電子書"
    out_dir.mkdir(parents=True, exist_ok=True)
    downloaded = []

    console.print("[cyan]▶ 抓取觀光署官方電子書專區 PDF...[/cyan]")
    try:
        html = http_get_text(url)
    except Exception as e:
        console.print(f"  [red]✗[/red] 無法連線觀光署電子書專區: {e}")
        return downloaded

    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if ".pdf" not in href.lower():
            continue
        full_url = urllib.parse.urljoin("https://www.taiwan.net.tw", href)
        if full_url in seen:
            continue
        seen.add(full_url)
        title = sanitize_filename(a.get_text(strip=True) or a.get("title") or Path(urllib.parse.urlsplit(full_url).path).stem)
        dest = out_dir / f"{title}.pdf"
        if dest.exists() and dest.stat().st_size > 1000:
            downloaded.append({"source": "觀光署電子書", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
            continue
        try:
            data, _ = http_get_bytes(full_url, timeout=60)
            if save_pdf_bytes(dest, data):
                kb = round(len(data) / 1024, 1)
                console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                downloaded.append({"source": "觀光署電子書", "file": str(dest), "size_kb": kb})
        except Exception as e:
            console.print(f"  [red]✗[/red] {title}: {e}")
    return downloaded


# ---------------------------------------------------------------------
# 3. 民航局無人機題庫 ＋ 公路局機械常識/危險物品題庫（opencli 真實 Chrome 同源抓取）
# ---------------------------------------------------------------------
def _find_opencli() -> str | None:
    found = shutil.which("opencli")
    if found:
        return found
    for cand in [
        Path.home() / ".nvm/versions/node/v24.18.0/bin/opencli",
        Path("/usr/local/bin/opencli"),
    ]:
        if cand.exists():
            return str(cand)
    return None


def _opencli_eval(opencli_bin: str, js: str, timeout: int = 120) -> dict[str, Any]:
    r = subprocess.run([opencli_bin, "browser", "default", "eval", js], capture_output=True, text=True, timeout=timeout)
    out = r.stdout
    s, e = out.find("{"), out.rfind("}")
    if s < 0 or e <= s:
        raise RuntimeError(f"opencli eval failed: {out[:200]} {r.stderr[:200]}")
    return json.loads(out[s : e + 1])


def fetch_opencli_exam_banks() -> list[dict[str, Any]]:
    downloaded = []
    opencli_bin = _find_opencli()
    if not opencli_bin:
        console.print("[yellow]找不到 opencli 執行檔，跳過民航局與公路局題庫抓取。[/yellow]")
        return downloaded

    targets = [
        (
            "民航局_無人機學科題庫",
            "https://www.caa.gov.tw/Article.aspx?a=3833&lang=1",
            ["FileAtt", ".pdf"],
            ["中獎", "簡章"],
        ),
        (
            "公路局_機械常識題庫",
            "https://www.thb.gov.tw/News_Download.aspx?n=479&sms=12823",
            ["File", ".pdf", "Download"],
            ["中獎", "亞洲", "金路獎"],
        ),
    ]

    console.print("[cyan]▶ 透過 opencli 真實 Chrome 同源抓取民航局無人機題庫與公路局機械常識題庫...[/cyan]")
    for folder_name, page_url, kw_list, skip_words in targets:
        out_dir = OUT_ROOT / "01_題庫群" / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)
        console.print(f"  [dim]開啟 {folder_name}: {page_url}[/dim]")
        try:
            subprocess.run([opencli_bin, "browser", "default", "open", page_url], capture_output=True, text=True, timeout=60)
            res = _opencli_eval(
                opencli_bin,
                "(async()=>{await new Promise(r=>setTimeout(r,3000));"
                "const items=[...document.querySelectorAll('a[href]')].map(a=>({"
                "text:(a.innerText||a.title||a.getAttribute('aria-label')||'').trim(),"
                "title:(a.title||'').trim(),"
                "href:a.href"
                "}));return {url:location.href, items};})()",
            )
            anchors = res.get("items", [])
        except Exception as e:
            console.print(f"  [yellow]⚠ {folder_name} 開啟失敗: {e}[/yellow]")
            continue

        seen_href: set[str] = set()
        candidates = []
        for a in anchors:
            href = a.get("href") or ""
            txt = a.get("title") or a.get("text") or ""
            if not href or href in seen_href:
                continue
            if any(bad in href.lower() for bad in ["javascript:", "#", "mailto:", "facebook", "line.me", "news_download"]):
                continue
            if any(sw in txt for sw in skip_words):
                continue
            if any(k.lower() in href.lower() for k in kw_list) or "pdf" in txt.lower():
                seen_href.add(href)
                candidates.append((txt, href))

        console.print(f"  找到 {len(candidates)} 個候選下載連結")
        for idx, (txt, href) in enumerate(candidates[:20], 1):
            try:
                js_dl = (
                    f"(async()=>{{const r=await fetch({json.dumps(href)},{{credentials:'include'}});"
                    "if(!r.ok) return {ok:false,status:r.status};"
                    "const buf=new Uint8Array(await r.arrayBuffer());"
                    "if(buf.length<5 || buf[0]!==0x25 || buf[1]!==0x50 || buf[2]!==0x44 || buf[3]!==0x46)"
                    " return {ok:false,reason:'not_pdf',size:buf.length};"
                    "let bin=''; const step=0x8000;"
                    "for(let i=0;i<buf.length;i+=step){bin+=String.fromCharCode(...buf.subarray(i,i+step));}"
                    "return {ok:true,b64:btoa(bin),size:buf.length};})()"
                )
                dl = _opencli_eval(opencli_bin, js_dl, timeout=90)
                if not dl.get("ok"):
                    continue
                data = base64.b64decode(dl["b64"])
                base_name = sanitize_filename(txt or f"{folder_name}_{idx}")
                if base_name.lower() in ("pdf", "下載", "檔案下載"):
                    base_name = f"{folder_name}_{idx:02d}"
                if not base_name.lower().endswith(".pdf"):
                    base_name += ".pdf"
                dest = out_dir / base_name
                if dest.exists():
                    dest = out_dir / f"{dest.stem}_{idx:02d}.pdf"
                dest.write_bytes(data)
                kb = round(len(data) / 1024, 1)
                console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                downloaded.append({"source": folder_name, "file": str(dest), "size_kb": kb})
            except Exception as e:
                console.print(f"  [yellow]略過[/yellow] {txt[:30]}: {e}")
    return downloaded


# ---------------------------------------------------------------------
# 4. 雙語詞彙整合：高公局全部分頁 ＋ 臺灣港務（純 HTTP）
# ---------------------------------------------------------------------
def fetch_glossaries() -> dict[str, Any]:
    out_dir = OUT_ROOT / "03_雙語詞彙庫"
    out_dir.mkdir(parents=True, exist_ok=True)
    all_entries: list[dict[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    # 4a. 臺灣港務雙語詞彙
    console.print("[cyan]▶ 抓取臺灣港務公司雙語詞彙表...[/cyan]")
    try:
        html = http_get_text("https://www.twport.com.tw/WebInfo/Articles?a=206")
        soup = BeautifulSoup(html, "html.parser")
        cnt = 0
        for tr in soup.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cells) >= 3 and cells[1] and cells[2]:
                key = (cells[1], cells[2])
                if key not in seen_pairs:
                    seen_pairs.add(key)
                    all_entries.append({"agency": "臺灣港務公司", "category": cells[0], "zh": cells[1], "en": cells[2]})
                    cnt += 1
        console.print(f"  [green]✓[/green] 臺灣港務：{cnt} 筆")
    except Exception as e:
        console.print(f"  [red]✗[/red] 臺灣港務失敗: {e}")

    # 4b. 高公局雙語詞彙（遍歷所有頁碼）
    console.print("[cyan]▶ 抓取高速公路局雙語詞彙表（全分頁）...[/cyan]")
    fw_cnt = 0
    for page_idx in range(1, 200):
        try:
            url = f"https://www.freeway.gov.tw/Glossary.aspx?i={page_idx}"
            html = http_get_text(url)
            soup = BeautifulSoup(html, "html.parser")
            page_new = 0
            for tr in soup.find_all("tr"):
                cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
                if len(cells) == 2 and cells[0] and cells[1] and cells[0] != "中文詞彙":
                    if len(cells[0]) < 80 and len(cells[1]) < 150:
                        key = (cells[0], cells[1])
                        if key not in seen_pairs:
                            seen_pairs.add(key)
                            all_entries.append({"agency": "交通部高速公路局", "category": "國道與交通工程", "zh": cells[0], "en": cells[1]})
                            page_new += 1
                            fw_cnt += 1
            if page_new == 0:
                break
            time.sleep(0.15)
        except Exception as e:
            console.print(f"  [yellow]第 {page_idx} 頁結束: {e}[/yellow]")
            break
    console.print(f"  [green]✓[/green] 高公局：{fw_cnt} 筆")

    # 寫出 JSON 與 Markdown
    json_path = out_dir / "glossaries_batch1.json"
    json_path.write_text(
        json.dumps({"fetched_at": datetime.now().isoformat(), "total": len(all_entries), "items": all_entries}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    md_lines = [
        "# 交通部跨機關專業雙語詞彙對照語料（第一批）",
        "",
        f"> 收錄筆數：{len(all_entries):,} 筆｜更新日期：{datetime.now().strftime('%Y-%m-%d')}",
        "",
        "| 機關 | 分類 | 中文術語 | 英文對照 |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for e in all_entries:
        zh = e["zh"].replace("|", "｜")
        en = e["en"].replace("|", "/")
        md_lines.append(f"| {e['agency']} | {e['category']} | {zh} | {en} |")
    md_path = out_dir / "glossaries_batch1.md"
    md_path.write_text("\n".join(md_lines), encoding="utf-8")

    return {"total_terms": len(all_entries), "json": str(json_path), "md": str(md_path)}


def main() -> None:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    pdfs = []
    pdfs.extend(fetch_motcmpb_yacht_exams())
    pdfs.extend(fetch_taiwan_ebooks())
    pdfs.extend(fetch_opencli_exam_banks())
    gloss = fetch_glossaries()

    table = Table(title="第一批多元語料抓取成果總結", header_style="bold cyan")
    table.add_column("類別", style="bold")
    table.add_column("結果", justify="right", style="green")
    table.add_row("下載 PDF 總數", f"{len(pdfs)} 份")
    table.add_row("PDF 總容量", f"{round(sum(x['size_kb'] for x in pdfs) / 1024, 2)} MB")
    table.add_row("雙語專業詞彙數", f"{gloss['total_terms']:,} 筆")
    table.add_row("存放路徑", str(OUT_ROOT))
    table.add_row("耗時", f"{round(time.time() - t0, 1)}s")
    console.print(table)


if __name__ == "__main__":
    main()
