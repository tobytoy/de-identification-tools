"""
pytest 測試範例：驗證雙去識別化引擎（native / presidio）與 Rich 雙輸出 Logger。
執行方式：
  conda activate toby
  pytest
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from rich.table import Table

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from logger import ANSI_ESCAPE_RE, setup_dual_logger
from pii_native import SyntheticPIIAnonymizer
from pii_presidio import PresidioTaiwanAnonymizer

SAMPLE_TEXT = (
    "交通部公路局新聞稿：承辦人王小明先生（聯絡電話：02-2307-0123，手機 0912-345-678，"
    "信箱 ming.wang@thb.gov.tw）表示，車號 ABC-1234 之駕駛人陳大華（身分證字號 A123456789）"
    "已由科長林美玲協助辦理，並再次通知王小明先生確認。"
)


@pytest.fixture(params=["native", "presidio"])
def anonymizer(request):
    """參數化 fixture：讓同一組測試自動對 native 與 presidio 兩套引擎各跑一次。"""
    if request.param == "native":
        return SyntheticPIIAnonymizer(salt="UNIT-TEST-SALT-2026")
    return PresidioTaiwanAnonymizer(salt="UNIT-TEST-SALT-2026", use_spacy_ner=False)


def test_six_taiwan_pii_types_removed(anonymizer):
    """確認六大臺灣個資皆已移除，且不殘留原始敏感字串。"""
    cleaned = anonymizer.anonymize(SAMPLE_TEXT)

    for raw_pii in [
        "A123456789",
        "0912-345-678",
        "2307-0123",
        "ming.wang@thb.gov.tw",
        "王小明",
        "林美玲",
        "ABC-1234",
    ]:
        assert raw_pii not in cleaned, f"原始個資未去識別化: {raw_pii}"

    # 應保留機關名稱、職稱與市話區碼
    assert "交通部公路局" in cleaned
    assert "承辦人" in cleaned
    assert "科長" in cleaned
    assert "02-" in cleaned


def test_deterministic_consistency_and_salt_isolation():
    """同一人名在全文應映射到相同假名；不同 salt 則應產生不同假名。"""
    eng_a = SyntheticPIIAnonymizer(salt="SALT-A")
    eng_b = SyntheticPIIAnonymizer(salt="SALT-B")

    text = "承辦人：王小明表示，已回報聯絡人：王小明處理。"
    out_a = eng_a.anonymize(text)
    out_b = eng_b.anonymize(text)

    # 全文兩處「王小明」替換後的假名必須一致
    fake_name_a = eng_a._fake_name("王小明")
    assert out_a.count(fake_name_a) == 2

    # 不同 salt 的合成結果應不同
    assert out_a != out_b


@pytest.mark.parametrize(
    "safe_text",
    [
        "交通部高速公路局與臺北市政府共同推動智慧運輸計畫。",
        "中央氣象署提醒民眾注意颱風動態，相關資訊請見本署網站。",
    ],
)
def test_no_false_positive_on_agency_or_place_names(anonymizer, safe_text):
    """公部門機關名稱與地名不應被誤判為人名。"""
    cleaned = anonymizer.anonymize(safe_text)
    assert cleaned == safe_text


def test_dual_logger_writes_clean_utf8_file(tmp_path):
    """確認 Rich 雙輸出 Logger 會同步寫入純文字 log 檔，且不含 ANSI 色碼。"""
    log_file = tmp_path / "run.log"
    logger, console = setup_dual_logger(log_file=log_file, level="INFO")

    console.banner("測試標題", "測試副標")
    logger.info("[success]測試完成[/success] 來源=[path]/tmp/demo[/path]")

    table = Table(title="測試表")
    table.add_column("欄位")
    table.add_row("數值A")
    console.print(table)

    content = log_file.read_text(encoding="utf-8")
    assert "測試標題" in content
    assert "測試完成" in content
    assert "數值A" in content
    assert "[success]" not in content
    assert ANSI_ESCAPE_RE.search(content) is None
