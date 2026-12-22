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
