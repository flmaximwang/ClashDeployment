import importlib.util
import multiprocessing
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
METACUBEXD = ROOT / 'deployment' / 'metacubexd'
sys.path.insert(0, str(METACUBEXD))

import metaxd
import metaxdctl


def load_node_dns_fix():
    spec = importlib.util.spec_from_file_location('node_dns_fix', METACUBEXD / 'node-dns-fix.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hold_lock(root, started, release):
    metaxd.ROOT = Path(root)
    with metaxd.config_lock():
        started.set()
        release.wait(10)


def test_config_lock_is_exclusive_across_processes(tmp_path):
    started = multiprocessing.Event()
    release = multiprocessing.Event()
    process = multiprocessing.Process(
        target=hold_lock, args=(str(tmp_path), started, release)
    )
    process.start()
    try:
        assert started.wait(5)
        metaxd.ROOT = tmp_path
        with pytest.raises(RuntimeError, match='等待配置锁'):
            with metaxd.config_lock(timeout=0.2):
                pass
    finally:
        release.set()
        process.join(5)
        assert process.exitcode == 0


def test_atomic_write_keeps_old_file_on_failure(tmp_path, monkeypatch):
    target = tmp_path / 'config.yaml'
    target.write_text('old\n', encoding='utf-8')
    real_replace = metaxd.os.replace

    def fail_replace(src, dst):
        raise OSError('disk full')

    monkeypatch.setattr(metaxd.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='disk full'):
        metaxd.atomic_write(target, 'new\n')
    monkeypatch.setattr(metaxd.os, 'replace', real_replace)
    assert target.read_text(encoding='utf-8') == 'old\n'


def test_sync_rollback_uses_snapshot_and_preserves_original_error(tmp_path, monkeypatch):
    snapshot = {'rules': ['MATCH,DIRECT'], 'rule-providers': {}, 'proxy-groups': [{'name': '选择代理', 'type': 'select'}]}
    expected = {'rules': ['MATCH,DIRECT', 'DOMAIN,a.com,DIRECT'], 'rule-providers': {}, 'proxy-groups': [{'name': '选择代理', 'type': 'select'}]}
    merge_path = tmp_path / 'merge-before-last-sync.yaml'
    state = {'merge': snapshot}
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxd, 'CONFIG_LOCK_NAME', 'config.lock')
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (expected, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda shared: shared)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['merge']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'activate', lambda profile_id: calls.append(('activate', profile_id)))
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {})
    monkeypatch.setattr(metaxd, 'restore', lambda selection: 0)
    monkeypatch.setattr(metaxd, 'save_state', lambda selection: None)
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: None)
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda config: ({'node'}, {'active': 1}))

    def fail_verify(candidate, traffic=True):
        calls.append(('verify', candidate, traffic))
        raise RuntimeError('真正的失败原因')

    monkeypatch.setattr(metaxd, 'verify', fail_verify)

    def write_snapshot(path, content, mode=0o600):
        merge_path.write_text(content, encoding='utf-8')

    monkeypatch.setattr(metaxdctl, 'write', write_snapshot)

    args = SimpleNamespace(repo=None, skip_traffic=True)
    with pytest.raises(RuntimeError, match='真正的失败原因'):
        metaxdctl.sync(args)

    assert state['merge'] == snapshot
    assert merge_path.exists()
    assert [call[0] for call in calls].count('activate') == 2
    assert any(call[0] == 'verify' and call[2] is False for call in calls)


def test_sync_traffic_failure_warns_without_rollback(tmp_path, monkeypatch):
    shared = {'rules': ['MATCH,DIRECT'], 'rule-providers': {}, 'proxy-groups': [{'name': '选择代理', 'type': 'select'}]}
    state = {'merge': {'rules': ['OLD'], 'rule-providers': {}, 'proxy-groups': [{'name': '选择代理', 'type': 'select'}]}}
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda document: document)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: state.__setitem__('merge', doc))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['merge']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'activate', lambda profile_id: calls.append(('activate', profile_id)))
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {})
    monkeypatch.setattr(metaxd, 'restore', lambda selection: 0)
    monkeypatch.setattr(metaxd, 'save_state', lambda selection: None)
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: None)
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda config: ({'node'}, {'active': 1}))
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: {'ok': True})
    monkeypatch.setattr(metaxd, 'verify_traffic', lambda: (_ for _ in ()).throw(RuntimeError('出口超时')))
    monkeypatch.setattr(metaxdctl, 'write', lambda path, content, mode=0o600: path.write_text(content))

    args = SimpleNamespace(repo=None, skip_traffic=False)
    metaxdctl.sync(args)

    assert state['merge'] == shared
    assert calls == [('activate', 'p1')]


