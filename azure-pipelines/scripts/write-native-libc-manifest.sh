#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Records the libc that a Linux target statically links, before the build job's component
# detection and SBOM generation run. Writes a cgmanifest.json registration and hashed evidence.
# verify_artifact_sbom.py checks the emitted binary and SBOM against this evidence.
set -euo pipefail

fail() {
    echo "Native libc inventory: $*" >&2
    exit 1
}

[[ $# -eq 3 ]] || fail "expected target, cgmanifest, and evidence paths"
target=$1
manifest=$2
evidence=$3

[[ ! -e "$manifest" && ! -L "$manifest" ]] || fail "manifest already exists: $manifest"
[[ ! -e "$evidence" && ! -L "$evidence" ]] || fail "evidence already exists: $evidence"

case "$target" in
    x86_64-unknown-linux-musl)
        component=musl
        ;;
    aarch64-unknown-linux-gnu)
        component=glibc
        linker=aarch64-linux-gnu-gcc
        source_package=libc6-dev-arm64-cross
        ;;
    armv7-unknown-linux-gnueabihf)
        component=glibc
        linker=arm-linux-gnueabihf-gcc
        source_package=libc6-dev-armhf-cross
        ;;
    *) fail "unsupported Linux target: $target" ;;
esac

if [[ "$component" == musl ]]; then
    archive="$(rustc --print target-libdir --target "$target")/self-contained/libc.a"
    [[ -s "$archive" ]] || fail "missing Rust target libc archive: $archive"
    object=$(mktemp)
    version_file=$(mktemp)
    trap 'rm -f -- "$object" "$version_file"' EXIT
    ar p "$archive" version.lo > "$object"
    [[ -s "$object" ]] || fail "musl version object is missing"
    # musl defines __libc_version from VERSION in src/internal/version.c.
    objcopy -O binary --only-section=.rodata.__libc_version "$object" "$version_file"
    version=$(tr -d '\000' < "$version_file")
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "invalid musl version: $version"
    printf '%s\0' "$version" | cmp -s - "$version_file" || fail "invalid musl version data"
    download_url="https://musl.libc.org/releases/musl-$version.tar.gz"
    source_package_json=null
    source_package_version_json=null
    rustc_version=$(rustc --version)
    [[ "$rustc_version" =~ ^[[:print:]]+$ && "$rustc_version" != *'"'* && "$rustc_version" != *'\'* ]] ||
        fail "invalid rustc version"
    rustc_json="\"$rustc_version\""
else
    archive=$("$linker" -print-file-name=libc.a)
    [[ "$archive" == /* && -s "$archive" ]] || fail "missing cross-compiler libc archive: $archive"
    archive=$(readlink -f -- "$archive")
    owner=$(dpkg-query -S "$archive")
    [[ "$owner" == "$source_package: $archive" ]] || fail "unexpected libc archive owner: $owner"
    source_package_version=$(dpkg-query -W -f='${Version}' "$source_package")
    # Ubuntu cross packages append crossN to the glibc source version, e.g. 2.35-0ubuntu1cross3.
    [[ "$source_package_version" =~ ^([0-9]+\.[0-9]+(\.[0-9]+)?-[0-9A-Za-z.+~]+)cross[0-9]+([.][0-9]+)*$ ]] ||
        fail "unrecognized glibc cross package version: $source_package_version"
    version=${BASH_REMATCH[1]}
    download_url="https://launchpad.net/ubuntu/+source/glibc/$version"
    source_package_json="\"$source_package\""
    source_package_version_json="\"$source_package_version\""
    rustc_json=null
fi

archive_hash=$(sha256sum -- "$archive")
archive_hash=${archive_hash%% *}
[[ "$archive_hash" =~ ^[0-9a-f]{64}$ ]] || fail "invalid archive checksum"

mkdir -p -- "$(dirname -- "$evidence")"
cat > "$manifest" <<EOF
{
  "version": 1,
  "registrations": [
    {
      "component": {
        "type": "other",
        "other": {
          "name": "$component",
          "version": "$version",
          "downloadUrl": "$download_url"
        }
      }
    }
  ]
}
EOF
cat > "$evidence" <<EOF
{
  "version": 1,
  "target": "$target",
  "component": "$component",
  "componentVersion": "$version",
  "archiveSha256": "$archive_hash",
  "sourcePackage": $source_package_json,
  "sourcePackageVersion": $source_package_version_json,
  "rustc": $rustc_json
}
EOF
echo "Recorded $component $version for $target"
