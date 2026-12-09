"""Shared code for the programs of every platform folder (install.py, verify.py, uninstall.py, ...).

Windows only, standard library only. The entry scripts run through
``uv run --no-project --python 3.14 python -I <script>``; because ``-I`` keeps the script
directory off ``sys.path``, each entry script inserts its own directory and the ``shared``
directory next to it before importing this module.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import hashlib
import http
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess  # nosec B404
import sys
import time
import urllib.error
import urllib.request
import winreg
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import UnionType
from typing import TYPE_CHECKING, Generic, TypeVar, cast

from envtypes import CommandRunner, HarnessBinaryDto, ProxyProbeDto, StepName, UserEnvironment

if TYPE_CHECKING:
    from collections.abc import Callable

    from envtypes import (
        AclEntryDto,
        AppSettingsState,
        BashrcBlockEntryDto,
        BlockState,
        DirCreatedEntryDto,
        FileEntryDto,
        FirewallRuleDto,
        HarnessConfigDto,
        InstallConfigDto,
        JournalDocumentDto,
        JournalEntryDto,
        JournalKind,
        JsonObject,
        JsonScalar,
        JsonValue,
        OutcomeStatus,
        ServerConfigDto,
        ShellConfigDto,
        UserPathEntryDto,
    )

SECRETS_DIR_NAME = 'my-opencode-ollama-environment'
STATE_DIR_NAME = 'my-opencode-ollama-environment'
JOURNAL_FILE_NAME = 'install-journal.json'
JOURNAL_VERSION = 1
BASHRC_BEGIN = '# >>> local-llm >>>'
BASHRC_END = '# <<< local-llm <<<'
WRAPPERS_PATH_ENTRY = r'%USERPROFILE%\local-llm\bin'
OLLAMA_PORT = 11434
OLLAMA_API = f'http://127.0.0.1:{OLLAMA_PORT}'
PROXY_PORT = 8899
USER_AGENT = 'my-opencode-ollama-environment installer'
TEMPLATE_SOURCE_SUFFIX = '.template'
# Files under local-llm/ that install.py writes once and never overwrites.
GENERATED_ONCE = ('claude/config/.claude.json', 'confidential-roots.txt')
BROAD_SIDS = {
    'S-1-1-0': 'Everyone',
    'S-1-5-32-545': 'Users',
    'S-1-5-11': 'Authenticated Users',
}
SID_SYSTEM = 'S-1-5-18'
SID_LOCAL_SERVICE = 'S-1-5-19'
SID_ADMINISTRATORS = 'S-1-5-32-544'
SID_USERS = 'S-1-5-32-545'
# FileSystemRights that let a principal change a file or directory: write and append data, delete the
# entries of a directory, delete, change the permissions or the owner, and the generic write and all
# rights.
ACL_WRITE_MASK = 0x500D0046
# The process exits with this code when a service is unknown (sc.exe: ERROR_SERVICE_DOES_NOT_EXIST).
ERROR_SERVICE_DOES_NOT_EXIST = 1060
SERVICE_STOP_SECONDS = 30

RULE_OPENCODE = 'local-llm: opencode direct outbound'
RULE_CLAUDE = 'local-llm: claude direct outbound'
RULE_RUNNER = 'local-llm: ollama runner direct outbound'
RULE_OLLAMA_SERVER = 'local-llm: ollama server direct outbound'
RULE_OLLAMA_APP = 'local-llm: ollama app direct outbound'

# robocopy exit codes below 8 report what was copied; 8 and above report failures.
ROBOCOPY_FAILURE_THRESHOLD = 8
# Win32: ERROR_CANCELLED, what ShellExecuteEx reports when the UAC prompt is declined.
ERROR_CANCELLED = 1223
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
CURL_ATTEMPTS = 3  # each attempt after the first resumes the partial file
CURL_STALL_SECONDS = 60  # a connection, or a transfer below one byte a second, gives up after this long
CURL_RANGE_ERROR = 33  # the server ignored the resume request: the partial file is discarded


class ConfigError(Exception):
    """install.config.json is invalid."""


class CommandError(Exception):
    """An external command exited with a non-zero status."""

    def __init__(self, args: list[str], completed: subprocess.CompletedProcess[str]) -> None:
        """Keep the completed process and summarise its last output lines in the message."""
        self.completed = completed
        tail = (completed.stderr or completed.stdout or '').strip().splitlines()[-5:]
        super().__init__(
            f'command failed ({completed.returncode}): {subprocess.list2cmdline(args)}\n' + '\n'.join(tail)
        )


class IntegrityError(Exception):
    """A downloaded file does not match its pinned SHA-256."""


class DownloadError(RuntimeError):
    """A download did not complete."""


class ElevationError(Exception):
    """The elevated child process could not be started."""


# ----------------------------------------------------------------------------- configuration


@dataclass(frozen=True)
class ListOf:
    """A schema: a JSON array whose items all have the type item."""

    item: type


@dataclass(frozen=True)
class MapOf:
    """A schema: a JSON object with free keys, whose values all have the type value."""

    value: type | UnionType


# A leaf type or union of types, a homogeneous container, or an object with exactly the given keys.
type Schema = type | UnionType | ListOf | MapOf | dict[str, Schema]

JSON_SCALAR = str | int | float | bool | None

CONFIG_SCHEMA: dict[str, Schema] = {
    'minimum_free_gb': int,
    'minimum_free_gb_with_optional': int,
    'tools': {'python_for_proxy': str},
    'ollama': {
        'winget_id': str,
        'version': str,
        'installer_sha256': str,
        'server_json': MapOf(JSON_SCALAR),
        'user_env': MapOf(str),
        'app_settings': MapOf(int),
    },
    'models': {
        'pull': ListOf(str),
        'create': MapOf(str),
        'optional_pull': ListOf(str),
        'optional_create': MapOf(str),
        'install_optional': bool,
    },
    'harness': {
        'opencode': {'version': str, 'url': str, 'zip_sha256': str, 'exe_sha256': str},
        'claude': {'version': str, 'url': str, 'exe_sha256': str},
    },
    'firewall': {'block_harness_and_runner': bool, 'block_ollama_server_and_app': bool},
    'shell': {'bashrc_aliases': bool, 'path_wrappers': bool, 'confidential_roots': ListOf(str)},
    'cloud': {'install_harnesses': bool, 'winget': MapOf(str)},
}
# The Windows Server install.config.json: one machine-wide installation under machine_root.
SERVER_CONFIG_SCHEMA: dict[str, Schema] = {
    'machine_root': str,
    'minimum_free_gb': int,
    'minimum_free_gb_with_optional': int,
    'tools': {'python_for_proxy': str},
    'ollama': {
        'version': str,
        'url': str,
        'zip_sha256': str,
        'server_json': MapOf(JSON_SCALAR),
        'service_env': MapOf(str),
    },
    'nssm': {'version': str, 'url': str, 'zip_sha256': str, 'exe_in_zip': str, 'exe_sha256': str},
    'models': CONFIG_SCHEMA['models'],
    'harness': CONFIG_SCHEMA['harness'],
    'firewall': {'block_harness_and_runner': bool, 'block_ollama_server': bool},
    'shell': CONFIG_SCHEMA['shell'],
}


def _validate_object(value: JsonObject, schema: dict[str, Schema], prefix: str) -> None:
    unknown = sorted(set(value) - set(schema))
    if unknown:
        raise ConfigError(f'{prefix or "config"}: unknown key(s) {unknown}')
    missing = sorted(set(schema) - set(value))
    if missing:
        raise ConfigError(f'{prefix or "config"}: missing key(s) {missing}')
    for key, sub in schema.items():
        validate_config(value[key], sub, f'{prefix}.{key}' if prefix else key)


def _validate_leaf(value: JsonValue, schema: type | UnionType, prefix: str) -> None:
    if schema is bool:
        if not isinstance(value, bool):
            raise ConfigError(f'{prefix}: expected true or false')
    elif schema is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(f'{prefix}: expected an integer')
    elif not isinstance(value, schema):
        raise ConfigError(f'{prefix}: expected {schema.__name__ if isinstance(schema, type) else schema}')


def validate_config(value: JsonValue, schema: Schema, prefix: str = '') -> None:
    """Raise ConfigError on unknown keys, missing keys or wrong types, naming the offending key."""
    if isinstance(schema, ListOf):
        if not isinstance(value, list):
            raise ConfigError(f'{prefix}: expected an array')
        for index, item in enumerate(value):
            validate_config(item, schema.item, f'{prefix}[{index}]')
    elif isinstance(schema, MapOf):
        if not isinstance(value, dict):
            raise ConfigError(f'{prefix}: expected an object')
        for key, item in value.items():
            validate_config(item, schema.value, f'{prefix}.{key}')
    elif isinstance(schema, dict):
        if not isinstance(value, dict):
            raise ConfigError(f'{prefix or "config"}: expected an object')
        _validate_object(value, schema, prefix)
    else:
        _validate_leaf(value, schema, prefix)


def _read_config(path: Path, schema: dict[str, Schema]) -> JsonValue:
    """The JSON in path, once it has been validated against schema."""
    try:
        config: JsonValue = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ConfigError(f'cannot read {path}: {exc}') from exc
    validate_config(config, schema)
    return config


def load_config(path: Path) -> InstallConfigDto:
    """Read and validate install.config.json."""
    return cast('InstallConfigDto', _read_config(path, CONFIG_SCHEMA))  # the validation is what makes this true


def load_server_config(path: Path) -> ServerConfigDto:
    """Read and validate the Windows Server install.config.json."""
    config = _read_config(path, SERVER_CONFIG_SCHEMA)
    return cast('ServerConfigDto', config)  # the validation is what makes this true


def read_secrets(path: Path) -> dict[str, str]:
    """Parse a KEY=value file; blank lines and # comments are ignored."""
    secrets: dict[str, str] = {}
    for number, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key.strip()):
            raise ConfigError(f'{path}:{number}: expected KEY=value')
        secrets[key.strip()] = value.strip()
    return secrets


