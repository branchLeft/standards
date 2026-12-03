import { Linter } from 'eslint';
import { describe, expect, it } from 'vitest';
import { tests } from './tests.js';

const linter = new Linter();
const config: Linter.Config[] = [
  { files: ['**/*.ts', '**/*.tsx'], rules: { 'no-console': 'error' } },
  ...tests,
];
// A file no configuration matches gets a null-rule warning, not a silent pass,
// so each assertion below must see the rule itself or it proves nothing.
const reportsNoConsole = (file: string): boolean => {
  const messages = linter.verify("console.log('x');\n", config, file);
  expect(messages.some((message) => message.ruleId === null)).toBe(false);
  return messages.some((message) => message.ruleId === 'no-console');
};

describe('tests', () => {
  it('relaxes no-console in a test file', () => {
    expect(reportsNoConsole('src/x.test.ts')).toBe(false);
  });

  it('relaxes no-console in a story and in a test directory', () => {
    expect(reportsNoConsole('src/Button.stories.tsx')).toBe(false);
    expect(reportsNoConsole('pkg/test/helpers.ts')).toBe(false);
  });

  it('keeps no-console in shipped source', () => {
    expect(reportsNoConsole('src/x.ts')).toBe(true);
  });
});
