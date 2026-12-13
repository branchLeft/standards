// STD-005: an added line may not carry an inline exemption marker. The marker
// texts below are assembled from parts so that this file adds none itself.
import { describe, expect, it } from 'vitest';
import { FakeFileSystem } from './test-support/fakeFileSystem.ts';
import { FakeGitClient } from './test-support/fakeGitClient.ts';
import { InlineExemptionGate, markerIn } from './inlineExemptionGate.ts';
import { Ratchet } from './ratchet.ts';
import type { Finding } from './finding.ts';

const ROOT = '/repo';
const BASE = 'base1';
const CLAUSE = 'STD-005';

const MARKERS: ReadonlyArray<readonly [string, string]> = [
  ['standards clause allow', ['standards', 'allow-next-line TS-9 a reason'].join('-')],
  ['docs-lint line disable', ['docs', 'lint-disable-next-line MD013 a reason'].join('-')],
  ['opv-lint line disable', ['opv', 'disable-next-line a reason'].join('-')],
  ['hadolint ignore', ['# hadolint', 'ignore=DL3008'].join(' ')],
  ['nosec', ['# ', 'nosec'].join('')],
  ['gitleaks allow', ['gitleaks', ':allow'].join('')],
  ['kics ignore', ['kics-scan', 'ignore-line'].join(' ')],
  ['trivy ignore', ['trivy', ':ignore:AVD-1'].join('')],
  ['semgrep ignore', ['no', 'semgrep'].join('')],
];

function addedPatch(file: string, added: readonly string[]): string {
  return [
    `diff --git a/${file} b/${file}`,
    `--- a/${file}`,
    `+++ b/${file}`,
    `@@ -1,0 +1,${added.length} @@`,
    ...added.map((line) => `+${line}`),
    '',
  ].join('\n');
}

interface Setup {
  readonly patch?: string | undefined;
  readonly base?: string | undefined;
  readonly standardsignore?: string;
  readonly mode?: 'warn' | 'enforce';
  readonly promoted?: boolean;
}

function run(setup: Setup): readonly Finding[] {
  const fs = new FakeFileSystem();
  if (setup.standardsignore !== undefined) {
    fs.set(ROOT, '.standardsignore', setup.standardsignore);
  }
  const git = new FakeGitClient({
    root: ROOT,
    files: ['a.ts'],
    mergeBases: setup.base === undefined ? {} : { 'origin/main..HEAD': setup.base },
    patches: setup.patch === undefined ? {} : { [BASE]: setup.patch },
  });
  const ratchet = Ratchet.init(git, fs, ROOT, {
    mode: setup.mode ?? 'enforce',
    promoted: setup.promoted === false ? new Set() : new Set([CLAUSE]),
  });
  return new InlineExemptionGate(ratchet, git).run({ root: ROOT, mode: setup.mode ?? 'enforce' });
}

function errors(findings: readonly Finding[]): readonly Finding[] {
  return findings.filter((finding) => finding.level === 'error');
}

describe('markerIn', () => {
  it.each(MARKERS)('recognises a %s', (name, text) => {
    expect(markerIn(text)).toBe(name);
  });

  it('ignores ordinary code and comments', () => {
    expect(markerIn('const a = 1; // a normal comment')).toBeUndefined();
    expect(markerIn('nosec is just a word here')).toBeUndefined();
  });
});