# ----------------------------------------------------------------------------- paths


@dataclass(frozen=True)
class Paths:
    """Every location the programs touch, derived from the profile root."""

    home: Path

    @property
    def local_llm(self) -> Path:
        """The isolated environment root, ~/local-llm."""
        return self.home / 'local-llm'

    @property
    def ollama_home(self) -> Path:
        """Ollama's per-user directory, ~/.ollama."""
        return self.home / '.ollama'

    @property
    def ollama_models(self) -> Path:
        """Where Ollama stores model blobs and manifests."""
        return self.ollama_home / 'models'

    @property
    def server_json(self) -> Path:
        """Ollama's server settings file."""
        return self.ollama_home / 'server.json'

    @property
    def localappdata(self) -> Path:
        """%LOCALAPPDATA% for the profile root."""
        return self.home / 'AppData' / 'Local'

    @property
    def ollama_dir(self) -> Path:
        """The per-user Ollama installation directory."""
        return self.localappdata / 'Programs' / 'Ollama'

    @property
    def ollama_exe(self) -> Path:
        """The Ollama server and command-line binary."""
        return self.ollama_dir / 'ollama.exe'

    @property
    def ollama_app_exe(self) -> Path:
        """The Ollama tray application."""
        return self.ollama_dir / 'ollama app.exe'

    @property
    def llama_server_exe(self) -> Path:
        """The inference runner that Ollama starts per model."""
        return self.ollama_dir / 'lib' / 'ollama' / 'llama-server.exe'

    @property
    def app_db(self) -> Path:
        """The SQLite database holding the Ollama app settings."""
        return self.localappdata / 'Ollama' / 'db.sqlite'

    @property
    def bashrc(self) -> Path:
        """Git Bash start-up file."""
        return self.home / '.bashrc'

    @property
    def opencode_private_exe(self) -> Path:
        """The pinned OpenCode binary used only through the proxy."""
        return self.local_llm / 'opencode' / 'bin' / 'opencode.exe'

    @property
    def claude_private_exe(self) -> Path:
        """The pinned Claude Code binary used only through the proxy."""
        return self.local_llm / 'claude' / 'bin' / 'claude.exe'

    @property
    def wrappers_bin(self) -> Path:
        """The directory of the opencode/claude wrappers that pick a profile by working directory."""
        return self.local_llm / 'bin'

    @property
    def confidential_roots(self) -> Path:
        """The per-machine list of confidential directories read by the wrappers."""
        return self.local_llm / 'confidential-roots.txt'

    @property
    def cloud_binaries_cmd(self) -> Path:
        """The generated file that tells the wrappers where the cloud binaries are."""
        return self.local_llm / 'cloud-binaries.cmd'

    @property
    def claude_json(self) -> Path:
        """Claude Code's onboarding state for the isolated profile."""
        return self.local_llm / 'claude' / 'config' / '.claude.json'

    @property
    def opencode_cloud_auth(self) -> Path:
        """The credentials file of the cloud OpenCode profile."""
        return self.home / '.local' / 'share' / 'opencode' / 'auth.json'

    @property
    def secrets_file(self) -> Path:
        """The default location of secrets.env (plan, section 3)."""
        return self.home / '.secrets' / SECRETS_DIR_NAME / 'secrets.env'

    @property
    def state_dir(self) -> Path:
        """The installer's own state: the journal of its changes and the files it replaced."""
        return self.localappdata / STATE_DIR_NAME

    @property
    def journal(self) -> Path:
        """The install journal that uninstall.py reverts from."""
        return self.state_dir / JOURNAL_FILE_NAME

    @property
    def journal_backups(self) -> Path:
        """Where the installer moves the files it replaces, for uninstall.py to restore."""
        return self.state_dir / 'backups'

    @property
    def profile_dirs(self) -> list[Path]:
        """The directories the isolated harness profiles need to exist."""
        return [
            self.local_llm / 'opencode' / 'data',
            self.local_llm / 'opencode' / 'cache',
            self.local_llm / 'opencode' / 'state',
            self.local_llm / 'opencode' / 'bin',
            self.local_llm / 'claude' / 'bin',
            self.local_llm / 'claude' / 'config',
        ]


def firewall_rules_for(config: InstallConfigDto, paths: Paths) -> dict[str, Path]:
    """Display name -> program, for the rules the configuration enables."""
    rules: dict[str, Path] = {}
    if config['firewall']['block_harness_and_runner']:
        rules[RULE_OPENCODE] = paths.opencode_private_exe
        rules[RULE_CLAUDE] = paths.claude_private_exe
        rules[RULE_RUNNER] = paths.llama_server_exe
    if config['firewall']['block_ollama_server_and_app']:
        rules[RULE_OLLAMA_SERVER] = paths.ollama_exe
        rules[RULE_OLLAMA_APP] = paths.ollama_app_exe
    return rules


def required_tags(config: InstallConfigDto) -> list[str]:
    """Every model tag the configuration asks for, optional ones included when enabled."""
    models = config['models']
    tags = list(models['pull']) + list(models['create'])
    if models['install_optional']:
        tags += list(models['optional_pull']) + list(models['optional_create'])
    return tags


def harness_binaries(config: InstallConfigDto, paths: Paths) -> list[HarnessBinaryDto]:
    """The two private harness binaries: their pins and destinations."""
    return pinned_binaries(config['harness'], paths.opencode_private_exe, paths.claude_private_exe)


def pinned_binaries(harness: HarnessConfigDto, opencode: Path, claude: Path) -> list[HarnessBinaryDto]:
    """The two private harness binaries of the harness pins, going to opencode and claude."""
    return [
        HarnessBinaryDto('opencode', harness['opencode'], opencode),
        HarnessBinaryDto('claude', harness['claude'], claude),
    ]


def stage_binary(binary: HarnessBinaryDto, harness: HarnessConfigDto, staging: Path, log: logging.Logger) -> Path:
    """Download one pinned harness binary into staging and verify it; the staged executable.

    OpenCode is published inside a zip: the archive and the executable in it are both checked.
    """
    name, pin, _ = binary
    if name == 'opencode':
        archive = staging / 'opencode-windows-x64.zip'
        download_verified(pin['url'], archive, harness['opencode']['zip_sha256'], log)
        staged = staging / 'opencode.exe'
        with zipfile.ZipFile(archive) as bundle:
            staged.write_bytes(bundle.read('opencode.exe'))
    else:
        staged = staging / 'claude.exe'
        download_verified(pin['url'], staged, pin['exe_sha256'], log)
    if sha256_file(staged) != pin['exe_sha256']:
        raise IntegrityError(f'{staged.name}: executable SHA-256 differs from the pinned value')
    return staged


def template_files(repo: Path) -> list[Path]:
    """Relative paths of the template files under repo/local-llm (sources of generated files excluded)."""
    root = repo / 'local-llm'
    files: list[Path] = []
    for path in sorted(root.rglob('*')):
        if path.is_file() and not path.name.endswith(TEMPLATE_SOURCE_SUFFIX) and '__pycache__' not in path.parts:
            files.append(path.relative_to(root))
    return files


# ----------------------------------------------------------------------------- logging


def started_datetime_local_as_str() -> str:
    """Local wall-clock time, formatted for a log file name."""
    return datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')


