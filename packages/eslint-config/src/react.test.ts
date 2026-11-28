import { Linter } from 'eslint';
import tseslint from 'typescript-eslint';
import { describe, expect, it } from 'vitest';
import { react } from './react.js';

const linter = new Linter();
const config: Linter.Config[] = [
  {
    files: ['**/*.tsx'],
    languageOptions: {
      parser: tseslint.parser,
      sourceType: 'module',
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
  },
  ...react,
];
const ruleIds = (code: string, file: string = 'src/x.tsx'): string[] =>
  linter.verify(code, config, file).map((message) => message.ruleId ?? '');

describe('react', () => {
  it('applies the jsx-a11y recommended rules to a component', () => {
    expect(ruleIds('export const A = () => <img src="a.png" />;')).toContain('jsx-a11y/alt-text');
  });

  it('flags a role that repeats the native semantics of the element', () => {
    expect(ruleIds('export const A = () => <button role="button">x</button>;')).toContain(
      'jsx-a11y/no-redundant-roles'
    );
  });

  it('flags a hook called conditionally through the react-hooks rules', () => {
    const code =
      "import { useState } from 'react';\n" +
      'export function A(props: { on: boolean }) {\n' +
      '  if (props.on) {\n' +
      '    useState(0);\n' +
      '  }\n' +
      '  return null;\n' +
      '}\n';
    expect(ruleIds(code)).toContain('react-hooks/rules-of-hooks');
  });

  it('leaves a plain image with alt text alone', () => {
    expect(ruleIds('export const A = () => <img src="a.png" alt="logo" />;')).not.toContain(
      'jsx-a11y/alt-text'
    );
  });
});
