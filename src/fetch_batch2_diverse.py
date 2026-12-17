#!/usr/bin/env python3
"""
第二批高多樣性官方語料抓取工具（純 HTTP、零 WAF、高密度長文）：
  1. 168 交通安全入口網：道安年報、防禦駕駛手冊、K-12（國小／國中／高中）教案與教學指引 PDF
  2. 交通部本部出版品與政策白皮書（id=80、id=781）：交通科技產業政策白皮書、自駕車／智慧運輸等出版專書 PDF

輸出路徑：datas/01_raw/多元語料擴充_第二批/
"""
from __future__ import annotations

import re
import ssl
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from rich.console import Console
from rich.table import Table

ROOT_DIR = Path(__file__).resolve().parent.parent
OUT_ROOT = ROOT_DIR / "datas" / "01_raw" / "多元語料擴充_第二批"

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

console = Console()


def http_get_bytes(url: str, timeout: int = 45) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    safe_path = urllib.parse.quote(parsed.path, safe="/:@!$&'()*+,;=-._~%")
    safe_query = urllib.parse.quote(parsed.query, safe="=&/:@!$'()*+,;=-._~%")
    safe_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, safe_path, safe_query, parsed.fragment))
    req = urllib.request.Request(safe_url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        return resp.read()


def http_get_text(url: str, timeout: int = 20) -> str:
    return http_get_bytes(url, timeout=timeout).decode("utf-8", errors="ignore")


def sanitize_filename(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")
    return name[:100] or "file"


def save_pdf_bytes(dest: Path, data: bytes) -> bool:
    if not data or not data[:5].startswith(b"%PDF"):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return True


# ---------------------------------------------------------------------
# 1. 168 交通安全入口網：出版品、一般教材、國中教材、國小教材
# ---------------------------------------------------------------------
def fetch_168_handbooks() -> list[dict[str, Any]]:
    out_dir = OUT_ROOT / "01_168道安年報與K12教案手冊"
    out_dir.mkdir(parents=True, exist_ok=True)
    sections = [
        "https://168.motc.gov.tw/theme/publish",
        "https://168.motc.gov.tw/theme/teach",
        "https://168.motc.gov.tw/theme/teach_sch_1",
        "https://168.motc.gov.tw/theme/teach_sch_2",
    ]

    console.print("[cyan]▶ 掃描 168 交通安全入口網 4 大教材與出版品專區...[/cyan]")
    post_urls: list[tuple[str, str]] = []
    seen_post_ids: set[str] = set()

    for sec in sections:
        try:
            html = http_get_text(sec)
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"]
                m = re.search(r"/post/(\d+)", href)
                if not m:
                    continue
                pid = m.group(1)
                if pid in seen_post_ids:
                    continue
                seen_post_ids.add(pid)
                title = a.get_text(" ", strip=True)
                post_urls.append((title, urllib.parse.urljoin("https://168.motc.gov.tw", href)))
        except Exception as e:
            console.print(f"  [yellow]略過專區 {sec}: {e}[/yellow]")

    console.print(f"  共找到 [bold]{len(post_urls)}[/bold] 篇獨立教材／年報文章，開始下載附件 PDF...")
    downloaded = []
    seen_dl: set[str] = set()

    for title, post_url in post_urls:
        try:
            phtml = http_get_text(post_url)
            psoup = BeautifulSoup(phtml, "html.parser")
            for a in psoup.find_all("a", href=True):
                href = a["href"]
                if "/PostDownLoad/" not in href:
                    continue
                full_dl = urllib.parse.urljoin("https://168.motc.gov.tw", href)
                if full_dl in seen_dl:
                    continue
                seen_dl.add(full_dl)

                link_txt = a.get_text(strip=True) or title
                if link_txt.lower().endswith((".zip", ".mp4", ".pptx", ".ppt", ".docx", ".xlsx")):
                    continue
                fname = sanitize_filename(link_txt)
                if not fname.lower().endswith(".pdf"):
                    fname += ".pdf"
                dest = out_dir / fname
                if dest.exists() and dest.stat().st_size > 1000:
                    downloaded.append({"source": "168道安網", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
                    continue

                data = http_get_bytes(full_dl, timeout=60)
                if save_pdf_bytes(dest, data):
                    kb = round(len(data) / 1024, 1)
                    console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                    downloaded.append({"source": "168道安網", "file": str(dest), "size_kb": kb})
            time.sleep(0.1)
        except Exception as e:
            console.print(f"  [yellow]略過[/yellow] {title[:30]}: {e}")
    return downloaded


# ---------------------------------------------------------------------
# 2. 交通部本部出版品與政策白皮書（id=80、id=781）
# ---------------------------------------------------------------------
def fetch_motc_publications() -> list[dict[str, Any]]:
    out_dir = OUT_ROOT / "02_交通部政策白皮書與出版刊物"
    out_dir.mkdir(parents=True, exist_ok=True)
    list_urls = [
        "https://www.motc.gov.tw/ch/app/publication_list/list?id=80",
        "https://www.motc.gov.tw/ch/app/publication_list/list?id=781",
    ]

    console.print("[cyan]▶ 掃描交通部本部出版品與政策白皮書...[/cyan]")
    downloaded = []
    seen_dl: set[str] = set()
    view_urls: list[tuple[str, str]] = []

    for lurl in list_urls:
        try:
            html = http_get_text(lurl)
            soup = BeautifulSoup(html, "html.parser")
            for a in soup.find_all("a", href=True):
                href = a["href"]
                txt = a.get_text(" ", strip=True)
                full = urllib.parse.urljoin("https://www.motc.gov.tw", href)
                if "/ch/app/data/doc" in href:
                    if full in seen_dl:
                        continue
                    seen_dl.add(full)
                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(full).query)
                    raw_title = (qs.get("title") or [txt])[0]
                    fname = sanitize_filename(raw_title)
                    if not fname.lower().endswith(".pdf"):
                        fname += ".pdf"
                    dest = out_dir / fname
                    if dest.exists() and dest.stat().st_size > 1000:
                        downloaded.append({"source": "交通部出版品", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
                        continue
                    try:
                        data = http_get_bytes(full, timeout=60)
                        if save_pdf_bytes(dest, data):
                            kb = round(len(data) / 1024, 1)
                            console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                            downloaded.append({"source": "交通部出版品", "file": str(dest), "size_kb": kb})
                    except Exception as e:
                        console.print(f"  [yellow]略過[/yellow] {fname[:30]}: {e}")
                elif "/ch/app/publication_list/view" in href:
                    view_urls.append((txt, full))
        except Exception as e:
            console.print(f"  [yellow]略過列表 {lurl}: {e}[/yellow]")

    # 進入詳情頁抓附件 PDF
    console.print(f"  深入 {len(view_urls)} 篇出版品詳情頁抓取附件 PDF...")
    for title, vurl in view_urls:
        try:
            vhtml = http_get_text(vurl)
            vsoup = BeautifulSoup(vhtml, "html.parser")
            for a in vsoup.find_all("a", href=True):
                href = a["href"]
                if "/ch/app/data/doc" not in href and ".pdf" not in href.lower():
                    continue
                full = urllib.parse.urljoin("https://www.motc.gov.tw", href)
                if full in seen_dl:
                    continue
                seen_dl.add(full)
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(full).query)
                raw_title = (qs.get("title") or [a.get_text(strip=True) or title])[0]
                fname = sanitize_filename(raw_title)
                if not fname.lower().endswith(".pdf"):
                    fname += ".pdf"
                dest = out_dir / fname
                if dest.exists() and dest.stat().st_size > 1000:
                    downloaded.append({"source": "交通部出版品", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
                    continue
                data = http_get_bytes(full, timeout=60)
                if save_pdf_bytes(dest, data):
                    kb = round(len(data) / 1024, 1)
                    console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                    downloaded.append({"source": "交通部出版品", "file": str(dest), "size_kb": kb})
            time.sleep(0.1)
        except Exception as e:
            console.print(f"  [yellow]略過詳情頁[/yellow] {title[:30]}: {e}")
    return downloaded


def main() -> None:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    pdfs = []
    pdfs.extend(fetch_168_handbooks())
    pdfs.extend(fetch_motc_publications())

    table = Table(title="第二批多元語料抓取成果總結", header_style="bold cyan")
    table.add_column("類別", style="bold")
    table.add_column("結果", justify="right", style="green")
    table.add_row("下載 PDF 總數", f"{len(pdfs)} 份")
    table.add_row("PDF 總容量", f"{round(sum(x['size_kb'] for x in pdfs) / 1024, 2)} MB")
    table.add_row("存放路徑", str(OUT_ROOT))
    table.add_row("耗時", f"{round(time.time() - t0, 1)}s")
    console.print(table)


if __name__ == "__main__":
    main()