def test_sync_preserves_original_error_when_rollback_fails(tmp_path, monkeypatch):
    shared = {'rules': ['MATCH,DIRECT'], 'rule-providers': {}, 'proxy-groups': [{'name': '选择代理', 'type': 'select'}]}
    state = {'merge': {'rules': ['OLD'], 'rule-providers': {}, 'proxy-groups': [{'name': '选择代理', 'type': 'select'}]}}

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda document: document)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: state.__setitem__('merge', doc))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['merge']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'activate', lambda profile_id: None)
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {})
    monkeypatch.setattr(metaxd, 'restore', lambda selection: 0)
    monkeypatch.setattr(metaxd, 'save_state', lambda selection: None)
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: None)
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda config: ({'node'}, {'active': 1}))
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: (_ for _ in ()).throw(RuntimeError('原始错误')))
    monkeypatch.setattr(metaxdctl, 'write', lambda path, content, mode=0o600: path.write_text(content))
    monkeypatch.setattr(metaxdctl, '_rollback', lambda *args: (_ for _ in ()).throw(RuntimeError('回滚也失败')))

    args = SimpleNamespace(repo=None, skip_traffic=True)
    with pytest.raises(RuntimeError, match='原始错误'):
        metaxdctl.sync(args)


def test_restore_if_unchanged_skips_externally_modified_file(tmp_path, monkeypatch):
    module = load_node_dns_fix()
    base = tmp_path / 'merge-base.yaml'
    active = tmp_path / 'active.yaml'
    base.write_text('new-base\n', encoding='utf-8')
    active.write_text('new-active\n', encoding='utf-8')
    monkeypatch.setattr(module, 'log', lambda message: None)

    restored = module.restore_if_unchanged(
        {base: 'old-base\n', active: 'old-active\n'},
        {base: 'new-base\n', active: 'new-active\n'},
    )
    assert restored == {base, active}
    assert base.read_text(encoding='utf-8') == 'old-base\n'
    assert active.read_text(encoding='utf-8') == 'old-active\n'

    base.write_text('new-base\n', encoding='utf-8')
    active.write_text('external-change\n', encoding='utf-8')
    restored = module.restore_if_unchanged(
        {base: 'old-base\n', active: 'old-active\n'},
        {base: 'new-base\n', active: 'new-active\n'},
    )
    assert restored == {base}
    assert active.read_text(encoding='utf-8') == 'external-change\n'


def test_probe_proxy_sends_user_agent_and_skips_direct_group(monkeypatch):
    module = load_node_dns_fix()
    seen = []

    class FakeResponse:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, request, timeout=10):
            seen.append((request.full_url, request.get_header('User-agent')))
            if 'discord.com' in request.full_url:
                return FakeResponse(200)
            return FakeResponse(204)

    monkeypatch.setattr(module.urllib.request, 'build_opener', lambda *args: FakeOpener())
    monkeypatch.setattr(
        module,
        'selector_info',
        lambda group=module.SELECTOR_GROUP: ('自动选择', []) if group == module.SELECTOR_GROUP else ('DIRECT', []),
    )

    healthy, errors = module.probe_proxy()
    assert healthy is True
    assert errors == []
    assert seen == [('https://discord.com/api/v10/gateway', 'curl/8')]


def test_probe_proxy_reports_errors_and_skips_direct_secondary(monkeypatch):
    module = load_node_dns_fix()

    class FakeOpener:
        def open(self, request, timeout=10):
            raise module.urllib.error.HTTPError(request.full_url, 403, 'Forbidden', {}, None)

    monkeypatch.setattr(module.urllib.request, 'build_opener', lambda *args: FakeOpener())
    monkeypatch.setattr(
        module,
        'selector_info',
        lambda group=module.SELECTOR_GROUP: ('自动选择', []) if group == module.SELECTOR_GROUP else ('DIRECT', []),
    )

    healthy, errors = module.probe_proxy()
    assert healthy is False
    assert any('HTTP 403' in item for item in errors)
    assert any('谷歌服务=DIRECT' in item for item in errors)


