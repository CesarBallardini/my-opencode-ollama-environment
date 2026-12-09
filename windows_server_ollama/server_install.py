"""Install the shared local-LLM environment on a multi-user Windows Server 2022 or later.

Machine scope (``--scope machine``, once per server, from an elevated console): one Ollama and one
set of models for every user, run at boot by NSSM as LocalService; the egress proxy, also a service;
the private OpenCode and Claude Code binaries; the firewall rules; and a copy of this installer for
the users. All of it under machine_root, with an ACL that lets only administrators change it.

User scope (``--scope user``, once per user, no elevation): ~/local-llm with the launchers that use
the machine installation, the private configuration of the two harnesses, the .bashrc aliases and
the wrappers on the user Path.

Every step is idempotent: it checks its target state, acts only when something is pending, and checks
again. Each scope keeps its own journal, which server_uninstall.py reverts.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs

# -I keeps the script's own folder off sys.path: add it, and the shared modules next to it.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'shared'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import envsetup as es
from envtypes import ServerStepName

# The platform folder: this program, its configuration and templates.
HERE = Path(__file__).resolve().parent

if TYPE_CHECKING:
    import logging
    import subprocess  # nosec B404
    from collections.abc import Callable

    from envtypes import CommandRunner, JsonObject, Scope, ServerConfigDto, UserEnvironment

SERVICE_OLLAMA = 'local-llm-ollama'
SERVICE_PROXY = 'local-llm-egress-proxy'
SERVICE_ACCOUNT = r'NT AUTHORITY\LocalService'
# Windows Server 2022; earlier server builds are Windows Server 2019 and older.
WINDOWS_SERVER_2022_BUILD = 20348
# sys.getwindowsversion().product_type of a workstation; 2 and 3 are a domain controller and a server.
PRODUCT_TYPE_WORKSTATION = 1
# GetDriveTypeW: a fixed local disk, the only kind a service starting at boot can rely on.
DRIVE_FIXED = 3
SERVER_START_SECONDS = 120
# The download hosts: GitHub release assets redirect to objects.githubusercontent.com, and the models
# come from registry.ollama.ai.
REACHABILITY_URLS = (
    'https://github.com',
    'https://objects.githubusercontent.com',
    'https://ollama.com',
    'https://registry.ollama.ai',
    'https://downloads.claude.ai',
    'https://nssm.cc',
)
MACHINE_STEP_NAMES: tuple[ServerStepName, ...] = (
    'directories',
    'python',
    'ollama',
    'nssm',
    'binaries',
    'proxy',
    'ollama-config',
    'installer',
    'services',
    'models',
    'firewall',
)
USER_STEP_NAMES: tuple[ServerStepName, ...] = ('local-llm', 'shell')
STEP_NAMES: tuple[ServerStepName, ...] = MACHINE_STEP_NAMES + USER_STEP_NAMES
# What the installer copy for the users leaves out of this folder.
INSTALLER_EXCLUDED = ('logs', '__pycache__')
# The files of the egress proxy, in this folder's machine/ directory.
PROXY_FILES = ('egress_proxy.py', 'egress-denylist.txt')
SID_TRUSTED_INSTALLER = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
# Who may change a folder above machine_root without letting anyone else rename it away.
PARENT_WRITERS = frozenset({es.SID_SYSTEM, es.SID_ADMINISTRATORS, SID_TRUSTED_INSTALLER})
# Who may change machine_root itself (es.protect_root).
ROOT_WRITERS = frozenset({es.SID_SYSTEM, es.SID_ADMINISTRATORS})
# Names for the broad SIDs a report is likely to show.
SID_NAMES = {
    es.SID_USERS: r'BUILTIN\Users',
    'S-1-5-11': r'NT AUTHORITY\Authenticated Users',
    'S-1-1-0': 'Everyone',
}


class PreflightError(Exception):
    """A precondition of the install is not met."""


# ----------------------------------------------------------------------------- locations


@dataclass(frozen=True)
class MachinePaths:
    """Every machine-wide location, under machine_root."""

    root: Path

    @property
    def ollama_dir(self) -> Path:
        """The standalone Ollama: ollama.exe and lib/ollama."""
        return self.root / 'ollama'

    @property
    def ollama_exe(self) -> Path:
        """The Ollama server and command-line binary."""
        return self.ollama_dir / 'ollama.exe'

    @property
    def llama_server_exe(self) -> Path:
        """The inference runner that Ollama starts per model."""
        return self.ollama_dir / 'lib' / 'ollama' / 'llama-server.exe'

    @property
    def nssm_exe(self) -> Path:
        """The service wrapper that runs Ollama and the proxy."""
        return self.root / 'nssm' / 'nssm.exe'

    @property
    def python_dir(self) -> Path:
        """The uv-managed Python that runs the proxy and the user installer."""
        return self.root / 'python'

    def python_exe(self, version: str) -> Path:
        """The Python of version, through the minor-version link uv keeps pointing at the newest patch."""
        arch = 'aarch64' if platform.machine().upper() == 'ARM64' else 'x86_64'
        return self.python_dir / f'cpython-{version}-windows-{arch}-none' / 'python.exe'

    @property
    def bin_dir(self) -> Path:
        """The private harness binaries every user runs."""
        return self.root / 'bin'

    @property
    def opencode_exe(self) -> Path:
        """The pinned OpenCode binary, used only through the proxy."""
        return self.bin_dir / 'opencode.exe'

    @property
    def claude_exe(self) -> Path:
        """The pinned Claude Code binary, used only through the proxy."""
        return self.bin_dir / 'claude.exe'

    @property
    def proxy_dir(self) -> Path:
        """The egress proxy, its deny list and its log."""
        return self.root / 'proxy'

    @property
    def proxy_log(self) -> Path:
        """Where the proxy appends every request: readable and writable by administrators and the service only."""
        return self.proxy_dir / 'egress.log'

    @property
    def data_dir(self) -> Path:
        """What the services write: the Ollama home and models."""
        return self.root / 'data'

    @property
    def ollama_home(self) -> Path:
        """The profile directory the Ollama service runs with (its USERPROFILE)."""
        return self.data_dir / 'ollama'

    @property
    def server_json(self) -> Path:
        """Ollama's server settings file, in the service's ~/.ollama."""
        return self.ollama_home / '.ollama' / 'server.json'

    @property
    def models_dir(self) -> Path:
        """Where the Ollama service keeps model blobs and manifests (OLLAMA_MODELS)."""
        return self.ollama_home / 'models'

    @property
    def logs_dir(self) -> Path:
        """The services' standard output and error."""
        return self.root / 'logs'

    @property
    def installer_dir(self) -> Path:
        """The copy of this installer that each user runs install-user.cmd from."""
        return self.root / 'installer'

    @property
    def state_dir(self) -> Path:
        """The machine journal and the files it replaced."""
        return self.root / 'state'

    @property
    def journal(self) -> Path:
        """The machine journal that server_uninstall.py reverts from."""
        return self.state_dir / es.JOURNAL_FILE_NAME

    @property
    def backups(self) -> Path:
        """Where the machine install moves the files it replaces."""
        return self.state_dir / 'backups'

    @property
    def tmp_dir(self) -> Path:
        """Scratch space of the machine install: downloads until they are verified, and uv's cache."""
        return self.root / 'tmp'

    @property
    def service_tmp_dir(self) -> Path:
        """The Ollama service's TEMP and TMP, so that its scratch files stay under machine_root too."""
        return self.data_dir / 'tmp'

    @property
    def owned_dirs(self) -> dict[Path, OwnedDirDto]:
        """The directories the machine install creates, each with who may read it and who may change it."""
        program = OwnedDirDto(readers=[es.SID_USERS, es.SID_LOCAL_SERVICE], service_writes=False)
        private = OwnedDirDto(readers=[], service_writes=True)
        scratch = OwnedDirDto(readers=[], service_writes=False)
        return {
            self.ollama_dir: program,
            self.nssm_exe.parent: program,
            self.python_dir: program,
            self.bin_dir: program,
            self.proxy_dir: program,
            self.installer_dir: program,
            self.data_dir: private,
            self.service_tmp_dir: private,
            self.logs_dir: private,
            self.tmp_dir: scratch,
        }


