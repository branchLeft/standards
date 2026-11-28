import type { Linter } from 'eslint';

export interface ReactAppOptions {
  /**
   * Globs for modules whose framework requires a default export (React Router route
   * and root modules). Scoping the exception here keeps it visible where enforced.
   */
  readonly frameworkModules?: readonly string[];
}

const DEFAULT_FRAMEWORK_MODULES = ['**/routes/**', '**/routes.ts', '**/root.tsx'];

/**
 * A React application (`docs/stacks/react-app.md`). The default-export ban is APP-1,
 * expressed by `no-restricted-exports`; the `files` override is the clause's framework exception.
 */
export function reactApp(options: ReactAppOptions = {}): Linter.Config[] {
  const { frameworkModules = DEFAULT_FRAMEWORK_MODULES } = options;

  return [
    {
      rules: {
        'no-restricted-exports': [
          'error',
          { restrictDefaultExports: { direct: true, named: true } },
        ],
      },
    },
    {
      files: [...frameworkModules],
      rules: { 'no-restricted-exports': 'off' },
    },
    {
      // A *.server module is never bundled for the browser, so a browser global
      // there is a runtime crash rather than a type error.
      files: ['**/*.server.@(ts|tsx)', '**/entry.server.@(ts|tsx)'],
      rules: {
        'no-restricted-globals': [
          'error',
          { name: 'window', message: 'Server module — window does not exist here.' },
          { name: 'document', message: 'Server module — document does not exist here.' },
          { name: 'localStorage', message: 'Server module — localStorage does not exist here.' },
        ],
      },
    },
  ];
}