def setup_logging(log_file: Path | None) -> logging.Logger:
    """Log INFO and above to stdout and, when given, everything to log_file."""
    logger = logging.getLogger('envsetup')
    logger.setLevel(logging.DEBUG)
    for handler in logger.handlers:
        handler.close()
    logger.handlers.clear()
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter('%(message)s'))
    logger.addHandler(console)
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_file, encoding='utf-8')
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
    return logger


# ----------------------------------------------------------------------------- commands


class Runner:
    """Runs external commands; tests replace it with a fake."""

    def __init__(self, log: logging.Logger) -> None:
        """Keep the logger that records every command line at DEBUG level."""
        self.log = log

    def run(  # noqa: PLR0913  (mirrors the subprocess.run options the callers need)
        self,
        args: list[str],
        *,
        check: bool = True,
        stream: bool = False,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run args without a shell; capture its output unless stream is true."""
        self.log.debug('run: %s', subprocess.list2cmdline(args))
        # The argument list is built from constants, install.config.json and resolved program
        # paths; nothing here comes from an untrusted source and no shell is involved.
        completed = subprocess.run(  # nosec B603  # noqa: S603
            args,
            text=True,
            encoding='utf-8',
            errors='replace',
            capture_output=not stream,
            env=env,
            cwd=str(cwd) if cwd else None,
            timeout=timeout,
            check=False,
        )
        if check and completed.returncode != 0:
            raise CommandError(args, completed)
        return completed

    def powershell(self, script: str, *, check: bool = True) -> str:
        """Run a PowerShell snippet in Windows PowerShell and return its standard output.

        Cmdlet errors become terminating and exit 2, except where the snippet says
        -ErrorAction SilentlyContinue; a "not found" query therefore exits 0 with no output
        (PowerShell itself would exit 1 whenever the last pipeline failed).
        """
        wrapped = (
            "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.Encoding]::UTF8; "
            'try { ' + script + ' } catch { [Console]::Error.WriteLine($_.Exception.Message); exit 2 }; exit 0'
        )
        completed = self.run(
            ['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', wrapped],
            check=check,
            env=powershell_env(),
        )
        return completed.stdout


def powershell_env() -> dict[str, str]:
    """This process's environment without PSModulePath, for starting Windows PowerShell.

    Started from PowerShell 7, it inherits a module path that lists the PowerShell 7 modules first and then
    cannot load its own: Get-Acl fails with "the module could not be loaded". Without the variable it builds
    its default path.
    """
    return {name: value for name, value in os.environ.items() if name.upper() != 'PSMODULEPATH'}


def winget_install(runner: CommandRunner, package_id: str, version: str | None = None) -> None:
    """Install one winget package silently, pinned to version when given."""
    args = ['winget', 'install', '--id', package_id, '-e', '--source', 'winget', '--silent']
    if version:
        args += ['--version', version]
    args += ['--disable-interactivity', '--accept-package-agreements', '--accept-source-agreements']
    runner.run(args, stream=True)


def winget_uninstall(runner: CommandRunner, package_id: str) -> None:
    """Remove one winget package silently."""
    args = ['winget', 'uninstall', '--id', package_id, '-e', '--source', 'winget', '--silent']
    args += ['--disable-interactivity', '--accept-source-agreements']
    runner.run(args, stream=True)


# ----------------------------------------------------------------------------- firewall (NetSecurity cmdlets)


def ps_quote(value: str) -> str:
    """Return value as a single-quoted PowerShell literal: an apostrophe inside it is doubled.

    Rule names are constants, but program paths and file paths derive from the profile root, and a
    Windows user name may contain an apostrophe.
    """
    return "'" + value.replace("'", "''") + "'"


def firewall_rule(runner: CommandRunner, name: str) -> FirewallRuleDto | None:
    """The enabled/direction/action/program of the rule called name, or None when absent."""
    script = (
        f'$r = Get-NetFirewallRule -DisplayName {ps_quote(name)} -ErrorAction SilentlyContinue '
        '| Select-Object -First 1; '
        'if ($r) { $f = $r | Get-NetFirewallApplicationFilter; [pscustomobject]@{ '
        'enabled = [string]$r.Enabled; direction = [string]$r.Direction; action = [string]$r.Action; '
        'program = [string]$f.Program } | ConvertTo-Json -Compress }'
    )
    out = runner.powershell(script).strip()
    if not out:
        return None
    rule: FirewallRuleDto = json.loads(out)  # the shape the script above emits
    return rule


def firewall_add(runner: CommandRunner, name: str, program: Path) -> None:
    """Add an enabled outbound block rule for program, on every profile."""
    runner.powershell(
        f'New-NetFirewallRule -DisplayName {ps_quote(name)} -Direction Outbound -Action Block '
        f'-Program {ps_quote(str(program))} -Profile Any -Enabled True | Out-Null'
    )


def firewall_set_enabled(runner: CommandRunner, name: str, enabled: bool) -> None:
    """Enable or disable the rule called name."""
    verb = 'Enable' if enabled else 'Disable'
    runner.powershell(f'{verb}-NetFirewallRule -DisplayName {ps_quote(name)}')


def firewall_remove(runner: CommandRunner, name: str) -> None:
    """Remove the rule called name; absent rules are not an error."""
    runner.powershell(f'Remove-NetFirewallRule -DisplayName {ps_quote(name)} -ErrorAction SilentlyContinue')


def rule_matches(rule: FirewallRuleDto | None, program: Path) -> bool:
    """Whether rule is an enabled outbound block of exactly program."""
    if rule is None:
        return False
    return (
        rule['enabled'] == 'True'
        and rule['direction'] == 'Outbound'
        and rule['action'] == 'Block'
        and os.path.normcase(os.path.normpath(rule['program'])) == os.path.normcase(os.path.normpath(str(program)))
    )


# ----------------------------------------------------------------------------- user environment (HKCU)


class UserEnv:
    r"""The user's environment variables in HKCU\Environment; tests replace it with a fake."""

    KEY = r'Environment'

    def _open(self, write: bool = False) -> winreg.HKEYType:  # pragma: no cover  (touches the live registry)
        access = winreg.KEY_READ | (winreg.KEY_WRITE if write else 0)
        return winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.KEY, 0, access)

    def get(self, name: str) -> str | None:  # pragma: no cover  (touches the live registry)
        """The value of the user variable name, or None when unset."""
        with self._open() as key:
            try:
                value, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                return None
        return str(value)

    def set(self, name: str, value: str, expandable: bool = False) -> None:  # pragma: no cover  (live registry)
        """Set the user variable name; expandable keeps %VAR% references unexpanded (REG_EXPAND_SZ)."""
        kind = winreg.REG_EXPAND_SZ if expandable else winreg.REG_SZ
        with self._open(write=True) as key:
            winreg.SetValueEx(key, name, 0, kind, value)

    def delete(self, name: str) -> None:  # pragma: no cover  (touches the live registry)
        """Delete the user variable name; an unset variable is not an error."""
        with self._open(write=True) as key, contextlib.suppress(FileNotFoundError):
            winreg.DeleteValue(key, name)

    def path_list(self) -> list[str]:
        """The user Path split into entries, empty ones kept so that writing it back changes nothing else."""
        raw = self.get('Path') or ''
        return raw.split(';') if raw else []

    def set_path_list(self, entries: list[str]) -> None:
        """Write the user Path from entries, as REG_EXPAND_SZ, or delete it when none remain."""
        if entries:
            self.set('Path', ';'.join(entries), expandable=True)
        else:
            self.delete('Path')

    def broadcast(self) -> None:  # pragma: no cover  (sends a window message to the live desktop)
        """Tell running programs that the environment changed (WM_SETTINGCHANGE)."""
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        result = wt.DWORD()
        user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, 'Environment', 0x0002, 5000, ctypes.byref(result))

    def refresh_process_path(self) -> None:  # pragma: no cover  (reads the live registry)
        """Bring the registry's PATH into this process, see the function of the same name."""
        refresh_process_path(self)


def _path_key(entry: str) -> str:
    return os.path.normcase(os.path.normpath(entry.strip().rstrip('\\')))


def path_position(entries: list[str], entry: str) -> int | None:
    """Index of entry among the non-empty entries, comparing expanded and normalised forms, or None."""
    wanted = {_path_key(entry), _path_key(os.path.expandvars(entry))}
    for index, candidate in enumerate(filter(None, entries)):
        if _path_key(candidate) in wanted or _path_key(os.path.expandvars(candidate)) in wanted:
            return index
    return None


def path_prepend(entries: list[str], entry: str) -> list[str]:
    """Entries with entry first and any other spelling of it removed."""
    return [entry, *path_remove(entries, entry)]


