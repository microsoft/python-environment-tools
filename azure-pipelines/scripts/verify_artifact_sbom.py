#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
"""Verify a downloaded `bin-<target>` artifact against its SPDX 2.2 SBOM.

Checks that every SBOM file path stays inside the artifact and matches its SHA-256, that every
artifact file is listed, that every Cargo crate in the SBOM is a registry crate in Cargo.lock,
that the SBOM's registry crates are exactly those the target build uses (from
`cargo tree --target <target> -e normal,build --prefix none --format '{p}'`), and, for Linux
targets, that the statically linked libc recorded by write-native-libc-manifest.sh is in the
binary and is a root dependency in the SBOM.

Cargo.lock alone cannot drive the completeness check: it lists every platform's crates and
dev-dependencies without their cfg or kind, which Component Detection correctly omits.
"""

import argparse
import hashlib
import json
import re
import struct
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import unquote


MANIFEST = PurePosixPath('_manifest/spdx_2.2/manifest.spdx.json')
EVIDENCE = 'native-libc-evidence.json'

# target -> (libc, ELF e_machine)
NATIVE_LIBC = {
    'x86_64-unknown-linux-musl': ('musl', 62),
    'aarch64-unknown-linux-gnu': ('glibc', 183),
    'armv7-unknown-linux-gnueabihf': ('glibc', 40),
}

PT_DYNAMIC = 2
PT_INTERP = 3
DT_NEEDED = 1


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def is_within(path, root):
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def spdx_files(root, manifest):
    files = {}
    for entry in manifest['files']:
        name = entry['fileName'].replace('\\', '/')
        if name.startswith('./'):
            name = name[2:]
        path = PurePosixPath(name)
        if not name or path.is_absolute() or '..' in path.parts or re.match(r'^[A-Za-z]:', name):
            raise ValueError(f'SPDX file escapes the artifact: {entry["fileName"]}')
        resolved = (root / Path(*path.parts)).resolve()
        if not is_within(resolved, root) or not resolved.is_file():
            raise ValueError(f'SPDX file is outside the artifact or missing: {entry["fileName"]}')
        checksums = [item['checksumValue'].lower() for item in entry['checksums'] if item['algorithm'] == 'SHA256']
        if len(checksums) != 1 or checksums[0] != sha256(resolved):
            raise ValueError(f'SPDX checksum mismatch: {name}')
        relative = path.as_posix()
        if relative in files:
            raise ValueError(f'duplicate SPDX file: {name}')
        files[relative] = checksums[0]

    artifact_files = {
        path.relative_to(root).as_posix()
        for path in root.rglob('*')
        if path.is_file() and path.relative_to(root).parts[0] != '_manifest'
    }
    unlisted = sorted(artifact_files - files.keys())
    if unlisted:
        raise ValueError(f'artifact files missing from SPDX: {", ".join(unlisted)}')
    return files


def read_cargo_lock(path):
    """Parse the [[package]] tables of a Cargo.lock without third-party TOML support."""
    packages = []
    current = None
    in_dependencies = False
    for raw in path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if line == '[[package]]':
            current = {'dependencies': []}
            packages.append(current)
            in_dependencies = False
        elif line.startswith('['):
            current = None
            in_dependencies = False
        elif current is None or not line or line.startswith('#'):
            continue
        elif in_dependencies:
            if line == ']':
                in_dependencies = False
            else:
                current['dependencies'].append(json.loads(line.rstrip(',')))
        elif line == 'dependencies = [':
            in_dependencies = True
        else:
            match = re.match(r'^(name|version|source) = (".*")$', line)
            if match:
                current[match.group(1)] = json.loads(match.group(2))
    return packages


