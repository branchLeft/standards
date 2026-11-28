import { describe, expect, it } from 'vitest';
import type { ResourceView } from './finding.js';
import { checkOwnerLabels, checkServerName, SERVER_NAME_PATTERN } from './naming.js';

function server(properties: Record<string, unknown>): ResourceView {
  return {
    type: 'hcloud:index/server:Server',
    name: 'host',
    urn: 'urn:test:host',
    props: properties,
  };
}

function network(properties: Record<string, unknown>): ResourceView {
  return {
    type: 'hcloud:index/network:Network',
    name: 'net',
    urn: 'urn:test:net',
    props: properties,
  };
}

describe('NAM-5 checkServerName', () => {
  it.each(['worker1', 'edge2', 'mail-relay12', 'a9'])('accepts %s', (name) => {
    expect(checkServerName(server({ name }))).toEqual([]);
  });

  it.each(['worker', 'Worker1', 'worker01', 'worker0', 'web-1', '1worker', 'worker1.example', ''])(
    'refuses "%s"',
    (name) => {
      const [found, ...rest] = checkServerName(server({ name }));
      expect(rest).toEqual([]);
      expect(found).toMatchObject({
        clause: 'NAM-5',
        file: 'urn:test:host',
        line: 0,
        level: 'error',
      });
      expect(found?.message).toContain(`"${name}"`);
    }
  );

  it('refuses a server with no name', () => {
    const [found] = checkServerName(server({}));
    expect(found?.message).toContain('no name');
  });

  it('refuses a name that is not a string', () => {
    expect(checkServerName(server({ name: 4 }))).toHaveLength(1);
  });

  it('ignores a resource that is not a server', () => {
    expect(checkServerName(network({ name: 'platform' }))).toEqual([]);
  });

  it('anchors the pattern at both ends', () => {
    expect(SERVER_NAME_PATTERN.test('xx worker1 yy')).toBe(false);
  });
});

describe('NAM-6 checkOwnerLabels', () => {
  const owner = { repo: 'shared-infra', stack: 'production' };

  it('accepts both labels, with others beside them', () => {
    expect(checkOwnerLabels(network({ labels: { ...owner, env: 'production' } }))).toEqual([]);
  });

  it('names each missing label separately', () => {
    const found = checkOwnerLabels(network({}));
    expect(found.map((f) => f.message.match(/"(\w+)" label/)?.[1])).toEqual(['repo', 'stack']);
    expect(found.every((f) => f.clause === 'NAM-6' && f.file === 'urn:test:net')).toBe(true);
  });

  it('refuses a label held without a value', () => {
    expect(checkOwnerLabels(network({ labels: { repo: '', stack: 'production' } }))).toHaveLength(
      1
    );
  });

  it('refuses a label whose value is not a string', () => {
    expect(checkOwnerLabels(network({ labels: { repo: 3, stack: 'production' } }))).toHaveLength(1);
  });

  it('refuses labels that are not an object', () => {
    expect(checkOwnerLabels(network({ labels: 'repo=a,stack=b' }))).toHaveLength(2);
    expect(checkOwnerLabels(network({ labels: null }))).toHaveLength(2);
  });

  it('treats an unlisted type that carries a labels property as labellable', () => {
    const thing: ResourceView = {
      type: 'x:index/thing:Thing',
      name: 't',
      urn: 'urn:test:t',
      props: { labels: {} },
    };
    expect(checkOwnerLabels(thing)).toHaveLength(2);
  });

  it('ignores an unlisted type with no labels property', () => {
    const thing: ResourceView = {
      type: 'x:index/thing:Thing',
      name: 't',
      urn: 'urn:test:t',
      props: {},
    };
    expect(checkOwnerLabels(thing)).toEqual([]);
  });
});
