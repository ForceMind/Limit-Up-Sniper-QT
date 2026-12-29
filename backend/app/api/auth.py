'访问认证 API'
from __future__ import annotations

import logging
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from threading import Lock

from fastapi import APIRouter, Body, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.services import auth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE_NAME = "tf_session"
_COOKIE_MAX_AGE = 30 * 24 * 3600  # 与 SESSION_TTL 一致


FRONT_COOKIE_NAME = "tf_front_token"


def _cookie_secure(request: Request | None = None) -> bool:
    '会话 Cookie 是否加 Secure(仅 HTTPS 传输)'
    forced = os.getenv("COOKIE_SECURE", "").strip().lower()
    if forced in ("1", "true", "yes", "on"):
        return True
    if forced in ("0", "false", "no", "off"):
        return False
    if request is None:
        return False        # 拿不到请求(理论上不该发生)时按安全可用性一侧: 不加
    return _request_is_https(request)


def _request_is_https(request: Request) -> bool:
    '这次请求在客户端那一端是不是 HTTPS'
    try:
        ident = client_identity(request)   # 同文件内, 见其 docstring 的信任规则
        if ident.forwarded:      # 来自可信代理的转发请求, 其 XFP 可信
            xfp = request.headers.get("x-forwarded-proto", "")
            if xfp:
                return xfp.split(",")[0].strip().lower() == "https"
    except Exception:            # 判定失败不该让登录整个不可用
        logger.debug("协议判定失败, 按非 HTTPS 处理", exc_info=True)
    return request.url.scheme == "https"

# 限流: { ip: (fail_count, lock_until_ts) }
_fail_counter: dict[str, tuple[int, float]] = defaultdict(lambda: (0, 0.0))
_fail_lock = Lock()
_MAX_FAILS = 5
_LOCK_SECONDS = 300


def _parse_trusted_proxies() -> list:
    """解析 TRUSTED_PROXIES(逗号分隔 IP/CIDR)。默认只信回环 —— Docker 网关/反代
    必须显式配置(防同宿主机任意容器伪造转发头)。非法项启动即告警并忽略。"""
    import ipaddress
    raw = os.environ.get("TRUSTED_PROXIES", "127.0.0.1,::1")
    nets = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            nets.append(ipaddress.ip_network(tok, strict=False))
        except ValueError:
            logger.warning("TRUSTED_PROXIES 含非法项, 忽略: %s", tok)
    if not nets:
        nets = [ipaddress.ip_network("127.0.0.1/32"), ipaddress.ip_network("::1/128")]
    return nets


_TRUSTED_PROXIES = _parse_trusted_proxies()
# 仅当运维确认上游确实是 Cloudflare(或反代保证清洗重写该头)时开启。默认关。
_TRUST_CF = os.environ.get("TRUST_CF_CONNECTING_IP", "").strip().lower() in ("1", "true", "yes")


def _ip_in(ip_str: str, nets: list) -> bool:
    import ipaddress
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip in n for n in nets)


def _is_loopback(ip_str: str) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address(ip_str).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class ClientIdentity:
    '请求来源身份'
    peer_ip: str
    client_ip: str
    forwarded: bool


def client_identity(request: Request) -> ClientIdentity:
    '按标准可信代理规则解析来源身份, 杜绝伪造 X-Forwarded-For 绕过'
    peer = request.client.host if request.client else "unknown"
    if not _ip_in(peer, _TRUSTED_PROXIES):
        return ClientIdentity(peer_ip=peer, client_ip=peer, forwarded=False)

    cf = request.headers.get("cf-connecting-ip", "").strip() if _TRUST_CF else ""
    xff = request.headers.get("x-forwarded-for", "")
    chain = [p.strip() for p in xff.split(",") if p.strip()]
    has_headers = bool(cf or chain)
    if not has_headers:
        # 可信 peer 但无转发头 = 该 peer 自己直连(如容器内回环)
        return ClientIdentity(peer_ip=peer, client_ip=peer, forwarded=False)

    if cf:
        client = cf
    else:
        client = chain[0]   # 兜底: 全链可信时取最左原始
        for hop in reversed(chain):
            if not _ip_in(hop, _TRUSTED_PROXIES):
                client = hop
                break
    return ClientIdentity(peer_ip=peer, client_ip=client, forwarded=True)


def _client_ip(request: Request) -> str:
    """限流/封禁用: 解析后的真实客户端 IP。"""
    return client_identity(request).client_ip


def _is_direct_local(request: Request) -> bool:
    'setup / 未初始化放行门: 必须是**直连的回环**请求(未经任何代理转发)'
    ident = client_identity(request)
    return (not ident.forwarded) and _is_loopback(ident.peer_ip)


