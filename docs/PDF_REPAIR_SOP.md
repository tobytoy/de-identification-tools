# PDF 編碼異常體檢與修復標準作業程序（SOP）

本文件規範本專案收到政府公開報告、交通年鑑或外部 PDF 語料時的 **前置體檢分流 → 修復執行 → 全域 CID 對照表維護 → 雙引擎驗收 Gate → Git 版控** 完整流程，避免誤判假正常 PDF、浪費算力盲跑 OCR，或汙染共享對照表。

---

## 一、全流程架構

```text
[Stage 0 收件隔離] datas/01_raw/<專案或來源>/（原始檔永不覆寫、不上 Git）
        │
        ▼
[Stage 1 一鍵前置體檢] python src/pdf_triage.py <目標資料夾>
        ├── Type A｜正常可複製文字 ────────→ 跳過修復，直接進入去識別化 / 上傳
        ├── Type B｜缺/殘缺 /ToUnicode ────→ 原生 /ToUnicode 修復（優先！秒級、無損）
        ├── Type C｜中文已轉向量外框 ───────→ 轉送雙層 OCR（避免假正常漏網）
        └── Type D｜純掃描圖片（0 字元）────→ 轉送雙層 OCR（120 DPI + PP-OCRv5）
        │
        ▼
[Stage 2 修復執行與維護 CID 表] assets/tounicode_cid_map.json（跨案件共享、可上 Git）
        │
        ▼
[Stage 3 雙引擎 QA 驗收 Gate] PyMuPDF + pypdf + 亂碼率 + 中文密度 + 抽頁複製
        │
        ▼
[Stage 4 串接去識別化與版控] main.py → datas/03_processed/；僅程式碼與 CID 表進 Git
```

---

## 二、Stage 0：收件與目錄隔離

1. 所有原始 PDF 一律置於 `datas/01_raw/<來源名稱>/`，**禁止原地覆寫原始檔**。
2. 所有修復中／驗收測試檔案置於 `datas/02_interim/` 或 `TMP/`，皆受 `.gitignore` 保護不進版控。
3. 執行環境一律使用專案指定之 Conda 環境（`conda activate toby`）。

---

## 三、Stage 1：自動化前置體檢與 4 類分流規則

收到任何新批次 PDF 後，第一步先執行體檢工具：

```bash
python src/pdf_triage.py <PDF檔案或資料夾> --output TMP/triage_report.json
```

工具會掃描每份 PDF 的字數、CJK 中文密度、亂碼字元（`WEIRD_RE`）、影像頁數與 Type0 字型 `/ToUnicode` 狀態，自動判定為以下 4 類：

| 類型 | 自動化判定條件 | 典型來源案例 | 建議處置 |
| :--- | :--- | :--- | :--- |
| **Type A｜正常可複製** | 非 Type B/C/D；平均每頁中文 ≥ 20 字且亂碼率 < 0.5% | 109 年度交通年鑑、現代 Word 匯出 PDF | **不需修復**，直接合併或進入去識別化 |
| **Type B｜缺／殘缺 `/ToUnicode`** | 含 Type0 `Identity-H/V` 內嵌字型，且無 `/ToUnicode`、或既有 CMap 中文對照 < 20 字且出現亂碼（含僅保留 ASCII 數字之殘缺表） | 89–99 年度交通年鑑（Ghostscript 內嵌新細明體／標楷體／細明體） | **優先走原生 `/ToUnicode` 修復**（速度較 OCR 快 ~50 倍、100% 保留原版面與圖表） |
| **Type C｜中文外框化（假正常陷阱）** | 亂碼率低且有部分可擷取字元，但 **CJK 中文占比 < 15%** 或 **平均每頁中文 < 20 字**（常見於 `CIDFont+F*` 僅保留英數字、中文轉成向量路徑／圖片） | 淡江大橋環差報告（`00002807`）、工程研討會書冊（`00002810`） | 原生修復無法救回已外框化之中文，**須轉送雙層 OCR** |
| **Type D｜純掃描圖片** | 全檔可擷取字數 < 20 字（或平均每頁 < 10 字）且頁面含內嵌點陣圖（`get_images() > 0`） | 紙本掃描專書、工程輯要、生態監測報告 | **直接走 120 DPI 雙層 OCR** |

> **註**：若同一資料夾同時混雜多種異常（例如部分 Type B、部分 Type D），以各檔判定結果分流處理。

---

## 四、Stage 2：修復執行與「全域 CID 對照表」維護規範

### 4.1 Type B：原生 `/ToUnicode` 修復

```bash
python src/pdf_tounicode_repair.py <輸入資料夾> <輸出合併PDF路徑> assets/tounicode_cid_map.json
```