@dataclass(frozen=True)
class OwnedDirDto:
    """The ACL of one machine directory: readers besides the administrators, and whether the services write it."""

    readers: list[str]
    service_writes: bool


def allowed_writers(service_writes: bool) -> set[str]:
    """The SIDs that may change a machine directory."""
    writers = {es.SID_SYSTEM, es.SID_ADMINISTRATORS}
    return writers | {es.SID_LOCAL_SERVICE} if service_writes else writers


# ----------------------------------------------------------------------------- context


@dataclass
class ServerContext:
    """Everything a step or a check needs: locations, configuration, log, command runners and options."""

    repo: Path
    config: ServerConfigDto
    config_file: Path
    paths: es.Paths
    log: logging.Logger
    runner: CommandRunner
    user_env: UserEnvironment
    scope: Scope = 'machine'
    dry_run: bool = False
    update_templates: bool = False
    only: set[ServerStepName] = field(default_factory=set[ServerStepName])
    skip: set[ServerStepName] = field(default_factory=set[ServerStepName])
    _journals: dict[Path, es.Journal] = field(default_factory=dict[Path, es.Journal], init=False, repr=False)

    @property
    def machine(self) -> MachinePaths:
        """The machine-wide locations."""
        return MachinePaths(Path(self.config['machine_root']))

    @property
    def journal(self) -> es.Journal:
        """The journal of the current scope, loaded on first use."""
        path = self.machine.journal if self.scope == 'machine' else self.paths.journal
        if path not in self._journals:
            self._journals[path] = es.Journal(path)
        return self._journals[path]

    @property
    def backups(self) -> Path:
        """Where the current scope moves the files it replaces."""
        return self.machine.backups if self.scope == 'machine' else self.paths.journal_backups


@dataclass
class Step:
    """One idempotent unit of work: check lists what is pending, do brings the target state about."""

    name: ServerStepName
    check: Callable[[ServerContext], list[str]]
    do: Callable[[ServerContext], None]


# ----------------------------------------------------------------------------- helpers


def version_of(ctx: ServerContext, exe: Path) -> str | None:
    """The x.y.z version that exe --version prints, or None."""
    completed = ctx.runner.run([str(exe), '--version'], check=False)
    return es.version_in((completed.stdout or '') + (completed.stderr or ''))


