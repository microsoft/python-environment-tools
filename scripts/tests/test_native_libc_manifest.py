# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'azure-pipelines' / 'scripts' / 'write-native-libc-manifest.sh'
def shell_path(path):
    value = str(path)
    if os.name == 'nt':
        value = value.removeprefix('\\\\?\\')
        return f'/{value[0].lower()}{value[2:].replace(chr(92), "/")}'
    return value


def find_bash():
    if sys.platform.startswith('linux'):
        return shutil.which('bash')
    if os.name != 'nt':
        return None
    # PATH lookup can find the WSL launchers (System32, WindowsApps), which do not understand
    # Git Bash /c/... paths, so only accept a bash that can see this repository through them.
    excluded = [
        Path(os.environ.get('SystemRoot', r'C:\Windows')).resolve(),
        Path(os.environ.get('LOCALAPPDATA', r'C:\nonexistent'), 'Microsoft', 'WindowsApps').resolve(),
    ]
    candidates = [Path(entry) / 'bash.exe' for entry in os.environ.get('PATH', '').split(os.pathsep) if entry]
    git = shutil.which('git')
    if git:
        git_root = Path(git).resolve().parents[1]
        candidates += [git_root / 'bin' / 'bash.exe', git_root / 'usr' / 'bin' / 'bash.exe']
    for candidate in candidates:
        if not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if any(resolved.is_relative_to(root) for root in excluded):
            continue
        probe = subprocess.run(
            [str(resolved), '-c', 'test -f "$1"', 'probe', shell_path(SCRIPT)],
            capture_output=True,
            check=False,
        )
        if probe.returncode == 0:
            return str(resolved)
    return None


BASH = find_bash()


