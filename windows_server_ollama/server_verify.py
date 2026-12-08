"""Read-only verification of the shared local-LLM environment on a Windows Server.

Shared checks, which any user can run: both services run, Ollama answers with the pinned version on
loopback only, and the egress proxy refuses a denied host and passes an allowed one.

Machine checks, from an elevated console: every machine step of server_install.py has nothing pending;
the services keep their settings; the firewall rules and profiles; the folders above machine_root; the
machine journal.

User checks: the user steps of server_install.py, the wrappers on PATH, and the user journal.

Outcomes per line: PASS; SKIP (not applicable, with the reason); WARN (present but different, or a risk
the administrator accepted); FAIL. Exit status 1 when any FAIL.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

# -I keeps the script's own folder off sys.path: add it, and the shared modules next to it.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'shared'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import envsetup as es
import server_install as si

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from envtypes import Scope

type Check = Callable[[si.ServerContext], list[es.OutcomeDto]]


def in_scope(ctx: si.ServerContext, scope: Scope) -> si.ServerContext:
    """ctx, or a copy of it for scope: the steps read the journal of the context's scope."""
    return ctx if ctx.scope == scope else dataclasses.replace(ctx, scope=scope)


def step_outcomes(ctx: si.ServerContext, steps: Sequence[si.Step]) -> list[es.OutcomeDto]:
    """One outcome per install step: PASS when its check finds nothing pending, FAIL with what is."""
    results: list[es.OutcomeDto] = []
    for step in steps:
        name = f'step {step.name}'
        try:
            pending = step.check(ctx)
        except Exception as exc:  # one broken step must not hide the others
            results.append(es.OutcomeDto('FAIL', name, f'{type(exc).__name__}: {exc}'))
            continue
        if pending:
            results.append(es.OutcomeDto('FAIL', name, '; '.join(pending)))
        else:
            results.append(es.OutcomeDto('PASS', name, 'nothing pending'))
    return results


# ----------------------------------------------------------------------------- shared checks


