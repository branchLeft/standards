import type { ResourceView } from './finding.js';
import { STANDARDS_POLICIES } from './policies.js';
import type { StandardsPolicy } from './policies.js';

/**
 * A program the pack must refuse, as the resources it declares. This is the
 * violating test program PUL-13 asks of every policy; a consumer's own preview
 * of a real program is a separate, later piece of evidence.
 */
export interface PolicyFixture {
  readonly clause: string;
  readonly violating: readonly ResourceView[];
  readonly clean: readonly ResourceView[];
}

const TYPE_SERVER = 'hcloud:index/server:Server';
const TYPE_NETWORK = 'hcloud:index/network:Network';

function resource(type: string, name: string, properties: Record<string, unknown>): ResourceView {
  return { type, name, urn: `urn:pulumi:test::fixture::${type}::${name}`, props: properties };
}

const OWNER = { repo: 'example-repo', stack: 'production' };

export const FIXTURES: readonly PolicyFixture[] = [
  {
    clause: 'NAM-5',
    violating: [
      resource(TYPE_SERVER, 'capitalised', { name: 'Worker1' }),
      resource(TYPE_SERVER, 'no-number', { name: 'worker' }),
      resource(TYPE_SERVER, 'leading-zero', { name: 'worker01' }),
      resource(TYPE_SERVER, 'hyphen-before-number', { name: 'web-1' }),
      resource(TYPE_SERVER, 'dotted', { name: 'worker1.example' }),
      resource(TYPE_SERVER, 'unnamed', {}),
    ],
    clean: [
      resource(TYPE_SERVER, 'plain', { name: 'worker1' }),
      resource(TYPE_SERVER, 'hyphenated-role', { name: 'mail-relay12' }),
      resource(TYPE_NETWORK, 'platform', { name: 'platform', labels: OWNER }),
    ],
  },
  {
    clause: 'NAM-6',
    violating: [
      resource(TYPE_NETWORK, 'no-labels', {}),
      resource(TYPE_NETWORK, 'no-stack', { labels: { repo: 'example-repo' } }),
      resource(TYPE_NETWORK, 'no-repo', { labels: { stack: 'production' } }),
      resource(TYPE_NETWORK, 'empty-repo', { labels: { repo: '', stack: 'production' } }),
      resource(TYPE_NETWORK, 'numeric-repo', { labels: { repo: 7, stack: 'production' } }),
      resource('other:index/thing:Thing', 'unlisted-type', { labels: { env: 'production' } }),
    ],
    clean: [
      resource(TYPE_NETWORK, 'owned', { labels: OWNER }),
      resource(TYPE_SERVER, 'worker1', {
        name: 'worker1',
        labels: { ...OWNER, env: 'production' },
      }),
      resource('other:index/thing:Thing', 'takes-no-labels', { size: 3 }),
    ],
  },
];

/** What the self-test found wrong; an empty list is a pass. */
export function runSelfTest(
  policies: readonly StandardsPolicy[] = STANDARDS_POLICIES,
  fixtures: readonly PolicyFixture[] = FIXTURES
): string[] {
  const failures: string[] = [];
  for (const policy of policies) {
    const fixture = fixtures.find((candidate) => candidate.clause === policy.clause);
    if (fixture === undefined) {
      failures.push(`${policy.clause}: no violating program for ${policy.name}`);
      continue;
    }
    if (fixture.violating.length === 0) {
      failures.push(`${policy.clause}: the violating program is empty`);
    }
    for (const declared of fixture.violating) {
      if (!policy.check(declared).some((found) => found.clause === policy.clause)) {
        failures.push(`${policy.clause}: ${declared.name} should be refused and was not`);
      }
    }
    for (const declared of fixture.clean) {
      for (const found of policy.check(declared)) {
        failures.push(
          `${policy.clause}: ${declared.name} should pass and was refused: ${found.message}`
        );
      }
    }
  }
  return failures;
}
