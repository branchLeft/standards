// Comment-line classification for CMT-2 and CMT-4's native gates. A faithful
// port of tools/lib/comments.sh (still CMT-3's own reader in bash) — details:
// commentClassifier.md.
import type { FileSystemPort } from './fileSystemPort.ts';
import { readThresholdSetting, splitThresholdList } from './thresholdSettings.ts';

export type CommentStyle = 'c' | 'pyhash' | 'hash';

const STYLE_BY_EXTENSION: ReadonlyMap<string, CommentStyle> = new Map([
  ['ts', 'c'],
  ['tsx', 'c'],
  ['js', 'c'],
  ['mjs', 'c'],
  ['cjs', 'c'],
  ['py', 'pyhash'],
  ['sh', 'hash'],
]);

/** `undefined` for an extension the classifier has no style for. */
export function commentStyleFor(file: string): CommentStyle | undefined {
  const match = /\.([^./]+)$/.exec(file);
  return match ? STYLE_BY_EXTENSION.get(match[1] as string) : undefined;
}

function trim(value: string): string {
  return value.replace(/^[ \t]+|[ \t]+$/g, '');
}

// `//` lines, and every line from an opening `/*` (JSDoc's `/**` included) to
// the closing `*/` — unless something besides the delimiter shares that
// closing line, which must not extend the block.
function classifyCStyle(lines: readonly string[]): boolean[] {
  let inBlock = false;
  return lines.map((line) => {
    const text = trim(line);
    let isComment = false;
    if (inBlock) {
      isComment = true;
      if (text.includes('*/')) {
        const after = trim(text.replace(/.*\*\//, ''));
        inBlock = false;
        if (after !== '') isComment = false;
      }
    } else if (text.startsWith('//')) {
      isComment = true;
    } else if (text.startsWith('/*')) {
      const rest = text.slice(2);
      if (rest.includes('*/')) {
        isComment = trim(rest.replace(/.*\*\//, '')) === '';
      } else {
        isComment = true;
        inBlock = true;
      }
    }
    return isComment;
  });
}

const DOUBLE_QUOTE_DOC = '"""';
const SINGLE_QUOTE_DOC = "'''";

// Index just past an ordinary quoted string that opens at `start`. Escapes are
// skipped whole, as the bash reader's find_delim does.
function skipQuoted(text: string, start: number): number {
  const quote = text.charAt(start);
  let index = start + 1;
  while (index < text.length) {
    const current = text.charAt(index);
    if (current === '\\') {
      index += 2;
      continue;
    }
    index += 1;
    if (current === quote) break;
  }
  return index;
}

// Walks the line once rather than substring-searching it: a `#` outside any
// string ends the scan. Returns the leftmost triple-quote delimiter outside a
// string, or undefined.
function findDelimiter(text: string): { at: number; delimiter: string } | undefined {
  let index = 0;
  while (index < text.length) {
    const current = text.charAt(index);
    if (current === '#') return undefined;
    if (current === '"' || current === "'") {
      const triple = text.slice(index, index + 3);
      if (triple === DOUBLE_QUOTE_DOC || triple === SINGLE_QUOTE_DOC) {
        return { at: index, delimiter: triple };
      }
      index = skipQuoted(text, index);
    } else {
      index += 1;
    }
  }
  return undefined;
}

interface HashState {
  inDocument: boolean;
  inString: boolean;
  delimiter: string;
}

// A triple-quoted string opened after code on a line. It is a comment only as a
// docstring that opened at the start of the line and closed on that same line.
function handleOpeningDelimiter(text: string, state: HashState): boolean {
  const found = findDelimiter(text);
  if (found === undefined) return false;
  const atStart = found.at === 0;
  const rest = text.slice(found.at + 3);
  const closeAt = rest.indexOf(found.delimiter);
  if (closeAt >= 0) {
    // Opens and closes on one line: a docstring only if the whole line is the string.
    return atStart && trim(rest.slice(closeAt + 3)) === '';
  }
  state.delimiter = found.delimiter;
  if (atStart) {
    state.inDocument = true;
    return true;
  }
  state.inString = true;
  return false;
}

// Inside an open docstring: a comma or paren after the closer still closes it,
// as the string was a call argument.
function continueDocument(text: string, state: HashState): void {
  const at = text.indexOf(state.delimiter);
  if (at >= 0 && /^(?:[,)].*)?$/.test(trim(text.slice(at + 3)))) state.inDocument = false;
}

function classifyHashLine(text: string, index: number, state: HashState, pyish: boolean): boolean {
  if (index === 0 && text.startsWith('#!')) return false;
  if (state.inDocument) {
    continueDocument(text, state);
    return true;
  }
  if (state.inString) {
    // An open non-docstring string: never a comment, however it closes.
    if (text.includes(state.delimiter)) state.inString = false;
    return false;
  }
  if (text.startsWith('#')) return true;
  return pyish && handleOpeningDelimiter(text, state);
}

// `#` lines; `pyish` additionally tracks a triple-quoted docstring block (opened
// at the start of a line) and a triple-quoted string opened elsewhere on a line.
// The latter is never a comment, and its bare closing delimiter on a later line
// closes it rather than opening a docstring. A line-1 shebang is never a comment
// line either way.
function classifyHashStyle(lines: readonly string[], pyish: boolean): boolean[] {
  const state: HashState = { inDocument: false, inString: false, delimiter: '' };
  return lines.map((line, index) => classifyHashLine(trim(line), index, state, pyish));
}

/** One boolean per input line, `true` when that line is entirely a comment. */
export function classifyCommentLines(
  lines: readonly string[],
  style: CommentStyle
): readonly boolean[] {
  switch (style) {
    case 'c':
      return classifyCStyle(lines);
    case 'pyhash':
      return classifyHashStyle(lines, true);
    case 'hash':
      return classifyHashStyle(lines, false);
  }
}

export interface CommentSummary {
  readonly longestRun: number;
  /** 1-indexed; `0` when `longestRun` is `0`. */
  readonly longestRunStart: number;
  readonly commentLines: number;
  readonly totalLines: number;
}

/** Reduces a classified file to the shape CMT-3 and CMT-4 each need. */
export function summarizeCommentFlags(flags: readonly boolean[]): CommentSummary {
  let total = 0;
  let comment = 0;
  let current = 0;
  let currentStart = 0;
  let longest = 0;
  let longestStart = 0;
  for (const isComment of flags) {
    total += 1;
    if (isComment) {
      comment += 1;
      if (current === 0) currentStart = total;
      current += 1;
      if (current > longest) {
        longest = current;
        longestStart = currentStart;
      }
    } else {
      current = 0;
    }
  }
  return {
    longestRun: longest,
    longestRunStart: longestStart,
    commentLines: comment,
    totalLines: total,
  };
}

const DEFAULT_SCAN_EXTENSIONS: readonly string[] = ['ts', 'tsx', 'js', 'mjs', 'cjs', 'py', 'sh'];

/** The extensions CMT-2 and CMT-4 each scan, `scan_extensions` overriding the default. */
export function commentScanPattern(fs: FileSystemPort, toolsRoot: string, clause: string): RegExp {
  const raw = readThresholdSetting(fs, toolsRoot, clause, 'scan_extensions');
  const extensions = raw === undefined ? DEFAULT_SCAN_EXTENSIONS : splitThresholdList(raw);
  return new RegExp(`\\.(${extensions.join('|')})$`);
}