def lock_crates(cargo_lock):
    """Return (registry crates, workspace packages) of a Cargo.lock as (name, version) sets."""
    registry, workspace = set(), set()
    for package in read_cargo_lock(cargo_lock):
        key = (package['name'], package['version'])
        if 'source' not in package:
            workspace.add(key)
        elif package['source'].startswith('registry+'):
            registry.add(key)
    if not registry:
        raise ValueError('Cargo.lock has no registry crates')
    return registry, workspace


def cargo_tree_crates(cargo_tree, registry, workspace):
    """Registry crates named in `cargo tree --prefix none --format '{p}'` output."""
    crates = set()
    for line in cargo_tree.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        match = re.match(r'^(\S+) v(\S+)', line)
        if not match:
            raise ValueError(f'unexpected cargo tree line: {line}')
        key = match.groups()
        if key in registry:
            crates.add(key)
        elif key not in workspace:
            raise ValueError(f'cargo tree crate is not in Cargo.lock: {key[0]}@{key[1]}')
    if not crates:
        raise ValueError('cargo tree lists no registry crates')
    return crates


def spdx_cargo_crates(manifest):
    crates = set()
    for package in manifest['packages']:
        for reference in package.get('externalRefs', []):
            locator = reference.get('referenceLocator', '')
            if reference.get('referenceType') != 'purl' or not locator.startswith('pkg:cargo/'):
                continue
            identity = locator[len('pkg:cargo/'):].split('?', 1)[0].split('#', 1)[0]
            name, has_version, version = identity.rpartition('@')
            if has_version and name and version:
                crates.add((unquote(name), unquote(version)))
    return crates


def elf_details(data):
    """Return (e_machine, has_interpreter, needed_count) for a little-endian ELF file."""
    if data[:4] != b'\x7fELF' or data[5] != 1:
        raise ValueError('binary is not a little-endian ELF file')
    if data[4] == 1:
        machine, phoff, phentsize, phnum = struct.unpack_from('<18xH8xI10xHH', data)
        header, dynamic = '<IIIIIIII', '<iI'
    elif data[4] == 2:
        machine, phoff, phentsize, phnum = struct.unpack_from('<18xH12xQ14xHH', data)
        header, dynamic = '<IIQQQQQQ', '<qQ'
    else:
        raise ValueError('unknown ELF class')
    has_interpreter = False
    needed = 0
    for index in range(phnum):
        fields = struct.unpack_from(header, data, phoff + index * phentsize)
        p_type = fields[0]
        offset, filesz = (fields[1], fields[4]) if data[4] == 1 else (fields[2], fields[5])
        if p_type == PT_INTERP:
            has_interpreter = True
        elif p_type == PT_DYNAMIC:
            entry_size = struct.calcsize(dynamic)
            for entry in range(offset, offset + filesz - entry_size + 1, entry_size):
                tag, _ = struct.unpack_from(dynamic, data, entry)
                if tag == 0:
                    break
                needed += tag == DT_NEEDED
    return machine, has_interpreter, needed


def verify_native_libc(root, target, binary, files, manifest):
    if target not in NATIVE_LIBC:
        raise ValueError(f'no native libc expectation for target: {target}')
    component, machine = NATIVE_LIBC[target]
    if EVIDENCE not in files:
        raise ValueError('native libc evidence missing from SPDX')
    evidence = json.loads((root / EVIDENCE).read_text(encoding='utf-8'))
    if evidence.get('target') != target or evidence.get('component') != component:
        raise ValueError('native libc evidence does not describe this target')
    version = evidence.get('componentVersion')
    if not isinstance(version, str) or not version:
        raise ValueError('native libc evidence has no version')

    data = (root / binary).read_bytes()
    actual_machine, has_interpreter, needed = elf_details(data)
    if actual_machine != machine:
        raise ValueError(f'unexpected ELF machine {actual_machine} for {target}')
    if has_interpreter or needed:
        raise ValueError('binary is not statically linked')
    if component == 'glibc':
        upstream = version.split('-', 1)[0]
        marker = f'GNU C Library (Ubuntu GLIBC {version}) stable release version {upstream}.'.encode()
        if marker not in data:
            raise ValueError(f'binary does not contain Ubuntu glibc {version}')
    # The musl build embeds its source directory, e.g. ".../rust.sdk.source/musl-1.2.5\0".
    elif not re.search(rb'/musl-' + re.escape(version.encode()) + rb'[/\x00]', data):
        raise ValueError(f'binary does not contain musl {version} sources')

    matches = [
        package for package in manifest['packages']
        if package.get('name') == component and package.get('versionInfo') == version
    ]
    if len(matches) != 1:
        raise ValueError(f'{component} {version} missing or ambiguous in SPDX')
    roots = set(manifest['documentDescribes'])
    if not any(
        relationship['spdxElementId'] in roots
        and relationship['relationshipType'] == 'DEPENDS_ON'
        and relationship['relatedSpdxElement'] == matches[0]['SPDXID']
        for relationship in manifest['relationships']
    ):
        raise ValueError(f'{component} is not a dependency of the SPDX root')


