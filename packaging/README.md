# Keep Receipts packaging: mise github backend (staged draft)

No release exists yet. The release workflow is active at
`.github/workflows/release.yml`; `packaging/workflows/` holds matching
staged copies.

## Install (once a release is published)

```
mise use -g github:duketopceo/keep-receipts
keep-receipts --help
```

Pin a version (mise versions are the release tag without the `v`):

```
mise use -g github:duketopceo/keep-receipts@0.1.0
mise ls-remote github:duketopceo/keep-receipts
```

Or in `mise.toml`:

```toml
[tools]
"github:duketopceo/keep-receipts" = "latest"
```

Asset names start with `keep-receipts` and carry OS/arch tokens matching
mise autodetection. There is no short `mise use keep-receipts` registry
entry; the `github:` backend needs none.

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

Archive root: `keep-receipts` wrapper (`keep-receipts.cmd` on Windows),
`keep-receipts-core` Blood binary (`.exe` on Windows), and `python/`
containing `jev_compact/`, `shell/`, and `mcp_restore/`, plus README and
LICENSE. The wrapper needs `python3` on PATH and runs the secure
`keep-receipts` CLI. Blood is built from pinned Blood 0.0.23; the installer
is fetched from the immutable v0.0.23 commit. The Blood binary never sees a
key.

The release job creates a draft GitHub release and `SHA256SUMS`; publishing
stays a human step. GitHub artifact attestation is not enabled yet.

## Blockers before first release

- Verify Blood 0.0.23 builds `compact_core` on every matrix leg and run the
  archive smoke test on a clean machine per platform.
- Decide the 0.x prerelease policy and release notes source.
- Confirm `mise use github:duketopceo/keep-receipts@<version>` selects the
  right asset on each platform and verifies its checksum.
- The GitHub workflow already includes a gitleaks secret scan; resolve any
  findings before cutting a tag.