def test_switch_to_skips_reload_when_ip_unchanged(tmp_path, monkeypatch):
    module = load_node_dns_fix()
    base = tmp_path / 'merge-base.yaml'
    active = tmp_path / 'active.yaml'
    content = f'hosts:\n  "{module.HOST}": 1.2.3.4\nmode: rule\n'
    base.write_text(content, encoding='utf-8')
    active.write_text(content, encoding='utf-8')
    calls = []

    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'BASE', base)
    monkeypatch.setattr(module, 'ACTIVE', active)
    monkeypatch.setattr(module, 'validate', lambda path: calls.append(('validate', path)))
    monkeypatch.setattr(module, 'reload_runtime', lambda: calls.append(('reload',)))
    monkeypatch.setattr(module, 'ensure_non_direct', lambda: False)
    monkeypatch.setattr(module, 'probe_proxy', lambda: (False, ['discord.com: HTTP 403']))
    monkeypatch.setattr(module, 'log', lambda message: calls.append(('log', message)))

    rc = module.switch_to('1.2.3.4')
    assert rc == 1
    assert not any(call[0] in ('validate', 'reload') for call in calls)
    assert any('未重载' in call[1] and 'HTTP 403' in call[1] for call in calls if call[0] == 'log')


def _base_shared():
    return {
        'rules': ['MATCH,DIRECT'],
        'rule-providers': {},
        'proxy-groups': [{'name': '选择代理', 'type': 'select'}],
    }


def test_merge_drift_reports_added_changed_removed_keys():
    expected = {'rules': ['MATCH,DIRECT'], 'dns': {'enable': True}}
    current = {'rules': ['OLD'], 'hosts': {'entry.example.com': '198.51.100.10'}}
    running = {'rules': ['OLD'], 'hosts': {'entry.example.com': '198.51.100.10'}}

    merge_changed, running_drift, removed_keys = metaxdctl.merge_drift(
        expected, current, running
    )

    assert merge_changed is True
    assert removed_keys == ['hosts']
    assert running_drift == ['rules', 'dns', 'hosts']


def test_verify_rejects_non_merge_key_drift(monkeypatch):
    shared = _base_shared()
    actual = {
        'dns': {'enable': True, 'nameserver': ['223.5.5.5']},
        'proxy-providers': {'active': {}},
    } | shared
    candidate = {'dns': {'enable': True, 'nameserver': ['119.29.29.29']}} | shared

    monkeypatch.setattr(metaxd, 'wait_for', lambda *args, **kwargs: None)
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'running_config', lambda: actual)

    with pytest.raises(RuntimeError, match='dns 与期望不一致'):
        metaxd.verify(candidate, traffic=False)


def test_sync_detects_non_merge_key_dns_change(tmp_path, monkeypatch):
    shared = _base_shared()
    old_dns = {'enable': True, 'nameserver': ['223.5.5.5']}
    new_dns = {
        'enable': True,
        'nameserver': ['223.5.5.5'],
        'fake-ip-filter': ['+.entry.example.com'],
        'nameserver-policy': {'+.entry.example.com': 'https://doh.example.com/dns-query'},
    }
    state = {
        'merge': {'dns': old_dns} | shared,
        'running': {'proxy-providers': {'active': {}}, 'dns': old_dns} | shared,
    }
    expected_merge = {'dns': new_dns} | shared
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda doc: expected_merge)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['running']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})

    def fake_activate(profile_id):
        calls.append(('activate', profile_id))
        state['running'] = {'proxy-providers': {'active': {}}} | state['merge']

    monkeypatch.setattr(metaxd, 'activate', fake_activate)
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {'选择代理': '自动选择'})
    monkeypatch.setattr(metaxd, 'restore', lambda selection: calls.append(('restore', selection)) or 1)
    monkeypatch.setattr(metaxd, 'save_state', lambda selection: calls.append(('save_state', selection)))
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: calls.append(('validate', candidate)))
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda config: ({'node'}, {'active': 1}))
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: (calls.append(('verify', candidate, traffic)), {'ok': True})[1])

    metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=True))

    assert state['merge']['dns'] == new_dns
    assert state['running']['dns'] == new_dns
    assert [c[0] for c in calls] == ['validate', 'write', 'activate', 'verify', 'restore', 'save_state']
    validated = next(c[1] for c in calls if c[0] == 'validate')
    assert validated['dns'] == new_dns
    assert 'proxy-providers' in validated
    assert (tmp_path / 'merge-before-last-sync.yaml').exists()


