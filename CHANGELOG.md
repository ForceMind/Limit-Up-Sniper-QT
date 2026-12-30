# 公开版变更记录

## 未发版

- 新增独立的 Linux CPU 随机网格压力测试，验证解析器、数值参考、完整负荷和分块一致性，记录标准托管运行器的阶段耗时及内存。参见[运行与复算说明](HANDOFF.md#linux-cpu-随机网格压力测试)。

- 增加可手动运行的 Linux CPU 合成推理基准，覆盖可选模型接口、异常输入和六种批量与 CPU 组合。运行入口及验证口径见 [README](README.md#linux-cpu-合成推理)。

## 2026-12-30

补全三端架构、维护约定和[回归交接](HANDOFF.md)，未更改应用版本。

## 0.1.349

- [08a0858](https://github.com/ForceMind/Limit-Up-Sniper-QT/commit/08a0858ad51478ae6d8fb461bedddb2dcb828cd2)　修复 MA20 示例策略注册、模型结构页缺报告提示及移动端历史日期跨时区偏移。
- `1fe23e6`　恢复三端、后端、模拟交易和可选的本地模型适配入口。
