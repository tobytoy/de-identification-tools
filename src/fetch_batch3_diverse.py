#!/usr/bin/env python3
"""
第三批高多樣性官方語料抓取工具（企業治理、淨零永續、ESG 年報）：
  1. 中華郵政 2021～2025 永續報告書（中文完整版／章節 PDF）
  2. 臺灣港務公司 歷年中文版 ESG 永續報告書 ＋ 港務電子報 ＋ 淨零轉型特輯報導

輸出路徑：datas/01_raw/多元語料擴充_第三批/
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
OUT_ROOT = ROOT_DIR / "datas" / "01_raw" / "多元語料擴充_第三批"

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

console = Console()


def http_get_bytes(url: str, timeout: int = 90) -> bytes:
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
# 1. 中華郵政 2021～2025 永續報告書（每年度優先抓最大檔／完整報告書，避免重複章節）
# ---------------------------------------------------------------------
def fetch_post_esg() -> list[dict[str, Any]]:
    out_dir = OUT_ROOT / "01_中華郵政_永續報告書"
    out_dir.mkdir(parents=True, exist_ok=True)
    years = [
        ("2025", "https://www.post.gov.tw/post/internet/Group/index.jsp?ID=1788760699981"),
        ("2024", "https://www.post.gov.tw/post/internet/Group/index.jsp?ID=1754964509563"),
        ("2023", "https://www.post.gov.tw/post/internet/Group/index.jsp?ID=1721612543531"),
        ("2022", "https://www.post.gov.tw/post/internet/Group/index.jsp?ID=1692156376487"),
        ("2021", "https://www.post.gov.tw/post/internet/Group/index.jsp?ID=1660186891255"),
    ]

    console.print("[cyan]▶ 抓取中華郵政 2021～2025 永續報告書 PDF...[/cyan]")
    downloaded = []
    for yr, url in years:
        try:
            html = http_get_text(url)
            soup = BeautifulSoup(html, "html.parser")
            pdf_links = []
            seen = set()
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "FileCenter" in href and ".pdf" in href.lower():
                    full = urllib.parse.urljoin("https://www.post.gov.tw", href)
                    if full in seen:
                        continue
                    seen.add(full)
                    label = a.get("title") or a.get_text(" ", strip=True)
                    pdf_links.append((label, full))

            # 中華郵政頁面第一個 PDF 通常是「完整報告書」（或抓前 2 個避免抓重複拆分章節）
            console.print(f"  {yr} 年共找到 {len(pdf_links)} 個 PDF，下載完整版報告書...")
            for idx, (label, full) in enumerate(pdf_links[:2], 1):
                fname = sanitize_filename(f"中華郵政_{yr}永續報告書_{idx:02d}_{label}")
                if not fname.lower().endswith(".pdf"):
                    fname += ".pdf"
                dest = out_dir / fname
                if dest.exists() and dest.stat().st_size > 1000:
                    downloaded.append({"source": "中華郵政ESG", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
                    continue
                data = http_get_bytes(full, timeout=90)
                if save_pdf_bytes(dest, data):
                    kb = round(len(data) / 1024, 1)
                    console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                    downloaded.append({"source": "中華郵政ESG", "file": str(dest), "size_kb": kb})
            time.sleep(0.2)
        except Exception as e:
            console.print(f"  [yellow]略過 {yr}: {e}[/yellow]")
    return downloaded


# ---------------------------------------------------------------------
# 2. 臺灣港務公司 ESG 永續報告書（僅抓中文版）＋ 港務電子報 ＋ 淨零轉型特輯
# ---------------------------------------------------------------------
def fetch_twport_esg() -> list[dict[str, Any]]:
    out_dir = OUT_ROOT / "02_臺灣港務_ESG永續報告書與專刊"
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = [
        ("ESG永續報告書", "https://www.twport.com.tw/esg/download/Articles?a=3105"),
        ("港務電子報", "https://www.twport.com.tw/esg/download/Articles?a=3561"),
        ("淨零轉型特輯", "https://www.twport.com.tw/esg/download/Articles?a=4495"),
    ]

    console.print("[cyan]▶ 抓取臺灣港務公司歷年中文版 ESG 永續報告書與專刊...[/cyan]")
    downloaded = []
    seen_dl: set[str] = set()

    for sec_name, url in pages:
        try:
            html = http_get_text(url)
            soup = BeautifulSoup(html, "html.parser")
            idx = 0
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "/fapi/AttFile" not in href and ".pdf" not in href.lower():
                    continue
                txt = a.get_text(" ", strip=True) or a.get("title", "")
                if "英文版" in txt or "English" in txt:
                    continue
                full = urllib.parse.urljoin("https://www.twport.com.tw", href)
                if full in seen_dl:
                    continue
                seen_dl.add(full)
                idx += 1
                m_id = re.search(r"id=(\d+)", full)
                fid = m_id.group(1) if m_id else str(idx)
                fname = sanitize_filename(f"臺灣港務_{sec_name}_{fid}") + ".pdf"
                dest = out_dir / fname
                if dest.exists() and dest.stat().st_size > 1000:
                    downloaded.append({"source": "臺灣港務ESG", "file": str(dest), "size_kb": round(dest.stat().st_size / 1024, 1)})
                    continue
                try:
                    data = http_get_bytes(full, timeout=90)
                    if save_pdf_bytes(dest, data):
                        kb = round(len(data) / 1024, 1)
                        console.print(f"  [green]✓[/green] {dest.name} ({kb} KB)")
                        downloaded.append({"source": "臺灣港務ESG", "file": str(dest), "size_kb": kb})
                except Exception as e:
                    console.print(f"  [yellow]略過 {fname}: {e}[/yellow]")
            time.sleep(0.2)
        except Exception as e:
            console.print(f"  [yellow]略過專區 {sec_name}: {e}[/yellow]")
    return downloaded


def main() -> None:
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    pdfs = []
    pdfs.extend(fetch_post_esg())
    pdfs.extend(fetch_twport_esg())

    table = Table(title="第三批多元語料抓取成果總結", header_style="bold cyan")
    table.add_column("類別", style="bold")
    table.add_column("結果", justify="right", style="green")
    table.add_row("下載 PDF 總數", f"{len(pdfs)} 份")
    table.add_row("PDF 總容量", f"{round(sum(x['size_kb'] for x in pdfs) / 1024, 2)} MB")
    table.add_row("存放路徑", str(OUT_ROOT))
    table.add_row("耗時", f"{round(time.time() - t0, 1)}s")
    console.print(table)


if __name__ == "__main__":
    main()
