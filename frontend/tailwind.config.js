import plugin from 'tailwindcss/plugin'
import defaultTheme from 'tailwindcss/defaultTheme'
import graphite from './src/config/graphite.json'

const channels = (hex) => hex.slice(1).match(/../g).map(value => parseInt(value, 16)).join(' ')
const token = (name) => `rgb(var(--color-${name}) / <alpha-value>)`
const baseColors = Object.fromEntries(Object.keys(graphite.base).map(name => [name, token(name)]))
const accentColors = ({ accent, text }) => ({
  '--color-accent': channels(accent),
  '--color-accent-text': channels(text)
})

/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './demo.html', './src/**/*.{ts,tsx}', './node_modules/@savytskyi/charts/dist/{components,views}/**/*.js'],
  theme: {
    extend: {
      colors: {
        ...baseColors,
        accent: token('accent'),
        'accent-text': token('accent-text'),
        positive: '#37d39a',
        negative: '#ff6b6b',
        amber: '#f5b942',
        cyan: '#4cc9f0',
        unread: '#eab308'
      },
      fontFamily: {
        sans: ['Inter', ...defaultTheme.fontFamily.sans],
        mono: ['IBM Plex Mono', ...defaultTheme.fontFamily.mono]
      },
      fontSize: {
        page: ['1.5rem', { lineHeight: '1.875rem', letterSpacing: '-0.025em' }],
        section: ['0.9375rem', { lineHeight: '1.25rem' }],
        body: ['0.8125rem', { lineHeight: '1.25rem' }],
        table: ['0.75rem', { lineHeight: '1rem' }],
        label: ['0.6875rem', { lineHeight: '1rem' }]
      },
      borderRadius: { panel: 'var(--radius-panel)' },
      spacing: {
        content: 'var(--space-content)',
        panel: 'var(--space-panel)',
        stack: 'var(--space-stack)',
        control: 'var(--size-control)'
      },
      boxShadow: { panel: 'none' }
    }
  },
  plugins: [
    plugin(({ addBase }) => {
      addBase({
        ':root': {
          ...Object.fromEntries(Object.entries(graphite.base).map(([name, value]) => [`--color-${name}`, channels(value)])),
          ...accentColors(graphite.themes.yellow)
        },
        ...Object.fromEntries(Object.entries(graphite.themes).map(([name, theme]) => [
          `[data-theme="${name}"]`, accentColors(theme)
        ]))
      })
    })
  ]
}
