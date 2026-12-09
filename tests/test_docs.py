"""The documentation and the code must not drift apart: options, configuration keys, the plan's draft, the guide."""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

from conftest import PINNED, REPO, WINDOWS11, nested, raw_config

import envsetup as es
import envtypes
import install
import uninstall
import verify

if TYPE_CHECKING:
    import argparse

    from envtypes import JsonObject, JsonValue

README = (WINDOWS11 / 'README.md').read_text(encoding='utf-8')
PLAN = (WINDOWS11 / 'plan-repo-to-install.md').read_text(encoding='utf-8')
DEVELOPMENT = (REPO / 'development.md').read_text(encoding='utf-8')
# What a backticked token must end in to count as a file: `typing.Any` and `--home` are not files.
FILE_SUFFIXES = {'.py', '.cmd', '.ps1', '.yml', '.yaml', '.toml', '.json'}
# The gates `make qa` is documented to run.
QA_TOOLS = ('ruff', 'pyright', 'pyrefly', 'pytest', 'bandit', 'pip-audit', 'osv-scanner', 'gitleaks')
PROGRAMS = {
    'windows11/install.py',
    'windows11/verify.py',
    'windows11/uninstall.py',
    'windows11/ollama_pull.py',
    'shared/envsetup.py',
    'shared/envtypes.py',
}
# Options the README does not need to teach: defaults, the elevated child and the log location.
INTERNAL_OPTIONS = {'--help', '--config', '--secrets-file', '--phase', '--log-file'}


def key_structure(value: JsonValue) -> JsonValue:
    """The nested key structure of a JSON object, values dropped."""
    if isinstance(value, dict):
        return {key: key_structure(sub) for key, sub in value.items()}
    return None


def long_options(parser: argparse.ArgumentParser) -> set[str]:
    return {option for action in parser._actions for option in action.option_strings if option.startswith('--')}


def test_readme_documents_every_user_facing_option() -> None:
    for parser in (install.build_parser(), uninstall.build_parser(), verify.build_parser()):
        for option in sorted(long_options(parser) - INTERNAL_OPTIONS):
            assert f'`{option}`' in README or f' {option}' in README, option


def test_readme_names_the_configuration_keys_it_tells_the_reader_to_review() -> None:
    schema_keys = {key for path in _paths(es.CONFIG_SCHEMA) for key in path}
    for key in ('models', 'install_optional', 'firewall', 'shell', 'confidential_roots', 'cloud', 'install_harnesses'):
        assert key in schema_keys
        assert f'`{key}`' in README or f'"{key}"' in README, key


def test_the_plan_draft_configuration_is_valid_and_has_the_same_keys() -> None:
    block = PLAN.split('## Appendix B: install.config.json draft', 1)[1].split('```json\n', 1)[1].split('```', 1)[0]
    draft: JsonObject = json.loads(block)
    es.validate_config(draft, es.CONFIG_SCHEMA)
    assert key_structure(draft) == key_structure(raw_config())
    assert nested(draft, 'tools')['python_for_proxy'] == PINNED['tools']['python_for_proxy']


def test_the_plan_lists_every_journal_kind_and_every_verify_check() -> None:
    journal_section = PLAN.split('### 2.9 Reverting: the install journal', 1)[1].split('## 3.', 1)[0]
    for kind in es.JOURNAL_SCHEMAS:
        assert f'`{kind}`' in journal_section, kind
    appendix = PLAN.split('## Appendix D: what verify.py checks', 1)[1]
    rows = [line for line in appendix.splitlines() if line.startswith('| ') and line[2].isdigit()]
    assert len(rows) == len(verify.CHECKS)


def test_the_python_version_is_the_same_everywhere() -> None:
    version = PINNED['tools']['python_for_proxy']
    assert (REPO / '.python-version').read_text(encoding='utf-8').startswith(version)
    for name in ('install.cmd', 'verify.cmd', 'uninstall.cmd', 'ollama-pull.cmd', 'local-llm/ensure-proxy.cmd'):
        assert f'--python {version}' in (WINDOWS11 / name).read_text(encoding='utf-8'), name
    assert f'uv python install {version}' in README


