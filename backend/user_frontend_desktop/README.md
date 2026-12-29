# 用户前端桌面版

使用 Vue 3、TypeScript、Vite 和 Tailwind CSS。页面包括总览、持仓、策略、行情和新闻。

## 本地开发

在项目根目录启动桌面开发桩。

```bash
python3 backend/user_frontend_desktop/scripts/dev_stub_user.py --port 3019
```

在另一终端启动 Vite。

```bash
cd backend/user_frontend_desktop
pnpm install
pnpm dev
```

访问 [localhost:3012](http://localhost:3012)。默认将 API 请求代理到本机 3019 端口。可设置 `DESKTOP_API_TARGET`，让 Vite 连接本地运行的后端。

```bash
DESKTOP_API_TARGET=http://localhost:3018 pnpm dev
```

开发桩使用 `scripts/stub_data/` 中的合成行情、新闻、账户和模型示例。快照响应附有 `_stub` 来源标记。未实现的 GET 返回 404，写操作返回 501。

## 构建

在本目录运行 `pnpm build` 生成 `dist/`。后端根据 User-Agent 提供桌面或移动端页面。桌面构建产物缺失时提供移动端页面。
