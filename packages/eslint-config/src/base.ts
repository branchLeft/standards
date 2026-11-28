import js from '@eslint/js';
import tseslint from 'typescript-eslint';
import prettier from 'eslint-config-prettier';
import type { Linter } from 'eslint';
import { architecture } from './architecture.js';
import { errors } from './errors.js';
import { naming } from './naming.js';
import { types } from './types.js';

/**
 * The floor every branchLeft repo shares (LINT-1). Composes with a stack preset,
 * e.g. `[...base, ...pulumi]`. `ignores` stay per repo, or a shared union hides files.
 */
export const base: Linter.Config[] = [
  js.configs.recommended,
  ...(tseslint.configs.recommended as Linter.Config[]),
  // Fleet-wide code quality, not one stack — same reason js.configs.recommended
  // sits here rather than in a stack preset.
  ...architecture,
  ...errors,
  ...naming,
  ...types,
  {
    rules: {
      // The base JS rule cannot see TypeScript-only constructs and mis-flags
      // them — a parameter in a function type (`(open: boolean) => void`) reads
      // as an unused variable. The TS rule replaces it entirely; running both
      // produces duplicate reports and one wrong one.
      'no-unused-vars': 'off',
      '@typescript-eslint/no-unused-vars': [
        'error',
        {
          argsIgnorePattern: '^_',
          varsIgnorePattern: '^_',
          caughtErrorsIgnorePattern: '^_',
        },
      ],
      'no-console': ['warn', { allow: ['warn', 'error'] }],
      eqeqeq: ['error', 'always', { null: 'ignore' }],
      'no-var': 'error',
      'prefer-const': 'error',
    },
  },
  {
    // TS-7: the floor every repo gets, including one that composes neither
    // `reactApp` nor `library` — `[...base, ...pulumi]` has nowhere else this
    // would come from. `reactApp` (APP-1) and `library` (LIB-4) already carry
    // their own version of this ban for the exception or strictness they each
    // need; because a stack preset is always spread after `base`, its blocks
    // sit later in the composed array and win, so this floor neither fights
    // nor duplicates what they do — it only covers what they don't.
    rules: {
      'no-restricted-exports': ['error', { restrictDefaultExports: { direct: true, named: true } }],
    },
  },
  {
    // Two shapes the generic floor cannot forbid: a root tool config whose loader
    // imports the default export (no other API takes the config), and a `.d.ts`
    // ambient module whose export shape must match the npm package. A stack preset
    // can narrow this for its own stack; it is the floor's framework-mandated shape.
    files: ['**/*.config.@(js|cjs|mjs|ts|cts|mts)', '**/*.d.ts'],
    rules: { 'no-restricted-exports': 'off' },
  },
  // Must stay last: it turns off every rule that would fight the formatter.
  prettier as Linter.Config,
];
