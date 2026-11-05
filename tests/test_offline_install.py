"""Exercise the real USB entry point with tiny local bundles, never live SSH."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class OfflineInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bundle = self.base / 'bundle'
        self.repo = self.bundle / 'repo/shell-game'
        self.repo.mkdir(parents=True)
        self.dest = self.base / 'installed'
        self.home = self.base / 'home'
        self.home.mkdir()
        self.log = self.base / 'events'
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), REEF_INSTALL_DIR=str(self.dest),
                        EVENTS=str(self.log), PATH=f'{self.bin}:{os.environ["PATH"]}')
        for key in list(self.env):
            if key.startswith('REEF_') and key != 'REEF_INSTALL_DIR':
                del self.env[key]
        for cmd in ('rsync', 'ssh', 'docker', 'zstd'):
            self.stub(cmd, f'printf "{cmd} %s\\n" "$*" >> "$EVENTS"\nexit 0\n')
        self.stub('ssh', 'printf "ssh %s\\n" "$*" >> "$EVENTS"\ncase "$*" in *sha256sum*) cat >/dev/null;; esac\nexit 0\n')
        self.installer('exit "${INSTALL_STATUS:-0}"')
        (self.bundle / 'README.txt').write_text('Tiny offline test bundle\n')
        self.refresh()

    def stub(self, cmd, body):
        p = self.bin / cmd
        p.write_text('#!/bin/bash\n' + body)
        p.chmod(0o755)

    def installer(self, body):
        (self.repo / 'install.sh').write_text('#!/bin/bash\nprintf "install %s\\n" "$*" >> "$EVENTS"\n' + body + '\n')
        (self.repo / 'install.sh').chmod(0o644)  # USB noexec / mode-loss fixture

    def refresh(self):
        shutil.copyfile(ROOT / 'scripts/offline/install-offline.sh', self.bundle / 'install-offline.sh')
        paths = sorted(p for p in self.bundle.rglob('*') if p.is_file() and p.name != 'MANIFEST.sha256')
        (self.bundle / 'MANIFEST.sha256').write_text(''.join(
            f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(self.bundle)}\n' for p in paths))

    def run_install(self, *args):
        return subprocess.run(['bash', str(self.bundle / 'install-offline.sh'), *args],
                              env=self.env, text=True, capture_output=True, timeout=15)

    def events(self):
        return self.log.read_text() if self.log.exists() else ''

    def test_check_only_verifies_then_forwards_every_flag_without_staging(self):
        self.env['INSTALL_STATUS'] = '23'
        before = {p.relative_to(self.bundle): p.read_bytes() for p in self.bundle.rglob('*') if p.is_file()}
        result = self.run_install('--check', '--single', '--yes', '--some-future-flag')
        self.assertEqual(result.returncode, 23, result.stdout + result.stderr)
        self.assertEqual(self.events(), f'install --offline {self.bundle} --check --single --yes --some-future-flag\n')
        self.assertFalse(self.dest.exists())
        self.assertEqual(before, {p.relative_to(self.bundle): p.read_bytes() for p in self.bundle.rglob('*') if p.is_file()})

    def checkout(self):
        self.dest.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.dest)], check=True)
        shutil.copyfile(self.repo / 'install.sh', self.dest / 'install.sh')
        subprocess.run(['git', '-C', str(self.dest), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.dest), '-c', 'user.name=Test', '-c',
                        'user.email=test@example.invalid', 'commit', '-qm', 'fixture'], check=True)

    def test_check_cannot_skip_corruption(self):
        self.env['REEF_SKIP_VERIFY'] = '1'
        (self.repo / 'install.sh').write_text('#!/bin/bash\nexit 0\n')
        result = self.run_install('--check', '--single')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.events(), '')
        self.assertIn('corrupt', result.stderr)

    def test_dirty_checkout_is_not_overwritten(self):
        self.checkout()
        (self.dest / 'install.sh').write_text('local edit')
        result = self.run_install('--single', '--yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('rsync', self.events())
        self.assertIn('dirty', result.stderr.lower())

    def fabric(self, status=0):
        self.checkout()
        setup = self.dest / 'scripts/cluster/setup-cluster.sh'
        setup.parent.mkdir(parents=True)
        setup.write_text(f'#!/bin/bash\nprintf "fabric %s\\n" "$*" >> "$EVENTS"\nexit {status}\n')
        setup.chmod(0o644)
        subprocess.run(['git', '-C', str(self.dest), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.dest), '-c', 'user.name=Test', '-c',
                        'user.email=test@example.invalid', 'commit', '-qm', 'fabric'], check=True)
        self.env.update(REEF_WORKER_HOST='worker1', REEF_WORKER_USER='testuser', REEF_HEAD_HOST='head-name',
                        REEF_TRANSFER_HOST='fast-worker1')

    def test_fabric_failure_stops_before_worker_staging(self):
        self.fabric(19)
        result = self.run_install('--yes', '--two-node')
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('fabric --user testuser head-name worker1', self.events())
        self.assertNotIn('bundle/images', self.events())
        self.assertNotIn('install --offline', self.events())

    def staging_payload(self):
        images = self.bundle / 'images'
        images.mkdir()
        (images / 'vllm.tar.zst').write_bytes(b'image bytes')
        (images / 'vllm.ref').write_text('vllm:test')
        for name in ('nvidia--NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4',
                     'nvidia--NVIDIA-Nemotron-3.5-Lightning-30B-A3B-NVFP4-DSpark',
                     'Qwen--Qwen3-Coder-30B-A3B-Instruct-FP8'):
            p = self.bundle / f'hf-cache/hub/models--{name}/snapshots/rev'
            p.mkdir(parents=True)
            (p / 'model.safetensors').write_bytes(b'weights')
        self.refresh()

    def test_worker_existing_directories_never_skip_checksum_copy(self):
        self.fabric()
        self.staging_payload()
        self.env['REEF_WORKER2_HOST'] = 'saved-third'
        result = self.run_install('--two-node', '--yes')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        events = self.events()
        self.assertNotIn('saved-third', events)
        self.assertIn('--checksum', events)
        self.assertIn('vllm.tar.zst', events)
        self.assertIn('model', events)
        self.assertIn('sha256sum --quiet -c -', events)
        self.assertLess(events.index('fabric '), events.index('bundle/images'))
        self.assertLess(events.index('sha256sum --quiet -c -'), events.index('install --offline'))

    def test_worker_checksum_failure_is_fatal(self):
        self.fabric()
        self.staging_payload()
        self.stub('ssh', 'printf "ssh %s\\n" "$*" >> "$EVENTS"\ncase "$*" in *sha256sum*) exit 9;; esac\n')
        result = self.run_install('--two-node', '--yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('install --offline', self.events())
        self.assertIn('verification', result.stderr.lower())

    def test_yes_never_prompts_on_a_terminal(self):
        import pty
        self.fabric()
        self.staging_payload()
        del self.env['REEF_WORKER_USER']
        master, slave = pty.openpty()
        try:
            result = subprocess.run(['bash', str(self.bundle / 'install-offline.sh'), '--yes', '--two-node'],
                                    stdin=slave, env=self.env, text=True, capture_output=True, timeout=2)
        except subprocess.TimeoutExpired:
            self.fail('--yes blocked on a terminal prompt')
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fast_transfer_requires_explicit_slow_fallback(self):
        self.fabric()
        self.staging_payload()
        del self.env['REEF_TRANSFER_HOST']
        result = self.run_install('--yes', '--two-node')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('REEF_ALLOW_SLOW_TRANSFER', result.stderr)
        self.assertNotIn('bundle/images', self.events())

    def test_clone_failure_is_not_silently_replaced_by_plain_copy(self):
        self.stub('git', 'exit 17\n')
        result = self.run_install('--single', '--yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('rsync', self.events())
        self.assertIn('clone', result.stderr.lower())

    def test_size_summary_describes_large_bundle_without_per_file_noise(self):
        large = self.bundle / 'large.bin'
        with large.open('wb') as stream:
            stream.truncate(160 * 1024**3)
        self.env['REEF_SKIP_VERIFY'] = '1'
        self.checkout()
        result = self.run_install('--single', '--yes')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('160.0 GiB', result.stdout)
        self.assertIn('files', result.stdout)
        self.assertNotIn('large.bin', result.stdout)

    def test_saved_third_is_restored_only_for_explicit_three_node(self):
        self.fabric()
        self.staging_payload()
        (self.dest / '.git/info/exclude').write_text('.reef-cluster.conf\n')
        (self.dest / '.reef-cluster.conf').write_text('WORKER2_HOST=""\nSAVED_WORKER2_HOST=remembered-third\n')
        self.env['REEF_ALLOW_SLOW_TRANSFER'] = '1'
        p = self.bundle / 'hf-cache/hub/models--nvidia--NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4/snapshots/rev'
        p.mkdir(parents=True)
        (p / 'model.safetensors').write_bytes(b'weights')
        self.refresh()
        result = self.run_install('--yes', '--three-node')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('remembered-third', self.events())

    def test_single_ignores_saved_workers_without_touching_config(self):
        self.fabric()
        (self.dest / '.git/info/exclude').write_text('.reef-cluster.conf\n')
        config = self.dest / '.reef-cluster.conf'
        config.write_text('WORKER_HOST=old-worker\nWORKER2_HOST=old-third\n')
        result = self.run_install('--yes', '--single')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('ssh ', self.events())
        self.assertNotIn('fabric ', self.events())
        self.assertEqual(config.read_text(), 'WORKER_HOST=old-worker\nWORKER2_HOST=old-third\n')

    def test_fresh_install_uses_real_bundle_clone_on_noexec_style_files(self):
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.repo), '-c', 'user.name=Test', '-c',
                        'user.email=test@example.invalid', 'commit', '-qm', 'fixture'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'bundle', 'create',
                        str(self.bundle / 'repo/shell-game.gitbundle'), '--all'], check=True, capture_output=True)
        shutil.rmtree(self.repo / '.git')
        self.refresh()
        (self.bin / 'rsync').unlink()  # real local rsync, no SSH in single mode
        result = self.run_install('--yes', '--single')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('install --offline', self.events())
        status = subprocess.run(['git', '-C', str(self.dest), 'status', '--porcelain'],
                                text=True, capture_output=True, check=True)
        self.assertEqual(status.stdout, '')

    def test_real_worker_transfer_repairs_partial_bytes_and_sha256_checks(self):
        import json
        import shlex
        import sys
        self.fabric()
        self.staging_payload()
        worker_home = self.base / 'worker-home'
        staged = worker_home / '.shell-game/bundle'
        (staged / 'images').mkdir(parents=True)
        (staged / 'images/vllm.tar.zst').write_bytes(b'partial')
        self.stub('ssh', 'case "$*" in *"mkdir -p"*) mkdir -p ' + shlex.quote(str(staged / 'images')) + ' ' + shlex.quote(str(staged / 'hf-cache/hub')) + ';;\n*sha256sum*) cd ' + shlex.quote(str(staged)) + ' && sha256sum --quiet -c -;;\n*) exit 0;; esac\n')
        rsync = self.bin / 'rsync'
        rsync.write_text('#!' + sys.executable + '\n' +
                        'import subprocess,sys\nargs=sys.argv[1:]\n' +
                        'if ":.shell-game/" in args[-1]:\n' +
                        '    args[-1]=' + json.dumps(str(worker_home)) + '+"/"+args[-1].split(":",1)[1]\n' +
                        'sys.exit(subprocess.call(["/usr/bin/rsync",*args]))\n')
        rsync.chmod(0o755)
        result = self.run_install('--two-node', '--yes')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for source in (self.bundle / 'hf-cache').rglob('*'):
            if source.is_file():
                self.assertEqual((staged / source.relative_to(self.bundle)).read_bytes(), source.read_bytes())
        self.assertEqual((staged / 'images/vllm.tar.zst').read_bytes(), b'image bytes')

    def test_head_hostname_is_forwarded_to_installer_without_default_route(self):
        self.installer('printf "head=%s\\n" "$REEF_HEAD_HOST" >> "$EVENTS"')
        self.refresh()
        result = self.run_install('--check', '--single', '--yes')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        expected = subprocess.check_output(['hostname'], text=True).strip()
        self.assertIn('head=' + expected, self.events())

if __name__ == '__main__':
    unittest.main()
