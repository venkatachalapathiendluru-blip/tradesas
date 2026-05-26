/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        bg:       'var(--bg)',
        panel:    'var(--bg-panel)',
        bull:     '#22c55e',
        bear:     '#f43f5e',
        gold:     '#f59e0b',
        accent:   '#3b82f6',
        t1:       '#e2e8f0',
        t2:       '#94a3b8',
        t3:       '#475569',
      },
      fontFamily: { mono: ['JetBrains Mono', 'monospace'] },
    },
  },
  plugins: [],
}
