#!/bin/sh
# 容器启动(评审: 不以 root 运行应用):
#   1. 以 root 修正挂载数据卷属主 —— host 绑定挂载 ./data 默认 root 所有, 非特权应用写不了;
#   2. 用 gosu 降权到非特权用户 appuser 运行 app(uvicorn 主进程即非 root, 缩小被攻破后 blast radius)。
set -e
chown -R appuser:appuser /app/data 2>/dev/null || true
exec gosu appuser "$@"
