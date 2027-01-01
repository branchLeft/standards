# branchLeft standards

Engineering rules for branchLeft's repositories, with the shared configuration that applies them and the CI checks that enforce them. They cover the code behind PublicPress, branchLeft's platform for independent journalism, and each rule carries its reasoning so that anyone can argue with it.

The rules are indexed in [docs/index.md](docs/index.md); [ADOPTION.md](ADOPTION.md) says how a repository takes them on.

## Run and test

Use the Node version in `.nvmrc` and pnpm.

```sh
pnpm install --frozen-lockfile
pnpm build
pnpm format:check
pnpm lint:check
pnpm typecheck
pnpm test:unit
pnpm selftest
```

`pnpm selftest` also needs shellcheck.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report a security problem privately, as the [security policy](https://github.com/branchLeft/.github/blob/main/SECURITY.md) describes; do not open a public issue.

The code is [MIT](LICENSE); the prose in `docs/` is [CC BY 4.0](LICENSE-DOCS).
