"""Safety regressions: all subprocess probes are fixtures, never hardware writes."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/cluster/setup-cluster.sh'
VENDOR = SCRIPT.with_name('detect_and_configure_cluster_networking.py')
spec = importlib.util.spec_from_file_location('fabric', VENDOR)
fabric = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fabric)


class CheckSafety(unittest.TestCase):
    def test_missing_fabric_fails_and_ssh_does_not_write_known_hosts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            log = path / 'calls'
            ssh = path / 'ssh'
            ssh.write_text('#!/usr/bin/env python3\nimport json,os,sys\n'
                           'with open(os.environ["CALL_LOG"],"a") as f: f.write(json.dumps(sys.argv)+"\\n")\n'
                           'print(json.dumps({"identity": sys.argv[-2], "addresses": [], "routes": [], "links": {}}))\n')
            ssh.chmod(0o700)
            env = dict(os.environ, PATH=directory + os.pathsep + os.environ['PATH'], CALL_LOG=str(log))
            result = subprocess.run(['bash', str(SCRIPT), '--check', 'user@127.0.0.2', 'user@127.0.0.3'],
                                    env=env, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            calls = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertTrue(calls)
            for call in calls:
                self.assertIn('StrictHostKeyChecking=yes', call)
                self.assertIn('UpdateHostKeys=no', call)
                self.assertNotIn('accept-new', ' '.join(call))
                self.assertNotIn('sudo', call[-1])
                self.assertNotIn('scp', call[0])


def snapshot(identity, addresses):
    interfaces = []
    for iface, cidr in addresses:
        address = __import__('ipaddress').ip_interface(cidr)
        interfaces.append({'ifname': iface, 'addr_info': [{'family': 'inet', 'local': str(address.ip), 'prefixlen': address.network.prefixlen}]})
    return {'identity': identity, 'addresses': interfaces, 'routes': [],
            'links': {iface: {'carrier': 1, 'speed': 200000, 'mac': '00:00:00:00:00:01'} for iface, _ in addresses}}


def ring():
    names = fabric.ALL_INTERFACES
    return [snapshot('a', [(names[0], '192.168.10.1/24'), (names[1], '192.168.11.1/24'), (names[2], '192.168.12.1/24'), (names[3], '192.168.13.1/24')]),
            snapshot('b', [(names[0], '192.168.10.2/24'), (names[1], '192.168.11.2/24'), (names[2], '192.168.14.1/24'), (names[3], '192.168.15.1/24')]),
            snapshot('c', [(names[0], '192.168.12.2/24'), (names[1], '192.168.13.2/24'), (names[2], '192.168.14.2/24'), (names[3], '192.168.15.2/24')])]


class ExistingFabric(unittest.TestCase):
    def test_existing_ring_and_application_subset_are_distinct(self):
        self.assertTrue(hasattr(fabric, 'verify_existing'), 'strict fabric verifier missing')
        probes = []
        self.assertEqual(fabric.verify_existing(ring(), lambda *x: probes.append(x)), 'ring3')
        self.assertEqual(len(probes), 12)
        probes.clear()
        self.assertEqual(fabric.verify_existing(ring()[:2], lambda *x: probes.append(x)), 'existing-subset')
        self.assertEqual(len(probes), 4)

    def test_bad_fabric_is_not_healthy(self):
        self.assertTrue(hasattr(fabric, 'verify_existing'), 'strict fabric verifier missing')
        for mutation in ('duplicate', 'linkdown', 'slow', 'disjoint', 'management'):
            nodes = ring()
            if mutation == 'duplicate': nodes[1]['identity'] = nodes[0]['identity']
            if mutation == 'linkdown': next(iter(nodes[0]['links'].values()))['carrier'] = 0
            if mutation == 'slow': next(iter(nodes[0]['links'].values()))['speed'] = 1000
            if mutation == 'disjoint': nodes[1]['addresses'].pop(0)
            if mutation == 'management': nodes[0]['addresses'].append({'ifname': 'enP7s7', 'addr_info': [{'family': 'inet', 'local': '192.168.1.159', 'prefixlen': 16}]})
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                fabric.verify_existing(nodes, lambda *x: None)

    def test_bound_route_must_use_fabric_not_lan(self):
        self.assertTrue(hasattr(fabric, 'probe_link'), 'bound route verifier missing')
        with patch.object(fabric, 'ssh_read', return_value='[{"dev":"enP7s7"}]'):
            with self.assertRaises(ValueError):
                fabric.probe_link('node', 'enp1s0f0np0', '192.168.10.1', '192.168.10.2')

    def test_direct_multi_interface_route_probe_is_explicitly_bound(self):
        with patch.object(fabric, 'ssh_read', side_effect=['[{"dev":"enp1s0f0np0"}]', '']) as read:
            fabric.probe_link('node', 'enp1s0f0np0', '192.168.10.1', '192.168.10.3')
        self.assertIn('oif enp1s0f0np0', read.call_args_list[0].args[1])

    def test_dns_and_actual_management_prefix_overlap(self):
        self.assertTrue(hasattr(fabric, 'check_nonoverlap'), 'subnet overlap checker missing')
        nodes = ring()
        with self.assertRaises(ValueError):
            fabric.check_nonoverlap(['192.168.10.0/24'], nodes, ['192.168.10.55'])
        nodes[0]['addresses'].append({'ifname':'eth0', 'addr_info':[{'family':'inet','local':'192.168.1.2','prefixlen':16}]})
        with self.assertRaises(ValueError):
            fabric.check_nonoverlap(['192.168.10.0/24'], nodes, ['192.168.1.2'])


class StagedDiscovery(unittest.TestCase):
    def reports(self, count=3):
        reports = []
        for i in range(count):
            report = snapshot(str(i), [])
            report['machine_id'] = f'02:00:00:00:0{i}:00'
            report['links'] = {iface: {'carrier':1, 'speed':200000,
                              'mac':f'02:00:00:00:0{i}:{j:02x}'}
                              for j, iface in enumerate(fabric.ALL_INTERFACES)}
            report['machine_id'] = min(report['links'][f]['mac'] for f in fabric.DISCOVERY_INTERFACES)
            report['neighbors'] = {}
            reports.append(report)
        for i, report in enumerate(reports):
            others = [n for n in range(count) if n != i]
            for j, peer in enumerate(others):
                iface = fabric.DISCOVERY_INTERFACES[j]
                peer_others = [n for n in range(count) if n != peer]
                peer_iface = fabric.DISCOVERY_INTERFACES[peer_others.index(i)]
                report['neighbors'][iface] = [[reports[peer]['machine_id'], reports[peer]['links'][peer_iface]['mac']]]
            for iface in set(fabric.DISCOVERY_INTERFACES) - set(report['neighbors']):
                for mapped in fabric.DISCOVERY_TO_CONFIG_IFACES[iface]:
                    report['links'][mapped]['carrier'] = 0
        return reports

    def test_stage_uses_reciprocal_vendor_discovery_not_guessing(self):
        self.assertTrue(hasattr(fabric, 'plan_fabric'), 'strict staging missing')
        reports = self.reports()
        plans = fabric.plan_fabric(reports, 'ring3', 10)
        self.assertEqual([len(p['addresses']) for p in plans], [4, 4, 4])
        self.assertEqual(len({ip.split('.')[2] for p in plans for ip in p['addresses'].values()}), 6)
        direct = fabric.plan_fabric(self.reports(2), 'direct2', 20)
        self.assertEqual([len(p['addresses']) for p in direct], [2, 2])
        self.assertTrue(all(ip.startswith('192.168.20.') for p in direct for ip in p['addresses'].values()))

    def test_unknown_missing_and_nonreciprocal_peers_fail_closed(self):
        self.assertTrue(hasattr(fabric, 'plan_fabric'), 'strict staging missing')
        for variant in ('unknown', 'missing', 'asymmetric', 'subset', 'wrongcount', 'overlap'):
            reports = self.reports()
            if variant == 'unknown': reports[0]['neighbors'][fabric.DISCOVERY_INTERFACES[0]][0][0] = 'unknown'
            if variant == 'missing': reports[0]['neighbors'].clear()
            if variant == 'asymmetric': reports[0]['neighbors'][fabric.DISCOVERY_INTERFACES[0]][0][1] = '00:00:00:00:00:00'
            if variant == 'subset': reports = reports[:2]
            if variant == 'overlap': reports[0]['addresses'] = [{'ifname':'eth0','addr_info':[{'family':'inet','local':'192.168.1.2','prefixlen':16}]}]
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                fabric.plan_fabric(reports, 'direct2' if variant in ('subset', 'wrongcount') else 'ring3', 10)

    def test_live_but_unreported_cable_blocks_direct_plan(self):
        reports = self.reports(2)
        # A silent third node must not let a ring masquerade as direct2.
        reports[0]['links'][fabric.DISCOVERY_INTERFACES[1]]['carrier'] = 1
        self.assertTrue(hasattr(fabric, 'plan_fabric'))
        with self.assertRaisesRegex(ValueError, 'active|discovery'):
            fabric.plan_fabric(reports, 'direct2', 10)

    def test_netplan_only_configures_selected_interfaces(self):
        yaml = fabric.build_netplan_yaml({'enp1s0f0np0': '192.168.10.1/24'})
        self.assertNotIn('enp1s0f1np1:', yaml)
        self.assertNotIn('enP7s7', yaml)


class TransactionSafety(unittest.TestCase):
    def test_inactive_autoconnect_profiles_are_not_ignored(self):
        self.assertTrue(hasattr(fabric, 'validate_nm_profile'), 'inactive NM profile guard missing')
        fabric.validate_nm_profile({'connection.type':'802-3-ethernet','connection.interface-name':'enP7s7','connection.autoconnect':'yes'}, ['enp1s0f0np0'], {})
        for profile in (
            {'connection.type':'802-3-ethernet','connection.interface-name':'enp1s0f0np0','connection.autoconnect':'yes'},
            {'connection.type':'802-3-ethernet','connection.interface-name':'','connection.autoconnect':'yes'},
        ):
            with self.assertRaises(ValueError):
                fabric.validate_nm_profile(profile, ['enp1s0f0np0'], {})

    def test_management_override_is_never_deleted(self):
        self.assertTrue(hasattr(fabric, 'validate_netplan_scope'), 'netplan scope guard missing')
        management = {'network': {'version':2, 'ethernets': {'enP7s7': {'dhcp4':True}}}}
        fabric.validate_netplan_scope(management, ['enp1s0f0np0'], {})
        for existing in (
            {'network': {'ethernets': {'enp1s0f0np0': {'dhcp4':True}}}},
            {'network': {'ethernets': {'nic': {'match': {'name':'en*'}}}}},
            {'network': {'bonds': {'bond0': {'interfaces':['enp1s0f0np0']}}}},
        ):
            with self.assertRaises(ValueError):
                fabric.validate_netplan_scope(existing, ['enp1s0f0np0'], {})

    def test_matching_content_created_by_someone_else_is_not_rolled_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'etc/netplan').mkdir(parents=True)
            plan = {'identity':'a','addresses':{'enp1s0f0np0':'192.168.10.1/24'}}
            target = root / 'etc/netplan' / fabric.MANAGED_FILE
            def run(args, **kwargs):
                if args[0] == 'systemctl':
                    target.write_text(fabric.build_netplan_yaml(plan['addresses']))
                return subprocess.CompletedProcess(args, 0, '')
            with self.assertRaises((ValueError, FileExistsError)):
                fabric.apply_transaction(plan, root=root, runner=run)
            self.assertTrue(target.exists(), 'must not delete a concurrent administrator file')

    def test_partial_write_failure_never_leaves_partial_netplan(self):
        self.assertTrue(hasattr(fabric, 'apply_transaction'))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'etc/netplan').mkdir(parents=True)
            runner = lambda args, **kwargs: subprocess.CompletedProcess(args, 0, '')
            from contextlib import contextmanager
            real_fdopen = os.fdopen
            @contextmanager
            def interrupted_write(fd, mode):
                with real_fdopen(fd, mode) as stream:
                    class PartialWriter:
                        def write(self, text):
                            stream.write(text[:10])
                            stream.flush()
                            raise OSError('disk full')
                    yield PartialWriter()
            with patch.object(fabric.os, 'fdopen', side_effect=interrupted_write):
                with self.assertRaises(OSError):
                    fabric.apply_transaction({'identity':'a','addresses':{'enp1s0f0np0':'192.168.10.1/24'}}, root=root, runner=runner)
            self.assertFalse((root / 'etc/netplan' / fabric.MANAGED_FILE).exists())

    def test_backup_and_timer_precede_any_configuration_change(self):
        self.assertTrue(hasattr(fabric, 'apply_transaction'), 'timed transaction missing')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            netplan = root / 'etc/netplan'
            netplan.mkdir(parents=True)
            management = netplan / '90-NM-management.yaml'
            management.write_text('keep me exactly\n')
            calls = []
            def run(args, **kwargs):
                calls.append(args)
                if args[0] == 'systemd-run':
                    self.assertEqual(management.read_text(), 'keep me exactly\n')
                    self.assertFalse((netplan / fabric.MANAGED_FILE).exists())
                    self.assertTrue(list((root / 'var/lib/shell-game/fabric').glob('*/netplan/90-NM-management.yaml')))
                return subprocess.CompletedProcess(args, 0, '')
            plan = {'identity':'a', 'addresses': {'enp1s0f0np0':'192.168.10.1/24'}}
            txid = fabric.apply_transaction(plan, root=root, runner=run)
            self.assertEqual(management.read_text(), 'keep me exactly\n')
            self.assertTrue((netplan / fabric.MANAGED_FILE).exists())
            self.assertLess(next(i for i,c in enumerate(calls) if c[0]=='systemd-run'),
                            next(i for i,c in enumerate(calls) if c[:2]==['netplan','apply']))
            fabric.rollback_transaction(txid, root=root, runner=run)
            self.assertFalse((netplan / fabric.MANAGED_FILE).exists())
            self.assertEqual(management.read_text(), 'keep me exactly\n')

    def test_failed_timer_or_apply_never_leaves_config(self):
        self.assertTrue(hasattr(fabric, 'apply_transaction'), 'timed transaction missing')
        for failure in ('systemd-run', 'apply'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'etc/netplan').mkdir(parents=True)
                def run(args, **kwargs):
                    if args[0] == failure or args[:2] == ['netplan', failure]:
                        raise subprocess.CalledProcessError(1, args)
                    return subprocess.CompletedProcess(args, 0, '')
                with self.assertRaises(subprocess.CalledProcessError):
                    fabric.apply_transaction({'identity':'a', 'addresses': {'enp1s0f0np0':'192.168.10.1/24'}}, root=root, runner=run)
                self.assertFalse((root / 'etc/netplan' / fabric.MANAGED_FILE).exists())


class CommandWorkflow(unittest.TestCase):
    def test_admin_commands_are_explicit_and_default_never_applies(self):
        result = subprocess.run(['python3', str(VENDOR), '--help'], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for flag in ('--discover', '--local-apply', '--confirm', '--rollback'):
            self.assertIn(flag, result.stdout)
        result = subprocess.run(['bash', str(SCRIPT), '--help'], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0)
        for flag in ('--stage', '--reports', '--topology', '--lan-only'):
            self.assertIn(flag, result.stdout)

    def test_check_and_stage_are_mutually_exclusive(self):
        result = subprocess.run(['bash', str(SCRIPT), '--check', '--stage', 'unused', 'a', 'b'], text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not allowed', result.stderr)

    def test_complete_staging_writes_plans_without_touching_network(self):
        reports = StagedDiscovery().reports()
        import copy
        import time
        for report in reports:
            report['collected_at'] = time.time()
        nodes = copy.deepcopy(reports)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            reports_dir = base / 'reports'
            reports_dir.mkdir()
            for index, report in enumerate(reports):
                (reports_dir / f'{index}.json').write_text(json.dumps(report))
            with patch.object(fabric.subprocess, 'run', side_effect=AssertionError('staging must not run mutations')):
                fabric.stage_cluster(nodes, {'10.1.1.2'}, reports_dir, base / 'staged', 'ring3', 10)
            self.assertEqual(len(list((base / 'staged').glob('*.yaml'))), 3)
            nodes[0]['addresses'] = ring()[0]['addresses']
            with self.assertRaisesRegex(ValueError, 'Existing fabric'):
                fabric.stage_cluster(nodes, {'10.1.1.2'}, reports_dir, base / 'other', 'ring3', 10)


if __name__ == '__main__':
    unittest.main()
