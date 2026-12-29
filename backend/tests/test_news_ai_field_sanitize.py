'AI 返回的 codes/names 结构畸形时不能污染存储, 也不能整批持久化失败'
from __future__ import annotations

from app.services import news_ai


def test_list_of_str_passes_through():
    assert news_ai._norm_str_list(["600519", "000001"], "codes") == ["600519", "000001"]


def test_bare_string_becomes_list_not_chars():
    """核心: 字符串**不能**被后续 join 逐字符拆成 '6,0,0,5,1,9'。"""
    assert news_ai._norm_str_list("600519", "codes") == ["600519"]

    assert news_ai._norm_str_list("600519,000001", "codes") == ["600519", "000001"]


def test_int_element_coerced_not_fatal():
    '整数元素原本让**整批** persist 抛 TypeError; 现在转成字符串'
    assert news_ai._norm_str_list([600519], "codes") == ["600519"]
    assert news_ai._norm_str_list(["600519", 300750], "codes") == ["600519", "300750"]


def test_junk_elements_dropped_with_log(caplog):
    """None/dict/list 元素丢弃, 但必须留下日志 —— 静默丢弃等于查不出问题。"""
    with caplog.at_level("WARNING"):
        got = news_ai._norm_str_list(["600519", None, {"a": 1}, ["x"]], "codes", "n1")
    assert got == ["600519"]
    assert any("codes" in r.getMessage() for r in caplog.records), \
        "丢弃非法元素必须有 WARNING 日志"


def test_non_sequence_rejected(caplog):
    """整个字段是 dict/数字时没有可用信息, 返回空表并告警。"""
    with caplog.at_level("WARNING"):
        assert news_ai._norm_str_list({"code": "600519"}, "codes", "n2") == []
        assert news_ai._norm_str_list(12345, "codes", "n3") == []
    assert len(caplog.records) >= 2


def test_empty_and_blank_are_empty_list():
    assert news_ai._norm_str_list(None, "codes") == []
    assert news_ai._norm_str_list("", "codes") == []
    assert news_ai._norm_str_list([], "codes") == []
    assert news_ai._norm_str_list(["", "  ", ","], "codes") == []


async def test_analyze_chunk_normalizes_malformed_fields(monkeypatch):
    """AI 吐字符串态 codes / 整数态 names, 出口必须已经是 list[str]。"""
    txt = ('[{"idx":0,"codes":"600519","names":"贵州茅台","concept":"白酒",'
           '"sentiment":"利好","category":"公司公告","score":8.5,"reason":"r"},'
           '{"idx":1,"codes":[300750],"names":[123],"concept":"电池",'
           '"sentiment":"利好","category":"行业动态","score":7,"reason":"r2"}]')

    async def fake_generate(messages, **kw):
        return txt

    monkeypatch.setattr(news_ai, "generate_ai_text", fake_generate)
    out = await news_ai._analyze_chunk([{"id": "a", "title": "t1"},
                                        {"id": "b", "title": "t2"}])
    assert out[0]["codes"] == ["600519"] and out[0]["names"] == ["贵州茅台"]
    assert out[1]["codes"] == ["300750"] and out[1]["names"] == ["123"]


def test_persist_survives_int_codes(tmp_path):
    """存储边界: 整数态 codes 曾让整批写入抛 TypeError, 现在必须落盘成功。"""
    recs = [
        {"news_id": "n1", "title": "t", "codes": [600519], "names": ["茅台"],
         "concept": "", "sentiment": "利好", "category": "其他", "score": 8.0, "reason": ""},
        {"news_id": "n2", "title": "t2", "codes": ["000001"], "names": ["平安银行"],
         "concept": "", "sentiment": "中性", "category": "其他", "score": 1.0, "reason": ""},
    ]
    assert news_ai.persist_analysis(str(tmp_path), recs) == 2
    df = news_ai.load_analysis(tmp_path).sort("news_id")
    assert df["codes"].to_list() == ["600519", "000001"]


def test_persist_does_not_explode_string_codes_into_chars(tmp_path):
    """存储边界: 字符串态 codes 不能存成 '6,0,0,5,1,9'(compat 会拆出 6 个假代码)。"""
    recs = [{"news_id": "n3", "title": "t", "codes": "600519", "names": "贵州茅台",
             "concept": "", "sentiment": "利好", "category": "其他",
             "score": 8.0, "reason": ""}]
    news_ai.persist_analysis(str(tmp_path), recs)
    df = news_ai.load_analysis(tmp_path)
    assert df["codes"][0] == "600519"
    assert df["names"][0] == "贵州茅台"
