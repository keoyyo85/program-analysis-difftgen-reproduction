import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from modules.c import evaluate


class CommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / 'run'

    def invoke(self, *args):
        argv = ['evaluate', '--output', str(self.out), '--seeds', '1',
                '--cases', 'regression', '--modes', 'full', *args]
        with patch.object(sys, 'argv', argv), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            return evaluate.main()

    def test_duplicate_seed_rejected_before_output_creation(self):
        with self.assertRaises(SystemExit) as error:
            self.invoke('--seeds', '1,1')
        self.assertEqual(error.exception.code, 2)
        self.assertFalse(self.out.exists())

    def test_existing_results_preserved(self):
        self.out.mkdir()
        marker = self.out / 'rows.json'
        marker.write_text('previous')
        with self.assertRaises(SystemExit) as error:
            self.invoke()
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(marker.read_text(), 'previous')

    def test_failed_run_retains_evidence(self):
        with patch.object(evaluate, 'run_case', side_effect=RuntimeError('test failure')):
            self.assertEqual(self.invoke(), 1)
        rows = json.loads((self.out / 'rows.json').read_text())
        self.assertEqual(rows[0]['run_status'], 'failure')
        self.assertFalse(rows[0]['detected'])
        self.assertTrue((self.out / 'summary.json').exists())

    def test_hash_check_runs_under_optimization(self):
        proc = subprocess.run([sys.executable, '-B', '-O', '-c',
            "from scripts.prepare_evaluate import verify_bytes; verify_bytes('sample', b'bad', '0'*64)"],
            cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=20)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b'SHA-256 mismatch', proc.stderr)
