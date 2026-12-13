import { describe, expect, it } from 'vitest';
import { parseAddedLines } from './addedLines.ts';

// A unified diff with zero context lines, as `git diff --unified=0` writes it.
const PATCH = [
  'diff --git a/x.ts b/x.ts',
  'index 111..222 100644',
  '--- a/x.ts',
  '+++ b/x.ts',
  '@@ -3,0 +4,2 @@ function f() {',
  '+const a = 1;',
  '+// hello',
  '@@ -10 +12 @@',
  '-old',
  '+new',
  '\\ No newline at end of file',
  'diff --git a/y.ts b/y.ts',
  '--- a/y.ts',
  '+++ b/y.ts',
  '@@ -0,0 +1 @@',
  '+++ b/inside',
  'diff --git a/gone.ts b/gone.ts',
  'deleted file mode 100644',
  '--- a/gone.ts',
  '+++ /dev/null',
  '@@ -1 +0,0 @@',
  '-was here',
  '',
].join('\n');

describe('parseAddedLines', () => {
  it('reads each added line with its number in the new file', () => {
    const reading = parseAddedLines(PATCH);
    expect(reading.lines).toEqual([
      { file: 'x.ts', line: 4, text: 'const a = 1;' },
      { file: 'x.ts', line: 5, text: '// hello' },
      { file: 'x.ts', line: 12, text: 'new' },
      { file: 'y.ts', line: 1, text: '++ b/inside' },
    ]);
  });

  it('reads nothing from a removed line or a deleted file', () => {
    const reading = parseAddedLines(PATCH);
    expect(reading.lines.some((added) => added.file === 'gone.ts')).toBe(false);
    expect(reading.lines.some((added) => added.text === 'old')).toBe(false);
  });

  it('reports a quoted path it cannot read, rather than dropping it', () => {
    const reading = parseAddedLines(
      ['diff --git a/a b/a', '--- a/a', '+++ "b/we\\tird.ts"', '@@ -0,0 +1 @@', '+x', ''].join('\n')
    );
    expect(reading.unreadable).toEqual(['"b/we\\tird.ts"']);
  });

  it('reads an empty diff as no additions', () => {
    expect(parseAddedLines('')).toEqual({ lines: [], unreadable: [] });
  });
});
