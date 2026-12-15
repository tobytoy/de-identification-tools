# de-identification-tools

臺灣公部門與繁體中文 AI 訓練語料 **去識別化、PDF 處理與 Token 品質稽核工具組**。  
本倉庫**僅收錄程式碼、Hydra 設定檔與規範文件**，原始語料（`datas/`）與執行日誌（`logs/`）均由 `.gitignore` 嚴格隔離，不納入版控。

---

## 專案結構

```text
de-identification-tools/
├── main.py                         # 唯一統一進入點（Hydra 參數管理 + Rich 終端/檔案雙輸出）
├── configs/                        # Hydra YAML 模組化設定檔
│   ├── config.yaml                 # 主設定（defaults、logging、Hydra run dir -> logs/）
│   ├── paths/default.yaml          # 四層資料路徑與 logs/ 路徑定義
│   ├── dataset/motc_case2.yaml     # 資料集設定（主權AI訓練語料_案由二）
│   ├── engine/
│   │   ├── native.yaml             # 框架一：純 Python 原生規則引擎參數
│   │   └── presidio.yaml           # 框架二：Microsoft Presidio 引擎參數
│   └── task/
│       ├── audit.yaml              # PDF 品質與 Token 稽核
│       ├── pdf_deidentify.yaml     # 單檔／批次 PDF 去識別化
│       ├── text_deidentify.yaml    # 單檔／批次文字與 Markdown 去識別化
│       └── corpus_pipeline.yaml    # 四大語料合併清洗、去識別化與 PDF 渲染
├── src/
│   ├── logger.py                   # Rich 彩色終端＋純文字 UTF-8 檔案雙輸出日誌系統
│   ├── pii_native.py               # 框架一：純 Python 語境規則式＋HMAC-SHA256 一致性合成引擎
│   ├── pii_presidio.py             # 框架二：Microsoft Presidio 臺灣客製化 Recognizers
│   ├── pdf_deidentify.py           # PyMuPDF 原始 PDF 直接去識別化（redact / clean-text）
│   ├── pdf_audit.py                # PyMuPDF＋tiktoken（cl100k_base / o200k_base）Token 稽核
│   └── corpus_pipeline.py          # 批次語料清洗、去識別化與 Playwright 無亂碼 PDF 渲染管線
├── datas/                          # 【不入 Git】四層資料隔離目錄
│   ├── 01_raw/                     # 原始資料（唯讀不改）
│   ├── 02_interim/                 # 中繼處理資料
│   ├── 03_processed/               # 最終去識別化產物（cleaned_md / redacted_pdf / rendered_pdf）
│   └── 04_reports/                 # 稽核報表與處理統計（不含任何真實個資）
├── logs/                           # 【不入 Git】每次執行的 run.log 與 .hydra/ 參數快照
├── docs/
│   └── SPEC_輸出與清洗規範.md
├── requirements.txt
└── .gitignore
```

---

## 環境設定（conda `toby`）

```bash
conda activate toby
pip install -r requirements.txt
# 若需使用 corpus_pipeline 渲染 PDF：
playwright install chromium
```

---

## 快速使用（單一入口 `main.py`）

每次執行都會同步輸出：
1. **Terminal**：Rich 彩色進度條、表格與日誌。
2. **Log 檔**：純文字 UTF-8 留存於 `logs/<task>/<YYYY-MM-DD_HH-MM-SS>/run.log`，並由 Hydra 自動備份當次完整參數至同目錄 `.hydra/config.yaml`。

### 1. 文字去識別化（內建範例測試 / 單檔 / 資料夾）
```bash
# 範例測試（原生引擎 vs Presidio 引擎）
python main.py task=text_deidentify task.demo=true engine=native
python main.py task=text_deidentify task.demo=true engine=presidio

# 指定檔案或資料夾去識別化
python main.py task=text_deidentify task.input_path=datas/01_raw/sample.md
```

### 2. PDF 純文字品質與精確 Token 稽核
```bash
# 全量稽核預設資料集（motc_case2）
python main.py task=audit dataset=motc_case2

# 快速抽樣前 10 份 PDF
python main.py task=audit task.max_files=10
```

### 3. PyMuPDF 原始 PDF 去識別化（雙引擎 × 雙模式）
```bash
# 模式 A（AI 訓練首選：clean-text 輸出純淨去識別化 Markdown）
python main.py task=pdf_deidentify engine=native task.mode=clean-text

# 模式 B（保留原版面：redact 原地移除個資文字＋清除 Metadata）
python main.py task=pdf_deidentify engine=presidio task.mode=redact task.max_pages=10

# 純黑框塗黑模式
python main.py task=pdf_deidentify engine=presidio task.mode=redact task.blackout=true
```

### 4. 四大來源語料批次清洗、去識別化與 PDF 渲染管線
```bash
# 僅產出 cleaned_md 與統計報告（預設 no_pdf=true）
python main.py task=corpus_pipeline

# 指定部分分組並開啟 PDF 渲染
python main.py task=corpus_pipeline task.no_pdf=false 'task.only=["08_中央氣象署","04_公路局"]'
```

> **提示**：HMAC 合成金鑰可透過環境變數 `PII_HMAC_SALT` 注入，避免正式金鑰寫入設定檔。
