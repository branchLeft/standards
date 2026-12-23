---
'@branchleft/eslint-config': patch
'@branchleft/prettier-config': patch
'@branchleft/tsconfig': patch
'@branchleft/vitest-config': patch
---

The workflow gate (check-workflows) and the raw-SQL gate (check-raw-sql) now run in seconds instead of minutes on large repositories. On ghost-platform, check-workflows went from about 192 seconds to 8 seconds and check-raw-sql from 78 seconds to 5 seconds.

Under the C locale every finding, exemption and exit code is unchanged. Under a UTF-8 locale a run line with an invalid byte and a mutating command (such as --write) can add one CI-4 finding. Two gaps existed before and remain: accented file names are skipped by the raw-SQL gate, and under a UTF-8 locale an invalid byte can hide some workflow findings.
