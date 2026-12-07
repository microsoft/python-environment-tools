pre-release.yml: This should build from the `main` branch and publish to the Azure Pipeline feed. This will be consumed by extensions that are also doing pre-release builds. Signing is required on this build.

devdiv-pre-release.yml: DevDiv replacement for the MonacoTools `pre-release.yml` pipeline. It has the same triggers, build matrix, version suffix, and `bin-<target>` artifacts. Like `pre-release.yml`, it only supplies parameters; the logic lives in the shared `microsoft/pylance-eng` template `azure-pipelines/rust-binary/pre-release.yml` (referenced as the `templates` repository through the `Github-Pylance` service connection), which extends the MicroBuild 1ES template. That template defaults to this repository's `azure-pipelines/tsaoptions.json` and `azure-pipelines/signing` directory. Signing uses MicroBuild through `signing/sign.proj`: Windows `pet.exe` is signed with Microsoft400 in its build job, and all macOS `pet` binaries are signed with MacDeveloperHarden and notarized with 8020 in a single job. Linux binaries are not signed.

The DevDiv pipeline runs APIScan on the x64 Windows artifact and uploads results to TSA using `tsaoptions.json`. The `VSEng-APIScanSC` service connection must be authorized for the pipeline. Before disabling Monaco pipeline 591, merge this pipeline to `main`, set DevDiv definition 28980's default branch to `main`, verify a successful seven-target run, and migrate the Python Environments extension's pre-release consumer to the DevDiv artifacts.

stable.yml: This builds tags matching `release/<year>.<build>`, where `<year>` is four digits and `<build>` is numeric, and publishes to the Azure Pipeline feed. The pipeline is triggered when a matching tag is pushed to GitHub. This will be consumed by extensions when publishing stable builds. Signing is required on this build.

playground.yml: This pipeline is for engineering/testing purposes so we can do fixes and tests without affecting the pipeline feeds. This will not publish to the Azure Pipeline feed. Signing is not required on this build.

devdiv-stable.yml: DevDiv replacement for the MonacoTools `stable.yml` pipeline (593). Like `stable.yml`, it builds only from `release/<year>.<build>` tags and has the same build matrix and `bin-<target>` artifacts, with no version suffix. It extends the shared `microsoft/pylance-eng` template `azure-pipelines/rust-binary/stable.yml`, which always uses real signing and fails every build job when the source ref does not match the release tag pattern. Keep Monaco 593 enabled until a DevDiv stable run from a real release tag has been verified and the vscode-python stable pipeline consumes the DevDiv artifacts.

SBOM native libc provenance: both DevDiv callers add `templates/native-libc-provenance.yml` to `preBuildSteps`. On Linux build jobs it installs the same toolchain as the shared template, then `scripts/write-native-libc-manifest.sh` writes a root `cgmanifest.json` and `native-libc-evidence.json` in the target artifact before Component Detection runs. musl is read from the Rust target's self-contained `libc.a`; glibc comes from the Ubuntu `libc6-dev-*-cross` package that provides the linker's `libc.a`, with the `crossN` suffix removed. This is partial component evidence, not an EBOM or build-environment SBOM.

After a target artifact is downloaded, verify its SBOM offline with `python3 azure-pipelines/scripts/verify_artifact_sbom.py <artifact-dir> <target> --binary pet --cargo-lock Cargo.lock`, adding `--native-libc` for Linux targets. It rejects SPDX file paths outside the artifact, missing or mismatched hashes, unlisted artifact files, missing Cargo registry crates, and Linux binaries whose static libc does not match the evidence and SBOM package. The shared `rust-binary` template on pylance-eng `main` does not yet run this check or scope the macOS signing job's SBOM to the target's artifact directory. A pending pylance-eng change adds both: macOS scoping on by default, and an `artifactVerificationSteps` step list that runs for each published artifact with `$(ArtifactDir)`, `$(ArtifactTarget)` and `$(ArtifactPlatform)`. Do not add the parameter here until that change is merged, or template expansion fails. Once it is, pass the following to both DevDiv callers. The binary name and libc check come from the target triple, and the step assumes `python3` and this repository's checkout as the working directory:

```yaml
    artifactVerificationSteps:
      - bash: |
          set -euo pipefail
          args=()
          case "$ARTIFACT_TARGET" in
            *-windows-*) binary=pet.exe ;;
            *-linux-*) binary=pet; args+=(--native-libc) ;;
            *) binary=pet ;;
          esac
          python3 azure-pipelines/scripts/verify_artifact_sbom.py "$ARTIFACT_DIR" "$ARTIFACT_TARGET" \
            --binary "$binary" --cargo-lock Cargo.lock ${args[@]+"${args[@]}"}
        displayName: Verify artifact SBOM
        env:
          ARTIFACT_DIR: $(ArtifactDir)
          ARTIFACT_TARGET: $(ArtifactTarget)
```

Because `bin-<target>` is published before any such check, consumers must require a successful verified run, not just the presence of an artifact.