def nssm(ctx: ServerContext, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run nssm.exe with args."""
    return ctx.runner.run([str(ctx.machine.nssm_exe), *args], check=check)


def nssm_lines(text: str) -> list[str]:
    """The non-empty lines nssm printed; redirected, it writes UTF-16, which arrives with NUL bytes."""
    return [line.strip() for line in text.replace('\x00', '').replace('﻿', '').splitlines() if line.strip()]


def service_settings(ctx: ServerContext) -> dict[str, dict[str, list[str]]]:
    """Service name -> NSSM parameter -> the values `nssm set` takes, for both services."""
    machine = ctx.machine
    python = machine.python_exe(ctx.config['tools']['python_for_proxy'])
    ollama_env = [
        'OLLAMA_HOST=127.0.0.1:11434',
        f'OLLAMA_MODELS={machine.models_dir}',
        f'USERPROFILE={machine.ollama_home}',
        f'TEMP={machine.service_tmp_dir}',
        f'TMP={machine.service_tmp_dir}',
        *(f'{name}={value}' for name, value in ctx.config['ollama']['service_env'].items()),
    ]
    common = {'ObjectName': [SERVICE_ACCOUNT, ''], 'Start': ['SERVICE_AUTO_START'], 'AppExit': ['Default', 'Restart']}
    return {
        SERVICE_OLLAMA: {
            'Application': [str(machine.ollama_exe)],
            'AppParameters': ['serve'],
            'AppDirectory': [str(machine.ollama_home)],
            'AppEnvironmentExtra': ollama_env,
            'AppStdout': [str(machine.logs_dir / 'ollama.log')],
            'AppStderr': [str(machine.logs_dir / 'ollama.log')],
            'DisplayName': ['local-llm Ollama'],
            **common,
        },
        SERVICE_PROXY: {
            'Application': [str(python)],
            'AppParameters': [f'-I "{machine.proxy_dir / "egress_proxy.py"}" --port {es.PROXY_PORT}'],
            'AppDirectory': [str(machine.proxy_dir)],
            'AppStdout': [str(machine.logs_dir / 'egress-proxy.log')],
            'AppStderr': [str(machine.logs_dir / 'egress-proxy.log')],
            'DisplayName': ['local-llm egress proxy'],
            **common,
        },
    }


def nssm_query(key: str, values: list[str]) -> tuple[list[str], list[str]]:
    """The `nssm get` arguments for a parameter set with values, and the lines it then prints.

    AppExit takes the exit code as a sub-parameter; ObjectName is set with a password, never printed.
    """
    if key == 'AppExit':
        return [key, values[0]], values[1:]
    if key == 'ObjectName':
        return [key], values[:1]
    if key == 'AppEnvironmentExtra':
        return [key], values
    return [key], [' '.join(values)]


def setting_differs(key: str, have: list[str], wanted: list[str]) -> bool:
    """Whether the lines nssm printed for a parameter differ from the wanted ones."""
    if key == 'AppEnvironmentExtra':
        return sorted(have) != sorted(wanted)
    return [line.casefold() for line in have] != [line.casefold() for line in wanted]


def differing_settings(ctx: ServerContext, service: str, settings: dict[str, list[str]]) -> list[str]:
    """The parameters of an existing service whose value differs from settings."""
    differing: list[str] = []
    for key, values in settings.items():
        query, wanted = nssm_query(key, values)
        if setting_differs(key, nssm_lines(nssm(ctx, 'get', service, *query, check=False).stdout), wanted):
            differing.append(key)
    return differing


def ollama_rule_lifted(ctx: ServerContext) -> bool:
    """Disable the rule that blocks ollama.exe when it is enabled; whether it was."""
    rule = es.firewall_rule(ctx.runner, es.RULE_OLLAMA_SERVER)
    if rule is None or rule['enabled'] != 'True':
        return False
    ctx.log.info("  lifting the rule '%s' for the pull", es.RULE_OLLAMA_SERVER)
    es.firewall_set_enabled(ctx.runner, es.RULE_OLLAMA_SERVER, enabled=False)
    return True


def firewall_rules(ctx: ServerContext) -> dict[str, Path]:
    """Display name -> program, for the rules the configuration enables."""
    machine = ctx.machine
    rules: dict[str, Path] = {}
    if ctx.config['firewall']['block_harness_and_runner']:
        rules[es.RULE_OPENCODE] = machine.opencode_exe
        rules[es.RULE_CLAUDE] = machine.claude_exe
        rules[es.RULE_RUNNER] = machine.llama_server_exe
    if ctx.config['firewall']['block_ollama_server']:
        rules[es.RULE_OLLAMA_SERVER] = machine.ollama_exe
    return rules


def required_tags(ctx: ServerContext) -> tuple[list[str], dict[str, str]]:
    """The tags to pull, and tag -> Modelfile to create, optional ones included when enabled."""
    models = ctx.config['models']
    pulls = list(models['pull'])
    creates = dict(models['create'])
    if models['install_optional']:
        pulls += models['optional_pull']
        creates.update(models['optional_create'])
    return pulls, creates


def installer_files(ctx: ServerContext) -> dict[Path, Path]:
    """Destination under machine_root/installer -> source, for the copy the users run."""
    dest_root = ctx.machine.installer_dir
    files: dict[Path, Path] = {}
    for source in sorted(ctx.repo.rglob('*')):
        rel = source.relative_to(ctx.repo)
        if source.is_file() and not any(part in INSTALLER_EXCLUDED for part in rel.parts):
            files[dest_root / ctx.repo.name / rel] = source
    shared = ctx.repo.parent / 'shared'
    for name in ('envsetup.py', 'envtypes.py'):
        files[dest_root / 'shared' / name] = shared / name
    files[dest_root / ctx.repo.name / 'install.config.json'] = ctx.config_file
    return files


def machine_root_text(root: str) -> str:
    """The content of ~/local-llm/machine-root.cmd, with CRLF line ends for cmd."""
    lines = ['@rem Generated by server_install.py: where the machine installation of this server lives.']
    lines.append(f'@set "LOCAL_LLM_ROOT={root}"')
    return '\r\n'.join(lines) + '\r\n'


def confidential_roots_text(roots: list[str]) -> str:
    """The content of confidential-roots.txt for roots, with CRLF line ends for cmd."""
    lines = ['# One confidential directory per line; %VAR% references are expanded; # starts a comment.']
    return '\r\n'.join(lines + list(roots)) + '\r\n'


def confidential_roots_pending(ctx: ServerContext) -> bool:
    """Whether confidential-roots.txt is missing, or differs from the configuration under --update-templates.

    It is written once, so that a user's own list survives a re-run; --update-templates brings the
    configuration's list back.
    """
    path = ctx.paths.confidential_roots
    if not path.exists():
        return True
    wanted = confidential_roots_text(ctx.config['shell']['confidential_roots']).encode('utf-8')
    return ctx.update_templates and path.read_bytes() != wanted


def user_profile_dirs(paths: es.Paths) -> list[Path]:
    """The directories the two harness profiles need in ~/local-llm (the binaries are the machine's)."""
    return [
        paths.local_llm / 'opencode' / 'data',
        paths.local_llm / 'opencode' / 'cache',
        paths.local_llm / 'opencode' / 'state',
        paths.local_llm / 'claude' / 'config',
    ]


def generated_user_files(ctx: ServerContext) -> dict[Path, bytes]:
    """The files the user scope writes from the configuration rather than copies."""
    return {
        ctx.paths.local_llm / 'machine-root.cmd': machine_root_text(ctx.config['machine_root']).encode('utf-8'),
    }


def ensure_user_dir(ctx: ServerContext, path: Path) -> None:
    """Create path under the profile, recording the topmost new directory (a tree inside ~/local-llm)."""
    es.ensure_dir(ctx.journal, path, stop=ctx.paths.home, tree_root=ctx.paths.local_llm)


# ----------------------------------------------------------------------------- machine steps


def check_directories(ctx: ServerContext) -> list[str]:
    """Pending: machine directories to create, and those whose ACL lets anyone else change them."""
    pending: list[str] = []
    root = ctx.machine.root
    if root.is_dir():
        extra = es.acl_writer_sids(ctx.runner, root) - ROOT_WRITERS
        if extra:
            pending.append(f'restrict the ACL of {root} (also writable by {", ".join(sorted(extra))})')
    for path, owned in ctx.machine.owned_dirs.items():
        if not path.is_dir():
            pending.append(f'create {path}')
            continue
        extra = es.acl_writer_sids(ctx.runner, path) - allowed_writers(owned.service_writes)
        if extra:
            pending.append(f'restrict the ACL of {path} (also writable by {", ".join(sorted(extra))})')
    if not ctx.machine.state_dir.is_dir():
        pending.append(f'create {ctx.machine.state_dir}')
    return pending


def do_directories(ctx: ServerContext) -> None:
    """Create machine_root and its directories, each with its own ACL, recording what was created.

    The state directory, which holds the journal itself, is created first and never recorded: the
    uninstaller removes it last, once the journal is empty. Then the root: only administrators may
    change it, or anyone could rename a directory inside it and put their own in its place. A root that
    existed has its previous ACL recorded before any directory inside it, so the uninstaller, which
    works newest first, deletes those directories and then restores it.
    """
    machine = ctx.machine
    top = machine.root
    while not top.parent.exists() and top.parent != top:
        top = top.parent
    root_existed = machine.root.exists()
    machine.state_dir.mkdir(parents=True, exist_ok=True)
    es.protect_dir(ctx.runner, machine.state_dir, [es.SID_SYSTEM, es.SID_ADMINISTRATORS], [])
    if not root_existed:
        es.protect_root(ctx.runner, machine.root)
        if not ctx.journal.covers_path(top):
            ctx.journal.add({'kind': 'dir-created', 'path': str(top), 'tree': False})
    elif es.acl_writer_sids(ctx.runner, machine.root) - ROOT_WRITERS:
        ctx.log.info('  restricting the ACL of %s', machine.root)
        sddl = es.acl_sddl(ctx.runner, machine.root)
        ctx.journal.add_once({'kind': 'acl', 'path': str(machine.root), 'sddl': sddl})
        es.protect_root(ctx.runner, machine.root)
    for path, owned in machine.owned_dirs.items():
        created = not path.is_dir()
        if created:
            path.mkdir(parents=True)
            ctx.journal.add({'kind': 'dir-created', 'path': str(path), 'tree': True})
        if created or es.acl_writer_sids(ctx.runner, path) - allowed_writers(owned.service_writes):
            ctx.log.info('  restricting the ACL of %s', path)
            es.protect_dir(ctx.runner, path, [es.SID_SYSTEM, es.SID_ADMINISTRATORS], owned.readers)
            if owned.service_writes:
                es.grant_modify(ctx.runner, path, es.SID_LOCAL_SERVICE)


def check_python(ctx: ServerContext) -> list[str]:
    """Pending: the shared Python, when it is not under machine_root."""
    version = ctx.config['tools']['python_for_proxy']
    if ctx.machine.python_exe(version).exists():
        return []
    return [f'uv python install {version} --install-dir {ctx.machine.python_dir}']


def do_python(ctx: ServerContext) -> None:
    """Install the shared Python through uv, without registry entries or a bin directory.

    uv's cache goes to the machine's scratch directory, so that nothing lands in the administrator's profile.
    """
    version = ctx.config['tools']['python_for_proxy']
    args = ['uv', 'python', 'install', version, '--install-dir', str(ctx.machine.python_dir)]
    env = {**os.environ, 'UV_CACHE_DIR': str(ctx.machine.tmp_dir / 'uv-cache')}
    ctx.runner.run([*args, '--no-bin', '--no-registry'], stream=True, env=env)


def check_ollama(ctx: ServerContext) -> list[str]:
    """Pending: the standalone Ollama, when absent or of another version than the pin."""
    spec = ctx.config['ollama']
    exe = ctx.machine.ollama_exe
    if not exe.exists():
        return [f'download Ollama {spec["version"]} into {ctx.machine.ollama_dir}']
    version = version_of(ctx, exe)
    if version != spec['version']:
        return [f'replace Ollama {version or "(version unknown)"} by {spec["version"]}']
    return []


def do_ollama(ctx: ServerContext) -> None:
    """Download and verify the zip, stop the service if it runs, and unpack into the Ollama directory.

    The files are unpacked in place rather than moved there, so that they inherit the directory's ACL.
    """
    spec = ctx.config['ollama']
    staging = Path(tempfile.mkdtemp(prefix='my-opencode-ollama-', dir=ctx.machine.tmp_dir))
    try:
        archive = staging / 'ollama-windows-amd64.zip'
        es.download_verified(spec['url'], archive, spec['zip_sha256'], ctx.log)
        if es.service_running(ctx.runner, SERVICE_OLLAMA):
            nssm(ctx, 'stop', SERVICE_OLLAMA, check=False)
        for child in ctx.machine.ollama_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        ctx.log.info('  unpacking into %s', ctx.machine.ollama_dir)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(ctx.machine.ollama_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def check_nssm(ctx: ServerContext) -> list[str]:
    """Pending: the pinned nssm.exe, when absent or different."""
    exe = ctx.machine.nssm_exe
    if exe.exists() and es.sha256_file(exe) == ctx.config['nssm']['exe_sha256']:
        return []
    return [f'download NSSM {ctx.config["nssm"]["version"]} to {exe}']


def do_nssm(ctx: ServerContext) -> None:
    """Download and verify the NSSM zip, then write the 64-bit nssm.exe in place."""
    spec = ctx.config['nssm']
    staging = Path(tempfile.mkdtemp(prefix='my-opencode-ollama-', dir=ctx.machine.tmp_dir))
    try:
        archive = staging / 'nssm.zip'
        es.download_verified(spec['url'], archive, spec['zip_sha256'], ctx.log)
        with zipfile.ZipFile(archive) as bundle:
            payload = bundle.read(spec['exe_in_zip'])
        staged = staging / 'nssm.exe'
        staged.write_bytes(payload)
        if es.sha256_file(staged) != spec['exe_sha256']:
            raise es.IntegrityError('nssm.exe: executable SHA-256 differs from the pinned value')
        ctx.machine.nssm_exe.write_bytes(payload)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def check_binaries(ctx: ServerContext) -> list[str]:
    """Pending: the private harness binaries that are absent or not the pinned ones."""
    machine = ctx.machine
    return [
        f'download {name} {spec["version"]} to {dest}'
        for name, spec, dest in es.pinned_binaries(ctx.config['harness'], machine.opencode_exe, machine.claude_exe)
        if not dest.exists() or es.sha256_file(dest) != spec['exe_sha256']
    ]


def do_binaries(ctx: ServerContext) -> None:
    """Download and verify the pinned binaries, then copy them into place (inheriting the ACL)."""
    machine = ctx.machine
    staging = Path(tempfile.mkdtemp(prefix='my-opencode-ollama-', dir=ctx.machine.tmp_dir))
    try:
        for binary in es.pinned_binaries(ctx.config['harness'], machine.opencode_exe, machine.claude_exe):
            _, spec, dest = binary
            if dest.exists() and es.sha256_file(dest) == spec['exe_sha256']:
                continue
            staged = es.stage_binary(binary, ctx.config['harness'], staging, ctx.log)
            shutil.copyfile(staged, dest)
            ctx.log.info('  installed %s', dest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def check_proxy(ctx: ServerContext) -> list[str]:
    """Pending: the proxy files to copy (differing ones only with --update-templates) and its private log."""
    pending: list[str] = []
    for name in PROXY_FILES:
        dest = ctx.machine.proxy_dir / name
        if not dest.exists():
            pending.append(f'copy {name} to {ctx.machine.proxy_dir}')
        elif es.files_differ(ctx.repo / 'machine' / name, dest):
            if ctx.update_templates:
                pending.append(f'overwrite {dest} (--update-templates)')
            else:
                ctx.log.warning('  WARN %s differs from the repository (left unchanged)', dest)
    log = ctx.machine.proxy_log
    if not log.exists():
        pending.append(f'create {log}, writable by the proxy service only')
    elif es.acl_writer_sids(ctx.runner, log) - allowed_writers(service_writes=True):
        pending.append(f'restrict the ACL of {log}')
    return pending


def do_proxy(ctx: ServerContext) -> None:
    """Copy the proxy files, create its log with a private ACL, and restart the proxy when it changed."""
    changed = False
    for name in PROXY_FILES:
        source, dest = ctx.repo / 'machine' / name, ctx.machine.proxy_dir / name
        if not dest.exists() or (ctx.update_templates and es.files_differ(source, dest)):
            shutil.copyfile(source, dest)
            changed = True
    log = ctx.machine.proxy_log
    log.touch(exist_ok=True)
    es.protect_file(ctx.runner, log, [es.SID_SYSTEM, es.SID_ADMINISTRATORS], [es.SID_LOCAL_SERVICE])
    if changed and es.service_running(ctx.runner, SERVICE_PROXY):
        nssm(ctx, 'restart', SERVICE_PROXY)


def check_ollama_config(ctx: ServerContext) -> list[str]:
    """Pending: the server.json keys that differ from the configuration."""
    current = es.read_json(ctx.machine.server_json) or {}
    return [
        f'set {key}={json.dumps(value)} in {ctx.machine.server_json}'
        for key, value in ctx.config['ollama']['server_json'].items()
        if current.get(key) != value
    ]


def do_ollama_config(ctx: ServerContext) -> None:
    """Merge the configured keys into the service's server.json and restart the service when it runs."""
    current = es.read_json(ctx.machine.server_json) or {}
    merged: JsonObject = {**current, **ctx.config['ollama']['server_json']}
    ctx.machine.server_json.parent.mkdir(parents=True, exist_ok=True)
    ctx.machine.server_json.write_text(json.dumps(merged, indent=2) + '\n', encoding='utf-8')
    if es.service_running(ctx.runner, SERVICE_OLLAMA):
        nssm(ctx, 'restart', SERVICE_OLLAMA)


def check_installer(ctx: ServerContext) -> list[str]:
    """Pending: the files of the user installer copy that are missing or differ."""
    return [
        f'copy {dest.relative_to(ctx.machine.installer_dir).as_posix()}'
        for dest, source in installer_files(ctx).items()
        if not dest.exists() or es.files_differ(source, dest)
    ]


def do_installer(ctx: ServerContext) -> None:
    """Copy this installer, the shared modules and the configuration in use under machine_root/installer."""
    for dest, source in installer_files(ctx).items():
        if not dest.exists() or es.files_differ(source, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)


def check_services(ctx: ServerContext) -> list[str]:
    """Pending: services to create, to reconfigure (only the installer's own) and to start."""
    pending: list[str] = []
    for service, settings in service_settings(ctx).items():
        if not es.service_exists(ctx.runner, service):
            pending.append(f'create the service {service}')
            continue
        differing = differing_settings(ctx, service, settings)
        if differing and ctx.journal.has('service', name=service):
            pending.append(f'set {", ".join(differing)} of the service {service}')
        elif differing:
            ctx.log.warning('  WARN the service %s was not created by this installer; left unchanged', service)
        if not es.service_running(ctx.runner, service):
            pending.append(f'start the service {service}')
    return pending


def do_services(ctx: ServerContext) -> None:
    """Create the missing services, set their parameters, and (re)start them; wait for Ollama to answer."""
    for service, settings in service_settings(ctx).items():
        if not es.service_exists(ctx.runner, service):
            ctx.log.info('  creating the service %s', service)
            nssm(ctx, 'install', service, settings['Application'][0])
            ctx.journal.add_once({'kind': 'service', 'name': service})
            differing = list(settings)
        elif ctx.journal.has('service', name=service):
            differing = differing_settings(ctx, service, settings)
        else:
            differing = []
        for key in differing:
            nssm(ctx, 'set', service, key, *settings[key])
        if not es.service_running(ctx.runner, service):
            nssm(ctx, 'start', service)
        elif differing:
            nssm(ctx, 'restart', service)
    if es.wait_for_api(SERVER_START_SECONDS) is None:
        raise RuntimeError(f'Ollama did not answer on 127.0.0.1:11434 within {SERVER_START_SECONDS} seconds')


def ollama_run(ctx: ServerContext, *args: str, stream: bool = False) -> subprocess.CompletedProcess[str]:
    """Run the machine's ollama.exe with args; raise on a non-zero exit."""
    return ctx.runner.run([str(ctx.machine.ollama_exe), *args], stream=stream)


def check_models(ctx: ServerContext) -> list[str]:
    """Pending: the pulls and creates for tags that `ollama list` does not show."""
    pulls, creates = required_tags(ctx)
    wanted = [*(f'pull {tag}' for tag in pulls), *(f'create {tag}' for tag in creates)]
    if not ctx.machine.ollama_exe.exists() or es.api_version() is None:
        return [f'ollama {action}' for action in wanted]
    present = es.parse_ollama_list(ollama_run(ctx, 'list').stdout)
    missing = set(es.missing_tags([*pulls, *creates], present))
    return [f'ollama {action}' for action in wanted if action.split(' ', 1)[1] in missing]


def do_models(ctx: ServerContext) -> None:
    """Pull the missing base models with the ollama.exe rule lifted, then create the derived tags."""
    pulls, creates = required_tags(ctx)
    present = es.parse_ollama_list(ollama_run(ctx, 'list').stdout)
    missing_pulls = es.missing_tags(pulls, present)
    if missing_pulls:
        lifted = ollama_rule_lifted(ctx)
        try:
            for tag in missing_pulls:
                ctx.log.info('  ollama pull %s', tag)
                ollama_run(ctx, 'pull', tag, stream=True)
                ctx.journal.add_once({'kind': 'model', 'tag': es.normalize_tag(tag)})
        finally:
            if lifted:
                es.firewall_set_enabled(ctx.runner, es.RULE_OLLAMA_SERVER, enabled=True)
    for name, modelfile in creates.items():
        if es.normalize_tag(name) not in present:
            ctx.log.info('  ollama create %s -f %s', name, modelfile)
            ollama_run(ctx, 'create', name, '-f', str(ctx.repo / modelfile), stream=True)
            ctx.journal.add_once({'kind': 'model', 'tag': es.normalize_tag(name)})


def check_firewall(ctx: ServerContext) -> list[str]:
    """Pending: the configured rules that do not exist; a rule that differs is reported, not changed."""
    pending: list[str] = []
    for name, program in firewall_rules(ctx).items():
        rule = es.firewall_rule(ctx.runner, name)
        if rule is None:
            pending.append(f"add the outbound block rule '{name}' for {program}")
        elif not es.rule_matches(rule, program):
            ctx.log.warning(
                "  WARN the rule '%s' exists but differs from the expected one (%s); left unchanged", name, rule
            )
    return pending


def do_firewall(ctx: ServerContext) -> None:
    """Add the configured rules that do not exist, recording each one."""
    for name, program in firewall_rules(ctx).items():
        if es.firewall_rule(ctx.runner, name) is None:
            ctx.log.info("  adding '%s'", name)
            es.firewall_add(ctx.runner, name, program)
            ctx.journal.add_once({'kind': 'firewall-rule', 'name': name})


# ----------------------------------------------------------------------------- user steps


def check_local_llm(ctx: ServerContext) -> list[str]:
    """Pending: templates to copy, profile directories to create, and the generated files."""
    pending = es.templates_pending(ctx.repo, ctx.paths.local_llm, ctx.update_templates, ctx.log)
    pending += [f'create {directory}' for directory in user_profile_dirs(ctx.paths) if not directory.is_dir()]
    if not ctx.paths.claude_json.exists():
        pending.append('write claude/config/.claude.json from the template')
    if confidential_roots_pending(ctx):
        pending.append('write confidential-roots.txt from shell.confidential_roots')
    for path, content in generated_user_files(ctx).items():
        if not path.exists() or path.read_bytes() != content:
            pending.append(f'write {path.name}')
    return pending


def do_local_llm(ctx: ServerContext) -> None:
    """Copy the templates, create the profile directories and write the generated files."""
    es.templates_apply(
        ctx.repo,
        ctx.paths.local_llm,
        update=ctx.update_templates,
        journal=ctx.journal,
        backups=ctx.backups,
        log=ctx.log,
    )
    for directory in user_profile_dirs(ctx.paths):
        ensure_user_dir(ctx, directory)
    if not ctx.paths.claude_json.exists():
        template = ctx.repo / 'local-llm' / 'claude' / 'config' / ('.claude.json' + es.TEMPLATE_SOURCE_SUFFIX)
        es.record_file(ctx.journal, ctx.paths.claude_json, ctx.backups)
        shutil.copy2(template, ctx.paths.claude_json)
    if confidential_roots_pending(ctx):
        es.record_file(ctx.journal, ctx.paths.confidential_roots, ctx.backups)
        text = confidential_roots_text(ctx.config['shell']['confidential_roots'])
        ctx.paths.confidential_roots.write_text(text, encoding='utf-8', newline='')
    for path, content in generated_user_files(ctx).items():
        if not path.exists() or path.read_bytes() != content:
            es.record_file(ctx.journal, path, ctx.backups)
            path.write_bytes(content)


def bashrc_block(ctx: ServerContext) -> str:
    """The alias block this folder ships for ~/.bashrc."""
    return (ctx.repo / 'home' / 'bashrc.local-llm').read_text(encoding='utf-8')


def check_shell(ctx: ServerContext) -> list[str]:
    """Pending: the .bashrc alias block and the wrappers entry at the front of the user Path."""
    shell = ctx.config['shell']
    return es.shell_pending(
        shell, ctx.paths.bashrc, bashrc_block(ctx), ctx.user_env, update=ctx.update_templates, log=ctx.log
    )


def do_shell(ctx: ServerContext) -> None:
    """Write the alias block and prepend the wrappers directory to the user Path."""
    shell = ctx.config['shell']
    es.shell_apply(
        shell, ctx.paths.bashrc, bashrc_block(ctx), ctx.user_env, update=ctx.update_templates, journal=ctx.journal
    )


MACHINE_STEPS = [
    Step('directories', check_directories, do_directories),
    Step('python', check_python, do_python),
    Step('ollama', check_ollama, do_ollama),
    Step('nssm', check_nssm, do_nssm),
    Step('binaries', check_binaries, do_binaries),
    Step('proxy', check_proxy, do_proxy),
    Step('ollama-config', check_ollama_config, do_ollama_config),
    Step('installer', check_installer, do_installer),
    Step('services', check_services, do_services),
    Step('models', check_models, do_models),
    Step('firewall', check_firewall, do_firewall),
]
USER_STEPS = [
    Step('local-llm', check_local_llm, do_local_llm),
    Step('shell', check_shell, do_shell),
]


# ----------------------------------------------------------------------------- preflight


def platform_problems() -> list[str]:
    """Why this machine cannot run the installer: Windows Server 2022 or later, 64-bit."""
    problems: list[str] = []
    product_type = es.windows_product_type()
    if (
        not es.is_windows()
        or product_type == PRODUCT_TYPE_WORKSTATION
        or es.windows_build() < WINDOWS_SERVER_2022_BUILD
    ):
        problems.append(f'Windows Server 2022 (build {WINDOWS_SERVER_2022_BUILD}) or later is required')
    if platform.machine().upper() not in ('AMD64', 'ARM64'):
        problems.append('64-bit Windows is required')
    return problems


def drive_type(path: Path) -> int:  # pragma: no cover  (asks the live system)
    """GetDriveTypeW of the volume holding path."""
    import ctypes  # noqa: PLC0415  (only this live query needs it)

    return int(ctypes.WinDLL('kernel32').GetDriveTypeW(path.anchor))


def foreign_dirs(ctx: ServerContext) -> list[Path]:
    """Machine directories that exist but that the machine journal did not record as created."""
    return [path for path in ctx.machine.owned_dirs if path.exists() and not ctx.journal.covers_path(path)]


def machine_preflight(ctx: ServerContext) -> None:
    """Raise PreflightError with every unmet precondition of the machine scope; warn about the rest."""
    problems = platform_problems()
    machine = ctx.machine
    if not es.is_admin():
        problems.append('the machine scope needs an elevated console (Run as administrator)')
    if not machine.root.is_absolute():
        problems.append(f'machine_root must be an absolute path: {machine.root}')
    elif not Path(machine.root.anchor).exists() or drive_type(machine.root) != DRIVE_FIXED:
        problems.append(f'{machine.root.anchor} is not a fixed local drive; a service starting at boot needs one')
    if HERE.is_relative_to(machine.root):
        problems.append('run the machine scope from a clone of the repository, not from machine_root')
    problems += [
        f'{path} exists but was not created by this installer; move it away first' for path in foreign_dirs(ctx)
    ]
    python = machine.python_exe(ctx.config['tools']['python_for_proxy'])
    if not python.exists() and shutil.which('uv') is None:
        problems.append('uv is not on PATH; install it first (see the README)')
    if not ctx.dry_run and not machine.ollama_exe.exists():
        problems.extend(f'{url} is unreachable' for url in REACHABILITY_URLS if not es.reachable(url))
    problems += disk_problems(ctx)
    for outcome in firewall_profiles_ignoring_local_rules(ctx.runner):
        ctx.log.warning('  WARN %s', outcome.detail)
    for problem in parent_writer_problems(ctx):
        ctx.log.warning('  WARN %s', problem)
    if problems:
        raise PreflightError('\n'.join(problems))
    ctx.log.info('  ok')


def disk_problems(ctx: ServerContext) -> list[str]:
    """Why machine_root's drive is too small for a first install; a later run only warns."""
    root = ctx.machine.root
    anchor = Path(root.anchor)
    if not anchor.exists():
        return []
    needed = ctx.config[
        'minimum_free_gb_with_optional' if ctx.config['models']['install_optional'] else 'minimum_free_gb'
    ]
    free = es.free_gb(anchor)
    if free >= needed:
        return []
    if not ctx.machine.ollama_exe.exists():
        return [f'{free:.0f} GB free on {anchor}; {needed} GB are required']
    ctx.log.warning('  WARN %.0f GB free on %s; the configuration expects %d GB', free, anchor, needed)
    return []


def firewall_profiles_ignoring_local_rules(runner: CommandRunner) -> list[es.OutcomeDto]:
    """Why the effective policy would not apply the local rules.

    A profile that is off is a WARN: no adapter may use it. Group Policy ignoring the local rules on a
    profile is a FAIL: the block rules exist and do nothing.
    """
    out = runner.powershell(
        'Get-NetFirewallProfile -PolicyStore ActiveStore | ForEach-Object { '
        "'{0}|{1}|{2}' -f $_.Name, $_.Enabled, $_.AllowLocalFirewallRules }"
    )
    problems: list[es.OutcomeDto] = []
    for line in out.splitlines():
        if line.count('|') != 2:  # noqa: PLR2004  (three fields)
            continue
        name, enabled, local_rules = (part.strip() for part in line.split('|'))
        if enabled == 'False':
            problems.append(
                es.OutcomeDto('WARN', 'firewall profile', f'the {name} profile is off: no block rule applies on it')
            )
        if local_rules == 'False':
            detail = f'Group Policy ignores local firewall rules on the {name} profile; the block rules do nothing'
            problems.append(es.OutcomeDto('FAIL', 'firewall profile', detail))
    return problems


def parent_writer_problems(ctx: ServerContext) -> list[str]:
    """The folders above machine_root, the drive included, that anyone besides PARENT_WRITERS can change.

    Whoever can rename one of them can rebuild the path with programs of their own, which the services
    then run for every user; the ACL inside the root cannot prevent it (docs/host-manual-install.md,
    section 17).
    """
    problems: list[str] = []
    for parent in ctx.machine.root.parents:
        if not parent.exists():
            continue
        extra = sorted(es.acl_writer_sids(ctx.runner, parent) - PARENT_WRITERS)
        if extra:
            who = ', '.join(f'{SID_NAMES[sid]} ({sid})' if sid in SID_NAMES else sid for sid in extra)
            problems.append(f'{parent} can be renamed by {who}: see section 17 of docs/host-manual-install.md')
    return problems


def user_preflight(ctx: ServerContext) -> None:
    """Raise PreflightError when the machine installation this user scope needs is missing."""
    problems: list[str] = []
    machine = ctx.machine
    missing = [path for path in (machine.opencode_exe, machine.claude_exe) if not path.exists()]
    if missing:
        names = ', '.join(map(str, missing))
        problems.append(
            f'the machine installation is missing ({names}); an administrator runs install-machine.cmd first'
        )
    user = os.environ.get('USERNAME', '')
    console = es.console_user()
    if console and user.lower() != console.lower():
        problems.append(f'run as the session user: this process runs as {user} but the session belongs to {console}')
    if problems:
        raise PreflightError('\n'.join(problems))
    if not es.port_open(es.PROXY_PORT):
        ctx.log.warning(
            '  WARN the shared egress proxy does not answer on 127.0.0.1:%d; tell an administrator', es.PROXY_PORT
        )
    ctx.log.info('  ok')


# ----------------------------------------------------------------------------- orchestration


def selected(ctx: ServerContext, name: ServerStepName) -> bool:
    """Whether --only/--skip select the step called name."""
    if ctx.only and name not in ctx.only:
        return False
    return name not in ctx.skip


def run_step(ctx: ServerContext, step: Step) -> None:
    """Check, act unless dry-run, then check again: the step must report nothing pending."""
    ctx.log.info('[%s]', step.name)
    pending = step.check(ctx)
    if not pending:
        ctx.log.info('  already done')
        return
    for action in pending:
        ctx.log.info('  pending: %s', action)
    if ctx.dry_run:
        ctx.log.info('  dry run: no change')
        return
    step.do(ctx)
    remaining = step.check(ctx)
    if remaining:
        raise RuntimeError(f'step {step.name}: still pending after execution: {remaining}')
    ctx.log.info('  done')


def run_scope(ctx: ServerContext) -> None:
    """Preflight, then every selected step of the context's scope, in order."""
    ctx.log.info('[preflight]')
    if ctx.scope == 'machine':
        machine_preflight(ctx)
        steps = MACHINE_STEPS
    else:
        user_preflight(ctx)
        steps = USER_STEPS
    for step in steps:
        if selected(ctx, step.name):
            run_step(ctx, step)
        else:
            ctx.log.info('[%s] skipped', step.name)


class ServerInstallArgsDto(argparse.Namespace):
    """The parsed command line of server_install.py."""

    scope: Scope
    config: Path
    home: Path
    dry_run: bool
    only: str
    skip: str
    update_templates: bool
    log_file: Path | None


def build_parser() -> argparse.ArgumentParser:
    """The command line of server_install.py."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--scope', choices=('machine', 'user'), required=True)
    parser.add_argument('--config', type=Path, default=HERE / 'install.config.json')
    parser.add_argument('--home', type=Path, default=Path(os.environ.get('USERPROFILE', Path.home())))
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--only', default='', help='comma-separated step names: ' + ', '.join(STEP_NAMES))
    parser.add_argument('--skip', default='', help='comma-separated step names')
    parser.add_argument('--update-templates', action='store_true')
    parser.add_argument('--log-file', type=Path)
    return parser


def is_step_name(name: str) -> TypeIs[ServerStepName]:
    """Whether name is one of the steps."""
    return name in STEP_NAMES


def parse_names(value: str) -> set[ServerStepName]:
    """The step names in a comma-separated list; unknown names raise ConfigError."""
    names = {name.strip() for name in value.split(',') if name.strip()}
    unknown = sorted(name for name in names if not is_step_name(name))
    if unknown:
        raise es.ConfigError(f'unknown step name(s): {unknown}')
    return {name for name in names if is_step_name(name)}


def default_log_file(scope: Scope, paths: es.Paths) -> Path:
    """The machine scope logs next to the clone it runs from; a user, who cannot write there, in the profile."""
    name = f'install-{scope}-{es.started_datetime_local_as_str()}.log'
    return HERE / 'logs' / name if scope == 'machine' else paths.state_dir / 'logs' / name


def build_context(args: ServerInstallArgsDto, log: logging.Logger) -> ServerContext:
    """The context for the parsed command line."""
    return ServerContext(
        repo=HERE,
        config=es.load_server_config(args.config),
        config_file=args.config,
        paths=es.Paths(args.home),
        log=log,
        runner=es.Runner(log),
        user_env=es.UserEnv(),
        scope=args.scope,
        dry_run=args.dry_run,
        update_templates=args.update_templates,
        only=parse_names(args.only),
        skip=parse_names(args.skip),
    )


def main(argv: list[str] | None = None) -> int:
    """Run the selected scope; 0 on success, 1 on any error (details in the log file)."""
    import server_verify  # noqa: PLC0415  (server_verify imports this module)

    args = build_parser().parse_args(argv, namespace=ServerInstallArgsDto())
    log_file = args.log_file or default_log_file(args.scope, es.Paths(args.home))
    log = es.setup_logging(log_file)
    try:
        ctx = build_context(args, log)
        log.info('server_install.py scope=%s dry_run=%s log=%s', args.scope, args.dry_run, log_file)
        run_scope(ctx)
        if ctx.dry_run:
            log.info('dry run finished; verify.cmd not run')
            return 0
        log.info('[verify]')
        return server_verify.run_checks(ctx, args.scope)
    except (es.ConfigError, PreflightError, es.CommandError, es.IntegrityError, RuntimeError, OSError) as exc:
        log.error('ERROR %s', exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
