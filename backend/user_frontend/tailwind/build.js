#!/usr/bin/env node
// 编译 Tailwind CSS + 在产物开头写入 index.html 的内容指纹(sha256)。
//
// 为什么需要指纹: 这份 CSS 是**离线预编译**的(不像 Play CDN 那样运行时扫描 DOM 现编),
// 改了 index.html 里用的 class 却忘记重跑这个脚本, 新样式会静默不生效——页面照样能打开,
// 只是长得不对, 没有任何报错。指纹让这个"忘了"变成 backend 测试里的一次实测失败,
// 而不是等 用户在页面上发现哪里样式不对。
const { execSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const ROOT = __dirname;
const INDEX_HTML = path.join(ROOT, '..', 'index.html');
const OUT = path.join(ROOT, '..', 'static', 'vendor', 'tailwind.css');

execSync('npx tailwindcss -i ./input.css -o ' + JSON.stringify(OUT) + ' --minify',
        { cwd: ROOT, stdio: 'inherit' });

const hash = crypto.createHash('sha256').update(fs.readFileSync(INDEX_HTML)).digest('hex');
const css = fs.readFileSync(OUT, 'utf8');
fs.writeFileSync(OUT, `/* SOURCE_SHA256: ${hash} */\n/* 由 backend/user_frontend/tailwind/build.js 生成, 改动 index.html 后必须重跑本脚本再提交(见脚本头注释)。不要手改本文件。 */\n${css}`);
console.log('SOURCE_SHA256:', hash);
