#!/usr/bin/env python3
"""Run snapshot selectors embedded in the Konflux pipeline (stdlib only)."""
import json
from pathlib import Path
import re
import subprocess
import textwrap
import unittest


PIPELINE = Path(__file__).resolve().parents[1] / ".tekton/multiarch-tuning-operator-integration-tests.yaml"
SELECTORS = re.findall(r'python3 -c "\n(.*?)\n\s*"', PIPELINE.read_text(), re.DOTALL)
OPERATOR = {"name": "multiarch-tuning-operator", "source": {"git": {"url": "https://example.com/operator", "revision": "pr-head"}}}
BUNDLE = {"name": "multiarch-tuning-operator-bundle", "source": {"git": {"url": "https://example.com/bundle", "revision": "old-main"}}}


class SnapshotSelectionTest(unittest.TestCase):
    def select(self, components, fallback=False):
        snapshot = {"components": components}
        if fallback:
            script = textwrap.dedent(SELECTORS[2])
            data = json.dumps({"spec": snapshot})
        else:
            script = textwrap.dedent(SELECTORS[0]).replace("${SNAPSHOT}", json.dumps(snapshot))
            data = ""
        return subprocess.run(["python3", "-c", script], input=data, text=True,
                              capture_output=True, check=True).stdout.strip()

    def test_operator_selected_regardless_of_order(self):
        for fallback in (False, True):
            for components in ([BUNDLE, OPERATOR], [OPERATOR, BUNDLE], [OPERATOR]):
                with self.subTest(fallback=fallback, components=components):
                    self.assertEqual(self.select(components, fallback), "https://example.com/operator pr-head")

    def test_missing_operator_never_selects_bundle(self):
        for fallback in (False, True):
            for components in ([BUNDLE], []):
                with self.subTest(fallback=fallback, components=components):
                    self.assertEqual(self.select(components, fallback), "")

    def test_legacy_operator_source_fields(self):
        operator = {"name": "multiarch-tuning-operator", "repository": "https://example.com/legacy", "revision": "legacy-head"}
        self.assertEqual(self.select([BUNDLE, operator]), "https://example.com/legacy legacy-head")


if __name__ == "__main__":
    unittest.main()
