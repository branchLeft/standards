import type { FileSystemPort } from './fileSystemPort.ts';

// How far up from the repo root to look for a hoisted binary, the same
// direction node's own module resolution walks (`node_modules`, then the
// parent's `node_modules`, and so on). Generous enough for any real workspace
// nesting; cheap to check even when it finds nothing.
const MAX_ANCESTOR_LEVELS = 6;

// Resolves a binary as node would: `node_modules/.bin/<name>` at the repo root, then each
// ancestor's, for a hoisted workspace. Never falls through to `npx`, which would fetch from
// the network or stall a job until timeout.
export function isBinaryInstalled(fs: FileSystemPort, root: string, binaryName: string): boolean {
  for (let depth = 0; depth <= MAX_ANCESTOR_LEVELS; depth += 1) {
    const path = `${'../'.repeat(depth)}node_modules/.bin/${binaryName}`;
    if (fs.exists(root, path)) {
      return true;
    }
  }
  return false;
}