def verify_artifact(artifact, target, binary, cargo_lock=None, native_libc=False, cargo_tree=None):
    if cargo_tree is not None and cargo_lock is None:
        raise ValueError('cargo tree check requires Cargo.lock')
    root = Path(artifact).resolve(strict=True)
    manifest = json.loads((root / Path(*MANIFEST.parts)).read_text(encoding='utf-8'))
    if manifest['spdxVersion'] != 'SPDX-2.2':
        raise ValueError('unexpected SPDX version')
    files = spdx_files(root, manifest)
    if binary not in files:
        raise ValueError(f'binary missing from SPDX: {binary}')

    if cargo_lock is not None:
        registry, workspace = lock_crates(Path(cargo_lock))
        listed = spdx_cargo_crates(manifest)
        unknown = listed - registry - workspace
        if unknown:
            sample = ', '.join(f'{name}@{version}' for name, version in sorted(unknown)[:5])
            raise ValueError(f'SPDX lists {len(unknown)} Cargo crates not in Cargo.lock (for example {sample})')
    if cargo_tree is not None:
        built = cargo_tree_crates(Path(cargo_tree), registry, workspace)
        missing = built - listed
        if missing:
            sample = ', '.join(f'{name}@{version}' for name, version in sorted(missing)[:5])
            raise ValueError(f'SPDX is missing {len(missing)} Cargo registry crates (for example {sample})')
        extra = (listed & registry) - built
        if extra:
            sample = ', '.join(f'{name}@{version}' for name, version in sorted(extra)[:5])
            raise ValueError(
                f'SPDX lists {len(extra)} Cargo registry crates this target does not build (for example {sample})'
            )
        print(f'SPDX lists the {len(built)} Cargo registry crates the {target} build uses')

    if native_libc:
        verify_native_libc(root, target, binary, files, manifest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('artifact', help='downloaded bin-<target> artifact directory')
    parser.add_argument('target')
    parser.add_argument('--binary', required=True, help='binary file name inside the artifact')
    parser.add_argument('--cargo-lock', help='Cargo.lock of the source revision that built the artifact')
    parser.add_argument('--cargo-tree', help="`cargo tree --target <target> -e normal,build --prefix none --format '{p}'` output")
    parser.add_argument('--native-libc', action='store_true', help='require the recorded static libc')
    args = parser.parse_args()
    if args.cargo_tree and not args.cargo_lock:
        parser.error('--cargo-tree requires --cargo-lock')
    try:
        verify_artifact(args.artifact, args.target, args.binary, args.cargo_lock, args.native_libc, args.cargo_tree)
    except (OSError, ValueError, KeyError, TypeError, struct.error, json.JSONDecodeError) as exc:
        print(f'SBOM verification failed for {args.target}: {exc}', file=sys.stderr)
        return 1
    print(f'SBOM verified for {args.target}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
