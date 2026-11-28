import type { Finding, ResourceView } from './finding.js';

/** Resource types that are hosts, so NAM-5 reads their `name` property. */
export const SERVER_TYPES: readonly string[] = ['hcloud:index/server:Server'];

/**
 * Resource types known to accept labels, whether or not the program set any.
 * Any other resource is labellable when it carries a `labels` property.
 */
export const LABELLABLE_TYPES: readonly string[] = [
  'hcloud:index/server:Server',
  'hcloud:index/network:Network',
  'hcloud:index/firewall:Firewall',
  'hcloud:index/volume:Volume',
  'hcloud:index/primaryIp:PrimaryIp',
  'hcloud:index/floatingIp:FloatingIp',
  'hcloud:index/loadBalancer:LoadBalancer',
  'hcloud:index/sshKey:SshKey',
  'hcloud:index/certificate:Certificate',
  'hcloud:index/placementGroup:PlacementGroup',
];

/** The labels NAM-6 requires: the owning repo and the owning stack. */
export const REQUIRED_LABELS: readonly string[] = ['repo', 'stack'];

/** `<role><n>`: lower-case role words (hyphen-joined), then a number with no leading zero. */
export const SERVER_NAME_PATTERN = /^[a-z]+(?:-[a-z]+)*[1-9][0-9]*$/;

function finding(clause: string, resource: ResourceView, message: string): Finding {
  return { clause, file: resource.urn, line: 0, level: 'error', message };
}

/** NAM-5: a server is named `<role><n>`, such as `worker1`. */
export function checkServerName(resource: ResourceView): Finding[] {
  if (!SERVER_TYPES.includes(resource.type)) {
    return [];
  }
  const name = resource.props['name'];
  if (typeof name !== 'string' || !SERVER_NAME_PATTERN.test(name)) {
    const shown = typeof name === 'string' ? `"${name}"` : 'no name';
    return [
      finding(
        'NAM-5',
        resource,
        `server ${resource.name} has ${shown}; a host is named <role><n>, such as worker1`
      ),
    ];
  }
  return [];
}

function isLabellable(resource: ResourceView): boolean {
  return LABELLABLE_TYPES.includes(resource.type) || 'labels' in resource.props;
}

/** NAM-6: every resource that accepts labels carries both the repo and the stack label. */
export function checkOwnerLabels(resource: ResourceView): Finding[] {
  if (!isLabellable(resource)) {
    return [];
  }
  const labels = resource.props['labels'];
  const held: Record<string, unknown> =
    typeof labels === 'object' && labels !== null ? (labels as Record<string, unknown>) : {};
  return REQUIRED_LABELS.filter((key) => {
    const value = held[key];
    return typeof value !== 'string' || value === '';
  }).map((key) =>
    finding(
      'NAM-6',
      resource,
      `${resource.type} ${resource.name} has no "${key}" label; every cloud resource names the repo and the stack that own it`
    )
  );
}
