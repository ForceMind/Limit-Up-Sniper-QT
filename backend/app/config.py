"""全局配置 — 从环境变量 / .env 读取。"""
from __future__ import annotations

import sys
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


_IS_FROZEN = getattr(sys, "frozen", False)


def _user_data_root() -> Path:
    '桌面版用户数据根目录'
    # 打包桌面版: exe 同级的 data/ 子目录 (与程序同一总目录, 覆盖安装不丢数据)
    if _IS_FROZEN:
        exe_dir = Path(sys.executable).resolve().parent
        return exe_dir / "data"

    # 开发模式: 项目根 data/
    return _PROJECT_ROOT / "data"


def _resource_root() -> Path:
    """只读资源根目录。

    frozen: PyInstaller 解压目录 (_MEIPASS)
    非 frozen: 项目根目录 (源码树)
    """
    if _IS_FROZEN:
        # sys._MEIPASS 是 PyInstaller 注入的解压根
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent.parent


def _project_root() -> Path:
    """项目根目录 (非 frozen 用)。"""
    return Path(__file__).resolve().parent.parent.parent


_PROJECT_ROOT = _project_root()
_RESOURCE_ROOT = _resource_root()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_RESOURCE_ROOT / ".env") if not _IS_FROZEN else ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 数据源

    # Data provider: "biying"(必盈, 默认)
    data_provider: str = "biying"
    biying_license: str = Field(default="", description="必盈 license, 也可用环境变量 BIYING_LICENSE")

    # AI(默认 DeepSeek, 与 .env.example / 实际使用一致; 空 key = 默认关闭 AI)
    # 曾默认第三方代理 api.alysc.top/gpt-5.5, 与文档不符, 新用户只设key会连错地址。
    ai_provider: str = "openai_compat"
    ai_base_url: str = "https://api.deepseek.com/v1"
    ai_api_key: str = ""
    ai_model: str = "deepseek-v4-flash"
    ai_codex_command: str = "codex"


    ai_api_style: str = "chat"


    ai_sequential: bool | None = None


    ai_peak_pricing: bool = True
    ai_peak_windows: str = "09:00-12:00,14:00-18:00"


    nn_resolver_source: str = "legacy"

    ai_daily_budget_cny: float = 6.0
    ai_daily_max_calls: int = 1500
    # 可延迟任务(积压补跑/历史回填)最多用掉额度的比例, 其余留给交易依赖的调用。
    ai_deferrable_ratio: float = 0.6
    # 默认浏览器风格 UA,绕过 Cloudflare 等 CDN/WAF 的 Bot 拦截(Issue #8)。
    # 用户可在 AI 设置页按需修改。
    ai_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )

    # Server
    host: str = "0.0.0.0"
    port: int = 3018
    log_level: str = "INFO"


    enable_api_docs: bool = False
    enable_demo_endpoints: bool = False


    backtest_range_guard: bool = False


    auth_password: str = ""

    # Data — frozen: exe 同级 data/ 子目录; 非 frozen: 项目根 data/
    # (均可被环境变量 DATA_DIR 覆盖, pydantic-settings 自动注入)
    data_dir: Path = _user_data_root()

    # tiers.yaml 路径 — frozen: 资源目录内; 非 frozen: 项目根目录
    tiers_yaml: Path = _RESOURCE_ROOT / "tiers.yaml" if _IS_FROZEN else _PROJECT_ROOT / "tiers.yaml"

    # 静态文件(前端 dist) — frozen: 资源目录的 static/; 非 frozen: frontend/dist
    static_dir: Path = _RESOURCE_ROOT / "static" if _IS_FROZEN else (_PROJECT_ROOT / "frontend" / "dist")

    @model_validator(mode="after")
    def _resolve_paths(self) -> Settings:
        """确保 data_dir 是绝对路径（环境变量传入的相对路径基于项目根目录解析）。"""
        if not self.data_dir.is_absolute():
            # 相对路径基于项目根目录解析，而非 CWD
            self.data_dir = (_PROJECT_ROOT / self.data_dir).resolve()
        return self

settings = Settings()
