# 项目交接

## 当前基线

| 项目 | 内容 |
|---|---|
| 仓库 | [ForceMind/Limit-Up-Sniper-QT](https://github.com/ForceMind/Limit-Up-Sniper-QT) |
| 分支 | `main` |
| 应用版本 | `0.1.349` |
| 功能基线 | `08a0858ad51478ae6d8fb461bedddb2dcb828cd2` |

启动和依赖安装见 [README.md](README.md)，模块关系见 [ARCHITECTURE.md](ARCHITECTURE.md)，维护约定见 [MEMORY.md](MEMORY.md)。

## 当前可用能力

- React 管理端、Vue 桌面用户端及移动用户端。
- 行情同步、指标计算、选股和策略回测。
- 六个公开指标示例及候选模型播种。
- 模型元数据管理、产物校验和本地模型适配。
- 模拟账户、交易记录、持仓及跟随功能。
- 可选研究报告展示及未配置状态提示。

## 最近修复

[08a0858](https://github.com/ForceMind/Limit-Up-Sniper-QT/commit/08a0858ad51478ae6d8fb461bedddb2dcb828cd2) 包含以下修复。

1. 注册收盘价高于 MA20 示例，使六个示例均可获取策略详情并执行回测。
2. 修复模型结构页缺少研究报告时的渲染错误，区分未配置和读取失败。
3. 修复移动端历史成交和已清仓记录的跨时区日期筛选偏移。

## 针对性验证

在 `backend` 目录执行后端回归。

    uv run --no-sync pytest tests/test_public_examples.py tests/test_strategy_schema.py tests/test_seed_public_models.py tests/test_model_structure.py

在仓库根目录执行移动端检查。

    node --test backend/tests/mobile_dates.test.mjs
    python scripts/check_user_frontend.py

在 `frontend` 目录执行管理端构建。

    pnpm build

上述基线已有验证记录包括后端 13 项测试通过、移动端四个时区测试通过、移动端脚本检查通过及管理端构建通过。

## Linux CPU 合成推理基准

运行入口为 [Synthetic CPU inference](https://github.com/ForceMind/Limit-Up-Sniper-QT/actions/workflows/synthetic-cpu.yml)。以运行摘要及其对应的源码 SHA 为准，数据和假权重在运行进程内生成。

2026-12-30 的 [手动验收](https://github.com/ForceMind/Limit-Up-Sniper-QT/actions/runs/52730077647) 已通过，运行 SHA 为 `ff29e14f76b4a39cd4f15f0dcefb8a82101f63e1`。标准 `ubuntu-24.04` 运行器使用 Python 3.12.3、NumPy 2.2.6 和 threadpoolctl 3.6.0。每组处理 5,200 行，预热一次后计时 11 次。

| 逻辑 CPU / BLAS 线程 | 批量 | 整轮耗时 p50 / p95（ms） | 行/秒（按 p50） | CPU 时间 p50（ms） | CPU 占用 | 峰值 RSS（MiB） |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 32 | 4.76 / 4.82 | 1,093,173 | 4.76 | 100.0% | 64.4 |
| 1 | 256 | 2.75 / 2.90 | 1,893,317 | 2.75 | 100.0% | 64.4 |
| 1 | 5,200 | 3.03 / 3.11 | 1,715,107 | 3.03 | 100.0% | 64.5 |
| 4 | 32 | 7.74 / 12.17 | 671,851 | 27.09 | 364.3% | 74.9 |
| 4 | 256 | 2.64 / 2.81 | 1,969,479 | 11.60 | 396.3% | 74.8 |
| 4 | 5,200 | 1.91 / 2.13 | 2,724,239 | 7.91 | 394.0% | 74.9 |

CPU 占用以单个逻辑 CPU 为 100%。峰值 RSS 为每个进程的高水位，含准备与校验。六组均通过种子复现、float64 参考比对、接口可用性与调用校验，以及空输入、错误形状和类型、NaN 和无穷值拒绝检查。指标仅适用于这次运行的合成负载。

## Linux CPU 随机网格压力测试

[手动工作流](https://github.com/ForceMind/Limit-Up-Sniper-QT/actions/workflows/synthetic-grid-stress.yml) 通过解析器加载 `backend/scripts/grid_stress_provider.py`。两档均为 256 步 × 256 槽，共 65,536 个网格位置。种子为 7471。

| 档位 | 网格宽度 | 投影中间宽度 | 状态宽度 | 迭代轮数 |
|---|---:|---:|---:|---:|
| 中 | 768 | 704 | 512 | 1 |
| 高 | 960 | 768 | 640 | 2 |

每轮 MAC 计数为邻域四次累计乘加、跳过首步的状态矩阵乘加，以及双向稠密投影乘加。邻域的首项单乘、状态加法、条件取值、非线性和归约不计入 MAC。工作集字节为显式 NumPy 数组和缓冲区的 `nbytes` 总和。进程峰值 RSS 另行测量。

在 `backend` 目录可只复算算量和字节数，无需构建数组或加载 NumPy。

    python -m scripts.benchmark_grid_stress --plan --size medium --block 4096
    python -m scripts.benchmark_grid_stress --plan --size high --block 1024
    python -m scripts.benchmark_grid_stress --plan --size high --block 4096

## 已知缺口

- 最近三项修复尚无实际浏览器页面验收记录。
- 最近一次回归未覆盖完整后端测试集及桌面端重新构建。
- 行情数据、模型产物及可选研究报告需要使用者自行准备。
- 可选模型能力的实际效果取决于所接入的实现和数据。
- 当前修复提交保持原应用版本，未单独发版。

## 下次接手

先比对 `VERSION`、实际提交与上表基线，再定位本次改变的接口及客户端。若要补做页面验收，在获准的环境中用合成样例核对 MA20 详情与回测、报告缺失及读取错误反馈、跨时区日期筛选。已有构建结果不能替代点击验收。
