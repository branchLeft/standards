import { describe, expect, it } from 'vitest';
import {
  classifyCommentLines,
  commentScanPattern,
  commentStyleFor,
  summarizeCommentFlags,
} from './commentClassifier.ts';
import { FakeFileSystem } from './test-support/fakeFileSystem.ts';

describe('commentStyleFor', () => {
  it('maps every extension the classifier knows', () => {
    expect(commentStyleFor('a.ts')).toBe('c');
    expect(commentStyleFor('a.tsx')).toBe('c');
    expect(commentStyleFor('a.js')).toBe('c');
    expect(commentStyleFor('a.mjs')).toBe('c');
    expect(commentStyleFor('a.cjs')).toBe('c');
    expect(commentStyleFor('a.py')).toBe('pyhash');
    expect(commentStyleFor('a.sh')).toBe('hash');
  });

  it('returns undefined for an extension it does not classify', () => {
    expect(commentStyleFor('a.yml')).toBeUndefined();
    expect(commentStyleFor('a')).toBeUndefined();
  });
});

describe('classifyCommentLines — c style', () => {
  it('flags // lines and a JSDoc block, and stops the block at its close', () => {
    const lines = ['export function f() {', '  /**', '   * narrative', '   */', '  return 1;', '}'];
    expect(classifyCommentLines(lines, 'c')).toEqual([false, true, true, true, false, false]);
  });

  it('does not extend a block whose closing */ shares a line with code', () => {
    const lines = ['/**', ' * line', ' */ export const z = 1;', 'export const z2 = 2;'];
    expect(classifyCommentLines(lines, 'c')).toEqual([true, true, false, false]);
  });

  it('treats a one-line /* ... */ comment sharing its line with code as not a comment line', () => {
    const lines = ['const x = 1; /* not a comment line */'];
    expect(classifyCommentLines(lines, 'c')).toEqual([false]);
  });

  it('treats a pure one-line /* ... */ comment as a comment line', () => {
    const lines = ['/* pure comment */'];
    expect(classifyCommentLines(lines, 'c')).toEqual([true]);
  });
});

