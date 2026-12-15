#!/usr/bin/env python3
"""
框架一：原生純 Python 臺灣公部門繁中去識別化引擎（零外部依賴、極速）
- 語境規則式正規表示式（Context-Aware Regex）＋ 臺灣百家姓／機關地名排除表
- 涵蓋 6 大臺灣個資型態：身分證字號、09手機、聯絡市話（保留區碼）、Email、公文／報告語境人名、違規車牌
- 替換方式：HMAC-SHA256 一致性合成假資料（同一人在全文一致映射，不留原始個資對照表）

獨立執行範例：
  python src/pii_native.py --demo
  python src/pii_native.py --input input.md --output output_clean.md
"""
import argparse
import hashlib
import hmac
import re
from collections import Counter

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
    """一致性合成假資料去識別化引擎（同一原始值 -> 同一合成假值，不落地任何真實個資）。"""

    def __init__(self, salt: str = "DEID-NATIVE-SYNTH-2026"):
        self.salt = salt.encode("utf-8")
        self.counts: Counter = Counter()

        self.re_tw_id = re.compile(r"(?<![A-Za-z0-9])([A-Z][1289]\d{8})(?!\d)")
        self.re_mobile = re.compile(r"(?<!\d)(09\d{2})[-\s]?(\d{3})[-\s]?(\d{3})(?!\d)")
        self.re_email = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
        self.re_contact_landline = re.compile(
            r"((?:電話|聯絡電話|洽詢電話|服務專線|傳真|TEL|Tel|tel)[：:\s]{0,3})(\(?0[2-8]\d?\)?)([\-\s]?)(\d{3,4})([\-\s]?)(\d{4})"
        )
        self.re_contact_prefix = re.compile(
            r"(聯絡人|新聞聯絡人|承辦人|發言人|計畫主持人|共同主持人|協同主持人|撰稿人|作者)([：:\s]{1,4})([\u4e00-\u9fff]{2,3})"
        )
        self.re_title_before = re.compile(
            r"(部長|政務次長|常務次長|次長|局長|副局長|署長|副署長|所長|副所長|董事長|總經理|處長|副處長|科長|組長|主任秘書|主秘|簡任技正|技正|課長|站長|段長|分局長|大隊長|中隊長|隊長)(\s*)([\u4e00-\u9fff]{2,3})"
        )
        self.re_title_after = re.compile(
            r"([\u4e00-\u9fff]{2,3})(\s*)(局長|副局長|署長|副署長|所長|副所長|處長|副處長|科長|組長|課長|技正|主秘|站長|段長|分局長|董事長|總經理|先生|小姐)"
        )
        self.re_plate = re.compile(r"((?:車號|車牌號碼|車牌)[為：:\s]{0,3})([A-Z]{2,3}-\d{4}|\d{4}-[A-Z]{2})")

    def _hash_int(self, kind: str, raw: str) -> int:
        d = hmac.new(self.salt, f"{kind}:{raw}".encode("utf-8"), hashlib.sha256).digest()
        return int.from_bytes(d[:8], "big")

    def _is_plausible_person_name(self, name: str) -> bool:
        if len(name) not in (2, 3):
            return False
        if name[0] not in SURNAMES:
            return False
        if name in NON_NAME_WORDS or any(w in name for w in NON_NAME_WORDS):
            return False
        if any(ch in NON_NAME_CHARS for ch in name):
            return False
        return True

    def _fake_name(self, raw_name: str) -> str:
        h = self._hash_int("name", raw_name)
        sn = SYNTH_SURNAMES[h % len(SYNTH_SURNAMES)]
        gn = SYNTH_GIVEN_NAMES[(h // 97) % len(SYNTH_GIVEN_NAMES)]
        return f"{sn}{gn}"

    def anonymize(self, text: str) -> str:
        if not text:
            return ""

        def _rep_tw_id(m):
            raw = m.group(1)
            h = self._hash_int("tw_id", raw)
            self.counts["tw_id"] += 1
            return f"Z1{h % 100000000:08d}"
        text = self.re_tw_id.sub(_rep_tw_id, text)

        def _rep_mobile(m):
            raw = "".join(m.groups())
            h = self._hash_int("mobile", raw)
            self.counts["mobile"] += 1
            return f"0900-{(h // 1000) % 1000:03d}-{h % 1000:03d}"
        text = self.re_mobile.sub(_rep_mobile, text)

        def _rep_email(m):
            raw = m.group(1).lower()
            h = self._hash_int("email", raw)
            self.counts["email"] += 1
            return f"contact.{h % 1000000:06d}@example.gov.tw"
        text = self.re_email.sub(_rep_email, text)

        def _rep_contact_prefix(m):
            prefix, sep, name = m.group(1), m.group(2), m.group(3)
            if not self._is_plausible_person_name(name):
                return m.group(0)
            self.counts["person_name"] += 1
            return f"{prefix}{sep}{self._fake_name(name)}"
        text = self.re_contact_prefix.sub(_rep_contact_prefix, text)

        def _rep_title_before(m):
            title, sep, name = m.group(1), m.group(2), m.group(3)
            if not self._is_plausible_person_name(name):
                return m.group(0)
            self.counts["person_name"] += 1
            return f"{title}{sep}{self._fake_name(name)}"
        text = self.re_title_before.sub(_rep_title_before, text)

        def _rep_title_after(m):
            name, sep, title = m.group(1), m.group(2), m.group(3)
            if not self._is_plausible_person_name(name):
                return m.group(0)
            self.counts["person_name"] += 1
            return f"{self._fake_name(name)}{sep}{title}"
        text = self.re_title_after.sub(_rep_title_after, text)

        def _rep_landline(m):
            pre, area, sep1, mid, sep2, tail = m.groups()
            h = self._hash_int("landline", f"{area}{mid}{tail}")
            self.counts["landline"] += 1
            return f"{pre}{area}{sep1}2300{sep2}{h % 10000:04d}"
        text = self.re_contact_landline.sub(_rep_landline, text)

        def _rep_plate(m):
            pre, plate = m.group(1), m.group(2)
            h = self._hash_int("plate", plate)
            self.counts["license_plate"] += 1
            return f"{pre}ZZZ-{9000 + (h % 1000):04d}"
        text = self.re_plate.sub(_rep_plate, text)

        return text


def main():
    p = argparse.ArgumentParser(description="框架一：原生純 Python 臺灣繁中去識別化工具")
    p.add_argument("--input", help="輸入純文字／Markdown 檔案")
    p.add_argument("--output", help="輸出已去識別化檔案")
    p.add_argument("--demo", action="store_true", help="執行示範測試")
    args = p.parse_args()

    engine = SyntheticPIIAnonymizer()
    if args.demo or not args.input:
        sample = (
            "本案由交通部高速公路局局長王大明主持，聯絡人：林美玲（電話：02-2909-6141、手機 0912-345-678、"
            "Email: ming.wang@freeway.gov.tw）。王大明局長表示，違規車輛車號 ABC-1234 之駕駛人身分證字號 A123456789 "
            "已依法通知；另本案亦參考白居易與蘇花改沿線紀錄。"
        )
        out = engine.anonymize(sample)
        print("=== [Native 原文] ===\n", sample)
        print("\n=== [Native 去識別化結果] ===\n", out)
        print("\n=== [取代統計] ===\n", dict(engine.counts))
        return

    with open(args.input, encoding="utf-8") as f:
        raw = f.read()
    cleaned = engine.anonymize(raw)
    out_path = args.output or (args.input + ".native.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(cleaned)
    print(f"[Native] ✅ 完成：{out_path} | 取代統計：{dict(engine.counts)}")


if __name__ == "__main__":
    main()
