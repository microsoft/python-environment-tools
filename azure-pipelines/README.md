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
