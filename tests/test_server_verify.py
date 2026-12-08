"""server_verify.py: the read-only checks of the Windows Server installation, against fakes."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'windows_server_ollama'))
from conftest import REPO, FakeRunner, FakeUserEnv

import envsetup as es
import server_install as si
import server_verify as sv

SERVER = REPO / 'windows_server_ollama'
UNKNOWN_SID = 'S-1-5-21-1-2-3-1184'


def statuses(outcomes: list[es.OutcomeDto]) -> list[str]:
    return [outcome.status for outcome in outcomes]


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def server(tmp_path: Path, runner: FakeRunner) -> si.ServerContext:
    config = es.load_server_config(SERVER / 'install.config.json')
    config['machine_root'] = str(tmp_path / 'root')
    return si.ServerContext(
        repo=SERVER,
        config=config,
        config_file=SERVER / 'install.config.json',
        paths=es.Paths(tmp_path / 'home'),
        log=logging.getLogger('test'),
        runner=runner,
        user_env=FakeUserEnv(),
    )


def nothing(_ctx: si.ServerContext) -> None:
    pass


def test_each_step_check_becomes_one_outcome(server: si.ServerContext) -> None:
    def broken(_ctx: si.ServerContext) -> list[str]:
        raise RuntimeError('cannot read')

    steps = [
        si.Step('directories', lambda _ctx: [], nothing),
        si.Step('python', lambda _ctx: ['install it', 'then check it'], nothing),
        si.Step('ollama', broken, nothing),
    ]
    outcomes = sv.step_outcomes(server, steps)
    assert [(o.status, o.name, o.detail) for o in outcomes] == [
        ('PASS', 'step directories', 'nothing pending'),
        ('FAIL', 'step python', 'install it; then check it'),
        ('FAIL', 'step ollama', 'RuntimeError: cannot read'),
    ]


def test_the_real_steps_report_an_empty_server_without_breaking(
    server: si.ServerContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(es, 'api_version', lambda *_args, **_kwargs: None)
    machine = sv.check_machine_steps(server)
    assert [o.name for o in machine] == [f'step {step.name}' for step in si.MACHINE_STEPS]
    assert 'FAIL' in statuses(machine)
    user = sv.check_user_steps(server)
    assert [o.name for o in user] == ['step local-llm', 'step shell']
    assert statuses(user) == ['FAIL', 'FAIL']
    broken = [o for o in machine + user if 'Error: ' in o.detail]
    assert broken == []


def test_in_scope_reads_the_journal_of_that_scope(server: si.ServerContext) -> None:
    assert sv.in_scope(server, 'machine') is server
    user = sv.in_scope(server, 'user')
    assert user.scope == 'user'
    assert user.journal.path == server.paths.journal
    assert server.journal.path == server.machine.journal


def test_services_must_exist_and_run(server: si.ServerContext, runner: FakeRunner) -> None:
    runner.answer(lambda args: args == ['sc.exe', 'query', si.SERVICE_OLLAMA], 'STATE : 4  RUNNING')
    runner.answer(lambda args: args == ['sc.exe', 'query', si.SERVICE_PROXY], '', es.ERROR_SERVICE_DOES_NOT_EXIST)
    outcomes = sv.check_services_running(server)
    assert [(o.status, o.detail) for o in outcomes] == [
        ('PASS', 'running'),
        ('FAIL', 'the service does not exist'),
    ]
    runner.handlers.clear()
    runner.answer(lambda args: args[:2] == ['sc.exe', 'query'], 'STATE : 1  STOPPED')
    assert [o.detail for o in sv.check_services_running(server)] == ['the service is not running'] * 2


def test_ollama_answers_with_the_pin_on_loopback_only(
    server: si.ServerContext, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(es, 'api_version', lambda *_args, **_kwargs: None)
    assert statuses(sv.check_ollama_api(server)) == ['FAIL']
    pinned = server.config['ollama']['version']
    monkeypatch.setattr(es, 'api_version', lambda *_args, **_kwargs: pinned)
    runner.answer_powershell(lambda script: 'Get-NetTCPConnection' in script, '127.0.0.1\n')
    assert statuses(sv.check_ollama_api(server)) == ['PASS', 'PASS']
    monkeypatch.setattr(es, 'api_version', lambda *_args, **_kwargs: '0.0.1')
    runner.powershell_handlers.clear()
    runner.answer_powershell(lambda script: 'Get-NetTCPConnection' in script, '0.0.0.0\n')
    outcomes = sv.check_ollama_api(server)
    assert statuses(outcomes) == ['FAIL', 'FAIL']
    assert f'pinned {pinned}' in outcomes[0].detail


def test_the_proxy_is_probed_but_never_started(server: si.ServerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(es, 'port_open', lambda _port: False)
    outcomes = sv.check_proxy(server)
    assert statuses(outcomes) == ['FAIL']
    assert si.SERVICE_PROXY in outcomes[0].detail
    monkeypatch.setattr(es, 'port_open', lambda _port: True)

    def probe(url: str) -> es.ProxyProbeDto:
        return (
            es.ProxyProbeDto('denied', '403') if url == es.PROXY_DENIED_PROBE else es.ProxyProbeDto('allowed', '200')
        )

    monkeypatch.setattr(es, 'through_proxy', probe)
    assert statuses(sv.check_proxy(server)) == ['PASS', 'PASS']


def test_service_settings_are_compared_whoever_created_the_service(
    server: si.ServerContext, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.answer(lambda args: args == ['sc.exe', 'query', si.SERVICE_PROXY], '', es.ERROR_SERVICE_DOES_NOT_EXIST)
    monkeypatch.setattr(si, 'differing_settings', lambda _ctx, _service, _settings: ['ObjectName'])
    outcomes = sv.check_service_settings(server)
    assert [(o.status, o.name, o.detail) for o in outcomes] == [
        ('FAIL', f'{si.SERVICE_OLLAMA} settings', 'differ: ObjectName'),
    ]
    monkeypatch.setattr(si, 'differing_settings', lambda _ctx, _service, _settings: [])
    assert statuses(sv.check_service_settings(server)) == ['PASS']


def test_firewall_rules_and_profiles(server: si.ServerContext, runner: FakeRunner) -> None:
    assert statuses(sv.check_firewall_rules(server)) == ['FAIL'] * len(si.firewall_rules(server))
    runner.answer_powershell(
        lambda script: 'Get-NetFirewallProfile' in script, 'Domain|True|True\nPrivate|False|True\nPublic|True|False\n'
    )
    outcomes = sv.check_firewall_profiles(server)
    assert [(o.status, o.detail) for o in outcomes] == [
        ('WARN', 'the Private profile is off: no block rule applies on it'),
        ('FAIL', 'Group Policy ignores local firewall rules on the Public profile; the block rules do nothing'),
    ]
    runner.powershell_handlers.clear()
    runner.answer_powershell(lambda script: 'Get-NetFirewallProfile' in script, 'Domain|True|True\n')
    assert statuses(sv.check_firewall_profiles(server)) == ['PASS']


def test_folders_above_the_root_that_users_can_rename_are_a_warning(
    server: si.ServerContext, runner: FakeRunner, tmp_path: Path
) -> None:
    assert statuses(sv.check_parent_folders(server)) == ['PASS']
    writers = [es.SID_SYSTEM, es.SID_ADMINISTRATORS, si.SID_TRUSTED_INSTALLER, si.SID_CREATOR_OWNER]
    runner.answer_powershell(
        lambda script: 'Get-Acl' in script and es.ps_quote(str(tmp_path)) in script,
        '\n'.join([*writers, es.SID_USERS, UNKNOWN_SID]) + '\n',
    )
    outcomes = sv.check_parent_folders(server)
    assert statuses(outcomes) == ['WARN']
    detail = outcomes[0].detail
    assert detail.startswith(f'{tmp_path} can be renamed by ')
    assert f'BUILTIN\\Users ({es.SID_USERS})' in detail
    assert UNKNOWN_SID in detail
    assert 'section 17' in detail
    assert es.SID_SYSTEM not in detail


def test_journals_and_wrappers(server: si.ServerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    assert statuses(sv.check_machine_journal(server)) == ['SKIP']
    assert statuses(sv.check_user_journal(server)) == ['SKIP']
    wrappers = server.paths.wrappers_bin
    monkeypatch.setattr(es.shutil, 'which', lambda command: str(wrappers / f'{command}.cmd'))
    assert statuses(sv.check_wrappers(server)) == ['PASS', 'PASS']
    server.config['shell']['path_wrappers'] = False
    assert statuses(sv.check_wrappers(server)) == ['SKIP']


def test_scope_selects_the_checks(server: si.ServerContext, monkeypatch: pytest.MonkeyPatch) -> None:
    assert sv.checks_for(None) == [*sv.SHARED_CHECKS, *sv.MACHINE_CHECKS, *sv.USER_CHECKS]
    assert sv.checks_for('machine') == [*sv.SHARED_CHECKS, *sv.MACHINE_CHECKS]
    assert sv.checks_for('user') == [*sv.SHARED_CHECKS, *sv.USER_CHECKS]

    def passing(_ctx: si.ServerContext) -> list[es.OutcomeDto]:
        return [es.OutcomeDto('PASS', 'fine', 'ok')]

    def broken(_ctx: si.ServerContext) -> list[es.OutcomeDto]:
        raise OSError('access denied')

    monkeypatch.setattr(sv, 'SHARED_CHECKS', [passing])
    monkeypatch.setattr(sv, 'MACHINE_CHECKS', [broken])
    monkeypatch.setattr(sv, 'USER_CHECKS', [passing])
    assert sv.run_checks(server, 'user') == 0
    assert sv.run_checks(server, 'machine') == 1


def test_main_defaults_to_the_user_checks_without_elevation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[si.ServerContext, str | None]] = []

    def record(ctx: si.ServerContext, scope: str | None) -> int:
        calls.append((ctx, scope))
        return 0

    monkeypatch.setattr(sv, 'run_checks', record)
    monkeypatch.setattr(es, 'is_admin', lambda: False)
    home = ['--home', str(tmp_path)]
    assert sv.main(home) == 0
    assert calls[-1][1] == 'user'
    assert calls[-1][0].scope == 'user'
    assert sv.main([*home, '--scope', 'machine']) == 0
    assert calls[-1][1] == 'machine'
    monkeypatch.setattr(es, 'is_admin', lambda: True)
    assert sv.main(home) == 0
    assert calls[-1][1] is None
    assert sv.main([*home, '--config', str(tmp_path / 'missing.json')]) == 1