def test_sync_detects_removed_hosts_key_and_drops_from_candidate(tmp_path, monkeypatch):
    shared = _base_shared()
    old_hosts = {'entry.example.com': '198.51.100.10'}
    state = {
        'merge': {'hosts': old_hosts, 'dns': {'enable': True}} | shared,
        'running': {'proxy-providers': {'active': {}}, 'hosts': old_hosts, 'dns': {'enable': True}} | shared,
    }
    expected_merge = {'dns': {'enable': True}} | shared
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda doc: expected_merge)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['running']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})

    def fake_activate(profile_id):
        calls.append(('activate', profile_id))
        state['running'] = {'proxy-providers': {'active': {}}} | state['merge']

    monkeypatch.setattr(metaxd, 'activate', fake_activate)
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {})
    monkeypatch.setattr(metaxd, 'restore', lambda selection: 0)
    monkeypatch.setattr(metaxd, 'save_state', lambda selection: None)
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: calls.append(('validate', candidate)))
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda config: ({'node'}, {'active': 1}))
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: {'ok': True})

    metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=True))

    validated = next(c[1] for c in calls if c[0] == 'validate')
    assert 'hosts' not in validated
    assert 'hosts' not in state['merge']
    assert 'hosts' not in state['running']
    assert ('activate', 'p1') in calls


def test_sync_aligns_merge_without_reload_when_node_dns_fix_updated_running(tmp_path, monkeypatch):
    shared = _base_shared()
    old_hosts = {'entry.example.com': '198.51.100.10'}
    new_hosts = {'entry.example.com': '203.0.113.20'}
    # node-dns-fix.py 已同步更新 merge-base.yaml 与 active.yaml 并热重载，仅控制面 Merge 仍为旧值
    state = {
        'merge': {'hosts': old_hosts, 'dns': {'enable': True}} | shared,
        'running': {'proxy-providers': {'active': {}}, 'hosts': new_hosts, 'dns': {'enable': True}} | shared,
    }
    expected_merge = {'hosts': new_hosts, 'dns': {'enable': True}} | shared
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda doc: expected_merge)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['running']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'activate', lambda profile_id: calls.append(('activate', profile_id)))
    monkeypatch.setattr(metaxd, 'snapshot', lambda: calls.append(('snapshot',)) or {})
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: calls.append(('validate', candidate)))
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: (calls.append(('verify', traffic)), {'ok': True})[1])

    metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=False))

    assert state['merge']['hosts'] == new_hosts
    assert [c[0] for c in calls] == ['validate', 'write', 'verify']

    # 再次 sync 时应完全一致，既不写 Merge 也不重载
    calls.clear()
    metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=False))
    assert [c[0] for c in calls] == ['verify']


def test_sync_reads_merge_base_inside_config_lock(tmp_path, monkeypatch):
    shared = _base_shared()
    expected_merge = {'dns': {'enable': True}} | shared
    events = []

    from contextlib import contextmanager

    @contextmanager
    def fake_lock(*args, **kwargs):
        events.append('lock_enter')
        try:
            yield
        finally:
            events.append('lock_exit')

    def fake_desired(doc):
        events.append('desired_merge')
        return expected_merge

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxd, 'config_lock', fake_lock)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', fake_desired)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(expected_merge))
    monkeypatch.setattr(metaxd, 'running_config', lambda: {'proxy-providers': {'active': {}}} | expected_merge)
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: {'ok': True})

    metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=True))

    assert events.index('lock_enter') < events.index('desired_merge') < events.index('lock_exit')


def test_sync_rolls_back_non_merge_key_when_applied_mismatches(tmp_path, monkeypatch):
    shared = _base_shared()
    old_dns = {'enable': True, 'nameserver': ['223.5.5.5']}
    new_dns = {'enable': True, 'nameserver': ['119.29.29.29']}
    snapshot = {'dns': old_dns} | shared
    expected_merge = {'dns': new_dns} | shared
    state = {
        'merge': snapshot,
        'running': {'proxy-providers': {'active': {}}, 'dns': old_dns} | shared,
    }
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda doc: expected_merge)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['running']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    # 模拟激活后 active.yaml 未反映新 dns，触发回滚
    monkeypatch.setattr(metaxd, 'activate', lambda profile_id: calls.append(('activate', profile_id)))
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {})
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: None)
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: {'ok': True})

    with pytest.raises(RuntimeError, match='重新激活后 dns 与期望不一致'):
        metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=True))

    assert state['merge'] == snapshot
    assert [c[0] for c in calls].count('activate') == 2


