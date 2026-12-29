'用户端 BFF(compat 层)按域拆分后的包'
from __future__ import annotations

# 导入即注册端点(顺序无关: 都挂在同一个 router 上)
from app.api.user_bff import account as _account  # noqa: F401
from app.api.user_bff import analysis as _analysis  # noqa: F401
from app.api.user_bff import market as _market  # noqa: F401
from app.api.user_bff import snapshot as _snapshot  # noqa: F401
from app.api.user_bff.common import router  # noqa: F401
