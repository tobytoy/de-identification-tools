#!/usr/bin/env python3
"""
透過 opencli 攔截 TAIC 原生 dataset.search XHR 回應，
10 秒內完整取得全部「修改中」資料集的 pid(UUID)、識別碼、機關、名稱、精確退回原因 (notes)，
並區分出「無法複製／擷取文字（編碼異常／掃描檔）」清單。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

OC = "/home/toby/.nvm/versions/node/v24.18.0/bin/opencli"
OUT_JSON = Path("/home/toby/projects/Github/de-identification-tools/TMP/編碼問題/taic_rejected_inventory.json")
OUT_MD = Path("/home/toby/projects/Github/de-identification-tools/TMP/編碼問題/TAIC_無法複製文字異常PDF盤點報告.md")


def oeval(js: str, timeout: int = 90) -> dict:
    r = subprocess.run([OC, "browser", "default", "eval", js], capture_output=True, text=True, timeout=timeout)
    out = r.stdout
    s, e = out.find("{"), out.rfind("}")
    if s < 0 or e <= s:
        raise RuntimeError(f"opencli eval failed: {out[:300]} {r.stderr[:200]}")
    return json.loads(out[s : e + 1])


def main() -> None:
    res = oeval(
        r"""(async()=>{
          const allRecords = [];
          const seen = new Set();
          const origOpen = XMLHttpRequest.prototype.open;
          const origSend = XMLHttpRequest.prototype.send;
          XMLHttpRequest.prototype.open = function(m, u) { this.__u = u; return origOpen.apply(this, arguments); };
          XMLHttpRequest.prototype.send = function(body) {
            this.addEventListener("load", () => {
              if (this.__u && this.__u.includes("dataset.search")) {
                try {
                  const j = JSON.parse(this.responseText);
                  const recs = (j.payload && j.payload.records) || [];
                  for (const rec of recs) {
                    if (!seen.has(rec.pid)) {
                      seen.add(rec.pid);
                      allRecords.push({
                        pid: rec.pid,
                        name: rec.name,
                        title: rec.title,
                        org_name: rec.org_name,
                        sub_org_name: rec.sub_org_name,
                        status: rec.status,
                        notes: rec.notes || "",
                        modified_time: rec.modified_time || rec.updated_at || "",
                        file_count: rec.file_count || rec.resource_count || 0,
                        token_count: rec.token_count || rec.tokens || 0,
                      });
                    }
                  }
                } catch(e) {}
              }
            });
            return origSend.apply(this, arguments);
          };

          // 點擊搜尋抓第 1 頁
          const searchBtn = [...document.querySelectorAll("button")].find(b => b.innerText.trim() === "搜尋");
          if (searchBtn) searchBtn.click();
          await new Promise(r => setTimeout(r, 1500));

          const pages = [...document.querySelectorAll(".el-pager li")].map(li => parseInt(li.innerText.trim(), 10)).filter(n => !isNaN(n));
          const maxPage = pages.length ? Math.max(...pages) : 1;
          for (let p = 2; p <= maxPage; p++) {
            const li = [...document.querySelectorAll(".el-pager li")].find(el => el.innerText.trim() === String(p));
            if (li) {
              li.click();
              await new Promise(r => setTimeout(r, 1200));
            }
          }

          XMLHttpRequest.prototype.open = origOpen;
          XMLHttpRequest.prototype.send = origSend;
          return {maxPage, count: allRecords.length, items: allRecords};
        })()""",
        timeout=90,
    )

    items = res["items"]
    kw = ["可複製", "擷取", "掃描", "圖片", "亂碼", "影印", "OCR", "無法選取", "純圖"]
    for rec in items:
        notes = rec.get("notes") or ""
        rec["is_text_copy_issue"] = any(k in notes for k in kw)
        rec["is_yearbook"] = "交通年鑑" in (rec.get("title") or "")

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"total": len(items), "items": items}, ensure_ascii=False, indent=2), encoding="utf-8")

    yb_issues = [r for r in items if r["is_yearbook"] and r["is_text_copy_issue"]]
    other_issues = [r for r in items if (not r["is_yearbook"]) and r["is_text_copy_issue"]]
    other_reasons = [r for r in items if not r["is_text_copy_issue"]]

    print(f"=== 盤點完成！總計 {len(items)} 筆修改中 ===")
    print(f"  1. 交通年鑑（無法複製文字）：{len(yb_issues)} 冊")
    print(f"  2. 其他資料集（無法複製文字）：{len(other_issues)} 筆")
    print(f"  3. 其他退回原因（非編碼／掃描問題）：{len(other_reasons)} 筆")

    print("\n--- 交通年鑑（無法複製文字）---")
    for r in yb_issues:
        print(f"  {r['name']} | {r['title']} | pid={r['pid']}")

    print("\n--- 其他資料集（無法複製文字）---")
    for r in other_issues:
        print(f"  {r['name']} | {r['sub_org_name'] or r['org_name']} | {r['title']} | pid={r['pid']} | {r['notes'][:55]}")

    # 輸出精簡 Markdown 報告
    md = [
        "# TAIC 後臺「無法複製文字／編碼異常 PDF」完整盤點報告",
        "",
        f"- **修改中資料集總數**：{len(items)} 筆",
        f"- **同類問題（無法複製／擷取文字）合計**：**{len(yb_issues) + len(other_issues)} 筆**（其中交通年鑑 **{len(yb_issues)} 冊**、其他機關出版品／報告 **{len(other_issues)} 筆**）",
        f"- **非此類問題（其他退回原因）**：{len(other_reasons)} 筆",
        "",
        "## 一、交通年鑑（無法複製文字，待修復）",
        "| 識別碼 | 資料集名稱 | UUID (`pid`) | 退回原因 |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for r in yb_issues:
        md.append(f"| `{r['name']}` | {r['title']} | `{r['pid']}` | {r['notes']} |")

    md += [
        "",
        "## 二、其他機關資料集（無法複製文字／掃描檔，待修復）",
        "| 識別碼 | 機關 | 資料集名稱 | UUID (`pid`) | 退回原因 |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for r in other_issues:
        agency = r["sub_org_name"] or r["org_name"]
        md.append(f"| `{r['name']}` | {agency} | {r['title']} | `{r['pid']}` | {r['notes']} |")

    md += [
        "",
        "## 三、其他原因退回（非編碼／掃描問題，本次不下載）",
        "| 識別碼 | 機關 | 資料集名稱 | 退回原因 |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for r in other_reasons:
        agency = r["sub_org_name"] or r["org_name"]
        md.append(f"| `{r['name']}` | {agency} | {r['title']} | {r['notes'][:80]} |")

    OUT_MD.write_text("\n".join(md), encoding="utf-8")
    print(f"\n報告已寫入：{OUT_MD}")


if __name__ == "__main__":
    main()
