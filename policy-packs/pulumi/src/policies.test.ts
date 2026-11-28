import type { ResourceValidationArgs } from '@pulumi/policy';
import { describe, expect, it } from 'vitest';
import { renderViolation, STANDARDS_POLICIES, toResourcePolicy } from './policies.js';
import { FIXTURES, runSelfTest } from './selfTest.js';
import type { PolicyFixture } from './selfTest.js';

/** Only what the checks read; the engine supplies the rest at preview. */
function validationArguments(properties: Record<string, unknown>): ResourceValidationArgs {
  return {
    type: 'hcloud:index/server:Server',
    name: 'host',
    urn: 'urn:test:host',
    props: properties,
  } as unknown as ResourceValidationArgs;
}

/** Runs every policy in the pack over one resource, as the engine does, and collects the violations. */
function violationsFor(properties: Record<string, unknown>): string[] {
  const reported: string[] = [];
  for (const policy of STANDARDS_POLICIES) {
    void toResourcePolicy(policy).validateResource(
      validationArguments(properties),
      (message: string): void => {
        reported.push(message);
      }
    );
  }
  return reported;
}

describe('the pack', () => {
  it('has one policy per clause, each named after its clause', () => {
    expect(STANDARDS_POLICIES.map((policy) => policy.clause)).toEqual(['NAM-5', 'NAM-6']);
    for (const policy of STANDARDS_POLICIES) {
      expect(policy.name.startsWith(policy.clause.toLowerCase())).toBe(true);
    }
  });

  it('hands the engine a mandatory policy of the same name for every policy', () => {
    for (const policy of STANDARDS_POLICIES) {
      const engine = toResourcePolicy(policy);
      expect(engine.name).toBe(policy.name);
      expect(engine.enforcementLevel).toBe('mandatory');
    }
  });

  it('reports each finding as one violation, clause first', () => {
    const reported = violationsFor({ name: 'Worker' });
    expect(reported).toHaveLength(3);
    expect(reported[0]).toMatch(/^NAM-5: server host has "Worker"/);
    expect(reported.slice(1).every((message) => message.startsWith('NAM-6: '))).toBe(true);
  });

  it('reports nothing for a compliant resource', () => {
    expect(violationsFor({ name: 'worker1', labels: { repo: 'r', stack: 's' } })).toEqual([]);
  });

  it('renders a finding as its clause and message', () => {
    const finding = { clause: 'NAM-5', file: 'u', line: 0, level: 'error', message: 'm' } as const;
    expect(renderViolation(finding)).toBe('NAM-5: m');
  });
});

describe('the self-test, which stands in for a violating program per policy (PUL-13)', () => {
  it('passes on the shipped pack', () => {
    expect(runSelfTest()).toEqual([]);
  });

  it('fails a policy that has no violating program', () => {
    expect(runSelfTest(STANDARDS_POLICIES, FIXTURES.slice(1))).toEqual([
      expect.stringContaining('NAM-5: no violating program'),
    ]);
  });

  it('fails a policy whose violating program is empty', () => {
    const empty: PolicyFixture[] = FIXTURES.map((fixture) => ({ ...fixture, violating: [] }));
    expect(runSelfTest(STANDARDS_POLICIES, empty)).toHaveLength(2);
  });

  it('fails a policy that lets its violating program through', () => {
    const blind = STANDARDS_POLICIES.map((policy) => ({ ...policy, check: (): [] => [] }));
    const failures = runSelfTest(blind);
    expect(failures.length).toBeGreaterThan(0);
    expect(failures.every((failure) => failure.includes('should be refused and was not'))).toBe(
      true
    );
  });

  it('fails a policy that refuses its clean program', () => {
    const strict = STANDARDS_POLICIES.map((policy) => ({
      ...policy,
      check: (resource: { readonly urn: string }): ReturnType<typeof policy.check> => [
        { clause: policy.clause, file: resource.urn, line: 0, level: 'error', message: 'always' },
      ],
    }));
    expect(
      runSelfTest(strict).some((failure) => failure.includes('should pass and was refused'))
    ).toBe(true);
  });
});
