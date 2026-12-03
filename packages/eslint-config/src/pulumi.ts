import globals from 'globals';
import type { Linter } from 'eslint';

/**
 * A Pulumi program or component library (`docs/stacks/pulumi.md`). URN shape,
 * `registerOutputs`, `{ parent }` and Args are checked by `tools/check-pulumi.sh`.
 */
export const pulumi: Linter.Config[] = [
  {
    languageOptions: {
      globals: { ...globals.node },
    },
  },
];

// `no-floating-promises` is the highest-value rule here, since a dropped promise makes a
// resource silently never created. It is deliberately not set: it needs parser services
// and throws without them. It arrives with the `typeChecked` preset.

/** Standalone scripts: node globals, and console output is the interface. */
export const scripts: Linter.Config[] = [
  {
    files: ['**/scripts/**', '**/*.script.ts'],
    languageOptions: { globals: { ...globals.node } },
    rules: { 'no-console': 'off' },
  },
];
