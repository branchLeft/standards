import reactHooks from 'eslint-plugin-react-hooks';
import jsxA11y from 'eslint-plugin-jsx-a11y';
import type { ESLint, Linter } from 'eslint';

/**
 * Pulls a plugin's recommended rules without depending on the key it publishes them
 * under (jsx-a11y and react-hooks have renamed theirs); reading the rules survives both.
 */
function recommendedRules(plugin: {
  readonly configs?: Record<string, { readonly rules?: Linter.RulesRecord }>;
  readonly flatConfigs?: Record<string, { readonly rules?: Linter.RulesRecord }>;
}): Linter.RulesRecord {
  const candidates = [
    plugin.flatConfigs?.['recommended'],
    plugin.configs?.['recommended-latest'],
    plugin.configs?.['recommended'],
  ];
  return candidates.find((c) => c?.rules)?.rules ?? {};
}

/**
 * Shared React rules for applications and libraries. `jsx-a11y` catches static
 * mistakes at edit time; axe only catches them once rendered (`docs/stacks/react-app.md` APP-4).
 */
export const react: Linter.Config[] = [
  {
    files: ['**/*.{ts,tsx,js,jsx}'],
    plugins: {
      'jsx-a11y': jsxA11y as unknown as ESLint.Plugin,
      'react-hooks': reactHooks as unknown as ESLint.Plugin,
    },
    rules: {
      ...recommendedRules(jsxA11y),
      ...recommendedRules(reactHooks),
      // Native semantics first (LIB-5): reach for the element that already has
      // the behaviour before reaching for ARIA.
      'jsx-a11y/no-redundant-roles': 'error',
    },
  },
];
