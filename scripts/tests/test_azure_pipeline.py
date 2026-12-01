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


if __name__ == '__main__':
    unittest.main()