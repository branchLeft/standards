import type { Linter } from 'eslint';
import sonarjs from 'eslint-plugin-sonarjs';

/**
 * One class per file (`docs/architecture.md`). The rule counts class nodes
 * only, so an interface beside its one implementation is already exempt.
 */
export const architecture: Linter.Config[] = [
  {
    rules: {
      'max-classes-per-file': ['error', 1],
    },
  },
  {
    // Cognitive complexity, capped at 15 (`docs/architecture.md`). The owner approved
    // the LGPL-3.0-only `eslint-plugin-sonarjs` only if never shipped: a peerDependency
    // here, installed as a devDependency by each consuming repo.
    plugins: { sonarjs },
    rules: {
      'sonarjs/cognitive-complexity': ['error', 15],
    },
  },
];