def documented_paths(text: str) -> set[str]:
    """Every repository path a guide names: backticked tokens that look like files, and scripts it runs."""
    tokens = [code.split()[0] for code in re.findall(r'`([^`\n]+)`', text)]
    named = {
        token
        for token in tokens
        if '\\' not in token and ('/' in token or token.startswith('.') or Path(token).suffix in FILE_SUFFIXES)
    }
    scripts = {script.replace('\\', '/') for script in re.findall(r'-File (\S+)', text)}
    # .git/ is a property of the clone, not of the repository's content.
    return {path for path in named | scripts if not path.startswith('.git/')}


def test_the_readme_points_to_the_development_guide() -> None:
    assert '`development.md`' in README


def test_the_development_guide_names_only_existing_make_targets() -> None:
    documented = set(re.findall(r'(?:`|^ +)make ([a-z][a-z-]*)', DEVELOPMENT, flags=re.MULTILINE))
    targets = set(
        re.findall(r'^([a-z][a-z0-9-]*):', (REPO / 'Makefile').read_text(encoding='utf-8'), flags=re.MULTILINE)
    )
    assert documented
    assert documented <= targets, documented - targets


def test_the_development_guide_names_only_existing_paths() -> None:
    paths = documented_paths(DEVELOPMENT)
    assert paths
    for path in sorted(paths):
        assert any(REPO.glob(path)) or any((REPO / 'tests').rglob(path)), path


def test_the_development_guide_names_only_existing_vm_scenarios() -> None:
    script = (REPO / 'tests' / 'e2e' / 'vm-e2e.ps1').read_text(encoding='utf-8')
    validate_set = re.search(r'ValidateSet\(([^)]*)\)', script)
    assert validate_set is not None
    allowed = set(re.findall(r"'(\w+)'", validate_set.group(1)))
    documented = set(re.findall(r'-Scenario (\w+)', DEVELOPMENT))
    assert documented
    assert documented == allowed


def test_make_qa_runs_the_gates_the_development_guide_lists() -> None:
    makefile = (REPO / 'Makefile').read_text(encoding='utf-8')
    for tool in QA_TOOLS:
        assert tool in DEVELOPMENT, tool
        assert tool in makefile, tool


def test_the_type_rules_in_the_development_guide_hold() -> None:
    for name in ('JsonValue', 'JournalKind', 'JournalEntryDto'):
        assert f'`{name}`' in DEVELOPMENT, name
        assert hasattr(envtypes, name), name
    assert '`Journal`' in DEVELOPMENT
    assert hasattr(es, 'Journal')
    assert 'two `match` statements' in DEVELOPMENT.replace('\n', ' ')
    assert (WINDOWS11 / 'uninstall.py').read_text(encoding='utf-8').count("match entry['kind']:") == 2
    assert '`typing.Any` is banned' in DEVELOPMENT
    assert '"typing.Any"' in (REPO / 'ruff.toml').read_text(encoding='utf-8')
    assert 'strict mode on the programs' in DEVELOPMENT.replace('\n', ' ')
    strict = set(json.loads((REPO / 'pyrightconfig.json').read_text(encoding='utf-8'))['strict'])
    assert strict >= PROGRAMS, PROGRAMS - strict


