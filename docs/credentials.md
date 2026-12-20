# Secrets and credentials

Machines generate and hold secrets; the platform owner holds the few keys that can recover or re-mint everything. Which tokens exist, where the escrow is kept and which keys open it are recorded in the private operations docs, not here.

## CRED-1 — nobody is locked out

The platform owner always has a break-glass path (a by-hand route for emergencies) to every resource they own, and it works with CI down.

**Why:** automation that can lock out its owner turns one outage into two.

**Check:** the escrow drill (`CRED-6`) proves the recovery half; review of any change to an access path.

## CRED-2 — generated secrets are never seen

A secret that can be generated is generated on the host that uses it, and a secret no host can generate is supplied by the owner as ciphertext encrypted to that host's own age public key and held as a GitHub environment secret, which only the host decrypts; a person never sees its value.

**Why:** copy and paste is where secrets leak and where the owner's time goes.

**Check:** review of each new secret in the diff and where its value comes from.

## CRED-3 — every host secret is escrowed, by the host

Every host secret is escrowed, by the host holding the secret when it creates or rotates it, encrypted to the owner's escrow keys (a hardware-backed daily key and an offline paper key) and stored as ciphertext in a private off-site bucket; a copy a host escrows itself is encrypted on that host to the owner's offline age key. The owner also exports that ciphertext into the password manager by hand after each batch of values is written, as an IAC-1 step, and no plaintext copy leaves its host.

**Why:** the owner chose every host secret over data-protecting secrets only, because the owner cannot reliably trace which secrets risk data loss. Source: owner decision of 18 Dec 2026, recorded in the private operations docs. Rotation stays the first recovery route for each secret; the escrow is the copy kept outside its host for when rotation is not enough.

**Check:** pending; every host step creating or rotating a host secret runs the escrow step.

## CRED-4 — every generated secret rotates

Every generated secret has a scheduled rotation that waits only for the approval click.

**Why:** a rotation with manual steps does not happen.

**Check:** pending; a script compares the secrets declared in infrastructure code with the rotation workflows.

## CRED-5 — supplier tokens are narrow and re-minted yearly

A supplier token that no API can create is split per supplier project, narrowed by policy where the supplier allows, and re-minted every year from an automatically filed issue.

**Why:** such tokens never expire and cover a whole project, so their scope and age are the only levers we have.

**Check:** pending; a scheduled workflow files the yearly re-mint issue.

## CRED-6 — the escrow is drilled

CI files a recurring drill issue for each escrow copy, monthly if inexpensive and at least twice a year, and CI never decrypts with an escrow key.

**Why:** an escrow nobody has opened has not been proven to work.

**Check:** pending; the scheduled drill workflow and its closed drill issues.

## CRED-7 — CI credentials sit behind the approval

CI credentials are secrets on the protected deploy environment, never repository-wide secrets.

**Why:** a secret a job can read without the approval click bypasses the only human gate.

**Check:** pending; an audit of each repo's repository-level secrets through the GitHub API, failing on any deploy credential.

## CRED-8 — break-glass keys are hardware-backed

The platform owner's SSH key and two-factor logins are hardware-backed, with the private key never in a file on disk.

**Why:** a key file on a laptop can be copied unnoticed, and a hardware-backed key cannot.

**Check:** review of the access inventory in the operations docs.

## CRED-9 — the password manager holds personal logins, hand-supplied secrets and escrow exports

The password manager holds the platform owner's personal logins, the secrets the owner supplies to a machine by hand, and the `CRED-3` escrow exports, which are ciphertext to the owner's escrow keys. A secret that a machine generates (`CRED-2`) is never entered in it in plain text; only its `CRED-3` escrow export is.

**Why:** a value that only the owner can supply needs one place under the owner's control from which it can be supplied again. The escrow exports can be opened only with the owner's escrow keys, which are held outside the password manager.

**Check:** review of the password manager's contents at each escrow drill.

## CRED-10 — secrets are read from files

A service reads its secrets from mounted files (the `*_FILE` convention) rather than plain environment variables, wherever the application supports it.

**Why:** environment variables leak into logs, crash reports and container inspection.

**Check:** pending; a check over Compose files for secret-like environment variables that do not use `_FILE`.

## CRED-11 — gitleaks everywhere

gitleaks runs in pre-commit and in CI in every repo, and any finding fails.

**Why:** a secret caught before the push is a non-event, and one caught after it is an incident.

**Check:** pending; the reusable scan workflow and the gitleaks hook in the shared pre-commit template. An advisory reader (`tools/ts/src/scannerWiringGate.ts`) checks that each repo wires gitleaks into pre-commit and CI.
