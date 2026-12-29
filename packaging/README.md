# Keep Receipts packaging and release contract

Release `v0.1.0` is published. The active workflow is
`.github/workflows/release.yml`. There are no staged workflow copies under
`packaging/`.

## Install

```sh
mise use -g github:duketopceo/keep-receipts@0.1.0
keep-receipts --help
```

Pin the version explicitly. Mise versions are the release tag without the `v`.
Mise's default 24-hour minimum release age can hide a freshly published release
from `@latest`; install the explicit version or wait for the release to age in.

List available versions:

```sh
mise ls-remote github:duketopceo/keep-receipts
```

Or in `mise.toml`:

```toml
[tools]
"github:duketopceo/keep-receipts" = "latest"
```

Asset names start with `keep-receipts` and carry OS/arch tokens matching
mise autodetection. The `github:` backend needs no registry entry.

## Release contract

Assets per release:

```
keep-receipts-<version>-linux-x86_64.tar.gz
keep-receipts-<version>-linux-arm64.tar.gz
keep-receipts-<version>-macos-x86_64.tar.gz
keep-receipts-<version>-macos-arm64.tar.gz
keep-receipts-<version>-windows-x86_64.zip
SHA256SUMS
```

Release `v0.1.0` also attaches `duketopceo-keep-receipts-0.1.0.tgz`, an
npm-compatible package tarball. The same package is published on npm as
`@duketopceo/keep-receipts@0.1.0`:
https://www.npmjs.com/package/@duketopceo/keep-receipts. The npm package
contains the Pi and OpenCode harness adapters, not the Python or mise CLI.

Archive root: `keep-receipts` wrapper (`keep-receipts.cmd` on Windows),
optional `keep-receipts-core` Blood binary, and `python/` containing
`jev_compact/`, `shell/`, and `mcp_restore/`, plus README and LICENSE.
The wrapper needs `python3` on PATH on Linux/macOS and `python` on Windows.

Blood 0.0.23 has prebuilt toolchains for Linux x86_64, Linux arm64, and
macOS arm64 only. Those three archives include `keep-receipts-core`.
macOS x86_64 and Windows x86_64 ship the Python fallback shell without a
core binary; the wrapper handles the missing binary by falling back to
`shell/core.py`. The Blood binary never sees an API key.

The release job creates a draft GitHub release and `SHA256SUMS`; publishing
stays a human step. GitHub artifact attestation is not enabled yet.

## Release checklist

- Confirm the release dry run is green across all five matrix legs.
- Smoke-test each archive on a clean machine, including a fallback-only
  archive with no core binary.
- Decide the 0.x prerelease policy and release notes source.
- Confirm `mise use github:duketopceo/keep-receipts@<version>` selects the
  right asset and verifies its checksum on each platform.
- Resolve any gitleaks findings before tagging.
