"""Small real git/rsync/archive fixtures; never build the production bundle."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/offline/make-bundle.sh'


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'repo'
        (self.repo / 'scripts/offline').mkdir(parents=True)
        shutil.copyfile(SCRIPT, self.repo / 'scripts/offline/make-bundle.sh')
        self.out = self.base / 'output'
        self.env = dict(os.environ, ROOT=str(self.repo), OUT=str(self.out))
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.commit()

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True, text=True, capture_output=True).stdout

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'fixture')

    def function(self, name, invocation):
        text = SCRIPT.read_text()
        match = re.search(r'^' + re.escape(name) + r'\(\) \{.*?^\}', text, re.M | re.S)
        if match is None:
            self.fail(f'missing production function {name}')
        code = 'set -euo pipefail\nsay() { :; }; ok() { :; }; die() { printf "%s\\n" "$*" >&2; exit 1; };\n' + match[0] + '\n' + invocation
        return subprocess.run(['bash', '-c', code], env=self.env, text=True, capture_output=True, timeout=20)

    def test_dirty_release_source_fails_before_dependency_checks(self):
        (self.repo / 'uncommitted.txt').write_text('not committed')
        result = subprocess.run(['bash', str(self.repo / 'scripts/offline/make-bundle.sh'), str(self.out)],
                                env=self.env, text=True, capture_output=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('dirty', result.stderr.lower())
        self.assertFalse((self.out / 'MANIFEST.sha256').exists())


    def test_repository_export_is_clean_and_excludes_private_state(self):
        (self.repo / 'install.sh').write_text('#!/bin/bash\nexit 0\n')
        (self.repo / 'scripts/offline/install-offline.sh').write_text('#!/bin/bash\nexit 0\n')
        for name in ('.env', '.env.production', 'credentials.json', '.reef-cluster.conf',
                     'install-report.txt', 'cluster.local.conf', 'id_ed25519'):
            (self.repo / name).write_text('private fixture')
        self.commit()
        self.out.mkdir()
        result = self.function('export_repository', 'export_repository')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        clone = self.base / 'clone'
        subprocess.run(['git', 'clone', '-q', str(self.out / 'repo/shell-game.gitbundle'), str(clone)], check=True)
        self.assertEqual(subprocess.run(['git', '-C', str(clone), 'status', '--porcelain'],
                                       text=True, capture_output=True, check=True).stdout, '')
        self.assertEqual((clone / 'install.sh').read_text(), '#!/bin/bash\nexit 0\n')
        names = subprocess.run(['git', '-C', str(clone), 'ls-tree', '-r', '--name-only', 'HEAD'],
                               text=True, capture_output=True, check=True).stdout.splitlines()
        for bad in ('.env', '.env.production', 'credentials.json', '.reef-cluster.conf',
                    'install-report.txt', 'cluster.local.conf', 'id_ed25519'):
            self.assertNotIn(bad, names)
            self.assertFalse((self.out / 'repo/shell-game' / bad).exists())

    def test_image_resume_repairs_partial_archive_despite_matching_id(self):
        images = self.out / 'images'
        images.mkdir(parents=True)
        archive = images / 'vllm.tar.zst'
        archive.write_bytes(b'truncated')
        Path(str(archive) + '.id').write_text('sha256:fixture\n')
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        docker = bin_dir / 'docker'
        docker.write_text('#!/bin/bash\nif [ "$1" = image ]; then printf "sha256:fixture\\n"; else printf "complete image payload"; fi\n')
        docker.chmod(0o755)
        self.env['PATH'] = f'{bin_dir}:{self.env["PATH"]}'
        result = self.function('save_image', 'save_image vllm:test vllm.tar.zst')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        decoded = subprocess.run(['zstd', '-dc', str(archive)], capture_output=True)
        self.assertEqual(decoded.returncode, 0, decoded.stderr)
        self.assertEqual(decoded.stdout, b'complete image payload')

    def test_model_validation_rejects_empty_snapshot_and_missing_index_shard(self):
        model = self.base / 'model'
        snap = model / 'snapshots/revision'
        snap.mkdir(parents=True)
        self.env['MODEL'] = str(model)
        result = self.function('validate_model', 'validate_model "$MODEL"')
        self.assertNotEqual(result.returncode, 0)
        (snap / 'config.json').write_text('{}')
        (snap / 'model.safetensors.index.json').write_text('{"weight_map":{"a":"one.safetensors","b":"two.safetensors"}}')
        (snap / 'one.safetensors').write_bytes(b'one')
        result = self.function('validate_model', 'validate_model "$MODEL"')
        self.assertNotEqual(result.returncode, 0)
        (snap / 'two.safetensors').write_bytes(b'two')
        result = self.function('validate_model', 'validate_model "$MODEL"')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_host_archive_excludes_env_credentials_and_reports(self):
        host = self.base / 'host'
        host.mkdir()
        for name in ('runtime.js', '.env.production', 'credentials.json', '.npmrc', 'install-report.txt'):
            (host / name).write_text('fixture')
        (host / '.git').mkdir()
        (host / '.git/config').write_text('private history')
        self.env.update(SOURCE=str(host), ARCHIVE=str(self.base / 'host.tar.zst'))
        result = self.function('archive_host', 'archive_host "$SOURCE" "$ARCHIVE" .')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        decoded = subprocess.run(['zstd', '-dc', self.env['ARCHIVE']], capture_output=True, check=True)
        listing = subprocess.run(['tar', '-tf', '-'], input=decoded.stdout, capture_output=True, check=True).stdout.decode()
        self.assertIn('runtime.js', listing)
        for forbidden in ('.env', 'credentials', '.npmrc', 'install-report', '.git'):
            self.assertNotIn(forbidden, listing)

    def test_host_archive_keeps_runtime_credential_code(self):
        host = self.base / 'host'
        (host / 'dist/lib/credentials').mkdir(parents=True)
        (host / 'dist/lib/credentials/store.js').write_text('export function store() {}')
        (host / 'credentials.js').write_text('export function credentials() {}')
        (host / 'secret-manager.js').write_text('export function manager() {}')
        self.env.update(SOURCE=str(host), ARCHIVE=str(self.base / 'host.tar.zst'))
        result = self.function('archive_host', 'archive_host "$SOURCE" "$ARCHIVE" .')
        self.assertEqual(result.returncode, 0, result.stderr)
        decoded = subprocess.run(['zstd', '-dc', self.env['ARCHIVE']], capture_output=True, check=True)
        listing = subprocess.run(['tar', '-tf', '-'], input=decoded.stdout, capture_output=True, check=True).stdout.decode()
        self.assertIn('dist/lib/credentials/store.js', listing)
        self.assertIn('credentials.js', listing)
        self.assertIn('secret-manager.js', listing)

    def test_builder_does_not_silently_choose_slow_transfer(self):
        self.env['PATH'] = os.environ['PATH']
        result = self.function('fast_xfer_target', 'SSHO=(); ssh() { return 0; }; fast_xfer_target user no-fast-route')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('REEF_ALLOW_SLOW_TRANSFER', result.stderr)

    def test_model_refresh_repairs_equal_size_equal_mtime_corruption(self):
        source = self.base / 'source/models--test--model'
        snapshot = source / 'snapshots/revision'
        snapshot.mkdir(parents=True)
        (snapshot / 'config.json').write_text('{}')
        weight = snapshot / 'model.safetensors'
        weight.write_bytes(b'good')
        destination = self.out / 'hf-cache/hub/models--test--model'
        shutil.copytree(source, destination)
        damaged = destination / 'snapshots/revision/model.safetensors'
        damaged.write_bytes(b'evil')
        os.utime(damaged, ns=(weight.stat().st_atime_ns, weight.stat().st_mtime_ns))
        text = SCRIPT.read_text()
        section = text.split('# -------------------------------------------------------------- models -------', 1)[1].split('# ---------------------------------------------------------- host tools -------', 1)[0]
        self.env['SOURCE'] = str(source)
        result = self.function('validate_model', 'MODELS=(test/model); model_src() { printf "local:%s\\n" "$SOURCE"; };\n' + section)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(damaged.read_bytes(), b'good')

    def test_failed_refresh_invalidates_old_manifest(self):
        self.out.mkdir()
        (self.out / 'MANIFEST.sha256').write_text('old success marker')
        self.env['HOME'] = str(self.base / 'empty-home')
        Path(self.env['HOME']).mkdir()
        result = subprocess.run(['bash', str(self.repo / 'scripts/offline/make-bundle.sh'), str(self.out)],
                                env=self.env, text=True, capture_output=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.out / 'MANIFEST.sha256').exists())
        self.assertTrue(result.stderr.strip(), 'Missing prerequisites must explain the failure')

if __name__ == '__main__':
    unittest.main()