def path_remove(entries: list[str], entry: str) -> list[str]:
    """Entries without any spelling of entry."""
    wanted = {_path_key(entry), _path_key(os.path.expandvars(entry))}
    return [e for e in entries if _path_key(e) not in wanted and _path_key(os.path.expandvars(e)) not in wanted]


def merged_path(registry_path: str, process_path: str) -> str:
    """The registry's entries in order, then the entries only this process has, without duplicates.

    A process can hold entries the registry lacks, such as a tool that a CI runner or a console added for
    itself. Replacing PATH with the registry value would hide those tools from every later step.
    """
    merged: dict[str, str] = {}
    for entry in os.path.expandvars(registry_path).split(os.pathsep) + process_path.split(os.pathsep):
        if entry.strip():
            merged.setdefault(_path_key(entry), entry)
    return os.pathsep.join(merged.values())


def refresh_process_path(user_env: UserEnv) -> None:  # pragma: no cover  (reads the live registry)
    """Add the registry's PATH (machine part, then user part) in front of this process's PATH."""
    machine = ''
    with (
        winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
        ) as key,
        contextlib.suppress(FileNotFoundError),
    ):
        machine = str(winreg.QueryValueEx(key, 'Path')[0])
    combined = ';'.join(part for part in (machine, user_env.get('Path') or '') if part)
    os.environ['PATH'] = merged_path(combined, os.environ.get('PATH', ''))


# ----------------------------------------------------------------------------- .bashrc block


def _block_bounds(lines: list[str]) -> tuple[int, int] | None:
    try:
        start = lines.index(BASHRC_BEGIN)
        end = lines.index(BASHRC_END, start)
    except ValueError:
        return None
    return start, end


def block_state(text: str, block: str) -> BlockState:
    """'absent', 'same' or 'different'."""
    lines = text.splitlines()
    bounds = _block_bounds(lines)
    if bounds is None:
        return 'absent'
    start, end = bounds
    return 'same' if lines[start : end + 1] == block.strip().splitlines() else 'different'


def block_apply(text: str, block: str) -> str:
    """Text with block appended, or with the existing marked block replaced by it."""
    lines = text.splitlines()
    new_block = block.strip().splitlines()
    bounds = _block_bounds(lines)
    if bounds is None:
        if lines and lines[-1] != '':
            lines.append('')
        lines += new_block
    else:
        start, end = bounds
        lines[start : end + 1] = new_block
    return '\n'.join(lines) + '\n'


def block_remove(text: str) -> str:
    """Text without the marked block and the blank line that separated it."""
    lines = text.splitlines()
    bounds = _block_bounds(lines)
    if bounds is None:
        return text
    start, end = bounds
    del lines[start : end + 1]
    # Drop the blank separator line that block_apply added before the block.
    if 0 < start <= len(lines) and lines[start - 1] == '' and (start == len(lines) or lines[start] == ''):
        del lines[start - 1]
    return ('\n'.join(lines) + '\n') if lines else ''


def block_text(text: str) -> str | None:
    """The marked block in text, markers included, or None when there is none."""
    lines = text.splitlines()
    bounds = _block_bounds(lines)
    if bounds is None:
        return None
    start, end = bounds
    return '\n'.join(lines[start : end + 1]) + '\n'


# ----------------------------------------------------------------------------- files, hashes, downloads


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK_BYTES), b''):
            digest.update(chunk)
    return digest.hexdigest()


def files_differ(a: Path, b: Path) -> bool:
    """Whether two files differ, by size first and by SHA-256 when the sizes match."""
    if a.stat().st_size != b.stat().st_size:
        return True
    return sha256_file(a) != sha256_file(b)


def require_http(url: str) -> None:
    """Refuse any URL whose scheme is not http or https."""
    if not url.startswith(('https://', 'http://')):
        raise ValueError(f'refusing to open {url!r}: only http and https are allowed')


def http_request(url: str, method: str = 'GET') -> urllib.request.Request:
    """A request for an http(s) URL; any other scheme is refused before a socket is opened."""
    require_http(url)
    return urllib.request.Request(url, method=method, headers={'User-Agent': USER_AGENT})  # noqa: S310


def curl_exe() -> Path:
    """Windows' own curl.exe, by its full path, so that no curl.exe found earlier on PATH runs instead."""
    return Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32' / 'curl.exe'


def download(url: str, dest: Path, log: logging.Logger) -> None:
    """Fetch url into dest with curl.exe, resuming a transfer that stops early, up to CURL_ATTEMPTS times.

    curl.exe fails when a transfer ends before its Content-Length. Invoke-WebRequest left a 1.6 GB
    file at 82 % without an error on a real server, and http.client ends such a response just as
    quietly. curl's progress meter goes to the console; the log gets the outcome of each attempt.
    """
    require_http(url)
    curl = curl_exe()
    if not curl.is_file():
        raise DownloadError(f'{curl} is missing; Windows ships it from Windows 10 1803 and Server 2019 on')
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.unlink(missing_ok=True)
    stall = str(CURL_STALL_SECONDS)
    args = [str(curl), '--location', '--fail', '--continue-at', '-', '--user-agent', USER_AGENT]
    args += ['--connect-timeout', stall, '--speed-limit', '1', '--speed-time', stall, '--output', str(dest), url]
    code = 0
    for attempt in range(1, CURL_ATTEMPTS + 1):
        log.info('  downloading %s%s', url, f' (attempt {attempt} of {CURL_ATTEMPTS})' if attempt > 1 else '')
        code = subprocess.run(args, check=False).returncode  # nosec B603  # noqa: S603
        if code == 0:
            log.info('  saved %s (%d bytes)', dest.name, dest.stat().st_size)
            return
        kept = dest.stat().st_size if dest.exists() else 0
        log.warning('  curl.exe exited with code %d, %d bytes received so far', code, kept)
        if code == CURL_RANGE_ERROR:
            dest.unlink(missing_ok=True)
    dest.unlink(missing_ok=True)
    raise DownloadError(f'{dest.name}: curl.exe exited with code {code} for {url}, {CURL_ATTEMPTS} attempts')


def download_verified(url: str, dest: Path, sha256: str, log: logging.Logger) -> None:
    """Download url into dest and delete it again unless its SHA-256 is sha256."""
    download(url, dest, log)
    actual = sha256_file(dest)
    if actual != sha256.lower():
        dest.unlink(missing_ok=True)
        raise IntegrityError(f'{dest.name}: SHA-256 {actual} differs from the pinned {sha256}')
    log.info('  SHA-256 verified')


def reachable(url: str, timeout: float = 10) -> bool:
    """Whether a HEAD request to url gets any HTTP answer at all."""
    try:
        # http_request() has already limited the scheme to http(s).
        urllib.request.urlopen(http_request(url, 'HEAD'), timeout=timeout).close()  # nosec B310  # noqa: S310
    except urllib.error.HTTPError as exc:
        exc.close()
        return True
    except urllib.error.URLError, OSError, ValueError:
        return False
    return True


def which_outside(command: str, exclude_dir: Path) -> str | None:
    """shutil.which over PATH minus one directory (the wrappers directory)."""
    excluded = _path_key(str(exclude_dir))
    entries = [
        entry
        for entry in os.environ.get('PATH', '').split(os.pathsep)
        if entry and _path_key(os.path.expandvars(entry)) != excluded
    ]
    return shutil.which(command, path=os.pathsep.join(entries))


def robocopy(runner: CommandRunner, source: Path, dest: Path) -> None:
    """Mirror the tree source into dest with robocopy /E."""
    completed = runner.run(
        ['robocopy', str(source), str(dest), '/E', '/NFL', '/NDL', '/NJH', '/NP'], check=False, stream=True
    )
    if completed.returncode >= ROBOCOPY_FAILURE_THRESHOLD:
        raise CommandError(['robocopy', str(source), str(dest)], completed)


# ----------------------------------------------------------------------------- Windows session


def is_windows() -> bool:
    """Whether this process runs on Windows."""
    return sys.platform == 'win32'


def windows_build() -> int:
    """The Windows build number, 0 elsewhere."""
    return sys.getwindowsversion().build if is_windows() else 0


def windows_product_type() -> int:
    """1 for a workstation, 2 for a domain controller, 3 for a server; 0 elsewhere."""
    return sys.getwindowsversion().product_type if is_windows() else 0


def is_admin() -> bool:  # pragma: no cover  (asks the live token)
    """Whether this process is elevated."""
    try:
        return bool(ctypes.WinDLL('shell32').IsUserAnAdmin())
    except AttributeError, OSError:
        return False