describe('InlineExemptionGate', () => {
  it.each(MARKERS)('fails an added line carrying a %s', (name, text) => {
    const findings = run({ base: BASE, patch: addedPatch('a.ts', ['const x = 1;', text]) });
    const failed = errors(findings);
    expect(failed).toHaveLength(1);
    expect(failed[0]).toMatchObject({ clause: CLAUSE, file: 'a.ts', line: 2, level: 'error' });
    expect(failed[0]?.message).toContain(name);
    expect(failed[0]?.message).toContain('a.ts:2');
  });

  it('names both routes in the refusal', () => {
    const [finding] = errors(
      run({ base: BASE, patch: addedPatch('a.ts', [MARKERS[3]?.[1] ?? '']) })
    );
    expect(finding?.message).toMatch(/fix the cause/);
    expect(finding?.message).toMatch(/\.standardsignore/);
    expect(finding?.message).toMatch(/owner/);
  });

  it('fails whatever the mode says', () => {
    const text = MARKERS[4]?.[1] ?? '';
    for (const mode of ['warn', 'enforce'] as const) {
      const failed = errors(run({ base: BASE, patch: addedPatch('a.ts', [text]), mode }));
      expect(failed).toHaveLength(1);
    }
  });

  it('passes a branch that leaves a marker already on main alone', () => {
    const findings = run({ base: BASE, patch: addedPatch('a.ts', ['const b = 2;']) });
    expect(findings).toEqual([]);
  });

  it('passes a marker on a removed line', () => {
    const patch = [
      'diff --git a/a.ts b/a.ts',
      '--- a/a.ts',
      '+++ b/a.ts',
      '@@ -1 +0,0 @@',
      `-${MARKERS[4]?.[1] ?? ''}`,
      '',
    ].join('\n');
    expect(run({ base: BASE, patch })).toEqual([]);
  });

  it('is exempted for a file and this clause by .standardsignore', () => {
    const findings = run({
      base: BASE,
      patch: addedPatch('a.ts', [MARKERS[4]?.[1] ?? '']),
      standardsignore: 'a.ts\tSTD-005\t# reason\n',
    });
    expect(errors(findings)).toEqual([]);
    expect(findings.map((finding) => finding.level)).toEqual(['exempt']);
  });

  it('is not exempted by a .standardsignore line for another clause', () => {
    const findings = run({
      base: BASE,
      patch: addedPatch('a.ts', [MARKERS[4]?.[1] ?? '']),
      standardsignore: 'a.ts\tTS-2\t# reason\n',
    });
    expect(errors(findings)).toHaveLength(1);
  });

  it('cannot be exempted by an inline allow for itself', () => {
    const allowFor = ['standards', `allow-next-line ${CLAUSE} a reason`].join('-');
    const findings = run({
      base: BASE,
      patch: addedPatch('a.ts', [allowFor, MARKERS[4]?.[1] ?? '']),
    });
    expect(errors(findings).map((finding) => finding.line)).toEqual([1, 2]);
  });

  it('fails, saying so, when the merge base cannot be read', () => {
    const findings = run({ base: undefined, patch: addedPatch('a.ts', ['x']) });
    expect(errors(findings)).toHaveLength(1);
    expect(errors(findings)[0]?.message).toMatch(/merge base/);
  });

  it('fails, saying so, when the diff cannot be read', () => {
    const findings = run({ base: BASE, patch: undefined });
    expect(errors(findings)).toHaveLength(1);
    expect(errors(findings)[0]?.message).toMatch(/diff/);
  });

  it('fails a quoted path it cannot read', () => {
    const patch = [
      'diff --git a/x b/x',
      '--- a/x',
      '+++ "b/we\\tird.ts"',
      '@@ -0,0 +1 @@',
      '+x',
      '',
    ].join('\n');
    const findings = run({ base: BASE, patch });
    expect(errors(findings)).toHaveLength(1);
  });

  it('reports advisory, never failing, while the clause is not promoted', () => {
    const findings = run({
      base: BASE,
      patch: addedPatch('a.ts', [MARKERS[4]?.[1] ?? '']),
      promoted: false,
    });
    expect(findings.map((finding) => finding.level)).toEqual(['advisory']);
  });
});

describe('the semgrep marker in each comment form', () => {
  // The word is built from parts; the pattern is the bare word, case-insensitive.
  const SEMGREP = ['no', 'semgrep'].join('');
  it.each([
    ['a hash comment', `# ${SEMGREP}`],
    ['a slash comment', `// ${SEMGREP}`],
    ['a block comment', `/* ${SEMGREP} */`],
    ['an HTML comment', `<!-- ${SEMGREP} -->`],
    ['an upper-case word', `// ${SEMGREP.toUpperCase()}`],
  ])('fails %s', (_form, text) => {
    const failed = errors(run({ base: BASE, patch: addedPatch('a.ts', [text]) }));
    expect(failed).toHaveLength(1);
    expect(failed[0]?.message).toContain('semgrep ignore');
  });
});
