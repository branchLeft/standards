/**
 * One policy result, in the finding shape every branchLeft gate emits. `file`
 * is the resource URN, because a preview has no source position, and `line` is
 * therefore always 0.
 */
export type FindingLevel = 'error' | 'warning' | 'advisory';

export interface Finding {
  readonly clause: string;
  readonly file: string;
  readonly line: number;
  readonly level: FindingLevel;
  readonly message: string;
}

/** The part of a resource a check reads; a validation's own args are a superset. */
export interface ResourceView {
  readonly type: string;
  readonly name: string;
  readonly urn: string;
  readonly props: Readonly<Record<string, unknown>>;
}
