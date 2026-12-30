# 系统架构

Limit-Up-Sniper-QT 是面向 A 股研究和模拟交易的应用，采用 FastAPI 后端、React 管理端及 Vue 桌面端和移动端。

## 应用入口

后端入口为 `backend/app/main.py`，通过 `lifespan` 初始化数据仓库、策略引擎及相关服务。默认本地服务地址为 `http://127.0.0.1:3018`。

| 界面 | 访问入口 | 源码入口 |
|---|---|---|
| 管理端 | `/admin/`，可配置 | `frontend/src/main.tsx`、`frontend/src/router.tsx` |
| 桌面用户端 | `/`，桌面设备 | `backend/user_frontend_desktop/src/main.ts`、`backend/user_frontend_desktop/src/router/index.ts` |
| 移动用户端 | `/`，移动设备 | `backend/user_frontend/index.html` |

管理端和桌面端分别构建到各自的 `dist` 目录。移动端直接提供 HTML 和静态资源。后端根据请求路径和设备类型分派页面，桌面构建产物缺失时回落到移动端。

## 核心业务数据流

### 行情与指标

1. `backend/app/data_providers/` 提供行情接入能力。
2. `backend/app/jobs/daily_pipeline.py` 编排日线同步和指标更新。
3. `backend/app/datacore/repository.py` 管理数据目录、Parquet 文件和行情查询。
4. `backend/app/indicators/pipeline.py` 计算指标，生成按日期分区的 `kline_daily_enriched` 数据。

### 选股与回测

- `backend/app/services/screener.py` 提供选股预设及指标数据加载。
- `backend/app/strategy/engine.py` 加载并执行策略。
- `backend/app/strategy/builtin/` 保存公开示例策略。
- `backend/app/backtest/strategy.py` 将策略条件转换为回测信号。
- `backend/app/backtest/engine.py` 执行模拟撮合和组合计算。

策略列表、策略详情及回测调用使用统一的策略标识。

### 模型与模拟账户

`backend/app/services/quant_models.py` 管理模型元数据和候选模型。同目录下的 `paper_account.py` 管理模拟账户，`follow_engine.py` 处理模拟跟随逻辑。

用户端由 `backend/app/api/user_bff/snapshot.py` 聚合数据，通过 `/api/front/snapshot` 和 `/api/front/public_snapshot` 提供登录用户及公开预览所需的快照。

### 可选模型适配

`backend/app/services/nn_resolver.py` 定义可选模型组件的加载入口。需要扩展时，可通过 `QT_PRIVATE_MODELS_PACKAGE` 指定可信的本地 Python 包。

模型研究报告由 `backend/app/api/qtadmin.py` 的模型结构接口读取。未配置报告时返回不可用状态，读取失败时返回明确错误。

## 数据与运行边界

- 初始安装不附带行情、模型权重和交易历史。
- 行情同步需要使用者自行配置合法数据来源。
- 账户交易、跟随和调仓使用本地模拟账本。
- 模型产物、运行数据、密钥和个人配置应保留在版本控制之外。
- 本地启动、构建及验证命令见 [README.md](README.md)。
