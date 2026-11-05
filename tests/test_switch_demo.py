"""Switcher regression tests. No real SSH, Docker or inference is used."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from typing import Any

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/cluster/switch-demo.sh"


class ConfigSafetyTests(unittest.TestCase):
    def test_config_is_data_not_executable_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "scripts/cluster/switch-demo.sh"
            script.parent.mkdir(parents=True)
            shutil.copyfile(SCRIPT, script)
            marker = root / "executed"
            (root / ".reef-cluster.conf").write_text(f"touch {marker}\nexit 0\n")
            result = subprocess.run(["bash", str(script), "status"], capture_output=True, text=True)
            self.assertFalse(marker.exists(), "config executed a shell command")
            self.assertNotEqual(result.returncode, 0)


    def test_missing_config_raises_actionable_switch_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "scripts/cluster/switch-demo.sh"
            script.parent.mkdir(parents=True)
            shutil.copyfile(SCRIPT, script)
            result = subprocess.run(["bash", str(script), "status"], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(".reef-cluster.conf not found", result.stderr)
            self.assertIn("Run on the head Spark", result.stderr)

    def test_all_ssh_checked_before_any_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "scripts/cluster/switch-demo.sh"
            script.parent.mkdir(parents=True)
            shutil.copyfile(SCRIPT, script)
            log = root / "calls"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in {
                "ssh": 'printf "ssh\\n" >> "$TEST_LOG"; exit 255',
                "reef": 'printf "STOP\\n" >> "$TEST_LOG"',
                "curl": 'exit 1',
                "sleep": 'exit 0',
                "sudo": 'printf "STOP\\n" >> "$TEST_LOG"; exit 1',
                "docker": 'printf "STOP\\n" >> "$TEST_LOG"; exit 1',
            }.items():
                p = root / name if name == "reef" else bin_dir / name
                p.write_text("#!/bin/sh\n" + body + "\n")
                p.chmod(0o755)
            (root / ".reef-cluster.conf").write_text(
                "HEAD_HOST=127.0.0.1\nWORKER_HOST=192.0.2.2\nWORKER_USER=tester\n")
            cfg = root / "nodes.json"
            cfg.write_text('{"control_ip":"127.0.0.1","model":"test:1",'
                           '"nodes":[{"ip":"127.0.0.1"},{"ip":"192.0.2.2"}]}')
            result = subprocess.run(["bash", str(script), "pair"], capture_output=True, text=True,
                                    env={**os.environ, "PATH": str(bin_dir) + ":" + os.environ["PATH"],
                                         "TEST_LOG": str(log), "PAIRDEMO_CONFIG": str(cfg)}, timeout=10)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            calls = log.read_text() if log.exists() else ""
            self.assertIn("ssh", calls)
            self.assertNotIn("STOP", calls)


def module():
    source = SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
    scope: dict[str, Any] = {'__name__': 'switch_test'}
    exec(compile(source, str(SCRIPT), 'exec'), scope)
    return scope


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.mod = module()
        self.s = self.mod['Switcher'].__new__(self.mod['Switcher'])
        self.s.root = Path('/fixture')
        self.s.cfg = {}
        self.s.nodes = ['head', 'worker', 'third']
        self.s.pair_nodes = list(self.s.nodes)
        self.s.head = self.s.control = 'head'
        self.s.worker, self.s.third = 'worker', 'third'
        self.s.user = 'tester'
        self.s.model = 'custom:4b'
        self.events = []
        self.running = {host: {'reef-super', 'unrelated-sandbox'} for host in self.s.nodes}
        self.s.remote = self.remote

    def remote(self, host, args):
        self.events.append((host, args))
        if args[:2] == ['docker', 'ps']:
            return '\n'.join(sorted(self.running[host]))
        if args[:2] == ['docker', 'stop']:
            self.running[host].difference_update(args[2:])
        return ''

    def test_stale_telemetry_restarts_only_affected_daemon(self):
        counts = {}
        def http(host, *args, **kw):
            counts[host] = counts.get(host, 0) + 1
            return {'telemetryValid': True, 'msSince': 90000 if host == 'worker' and counts[host] == 1 else 100}
        self.s.http = http
        self.s.refresh_pair_telemetry()
        self.assertEqual(self.events, [('worker', ['sudo', '-n', 'systemctl', 'restart', 'pair-daemon'])])

    def test_stop_models_retains_containers_and_checks_all_nodes(self):
        self.s.stop_models(self.s.nodes)
        for host in self.s.nodes:
            self.assertEqual(self.running[host], {'unrelated-sandbox'})
        self.assertEqual(sum(a[:2] == ['docker', 'ps'] for _, a in self.events), 6)
        self.assertFalse(any('rm' in a for _, a in self.events))


    def test_shell_game_blocks_ollama_and_uses_saved_offline_bundle(self):
        with tempfile.TemporaryDirectory() as bundle:
            self.s.cfg = {'OFFLINE_BUNDLE': bundle, 'SAVED_WORKER2_HOST': 'third'}
            self.s.block_ollama = lambda host: self.events.append((host, ['block']))
            self.s.verify_shell_game = lambda topology: self.events.append(('verify', [topology]))
            self.s.snapshot_membership = lambda: {'head': 'identity'}
            self.s.verify_membership = lambda snapshot: None
            with patch.dict(self.mod, run=lambda args, **kw: self.events.append(('local', args)) or ''):
                self.s.to_shell_game(2)
            install = next(a for h, a in self.events if h == 'local' and 'install.sh' in ' '.join(a))
            self.assertEqual(install, ['bash', '/fixture/install.sh', '--yes', '--skip-e2e',
                                       '--offline', bundle, '--two-node'])
            self.assertEqual([h for h, a in self.events if a == ['block']], self.s.nodes)
            self.assertNotIn('reef-super', self.running['third'])
            self.assertEqual(self.s.third, 'third')
            self.assertEqual(self.events[-1], ('verify', [2]))


    def test_ollama_guard_stops_service_and_rejects_surviving_listener(self):
        def remote(host, args):
            self.events.append((host, args))
            if args[:2] == ['systemctl', 'show']:
                return 'inactive\n0'
            if args[:2] == ['python3', '-c']:
                raise self.mod['SwitchError']('listener still up')
            return ''
        self.s.remote = remote
        with self.assertRaisesRegex(self.mod['SwitchError'], 'listener'):
            self.s.block_ollama('head')
        commands = [a for _, a in self.events]
        self.assertTrue(any('ConditionPathExists' in ' '.join(a) for a in commands))
        self.assertIn(['sudo', '-n', 'systemctl', 'stop', 'ollama.service'], commands)
        self.assertFalse(any('pair-daemon' in a or 'viz-bridge' in a for a in commands))


    def test_pair_stops_every_model_before_unblocking_or_warming(self):
        self.s.snapshot_membership = lambda: {'head': 'identity'}
        self.s.verify_membership = lambda before: self.events.append(('verify', ['membership']))
        self.s.verify_pair = lambda before: self.events.append(('verify', ['pair']))
        self.s.refresh_pair_telemetry = lambda: self.events.append(('verify', ['telemetry']))
        self.s.assert_frontends_stopped = lambda: None
        self.s.unblock_ollama = lambda h: self.events.append((h, ['unblock']))
        self.s.warm = lambda h: self.events.append((h, ['warm']))
        with patch.dict(self.mod, run=lambda args, **kw: self.events.append(('local', args)) or ''):
            self.s.to_pair()
        self.assertIn(('local', ['bash', '/fixture/reef', 'down']), self.events)
        first_warm = next(i for i, (_, a) in enumerate(self.events) if a == ['unblock'])
        for host in self.s.nodes:
            self.assertTrue(any(h == host and a[:2] == ['docker', 'ps']
                                for h, a in self.events[:first_warm]))
            self.assertEqual(self.running[host], {'unrelated-sandbox'})
        self.assertEqual(self.events[-1], ('verify', ['pair']))
        self.assertFalse(any('/api/pair/' in ' '.join(a) for _, a in self.events))


    def test_warm_retries_transient_startup_refusal_until_ready(self):
        attempts = []
        def http(host, port, path, payload=None, timeout=15):
            attempts.append((host, port, path))
            if len(attempts) < 3:
                raise self.mod['SwitchError']('Failed to connect to 127.0.0.1 port 11434')
            return {'done': True, 'model': 'custom:4b', 'response': 'hi'}
        self.s.http = http
        self.s.warm('head', poll_interval=0)
        self.assertEqual(len(attempts), 3)

    def test_warm_requires_real_json_completion(self):
        for body in ['{"error":"model missing"}', '{"done":false}', 'not json',
                     '{"done":true,"model":"wrong"}', '{}']:
            with self.subTest(body=body):
                self.s.remote = lambda h, a: body
                with self.assertRaises((self.mod['SwitchError'], ValueError)):
                    self.s.warm('head')
        self.s.remote = lambda h, a: '{"done":true,"model":"custom:4b","response":"hi"}'
        self.s.warm('head')


    def test_membership_snapshot_is_exact_and_rpc_errors_fail(self):
        identities = {h: {'nodeUuid': h, 'clusterId': '' if h == 'third' else 'shared',
                           'certFingerprint': 'cert-' + h} for h in self.s.pair_nodes}
        self.s.http = lambda h, port, path, payload=None, **kw: {'result': identities[h]}
        before = self.s.snapshot_membership()
        self.s.verify_membership(before)
        identities['third']['clusterId'] = 'unexpected-join'
        with self.assertRaisesRegex(self.mod['SwitchError'], 'membership'):
            self.s.verify_membership(before)
        self.s.http = lambda *a, **kw: {'error': {'message': 'broker failed'}}
        with self.assertRaises(self.mod['SwitchError']):
            self.s.snapshot_membership()


    def test_pair_readiness_requires_peer_discovery_and_configured_model(self):
        before = {h: {'nodeUuid': h, 'clusterId': 'shared' if h != 'third' else ''}
                  for h in self.s.pair_nodes}
        discovered = [{'hostUuid': h, 'trusted': True, 'clustered': True,
                       'models': [self.s.model], 'loadedByEngine': {'ollama': [self.s.model]}}
                      for h in self.s.pair_nodes]
        def rpc(host, method):
            if method == 'ping':
                return {'pong': True}
            if method == 'proxy:get-status':
                return {'ready': True, 'port': 11435}
            return {'nodes': discovered}
        self.s.rpc = rpc
        self.s.http = lambda *a, **kw: {'nodes': [{}], 'models': [{'name': self.s.model}]}
        self.s.warm = lambda h, port=11434: self.events.append((h, [port]))
        self.s.check_pair_ready(before)
        self.assertIn(('head', [11435]), self.events)
        discovered[:] = [discovered[0]]
        with self.assertRaisesRegex(self.mod['SwitchError'], 'discovery'):
            self.s.check_pair_ready(before)


    def test_unblock_removes_only_owned_guard_and_checks_service(self):
        def remote(host, args):
            self.events.append((host, args))
            if args[:2] == ['systemctl', 'show']:
                return 'inactive'
            return ''
        self.s.remote = remote
        with self.assertRaisesRegex(self.mod['SwitchError'], 'Ollama'):
            self.s.unblock_ollama('head')
        self.assertTrue(any('90-shell-game.conf' in ' '.join(a) for _, a in self.events))
        self.assertIn(('head', ['sudo', '-n', 'systemctl', 'start', 'ollama.service']), self.events)
        self.assertFalse(any('unmask' in a or 'pair-daemon' in a for _, a in self.events))


    def test_frontend_stop_checks_real_listener_not_reef_exit_status(self):
        import socket
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = str(listener.getsockname()[1])
            with patch.dict(os.environ, {'FRONTEND_PORT': port, 'BACKEND_PORT': port}):
                with self.assertRaisesRegex(self.mod['SwitchError'], 'still listening'):
                    self.s.assert_frontends_stopped()


    def test_shell_game_readiness_checks_model_ids_and_json_health(self):
        self.s.assert_ollama_stopped = lambda host: None
        models = {('head', 8000): 'qwen3.6-35b-a3b', ('worker', 8000): 'nemotron-3.5-lightning',
                  ('worker', 8010): 'qwen3-coder-30b', ('third', 8000): 'nemotron-3.5-super'}
        healthy = True
        def http(host, port, path, **kw):
            self.events.append((host, [port, path]))
            if path == '/v1/models':
                return {'data': [{'id': models[(host, port)]}]}
            return {'ok': healthy}
        self.s.http = http
        self.s.verify_shell_game(3)
        self.assertIn(('third', [8000, '/v1/models']), self.events)
        healthy = False
        with self.assertRaisesRegex(self.mod['SwitchError'], 'health'):
            self.s.verify_shell_game(3)
        healthy = True
        models[('worker', 8000)] = 'wrong'
        with self.assertRaisesRegex(self.mod['SwitchError'], 'model'):
            self.s.verify_shell_game(3)


    def test_failed_stop_aborts_pair_before_any_ollama_start(self):
        self.s.snapshot_membership = lambda: {}
        self.s.assert_frontends_stopped = lambda: None
        self.s.unblock_ollama = lambda host: self.fail('Ollama must not start')
        original = self.remote
        def remote(host, args):
            if args[:2] == ['docker', 'stop'] and host == 'worker':
                raise self.mod['SwitchError']('stop refused')
            return original(host, args)
        self.s.remote = remote
        with patch.dict(self.mod, run=lambda *a, **kw: ''):
            with self.assertRaisesRegex(self.mod['SwitchError'], 'stop refused'):
                self.s.to_pair()

    def test_lying_docker_stop_is_caught_by_global_barrier(self):
        self.s.remote = lambda host, args: 'reef-super' if args[:2] == ['docker', 'ps'] else ''
        with self.assertRaisesRegex(self.mod['SwitchError'], 'still running'):
            self.s.stop_models(self.s.nodes)

    def test_missing_offline_bundle_refuses_before_preflight_or_mutation(self):
        with self.assertRaisesRegex(self.mod['SwitchError'], 'OFFLINE_BUNDLE'):
            self.s.to_shell_game(2)
        self.assertEqual(self.events, [])

    def test_configured_hostnames_are_resolved_and_wrong_head_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / '.reef-cluster.conf'
            conf.write_text('HEAD_HOST=head.local\nWORKER_HOST=worker.local\n'
                            'SAVED_WORKER2_HOST=third.local\nWORKER_USER=tester\n')
            cfg = root / 'nodes.json'
            cfg.write_text('{"control_ip":"head.local","model":"test:1",'
                           '"nodes":[{"ip":"head.local"},{"ip":"worker.local"},{"ip":"third.local"}]}')
            ips = {'head.local': {'192.0.2.1'}, 'worker.local': {'192.0.2.2'}, 'third.local': {'192.0.2.3'}}
            with patch.dict(os.environ, PAIRDEMO_CONFIG=str(cfg)):
                with patch.dict(self.mod, addresses=lambda h: ips[h], run=lambda a, **kw: '192.0.2.1'):
                    switch = self.mod['Switcher'](root)
                    self.assertEqual(switch.third, 'third.local')
                    self.assertEqual(len(switch.nodes), 3)
                with patch.dict(self.mod, addresses=lambda h: ips[h], run=lambda a, **kw: '192.0.2.99'):
                    with self.assertRaisesRegex(self.mod['SwitchError'], 'configured head'):
                        self.mod['Switcher'](root)


    def test_ollama_guard_is_verified_and_cannot_overwrite_foreign_file(self):
        self.s.assert_ollama_stopped = lambda host: None
        self.s.block_ollama('head')
        args = next(a for _, a in self.events if a[:4] == ['sudo', '-n', 'python3', '-c'])
        with tempfile.TemporaryDirectory() as tmp:
            guard = Path(tmp) / '90-shell-game.conf'
            code = args[4].replace('/etc/systemd/system/ollama.service.d/90-shell-game.conf', str(guard))
            guard.write_text('foreign administrator configuration')
            with self.assertRaises(AssertionError):
                exec(code, {})
            self.assertEqual(guard.read_text(), 'foreign administrator configuration')
            guard.unlink()
            exec(code, {})
            self.assertIn('ConditionPathExists=!' + str(guard), guard.read_text())
            exec(code, {})  # idempotent


    def test_unblock_refuses_foreign_guard_content(self):
        self.s.remote = lambda host, args: self.events.append((host, args)) or ('active' if args[0] == 'systemctl' else '')
        self.s.unblock_ollama('head')
        args = next(a for _, a in self.events if a[:4] == ['sudo', '-n', 'python3', '-c'])
        with tempfile.TemporaryDirectory() as tmp:
            guard = Path(tmp) / '90-shell-game.conf'
            guard.write_text('administrator override')
            code = args[4].replace('/etc/systemd/system/ollama.service.d/90-shell-game.conf', str(guard))
            with self.assertRaises(AssertionError):
                exec(code, {})
            self.assertEqual(guard.read_text(), 'administrator override')


    def test_ollama_guard_is_exercised_before_loading_shell_game(self):
        self.s.assert_ollama_stopped = lambda host: self.events.append((host, ['verified-stopped']))
        self.s.block_ollama('head')
        calls = [a for _, a in self.events]
        self.assertIn(['sudo', '-n', 'systemctl', 'start', 'ollama.service'], calls)
        self.assertEqual(calls[-1], ['verified-stopped'])


    def test_switch_does_not_leak_parent_nemoclaw_env_into_installer(self):
        with tempfile.TemporaryDirectory() as bundle:
            self.s.cfg = {'OFFLINE_BUNDLE': bundle, 'SAVED_WORKER2_HOST': 'third'}
            self.s.block_ollama = lambda h: None
            self.s.snapshot_membership = lambda: {}
            self.s.verify_membership = lambda before: None
            self.s.verify_shell_game = lambda topology: None
            calls = []
            with patch.dict(os.environ, {'NEMOCLAW_REEF_MODEL_ROSTER': 'stale-roster'}, clear=False), \
                 patch.dict(self.mod, run=lambda args, **kw: calls.append((args, kw)) or ''):
                self.s.to_shell_game(2)
            _, kwargs = calls[-1]
            self.assertNotIn('NEMOCLAW_REEF_MODEL_ROSTER', kwargs['env'])

    def test_three_node_uses_remembered_worker_and_keeps_super(self):
        with tempfile.TemporaryDirectory() as bundle:
            self.s.cfg = {'OFFLINE_BUNDLE': bundle, 'SAVED_WORKER2_HOST': 'third'}
            self.s.block_ollama = lambda h: None
            self.s.snapshot_membership = lambda: {}
            self.s.verify_membership = lambda before: None
            self.s.verify_shell_game = lambda topology: self.assertEqual(topology, 3)
            calls = []
            with patch.dict(self.mod, run=lambda args, **kw: calls.append((args, kw)) or ''):
                self.s.to_shell_game(3)
            args, kwargs = calls[-1]
            self.assertIn('--three-node', args)
            self.assertEqual(kwargs['env']['REEF_WORKER2_HOST'], 'third')
            self.assertIn('reef-super', self.running['third'])

    def test_installer_error_keeps_ollama_blocked_and_never_claims_ready(self):
        with tempfile.TemporaryDirectory() as bundle:
            self.s.cfg = {'OFFLINE_BUNDLE': bundle}
            self.s.block_ollama = lambda h: self.events.append((h, ['block']))
            self.s.snapshot_membership = lambda: {}
            self.s.verify_shell_game = lambda t: self.fail('Must not report readiness')
            self.s.unblock_ollama = lambda h: self.fail('Unsafe rollback')
            def fail(*a, **kw):
                raise self.mod['SwitchError']('installer failed')
            with patch.dict(self.mod, run=fail):
                with self.assertRaisesRegex(self.mod['SwitchError'], 'installer failed'):
                    self.s.to_shell_game(2)
            self.assertEqual([h for h, a in self.events if a == ['block']], self.s.nodes)


    def test_subprocess_failure_includes_stdout_diagnostics(self):
        with self.assertRaisesRegex(self.mod['SwitchError'], 'installer diagnostic'):
            self.mod['run'](['bash', '-c', 'printf "%s\\n" "$DIAGNOSTIC"; exit 2'],
                            env={**os.environ, 'DIAGNOSTIC': 'installer diagnostic'})


if __name__ == "__main__":
    unittest.main()