def console_user() -> str | None:  # pragma: no cover  (asks the live session)
    """Name of the user logged on to the interactive session of this process."""
    wtsapi32 = ctypes.WinDLL('wtsapi32', use_last_error=True)
    query = wtsapi32.WTSQuerySessionInformationW
    query.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(wt.DWORD)]
    query.restype = wt.BOOL
    buffer = ctypes.c_wchar_p()
    size = wt.DWORD()
    if not query(None, 0xFFFFFFFF, 5, ctypes.byref(buffer), ctypes.byref(size)):
        return None
    try:
        return buffer.value
    finally:
        wtsapi32.WTSFreeMemory(buffer)


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', wt.DWORD),
        ('fMask', wt.ULONG),
        ('hwnd', wt.HWND),
        ('lpVerb', wt.LPCWSTR),
        ('lpFile', wt.LPCWSTR),
        ('lpParameters', wt.LPCWSTR),
        ('lpDirectory', wt.LPCWSTR),
        ('nShow', ctypes.c_int),
        ('hInstApp', wt.HINSTANCE),
        ('lpIDList', ctypes.c_void_p),
        ('lpClass', wt.LPCWSTR),
        ('hkeyClass', wt.HKEY),
        ('dwHotKey', wt.DWORD),
        ('hIconOrMonitor', wt.HANDLE),
        ('hProcess', wt.HANDLE),
    ]


def run_elevated(args: list[str], cwd: Path) -> int:  # pragma: no cover  (shows a UAC prompt)
    """Run args[0] with args[1:] through UAC ('runas'), wait, return its exit code."""
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = 'runas'
    info.lpFile = args[0]
    info.lpParameters = subprocess.list2cmdline(args[1:])
    info.lpDirectory = str(cwd)
    info.nShow = 1  # SW_SHOWNORMAL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == ERROR_CANCELLED:
            raise ElevationError('the UAC request was declined')
        raise ElevationError(f'ShellExecuteEx failed with error {error}')
    kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wt.DWORD()
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(info.hProcess)
    return int(code.value)


def free_gb(path: Path) -> float:
    """Free space of the volume holding path, in GB."""
    return shutil.disk_usage(path).free / 1e9


# ----------------------------------------------------------------------------- ACL


def acl_sids(runner: CommandRunner, path: Path) -> set[str]:
    """The SIDs that have an access entry on path."""
    script = (
        f'(Get-Acl -LiteralPath {ps_quote(str(path))}).Access | ForEach-Object {{ '
        'try { $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value } '
        'catch { [string]$_.IdentityReference } }'
    )
    return {line.strip() for line in runner.powershell(script).splitlines() if line.strip()}


def broad_acl_entries(sids: set[str]) -> list[str]:
    """The names of the well-known broad groups (Everyone, Users, ...) among sids."""
    return [BROAD_SIDS[sid] for sid in sorted(sids) if sid in BROAD_SIDS]


def restrict_acl(runner: CommandRunner, path: Path, username: str) -> None:
    """Leave path readable and writable by username, and by none of the broad groups.

    /inheritance:r drops only the inherited entries, so an explicit grant to a broad group has to be
    removed by name; the SIDs make that independent of the Windows display language.
    """
    broad = [f'*{sid}' for sid in sorted(BROAD_SIDS)]
    runner.run(['icacls', str(path), '/inheritance:r', '/remove:g', *broad, '/grant:r', f'{username}:(R,W)'])


def protect_dir(runner: CommandRunner, path: Path, writers: list[str], readers: list[str]) -> None:
    """Give path an explicit ACL of its own: full control to writers, read and execute to readers.

    Inheritance is cut, so whatever the parent allows (a data volume lets Authenticated Users modify)
    no longer applies; files and folders created inside later inherit these entries.
    """
    grants = [f'*{sid}:(OI)(CI)F' for sid in writers] + [f'*{sid}:(OI)(CI)RX' for sid in readers]
    runner.run(['icacls', str(path), '/inheritance:r', '/grant:r', *grants])


def grant_modify(runner: CommandRunner, path: Path, sid: str) -> None:
    """Add modify rights for sid on path, inherited by what is inside when path is a directory."""
    inherit = '(OI)(CI)' if path.is_dir() else ''
    runner.run(['icacls', str(path), '/grant', f'*{sid}:{inherit}M'])


def protect_file(runner: CommandRunner, path: Path, writers: list[str], modifiers: list[str]) -> None:
    """Give the file path an ACL of its own: full control to writers, modify to modifiers, nobody else."""
    grants = [f'*{sid}:F' for sid in writers] + [f'*{sid}:M' for sid in modifiers]
    runner.run(['icacls', str(path), '/inheritance:r', '/grant:r', *grants])


def protect_root(runner: CommandRunner, path: Path) -> None:
    """Give the root of a shared install an ACL of its own: only administrators may change it.

    Users and LocalService may list the root itself, and nothing below it through this entry: each
    directory inside gets its own ACL. Without this, whoever can change the root can rename a protected
    directory inside it and put one of their own in its place.
    """
    grants = [
        f'*{SID_SYSTEM}:(OI)(CI)F',
        f'*{SID_ADMINISTRATORS}:(OI)(CI)F',
        f'*{SID_USERS}:RX',
        f'*{SID_LOCAL_SERVICE}:RX',
    ]
    runner.run(['icacls', str(path), '/inheritance:r', '/grant:r', *grants])


def acl_sddl(runner: CommandRunner, path: Path) -> str:
    """The access part of path's security descriptor (D:...), protection flag included; no owner, no audit."""
    return runner.powershell(
        f"(Get-Acl -LiteralPath {ps_quote(str(path))}).GetSecurityDescriptorSddlForm('Access')"
    ).strip()


def revert_acl(entry: AclEntryDto, runner: CommandRunner) -> bool:
    """Put back the access part of the directory's ACL as it was before the installer changed it.

    Only the access section is written, so the owner and the audit entries stay as they are now.
    """
    path = Path(entry['path'])
    if not path.is_dir():
        return True
    runner.powershell(
        '$s = New-Object System.Security.AccessControl.DirectorySecurity; '
        f"$s.SetSecurityDescriptorSddlForm({ps_quote(entry['sddl'])}, 'Access'); "
        f'[System.IO.Directory]::SetAccessControl({ps_quote(str(path))}, $s)'
    )
    return True


def acl_writer_sids(runner: CommandRunner, path: Path) -> set[str]:
    """The SIDs that an allow entry on path lets change it (see ACL_WRITE_MASK).

    Inherit-only entries are left out: they give nothing on path itself, only on what is created inside
    it, where they show up as inherited entries.
    """
    script = (
        f'(Get-Acl -LiteralPath {ps_quote(str(path))}).Access | Where-Object {{ '
        f"$_.AccessControlType -eq 'Allow' -and (([int64]$_.FileSystemRights) -band {ACL_WRITE_MASK}) "
        '-and -not ($_.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) } '
        '| ForEach-Object { try { '
        '$_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value } '
        'catch { [string]$_.IdentityReference } }'
    )
    return {line.strip() for line in runner.powershell(script).splitlines() if line.strip()}


# ----------------------------------------------------------------------------- Windows services


def service_exists(runner: CommandRunner, name: str) -> bool:
    """Whether a Windows service called name exists."""
    return runner.run(['sc.exe', 'query', name], check=False).returncode != ERROR_SERVICE_DOES_NOT_EXIST


def service_running(runner: CommandRunner, name: str) -> bool:
    """Whether the service called name is running."""
    completed = runner.run(['sc.exe', 'query', name], check=False)
    return completed.returncode == 0 and 'RUNNING' in completed.stdout


def remove_service(runner: CommandRunner, name: str) -> None:
    """Stop the service called name, wait for it to stop, and delete it; an absent service is not an error."""
    if not service_exists(runner, name):
        return
    runner.run(['sc.exe', 'stop', name], check=False)
    deadline = time.monotonic() + SERVICE_STOP_SECONDS
    while service_running(runner, name) and time.monotonic() < deadline:
        time.sleep(1)
    runner.run(['sc.exe', 'delete', name], check=False)


# ----------------------------------------------------------------------------- Ollama


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api_version(timeout: float = 3, base_url: str = OLLAMA_API) -> str | None:
    """The version the Ollama server reports, or None when it does not answer."""
    try:
        with _no_proxy_opener().open(http_request(f'{base_url}/api/version'), timeout=timeout) as response:
            return str(json.load(response).get('version'))
    except urllib.error.URLError, OSError, ValueError:
        return None


