import type { Config } from 'tailwindcss'

// 桌面调色板来自 src/styles/shell.css 的 :root 变量。
export default {
  content: ['./index.html', './src/**/*.{vue,ts}'],
  theme: {
    extend: {
      colors: {
        shell: {
          DEFAULT: 'var(--shell-bg)',
          2: 'var(--shell-bg-2)',
          active: 'var(--shell-active)',
          border: 'var(--shell-border)',
          text: 'var(--shell-text)',
          dim: 'var(--shell-text-dim)',
        },
        base: 'var(--bg)',
        surface: {
          DEFAULT: 'var(--surface)',
          2: 'var(--surface-2)',
          3: 'var(--surface-3)',
        },
        line: {
          DEFAULT: 'var(--border)',
          soft: 'var(--border-soft)',
        },
        ink: {
          DEFAULT: 'var(--text)',
          2: 'var(--text-2)',
          3: 'var(--text-3)',
        },
        bull: 'var(--bull)',
        bear: 'var(--bear)',
        accent: 'var(--accent)',
      },
      fontFamily: {
        cjk: 'var(--font-cjk)',
        num: 'var(--font-num)',
      },
    },
  },
  plugins: [],
} satisfies Config