describe('classifyCommentLines — python', () => {
  it('excludes a line-1 shebang and flags a docstring block', () => {
    const lines = ['#!/usr/bin/env python3', '"""', 'narrative', '"""', 'def f(): return 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, true, true, true, false]);
  });

  it('flags a single-quoted docstring the same way as a double-quoted one', () => {
    const lines = ["'''", 'narrative', "'''", 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([true, true, true, false]);
  });

  it('flags # lines', () => {
    const lines = ['# hello', 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([true, false]);
  });

  it('flags a docstring opened and closed on the same line', () => {
    expect(classifyCommentLines(['"""one-liner"""'], 'pyhash')).toEqual([true]);
  });

  it('does not flag a same-line docstring sharing its line with code', () => {
    expect(classifyCommentLines(['"""one-liner""" ; x = 1'], 'pyhash')).toEqual([false]);
  });
});

describe('classifyCommentLines — python, a string closed by a comma or paren', () => {
  it.each([
    { opener: '"""', closer: '""",' },
    { opener: '"""', closer: '""")' },
    { opener: "'''", closer: "'''," },
    { opener: "'''", closer: "''')" },
  ])('closes a string opened with $opener and closed with $closer', ({ opener, closer }) => {
    const lines = [opener, 'fixture text', closer, 'x = 1', 'y = 2'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([true, true, true, false, false]);
  });

  it('keeps a string open when its closer is followed by other code', () => {
    const lines = ['"""', 'text', '""" + suffix', 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([true, true, true, true]);
  });
});

describe('classifyCommentLines — python, a multi-line string that is a call argument', () => {
  // The shape of a test-case table: the string opens after other code on its
  // line, so it is code, and its closer on a line of its own is not an opener.
  const argument = [
    'cases = [',
    '    Edit(',
    '        indented(',
    '            r"""',
    '            first line',
    '            second line',
    '            """,',
    '            4,',
    '        ),',
    '    ),',
    ']',
  ];

  it.each([
    { name: 'LF', transform: (lines: readonly string[]): readonly string[] => lines },
    {
      name: 'CRLF',
      transform: (lines: readonly string[]): readonly string[] => lines.map((line) => `${line}\r`),
    },
  ])('flags no line of it as a comment ($name)', ({ transform }) => {
    const flags = classifyCommentLines(transform(argument), 'pyhash');
    expect(flags.filter(Boolean)).toHaveLength(0);
  });

  it('reads a mid-line opener closed by a bare paren the same way', () => {
    const lines = ['run(f"""', 'body', '""")', 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, false, false, false]);
  });

  it('reads a single-quoted triple-quote opener after an assignment the same way', () => {
    const lines = ["text = '''", 'body', "''',", 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, false, false, false]);
  });

  it('reads a mid-line opener closed by a bare triple quote on its own line as code', () => {
    const lines = ['STUB = """#!/bin/bash', 'echo hi', '"""', 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, false, false, false]);
  });

  it('does not take a triple quote inside an ordinary string or after a hash as an opener', () => {
    const lines = ['x = "a"""', 'y = 1  # """', 'z = 2'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, false, false]);
  });

  it('still flags a real docstring that follows such a string', () => {
    const lines = [...argument, 'def f():', '    """doc', '    more', '    """', '    return 1'];
    const flags = classifyCommentLines(lines, 'pyhash');
    expect(flags.slice(argument.length)).toEqual([false, true, true, true, false]);
  });
});

describe('classifyCommentLines — bypass attempts', () => {
  const docstringBlock = [
    '"""',
    ...Array.from({ length: 25 }, (_, index) => `line ${index}`),
    '"""',
  ];
  const hashBlock = Array.from({ length: 26 }, (_, index) => `# line ${index}`);
  const slashBlock = ['/*', ...Array.from({ length: 25 }, (_, index) => ` * line ${index}`), ' */'];
  const cases = [
    { name: 'a 25+ line docstring', style: 'pyhash', lines: docstringBlock },
    { name: 'a 25+ line # block', style: 'pyhash', lines: hashBlock },
    { name: 'a 25+ line # block in shell', style: 'hash', lines: hashBlock },
    { name: 'a 25+ line /* */ block', style: 'c', lines: slashBlock },
  ] as const;
  const variants = [
    { name: 'plain', transform: (lines: readonly string[]): readonly string[] => lines },
    {
      name: 'BOM',
      transform: (lines: readonly string[]): readonly string[] => [
        `\uFEFF${lines[0] ?? ''}`,
        ...lines.slice(1),
      ],
    },
    {
      name: 'CRLF',
      transform: (lines: readonly string[]): readonly string[] => lines.map((line) => `${line}\r`),
    },
    {
      name: 'BOM and CRLF',
      transform: (lines: readonly string[]): readonly string[] =>
        lines.map((line, index) => (index === 0 ? `\uFEFF${line}\r` : `${line}\r`)),
    },
  ];

  it.each(cases.flatMap((c) => variants.map((v) => ({ ...c, variant: v }))))(
    'still counts every line of $name as a comment ($variant.name)',
    ({ style, lines, variant }) => {
      const flags = classifyCommentLines(variant.transform(lines), style);
      expect(flags.every(Boolean)).toBe(true);
    }
  );

  it('ignores a BOM before a line-1 shebang', () => {
    expect(classifyCommentLines(['\uFEFF#!/bin/sh', '# note'], 'hash')).toEqual([false, true]);
  });
});

describe('classifyCommentLines — python, a string opened mid-line', () => {
  it('reads a bare closing """ as the close of a string opened after code, not as a docstring', () => {
    const lines = [
      'STUB = """#!/usr/bin/env bash',
      '# not a comment: inside the string',
      'echo hi',
      '"""',
      'def f():',
      '    return 1',
      '    # a real comment',
      'x = 2',
    ];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([
      false,
      false,
      false,
      false,
      false,
      false,
      true,
      false,
    ]);
  });

  it("reads a bare closing ''' the same way for a single-quoted string opened mid-line", () => {
    const lines = ["STUB = '''#!/bin/sh", '# inside', "'''", 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, false, false, false]);
  });

  it('closes a mid-line string whose closer is followed by a call argument', () => {
    const lines = ['print(f("""', 'text', '""")', 'x = 1'];
    expect(classifyCommentLines(lines, 'pyhash')).toEqual([false, false, false, false]);
  });
});

describe('classifyCommentLines — shell', () => {
  it('excludes a line-1 shebang and flags # lines after it', () => {
    const lines = ['#!/usr/bin/env bash', '# narrative', 'echo hi'];
    expect(classifyCommentLines(lines, 'hash')).toEqual([false, true, false]);
  });
});

describe('summarizeCommentFlags', () => {
  it('reports the longest run, its start line, comment lines and total lines', () => {
    const summary = summarizeCommentFlags([false, true, true, true, false, true]);
    expect(summary).toEqual({
      longestRun: 3,
      longestRunStart: 2,
      commentLines: 4,
      totalLines: 6,
    });
  });

  it('reports zeroes for an all-code file', () => {
    expect(summarizeCommentFlags([false, false])).toEqual({
      longestRun: 0,
      longestRunStart: 0,
      commentLines: 0,
      totalLines: 2,
    });
  });
});

describe('commentScanPattern', () => {
  const TOOLS_ROOT = '/tools';

  it('falls back to the default extension list when no threshold row exists', () => {
    const fs = new FakeFileSystem();
    const pattern = commentScanPattern(fs, TOOLS_ROOT, 'CMT-4');
    expect(pattern.test('a.ts')).toBe(true);
    expect(pattern.test('a.sh')).toBe(true);
    expect(pattern.test('a.yml')).toBe(false);
  });

  it('honours a scan_extensions threshold override', () => {
    const fs = new FakeFileSystem();
    fs.set(TOOLS_ROOT, 'thresholds.tsv', 'CMT-4\tscan_extensions\tts\t#provisional\n');
    const pattern = commentScanPattern(fs, TOOLS_ROOT, 'CMT-4');
    expect(pattern.test('a.ts')).toBe(true);
    expect(pattern.test('a.sh')).toBe(false);
  });
});
