import type { Linter } from 'eslint';

/**
 * Relaxations scoped to test and story files. Kept narrow: a test file is still
 * shipped source, and relaxing a rule there usually means the test needs questioning.
 */
export const tests: Linter.Config[] = [
  {
    files: [
      '**/*.test.@(ts|tsx)',
      '**/*.spec.@(ts|tsx)',
      '**/*.stories.@(ts|tsx)',
      '**/test/**',
      '**/tests/**',
    ],
    rules: {
      'no-console': 'off',
      // A fixture may legitimately assert against a deliberately wrong shape.
      '@typescript-eslint/no-explicit-any': 'off',
    },
  },
];