def _paths(schema: es.Schema, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    paths: list[tuple[str, ...]] = []
    if isinstance(schema, dict):
        for key, sub in schema.items():
            paths.append((*prefix, key))
            paths.extend(_paths(sub, (*prefix, key)))
    return paths


def test_the_manual_server_install_uses_the_pins_names_and_paths_of_the_configuration() -> None:
    manual = (REPO / 'docs' / 'host-manual-install.md').read_text(encoding='utf-8')
    config = json.loads((REPO / 'windows_server_ollama' / 'install.config.json').read_text(encoding='utf-8'))
    ollama, nssm, harness, models = config['ollama'], config['nssm'], config['harness'], config['models']
    expected = [
        config['machine_root'],
        ollama['url'],
        ollama['zip_sha256'],
        nssm['url'],
        nssm['zip_sha256'],
        str(PureWindowsPath(nssm['exe_in_zip'])),  # the doc writes it as a Windows path
        nssm['exe_sha256'],
        *(value for pin in harness.values() for key, value in pin.items() if key != 'version'),
        *models['pull'],
        *models['optional_pull'],
        *models['create'],
        *models['optional_create'],
        *(Path(path).name for path in [*models['create'].values(), *models['optional_create'].values()]),
        *(f'{name}={value}' for name, value in ollama['service_env'].items()),
        f'uv python install {config["tools"]["python_for_proxy"]}',
        'local-llm-ollama',
        'local-llm-egress-proxy',
        es.RULE_OPENCODE,
        es.RULE_CLAUDE,
        es.RULE_RUNNER,
        es.RULE_OLLAMA_SERVER,
        es.SID_SYSTEM,
        es.SID_ADMINISTRATORS,
        es.SID_USERS,
        es.SID_LOCAL_SERVICE,
    ]
    missing = [value for value in expected if value not in manual]
    assert not missing, missing
    for key in ollama['server_json']:
        assert f'`"{key}`"' in manual, key


LLAMACPP = REPO / 'windows_server_llamacpp'


def test_the_llamacpp_guide_uses_the_pins_names_and_paths_of_its_configuration() -> None:
    manual = (LLAMACPP / 'manual-install.md').read_text(encoding='utf-8')
    config = json.loads((LLAMACPP / 'install.config.json').read_text(encoding='utf-8'))
    llama, service = config['llamacpp'], config['service']
    expected = [
        config['machine_root'],
        config['ollama_variant_root'],
        f'{config["minimum_free_gb"]} GB free',
        llama['url'],
        llama['zip_sha256'],
        f'`{llama["build"]}`',
        service['name'],
        service['display_name'],
        f'{service["host"]}:{service["port"]}',
        f'--host {service["host"]} --port {service["port"]}',
        config['firewall_rule'],
        es.SID_SYSTEM,
        es.SID_ADMINISTRATORS,
        es.SID_USERS,
        es.SID_LOCAL_SERVICE,
    ]
    for name, model in config['models'].items():
        expected += [
            name,
            model['sha256'],
            str(model['size']),
            f'{model["repo"]}/resolve/{model["commit"]}/{model["file"]}',
            f'"$Root\\models\\{model["file"]}"',
        ]
    missing = [value for value in expected if value not in manual]
    assert not missing, missing


def test_the_llamacpp_presets_launchers_and_benchmark_follow_its_configuration() -> None:
    config = json.loads((LLAMACPP / 'install.config.json').read_text(encoding='utf-8'))
    root = config['machine_root'].replace('\\', '/')
    presets = configparser.ConfigParser(interpolation=None)
    presets.read(LLAMACPP / 'machine' / 'models.ini', encoding='utf-8')
    assert [s for s in presets.sections() if s != '*'] == list(config['models'])
    for name, model in config['models'].items():
        assert presets[name]['model'] == f'{root}/models/{model["file"]}', name

    port, default = config['service']['port'], config['default_model']
    opencode = json.loads((LLAMACPP / 'local-llm' / 'opencode' / 'config' / 'opencode' / 'opencode.json').read_bytes())
    provider = opencode['provider']['llamacpp']
    assert provider['options']['baseURL'] == f'http://127.0.0.1:{port}/v1'
    assert list(provider['models']) == list(config['models'])
    assert opencode['model'] == opencode['small_model'] == f'llamacpp/{default}'
    claude = (LLAMACPP / 'local-llm' / 'claude-llamacpp.cmd').read_bytes().decode('utf-8')  # keeps its CRLF
    assert f'set ANTHROPIC_BASE_URL=http://127.0.0.1:{port}\r\n' in claude
    assert f'set LOCAL_LLM_MODEL={default}\r\n' in claude
    context = presets['*']['ctx-size']
    assert f'set LOCAL_LLM_CONTEXT={context}\r\n' in claude
    assert all(m['limit']['context'] == int(context) for m in provider['models'].values())

    bench = (LLAMACPP / 'bench-llamacpp.ps1').read_text(encoding='ascii')
    assert f"[string]$LlamaRoot = '{config['machine_root']}'" in bench
    assert f"[string]$OllamaRoot = '{config['ollama_variant_root']}'" in bench
    assert f'[int]$LlamaPort = {port}' in bench

    agents = Path('opencode', 'config', 'opencode', 'AGENTS.md')
    ollama_agents = (REPO / 'windows_server_ollama' / 'local-llm' / agents).read_bytes()
    assert (LLAMACPP / 'local-llm' / agents).read_bytes() == ollama_agents