**工作原理**：
- 不重繪底圖、不跑逐頁版面偵測。
- 提取內嵌 TrueType 字型（`FontFile2`），以 `fontTools` 補上臨時 `cmap_format_4` 交由 FreeType 光柵化「尚未在全域表中的 CID」，送 `RapidOCR PP-OCRv5 Mobile`（`use_det=False` 單字辨識）建立 `CID → Unicode` 對照，再將標準 `/ToUnicode` CMap 直接寫回原 PDF 物件並無損合併。

### 4.2 全域 CID 對照表（`assets/tounicode_cid_map.json`）防汙染 4 條鐵則

1. **禁止寫入空輪廓**：子集字型中未實際嵌入的字形（`bbox` 寬或高 `<= 0`）直接跳過，**嚴禁寫入空白 `" "` 汙染全域表**。
2. **橫直排同源正規化**：字型鍵名一律去除子集前綴（`ABCDEF+`）與 `-Identity-H`／`-Identity-V` 後綴，確保橫排與直排物件共享快取且互不覆蓋。
3. **泛型子集以 TrueType 指紋隔離**：遇到 `CIDFont+F1` 等無實名子集，一律改用 TrueType 檔頭指紋 `TT_{numGlyphs}_{upm}_{created}_{modified}` 作為鍵，避免不同字型 CID 碰撞。
4. **覆寫僅保留純 ASCII**：解析既有殘缺 `/ToUnicode` 時，僅保留 `0x20–0x7E` 有效 ASCII（避免保留 Ghostscript 誤塞的單一異常漢字）。

### 4.3 對照表滾動更新上 Git

每次修復新批次若有新增 CID，上傳 GitHub 前請快速檢查 diff 確認無空白或異常值：

```bash
git diff assets/tounicode_cid_map.json | head -n 40
git add assets/tounicode_cid_map.json
git commit -m "chore(assets): update global ToUnicode CID map (+N CIDs)"
```

### 4.4 Type C / D：雙層 OCR 修復原則

- 僅針對 Type C（中文外框化）與 Type D（純掃描圖）執行。
- 建議參數：`RapidOCR PP-OCRv5 Mobile`（繁體中文準確率優於 v4）、120 DPI 渲染、底圖 JPEG Quality 75 壓縮 + 透明可搜尋文字層（可兼顧檔案體積與清晰度）。

---

## 五、Stage 3：雙引擎 QA 驗收 Gate（5 項必檢）

所有修復完成之 PDF 在上傳 TAIC 或進入訓練語料前，**必須全數通過以下 5 關**（`pdf_tounicode_repair.py` 會自動產出同名 `.verify.json`）：

1. **雙引擎字數一致**：同時以 `PyMuPDF` 與 `pypdf` 擷取全文，兩者字數差異須 **< 5%**（避免單一解析器相容性問題）。
2. **異常亂碼率門檻**：`WEIRD_RE` 占總字數比例須 **< 0.2%**（原生修復目標 < 0.1%，雙層 OCR 目標 0%）。
3. **中文有效密度門檻**：修復後平均每頁中文字數須明顯回升且符合文件類型預期（若仍 < 20 字／頁，代表實為 Type C 外框化，需改跑 OCR）。
4. **人工抽頁複製驗證**：至少抽檢 **封面／目錄、含標楷體標題頁、含表格與數字頁** 各 1 頁，實際 `Ctrl+C / Ctrl+V` 貼至純文字編輯器確認無漏字、無亂碼、數字完整。
5. **檔案體積與頁數核對**：確認合併後總頁數等於所有來源 PDF 頁數總和；原生修復版體積應接近原始檔總和，無異常暴增。

---

## 六、Stage 4：串接去識別化與 Git 版控分工

| 類別 | 路徑 | 是否上 GitHub | 說明 |
| :--- | :--- | :---: | :--- |
| 體檢／修復工具 | `src/pdf_triage.py`、`src/pdf_tounicode_repair.py` | ✅ 是 | 核心處理程式 |
| 作業標準文件 | `docs/PDF_REPAIR_SOP.md` | ✅ 是 | 本 SOP 文件 |
| 全域 CID 對照表 | `assets/tounicode_cid_map.json` | ✅ 是 | 僅含字型編號→單字（零個資、~168 KB），已設 `.gitignore` 白名單 |
| 單元測試 | `tests/` | ✅ 是 | CI 自動化驗證 |
| 原始／中繼／成品 PDF 與 log | `datas/`、`TMP/`、`logs/` | ❌ 否 | 嚴格隔離於本地，避免大檔與個資外洩 |

修復驗收通過之 PDF，依序送入 `main.py` 執行個資去識別化與語料切分，最終產出至 `datas/03_processed/`。
