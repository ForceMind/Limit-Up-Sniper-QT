#!/usr/bin/env node
// api 拆分棘轮(P4-3, 2026-08-16)—— build 前跑(见 package.json 的 build 脚本)。
//
// 守三件事:
// 1. **方法名全局唯一**: index.ts 用对象展开合并 12 个域, 重名会**静默后者覆盖
//    前者**(没有任何编译报错)—— 这是拆分引入的唯一新风险, 必须有人盯。
// 2. **方法总数不回退**: 拆分时 351 个方法一个不能少; 以后只增不减
//    (删方法必须显式改这里的底线数, commit message 说明)。
// 3. **单文件行数**: 域模块 ≤500 行(api.ts 就是从 2199 行的上帝文件拆出来的,
//    别再长回去)。
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const API_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', 'src', 'lib', 'api')
// 底线 190 = 拆分当日与原 api.ts 同口径(两空格缩进的顶层键)实测值。
// 早前档案里的"351 个方法"是另一个口径(含嵌套对象键), 不作为棘轮基准 ——
// 棘轮基准必须与检测正则同口径, 否则永远对不上。
const MIN_METHODS = 190
const MAX_LINES = 500

const domainFiles = readdirSync(API_DIR).filter(
  (f) => f.endsWith('.ts') && !['index.ts', 'types.ts', 'core.ts'].includes(f))

const owner = new Map()   // 方法名 → 所在文件
let total = 0
const errors = []

for (const f of domainFiles) {
  const src = readFileSync(join(API_DIR, f), 'utf-8')
  const lines = src.split('\n').length
  if (lines > MAX_LINES) {
    errors.push(`${f} 有 ${lines} 行(上限 ${MAX_LINES})—— 拆它, 别让上帝文件长回来`)
  }
  // 顶层方法: 两个空格缩进的 `name: (` 或 `name(`(与源文件书写风格一致)
  for (const m of src.matchAll(/^  ([A-Za-z_][A-Za-z0-9_]*)\s*[:(]/gm)) {
    const name = m[1]
    if (owner.has(name)) {
      errors.push(`方法 ${name} 在 ${owner.get(name)} 与 ${f} 重复 —— 展开合并会静默覆盖`)
    }
    owner.set(name, f)
    total += 1
  }
}

if (total < MIN_METHODS) {
  errors.push(`api 方法只剩 ${total} 个(底线 ${MIN_METHODS})—— 拆分丢方法了?`)
}

if (errors.length) {
  console.error('api 拆分棘轮不通过:')
  for (const e of errors) console.error('  ✗ ' + e)
  process.exit(1)
}
console.log(`api 拆分棘轮通过: ${domainFiles.length} 个域 / ${total} 个方法, 无重名`)
