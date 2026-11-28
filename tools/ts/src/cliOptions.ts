import type { RatchetMode } from './ratchet.ts';

export interface CliOptions {
  readonly mode?: RatchetMode | undefined;
  readonly json: boolean;
  /**
   * Skips the bash gates a caller's standards.yml already runs directly, so an audit from a
   * caller's checkout does not run them twice. TypeScript gates still run; promoted ones fail.
   */
  readonly advisoryOnly: boolean;
}

/**
 * Parses `audit.ts`'s CLI surface, outside `bin/audit.ts` so it is testable without `main()`.
 * @throws {Error} an unrecognised option, or a `--mode` other than `warn`/`enforce`.
 */
export function parseCliOptions(argv: readonly string[]): CliOptions {
  let mode: RatchetMode | undefined;
  let json = false;
  let advisoryOnly = false;
  for (let index = 0; index < argv.length; index += 1) {
    const argument = argv[index];
    if (argument === '--json') {
      json = true;
    } else if (argument === '--advisory-only') {
      advisoryOnly = true;
    } else if (argument === '--mode') {
      index += 1;
      const value = argv[index];
      if (value !== 'warn' && value !== 'enforce') {
        throw new Error(`standards-audit: --mode must be 'warn' or 'enforce', got '${value}'`);
      }
      mode = value;
    } else {
      throw new Error(`standards-audit: unknown option ${argument}`);
    }
  }
  return { mode, json, advisoryOnly };
}
