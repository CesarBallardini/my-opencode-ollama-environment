"""server_install.py: the user steps that the verification tests do not reach, against fakes."""

from __future__ import annotations

import dataclasses
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'windows_server_ollama'))
from conftest import REPO, FakeRunner, FakeUserEnv

import envsetup as es
import server_install as si

if TYPE_CHECKING:
    from envtypes import AclEntryDto

SERVER = REPO / 'windows_server_ollama'
PENDING_ROOTS = 'write confidential-roots.txt from shell.confidential_roots'


@pytest.fixture
def server(tmp_path: Path) -> si.ServerContext:
    config = es.load_server_config(SERVER / 'install.config.json')
    config['machine_root'] = str(tmp_path / 'root')
    return si.ServerContext(
        repo=SERVER,
        config=config,
        config_file=SERVER / 'install.config.json',
        paths=es.Paths(tmp_path / 'home'),
        log=logging.getLogger('test'),
        runner=FakeRunner(),
        user_env=FakeUserEnv(),
        scope='user',
    )


def test_every_drive_root_is_confidential_on_the_server(server: si.ServerContext) -> None:
    roots = server.config['shell']['confidential_roots']
    assert roots == [f'{chr(letter)}:\\' for letter in range(ord('A'), ord('Z') + 1)]


def test_confidential_roots_are_written_once_and_again_only_with_update_templates(server: si.ServerContext) -> None:
    path = server.paths.confidential_roots
    assert PENDING_ROOTS in si.check_local_llm(server)
    si.do_local_llm(server)
    wanted = si.confidential_roots_text(server.config['shell']['confidential_roots']).encode('utf-8')
    assert path.read_bytes() == wanted
    assert si.check_local_llm(server) == []

    path.write_bytes(b'%USERPROFILE%\\YOUR_CONFIDENTIAL_FOLDER\r\n')  # an install from before every drive
    assert si.check_local_llm(server) == []
    server.update_templates = True
    assert PENDING_ROOTS in si.check_local_llm(server)
    si.do_local_llm(server)
    assert path.read_bytes() == wanted
    assert si.check_local_llm(server) == []


# ----------------------------------------------------------------------------- machine_root's own ACL

PREVIOUS_SDDL = 'D:AI(A;OICIID;FA;;;BU)(A;OICIID;FA;;;SY)'


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def machine(server: si.ServerContext, runner: FakeRunner) -> si.ServerContext:
    return dataclasses.replace(server, runner=runner, scope='machine')


def root_grants(root: Path) -> list[str]:
    grants = [f'*{es.SID_SYSTEM}:(OI)(CI)F', f'*{es.SID_ADMINISTRATORS}:(OI)(CI)F']
    return [
        'icacls',
        str(root),
        '/inheritance:r',
        '/grant:r',
        *grants,
        f'*{es.SID_USERS}:RX',
        f'*{es.SID_LOCAL_SERVICE}:RX',
    ]


def writers_of_root(runner: FakeRunner, root: Path, sids: list[str]) -> None:
    """Answer the root's Get-Acl queries: its previous SDDL, and sids as the ones that can change it."""
    runner.answer_powershell(lambda script: 'GetSecurityDescriptorSddlForm' in script, PREVIOUS_SDDL + '\n')
    runner.answer_powershell(
        lambda script: 'Get-Acl' in script and es.ps_quote(str(root)) in script, ''.join(f'{sid}\n' for sid in sids)
    )


def acl_records(ctx: si.ServerContext) -> list[tuple[str, str]]:
    return [(entry['path'], entry['sddl']) for entry in ctx.journal.entries if entry['kind'] == 'acl']


def test_a_new_root_gets_its_own_acl_and_no_acl_record(machine: si.ServerContext, runner: FakeRunner) -> None:
    root = machine.machine.root
    si.do_directories(machine)
    assert root_grants(root) in runner.calls
    assert acl_records(machine) == []
    assert si.check_directories(machine) == []


def test_an_existing_root_others_can_change_is_restricted_and_its_acl_recorded_once(
    machine: si.ServerContext, runner: FakeRunner
) -> None:
    root = machine.machine.root
    root.mkdir()
    writers_of_root(runner, root, [es.SID_SYSTEM, es.SID_ADMINISTRATORS, es.SID_USERS])
    assert si.check_directories(machine)[0] == f'restrict the ACL of {root} (also writable by {es.SID_USERS})'

    si.do_directories(machine)
    assert root_grants(root) in runner.calls
    assert acl_records(machine) == [(str(root), PREVIOUS_SDDL)]
    kinds = [entry['kind'] for entry in machine.journal.entries]
    assert kinds[0] == 'acl'  # before the directories inside, so the uninstaller restores it after them
    assert 'dir-created' in kinds[1:]

    si.do_directories(machine)  # a second run keeps the ACL from before the first one
    assert acl_records(machine) == [(str(root), PREVIOUS_SDDL)]


def test_an_existing_root_only_administrators_can_change_is_left_alone(
    machine: si.ServerContext, runner: FakeRunner
) -> None:
    root = machine.machine.root
    root.mkdir()
    writers_of_root(runner, root, [es.SID_SYSTEM, es.SID_ADMINISTRATORS])
    si.do_directories(machine)
    assert root_grants(root) not in runner.calls
    assert acl_records(machine) == []
    assert si.check_directories(machine) == []


def test_reverting_an_acl_writes_the_recorded_access_part_back(tmp_path: Path, runner: FakeRunner) -> None:
    entry: AclEntryDto = {'kind': 'acl', 'path': str(tmp_path), 'sddl': PREVIOUS_SDDL}
    assert es.revert_acl(entry, runner)
    assert len(runner.scripts) == 1
    assert f"SetSecurityDescriptorSddlForm('{PREVIOUS_SDDL}', 'Access')" in runner.scripts[0]
    assert f"SetAccessControl('{tmp_path}', $s)" in runner.scripts[0]

    gone: AclEntryDto = {'kind': 'acl', 'path': str(tmp_path / 'gone'), 'sddl': PREVIOUS_SDDL}
    assert es.revert_acl(gone, runner)
    assert len(runner.scripts) == 1
