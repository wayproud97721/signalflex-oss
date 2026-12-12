# Contributing to SignalFlex

Read the [code of conduct](CODE_OF_CONDUCT.md) and [security reporting instructions](SECURITY.md). Use public issues for non-sensitive bugs or design discussions. Describe expected behavior, observed behavior and a reproducible example with synthetic data.

## Prepare a change

1. Start a focused branch from current `main` in the [canonical repository](https://github.com/wayproud97721/signalflex-oss).
2. Follow [installation](docs/INSTALLATION.md) and [testing](docs/TESTING.md) with isolated databases and mocked integrations.
3. Keep changes narrowly scoped. Add regression coverage for failures, permissions and recovery behavior. Keep existing migration files immutable. Review backup coverage for schema changes.
4. Run the backend and frontend tests, exporter verification and production build. Review staged files and generated output for sensitive material.

## Open a pull request

Explain the user impact, behavior changes, verification results and any remaining limitations. Describe migration and rollback considerations when relevant. Use demo accounts for screenshots. Do not include operational history, local machine paths, private deployment information or secrets in commits, issues or reviews.

Contributions are made under the project's [MIT license](LICENSE).
