# user_frontend 的 Tailwind CSS —— 离线预编译, 不是运行时 CDN

## 改了什么, 为什么

`index.html` 原来靠 `<script src="https://cdn.tailwindcss.com">` 在**浏览器里实时扫描
DOM 编译** Tailwind class。外网断连(国内常见)时这一步直接失败, 页面样式整个崩掉、
白屏或裸字堆叠。

改成跟 `static/vendor/` 下 Vue/marked/DOMPurify 一样的套路: **本地编译一次, 产物
`tailwind.css` 提交进 git**, 部署机(Docker/裸机)不需要装 Node/跑构建, `index.html`
用 `<link>` 引用这个静态文件。

## 改了 index.html 里的 class 之后必须做的事

```bash
cd backend/user_frontend/tailwind
npm install   # 只需一次
npm run build
```

然后把 `../static/vendor/tailwind.css` 的改动一起提交。**忘了这一步不会报错也不会
白屏** —— 页面照样打开, 只是新加的 class 没有样式, 静默地"看起来不对"。

## 怎么知道自己忘了

`build.js` 会在产物文件开头写一行 `/* SOURCE_SHA256: <index.html的哈希> */`。
`backend/tests/test_user_frontend_vendor.py` 里有一条测试独立重算 `index.html` 当前
的哈希, 跟这行记录的对不上就会**测试失败**并提示"该重新构建了"——不需要盯着页面看
才能发现漏建。

## 这个目录本身不参与部署

`package.json`/`tailwind.config.js`/`input.css`/`build.js`/`node_modules/` 都只是
本地构建工具, Dockerfile 不引用这个目录, 运行时只用得到构建产物
`../static/vendor/tailwind.css`。
