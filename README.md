# Limit Up Sniper QT

本地单用户模拟交易与模型接口。保留 QT 0.1.349 手动模拟盘、资产卡片、金额格式、输入校验与费用计算。使用内存账本和示例模型。无需密钥，无外部行情或真实订单连接。

## 运行

使用 Python 3.12、Node.js 22 或以上和 npm。在仓库根目录执行以下命令。首次安装依赖需要访问 npm。

~~~sh
npm ci --ignore-scripts
npm run build
python -m unittest
python server.py
~~~

访问 http://127.0.0.1:8765 。使用示例代码 000001、价格 10、数量 100 买入，现金应为 998994.99，当日可卖为零。以本地自然日模拟次日解锁，不识别休市。按最后一次手动成交价估值，费率仅供演示。所有标签页共用本次进程的状态，重启清空。请勿对外提供服务。

## 模型与 HTTP 接口

在模型管理中启动示例模型，点击「验证示例行情」可见 HOLD。停止后可归档和重新启用。通过「导入模型」选择 examples/models.json。再次导入会跳过已有标识。每次最多 100 个条目、64 KiB。导入只接受 id、name、adapter 三个字段，遇到不合法的新条目会取消整批导入。归档后可删除模型及该模型的模拟账户。

扩展时在 Registry.factories 中登记可信本地适配器工厂，或用 Registry.register 直接注册实例。evaluate(quote) 收到 code 和 price，返回含 signal 的字典。HOLD 仅记录响应，BUY 或 SELL 需提供整数 qty，仅在显式调用时以输入的价格更新该模型的独立模拟账户。导入文件不能指定可执行代码或模块路径。

请求体使用 application/json。输入错误返回 HTTP 400 和 reason。

| 方法 | 路径 | 输入或用途 |
| --- | --- | --- |
| GET | /api/paper/account | 资产、持仓、最近 50 笔成交 |
| POST | /api/paper/buy 或 /api/paper/sell | `{"code":"000001","price":10,"qty":100}` |
| POST | /api/paper/reset | `{}` 清空模拟记录 |
| GET | /api/models | models 数组和 market_holidays 空数组 |
| POST | /api/models/import | 见 examples/models.json |
| GET | /api/models/demo | 模型详情 |
| GET | /api/models/demo/account | 模型独立模拟账户 |
| DELETE | /api/models/demo | 删除已归档模型及其模拟记录 |
| POST | /api/models/demo/status | `{"status":"running"}`，候选 candidate 可切换至 running 或 archived，二者可回到 candidate |
| POST | /api/models/demo/evaluate | `{"code":"000001","price":10}`，仅试运行状态可用 |

源代码按 MIT 许可发布，原始版权声明见 LICENSE。依赖项沿用各自许可证。
