#!/usr/bin/env bash
# Switch installed demos without deleting sandboxes, model containers or PAIR identity.
# Usage: switch-demo.sh {status|pair|shell-game [--two-node|--three-node]}
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
exec python3 - "$ROOT" "$@" <<'PY'
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys


class SwitchError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise SwitchError(message)


def run(args, **kwargs):
    result = subprocess.run(args, text=True, capture_output=True, **kwargs)
    require(result.returncode == 0,
            f"Command failed ({result.returncode}): {shlex.join(args)}\n{result.stdout.strip()}\n{result.stderr.strip()}")
    return result.stdout.strip()


def read_config(path):
    require(path.is_file(),
            f"{path} not found. Run on the head Spark where Shell Game is installed (or run ./install.sh first).")
    values = {}
    allowed = {'HEAD_HOST', 'WORKER_HOST', 'WORKER2_HOST', 'WORKER3_HOST',
               'SAVED_WORKER2_HOST', 'SAVED_WORKER3_HOST',
               'WORKER_USER', 'HF_CACHE', 'OFFLINE_BUNDLE'}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, raw = line.partition('=')
        require(sep and key in allowed and not re.search(r'[$`;<>|&\r\n]', raw),
                'Unsafe or unsupported cluster configuration')
        parts = shlex.split(raw, comments=True)
        require(len(parts) <= 1, 'Configuration values with spaces must be quoted')
        require(key not in values, f'Duplicate configuration key: {key}')
        values[key] = parts[0] if parts else ''
    return values


def addresses(host):
    require(isinstance(host, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]*', host),
            f'Invalid host: {host!r}')
    return {item[4][0] for item in socket.getaddrinfo(host, None, socket.AF_INET)}