def _rl_key(ip: str, scope: str) -> str:
    return f"{scope}:{ip}"


def _check_login_rate_limit(ip: str, scope: str = "admin") -> None:
    '登录失败限流检查, 触发则抛 429'
    with _fail_lock:
        count, until = _fail_counter.get(_rl_key(ip, scope), (0, 0.0))
        now = time.time()
        if until > now:
            wait = int(until - now)
            raise HTTPException(
                status_code=429,
                detail=f"尝试次数过多, 请 {wait} 秒后重试",
            )


def _record_login_fail(ip: str, scope: str = "admin") -> None:
    '记录一次失败(注册域是每次尝试都记), 达阈值则锁定'
    with _fail_lock:
        key = _rl_key(ip, scope)
        count, until = _fail_counter.get(key, (0, 0.0))
        if until and time.time() >= until:
            count, until = 0, 0.0      # 上一轮锁定已服刑完毕, 重新计数
        count += 1
        if count >= _MAX_FAILS:
            until = time.time() + _LOCK_SECONDS
            logger.warning("认证限流锁定 scope=%s ip=%s 连续失败 %d 次", scope, ip, count)
        _fail_counter[key] = (count, until)


def _clear_login_fails(ip: str, scope: str = "admin") -> None:
    """登录成功后清除该 IP 在**本域**的失败计数(不跨域清零)。"""
    with _fail_lock:
        _fail_counter.pop(_rl_key(ip, scope), None)


_captcha_store: dict[str, tuple[int, float]] = {}   # {id: (answer, expires_ts)}
_captcha_lock = Lock()
_CAPTCHA_TTL = 300
_CAPTCHA_MAX = 2000


def _captcha_new() -> tuple[str, str]:
    import secrets as _secrets

    a, b = _secrets.randbelow(20) + 1, _secrets.randbelow(20) + 1
    if _secrets.randbelow(2) and a >= b:
        question, answer = f"{a} - {b} = ?", a - b
    else:
        question, answer = f"{a} + {b} = ?", a + b
    cid = _secrets.token_urlsafe(16)
    now = time.time()
    with _captcha_lock:
        # 先清过期; 仍超容量则拒绝最旧的(FIFO 淘汰, 防恶意刷题占内存)
        expired = [k for k, (_, exp) in _captcha_store.items() if exp <= now]
        for k in expired:
            _captcha_store.pop(k, None)
        while len(_captcha_store) >= _CAPTCHA_MAX:
            _captcha_store.pop(next(iter(_captcha_store)), None)
        _captcha_store[cid] = (answer, now + _CAPTCHA_TTL)
    return cid, question


def _captcha_verify(cid: str, answer_raw: str) -> bool:
    """校验并销毁(一次性)。错误/过期/不存在都返回 False。"""
    with _captcha_lock:
        item = _captcha_store.pop(cid or "", None)
    if not item:
        return False
    answer, expires = item
    if time.time() > expires:
        return False
    try:
        return int(str(answer_raw).strip()) == answer
    except (TypeError, ValueError):
        return False


# ================================================================
# 端点
# ================================================================

class PasswordIn(BaseModel):
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    # 前端用户域(原涨停狙击手 frontend scope): scope="frontend" 时走多用户 token 登录
    scope: str = ""
    username: str = ""


