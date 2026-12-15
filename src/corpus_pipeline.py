#!/usr/bin/env python3
"""
交通部主權 AI 訓練語料 — 統一清洗、隱私合成取代與 PDF 輸出管線
依循：AI訓練語料_清洗與PDF輸出/SPEC_輸出與清洗規範.md

功能：
  1. 讀取四大獨立原始語料資料夾最新 JSON（新聞稿、非新聞QA與教學、法規、觀光文化）
  2. 嚴格依「同機關 × 同語料類型」跨年份合併（不同類型絕不合併）
  3. 清除網頁介面殘字、正規化空白與跨頁去重
  4. 隱私資訊一致性合成取代（人名、手機、承辦市話、Email、身分證／居留證號、私車牌）
  5. 輸出純淨 Markdown 至 cleaned_md/，並以 WeasyPrint 輸出 TAIC 友善 PDF 至 output_pdf/
  6. 輸出聚合統計報告至 reports/processing_summary.json（絕不記錄任何真實個資）

範例：
  # 先跑全量清洗＋產出全部 cleaned_md（約 15 秒）
  python src/corpus_pipeline.py --no-pdf

  # 指定特定分組測試產出 PDF（例如中央氣象署與公路局）
  python src/corpus_pipeline.py --only 08_中央氣象署 04_公路局

  # 全量產出所有分組之 cleaned_md 與 PDF
  python src/corpus_pipeline.py
"""
import argparse
import glob
import hashlib
import hmac
import html as html_lib
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_ROOT = os.path.dirname(SCRIPT_DIR)
PROJECT_ROOT = os.path.dirname(OUT_ROOT)

CLEANED_MD_DIR = os.path.join(OUT_ROOT, "cleaned_md")
OUT_PDF_DIR = os.path.join(OUT_ROOT, "output_pdf")
REPORTS_DIR = os.path.join(OUT_ROOT, "reports")

RAW_DIRS = ["新聞稿整合", "非新聞QA與教學整合", "法規語料整合", "觀光文化語料整合"]

