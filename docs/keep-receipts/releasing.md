# Releasing Keep Receipts

1. Bump `version` in `pyproject.toml`, commit on main.
2. Tag `v<version>` and push the tag. That triggers
   `.github/workflows/release.yml`: builds the Blood core
   (pinned `BLOOD_VERSION`) on linux x86_64/arm64, macos arm64/x86_64,
   windows x86_64; smoke-tests it against the parity fixtures;
   packages `keep-receipts-<version>-<os>-<arch>.tar.gz|.zip`
   (wrapper + core + Python shell at archive root, mise github:
   backend ready); writes `SHA256SUMS`; creates a **draft** release.
3. Check the draft assets, then publish by hand.
4. Dry run without tagging: Actions -> release -> Run workflow with a
   throwaway version. Builds and packages, creates no release.

Install once a release is published:
`mise use -g github:duketopceo/jev-compact` (repo rename to
keep-receipts is a separate settings step; mise follows redirects).

Known gaps: windows/arm64 leg omitted until Blood support is verified;
macos-13 (Intel) runner is being retired upstream, drop that leg when it
disappears. The Blood installer script is fetched from the pinned
`BLOOD_VERSION` installer commit (same commit used in CI and release).

The active workflows live in `.github/workflows/`; `packaging/workflows/`
holds the same files as staged copies for reference.
