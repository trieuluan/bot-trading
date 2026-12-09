import json
import tempfile
import unittest
from pathlib import Path

from scripts import edge3_regime_study as study


class ManifestTests(unittest.TestCase):
    def test_exclusive_and_tamper_evident(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'manifest.json'
            manifest = {'trials': [{'id': str(i)} for i in range(1, 7)]}
            self.assertEqual(study.seal_manifest(path, manifest), study.digest(manifest))
            self.assertEqual(study.verify_manifest(path), manifest)
            with self.assertRaises(FileExistsError):
                study.seal_manifest(path, manifest)
            path.chmod(0o600)
            payload = json.loads(path.read_text())
            payload['manifest']['trials'].pop()
            path.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                study.verify_manifest(path)

    def test_run_fails_closed_without_data_access(self):
        with self.assertRaisesRegex(SystemExit, 'BLOCKED'):
            study.main(['run'])


if __name__ == '__main__':
    unittest.main()
