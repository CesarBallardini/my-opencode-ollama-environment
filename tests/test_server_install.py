"""server_install.py: the user steps that the verification tests do not reach, against fakes."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'windows_server_ollama'))
from conftest import REPO, FakeRunner, FakeUserEnv

import envsetup as es
import server_install as si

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
