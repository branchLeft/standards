import { execFileSync } from 'node:child_process';

/**
 * The git operations the ratchet needs. Behind an interface so a test drives
 * the ratchet's merge-base and diff logic without a real repository.
 */
export interface GitClient {
  /** Absolute path to the repository root, or `undefined` outside one. */
  repoRoot(cwd: string): string | undefined;
  /** Every tracked file, repo-root-relative. */
  lsFiles(cwd: string): readonly string[];
  /** The merge-base commit of `a` and `b`, or `undefined` if either is unresolvable. */
  mergeBase(cwd: string, a: string, b: string): string | undefined;
  /** Paths changed (added/modified/renamed, never deleted) in `range`. */
  diffNameOnly(cwd: string, range: string): readonly string[];
  /** Short SHA of `HEAD`, or `?` outside a repository — matches the bash fallback. */
  headShortSha(cwd: string): string;
  /**
   * The zero-context patch from `base` to `HEAD`, or `undefined` when git cannot
   * produce it. Read by {@link parseAddedLines}; a caller must treat `undefined` as a failure.
   */
  diffPatch(cwd: string, base: string): string | undefined;
}

function runGit(cwd: string, commandArguments: readonly string[]): string | undefined {
  try {
    return execFileSync('git', commandArguments, {
      cwd,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
    });
  } catch {
    return undefined;
  }
}

function splitLines(output: string | undefined): readonly string[] {
  if (!output) {
    return [];
  }
  return output.split('\n').filter((line) => line.length > 0);
}

/** Shells out to the system `git`, exactly as `ratchet.sh` does. */
export class NodeGitClient implements GitClient {
  repoRoot(cwd: string): string | undefined {
    const out = runGit(cwd, ['rev-parse', '--show-toplevel']);
    return out?.trim() || undefined;
  }

  lsFiles(cwd: string): readonly string[] {
    return splitLines(runGit(cwd, ['ls-files']));
  }

  mergeBase(cwd: string, a: string, b: string): string | undefined {
    const out = runGit(cwd, ['merge-base', a, b]);
    return out?.trim() || undefined;
  }

  diffNameOnly(cwd: string, range: string): readonly string[] {
    return splitLines(runGit(cwd, ['diff', '--name-only', '--diff-filter=d', range]));
  }

  headShortSha(cwd: string): string {
    const out = runGit(cwd, ['rev-parse', '--short', 'HEAD']);
    return out?.trim() || '?';
  }

  diffPatch(cwd: string, base: string): string | undefined {
    // Fixed prefixes, so a user's diff.noprefix cannot change how paths read.
    // A large diff is allowed to be large: a limit that truncates is a failure
    // the caller reports, never a silent short read.
    try {
      return execFileSync(
        'git',
        [
          '-c',
          'core.quotePath=false',
          'diff',
          '--unified=0',
          '--no-color',
          '--no-ext-diff',
          // A .gitattributes in the same change can mark a file binary or unset its diff,
          // which would hide its added lines. --text reads every file as text.
          '--text',
          '--no-textconv',
          '--src-prefix=a/',
          '--dst-prefix=b/',
          base,
          'HEAD',
        ],
        {
          cwd,
          encoding: 'utf8',
          maxBuffer: 1024 * 1024 * 1024,
          stdio: ['ignore', 'pipe', 'ignore'],
        }
      );
    } catch {
      return undefined;
    }
  }
}
