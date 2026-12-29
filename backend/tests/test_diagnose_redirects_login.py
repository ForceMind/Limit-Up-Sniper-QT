from __future__ import annotations

import pathlib
import re


def test_diagnose_redirects_to_login_when_unauthenticated():
    src = (pathlib.Path(__file__).resolve().parents[1]
           / "user_frontend" / "index.html").read_text(encoding="utf-8")


    m = re.search(r"async diagnose\([^)]*\) \{(.*?)\n        \},", src, re.S)
    assert m, "diagnose() 方法未找到, 前端结构变了需要重新定位"
    body = m.group(1)
    assert "return this.openAuth('login')" in body, \
        "未登录点AI诊断必须跳转登录弹窗, 不能静默 return(按钮看起来像坏了)"
