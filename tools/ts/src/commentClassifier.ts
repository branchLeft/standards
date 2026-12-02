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

// Trailing `\r` too, so a CRLF file's line still ends where its content does.
function trim(value: string): string {
  return value.replace(/^[ \t]+|[ \t\r]+$/g, '');
}

const BOM = '﻿';

// A UTF-8 BOM shifts line 1's first character off column zero, which would
// hide a leading `#`, `//`, `/*` or shebang from every check below.
function withoutBom(lines: readonly string[]): readonly string[] {
  const [first, ...rest] = lines;
  return first?.startsWith(BOM) ? [first.slice(1), ...rest] : lines;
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

interface TripleQuote {
  readonly delimiter: string;
  /** 0-indexed offset within the trimmed line. */
  readonly at: number;
}

// The index just past an ordinary quoted string that opens at `start`, its
// escaped characters skipped without being tested.
function skipQuoted(text: string, start: number): number {
  const quote = text.charAt(start);
  let index = start + 1;
  while (index < text.length) {
    const char = text.charAt(index);
    index += char === '\\' ? 2 : 1;
    if (char === quote) break;
  }
  return index;
}

// Walks the line once rather than substring-searching it, so a triple quote
// inside an ordinary quoted string, or after an unquoted `#`, is never
// mistaken for a real one. Same tokenizer as find_delim in tools/lib/comments.sh.
function findTripleQuote(text: string): TripleQuote | undefined {
  let index = 0;
  while (index < text.length) {
    const char = text.charAt(index);
    if (char === '#') return undefined;
    if (char !== '"' && char !== "'") {
      index += 1;
      continue;
    }
    const three = text.slice(index, index + 3);
    if (three === DOUBLE_QUOTE_DOC || three === SINGLE_QUOTE_DOC) {
      return { delimiter: three, at: index };
    }
    index = skipQuoted(text, index);
  }
  return undefined;
}

interface HashState {
  inDocument: boolean;
  inString: boolean;
  openDelimiter: string;
}

// A line with a triple quote on it, outside any open string: a docstring
// opener (or a one-line docstring) when the quote starts the line, otherwise
// the start of a string that is code.
function openTripleQuote(text: string, found: TripleQuote, state: HashState): boolean {
  const rest = text.slice(found.at + 3);
  const closesAt = rest.indexOf(found.delimiter);
  if (closesAt >= 0) return found.at === 0 && trim(rest.slice(closesAt + 3)) === '';
  state.openDelimiter = found.delimiter;
  if (found.at === 0) {
    state.inDocument = true;
    return true;
  }
  state.inString = true;
  return false;
}

// `#` lines; `pyish` additionally tracks a triple-quoted docstring block
// opened at the start of a line, and a triple-quoted string opened anywhere
// else (a call argument, an assignment's right-hand side). The latter is code,
// and its lone closing delimiter on a later line is a close, never a second
// docstring opening. A line-1 shebang is never a comment line either way.
function classifyHashStyle(lines: readonly string[], pyish: boolean): boolean[] {
  const state: HashState = { inDocument: false, inString: false, openDelimiter: '' };
  return lines.map((line, index) => {
    const text = trim(line);
    if (index === 0 && text.startsWith('#!')) return false;
    if (state.inDocument) {
      const at = text.indexOf(state.openDelimiter);
      // A comma or paren after the closer still closes it: the string was a call argument.
      if (at >= 0 && /^(?:[,)].*)?$/.test(trim(text.slice(at + 3)))) state.inDocument = false;
      return true;
    }
    if (state.inString) {
      if (text.includes(state.openDelimiter)) state.inString = false;
      return false;
    }
    if (text.startsWith('#')) return true;
    const found = pyish ? findTripleQuote(text) : undefined;
    return found !== undefined && openTripleQuote(text, found, state);
  });
}

/** One boolean per input line, `true` when that line is entirely a comment. */
export function classifyCommentLines(
  lines: readonly string[],
  style: CommentStyle
): readonly boolean[] {
  const normalized = withoutBom(lines);
  switch (style) {
    case 'c':
      return classifyCStyle(normalized);
    case 'pyhash':
      return classifyHashStyle(normalized, true);
    case 'hash':
      return classifyHashStyle(normalized, false);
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