def check_services_running(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Both services exist and run."""
    results: list[es.OutcomeDto] = []
    for service in (si.SERVICE_OLLAMA, si.SERVICE_PROXY):
        if not es.service_exists(ctx.runner, service):
            results.append(es.OutcomeDto('FAIL', service, 'the service does not exist'))
        elif not es.service_running(ctx.runner, service):
            results.append(es.OutcomeDto('FAIL', service, 'the service is not running'))
        else:
            results.append(es.OutcomeDto('PASS', service, 'running'))
    return results


def check_ollama_api(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Ollama answers with the pinned version, and listens on loopback only."""
    api = es.api_version()
    if api is None:
        return [es.OutcomeDto('FAIL', 'ollama server', f'not answering on {es.OLLAMA_API}')]
    pinned = ctx.config['ollama']['version']
    results = [
        es.OutcomeDto('PASS', 'ollama version', api)
        if api == pinned
        else es.OutcomeDto('FAIL', 'ollama version', f'{api}; pinned {pinned}')
    ]
    addresses = es.listening_addresses(ctx.runner, es.OLLAMA_PORT)
    foreign = [address for address in addresses if address not in es.LOOPBACK_ADDRESSES]
    if foreign:
        detail = f'listening on {", ".join(addresses)}; loopback only is expected'
        results.append(es.OutcomeDto('FAIL', 'ollama listener', detail))
    else:
        results.append(es.OutcomeDto('PASS', 'ollama listener', ', '.join(addresses) or '127.0.0.1'))
    return results


def check_proxy(_ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """The shared proxy refuses a denied host and passes an allowed one; it is never started here."""
    if not es.port_open(es.PROXY_PORT):
        detail = f'nothing listens on 127.0.0.1:{es.PROXY_PORT}; the service {si.SERVICE_PROXY} should'
        return [es.OutcomeDto('FAIL', 'proxy', detail)]
    return es.proxy_outcomes(es.through_proxy(es.PROXY_DENIED_PROBE), es.through_proxy(es.PROXY_ALLOWED_PROBE))


# ----------------------------------------------------------------------------- machine checks


def check_machine_steps(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Every machine step has nothing pending."""
    return step_outcomes(in_scope(ctx, 'machine'), si.MACHINE_STEPS)


def check_service_settings(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Each existing service has the settings the installer gives it, LocalService as its account included."""
    machine_ctx = in_scope(ctx, 'machine')
    results: list[es.OutcomeDto] = []
    for service, settings in si.service_settings(machine_ctx).items():
        if not es.service_exists(ctx.runner, service):
            continue  # check_services_running reports it
        differing = si.differing_settings(machine_ctx, service, settings)
        name = f'{service} settings'
        if differing:
            results.append(es.OutcomeDto('FAIL', name, 'differ: ' + ', '.join(differing)))
        else:
            results.append(es.OutcomeDto('PASS', name, f'as configured, running as {si.SERVICE_ACCOUNT}'))
    return results


def check_firewall_rules(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Every configured outbound block rule exists and matches."""
    return es.firewall_outcomes(ctx.runner, si.firewall_rules(ctx))


def check_firewall_profiles(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Every firewall profile is on, and Group Policy lets the local rules apply."""
    problems = si.firewall_profiles_ignoring_local_rules(ctx.runner)
    return problems or [es.OutcomeDto('PASS', 'firewall profile', 'every profile is on and applies local rules')]


def check_parent_folders(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Only the system accounts can rename the folders above machine_root (a WARN: an accepted risk, S10)."""
    problems = si.parent_writer_problems(ctx)
    if problems:
        return [es.OutcomeDto('WARN', 'folders above the root', problem) for problem in problems]
    detail = f'only the system accounts can rename the folders above {ctx.machine.root}'
    return [es.OutcomeDto('PASS', 'folders above the root', detail)]


def check_machine_journal(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """The machine journal that server_uninstall.py reverts from is readable."""
    return [es.journal_outcome(ctx.machine.journal)]


# ----------------------------------------------------------------------------- user checks


def check_user_steps(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """Every user step has nothing pending."""
    return step_outcomes(in_scope(ctx, 'user'), si.USER_STEPS)


def check_wrappers(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """`opencode` and `claude` resolve to the wrappers in ~/local-llm/bin."""
    if not ctx.config['shell']['path_wrappers']:
        return [es.OutcomeDto('SKIP', 'wrappers', 'shell.path_wrappers is off')]
    return es.wrapper_outcomes(ctx.paths.wrappers_bin)


def check_user_journal(ctx: si.ServerContext) -> list[es.OutcomeDto]:
    """This user's journal that server_uninstall.py reverts from is readable."""
    return [es.journal_outcome(ctx.paths.journal)]


SHARED_CHECKS: list[Check] = [check_services_running, check_ollama_api, check_proxy]
MACHINE_CHECKS: list[Check] = [
    check_machine_steps,
    check_service_settings,
    check_firewall_rules,
    check_firewall_profiles,
    check_parent_folders,
    check_machine_journal,
]
USER_CHECKS: list[Check] = [check_user_steps, check_wrappers, check_user_journal]


def checks_for(scope: Scope | None) -> list[Check]:
    """The shared checks, then those of scope; both scopes when scope is None."""
    checks = list(SHARED_CHECKS)
    if scope in (None, 'machine'):
        checks += MACHINE_CHECKS
    if scope in (None, 'user'):
        checks += USER_CHECKS
    return checks


def run_checks(ctx: si.ServerContext, scope: Scope | None) -> int:
    """Run the checks of scope, print one line per outcome and a summary; 1 when any FAIL."""
    results: list[es.OutcomeDto] = []
    for check in checks_for(scope):
        try:
            results.extend(check(ctx))
        except Exception as exc:  # one broken check must not hide the others
            name = getattr(check, '__name__', repr(check))
            results.append(es.OutcomeDto('FAIL', name, f'{type(exc).__name__}: {exc}'))
    return es.report_outcomes(results, ctx.log, 'verify')


class ServerVerifyArgsDto(argparse.Namespace):
    """The parsed command line of server_verify.py."""

    scope: Scope | None
    config: Path
    home: Path
    log_file: Path | None


def build_parser() -> argparse.ArgumentParser:
    """The command line of server_verify.py."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        '--scope',
        choices=('machine', 'user'),
        help='default: both from an elevated console, the user checks otherwise',
    )
    parser.add_argument('--config', type=Path, default=si.HERE / 'install.config.json')
    parser.add_argument('--home', type=Path, default=Path(os.environ.get('USERPROFILE', Path.home())))
    parser.add_argument('--log-file', type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Verify the machine installation and this user's; 0 when nothing FAILs."""
    args = build_parser().parse_args(argv, namespace=ServerVerifyArgsDto())
    log = es.setup_logging(args.log_file)
    scope: Scope | None = args.scope if args.scope is not None or es.is_admin() else 'user'
    try:
        config = es.load_server_config(args.config)
    except es.ConfigError as exc:
        log.error('ERROR %s', exc)
        return 1
    ctx = si.ServerContext(
        repo=si.HERE,
        config=config,
        config_file=args.config,
        paths=es.Paths(args.home),
        log=log,
        runner=es.Runner(log),
        user_env=es.UserEnv(),
        scope=scope or 'machine',
    )
    return run_checks(ctx, scope)


if __name__ == '__main__':
    sys.exit(main())
