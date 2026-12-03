import type { ResourceValidation, ResourceValidationPolicy } from '@pulumi/policy';
import type { Finding, ResourceView } from './finding.js';
import { checkOwnerLabels, checkServerName } from './naming.js';

/** A policy as data: the clause it enforces and the pure check behind it. */
export interface StandardsPolicy {
  readonly name: string;
  readonly clause: string;
  readonly description: string;
  readonly check: (resource: ResourceView) => Finding[];
}

export const STANDARDS_POLICIES: readonly StandardsPolicy[] = [
  {
    name: 'nam-5-host-named-by-role',
    clause: 'NAM-5',
    description: 'A host is named <role><n>: what it does, then a number, such as worker1.',
    check: checkServerName,
  },
  {
    name: 'nam-6-owner-labels',
    clause: 'NAM-6',
    description: 'Every resource that accepts labels carries the repo and stack labels.',
    check: checkOwnerLabels,
  },
];

/** The text a violation shows in a preview: the clause first, so a reader can look it up. */
export function renderViolation(finding: Finding): string {
  return `${finding.clause}: ${finding.message}`;
}

/** Turns one policy into the engine's own shape; every finding becomes one reported violation. */
export function toResourcePolicy(
  policy: StandardsPolicy
): ResourceValidationPolicy & { readonly validateResource: ResourceValidation } {
  return {
    name: policy.name,
    description: policy.description,
    enforcementLevel: 'mandatory',
    validateResource: (resource, reportViolation): void => {
      for (const finding of policy.check(resource)) {
        reportViolation(renderViolation(finding));
      }
    },
  };
}