# 嚴格分組對應表：source_id -> (group_id, agency, category_label, style)
# 同機關 × 同語料類型跨年合併；不同語料類型嚴格分離
GROUP_MAP: dict[str, tuple[str, str, str, str]] = {
    # --- 新聞稿（全 13 單位，各自跨年合併） ---
    "01a_motc": ("01_交通部本部_新聞稿", "交通部本部", "新聞稿", "article"),
    "01b_motc_168": ("01b_交通部168網_新聞稿", "交通部本部（168交通安全入口網）", "新聞稿", "article"),
    "02_iot": ("02_運輸研究所_新聞稿", "交通部運輸研究所", "新聞稿", "article"),
    "03_freeway": ("03_高速公路局_新聞稿", "交通部高速公路局", "新聞稿", "article"),
    "04_thb": ("04_公路局_新聞稿", "交通部公路局", "新聞稿", "article"),
    "05_motcmpb": ("05_航港局_新聞稿", "交通部航港局", "新聞稿", "article"),
    "06_taiwan_admin": ("06_觀光署_新聞稿", "交通部觀光署", "新聞稿", "article"),
    "07_rb": ("07_鐵道局_新聞稿", "交通部鐵道局", "新聞稿", "article"),
    "08_cwa": ("08_中央氣象署_新聞稿", "交通部中央氣象署", "新聞稿", "article"),
    "09_caa": ("09_民用航空局_新聞稿", "交通部民用航空局", "新聞稿", "article"),
    "10_post": ("10_中華郵政_新聞稿", "中華郵政股份有限公司", "新聞稿", "article"),
    "11_railway": ("11_臺鐵公司_新聞稿", "國營臺灣鐵路股份有限公司", "新聞稿", "article"),
    "12b_taoyuan_pax": ("12_桃園機場_新聞稿", "桃園國際機場股份有限公司", "新聞稿", "article"),
    "13_twport": ("13_臺灣港務_新聞稿", "臺灣港務股份有限公司", "新聞稿", "article"),
    # --- 非新聞 QA、科普、題庫、詞彙、研究指南（嚴格按類型分離） ---
    "01a_motc_qa": ("01_交通部本部_常見問答QA", "交通部本部", "常見問答QA", "qa"),
    "01a_motc_faq_glossary": ("01_交通部本部_雙語詞彙對照", "交通部本部", "雙語詞彙對照", "qa"),
    "01c_motc_statistics_analysis": ("01_交通部本部_統計專題與調查分析", "交通部本部", "統計專題與調查分析", "article"),
    "01b_168_safety_edu": ("01b_交通部168網_科普教學與教材", "交通部本部（168交通安全入口網）", "科普教學與教材", "article"),
    "02_iot_research_edu": ("02_運輸研究所_專業研究與指南", "交通部運輸研究所", "專業研究與指南", "article"),
    "03_freeway_faq_edu": ("03_高速公路局_雙語詞彙與指南", "交通部高速公路局", "雙語詞彙與指南", "qa"),
    "04a_thb_faq": ("04_公路局_常見問答QA", "交通部公路局", "常見問答QA", "qa"),
    "04b_thb_exam_bank": ("04_公路局_筆試題庫與手冊", "交通部公路局", "筆試題庫QA", "qa"),
    "04c_thb_glossary_manuals": ("04_公路局_筆試題庫與手冊", "交通部公路局", "筆試題庫QA", "qa"),
    "05_motcmpb_faq": ("05_航港局_常見問答QA", "交通部航港局", "常見問答QA", "qa"),
    "05b_motcmpb_maritime_edu": ("05_航港局_科普教學與教材", "交通部航港局", "科普教學與教材", "article"),
    "05c_motcmpb_lighthouses": ("05_航港局_科普教學與教材", "交通部航港局", "科普教學與教材", "article"),
    "08a_cwa_popular_science": ("08_中央氣象署_科普教學與教材", "交通部中央氣象署", "科普教學與教材", "article"),
    "08e_cwa_space_weather": ("08_中央氣象署_科普教學與教材", "交通部中央氣象署", "科普教學與教材", "article"),
    "08b_cwa_earthquake_faq": ("08_中央氣象署_氣象與地震百問QA", "交通部中央氣象署", "常見問答QA", "qa"),
    "08c_cwa_encyclopedia": ("08_中央氣象署_氣象與地震百問QA", "交通部中央氣象署", "常見問答QA", "qa"),
    "08d_cwa_typhoon_book": ("08_中央氣象署_氣象與地震百問QA", "交通部中央氣象署", "常見問答QA", "qa"),
    "09_caa_faq": ("09_民用航空局_常見問答QA", "交通部民用航空局", "常見問答QA", "qa"),
    "09b_caa_pilot_handbook": ("09_民用航空局_專業研究與指南", "交通部民用航空局", "專業研究與指南", "article"),
    "10_post_faq": ("10_中華郵政_常見問答QA", "中華郵政股份有限公司", "常見問答QA", "qa"),
    "10b_post_extra_faq_glossary": ("10_中華郵政_常見問答QA", "中華郵政股份有限公司", "常見問答QA", "qa"),
    "11_railway_faq_edu": ("11_臺鐵公司_常見問答與雙語詞彙", "國營臺灣鐵路股份有限公司", "常見問答與雙語詞彙", "qa"),
    "11b_railway_stations_culture": ("11_臺鐵公司_車站簡介與鐵道文化", "國營臺灣鐵路股份有限公司", "車站簡介與鐵道文化", "article"),
    "12_taoyuan_guide": ("12_桃園機場_專業研究與指南", "桃園國際機場股份有限公司", "專業研究與指南", "article"),
    "13_twport_faq_glossary": ("13_臺灣港務_常見問答與雙語詞彙", "臺灣港務股份有限公司", "常見問答與雙語詞彙", "qa"),
    "13b_twport_ports_guide": ("13_臺灣港務_港埠簡介與永續發展", "臺灣港務股份有限公司", "港埠簡介與永續發展", "article"),
    # --- 法規（法律 + 命令合併） ---
    "A1a_motc_laws": ("01_交通部_主管法規全文", "交通部（主管現行法規）", "主管法規全文", "law"),
    "A1b_motc_orders": ("01_交通部_主管法規全文", "交通部（主管現行法規）", "主管法規全文", "law"),
    # --- 觀光文化（景點 + 餐飲 + 旅宿 + 活動 + 13 風管處合併；中華郵政郵票文化獨立一類） ---
    "06a_taiwan_attractions": ("06_觀光署_觀光景點與文化導覽", "交通部觀光署", "觀光景點與文化導覽", "article"),
    "06b_taiwan_restaurants": ("06_觀光署_觀光景點與文化導覽", "交通部觀光署", "觀光景點與文化導覽", "article"),
    "06c_taiwan_hotels": ("06_觀光署_觀光景點與文化導覽", "交通部觀光署", "觀光景點與文化導覽", "article"),
    "06d_taiwan_events": ("06_觀光署_觀光景點與文化導覽", "交通部觀光署", "觀光景點與文化導覽", "article"),
    "06e_13_nsa_sites": ("06_觀光署_觀光景點與文化導覽", "交通部觀光署", "觀光景點與文化導覽", "article"),
    "10c_post_stamps": ("10_中華郵政_郵票寶藏與文化導覽", "中華郵政股份有限公司", "郵票寶藏與文化導覽", "article"),
    "10d_post_museum": ("10_中華郵政_郵票寶藏與文化導覽", "中華郵政股份有限公司", "郵票寶藏與文化導覽", "article"),
}


