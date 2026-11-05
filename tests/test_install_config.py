"""Exercise the installer's real configuration/argument path without provisioning."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class InstallConfigTests(unittest.TestCase):
    def config(self, flags, saved='', env=None):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / '.reef-cluster.conf').write_text(saved)
            src = (ROOT / 'install.sh').read_text().split('# --- 1. preflight')[0]
            src += '\nprintf "RESULT=%s|%s|%s|%s\\n" "$HEAD_HOST" "$WORKER_HOST" "$WORKER2_HOST" "${SAVED_WORKER2_HOST:-}"\n'
            (d / 'install.sh').write_text(src)
            e = {k:v for k,v in os.environ.items() if not k.startswith('REEF_')}
            e.update(env or {})
            r = subprocess.run(['bash', str(d/'install.sh'), '--yes', *flags], env=e, text=True, capture_output=True)
            return r, [x for x in r.stdout.splitlines() if x.startswith('RESULT=')]

    def test_check_does_not_write_log(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src = (ROOT / 'install.sh').read_text().split('# --- answers')[0] + '\nexit 0\n'
            (d / 'install.sh').write_text(src)
            r = subprocess.run(['bash', str(d/'install.sh'), '--check', '--yes'], capture_output=True)
            self.assertEqual(r.returncode, 0)
            self.assertFalse((d/'.install.log').exists())

    def test_single_ignores_saved_workers(self):
        r, out = self.config(['--single'], 'HEAD_HOST=head.example\nWORKER_HOST=worker.example\nWORKER2_HOST=third.example\n')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out, ['RESULT=head.example|||third.example'])

    def test_two_preserves_third_for_future_switch(self):
        r, out = self.config(['--two-node'], 'HEAD_HOST=head.example\nWORKER_HOST=worker.example\nWORKER2_HOST=third.example\n')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out, ['RESULT=head.example|worker.example||third.example'])

    def test_three_recovers_saved_third(self):
        r, out = self.config(['--three-node'], 'HEAD_HOST=head.example\nWORKER_HOST=worker.example\nWORKER2_HOST=\nSAVED_WORKER2_HOST=third.example\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(out, ['RESULT=head.example|worker.example|third.example|third.example'])

    def test_duplicate_worker_rejected(self):
        r, _ = self.config(['--three-node'], env={'REEF_HEAD_HOST':'head.example','REEF_WORKER_HOST':'worker.example','REEF_WORKER2_HOST':'worker.example'})
        self.assertNotEqual(r.returncode, 0)

if __name__ == '__main__':
    unittest.main()
