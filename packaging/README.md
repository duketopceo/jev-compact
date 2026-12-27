# Keep Receipts packaging: mise github backend (staged draft)

No release exists yet. This directory stages the release pipeline and
the install contract so that, once a `vX.Y.Z` tag is cut from
duketopceo/jev-compact, mise can install it with zero plugin code.

## Install (once a release is published)

```
mise use -g github:duketopceo/jev-compact
Keep Receipts --help   # TODO: confirm the shell exposes --help
```

Pin a version (mise versions are the release tag without the `v`):

```
mise use -g github:duketopceo/jev-compact@0.1.0
mise ls-remote github:duketopceo/jev-compact
```

Or in `mise.toml`:

```toml
[tools]
"github:duketopceo/jev-compact" = "latest"
```

No tool options should be needed: asset names start with the repo name
and carry OS/arch tokens, which is what mise autodetection scores on.
If a future release ever ships extra assets that confuse the pick, the
documented escape hatches are `matching` / `asset_pattern`, e.g.
`mise use 'github:duketopceo/jev-compact[matching=Keep Receipts-]'`.

There is no short name (`mise use Keep Receipts`) and there will not be
one soon: the mise registry is curated for widely used tools, normally
at least 5,000 GitHub stars with real outside use, and most proposals
are declined. The `github:` backend needs no registry entry; the
registry only adds shorthand. Revisit if the project ever clears the
bar, preferring an aqua-backed entry at that point (see
`aqua-registry.yaml`).

## Release contract

Cut by `.github/workflows/release.yml` (staged in this directory; copy
to the repo root `.github/workflows/` to activate). Trigger: semver
tag `v<major>.<minor>.<patch>` only.

Assets per release:

```
Keep Receipts-<version>-linux-x86_64.tar.gz
Keep Receipts-<version>-linux-arm64.tar.gz
Keep Receipts-<version>-macos-x86_64.tar.gz
Keep Receipts-<version>-macos-arm64.tar.gz
Keep Receipts-<version>-windows-x86_64.zip
Keep Receipts-<version>-windows-arm64.zip
SHA256SUMS
```

Archive root (no leading directory): `Keep Receipts` wrapper
(`Keep Receipts.cmd` on Windows), `Keep Receipts-core` Blood binary
(`.exe` on Windows), `python/jev_compact/` Python shell source,
`README.md`, `LICENSE`. The wrapper needs `python3` on PATH; the shell
owns API keys, network, redaction, scoring, and the MCP restore
server. The Blood binary (pinned Blood 0.0.23, pre-alpha) never sees
a key.

mise verifies the download against the digest GitHub reports or the
release checksum file, and checks GitHub artifact attestations when
present; `SHA256SUMS` is generated over every archive in the release
job, and attestation is a marked TODO in the workflow.

## Blockers before first release

- Blood install in CI: pinned, checksum-verified, per platform. The
  workflow step currently fails loudly on purpose.
- Proof Blood 0.0.23 builds `compact_core` on macOS, Windows, and
  arm64, not just Linux x86_64. Drop matrix legs that do not build;
  do not ship untested cross-builds. Runner labels (Intel macOS,
  Windows arm64) need re-verification at release time.
- Python shell layout and entry point in the release repo
  (`src/jev_compact/__main__.py` assumed), how the shell locates
  `Keep Receipts-core` beside the wrapper, and a smoke fixture for the
  core's spans-JSON-in/decisions-JSON-out interface.
- Release notes source and 0.x prerelease policy. The workflow creates
  a draft release; publishing stays a human step until the pipeline
  has one clean end-to-end run.
- End-to-end test on a clean machine per platform:
  `mise use -g github:duketopceo/jev-compact@<version>` picks the
  right asset, checksum verifies, wrapper runs.

## Sources

- mise github backend: https://mise.en.dev/dev-tools/backends/github.html
  (asset scoring, `matching`/`asset_pattern`, verification, version =
  tag without `v`, `-g` for global).
- mise registry bar: https://mise.en.dev/contributing/registry.html
  (5,000-star popularity bar, backend tiers, no entry needed for
  `github:owner/repo`).
- aqua registry config: https://aquaproj.github.io/docs/reference/registry-config/
