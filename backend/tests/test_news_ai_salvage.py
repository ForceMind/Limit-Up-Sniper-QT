'AI 响应被截断时要**抢救已完成的对象**, 不能整块丢弃'
from __future__ import annotations

from app.services.news_ai import _extract_json, _salvage_objects


def test_normal_array_still_parses():
    """正常完整数组走原路径, 行为不变。"""
    txt = '[{"idx":0,"codes":["600519"],"score":8.5},{"idx":1,"codes":[],"score":0}]'
    got = _extract_json(txt)
    assert len(got) == 2
    assert got[0]["codes"] == ["600519"]


def test_array_with_surrounding_prose():
    txt = '好的, 分析如下:\n[{"idx":0,"score":7}]\n以上。'
    assert _extract_json(txt) == [{"idx": 0, "score": 7}]


def test_truncated_array_salvages_complete_objects():
    """核心场景: 缺右方括号, 最后一个对象写到一半 —— 前两个必须救回来。"""
    txt = ('[{"idx":0,"codes":["600519"],"sentiment":"利好","score":8.5},'
           '{"idx":1,"codes":["000001"],"sentiment":"中性","score":3},'
           '{"idx":2,"codes":["300750"],"senti')
    got = _extract_json(txt)
    assert len(got) == 2, "截断响应里已完整的两个对象应当被救回"
    assert [o["idx"] for o in got] == [0, 1]
    assert got[1]["sentiment"] == "中性"


def test_braces_inside_strings_do_not_break_scan():
    """reason 里出现 {}/引号 时不能数错嵌套。"""
    txt = ('[{"idx":0,"reason":"利好{强烈}, 含\\"引号\\"与右括号}","score":9},'
           '{"idx":1,"reason":"普通","score":')
    got = _extract_json(txt)
    assert len(got) == 1
    assert got[0]["idx"] == 0
    assert "引号" in got[0]["reason"]


def test_nested_object_counted_correctly():
    txt = '[{"idx":0,"extra":{"a":{"b":1}},"score":5},{"idx":1,'
    got = _extract_json(txt)
    assert len(got) == 1
    assert got[0]["extra"]["a"]["b"] == 1


def test_no_json_at_all_returns_empty():
    assert _extract_json("服务器繁忙, 请稍后重试") == []
    assert _extract_json("") == []


def test_partial_first_object_yields_nothing():
    """只有半个对象时不能瞎救 —— 宁可返回空也不能造出残缺记录。"""
    assert _salvage_objects('[{"idx":0,"codes":["6005') == []


def test_malformed_object_skipped_not_fatal():
    """中间夹一个坏对象, 其余仍要救出来。"""
    txt = '[{"idx":0,"score":1},{bad json},{"idx":2,"score":3}]'
    got = _extract_json(txt)
    assert [o["idx"] for o in got] == [0, 2]


def test_salvage_ignores_non_dict_top_level():
    """数组里混进非对象元素不该炸。"""
    assert _salvage_objects('[1, 2, {"idx":0}]') == [{"idx": 0}]
