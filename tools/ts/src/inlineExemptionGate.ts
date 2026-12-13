import type { Finding } from './finding.ts';
import type { Gate, GateContext } from './gate.ts';
import type { GitClient } from './gitClient.ts';
import type { Ratchet } from './ratchet.ts';
import { parseAddedLines } from './addedLines.ts';

/** STD-005: an added line may not carry an inline exemption marker. */
export const INLINE_EXEMPTION_CLAUSE = 'STD-005';

const BASE_REF = 'origin/main';

interface MarkerKind {
  readonly name: string;
  readonly pattern: RegExp;
}

// The marker list, read from the tools that honour each marker. Every pattern
// is written so that its own source text does not match it (a character class
// around one letter), so this file can be added by a pull request itself.
// Matching is case-insensitive: the scanners read them that way.
const INLINE_MARKERS: readonly MarkerKind[] = [
  { name: 'standards clause allow', pattern: /standards[-]allow\b/i },
  { name: 'docs-lint line disable', pattern: /docs-lint[-]disable/i },
  { name: 'opv-lint line disable', pattern: /opv[-]disable/i },
  { name: 'hadolint ignore', pattern: /#[ \t]*hadolin[t][ \t]+(?:global[ \t]+)?igno[r]e[ \t]*=/i },
  { name: 'nosec', pattern: /#[ \t]*nos[e]c\b/i },
  { name: 'gitleaks allow', pattern: /gitleak[s]:allow/i },
  {
    name: 'kics ignore',
    pattern: /kics-sca[n][ \t]+(?:igno[r]e-line|igno[r]e-block|disable[ \t]*=)/i,
  },
  { name: 'trivy ignore', pattern: /triv[y]:igno[r]e/i },
  { name: 'semgrep ignore', pattern: /#[ \t]*nosemgre[p]\b/i },
];

/** The name of the first inline allow or ignore marker `line` carries, or `undefined`. */
export function markerIn(line: string): string | undefined {
  return INLINE_MARKERS.find((marker) => marker.pattern.test(line))?.name;
}

/**
 * Fails a pull request that ADDS a line carrying an inline exemption marker.
 * Only added lines are read, so a marker already on `origin/main` never fails a
 * branch that leaves it alone. The level does not follow `.standards.mode`:
 * a changed line is the only thing read, so warn mode would have nothing to
 * soften. An unreadable base or diff is a failure, never a pass.
 */
export class InlineExemptionGate implements Gate {
  readonly id = 'inline-exemptions';
  readonly clauses = [INLINE_EXEMPTION_CLAUSE];
  readonly advisory: boolean;

  private readonly ratchet: Ratchet;
  private readonly git: GitClient;

  // Erasable TypeScript forbids parameter properties.
  constructor(ratchet: Ratchet, git: GitClient) {
    this.ratchet = ratchet;
    this.git = git;
    this.advisory = !ratchet.isPromoted(INLINE_EXEMPTION_CLAUSE);
  }

  run(_context: GateContext): readonly Finding[] {
    const root = this.ratchet.root;
    const base = this.git.mergeBase(root, BASE_REF, 'HEAD');
    if (base === undefined) {
      return [
        this.unreadable(
          `cannot read the merge base with ${BASE_REF}, so the added lines cannot be found; the checkout needs full history (fetch-depth 0) and ${BASE_REF} must exist`
        ),
      ];
    }
    const patch = this.git.diffPatch(root, base);
    if (patch === undefined) {
      return [this.unreadable(`cannot read the diff from ${base} to HEAD`)];
    }
    const reading = parseAddedLines(patch);
    const findings: Finding[] = reading.unreadable.map((path) =>
      this.unreadable(
        `cannot read the path ${path} in the diff, so its added lines are not checked`
      )
    );
    for (const added of reading.lines) {
      const marker = markerIn(added.text);
      if (marker !== undefined) {
        findings.push(this.markerFinding(added.file, added.line, marker));
      }
    }
    return findings;
  }

  private markerFinding(file: string, line: number, marker: string): Finding {
    const message =
      `${file}:${line} carries ${marker}, and this branch adds it: an exemption lands only by the owner's merge. ` +
      `Remove the marker and fix the cause, or add a line to .standardsignore for ${file} naming ${INLINE_EXEMPTION_CLAUSE} with a reason, which the owner merges.`;
    if (this.ratchet.isExempt(file, INLINE_EXEMPTION_CLAUSE)) {
      return { clause: INLINE_EXEMPTION_CLAUSE, file, line, level: 'exempt', message };
    }
    return { clause: INLINE_EXEMPTION_CLAUSE, file, line, level: this.level(), message };
  }

  private unreadable(message: string): Finding {
    return { clause: INLINE_EXEMPTION_CLAUSE, file: '', line: 0, level: this.level(), message };
  }

  private level(): Finding['level'] {
    return this.advisory ? 'advisory' : 'error';
  }
}