def test_sync_align_only_rollback_skips_reactivate(tmp_path, monkeypatch):
    shared = _base_shared()
    old_hosts = {'entry.example.com': '198.51.100.10'}
    new_hosts = {'entry.example.com': '203.0.113.20'}
    snapshot = {'hosts': old_hosts} | shared
    expected_merge = {'hosts': new_hosts} | shared
    state = {
        'merge': snapshot,
        'running': {'proxy-providers': {'active': {}}, 'hosts': new_hosts} | shared,
    }
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda doc: expected_merge)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['running']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})
    monkeypatch.setattr(metaxd, 'activate', lambda profile_id: calls.append(('activate', profile_id)))
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: None)

    def fail_verify(candidate, traffic=True):
        calls.append(('verify', candidate.get('hosts')))
        if candidate.get('hosts') == new_hosts:
            raise RuntimeError('验收失败')
        return {'ok': True}

    monkeypatch.setattr(metaxd, 'verify', fail_verify)

    with pytest.raises(RuntimeError, match='验收失败'):
        metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=True))

    assert state['merge'] == snapshot
    assert not any(c[0] == 'activate' for c in calls)
    assert [c for c in calls if c[0] == 'verify'] == [('verify', new_hosts)]


def test_sync_rolls_back_when_removed_key_remains_after_activate(tmp_path, monkeypatch):
    shared = _base_shared()
    old_hosts = {'entry.example.com': '198.51.100.10'}
    snapshot = {'hosts': old_hosts, 'dns': {'enable': True}} | shared
    expected_merge = {'dns': {'enable': True}} | shared
    state = {
        'merge': snapshot,
        'running': {
            'proxy-providers': {'active': {}},
            'hosts': old_hosts,
            'dns': {'enable': True},
        } | shared,
    }
    calls = []

    monkeypatch.setattr(metaxd, 'ROOT', tmp_path)
    monkeypatch.setattr(metaxdctl, 'fetch_shared', lambda repo: (shared, 'abc123'))
    monkeypatch.setattr(metaxdctl, 'desired_merge', lambda doc: expected_merge)
    monkeypatch.setattr(metaxd, 'load_state', lambda name: {'repo': 'owner/repo'})
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(state['merge']))
    monkeypatch.setattr(metaxd, 'write_merge', lambda doc: (state.__setitem__('merge', doc), calls.append(('write', doc))))
    monkeypatch.setattr(metaxd, 'running_config', lambda: dict(state['running']))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})

    def fake_activate(profile_id):
        calls.append(('activate', profile_id))
        # 模拟内核激活后旧 hosts 仍残留在 active.yaml
        state['running'] = {'proxy-providers': {'active': {}}, 'hosts': old_hosts} | state['merge']

    monkeypatch.setattr(metaxd, 'activate', fake_activate)
    monkeypatch.setattr(metaxd, 'snapshot', lambda: {})
    monkeypatch.setattr(metaxd, 'restore', lambda selection: 0)
    monkeypatch.setattr(metaxd, 'save_state', lambda selection: None)
    monkeypatch.setattr(metaxd, 'validate', lambda candidate: None)
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda config: ({'node'}, {'active': 1}))
    monkeypatch.setattr(metaxd, 'verify', lambda candidate, traffic=True: {'ok': True})

    with pytest.raises(RuntimeError, match='重新激活后 hosts 未按期望移除'):
        metaxdctl.sync(SimpleNamespace(repo=None, skip_traffic=True))

    assert state['merge'] == snapshot
    assert [c[0] for c in calls].count('activate') == 2


def test_status_reports_non_merge_key_drift(monkeypatch, capsys):
    shared = _base_shared()
    merge = {'dns': {'enable': True, 'nameserver': ['223.5.5.5']}} | shared
    running = {'dns': {'enable': True, 'nameserver': ['119.29.29.29']}, 'proxy-providers': {'active': {}}} | shared

    monkeypatch.setattr(
        metaxdctl.subprocess,
        'run',
        lambda *args, **kwargs: SimpleNamespace(stdout='running healthy\n'),
    )
    monkeypatch.setattr(metaxd, 'running_config', lambda: running)
    monkeypatch.setattr(metaxd, 'read_merge', lambda: metaxd.dump_yaml(merge))
    monkeypatch.setattr(metaxd, 'all_outbound_nodes', lambda cfg: ({'node1'}, {'active': 1}))
    monkeypatch.setattr(metaxd, 'active_profile', lambda: {'id': 'p1', 'name': 'active'})

    metaxdctl.status(SimpleNamespace(verify=False))
    report = metaxdctl.json.loads(capsys.readouterr().out)
    assert report['merge_drift'] == ['dns']
    assert 'warning' in report