# =====================================================================
# 1. 隱私資訊一致性合成取代引擎（Synthetic PII Anonymizer）
# =====================================================================
SURNAMES = list(
    "陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周徐蘇葉莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范宋方鄧杜傅侯曹薛丁卓阮馬董唐溫藍蔣石古紀姚連馮歐程湯黃田康姜汪白鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳邵"
)
SYNTH_SURNAMES = ["趙", "錢", "孫", "周", "吳", "鄭", "王", "馮", "陳", "褚", "衛", "蔣", "沈", "韓", "楊", "朱", "秦", "尤", "許", "何"]
SYNTH_GIVEN_NAMES = [
    "文傑", "怡君", "承翰", "佩珊", "宇軒", "雅婷", "冠宇", "佳穎", "柏翰", "詩涵",
    "宗翰", "郁婷", "家豪", "欣怡", "志明", "淑芬", "俊傑", "美玲", "建宏", "婉婷",
    "彥廷", "宜蓁", "子軒", "品妍", "哲瑋", "語彤", "明哲", "心怡", "世豪", "靜宜",
]

NON_NAME_WORDS = {
    "交通", "公路", "中心", "單位", "本局", "本部", "本署", "本所", "新聞", "電話", "分機",
    "先生", "小姐", "民眾", "旅客", "人員", "公司", "政府", "台灣", "臺灣", "台北", "臺北",
    "新北", "桃園", "台中", "臺中", "台南", "臺南", "高雄", "基隆", "新竹", "嘉義", "宜蘭",
    "花蓮", "台東", "臺東", "屏東", "彰化", "南投", "雲林", "苗栗", "澎湖", "金門", "馬祖",
    "國道", "省道", "機場", "車站", "分局", "工程", "業務", "服務", "管理", "安全", "系統",
    "專線", "窗口", "信箱", "網站", "相關", "資訊", "計畫", "專案", "委員會", "事務所",
    "表示", "指出", "說明", "強調", "呼籲", "提醒", "宣布", "主持", "出席", "致詞", "視察",
}
NON_NAME_CHARS = set("局部署院所科組室隊站段處會館廠區市縣鄉鎮村里路街巷弄號樓之的與及和或於在為由向對")


