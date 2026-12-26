import js from '@eslint/js'
import reactHooks from 'eslint-plugin-react-hooks'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  { ignores: ['dist/**', 'node_modules/**'] },
  { files: ['src/**/*.{ts,tsx}', 'server/**/*.ts', 'shared/**/*.ts', 'tests/**/*.ts', 'scripts/**/*.ts', '*.ts'],
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'error',
      'max-statements-per-line': 'error',
      semi: ['error', 'never'],
      '@typescript-eslint/no-explicit-any': 'error',
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_', varsIgnorePattern: '^_' }],
    },
  },
  {
    files: ['src/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': ['error', { patterns: [
        { regex: '^(?:\\.{1,2}/)+server/', message: 'Import browser and server contracts from frontend/shared.' },
        { group: ['node:*'], message: 'Keep Node APIs in frontend/server.' },
      ] }],
    },
  },
  {
    files: ['server/**/*.ts', 'vite.config.ts'],
    rules: {
      'no-restricted-imports': ['error', { patterns: [
        { regex: '^(?:\\.{1,2}/)+src/', message: 'Keep browser code in frontend/src and share contracts through frontend/shared.' },
      ] }],
    },
  },
  {
    files: ['shared/**/*.ts'],
    rules: {
      'no-restricted-imports': ['error', { patterns: [
        { regex: '^(?:\\.{1,2}/)+(?:src|server)/', message: 'Shared code must be independent of the client and server.' },
        { group: ['node:*', 'react', 'react/*', 'react-dom', 'react-dom/*'], message: 'Keep shared code runtime-neutral.' },
      ] }],
    },
  },
)