def wait_for_api(seconds: float) -> str | None:
    """Poll the Ollama API for up to seconds; its version, or None on timeout."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        version = api_version()
        if version:
            return version
        time.sleep(2)
    return None


def ollama_version(runner: CommandRunner) -> str | None:
    """The version of the ollama command on PATH, or None."""
    if not shutil.which('ollama'):
        return None
    completed = runner.run(['ollama', '--version'], check=False)
    match = re.search(r'(\d+\.\d+\.\d+)', completed.stdout + completed.stderr)
    return match.group(1) if match else None


def normalize_tag(tag: str) -> str:
    """'name' and 'name:latest' denote the same model; ollama list prints the latter."""
    return tag if ':' in tag else f'{tag}:latest'


def parse_ollama_list(stdout: str) -> set[str]:
    """Normalised tags from the output of `ollama list`."""
    return {normalize_tag(line.split()[0]) for line in stdout.splitlines()[1:] if line.strip()}


def missing_tags(wanted: list[str], present: set[str]) -> list[str]:
    """The tags in wanted that present does not contain, in order."""
    return [tag for tag in wanted if normalize_tag(tag) not in present]


def ollama_modelfile(runner: CommandRunner, tag: str) -> str:
    """The Modelfile of an installed tag."""
    return runner.run(['ollama', 'show', '--modelfile', tag]).stdout


def stop_ollama(runner: CommandRunner) -> None:
    """Kill the Ollama app, server and runner, then wait until the API stops answering."""
    for image in ('ollama app.exe', 'ollama.exe', 'llama-server.exe'):
        runner.run(['taskkill', '/F', '/IM', image], check=False)
    deadline = time.monotonic() + 15
    while api_version(1) and time.monotonic() < deadline:
        time.sleep(1)


def start_ollama_app(app_exe: Path, env: dict[str, str]) -> None:
    """Start the Ollama tray app detached from this console, with env as its environment."""
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    # app_exe is the Ollama app under the profile root; no shell, no user-supplied arguments.
    subprocess.Popen(  # nosec B603  # noqa: S603
        [str(app_exe)],
        creationflags=flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        close_fds=True,
        cwd=str(app_exe.parent),
    )


def _settings_columns(connection: sqlite3.Connection) -> set[str] | None:
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if 'settings' not in tables:
        return None
    return {row[1] for row in connection.execute('PRAGMA table_info(settings)')}


def app_settings_state(db_path: Path, wanted: dict[str, int]) -> AppSettingsState:
    """'no-db', 'no-table', 'no-columns', 'no-row', 'same' or 'different'."""
    if not db_path.exists():
        return 'no-db'
    connection = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        columns = _settings_columns(connection)
        if columns is None:
            return 'no-table'
        if not set(wanted) <= columns:
            return 'no-columns'
        # The column names were just checked against the table, so they are safe to interpolate.
        query = 'SELECT ' + ', '.join(wanted) + ' FROM settings LIMIT 1'  # nosec B608  # noqa: S608
        row = connection.execute(query).fetchone()
    finally:
        connection.close()
    if row is None:
        return 'no-row'
    return 'same' if all(int(row[index]) == int(value) for index, value in enumerate(wanted.values())) else 'different'


def app_settings_apply(db_path: Path, wanted: dict[str, int]) -> None:
    """Write wanted into the single settings row of the Ollama app database."""
    connection = sqlite3.connect(db_path)
    try:
        columns = _settings_columns(connection)
        if columns is None or not set(wanted) <= columns:
            raise ConfigError(f'{db_path}: the settings table does not have the columns {sorted(wanted)}')
        # The column names were just checked against the table; the values are bound parameters.
        assignments = ', '.join(f'{column} = ?' for column in wanted)
        connection.execute(f'UPDATE settings SET {assignments}', tuple(int(v) for v in wanted.values()))  # nosec B608  # noqa: S608
        connection.commit()
    finally:
        connection.close()


def app_settings_read(db_path: Path, columns: list[str]) -> dict[str, int]:
    """The values of columns in the single settings row of the Ollama app database."""
    connection = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    try:
        have = _settings_columns(connection)
        if have is None or not set(columns) <= have:
            raise ConfigError(f'{db_path}: the settings table does not have the columns {sorted(columns)}')
        # The column names were just checked against the table, so they are safe to interpolate.
        query = 'SELECT ' + ', '.join(columns) + ' FROM settings LIMIT 1'  # nosec B608  # noqa: S608
        row = connection.execute(query).fetchone()
    finally:
        connection.close()
    if row is None:
        raise ConfigError(f'{db_path}: the settings table has no row')
    return {column: int(row[index]) for index, column in enumerate(columns)}


def listening_addresses(runner: CommandRunner, port: int) -> list[str]:
    """Local addresses of the sockets bound to port that have no remote endpoint (listeners).

    Selected by RemotePort rather than -State Listen: on Windows 11 build 26300 the Ollama listener
    is reported with TCP state 0, which -State Listen does not match.
    """
    out = runner.powershell(
        f'Get-NetTCPConnection -LocalPort {port} -ErrorAction SilentlyContinue '
        '| Where-Object { $_.RemotePort -eq 0 } | ForEach-Object { $_.LocalAddress }'
    )
    return sorted({line.strip() for line in out.splitlines() if line.strip()})


# ----------------------------------------------------------------------------- install journal


_RECORDED: dict[str, Schema] = {'kind': str, 'recorded_datetime_local_as_str': str}
JOURNAL_SCHEMAS: dict[JournalKind, dict[str, Schema]] = {
    'winget-install': {**_RECORDED, 'id': str},
    'uv-python-install': {**_RECORDED, 'version': str},
    'dir-created': {**_RECORDED, 'path': str, 'tree': bool},
    'file': {**_RECORDED, 'path': str, 'backup': str | None},
    'user-env': {**_RECORDED, 'name': str, 'previous': str | None},
    'user-path': {**_RECORDED, 'entry': str},
    'bashrc-block': {**_RECORDED, 'path': str, 'created': bool, 'previous_block': str | None},
    'app-settings': {**_RECORDED, 'db': str, 'previous': MapOf(int)},
    'model': {**_RECORDED, 'tag': str},
    'auth-key': {**_RECORDED, 'path': str},
    'firewall-rule': {**_RECORDED, 'name': str},
    'service': {**_RECORDED, 'name': str},
    'acl': {**_RECORDED, 'path': str, 'sddl': str},
}
# The key that names the changed item: a second change to the same item is not a new record.
JOURNAL_IDENTITY: dict[JournalKind, str] = {
    'winget-install': 'id',
    'uv-python-install': 'version',
    'dir-created': 'path',
    'file': 'path',
    'user-env': 'name',
    'user-path': 'entry',
    'bashrc-block': 'path',
    'app-settings': 'db',
    'model': 'tag',
    'auth-key': 'path',
    'firewall-rule': 'name',
    'service': 'name',
    'acl': 'path',
}


class Journal:
    """What install.py changed on this machine, so that uninstall.py reverts exactly that.

    One JSON file under %LOCALAPPDATA%: an entry per change, in the order the changes happened,
    each with a kind and the data its revert needs (a backup location, a previous value). Every
    add writes the file at once, so a run that stops half-way still leaves a complete record.
    Whatever existed before the installer ran is never recorded, and is therefore never touched
    by the uninstaller.
    """

    def __init__(self, path: Path) -> None:
        """Load the entries recorded at path; a missing file is an empty journal."""
        self.path = path
        self.entries: list[JournalEntryDto] = self._load()

    def _load(self) -> list[JournalEntryDto]:
        try:
            data: JsonValue = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ConfigError(f'cannot read the install journal {self.path}: {exc}') from exc
        entries = data.get('entries') if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise ConfigError(f'{self.path} is not an install journal')
        return [self._checked(entry) for entry in entries]

    def _checked(self, entry: JsonValue) -> JournalEntryDto:
        """The entry as read from the file, once it has been checked against the schema of its kind."""
        if not isinstance(entry, dict) or 'kind' not in entry:
            raise ConfigError(f'{self.path} is not an install journal')
        kind = entry['kind']
        schema = next((schema for name, schema in JOURNAL_SCHEMAS.items() if name == kind), None)
        if schema is None:
            raise ConfigError(f'{self.path}: unknown entry kind {kind!r}')
        validate_config(entry, schema, f'{self.path}: {kind} entry')
        return cast('JournalEntryDto', entry)  # the validation above is what makes this true

    def save(self) -> None:
        """Write the entries through a temporary file; no entries means no file."""
        if not self.entries:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + '.tmp')
        document: JournalDocumentDto = {'version': JOURNAL_VERSION, 'entries': self.entries}
        temporary.write_text(json.dumps(document, indent=2) + '\n', encoding='utf-8')
        temporary.replace(self.path)

    def add(self, entry: JournalEntryDto) -> None:
        """Stamp one entry with the current time, append it and write the file."""
        entry['recorded_datetime_local_as_str'] = datetime.now().astimezone().isoformat(timespec='seconds')
        self.entries.append(entry)
        self.save()

    def add_once(self, entry: JournalEntryDto) -> None:
        """Record a change unless the same item already has an entry of this kind: the first record wins.

        The first record holds the state from before the installer ran, which is the one the
        uninstaller must restore; a later run that touches the same item again adds nothing.
        """
        key = JOURNAL_IDENTITY[entry['kind']]
        if not any(other['kind'] == entry['kind'] and other.get(key) == entry.get(key) for other in self.entries):
            self.add(entry)

    def remove(self, entry: JournalEntryDto) -> None:
        """Drop one reverted entry and write the file."""
        self.entries.remove(entry)
        self.save()

    def of_kind(self, kind: JournalKind) -> list[JournalEntryDto]:
        """The entries of one kind, oldest first."""
        return [entry for entry in self.entries if entry['kind'] == kind]

    def has(self, kind: JournalKind, **data: JsonScalar) -> bool:
        """Whether an entry of kind carries every given value."""
        return any(all(entry.get(key) == value for key, value in data.items()) for entry in self.of_kind(kind))

    def covers_path(self, path: Path) -> bool:
        """Whether path is journaled as a file, or lies in a tree the installer created and deletes whole."""
        if self.has('file', path=str(path)):
            return True
        return any(
            entry['kind'] == 'dir-created' and entry['tree'] and path.is_relative_to(entry['path'])
            for entry in self.entries
        )


def ensure_dir(journal: Journal, path: Path, *, stop: Path, tree_root: Path) -> None:
    """Create path and its parents, recording the topmost directory that did not exist.

    The search for that directory stops at stop, which is never recorded. Inside tree_root the record
    marks a tree: the uninstaller deletes it whole, so the files written inside it later are not
    recorded one by one. Elsewhere the uninstaller removes the directory only once the files it
    recorded there are gone and nothing else is left.
    """
    if path.is_dir():
        return
    top = path
    while top.parent != stop and not top.parent.exists():
        top = top.parent
    path.mkdir(parents=True, exist_ok=True)
    if top != stop and not journal.covers_path(top):
        journal.add({'kind': 'dir-created', 'path': str(top), 'tree': top.is_relative_to(tree_root)})


def record_file(journal: Journal, path: Path, backups: Path) -> Path | None:
    """Record path before it is created or replaced; an existing file is moved to backups.

    Nothing is recorded, and nothing moved, when the file or a directory above it is already in
    the journal: the uninstaller restores or deletes it from that earlier entry. The backup
    location is returned when a file was moved.
    """
    if journal.covers_path(path):
        return None
    backup = None
    if path.exists():
        backups.mkdir(parents=True, exist_ok=True)
        number = len(journal.entries)
        backup = backups / f'{number:04d}-{path.name}'
        while backup.exists():
            number += 1
            backup = backups / f'{number:04d}-{path.name}'
        shutil.move(str(path), str(backup))
    journal.add({'kind': 'file', 'path': str(path), 'backup': None if backup is None else str(backup)})
    return backup


def read_json(path: Path) -> JsonObject | None:
    """The JSON object in path, or None when the file is absent, invalid or holds something else."""
    try:
        value: JsonValue = json.loads(path.read_text(encoding='utf-8'))
    except OSError, ValueError:
        return None
    return value if isinstance(value, dict) else None


# ----------------------------------------------------------------------------- steps both installers share


def templates_pending(repo: Path, dest: Path, update: bool, log: logging.Logger) -> list[str]:
    """Pending: the templates under repo/local-llm that dest lacks, or that differ when update is set."""
    root = repo / 'local-llm'
    pending: list[str] = []
    for rel in template_files(repo):
        target = dest / rel
        if not target.exists():
            pending.append(f'copy {rel.as_posix()}')
        elif files_differ(root / rel, target):
            if update:
                pending.append(f'overwrite {rel.as_posix()} (--update-templates)')
            else:
                log.warning('  WARN %s differs from the repository template (left unchanged)', target)
    return pending


def templates_apply(  # noqa: PLR0913  (the journal and its two locations travel together)
    repo: Path, dest: Path, *, update: bool, journal: Journal, backups: Path, log: logging.Logger
) -> None:
    """Copy the missing templates into dest, and the differing ones when update is set.

    dest is a tree the installer owns: created as one, so the uninstaller deletes it whole.
    """
    root = repo / 'local-llm'
    ensure_dir(journal, dest, stop=dest.parent, tree_root=dest)
    for rel in template_files(repo):
        target = dest / rel
        if not target.exists() or (update and files_differ(root / rel, target)):
            log.info('  writing %s', target)
            ensure_dir(journal, target.parent, stop=dest.parent, tree_root=dest)
            record_file(journal, target, backups)
            shutil.copy2(root / rel, target)


def shell_pending(  # noqa: PLR0913  (each argument is one input of the comparison)
    shell: ShellConfigDto, bashrc: Path, block: str, user_env: UserEnvironment, *, update: bool, log: logging.Logger
) -> list[str]:
    """Pending: the .bashrc alias block and the wrappers entry at the front of the user Path."""
    pending: list[str] = []
    if shell['bashrc_aliases']:
        text = bashrc.read_text(encoding='utf-8') if bashrc.exists() else ''
        state = block_state(text, block)
        if state == 'absent':
            pending.append(f'append the local-llm alias block to {bashrc}')
        elif state == 'different':
            if update:
                pending.append(f'replace the local-llm alias block in {bashrc} (--update-templates)')
            else:
                log.warning(
                    '  WARN the local-llm alias block in %s differs from the repository (left unchanged)', bashrc
                )
    if shell['path_wrappers']:
        position = path_position(user_env.path_list(), WRAPPERS_PATH_ENTRY)
        if position is None:
            pending.append(f'prepend {WRAPPERS_PATH_ENTRY} to the user Path')
        elif position != 0:
            log.warning('  WARN %s is in the user Path but not first (left unchanged)', WRAPPERS_PATH_ENTRY)
    return pending


def shell_apply(  # noqa: PLR0913  (each argument is one input of the change)
    shell: ShellConfigDto, bashrc: Path, block: str, user_env: UserEnvironment, *, update: bool, journal: Journal
) -> None:
    """Write the alias block and prepend the wrappers directory to the user Path."""
    if shell['bashrc_aliases']:
        existed = bashrc.exists()
        text = bashrc.read_text(encoding='utf-8') if existed else ''
        state = block_state(text, block)
        if state == 'absent' or (state == 'different' and update):
            journal.add_once(
                {
                    'kind': 'bashrc-block',
                    'path': str(bashrc),
                    'created': not existed,
                    'previous_block': block_text(text),
                }
            )
            bashrc.parent.mkdir(parents=True, exist_ok=True)
            bashrc.write_text(block_apply(text, block), encoding='utf-8', newline='\n')
    if shell['path_wrappers']:
        entries = user_env.path_list()
        if path_position(entries, WRAPPERS_PATH_ENTRY) is None:
            user_env.set_path_list(path_prepend(entries, WRAPPERS_PATH_ENTRY))
            journal.add_once({'kind': 'user-path', 'entry': WRAPPERS_PATH_ENTRY})
            user_env.broadcast()
            user_env.refresh_process_path()


# ----------------------------------------------------------------------------- reverts both installers share


def _writable(function: Callable[[str], None], path: str, _exc_info: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    function(path)


def describe_file(entry: FileEntryDto) -> str:
    """'delete' for a file the installer created, 'restore' for one it replaced."""
    if entry['backup']:
        return f'restore {entry["path"]} from {entry["backup"]}'
    return f'delete {entry["path"]}'


def revert_file(entry: FileEntryDto, log: logging.Logger) -> bool:
    """Delete the file the installer wrote and put the replaced one back when there was one."""
    path = Path(entry['path'])
    if path.is_file():
        path.unlink()
    if entry['backup']:
        backup = Path(entry['backup'])
        if backup.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(backup), str(path))
        else:
            log.warning('  WARN the backup %s is missing; %s was not restored', backup, path)
    return True


def describe_dir_created(entry: DirCreatedEntryDto) -> str:
    """Whether the whole tree goes or only the directory, once empty."""
    if entry['tree']:
        return f'delete the directory {entry["path"]} and everything in it'
    return f'remove the directory {entry["path"]} (once empty)'


def revert_dir_created(entry: DirCreatedEntryDto, log: logging.Logger) -> bool:
    """Delete the directory the installer created.

    A tree goes whole, session data included: it is the environment this repository manages.
    Otherwise only an empty directory is removed; one that other programs filled in the meantime is
    kept and reported.
    """
    path = Path(entry['path'])
    if not path.exists():
        return True
    if entry['tree']:
        shutil.rmtree(path, onexc=_writable)
        return True
    try:
        path.rmdir()
    except OSError:
        log.warning('  WARN %s kept: it is not empty (delete it by hand if nothing else uses it)', path)
    return True


def revert_user_path(entry: UserPathEntryDto, user_env: UserEnvironment) -> bool:
    """Remove the entry the installer prepended to the user Path."""
    user_env.set_path_list(path_remove(user_env.path_list(), entry['entry']))
    return True


def describe_bashrc_block(entry: BashrcBlockEntryDto) -> str:
    """What happens to the .bashrc the installer wrote the alias block into."""
    if entry['created']:
        return f'delete {entry["path"]} (created by the installer)'
    if entry['previous_block']:
        return f'put the previous alias block back into {entry["path"]}'
    return f'remove the local-llm alias block from {entry["path"]}'


def revert_bashrc_block(entry: BashrcBlockEntryDto, log: logging.Logger) -> bool:
    """Delete the .bashrc the installer created, or take its block out of the one that existed."""
    path = Path(entry['path'])
    if entry['created']:
        path.unlink(missing_ok=True)
        return True
    if not path.is_file():
        log.warning('  WARN %s no longer exists', path)
        return True
    text = path.read_text(encoding='utf-8')
    previous = entry['previous_block']
    restored = block_apply(text, previous) if previous else block_remove(text)
    path.write_text(restored, encoding='utf-8', newline='\n')
    return True


# ----------------------------------------------------------------------------- verification outcomes

PROXY_DENIED_PROBE = 'https://api.openai.com'
PROXY_ALLOWED_PROBE = 'https://docs.python.org'
LOOPBACK_ADDRESSES = ('127.0.0.1', '::1')


@dataclass
class OutcomeDto:
    """One verification line: PASS, SKIP, WARN or FAIL, the check name and the detail."""

    status: OutcomeStatus
    name: str
    detail: str


def report_outcomes(results: list[OutcomeDto], log: logging.Logger, title: str) -> int:
    """Print one line per outcome and a summary under title; 1 when any FAIL."""
    for outcome in results:
        log.info('%-4s %s: %s', outcome.status, outcome.name, outcome.detail)
    counts = {status: sum(1 for r in results if r.status == status) for status in ('PASS', 'WARN', 'SKIP', 'FAIL')}
    log.info('%s: %s', title, ', '.join(f'{count} {status}' for status, count in counts.items()))
    return 1 if counts['FAIL'] else 0


def version_in(text: str) -> str | None:
    """The first x.y.z in text, or None."""
    match = re.search(r'(\d+\.\d+\.\d+)', text)
    return match.group(1) if match else None


def port_open(port: int) -> bool:
    """Whether something accepts connections on 127.0.0.1:port."""
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(('127.0.0.1', port)) == 0


def through_proxy(url: str) -> ProxyProbeDto:
    """What a HEAD through the proxy met: allowed with the code, or denied or offline with the reason."""
    proxy = f'http://127.0.0.1:{PROXY_PORT}'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    try:
        # The probe URLs are the https constants above; http_request() refuses any other scheme.
        with opener.open(http_request(url, 'HEAD'), timeout=20) as response:
            return ProxyProbeDto('allowed', str(response.status))
    except urllib.error.HTTPError as exc:
        exc.close()
        denied = exc.code == http.HTTPStatus.FORBIDDEN
        return ProxyProbeDto('denied' if denied else 'allowed', str(exc.code))
    except (urllib.error.URLError, OSError) as exc:
        text = str(exc)
        return ProxyProbeDto('denied' if '403' in text else 'offline', text)


def proxy_outcomes(denied: ProxyProbeDto, allowed: ProxyProbeDto) -> list[OutcomeDto]:
    """Outcomes for the two probes: a denied host must be refused, an allowed host must answer."""
    denied_kind, denied_detail = denied
    allowed_kind, allowed_detail = allowed
    if denied_kind == 'offline' and allowed_kind == 'offline':
        return [OutcomeDto('SKIP', 'proxy', f'offline: {allowed_detail}')]
    results: list[OutcomeDto] = []
    if denied_kind == 'denied':
        results.append(OutcomeDto('PASS', 'proxy deny', f'{PROXY_DENIED_PROBE} refused ({denied_detail})'))
    else:
        results.append(
            OutcomeDto('FAIL', 'proxy deny', f'{PROXY_DENIED_PROBE} not refused ({denied_kind} {denied_detail})')
        )
    if allowed_kind == 'allowed':
        results.append(OutcomeDto('PASS', 'proxy allow', f'{PROXY_ALLOWED_PROBE} reachable ({allowed_detail})'))
    elif allowed_kind == 'offline':
        results.append(OutcomeDto('SKIP', 'proxy allow', f'offline: {allowed_detail}'))
    else:
        results.append(OutcomeDto('FAIL', 'proxy allow', f'{PROXY_ALLOWED_PROBE} refused'))
    return results


def journal_outcome(path: Path) -> OutcomeDto:
    """The install journal at path is readable; its content is summarised."""
    if not path.exists():
        return OutcomeDto('SKIP', 'install journal', f'{path} absent: the installer recorded no change here')
    try:
        journal = Journal(path)
    except ConfigError as exc:
        return OutcomeDto('FAIL', 'install journal', str(exc))
    counts = Counter(entry['kind'] for entry in journal.entries)
    summary = ', '.join(f'{count} {kind}' for kind, count in sorted(counts.items()))
    return OutcomeDto('PASS', 'install journal', f'{len(journal.entries)} entries in {path} ({summary})')


def firewall_outcomes(runner: CommandRunner, rules: dict[str, Path]) -> list[OutcomeDto]:
    """Every outbound block rule of rules (display name -> program) exists and matches."""
    results: list[OutcomeDto] = []
    for name, program in rules.items():
        rule = firewall_rule(runner, name)
        if rule is None:
            results.append(OutcomeDto('FAIL', 'firewall', f"'{name}' missing"))
        elif not rule_matches(rule, program):
            results.append(OutcomeDto('WARN', 'firewall', f"'{name}' differs: {rule}"))
        else:
            results.append(OutcomeDto('PASS', 'firewall', f"'{name}' blocks {program}"))
    return results


def wrapper_outcomes(wrappers_bin: Path) -> list[OutcomeDto]:
    """`opencode` and `claude` resolve to the wrappers in wrappers_bin before anything else on PATH."""
    results: list[OutcomeDto] = []
    for command in ('opencode', 'claude'):
        found = shutil.which(command)
        inside = found is not None and os.path.normcase(str(Path(found).parent)) == os.path.normcase(str(wrappers_bin))
        if inside:
            results.append(OutcomeDto('PASS', f'{command} wrapper', found or ''))
        else:
            results.append(
                OutcomeDto(
                    'WARN',
                    f'{command} wrapper',
                    f'resolves to {found or "nothing"}; a machine-wide PATH entry or a new console may be needed',
                )
            )
    return results


# ----------------------------------------------------------------------------- shared context


# Covariant so that a step written against the protocols accepts a Context holding any implementation
# of them. The programs never reassign these two attributes after construction.
RunnerT_co = TypeVar('RunnerT_co', bound=CommandRunner, covariant=True, default=CommandRunner)
UserEnvT_co = TypeVar('UserEnvT_co', bound=UserEnvironment, covariant=True, default=UserEnvironment)


@dataclass
class Context(Generic[RunnerT_co, UserEnvT_co]):
    """Everything a step or a check needs: locations, configuration, log, command runners and options."""

    # The platform folder of the running program: its configuration, templates and scripts.
    repo: Path
    paths: Paths
    config: InstallConfigDto
    log: logging.Logger
    runner: RunnerT_co
    user_env: UserEnvT_co
    dry_run: bool = False
    replace_binaries: bool = False
    update_templates: bool = False
    models_from: Path | None = None
    secrets_file: Path | None = None
    log_file: Path | None = None
    only: set[StepName] = field(default_factory=set[StepName])
    skip: set[StepName] = field(default_factory=set[StepName])
    keep_models: bool = False
    _journal: Journal | None = field(default=None, init=False, repr=False)

    @property
    def secrets_path(self) -> Path:
        """The secrets file given on the command line, or the default location."""
        return self.secrets_file or self.paths.secrets_file

    @property
    def journal(self) -> Journal:
        """The install journal, loaded on first use."""
        if self._journal is None:
            self._journal = Journal(self.paths.journal)
        return self._journal

    def reload_journal(self) -> None:
        """Forget the loaded journal, after another process (the elevated phase) has written it."""
        self._journal = None


def python_args(script: Path) -> list[str]:
    """Command line that re-runs a repository script with this interpreter, isolated."""
    return [sys.executable, '-I', str(script)]