class SyntheticPIIAnonymizer:
    """以不可逆 HMAC-SHA256 產生一致性合成假資料，確保語意連貫且無法回推原個資。"""

    def __init__(self):
        self._salt = os.urandom(16)
        self.counts: dict[str, int] = defaultdict(int)
        surnames_cls = "".join(sorted(set(SURNAMES)))

        self.re_tw_id = re.compile(r"\b([A-Z][1289]\d{8})\b")
        self.re_mobile = re.compile(r"(?<!\d)(09\d{2}[-\s]?\d{3}[-\s]?\d{3})(?!\d)")
        self.re_email = re.compile(r"\b([\w.+-]+@[\w-]+\.[\w.-]+\.[A-Za-z]{2,})\b")
        # 承辦人／聯絡人前綴 + 中文姓名
        self.re_contact_prefix = re.compile(
            rf"(新聞聯絡人|聯絡人|承辦人|發言人|聯絡窗口|負責人|主責人|承辦窗口)([:：\s　]*)([{surnames_cls}][\u4e00-\u9fff]{{1,2}})"
        )
        # 職稱 + 姓名（如：科長林小明、工程司陳大明）
        self.re_title_before = re.compile(
            rf"(科長|組長|副處長|處長|副局長|局長|副分局長|分局長|副司長|司長|副段長|段長|站長|副主任|主任秘書|主任|副工程司|正工程司|總工程司|工程司|專員|技正|技士|秘書|視察|副所長|所長|總隊長|大隊長)([\s　]*)([{surnames_cls}][\u4e00-\u9fff]{{1,2}})"
        )
        # 姓名 + 職稱（如：林小明科長、陳大明工程司）
        self.re_title_after = re.compile(
            rf"([{surnames_cls}][\u4e00-\u9fff]{{1,2}})([\s　]*)(科長|組長|副處長|處長|副局長|局長|副分局長|分局長|副司長|司長|副段長|段長|站長|副主任|主任秘書|主任|副工程司|正工程司|總工程司|工程司|專員|技正|技士|秘書|視察|副所長|所長|總隊長|大隊長)"
        )
        # 聯絡段落市話（排除 0800 免付費專線）
        self.re_contact_landline = re.compile(
            r"((?:電話|聯絡電話|聯絡資訊|洽詢電話|洽詢專線|傳真|TEL|FAX)[:：\s　]*\(?)(0[2-8])(\)?[-\s]?)(\d{3,4})([-\s]?)(\d{4})"
        )
        # 違規／事故語境車牌
        self.re_plate = re.compile(
            r"((?:車號|車牌|牌照|號牌)[:：\s　]*)([A-Z]{2,3}-\d{4}|\d{4}-[A-Z]{2})"
        )

    def _hash_int(self, kind: str, val: str) -> int:
        digest = hmac.new(self._salt, f"{kind}:{val}".encode("utf-8"), hashlib.sha256).digest()
        return int.from_bytes(digest[:8], "big")

    def _fake_name(self, real_name: str) -> str:
        h = self._hash_int("name", real_name)
        s = SYNTH_SURNAMES[h % len(SYNTH_SURNAMES)]
        g = SYNTH_GIVEN_NAMES[(h // len(SYNTH_SURNAMES)) % len(SYNTH_GIVEN_NAMES)]
        return s + g

    def _is_plausible_person_name(self, cand: str) -> bool:
        if len(cand) not in (2, 3):
            return False
        if cand in NON_NAME_WORDS:
            return False
        if any(w in cand for w in NON_NAME_WORDS):
            return False
        if any(ch in NON_NAME_CHARS for ch in cand):
            return False
        return True

    def anonymize(self, text: str) -> str:
        if not text:
            return ""

        # 1. 身分證 / 居留證號
        def _rep_id(m):
            h = self._hash_int("tw_id", m.group(1))
            self.counts["tw_id"] += 1
            return f"Z199{h % 1000000:06d}"
        text = self.re_tw_id.sub(_rep_id, text)

        # 2. 行動電話
        def _rep_mobile(m):
            raw = re.sub(r"[-\s]", "", m.group(1))
            h = self._hash_int("mobile", raw)
            self.counts["mobile"] += 1
            return f"0900-{(h // 1000) % 1000:03d}-{h % 1000:03d}"
        text = self.re_mobile.sub(_rep_mobile, text)

        # 3. 電子郵件
        def _rep_email(m):
            raw = m.group(1).lower()
            h = self._hash_int("email", raw)
            self.counts["email"] += 1
            return f"contact.{h % 1000000:06d}@example.gov.tw"
        text = self.re_email.sub(_rep_email, text)

        # 4. 聯絡人前綴 + 姓名
        def _rep_contact_prefix(m):
            prefix, sep, name = m.group(1), m.group(2), m.group(3)
            if not self._is_plausible_person_name(name):
                return m.group(0)
            self.counts["person_name"] += 1
            return f"{prefix}{sep}{self._fake_name(name)}"
        text = self.re_contact_prefix.sub(_rep_contact_prefix, text)

        # 5. 職稱 + 姓名
        def _rep_title_before(m):
            title, sep, name = m.group(1), m.group(2), m.group(3)
            if not self._is_plausible_person_name(name):
                return m.group(0)
            self.counts["person_name"] += 1
            return f"{title}{sep}{self._fake_name(name)}"
        text = self.re_title_before.sub(_rep_title_before, text)

        # 6. 姓名 + 職稱
        def _rep_title_after(m):
            name, sep, title = m.group(1), m.group(2), m.group(3)
            if not self._is_plausible_person_name(name):
                return m.group(0)
            self.counts["person_name"] += 1
            return f"{self._fake_name(name)}{sep}{title}"
        text = self.re_title_after.sub(_rep_title_after, text)

        # 7. 聯絡市話（保留區碼，替換後碼）
        def _rep_landline(m):
            pre, area, sep1, mid, sep2, tail = m.groups()
            h = self._hash_int("landline", f"{area}{mid}{tail}")
            self.counts["landline"] += 1
            return f"{pre}{area}{sep1}2300{sep2}{h % 10000:04d}"
        text = self.re_contact_landline.sub(_rep_landline, text)

        # 8. 違規／事故語境私車牌
        def _rep_plate(m):
            pre, plate = m.group(1), m.group(2)
            h = self._hash_int("plate", plate)
            self.counts["license_plate"] += 1
            return f"{pre}ZZZ-{9000 + (h % 1000):04d}"
        text = self.re_plate.sub(_rep_plate, text)

        return text


# =====================================================================
# 2. AI-Ready 文本清洗器（清除網頁殘字、正規化空白）
# =====================================================================
NOISE_LINE_RE = re.compile(
    r"^(?:點閱數|點閱率|瀏覽人次|瀏覽數|瀏覽次數|查看次數|下載數|下載次數|檔案大小|資料更新日期|最後更新日期|最後檢視/更新日期|發布日期|發佈日期|發布時間|更新日期|字級|字型大小|分享到|分享給朋友|友善列印|列印|回上一頁|返回上一頁|上一頁|回列表|回首頁|首頁|回頂端|回網頁頂端|網站導覽|關閉視窗|相關檔案|相關連結|相關圖片|相關照片|下載檔案|上一則|下一則|上一篇|下一篇|複製連結|Facebook|LINE|Twitter|YouTube|Instagram|跳到主要內容|::::|\[雜湊值驗證\]|網站除錯報馬仔)",
    re.I,
)
INLINE_NOISE_RE = re.compile(
    r"(?:分享到FB\(另開新視窗\)|分享到LINE\(另開新視窗\)|友善列印|字級縮小|字級放大|跳過此子選單列請按\[Enter\]，繼續則按\[Tab\]|請使用鍵盤按住Ctrl\+P列印)",
    re.I,
)
# 各站頁尾大塊雜訊截斷規則（出現於正文之後的固定網站選單／問卷／相簿說明）
FOOTER_CUT_PATTERNS = [
    re.compile(r"\n+(?:上一頁\s*\n+)?本局資訊\s*\n+基本資訊\b.*$", re.S),         # 高公局頁尾網站地圖
    re.compile(r"\n+(?:<\s*回上頁\s*\n+)?網頁呈現方式滿意度回饋.*$", re.S),      # 鐵道局滿意度回饋
    re.compile(r"\n+(?:▼|▲)\s*\n+快速導覽.*$", re.S),                            # 中華郵政頁尾快速導覽
    re.compile(r"\n+(?:網站除錯報馬仔|網站使用鍵盤操作相簿說明[:：]).*$", re.S),  # 觀光署相簿說明
    re.compile(r"\n+點擊檢視本網站使用鍵盤操作相簿說明[:：].*$", re.S),          # 臺灣港務相簿說明
    re.compile(r"\n+內容滿意度調查\n+親愛的旅客.*$", re.S),                      # 桃園機場滿意度調查
    re.compile(r"\n+(?:上一篇|下一篇)\n+【[\s\S]{0,120}】\s*(?:\n+(?:line|facebook)\s*)*$", re.I),  # 氣象署科普網頁尾上下篇
    re.compile(r"\n+感謝您的蒞臨，若您對中華郵政.*$", re.S),                      # 中華郵政頁尾
]


def clean_ai_text(raw: str) -> str:
    if not raw:
        return ""
    raw = INLINE_NOISE_RE.sub("", raw)
    # 清除高公局開頭麵包屑與側邊選單區塊（交通部高速公路局»...檔案下載/附圖）
    if "高速公路局中文版" in raw[:300] and "消息公告" in raw[:500]:
        m_fw = re.search(r"(?:檔案下載|附圖|新聞稿\n\n[^\n]+\n\n)(.+)", raw, flags=re.S)
        if m_fw and len(m_fw.group(1).strip()) > 60:
            raw = m_fw.group(1)
    # 清除中華郵政頁首縣市選單與導覽列雜訊
    if "基隆市" in raw[:1200] and "連江縣" in raw[:1200]:
        raw = re.sub(r"基隆市[\s\S]*?連江縣", "", raw)
    if "企業郵局" in raw[:800] and "校園郵局" in raw[:800]:
        raw = re.sub(r"^[\s\S]*?(?:最後檢視/更新日期[:：][^\n]*\n+|請輸入問題關鍵字\s*\n+)", "", raw)
    # 清除地震測報中心（scweb）改制公告橫幅與重複導覽列
    if "中央氣象局改制為中央氣象署" in raw or "地震百問" in raw[:200]:
        raw = re.sub(r"^.*?will close in \d+ seconds\.\s*", "", raw, flags=re.S)
        raw = re.sub(r"^.*?首頁\s*/\s*教育宣導\s*/\s*地震百問\s*/[^\n]*\n*", "", raw, flags=re.S)
        raw = re.sub(r"『您的瀏覽器不支援JavaScript功能.*?』", "", raw, flags=re.S)
    # 截斷各站固定頁尾選單／問卷／相簿說明
    for pat in FOOTER_CUT_PATTERNS:
        raw = pat.sub("", raw)

    exact_skip = {
        ":::", "»", "＞", "|", "【", "】", "次", "▼", "▲", "< 回上頁", "公告專區", "閱次:",
        "檔案下載", "附圖", "新聞稿", "交通新聞", "交通新聞稿",
        "最新消息", "消息公告", "道路封閉資訊", "活動快遞", "公告/公文附件", "招標資訊",
        "國道即時路況(另開新視窗)", "高速公路局中文版", "企業郵局", "校園郵局", "兒童郵局",
        "郵務業務", "儲匯業務", "壽險業務", "集郵業務", "代售業務", "理財專區", "房地產出租",
        "服務熱線", "常見問答", "快速查詢", "意見箱", "非常滿意", "滿意", "尚可", "不滿意", "非常不滿意",
        "向左鍵：", "向右鍵：", "向上鍵：", "向下鍵：", "ESC鍵：", "上一張照片", "下一張照片", "照片選單顯示",
        "line", "facebook", "twitter", "youtube", "instagram",
    }
    lines = []
    for ln in raw.splitlines():
        s = re.sub(r"[ \t\u3000]+", " ", ln).strip()
        if not s:
            continue
        if s.lower() in exact_skip or s in exact_skip:
            continue
        if NOISE_LINE_RE.match(s) and len(s) < 60:
            continue
        # 過濾純符號分隔線
        if re.match(r"^[-=_*—–─═·•./:()（）]{1,}$", s):
            continue
        lines.append(s)
    text = "\n\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# =====================================================================
# 3. 讀取四大資料夾最新 Raw JSON 並依規範分組
# =====================================================================
def load_latest_raw_sources() -> dict[str, dict]:
    latest: dict[str, tuple[str, dict]] = {}
    for dname in RAW_DIRS:
        jdir = os.path.join(PROJECT_ROOT, dname, "output_json")
        if not os.path.isdir(jdir):
            continue
        for jf in sorted(glob.glob(os.path.join(jdir, "*.json"))):
            try:
                d = json.load(open(jf, encoding="utf-8"))
            except Exception:
                continue
            sid = d.get("site_id") or d.get("source_id")
            if sid and sid in GROUP_MAP:
                latest[sid] = (jf, d)
    return {sid: d for sid, (_, d) in latest.items()}


def normalize_records(sid: str, d: dict, style: str, anon: SyntheticPIIAnonymizer) -> list[dict]:
    recs = d.get("articles") or d.get("items") or d.get("laws") or []
    out = []
    for r in recs:
        title = clean_ai_text(r.get("title") or r.get("question") or "").replace("\n\n", " ")
        body = clean_ai_text(r.get("content") or r.get("answer") or "")
        if not title or not body:
            continue
        if style == "article" and len(body) < 40:
            continue
        if style in ("qa", "law") and len(body) < 10:
            continue
        title = anon.anonymize(title)
        body = anon.anonymize(body)
        out.append({
            "category": (r.get("category") or r.get("region") or "").strip(),
            "date": (r.get("date") or r.get("modified_date") or "").strip(),
            "title": title,
            "body": body,
        })
    return out


# =====================================================================
# 4. 輸出純淨 Markdown 與 TAIC 友善 PDF（自動分卷）
# =====================================================================
PDF_CSS = """
@page {
    size: A4 portrait;
    margin: 16mm 15mm 16mm 15mm;
}
body {
    font-family: "Noto Sans CJK TC", "Noto Sans TC", "PingFang TC", "Microsoft JhengHei", "WenQuanYi Micro Hei", sans-serif;
    font-size: 10pt;
    line-height: 1.65;
    color: #111111;
}
h1 {
    font-size: 16pt;
    border-bottom: 1.5pt solid #222;
    padding-bottom: 4pt;
    margin-bottom: 10pt;
}
.meta {
    font-size: 9pt;
    color: #444;
    margin-bottom: 14pt;
    line-height: 1.5;
}
h2 {
    font-size: 11.5pt;
    color: #0b3d91;
    margin-top: 14pt;
    margin-bottom: 4pt;
    page-break-after: avoid;
}
.submeta {
    font-size: 8.5pt;
    color: #666;
    margin-bottom: 4pt;
}
p {
    margin-top: 0;
    margin-bottom: 6pt;
    text-align: justify;
    word-break: break-word;
}
hr {
    border: none;
    border-top: 0.5pt solid #ccc;
    margin: 10pt 0;
}
"""


def write_group_markdown(group_id: str, agency: str, cat_label: str, style: str, recs: list[dict]) -> tuple[str, int]:
    os.makedirs(CLEANED_MD_DIR, exist_ok=True)
    total_chars = sum(len(r["title"]) + len(r["body"]) for r in recs)
    today = datetime.now().strftime("%Y-%m-%d")
    lines = [
        f"# {agency} — {cat_label}（主權 AI 訓練語料清洗版）",
        "",
        f"> **來源機關**：{agency}  ",
        f"> **語料類型**：{cat_label}（同類跨年合併、不含其他類型）  ",
        f"> **隱私處理**：已執行一致性合成假資料去識別化  ",
        f"> **產出日期**：{today}  ",
        f"> **收錄筆數**：{len(recs):,} 筆 ｜ **總字元數**：{total_chars:,} 字元",
        "",
        "---",
        "",
    ]
    for idx, r in enumerate(recs, 1):
        prefix = f"[{r['category']}] " if r["category"] else ""
        if style == "qa":
            lines.append(f"## {idx}. 問：{prefix}{r['title']}")
            lines.append("")
            lines.append(f"答：{r['body']}")
        else:
            lines.append(f"## {idx}. {prefix}{r['title']}")
            if r["date"]:
                lines.append("")
                lines.append(f"發布／修正日期：{r['date']}")
            lines.append("")
            lines.append(r["body"])
        lines.append("")
        lines.append("---")
        lines.append("")

    md_path = os.path.join(CLEANED_MD_DIR, f"{group_id}.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return md_path, total_chars


def render_group_pdfs(
    group_id: str,
    agency: str,
    cat_label: str,
    style: str,
    recs: list[dict],
    max_chars_per_pdf: int,
    pw_browser=None,
) -> list[str]:
    """使用 Chromium Headless (Playwright page.pdf) 渲染，確保長篇 CJK PDF 文字層 100% 無亂碼。"""
    os.makedirs(OUT_PDF_DIR, exist_ok=True)
    # 依總字元數自動分卷（僅做容量切分，絕不按年份拆散）
    volumes: list[list[dict]] = []
    cur_vol: list[dict] = []
    cur_chars = 0
    for r in recs:
        rc = len(r["title"]) + len(r["body"])
        if cur_vol and cur_chars + rc > max_chars_per_pdf:
            volumes.append(cur_vol)
            cur_vol = []
            cur_chars = 0
        cur_vol.append(r)
        cur_chars += rc
    if cur_vol:
        volumes.append(cur_vol)

    pdf_paths: list[str] = []
    today = datetime.now().strftime("%Y-%m-%d")
    n_vols = len(volumes)

    global_idx = 0
    page = pw_browser.new_page()
    try:
        for v_idx, vol_recs in enumerate(volumes, 1):
            vol_suffix = f"_Vol{v_idx:02d}" if n_vols > 1 else ""
            vol_label = f"（第 {v_idx} / {n_vols} 卷）" if n_vols > 1 else ""
            vol_chars = sum(len(r["title"]) + len(r["body"]) for r in vol_recs)

            parts = [
                f"<!DOCTYPE html><html lang='zh-Hant-TW'><head><meta charset='utf-8'><style>{PDF_CSS}</style></head><body>",
                f"<h1>{html_lib.escape(agency)} — {html_lib.escape(cat_label)}{vol_label}</h1>",
                f"<div class='meta'>來源機關：{html_lib.escape(agency)} ｜ 語料類型：{html_lib.escape(cat_label)} ｜ "
                f"隱私處理：合成假資料去識別化 ｜ 產出日期：{today} ｜ 本卷筆數：{len(vol_recs):,} 筆 ｜ 字元數：{vol_chars:,}</div><hr/>",
            ]
            for r in vol_recs:
                global_idx += 1
                prefix = f"[{r['category']}] " if r["category"] else ""
                t_esc = html_lib.escape(prefix + r["title"])
                if style == "qa":
                    parts.append(f"<h2>{global_idx}. 問：{t_esc}</h2>")
                    for pi, para in enumerate(r["body"].split("\n\n")):
                        p_esc = html_lib.escape(para.strip())
                        if p_esc:
                            lead = "答：" if pi == 0 else ""
                            parts.append(f"<p>{lead}{p_esc}</p>")
                else:
                    parts.append(f"<h2>{global_idx}. {t_esc}</h2>")
                    if r["date"]:
                        parts.append(f"<div class='submeta'>日期：{html_lib.escape(r['date'])}</div>")
                    for para in r["body"].split("\n\n"):
                        p_esc = html_lib.escape(para.strip())
                        if p_esc:
                            parts.append(f"<p>{p_esc}</p>")
                parts.append("<hr/>")
            parts.append("</body></html>")

            pdf_path = os.path.join(OUT_PDF_DIR, f"{group_id}{vol_suffix}.pdf")
            page.set_content("".join(parts), wait_until="load", timeout=120000)
            page.pdf(
                path=pdf_path,
                format="A4",
                margin={"top": "16mm", "bottom": "16mm", "left": "15mm", "right": "15mm"},
                print_background=True,
            )
            pdf_paths.append(pdf_path)
    finally:
        page.close()
    return pdf_paths


def main():
    parser = argparse.ArgumentParser(description="交通部 AI 訓練語料統一清洗、隱私合成取代與 PDF 輸出管線")
    parser.add_argument("--only", nargs="*", help="僅處理名稱包含指定關鍵字的分組（例：--only 08_中央氣象署 04_公路局）")
    parser.add_argument("--no-pdf", action="store_true", help="僅產出 cleaned_md 與統計報告，暫不渲染 PDF")
    parser.add_argument("--max-chars-per-pdf", type=int, default=400000, help="單一 PDF 卷冊字元上限（預設 400,000）")
    args = parser.parse_args()

    t0 = time.time()
    sources = load_latest_raw_sources()
    anon = SyntheticPIIAnonymizer()

    # 依 group_id 合併所有同類來源（跨年份合併）
    grouped: dict[str, dict] = {}
    for sid, d in sorted(sources.items()):
        gid, agency, cat_label, style = GROUP_MAP[sid]
        if args.only and not any(k in gid for k in args.only):
            continue
        if gid not in grouped:
            grouped[gid] = {"agency": agency, "cat_label": cat_label, "style": style, "recs": [], "seen": set(), "dups_removed": 0}
        recs = normalize_records(sid, d, style, anon)
        for r in recs:
            fp = hashlib.md5(f"{r['title']}|{r['body'][:200]}".encode("utf-8")).hexdigest()
            if fp in grouped[gid]["seen"]:
                grouped[gid]["dups_removed"] += 1
                continue
            grouped[gid]["seen"].add(fp)
            grouped[gid]["recs"].append(r)

    summary_rows = []
    total_recs = 0
    total_chars = 0
    total_pdfs = 0

    pw = None
    pw_browser = None
    if not args.no_pdf:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        pw_browser = pw.chromium.launch(headless=True)

    try:
        for gid in sorted(grouped.keys()):
            g = grouped[gid]
            recs = g["recs"]
            if not recs:
                continue
            md_path, ch = write_group_markdown(gid, g["agency"], g["cat_label"], g["style"], recs)
            pdf_files = []
            if not args.no_pdf:
                pdf_files = render_group_pdfs(
                    gid, g["agency"], g["cat_label"], g["style"], recs, args.max_chars_per_pdf, pw_browser=pw_browser
                )
            total_recs += len(recs)
            total_chars += ch
            total_pdfs += len(pdf_files)
            summary_rows.append({
                "group_id": gid,
                "agency": g["agency"],
                "category": g["cat_label"],
                "record_count": len(recs),
                "dups_removed": g["dups_removed"],
                "total_chars": ch,
                "md_file": os.path.basename(md_path),
                "pdf_files": [os.path.basename(p) for p in pdf_files],
            })
            pdf_info = f" -> {len(pdf_files)} PDF" if pdf_files else ""
            print(f"[{gid}] ✅ {len(recs):,} 筆 / {ch:,} 字元（去重 {g['dups_removed']}）{pdf_info}", flush=True)
    finally:
        if pw_browser:
            pw_browser.close()
        if pw:
            pw.stop()

    os.makedirs(REPORTS_DIR, exist_ok=True)
    summary = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_seconds": round(time.time() - t0, 1),
        "group_count": len(summary_rows),
        "total_records": total_recs,
        "total_chars": total_chars,
        "total_pdfs": total_pdfs,
        "pii_synthetic_replacements": dict(anon.counts),
        "groups": summary_rows,
    }
    with open(os.path.join(REPORTS_DIR, "processing_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(
        f"\n🎉 處理完成！共 {len(summary_rows)} 個分組 / {total_recs:,} 筆 / {total_chars:,} 字元 / {total_pdfs} 份 PDF"
        f"（耗時 {summary['elapsed_seconds']}s）",
        flush=True,
    )
    print(f"🔒 隱私合成取代統計（僅計次、無原個資）：{dict(anon.counts)}", flush=True)


if __name__ == "__main__":
    main()
