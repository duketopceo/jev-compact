# Releasing Keep Receipts

1. Bump `version` in `pyproject.toml`, commit on main.
2. Tag `v<version>` and push the tag. That triggers
   `.github/workflows/release.yml`.
   - Builds the Blood core (pinned `BLOOD_VERSION`) on Linux x86_64,
     Linux arm64, and macOS arm64, and smoke-tests it against parity
     fixtures.
   - Packages all five archives:
     `keep-receipts-<version>-<os>-<arch>.tar.gz|.zip`. macOS x86_64 and
     Windows x86_64 ship the Python fallback shell without a Blood core.
   - Runs the packaged wrapper smoke test.
   - Writes `SHA256SUMS` and creates a **draft** release.
3. Check the draft assets, then publish by hand.
4. Dry run without tagging: Actions -> release -> Run workflow with a
   throwaway version. It builds and packages but creates no release.

Install once a release is published, pinning the version explicitly:

```sh
mise use -g github:duketopceo/keep-receipts@0.1.0
```

Replace `0.1.0` with the released version; mise versions omit the leading `v`.
Pin the version because mise's default 24-hour minimum release age can hide a
freshly published release from `@latest`.

Known gaps: Windows arm64 is omitted until a runner and Blood toolchain
exist. The Blood installer script is fetched from the pinned commit used
by CI and release. The active workflows live in `.github/workflows/`.