class RegisterIn(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    # 验证码(评审R5 #4): GET /api/auth/captcha 取题, 注册必须带答案
    captcha_id: str = Field(default="", max_length=64)
    captcha_answer: str = Field(default="", max_length=16)


class ChangePasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


@router.get("/status")
def auth_status(request: Request) -> dict:
    """认证状态: 是否已设密码 + 当前请求是否已登录。"""
    token = request.cookies.get(COOKIE_NAME)
    return {
        "configured": auth.is_configured(),
        "authenticated": bool(token and auth.is_valid_session(token)),
    }


class AdminAccountIn(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    new_password: str = Field(default="", max_length=128)
    current_password: str = Field(min_length=1, max_length=128)


@router.get("/admin-account")
def get_admin_account(request: Request) -> dict:
    """读当前管理员用户名(供设置页回填)。

    必须已登录管理员会话: 用户名=一半登录凭证, 而 /api/auth/* 不走全局鉴权
    中间件(公网可直达), 端点不自己验会话就等于把用户名公开。
    """
    token = request.cookies.get(COOKIE_NAME)
    if not (token and auth.is_valid_session(token)):
        raise HTTPException(status_code=401, detail="需先登录管理员会话")
    return {"ok": True, "username": auth.get_admin_username()}


@router.post("/admin-account")
def update_admin_account(req: AdminAccountIn, request: Request) -> dict:
    '修改管理员账号(用户名必填; 新密码可选)'
    token = request.cookies.get(COOKIE_NAME)
    if not (token and auth.is_valid_session(token)):
        raise HTTPException(status_code=401, detail="需先登录管理员会话")
    ip = _client_ip(request)
    _check_login_rate_limit(ip)
    # 纯验证不建会话(否则每次重新认证都留下孤儿session); 错误密码计入失败限流
    if not auth.verify_password(req.current_password):
        _record_login_fail(ip)
        raise HTTPException(status_code=401, detail="当前密码错误")
    _clear_login_fails(ip)
    # 先做全部校验, 再落任何变更(评审R5 D): 否则新密码过短返回400时用户名已被改掉
    if req.new_password and len(req.new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码至少 6 位")
    auth.set_admin_username(req.username)
    if req.new_password:
        auth.set_password(req.new_password)
    return {"ok": True, "username": req.username, "password_changed": bool(req.new_password)}


@router.post("/setup")
def setup_password(req: PasswordIn, request: Request) -> dict:
    """首次设置访问密码。仅限本机/内网请求(防公网抢占)。

    若已设置过密码, 返回 409(改密码走 /change-password)。
    """
    # 关键: 只有直连回环(SSH进容器/本机)能设密码。经代理转发的公网请求即使伪造
    # XFF:127.0.0.1 也过不了(forwarded=True)。自动化设密码走 env bootstrap。
    ident = client_identity(request)
    if not _is_direct_local(request):
        logger.warning("setup 被拒绝: peer=%s client=%s forwarded=%s",
                       ident.peer_ip, ident.client_ip, ident.forwarded)
        raise HTTPException(
            status_code=403,
            detail="首次设置密码仅允许本机直连(SSH 进容器/本机),或通过环境变量 bootstrap 设置",
        )

    if auth.is_configured():
        raise HTTPException(status_code=409, detail="密码已设置,如需修改请登录后使用改密码功能")

    auth.set_password(req.password)
    logger.info("访问密码已设置, 来源 peer %s", ident.peer_ip)
    return {"ok": True, "configured": True}


@router.post("/login")
def login(req: LoginIn, request: Request, response: Response) -> dict:
    '登录: 密码 → 会话 token(写 HttpOnly cookie)'
    ip = _client_ip(request)

    # ---- 前端用户域(多用户, httpOnly cookie; 限流独立 front 域, 评审R5 #4) ----
    if req.scope == "frontend":
        _check_login_rate_limit(ip, scope="front")
        from app.services import frontend_users
        data_dir = request.app.state.repo.store.data_dir
        result = frontend_users.login(
            data_dir, req.username, req.password,
            ip=ip, ua=request.headers.get("user-agent", ""))
        if result.get("status") != "ok":
            _record_login_fail(ip, scope="front")
            raise HTTPException(status_code=401, detail=result.get("reason", "用户名或密码错误"))
        # 只清 front 域计数 —— 不再能借前端登录成功清掉管理域的猜密码计数(评审R5 #4)
        _clear_login_fails(ip, scope="front")


        response.set_cookie(
            key=FRONT_COOKIE_NAME, value=result["token"],
            max_age=frontend_users.TOKEN_TTL, httponly=True,
            samesite="lax", path="/", secure=_cookie_secure(request),
        )
        return {"ok": True, "username": result["username"]}

    _check_login_rate_limit(ip, scope="admin")
    if not auth.is_configured():
        raise HTTPException(status_code=409, detail="尚未设置访问密码")

    # 管理域: 用户名+密码双因子(用户名默认 admin, 设置页可改)
    token = auth.verify_and_create_session(req.password, username=req.username or "admin")
    if not token:
        _record_login_fail(ip, scope="admin")
        raise HTTPException(status_code=401, detail="密码错误")

    _clear_login_fails(ip, scope="admin")
    # HttpOnly: 防 XSS 窃取; SameSite=Lax: 防 CSRF; Path=/: 全站生效
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
        secure=_cookie_secure(request),
    )
    return {"ok": True, "authenticated": True}


@router.get("/captcha")
def captcha(request: Request) -> dict:
    """注册验证码发题(评审R5 #4)。被 reg 域锁定的 IP 不发题(防锁定期囤题);
    发题本身不计数(计数在注册尝试时记), 题库有容量上限+过期防内存耗尽。"""
    ip = _client_ip(request)
    _check_login_rate_limit(ip, scope="reg")
    cid, question = _captcha_new()
    return {"captcha_id": cid, "question": question}


@router.post("/register")
def register(req: RegisterIn, request: Request, response: Response) -> dict:

    ip = _client_ip(request)
    _check_login_rate_limit(ip, scope="reg")
    _record_login_fail(ip, scope="reg")   # 每次注册尝试都计数(成败皆记), 防批量注册
    if not _captcha_verify(req.captcha_id, req.captcha_answer):
        raise HTTPException(status_code=400, detail="验证码错误或已过期, 请刷新重试")
    from app.services import frontend_users
    data_dir = request.app.state.repo.store.data_dir
    result = frontend_users.register(
        data_dir, req.username, req.password,
        ip=ip, ua=request.headers.get("user-agent", ""))
    if result.get("status") != "ok":
        raise HTTPException(status_code=400, detail=result.get("reason", "注册失败"))
    # 同 login: httpOnly cookie 承载, 响应体不回吐明文 token(见 login 里的说明)。
    response.set_cookie(
        key=FRONT_COOKIE_NAME, value=result["token"],
        max_age=frontend_users.TOKEN_TTL, httponly=True,
        samesite="lax", path="/", secure=_cookie_secure(request),
    )
    return {"ok": True, "username": result["username"]}


@router.post("/logout")
def logout(request: Request, response: Response,
           payload: dict | None = Body(default=None)) -> dict:
    '注销会话'
    scope = str((payload or {}).get("scope") or "").strip().lower()
    do_admin = scope in ("", "admin")
    do_front = scope in ("", "frontend")

    token = request.cookies.get(COOKIE_NAME) if do_admin else None
    if token:
        auth.revoke_session(token)


    front_tokens = []
    if do_front:
        _cookie_tok = request.cookies.get(FRONT_COOKIE_NAME, "")
        if _cookie_tok:
            front_tokens.append(_cookie_tok)
        authz = request.headers.get("authorization", "")


        if authz.lower().startswith("bearer "):
            _hdr_tok = authz[7:].strip()
            if _hdr_tok and _hdr_tok not in front_tokens:
                front_tokens.append(_hdr_tok)
    for _tok in front_tokens:


        try:
            from app.services import frontend_users
            frontend_users.revoke_token(request.app.state.repo.store.data_dir, _tok)
        except Exception as e:
            logger.exception("前端用户 token 撤销失败, 拒绝报成功")
            raise HTTPException(
                status_code=500,
                detail="退出未完成: 服务端撤销会话失败, 你仍处于登录状态, 请重试") from e
    if do_admin:
        response.delete_cookie(key=COOKIE_NAME, path="/")
    if do_front:
        response.delete_cookie(key=FRONT_COOKIE_NAME, path="/")
    return {"ok": True, "scope": scope or "all"}


@router.post("/session/upgrade")
def upgrade_session(request: Request, response: Response) -> dict:

    authz = request.headers.get("authorization", "")
    if not authz.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="缺少 Bearer token")
    token = authz[7:].strip()
    from app.services import frontend_users
    username = frontend_users.verify_token(request.app.state.repo.store.data_dir, token)
    if not username:
        # 老 token 已过期/被撤销 → 让前端清掉本地残留, 走正常登录
        raise HTTPException(status_code=401, detail="登录态已失效, 请重新登录")
    response.set_cookie(
        key=FRONT_COOKIE_NAME, value=token,
        max_age=frontend_users.TOKEN_TTL, httponly=True,
        samesite="lax", path="/", secure=_cookie_secure(request),
    )
    logger.info("前端用户会话已升级为 cookie: %s", username)
    return {"ok": True, "username": username}


@router.post("/change-password")
def change_password(req: ChangePasswordIn, request: Request) -> dict:
    """修改密码: 需验证旧密码, 成功后所有会话失效(含当前, 需重新登录)。"""
    token = request.cookies.get(COOKIE_NAME)
    if not (token and auth.is_valid_session(token)):
        raise HTTPException(status_code=401, detail="请先登录")

    if not auth.is_configured():
        raise HTTPException(status_code=409, detail="尚未设置访问密码")

    # 验证旧密码
    new_token = auth.verify_and_create_session(req.old_password)
    if not new_token:
        ip = _client_ip(request)
        _record_login_fail(ip)
        raise HTTPException(status_code=401, detail="旧密码错误")
    # 临时 token 用完即弃
    auth.revoke_session(new_token)

    # 改密码(set_password 会清空所有会话)
    auth.set_password(req.new_password)
    return {"ok": True, "message": "密码已修改, 请重新登录"}
