# Azure Pipelines

## Pre-release

[`devdiv-pre-release.yml`](devdiv-pre-release.yml) configures the [DevDiv pre-release pipeline](https://dev.azure.com/devdiv/DevDiv/_build?definitionId=28980) for pushes to `main` and a weekly schedule. It publishes `bin-<target>` artifacts for extension pre-release builds. The shared `microsoft/pylance-eng` Rust template handles the build and signing. Windows `pet.exe` is signed with Microsoft400; macOS binaries are signed with MacDeveloperHarden and notarized with 8020. Linux binaries are not signed.

The pipeline runs APIScan on the x64 Windows artifact and uploads results to TSA using `tsaoptions.json`. The `VSEng-APIScanSC` service connection must be authorized for the pipeline.

## Stable release

[`devdiv-stable.yml`](devdiv-stable.yml) configures the [DevDiv stable pipeline](https://dev.azure.com/devdiv/DevDiv/_build?definitionId=29005). It produces signed Windows and macOS binaries and `bin-<target>` artifacts without a version suffix. The shared Rust template requires a tag matching `release/<year>.<build>` (a four-digit year and a numeric build).

1. Create and push the release tag for the intended commit on `main`.
2. Check DevDiv for a run on that exact tag. The YAML matches `release/*` tags, but do not rely on automatic queueing. If no release run was queued, select **Run pipeline**, choose the tag (not `main`) under **Branch/tag**, and leave the default target matrix selected. If a release run already exists, use that run or investigate any failures before retrying.
3. Verify that the run succeeded for the tagged commit, has the `pet-stable-release` build tag, and contains all seven `bin-<target>` artifacts. The Python stable pipeline consumes the latest successful DevDiv run with that build tag.

## Playground

[`playground.yml`](playground.yml) is a manual, unsigned test pipeline that does not publish to the pipeline feeds.

## SBOM verification

Native libc provenance: both DevDiv callers add `templates/native-libc-provenance.yml` to `preBuildSteps`. On Linux build jobs it installs the same toolchain as the shared template, then `scripts/write-native-libc-manifest.sh` writes a root `cgmanifest.json` and `native-libc-evidence.json` in the target artifact before Component Detection runs. musl is read from the Rust target's self-contained `libc.a`; glibc comes from the Ubuntu `libc6-dev-*-cross` package that provides the linker's `libc.a`, with the `crossN` suffix removed. This is partial component evidence, not an EBOM or build-environment SBOM.

After a target artifact is downloaded, verify its SBOM offline with `python3 azure-pipelines/scripts/verify_artifact_sbom.py <artifact-dir> <target> --binary pet --cargo-lock Cargo.lock --cargo-tree <file>`, where `<file>` is the output of `cargo tree --locked -p pet --target <target> -e normal,build --prefix none --format '{p}'`, and add `--native-libc` for Linux targets. It rejects SPDX file paths outside the artifact, missing or mismatched hashes, unlisted artifact files, SBOM Cargo crates absent from Cargo.lock, registry crates the target builds that the SBOM omits, registry crates the SBOM lists that the target does not build, and Linux binaries whose static libc does not match the evidence and SBOM package. The crate list must come from `cargo tree`: Cargo.lock also lists other platforms' crates and dev-dependencies, which Component Detection omits when it reads Cargo's per-build `*.cargo-sbom.json` files. `devdiv-pre-release.yml` runs this check through the shared template's `artifactVerificationSteps`, which adds one `VerifyArtifact_<target>` job per target that downloads `bin-<target>` to `$(ArtifactDir)` and checks out this repository; the steps install the pinned DevDiv Rust toolchain and Cargo feed to run `cargo tree`. That parameter, scoping the signed macOS SBOMs to each target's files, and feeding the macOS signing job's SBOM scan the target's `*.cargo-sbom.json` files come from microsoft/pylance-eng#14; until it merges, the pipeline only expands with the `templates` resource pointed at that branch. The steps select `pet` or `pet.exe` and add `--native-libc` from the target triple. Wire the same steps into `devdiv-stable.yml` after that change merges.

Because `bin-<target>` is published before any such check, consumers must require a successful verified run, not just the presence of an artifact.
