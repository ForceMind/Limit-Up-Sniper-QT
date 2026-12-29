// ESLint flat config(批3): 首次落地只把**正确性**规则设为 error(Hooks 误用、未定义
// 变量、危险副作用), 风格类先 warning, 避免一次产生大规模无关改动。
import js from '@eslint/js'
import globals from 'globals'
import tseslint from 'typescript-eslint'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'

export default tseslint.config(
  { ignores: ['dist', 'node_modules', '*.config.js', '*.config.ts'] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      ecmaVersion: 2022,
      globals: globals.browser,
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      // 真正的正确性 error 保留: react-hooks/rules-of-hooks(条件调用Hook=真bug)、no-undef 等。
      // react-hooks 5.x 的新增 advisory(set-state-in-effect/refs/purity/exhaustive-deps 等)
      // 属性能/风格建议, 全库大量命中 —— 首次落地降 warn, 避免一次性大规模无关改动(审查方要求)。
      'react-hooks/set-state-in-effect': 'warn',
      'react-hooks/refs': 'warn',
      'react-hooks/preserve-manual-memoization': 'warn',
      'react-hooks/purity': 'warn',
      'react-hooks/immutability': 'warn',
      'react-hooks/exhaustive-deps': 'warn',
      // off(2026-08-11 审查 P3-d): 该规则只影响 dev 热更新(fast refresh)体验, 与
      // 产品行为无关; 本仓"组件+常量/工具同文件"是既定风格, 36 条 warning 全是它,
      // 把 --max-warnings 顶到 98/98 零余量 —— 任何人新增一条真 warning 就红。
      // 关掉它换回余量; 真正的 hooks 类规则(exhaustive-deps 等)保持 warn 不动。
      'react-refresh/only-export-components': 'off',
      'no-useless-escape': 'warn',
      'no-useless-assignment': 'warn',
      'no-constant-condition': 'warn',
      // 风格/宽松: 首次落地不制造噪音
      '@typescript-eslint/no-explicit-any': 'off',
      '@typescript-eslint/no-unused-vars': ['warn', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
      '@typescript-eslint/no-empty-object-type': 'off',
      'no-empty': 'off',
      'prefer-const': 'warn',
    },
  },
)
