---
'@branchleft/eslint-config': patch
'@branchleft/prettier-config': patch
'@branchleft/tsconfig': patch
'@branchleft/vitest-config': patch
---

The workflow gate (check-workflows) and the raw-SQL gate (check-raw-sql) now run in seconds instead of minutes on large repositories. On ghost-platform, check-workflows went from about 192 seconds to 8 seconds and check-raw-sql from 78 seconds to 5 seconds. The answers are the same: every finding, exemption and exit code matches the previous release.