@unittest.skipUnless(BASH, 'requires Linux bash or Git Bash')
class NativeLibcManifestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin_dir = self.root / 'bin'
        self.bin_dir.mkdir()
        rust_libdir = self.root / 'rust-lib'
        (rust_libdir / 'self-contained').mkdir(parents=True)
        self.musl_archive = rust_libdir / 'self-contained' / 'libc.a'
        self.musl_archive.write_bytes(b'musl archive')
        self.glibc_archive = self.root / 'glibc.a'
        self.glibc_archive.write_bytes(b'glibc archive')
        self.manifest = self.root / 'cgmanifest.json'
        self.evidence = self.root / 'artifact' / 'native-libc-evidence.json'
        self.env = os.environ.copy()
        self.env.update({
            'PATH': f'{self.bin_dir}{os.pathsep}{self.env["PATH"]}',
            'MOCK_RUST_LIBDIR': shell_path(rust_libdir),
            'MOCK_MUSL_VERSION': '1.2.5',
            'MOCK_GLIBC_ARCHIVE': shell_path(self.glibc_archive),
            'MOCK_OWNER': 'libc6-dev-arm64-cross',
            'MOCK_PACKAGE_VERSION': '2.35-0ubuntu1cross3',
        })
        commands = {
            'rustc': '''
case "$1" in
    --print) printf '%s\\n' "$MOCK_RUST_LIBDIR" ;;
    --version) echo 'rustc 1.99.1 (a1ad8fb6ab 2026-11-09)' ;;
    *) exit 2 ;;
esac
''',
            'ar': '''
[[ "$1" == p && "$3" == version.lo ]] || exit 2
printf 'version object'
''',
            'objcopy': '''
output=${!#}
printf '%s\\0' "$MOCK_MUSL_VERSION" > "$output"
''',
            'aarch64-linux-gnu-gcc': "printf '%s\\n' \"$MOCK_GLIBC_ARCHIVE\"\n",
            'arm-linux-gnueabihf-gcc': "printf '%s\\n' \"$MOCK_GLIBC_ARCHIVE\"\n",
            'dpkg-query': '''
case "$1" in
    -S) printf '%s: %s\\n' "$MOCK_OWNER" "$2" ;;
    -W) printf '%s' "$MOCK_PACKAGE_VERSION" ;;
    *) exit 2 ;;
esac
''',
        }
        for name, body in commands.items():
            path = self.bin_dir / name
            path.write_text('#!/usr/bin/env bash\nset -euo pipefail\n' + body, encoding='utf-8')
            path.chmod(0o755)

    def run_script(self, target):
        return subprocess.run(
            [BASH, shell_path(SCRIPT), target, shell_path(self.manifest), shell_path(self.evidence)],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_component(self, component, version, archive):
        manifest = json.loads(self.manifest.read_text(encoding='utf-8'))
        self.assertEqual(len(manifest['registrations']), 1)
        registered = manifest['registrations'][0]['component']
        self.assertEqual(registered['type'], 'other')
        self.assertEqual(registered['other']['name'], component)
        self.assertEqual(registered['other']['version'], version)
        evidence = json.loads(self.evidence.read_text(encoding='utf-8'))
        self.assertEqual(evidence['component'], component)
        self.assertEqual(evidence['componentVersion'], version)
        self.assertEqual(evidence['archiveSha256'], hashlib.sha256(archive.read_bytes()).hexdigest())
        self.manifest.unlink()
        self.evidence.unlink()
        return evidence

    def test_records_musl_from_the_rust_target_archive(self):
        for version in ('1.2.5', '1.2.6'):
            with self.subTest(version=version):
                self.env['MOCK_MUSL_VERSION'] = version
                result = self.run_script('x86_64-unknown-linux-musl')
                self.assertEqual(result.returncode, 0, result.stderr)
                evidence = self.assert_component('musl', version, self.musl_archive)
                self.assertEqual(evidence['target'], 'x86_64-unknown-linux-musl')
                self.assertEqual(evidence['rustc'], 'rustc 1.99.1 (a1ad8fb6ab 2026-11-09)')
                self.assertIsNone(evidence['sourcePackage'])

    def test_records_glibc_from_each_cross_toolchain_package(self):
        targets = [
            ('aarch64-unknown-linux-gnu', 'libc6-dev-arm64-cross', '2.35-0ubuntu1', 'cross3'),
            ('armv7-unknown-linux-gnueabihf', 'libc6-dev-armhf-cross', '2.39-0ubuntu8.2', 'cross1'),
        ]
        for target, package, version, cross in targets:
            with self.subTest(target=target):
                self.env.update({'MOCK_OWNER': package, 'MOCK_PACKAGE_VERSION': f'{version}{cross}'})
                result = self.run_script(target)
                self.assertEqual(result.returncode, 0, result.stderr)
                evidence = self.assert_component('glibc', version, self.glibc_archive)
                self.assertEqual(evidence['sourcePackage'], package)
                self.assertEqual(evidence['sourcePackageVersion'], f'{version}{cross}')

    def test_rejects_unverified_native_inputs(self):
        cases = [
            ('x86_64-unknown-linux-musl', {'MOCK_MUSL_VERSION': 'not-a-version'}, 'invalid musl version'),
            (
                'x86_64-unknown-linux-musl',
                {'MOCK_RUST_LIBDIR': shell_path(self.root / 'missing')},
                'missing Rust target libc archive',
            ),
            (
                'aarch64-unknown-linux-gnu',
                {'MOCK_PACKAGE_VERSION': '2.35-0ubuntu1'},
                'unrecognized glibc cross package version',
            ),
            ('aarch64-unknown-linux-gnu', {'MOCK_OWNER': 'another-package'}, 'unexpected libc archive owner'),
            ('armv7-unknown-linux-gnueabihf', {'MOCK_GLIBC_ARCHIVE': 'libc.a'}, 'missing cross-compiler libc archive'),
            ('x86_64-unknown-linux-gnu', {}, 'unsupported Linux target'),
        ]
        original_env = self.env.copy()
        for target, updates, diagnostic in cases:
            with self.subTest(target=target, updates=updates):
                self.env = original_env | updates
                result = self.run_script(target)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f'Native libc inventory: {diagnostic}', result.stderr)
                self.assertFalse(self.manifest.exists())
                self.assertFalse(self.evidence.exists())

    def test_does_not_replace_an_existing_manifest(self):
        self.manifest.write_text('existing', encoding='utf-8')
        result = self.run_script('x86_64-unknown-linux-musl')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Native libc inventory: manifest already exists', result.stderr)
        self.assertEqual(self.manifest.read_text(encoding='utf-8'), 'existing')
        self.assertFalse(self.evidence.exists())


if __name__ == '__main__':
    unittest.main()
