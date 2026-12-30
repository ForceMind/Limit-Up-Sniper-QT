# Limit-Up-Sniper-QT

[项目记忆](MEMORY.md) · [系统架构](ARCHITECTURE.md) · [接手记录](HANDOFF.md) · [变更记录](CHANGELOG.md) · [协作约定](AGENTS.md)

涨停狙击手 QT · 0.1.349。面向 A 股研究和模拟交易，包含 React 管理端、Vue 移动端和桌面端、FastAPI 后端、数据同步、选股、策略回测、模型管理、交易模拟、跟随与风险控制。

## 本地运行

建议用 Python 3.12、uv、Node.js 22 和 pnpm。复制根目录的 `.env.example` 为 `.env`，设置自己的强密码 `AUTH_PASSWORD`。只在首次初始化时读取，已有密码不会被覆盖。请使用空的数据目录，避免直接挂载已有系统的数据。

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ../backend/user_frontend_desktop
pnpm install --frozen-lockfile
pnpm build
cd ..
uv sync --frozen --extra dev --no-install-project
uv run --no-sync python -m uvicorn app.main:app --host 127.0.0.1 --port 3018
```

- 管理端 [http://127.0.0.1:3018/admin/](http://127.0.0.1:3018/admin/) 默认管理员名为 `admin`。用户端 [http://127.0.0.1:3018/](http://127.0.0.1:3018/) 按设备选择桌面或移动界面，用户账户单独注册。移动端无需构建。
- 本地开发可用 `dev.sh` 或 `dev.ps1`。容器方式在配置好根目录的 `.env` 后运行 `docker compose up --build`，默认只绑定回环地址。Windows 桌面打包入口是 `packaging/sniper.spec`，需先完成两项前端构建。
- 不配置模型、券商或云端凭据也可构建和运行。首次启动没有行情、交易记录或历史模型。通过数据设置配置自己的行情源与授权，再同步数据。必盈使用 `BIYING_LICENSE`。扩展数据可以本地导入。自备的席位映射放在 `data/imports/lhb_seats.json`。不提供行情转售、交易建议或收益承诺。
- 管理端选股和模型库提供六个带“示例”标识的指标规则，可结合本地行情选股、回测并查看模拟账户。示例标识使用独立的 `example_` 前缀。模型播种只创建候选，沿用模型上架校验。导入模型时也需要对应的策略实现和产物。
- AI 分析按需设置自己的服务地址、模型与密钥。默认限额如下。

```dotenv
AI_DAILY_BUDGET_CNY=6.0
AI_DAILY_MAX_CALLS=1500
```

## 模型和模拟交易边界

本仓不包含专有模型、权重、研究数据、自动评分规则或券商下单实现。账户下单、外部目标组合调仓和跟随均写入本地模拟账本。历史补录需显式授权，使用提交时的行情，无法代替历史回测。模型评分、神经元历史和研究看板可读取自备数据，不会生成虚假结果。

- 选股引擎、回测、市场宽度、板块涨跌排名、模型元数据、产物校验与模拟账户可独立使用。市场状态展示基于近五日涨跌中位数和涨跌家数，行业轮动显示两日名次变化。示例规则和公开统计与自定义模型信号可能不同。
- 专属推理、训练与进化、盘中自动信号、择时、概念阶段分类及部分解释功能需要本地模型实现。未配置时返回不可用状态、空历史或缺少产物说明。应通过可信本地 Python 包接入，设置进程环境变量 `QT_PRIVATE_MODELS_PACKAGE` 为包的导入名。该包会在应用进程内执行，仅加载自己信任的实现。各服务调用签名见 `backend/app/services/nn_resolver.py` 及其调用方，合成接口测试见 `backend/tests/test_neural_adapter.py`。
- 盘中提供方的 `intraday_signal.close_positions(app_state, data_dir)` 可在开仓检查之前处理退出，`poll_once(app_state, data_dir)` 在通过检查后处理开仓。模型文件吸收检查内容摘要与伴随声明，并由提供方的 `artifacts.validate_gate(payload)` 进行专属校验。
- 远程任务需要单独配置 `REMOTE_API_KEY`。本仓不附带外部更新、备份或部署代理。需要此类代理的按钮不会自行完成更新或重启。迁移需要操作者自备目标实例、独立挂载目录和重启机制。
- 运行时数据、密钥、备份和个人模型都应留在版本控制之外。

## 验证

在 `backend` 内运行 `uv run --no-sync pytest tests`。Windows 进程诊断用例需要可选的 psutil，路径保护测试需要允许创建符号链接或 NTFS 目录联接。前端在 `frontend` 内运行 `pnpm test` 和 `pnpm build`，在 `backend/user_frontend_desktop` 内运行 `pnpm build`。在根目录运行 `python scripts/check_user_frontend.py` 检查移动端内联脚本。

公开版回归覆盖六个示例的策略详情与合成行情回测（`backend/tests/test_public_examples.py`），以及模型结构页所用接口的未配置、读取失败与有效报告响应（`backend/tests/test_model_structure.py`）。移动端历史成交与已清仓记录按上海自然日筛选，在根目录运行 `node --test backend/tests/mobile_dates.test.mjs` 验证跨时区和跨日边界。

### Linux CPU 合成推理

从 GitHub Actions 手动运行 [Synthetic CPU inference](https://github.com/ForceMind/Limit-Up-Sniper-QT/actions/workflows/synthetic-cpu.yml)。工作流使用标准 `ubuntu-24.04` 运行器和固定版本的 NumPy、threadpoolctl，通过 QT 可选模型解析器加载测试用提供方。

每组处理 5,200 行确定性合成行情和种子生成的假权重。工作流比较批量 32、256、5,200 与 1、4 个逻辑 CPU 和对应 BLAS 线程，校验数值、接口和异常输入，并在运行摘要报告耗时、吞吐、进程 CPU 时间、CPU 占用及峰值 RSS。结果仅适用于该合成负载和当次运行环境。复查基线见 [接手记录](HANDOFF.md)。

### Linux CPU 随机网格压力测试

[Synthetic random grid CPU stress](https://github.com/ForceMind/Limit-Up-Sniper-QT/actions/workflows/synthetic-grid-stress.yml) 是独立的手动工作流。它通过可选模型解析器执行固定种子的随机网格、假权重和索引，测量邻域、跨步状态扫描、条件取值、投影、激活及全量归约。中档执行一轮，高档将首轮输出送入第二轮。

设计维度和复算命令见 [接手记录](HANDOFF.md#linux-cpu-随机网格压力测试)。工作流校验缩小版高精度参考、完整负荷的两路与阶段效果、重复输出和分块一致性。只输出汇总，每组预热一次、计时三次，报告中位数及范围。显式数组字节与 Linux 进程峰值 RSS 分别记录，结果仅适用于当次合成负荷和运行器。

项目遵循 [MIT 许可证](LICENSE)。移动端随附库的许可见 [第三方声明](backend/user_frontend/static/vendor/THIRD_PARTY_LICENSES.txt)。
