/** One line a diff adds: its path in the new tree, its number there, and its text without the leading plus. */
export interface AddedLine {
  readonly file: string;
  readonly line: number;
  readonly text: string;
}

export interface AddedLinesReading {
  readonly lines: readonly AddedLine[];
  /** Headers whose path is quoted by git (a tab, quote or backslash in the name); not read, so the caller must refuse. */
  readonly unreadable: readonly string[];
}

const HUNK_HEADER = /^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/;

/**
 * The path a `+++` header names, or `undefined` for a deletion (`/dev/null`).
 * Only the `b/` prefix the caller forces with `--dst-prefix` is stripped.
 */
function pathFromHeader(rest: string): string | undefined | 'quoted' {
  const path = rest.replace(/\t$/, '');
  if (path === '/dev/null') {
    return undefined;
  }
  if (path.startsWith('"')) {
    return 'quoted';
  }
  return path.startsWith('b/') ? path.slice(2) : path;
}

interface ReadState {
  file: string | undefined;
  newLine: number;
  oldLeft: number;
  newLeft: number;
}

/** Reads one line of a hunk body: an addition is recorded, a removal only counted. */
function readBodyLine(state: ReadState, raw: string, lines: AddedLine[]): void {
  if (raw.startsWith('+')) {
    if (state.file !== undefined) {
      lines.push({ file: state.file, line: state.newLine, text: raw.slice(1) });
    }
    state.newLine += 1;
    state.newLeft -= 1;
  } else if (raw.startsWith('-')) {
    state.oldLeft -= 1;
  }
}

/** Reads one line between hunks: a file header or a hunk header moves the state. */
function readHeaderLine(state: ReadState, raw: string, unreadable: string[]): void {
  if (raw.startsWith('diff --git ')) {
    state.file = undefined;
    return;
  }
  if (raw.startsWith('+++ ')) {
    const path = pathFromHeader(raw.slice(4));
    if (path === 'quoted') {
      unreadable.push(raw.slice(4).replace(/\t$/, ''));
      state.file = undefined;
    } else {
      state.file = path;
    }
    return;
  }
  const hunk = HUNK_HEADER.exec(raw);
  if (hunk) {
    state.oldLeft = Number(hunk[1] ?? 1);
    state.newLine = Number(hunk[2]);
    state.newLeft = Number(hunk[3] ?? 1);
  }
}

/**
 * The lines a zero-context unified diff adds, read from its hunk headers.
 * Hunk bodies are counted rather than matched, so an added line whose own text
 * begins `+++` or `---` is read as content and not as a header.
 */
export function parseAddedLines(patch: string): AddedLinesReading {
  const lines: AddedLine[] = [];
  const unreadable: string[] = [];
  const state: ReadState = { file: undefined, newLine: 0, oldLeft: 0, newLeft: 0 };
  for (const raw of patch.split('\n')) {
    if (state.oldLeft > 0 || state.newLeft > 0) {
      readBodyLine(state, raw, lines);
    } else {
      readHeaderLine(state, raw, unreadable);
    }
  }
  return { lines, unreadable };
}