class Switcher:
    def __init__(self, root):
        self.root = Path(root)
        self.cfg = read_config(self.root / '.reef-cluster.conf')
        self.pair = json.loads(Path(os.environ.get('PAIRDEMO_CONFIG', '/etc/pairdemo/nodes.json')).read_text())
        self.pair_nodes = [n['ip'] for n in self.pair['nodes']]
        self.control = self.pair['control_ip']
        self.model = self.pair['model']
        require(self.pair_nodes and isinstance(self.model, str) and self.model,
                'PAIR config must declare nodes, control_ip and model')
        self.head = self.cfg.get('HEAD_HOST') or self.control
        self.worker = self.cfg.get('WORKER_HOST', '')
        self.third = self.cfg.get('WORKER2_HOST') or self.cfg.get('SAVED_WORKER2_HOST', '')
        self.fourth = self.cfg.get('WORKER3_HOST') or self.cfg.get('SAVED_WORKER3_HOST', '')
        self.user = self.cfg.get('WORKER_USER') or run(['id', '-un'])
        require(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]*[$]?', self.user), 'Invalid SSH user')
        self.local = set(run(['hostname', '-I']).split()) | {'127.0.0.1'}
        self.resolved = {}
        self.nodes = []
        seen = set()
        for host in [self.head, self.worker, self.third, self.fourth, self.control, *self.pair_nodes]:
            if not host:
                continue
            ips = addresses(host)
            self.resolved[host] = ips
            if not ips & seen:
                self.nodes.append(host)
                seen |= ips
        require(self.resolved[self.head] & self.local, 'Run this switcher on the configured head')
        require(self.resolved[self.control] & self.local, 'PAIR control and Shell Game head must be this host')

    def remote(self, host, args):
        if self.resolved[host] & self.local:
            return run(args)
        return run(['ssh', '-n', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                    '-o', 'StrictHostKeyChecking=accept-new', f'{self.user}@{host}', shlex.join(args)])

    def preflight(self):
        # No mutation until every node (including saved/unused worker 2) answers.
        for host in self.nodes:
            self.remote(host, ['true'])

    def status(self):
        self.preflight()
        for host in self.nodes:
            print(host, self.remote(host, ['docker', 'ps', '--format', '{{.Names}}']))

    def running_models(self, host):
        owned = {'reef-vllm', 'reef-nemotron', 'reef-coder', 'reef-super', 'reef-super-worker'}
        return owned & set(self.remote(host, ['docker', 'ps', '--format', '{{.Names}}']).splitlines())

    def stop_models(self, hosts):
        for host in hosts:
            names = self.running_models(host)
            if names:
                self.remote(host, ['docker', 'stop', *sorted(names)])
        # Global barrier: do not start ANY Ollama until EVERY reef model is stopped.
        for host in hosts:
            require(not self.running_models(host), f'Reef model containers still running on {host}')

    def assert_ollama_stopped(self, host):
        state = self.remote(host, ['systemctl', 'show', 'ollama.service',
                                   '--property=ActiveState', '--property=MainPID', '--value']).splitlines()
        require(set(state) == {'inactive', '0'}, f'Ollama has not stopped on {host}: {state}')
        self.remote(host, ['python3', '-c',
            'import socket; s=socket.socket(); s.settimeout(2); '
            'r=s.connect_ex(("127.0.0.1",11434)); s.close(); '
            'assert r != 0, "Ollama listener remains on :11434"'])

    def block_ollama(self, host):
        # A persistent unit condition works even for /etc-installed Ollama units,
        # where systemctl mask --runtime can be shadowed. Keep PAIR control live.
        guard = '/etc/systemd/system/ollama.service.d/90-shell-game.conf'
        code = ('from pathlib import Path; p=Path(' + repr(guard) + '); '
                'data=' + repr('[Unit]\n# Owned by Shell Game switcher\nConditionPathExists=!' + guard + '\n') + '; '
                'assert not p.is_symlink(), "Refusing symlink guard"; '
                'assert not p.exists() or p.read_text() == data, "Refusing foreign guard"; '
                'p.parent.mkdir(parents=True,exist_ok=True); p.write_text(data); '
                'assert p.read_text() == data, "Guard verification failed"')
        self.remote(host, ['sudo', '-n', 'python3', '-c', code])
        self.remote(host, ['sudo', '-n', 'systemctl', 'daemon-reload'])
        self.remote(host, ['sudo', '-n', 'systemctl', 'stop', 'ollama.service'])
        self.assert_ollama_stopped(host)
        # Exercise the start gate while GPUs are still owned by PAIR: systemd
        # reports a skipped condition as success, but the service must stay down.
        self.remote(host, ['sudo', '-n', 'systemctl', 'start', 'ollama.service'])
        self.assert_ollama_stopped(host)

    def unblock_ollama(self, host):
        # Do not unmask an administrator's mask or delete other unit overrides.
        guard = '/etc/systemd/system/ollama.service.d/90-shell-game.conf'
        expected = '[Unit]\n# Owned by Shell Game switcher\nConditionPathExists=!' + guard + '\n'
        self.remote(host, ['sudo', '-n', 'python3', '-c',
            'from pathlib import Path; p=Path(' + repr(guard) + '); '
            'assert not p.is_symlink(), "Refusing symlink guard"; '
            'assert not p.exists() or p.read_text() == ' + repr(expected) + ', "Refusing foreign guard"; '
            'p.unlink(missing_ok=True); assert not p.exists(), "Guard removal failed"'])
        self.remote(host, ['sudo', '-n', 'systemctl', 'daemon-reload'])
        self.remote(host, ['sudo', '-n', 'systemctl', 'start', 'ollama.service'])
        state = self.remote(host, ['systemctl', 'show', 'ollama.service', '--property=ActiveState', '--value'])
        require(state == 'active', f'Ollama not active on {host}: {state}')

    def http(self, host, port, path, payload=None, timeout=15):
        args = ['curl', '-4', '--fail-with-body', '--silent', '--show-error',
                '--connect-timeout', '5', '--max-time', str(timeout), '--noproxy', '*',
                f'http://127.0.0.1:{port}{path}']
        if payload is not None:
            args += ['-H', 'Content-Type: application/json', '--data-binary', json.dumps(payload)]
        body = json.loads(self.remote(host, args))
        require(isinstance(body, dict) and not body.get('error'), f'{host}:{port}{path}: {body}')
        return body

    def warm(self, host, port=11434, startup_wait=90, poll_interval=1.0):
        import time
        deadline = time.monotonic() + startup_wait
        while True:
            try:
                body = self.http(host, port, '/api/generate',
                                 {'model': self.model, 'prompt': 'hi', 'stream': False,
                                  'keep_alive': -1, 'options': {'num_predict': 1}}, timeout=180)
                break
            except SwitchError as exc:
                if time.monotonic() >= deadline or not any(
                    msg in str(exc) for msg in ('connect to 127.0.0.1', 'Connection refused', 'Empty reply from server', 'Recv failure')
                ):
                    raise
                time.sleep(poll_interval)
        require(body.get('done') is True and body.get('model') == self.model
                and isinstance(body.get('response'), str), f'No completed inference on {host}: {body}')

    def rpc(self, host, method):
        body = self.http(host, 9900, '/rpc', {'method': method})
        require(not body.get('error') and isinstance(body.get('result'), dict),
                f'Broker RPC failed on {host}: {method}: {body}')
        return body['result']

    def snapshot_membership(self):
        snapshot = {}
        for host in self.pair_nodes:
            identity = self.rpc(host, 'cluster:get-node-id')
            require(identity.get('nodeUuid') and 'clusterId' in identity,
                    f'Missing PAIR identity on {host}')
            snapshot[host] = {key: identity.get(key) for key in ('nodeUuid', 'clusterId', 'certFingerprint')}
        return snapshot

    def verify_membership(self, before):
        require(self.snapshot_membership() == before, 'PAIR identity or membership changed; refusing automatic repair')

    def check_pair_ready(self, before):
        for host, identity in before.items():
            require(self.rpc(host, 'ping').get('pong') is True, f'Broker not ready on {host}')
            discovered = {n['hostUuid']: n for n in self.rpc(host, 'discovery:get-nodes').get('nodes', [])}
            # Detached stage joiners remain detached; require their own model only.
            peers = [other for other in before.values() if other['nodeUuid'] == identity['nodeUuid']
                     or (identity['clusterId'] and other['clusterId'] == identity['clusterId'])]
            for peer in peers:
                node = discovered.get(peer['nodeUuid'], {})
                require(node and self.model in node.get('models', [])
                        and self.model in node.get('loadedByEngine', {}).get('ollama', []),
                        f'PAIR discovery/model readiness missing on {host} for {peer["nodeUuid"]}')
                if peer['nodeUuid'] != identity['nodeUuid']:
                    require(node.get('trusted') is True and node.get('clustered') is True,
                            f'PAIR discovery trust missing on {host} for {peer["nodeUuid"]}')
        proxy = self.rpc(self.control, 'proxy:get-status')
        port = proxy.get('port')
        require(proxy.get('ready') is True and isinstance(port, int) and 0 < port < 65536,
                f'PAIR proxy not ready: {proxy}')
        tags = self.http(self.control, port, '/api/tags')
        require(self.model in {m.get('name') for m in tags.get('models', [])}, 'PAIR proxy missing configured model')
        self.warm(self.control, port)
        require(self.http(self.control, 8800, '/api/state').get('nodes'), 'PAIR dashboard not ready')

    def verify_pair(self, before):
        # Scanner inventories lag model warm-up by several seconds.
        import time
        deadline = time.monotonic() + 120
        while True:
            try:
                self.check_pair_ready(before)
                return
            except (SwitchError, ValueError) as exc:
                if time.monotonic() >= deadline:
                    raise SwitchError(f'PAIR readiness timed out: {exc}') from exc
                time.sleep(2)

    def assert_frontends_stopped(self):
        for port in (int(os.environ.get('FRONTEND_PORT', '4454')), int(os.environ.get('BACKEND_PORT', '8001'))):
            with socket.socket() as connection:
                connection.settimeout(2)
                require(connection.connect_ex(('127.0.0.1', port)) != 0,
                        f'Shell Game is still listening on :{port}; refusing to load PAIR')

    def refresh_pair_telemetry(self):
        import time
        def fresh(host):
            try:
                info = self.http(host, 14318, '/v1/node-info', timeout=5)
                age = info.get('msSince')
                return info.get('telemetryValid') is True and isinstance(age, (int, float)) and 0 <= age <= 5000
            except (SwitchError, ValueError):
                return False
        for host in self.pair_nodes:
            if fresh(host):
                continue
            print(f'Restarting stale PAIR telemetry on {host}', flush=True)
            self.remote(host, ['sudo', '-n', 'systemctl', 'restart', 'pair-daemon'])
            deadline = time.monotonic() + 45
            while not fresh(host):
                require(time.monotonic() < deadline, f'PAIR telemetry remains stale on {host}')
                time.sleep(1)

    def to_pair(self):
        self.preflight()
        before = self.snapshot_membership()
        run(['bash', str(self.root / 'reef'), 'down'], cwd=self.root)
        self.assert_frontends_stopped()
        self.stop_models(self.nodes)
        for host in self.pair_nodes:
            self.unblock_ollama(host)
            self.warm(host)
        self.remote(self.control, ['sudo', '-n', 'systemctl', 'start', 'viz-bridge'])
        self.refresh_pair_telemetry()
        self.verify_membership(before)
        self.verify_pair(before)
        print(f'PAIR ready at http://{self.control}:8800; membership unchanged.')

    def verify_shell_game(self, topology):
        for host in self.nodes:
            self.assert_ollama_stopped(host)
        expected = [(self.head, 8000, 'qwen3.6-35b-a3b'),
                    (self.worker, 8000, 'nemotron-3.5-lightning'),
                    (self.worker, 8010, 'qwen3-coder-30b')]
        if topology in (3, 4):
            expected.append((self.third, 8000, 'nemotron-3.5-super'))
        elif self.third:
            require(not self.running_models(self.third), 'Unused third-node models still running')
        if topology == 4:
            require('reef-super-worker' in self.running_models(self.fourth), 'Expected reef-super-worker on fourth node')
        elif getattr(self, 'fourth', ''):
            require(not self.running_models(self.fourth), 'Unused fourth-node models still running')
        for host, port, model in expected:
            body = self.http(host, port, '/v1/models')
            require(model in {m.get('id') for m in body.get('data', [])},
                    f'Expected model {model} is not served on {host}:{port}')
        port = int(os.environ.get('BACKEND_PORT', '8001'))
        require(self.http(self.head, port, '/health').get('ok') is True, 'Shell Game health is not OK')
        self.remote(self.head, ['curl', '-4', '--fail', '--silent', '--show-error', '--max-time', '10',
                               '--noproxy', '*', f'http://127.0.0.1:{int(os.environ.get("FRONTEND_PORT", "4454"))}/'])

    def to_shell_game(self, topology):
        topology = topology or (4 if self.cfg.get('WORKER3_HOST') else (3 if self.cfg.get('WORKER2_HOST') else 2))
        require(self.worker, 'Shell Game requires a configured worker')
        require(topology not in (3, 4) or self.third, '--three-node / --four-node requires WORKER2_HOST or SAVED_WORKER2_HOST')
        require(topology != 4 or getattr(self, 'fourth', ''), '--four-node requires WORKER3_HOST or SAVED_WORKER3_HOST')
        bundle = self.cfg.get('OFFLINE_BUNDLE', '')
        require(bundle and Path(bundle).is_dir(),
                'Daily restart requires a saved OFFLINE_BUNDLE directory; refusing online installer/downloads')
        self.preflight()
        before = self.snapshot_membership()
        for host in self.nodes:
            self.block_ollama(host)
        if topology == 2 and self.third:
            self.stop_models([self.third])
        if topology in (2, 3) and getattr(self, 'fourth', ''):
            self.stop_models([self.fourth])
        base_env = {k: v for k, v in os.environ.items() if not k.startswith('NEMOCLAW_REEF_')}
        env = {**base_env, 'REEF_HEAD_HOST': self.head, 'REEF_WORKER_HOST': self.worker,
               'REEF_WORKER2_HOST': self.third, 'REEF_WORKER_USER': self.user,
               'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'}
        if getattr(self, 'fourth', ''):
            env['REEF_WORKER3_HOST'] = self.fourth
        if self.cfg.get('HF_CACHE'):
            env['REEF_HF_CACHE'] = self.cfg['HF_CACHE']
        topo_flag = {2: '--two-node', 3: '--three-node', 4: '--four-node'}[topology]
        run(['bash', str(self.root / 'install.sh'), '--yes', '--skip-e2e',
             '--offline', bundle, topo_flag],
            cwd=self.root, env=env)
        self.verify_membership(before)
        self.verify_shell_game(topology)
        print(f'Shell Game ready ({topology} nodes). PAIR membership and sandboxes preserved.')


def main(argv):
    parser = argparse.ArgumentParser(description='Preserve PAIR membership and all demo data while switching GPU ownership.')
    parser.add_argument('mode', nargs='?', default='status', choices=['status', 'pair', 'shell-game', 'reef'])
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--two-node', '--2', action='store_const', const=2, dest='topology')
    group.add_argument('--three-node', '--3', action='store_const', const=3, dest='topology')
    group.add_argument('--four-node', '--4', action='store_const', const=4, dest='topology')
    args = parser.parse_args(argv[1:])
    require(args.mode in ('shell-game', 'reef') or args.topology is None,
            'Topology flags apply only to shell-game; PAIR membership is never changed')
    switch = Switcher(argv[0])
    if args.mode == 'status':
        switch.status()
    elif args.mode == 'pair':
        switch.to_pair()
    else:
        switch.to_shell_game(args.topology)


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except (SwitchError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f'ERROR: {exc}\nSwitch incomplete; no rollback or membership repair was attempted.', file=sys.stderr)
        sys.exit(1)
PY
