#!/usr/bin/env python3
"""
框架二：Microsoft Presidio 臺灣公部門繁中去識別化引擎（支援純規則高速模式 / 可選掛載 spaCy 中文 NER）
- 採用官方 presidio_analyzer + presidio_anonymizer 標準架構
- 內建 6 大臺灣在地客製化 Recognizer（身分證、09手機、區碼市話、Email、公文語境人名、違規車牌）
- 替換層採用 HMAC-SHA256 一致性合成假資料（保持 AI 訓練上下文人名連貫性，不留原個資對照表）

獨立執行範例：
  python src/pii_presidio.py --input sample.md --output out.md
  python src/pii_presidio.py --demo
"""
import argparse
import hashlib
import hmac
import re
from collections import Counter
from typing import Dict, List, Optional

from presidio_analyzer import (
    AnalyzerEngine,
    EntityRecognizer,
    Pattern,
    PatternRecognizer,
    RecognizerRegistry,
    RecognizerResult,
)
from presidio_analyzer.nlp_engine import NlpArtifacts, NlpEngine
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

# =====================================================================
# 臺灣姓氏與公部門誤殺排除詞表（與原生規則引擎對齊）
# =====================================================================
SURNAMES = set(
    "陳林黃張李王吳劉蔡楊許鄭謝郭洪曾邱廖賴周徐蘇葉莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范宋方鄧杜傅侯曹薛丁卓阮馬董唐溫藍蔣石古紀姚連馮歐程湯田康姜汪白鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳邵"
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


class LightweightZhNlpEngine(NlpEngine):
    """輕量級免下載模型 NLP Engine，讓 Presidio 可零依賴直接執行臺灣客製化 Recognizers。"""

    def __init__(self, supported_languages: Optional[List[str]] = None):
        self.supported_languages = supported_languages or ["zh"]

    def load(self) -> None:
        pass

    def is_loaded(self) -> bool:
        return True

    def process_text(self, text: str, language: str) -> NlpArtifacts:
        return NlpArtifacts(
            entities=[],
            tokens=[],
            tokens_indices=[],
            lemmas=[],
            nlp_engine=self,
            language=language,
        )

    def process_batch(self, texts, language: str, **kwargs):
        for t in texts:
            yield str(t), self.process_text(str(t), language)

    def is_stopword(self, word: str, language: str) -> bool:
        return False

    def is_punct(self, word: str, language: str) -> bool:
        return False

    def get_supported_entities(self) -> List[str]:
        return []

    def get_supported_languages(self) -> List[str]:
        return self.supported_languages


class TaiwanContextPersonRecognizer(EntityRecognizer):
    """針對臺灣公文／新聞／報告語境的高精準人名偵測器（只標記真實姓名 span，保留職稱與前綴）。"""

    def __init__(self):
        super().__init__(
            supported_entities=["TW_PERSON"],
            supported_language="zh",
            name="TaiwanContextPersonRecognizer",
        )
        self.re_prefix = re.compile(r"(?:聯絡人|新聞聯絡人|承辦人|發言人|計畫主持人|共同主持人|協同主持人|撰稿人|作者)[：:\s]{1,4}([\u4e00-\u9fff]{2,3})")
        self.re_title_before = re.compile(
            r"(?:部長|政務次長|常務次長|次長|局長|副局長|署長|副署長|所長|副所長|董事長|總經理|處長|副處長|科長|組長|主任秘書|主秘|簡任技正|技正|課長|站長|段長|分局長|大隊長|中隊長|隊長)([\u4e00-\u9fff]{2,3})"
        )
        self.re_title_after = re.compile(
            r"([\u4e00-\u9fff]{2,3})(?:局長|副局長|署長|副署長|所長|副所長|處長|副處長|科長|組長|課長|技正|主秘|站長|段長|分局長|董事長|總經理|先生|小姐)"
        )

    def load(self) -> None:
        pass

    @staticmethod
    def _is_plausible_name(name: str) -> bool:
        if len(name) not in (2, 3):
            return False
        if name[0] not in SURNAMES:
            return False
        if name in NON_NAME_WORDS or any(w in name for w in NON_NAME_WORDS):
            return False
        if any(ch in NON_NAME_CHARS for ch in name):
            return False
        return True

    def analyze(self, text: str, entities: List[str], nlp_artifacts: NlpArtifacts = None) -> List[RecognizerResult]:
        results: List[RecognizerResult] = []
        seen_spans = set()
        for pat, score in ((self.re_prefix, 0.92), (self.re_title_before, 0.88), (self.re_title_after, 0.85)):
            for m in pat.finditer(text):
                name = m.group(1)
                if not self._is_plausible_name(name):
                    continue
                s, e = m.start(1), m.end(1)
                if (s, e) in seen_spans:
                    continue
                seen_spans.add((s, e))
                results.append(RecognizerResult(entity_type="TW_PERSON", start=s, end=e, score=score))
        return results


class TaiwanLandlineRecognizer(EntityRecognizer):
    """臺灣聯絡市話偵測器（只在電話／傳真／聯絡語境觸發，保留區碼並只標記號碼 span）。"""

    def __init__(self):
        super().__init__(
            supported_entities=["TW_LANDLINE"],
            supported_language="zh",
            name="TaiwanLandlineRecognizer",
        )
        self.pat = re.compile(
            r"(?:電話|聯絡電話|洽詢電話|服務專線|傳真|TEL|Tel|tel)[：:\s]{0,3}(\(?0[2-8]\d?\)?[\-\s]?\d{3,4}[\-\s]?\d{4})"
        )

    def load(self) -> None:
        pass

    def analyze(self, text: str, entities: List[str], nlp_artifacts: NlpArtifacts = None) -> List[RecognizerResult]:
        return [
            RecognizerResult(entity_type="TW_LANDLINE", start=m.start(1), end=m.end(1), score=0.90)
            for m in self.pat.finditer(text)
        ]


class TaiwanLicensePlateRecognizer(EntityRecognizer):
    """臺灣違規／事故語境私車牌偵測器（避免誤殺研究報告編號或法規代碼）。"""

    def __init__(self):
        super().__init__(
            supported_entities=["TW_LICENSE_PLATE"],
            supported_language="zh",
            name="TaiwanLicensePlateRecognizer",
        )
        self.pat = re.compile(r"(?:車號|車牌號碼|車牌)[為：:\s]{0,3}([A-Z]{2,3}-\d{4}|\d{4}-[A-Z]{2})")

    def load(self) -> None:
        pass

    def analyze(self, text: str, entities: List[str], nlp_artifacts: NlpArtifacts = None) -> List[RecognizerResult]:
        return [
            RecognizerResult(entity_type="TW_LICENSE_PLATE", start=m.start(1), end=m.end(1), score=0.90)
            for m in self.pat.finditer(text)
        ]


class PresidioTaiwanAnonymizer:
    """基於 Microsoft Presidio 的臺灣繁中一致性合成去識別化引擎。"""

    def __init__(self, salt: str = "MOTC-TAIC-PRESIDIO-2026", use_spacy_ner: bool = False):
        self.salt = salt.encode("utf-8")
        self.counts: Counter = Counter()

        registry = RecognizerRegistry(supported_languages=["zh"])
        # 1. 臺灣身分證字號
        registry.add_recognizer(PatternRecognizer(
            supported_entity="TW_NATIONAL_ID",
            supported_language="zh",
            patterns=[Pattern("tw_id", r"(?<![A-Za-z0-9])[A-Z][1289]\d{8}(?!\d)", 0.95)],
        ))
        # 2. 臺灣手機門號
        registry.add_recognizer(PatternRecognizer(
            supported_entity="TW_MOBILE",
            supported_language="zh",
            patterns=[Pattern("tw_mobile", r"(?<!\d)09\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)", 0.92)],
        ))
        # 3. Email
        registry.add_recognizer(PatternRecognizer(
            supported_entity="EMAIL_ADDRESS",
            supported_language="zh",
            patterns=[Pattern("email", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", 0.95)],
        ))
        # 4. 臺灣語境人名、市話、車牌
        registry.add_recognizer(TaiwanContextPersonRecognizer())
        registry.add_recognizer(TaiwanLandlineRecognizer())
        registry.add_recognizer(TaiwanLicensePlateRecognizer())

        # 可選掛載 spaCy 中文 NER（需先下載 zh_core_web_sm）
        nlp_engine = LightweightZhNlpEngine(supported_languages=["zh"])
        if use_spacy_ner:
            try:
                from presidio_analyzer.nlp_engine import SpacyNlpEngine
                nlp_engine = SpacyNlpEngine(models=[{"lang_code": "zh", "model_name": "zh_core_web_sm"}])
                nlp_engine.load()
            except Exception as e:
                print(f"[Presidio] 無法載入 spaCy zh_core_web_sm（改用純規則模式）: {e}")

        self.analyzer = AnalyzerEngine(registry=registry, nlp_engine=nlp_engine, supported_languages=["zh"])
        self.anonymizer = AnonymizerEngine()
        self.target_entities = ["TW_NATIONAL_ID", "TW_MOBILE", "TW_LANDLINE", "EMAIL_ADDRESS", "TW_PERSON", "TW_LICENSE_PLATE"]

    def _hash_int(self, kind: str, raw: str) -> int:
        d = hmac.new(self.salt, f"{kind}:{raw}".encode("utf-8"), hashlib.sha256).digest()
        return int.from_bytes(d[:8], "big")

    def _synth_value(self, kind: str, raw: str) -> str:
        h = self._hash_int(kind, raw)
        self.counts[kind] += 1
        if kind == "TW_NATIONAL_ID":
            return f"Z1{h % 100000000:08d}"
        if kind == "TW_MOBILE":
            return f"0900-{(h // 1000) % 1000:03d}-{h % 1000:03d}"
        if kind == "TW_LANDLINE":
            m = re.match(r"(\(?0[2-8]\d?\)?[\-\s]?)", raw)
            area = m.group(1) if m else "02-"
            return f"{area}2300-{h % 10000:04d}"
        if kind == "EMAIL_ADDRESS":
            return f"contact.{h % 1000000:06d}@example.gov.tw"
        if kind == "TW_PERSON":
            sn = SYNTH_SURNAMES[h % len(SYNTH_SURNAMES)]
            gn = SYNTH_GIVEN_NAMES[(h // 97) % len(SYNTH_GIVEN_NAMES)]
            return f"{sn}{gn}"
        if kind == "TW_LICENSE_PLATE":
            return f"ZZZ-{9000 + (h % 1000):04d}"
        return "[REDACTED]"

    def analyze_spans(self, text: str) -> List[RecognizerResult]:
        if not text:
            return []
        return self.analyzer.analyze(text=text, entities=self.target_entities, language="zh")

    def anonymize(self, text: str) -> str:
        if not text:
            return ""
        results = self.analyze_spans(text)
        if not results:
            return text
        operators: Dict[str, OperatorConfig] = {
            ent: OperatorConfig("custom", {"lambda": (lambda x, k=ent: self._synth_value(k, x))})
            for ent in self.target_entities
        }
        return self.anonymizer.anonymize(text=text, analyzer_results=results, operators=operators).text


def main():
    p = argparse.ArgumentParser(description="Microsoft Presidio 臺灣繁中去識別化工具")
    p.add_argument("--input", help="輸入純文字／Markdown 檔案")
    p.add_argument("--output", help="輸出已去識別化檔案")
    p.add_argument("--use-spacy-ner", action="store_true", help="額外啟用 spaCy zh_core_web_sm 中文 NER")
    p.add_argument("--demo", action="store_true", help="執行示範測試")
    args = p.parse_args()

    engine = PresidioTaiwanAnonymizer(use_spacy_ner=args.use_spacy_ner)
    if args.demo or not args.input:
        sample = (
            "本案由交通部高速公路局局長王大明主持，聯絡人：林美玲（電話：02-2909-6141、手機 0912-345-678、"
            "Email: ming.wang@freeway.gov.tw）。王大明局長表示，違規車輛車號 ABC-1234 之駕駛人身分證字號 A123456789 "
            "已依法通知；另本案亦參考白居易與蘇花改沿線紀錄。"
        )
        out = engine.anonymize(sample)
        print("=== [Presidio 原文] ===\n", sample)
        print("\n=== [Presidio 去識別化結果] ===\n", out)
        print("\n=== [取代統計] ===\n", dict(engine.counts))
        return

    with open(args.input, encoding="utf-8") as f:
        raw = f.read()
    cleaned = engine.anonymize(raw)
    out_path = args.output or (args.input + ".presidio.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(cleaned)
    print(f"[Presidio] ✅ 完成：{out_path} | 取代統計：{dict(engine.counts)}")


if __name__ == "__main__":
    main()
