# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PIPELINES = ROOT / 'azure-pipelines'


def read(path: Path) -> str:
    return path.read_text(encoding='utf-8').replace('\r\n', '\n')


class DevDivPipelineTests(unittest.TestCase):
    def setUp(self):
        self.caller = read(PIPELINES / 'devdiv-pre-release.yml')

    def test_caller_extends_shared_pylance_eng_rust_template(self):
        self.assertIn('- repository: templates\n      type: github\n      name: microsoft/pylance-eng', self.caller)
        self.assertIn('endpoint: Github-Pylance', self.caller)
        self.assertIn('extends:\n  template: /azure-pipelines/rust-binary/pre-release.yml@templates', self.caller)
        self.assertFalse((PIPELINES / 'templates' / 'rust-package.yml').exists())

    def test_caller_only_supplies_parameters(self):
        self.assertIn('binaryName: pet', self.caller)
        self.assertIn('teamName: VSCode-python-environments', self.caller)
        self.assertIn('signing: true', self.caller)
        self.assertIn('buildPlatforms: ${{ parameters.buildPlatforms }}', self.caller)
        self.assertNotIn('- job:', self.caller)
        self.assertNotIn('- stage:', self.caller)

    def test_template_defaults_find_pet_signing_and_tsa_files(self):
        self.assertTrue((PIPELINES / 'signing' / 'sign.proj').exists())
        self.assertTrue((PIPELINES / 'tsaoptions.json').exists())

    def test_windows_notice_includes_unharvested_build_dependency(self):
        self.assertIn('windowsAdditionalNotices: $(Build.SourcesDirectory)/azure-pipelines/windows-additional-notices.txt', self.caller)

        lockfile = read(ROOT / 'Cargo.lock')
        package = re.search(r'\[\[package\]\]\nname = "winresource"\nversion = "([^"]+)"', lockfile)
        self.assertIsNotNone(package)
        additional = read(PIPELINES / 'windows-additional-notices.txt')
        self.assertIn(f'winresource {package.group(1)} - MIT', additional)
        self.assertIn('Copyright 2016 Max Resch', additional)
        self.assertIn('Permission is hereby granted', additional)

    def test_apiscan_runs_only_when_x64_windows_is_built(self):
        self.assertIn(
            '''apiScan: ${{ contains(convertToJson(parameters.buildPlatforms), '"x86_64-pc-windows-msvc"') }}''',
            self.caller,
        )

    def test_apiscan_connection_string_contains_only_identifiers(self):
        self.assertRegex(
            self.caller,
            r'apiScanConnectionString: RunAs=App;AppId=[^;]+;TenantId=[^;]+;ServiceConnectionId=[^;]+;',
        )


class NativeLibcProvenanceTests(unittest.TestCase):
    CALLERS = ('devdiv-pre-release.yml', 'devdiv-stable.yml')

    def setUp(self):
        self.template = read(PIPELINES / 'templates' / 'native-libc-provenance.yml')

    def linux_targets(self, caller):
        return re.findall(r'- name: linux\n\s+target: (\S+)', caller)

    def test_callers_record_libc_with_the_build_toolchain(self):
        for name in self.CALLERS:
            with self.subTest(caller=name):
                caller = read(PIPELINES / name)
                pinned = re.search(r'(?m)^    rustVersion: (\S+)$', caller)
                self.assertIsNotNone(pinned)
                pre_build = caller[caller.index('    preBuildSteps:'):]
                self.assertIn(
                    '- template: /azure-pipelines/templates/native-libc-provenance.yml@self\n'
                    f'        parameters:\n          rustVersion: {pinned.group(1)}\n',
                    pre_build,
                )

    def test_callers_verify_artifact_sboms_with_the_build_toolchain(self):
        for name in self.CALLERS:
            with self.subTest(caller=name):
                caller = read(PIPELINES / name)
                pinned = re.search(r'(?m)^    rustVersion: (\S+)$', caller)
                self.assertIsNotNone(pinned)
                verification = caller[caller.index('    artifactVerificationSteps:\n'):]
                self.assertEqual(
                    verification,
                    '    artifactVerificationSteps:\n'
                    '      - template: /azure-pipelines/templates/artifact-sbom-verification.yml@self\n'
                    f'        parameters:\n          rustVersion: {pinned.group(1)}\n',
                )

    def test_every_default_linux_target_has_a_libc_inventory(self):
        writer = read(PIPELINES / 'scripts' / 'write-native-libc-manifest.sh')
        verifier = read(PIPELINES / 'scripts' / 'verify_artifact_sbom.py')
        for name in self.CALLERS:
            targets = self.linux_targets(read(PIPELINES / name))
            self.assertEqual(len(targets), 3)
            for target in targets:
                with self.subTest(caller=name, target=target):
                    self.assertIn(target, self.template)
                    self.assertIn(f'    {target})', writer)
                    self.assertIn(f"'{target}':", verifier)

    def test_steps_run_only_on_linux_and_write_detected_and_published_paths(self):
        steps = self.template[self.template.index('steps:'):]
        conditions = re.findall(r'condition: (.+)', steps)
        self.assertEqual(len(conditions), 4)
        for condition in conditions:
            self.assertTrue(
                "eq(variables['Agent.OS'], 'Linux')" in condition or "variables['NativeLibcKind']" in condition,
                condition,
            )
        self.assertIn('RELEASE_DIR: $(ReleaseDir)', steps)
        self.assertIn('additionalTargets: $(NativeLibcTarget)', steps)
        record = steps[steps.index('write-native-libc-manifest.sh'):]
        self.assertIn('"$(Build.SourcesDirectory)/cgmanifest.json"', record)
        self.assertIn('"$(ArtifactDir)/native-libc-evidence.json"', record)


if __name__ == '__main__':
    unittest.main()