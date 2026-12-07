# Plan: the installer on a multi-user Windows Server

Date: 2026-12-04. The Windows 11 installer and its plan (`../windows11/plan-repo-to-install.md`,
cited below as "the Windows 11 plan") are the starting point; this document records only what differs.

## Next step

Branch `refactor/platform-folders`, none of this work committed yet (PR 1 is commit `52e900a`). Pick up at
the first unticked step. Each step can be finished and checked on its own; tick it here when it is done.

1. [x] **Bring `windows_server/` under the gates.** Done 2026-12-07.
   - `windows_server/server_install.py` is in ruff's `src`, and in pyright (`include`, `strict`,
     `extraPaths`) and pyrefly.
   - `windows_server/machine/` is excluded wherever `local-llm/` is: ruff, pyright, pyrefly,
     `.coveragerc`, pre-commit, and `.gitattributes` (`-text`). bandit takes the bare name `machine`,
     because a path with a slash does not match on Windows.
   - ruff, ruff format and bandit are clean, and the 175 tests pass.
   - pyright and pyrefly each report one error: `import server_verify` in `server_install.main`. Step 2
     clears it.
2. [ ] **Write `windows_server/server_verify.py`** with `run_checks(ctx, scope) -> int`.
   `server_install.main` already imports it, so the installer cannot finish a real run without it.
   - Machine checks: the two services exist, run, and run as LocalService; the Ollama version and its
     loopback-only listener; the ACLs of section 3; `server.json`; the models; the firewall rules; Group
     Policy; the proxy probes (`es.proxy_outcomes`); the machine journal.
   - User checks: the templates, `machine-root.cmd`, the wrappers, the Path entry, `.bashrc`, the user
     journal.
   - Report through `es.report_outcomes`.
3. [ ] **Write `windows_server/server_uninstall.py`**, modelled on `windows11/uninstall.py`. It reuses the
   shared `es.revert_*` functions for the kinds of section 5.
   - The machine scope first lists the `local-llm` folders it finds under `C:\Users`.
   - It keeps `data` when `--keep-models` is given.
   - At the end it removes the `state` directory and the empty parents of `<root>` it created.
4. [ ] **Tests** in `tests/test_server_*.py`:
   - extend `FakeMachine` for `nssm.exe` and `sc.exe`;
   - state the laws for both scopes: done stays done, a dry run changes nothing, install then uninstall
     restores the machine;
   - check the server schema against `ServerConfigDto` in `tests/test_types.py`;
   - check that the templates the two platforms share are identical;
   - cover this document in `test_docs.py`.
5. [ ] **Docs**:
   - `windows_server/README.md`: the prerequisites without winget, the two scopes, the caveats of section 7;
   - the Windows Server row in the root `README.md`;
   - `development.md`;
   - the description in `pyproject.toml`.
6. [ ] **CI**: a `windows-2022` e2e job: machine install with the models skipped, user install, verify,
   user uninstall, machine uninstall.
7. [ ] **`make qa`**, then hand the user the commands, in order:
   - `git checkout -b feat/windows-server`;
   - `git add -A`, then `git status`;
   - `git commit -e -m ...`;
   - the push, and an explicit PR title.

Status on 2026-12-04:

- The shared code is in place, and the Windows 11 installer runs on it unchanged (175 tests green).
- `server_install.py` passes ruff and strict pyright, apart from its import of the missing
  `server_verify`. The configuration, the user templates and the `.cmd` files exist too.
- Nothing has run on a server yet.

## 1. Target

A domain-joined Windows Server 2022 (build 20348) or later, with several users signed in over RDP, and
direct outbound internet access. Every user shares one Ollama and one set of models.

What differs from the Windows 11 laptop, and what each difference forces:

| On the server | Consequence |
|---|---|
| No winget, no Microsoft Store | Ollama comes from its standalone zip and NSSM from its zip, each with a pinned SHA-256. The cloud harnesses are not installed |
| Several users | Everything machine-wide is installed once, by an administrator, under one root. Each user's install only writes to their own profile |
| One Ollama for everyone | Ollama runs as a Windows service, not as the tray app. It has no settings database and no HKCU variables |
| Firewall rules and ports are machine-wide | One rule set covers every user. One proxy on 127.0.0.1:8899 serves every user |
| Domain Group Policy | The policy may stop local firewall rules from applying: the preflight warns about it |
| A data drive inherits a broad ACL | Each directory under the root gets an ACL of its own |

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| S1 | Two scopes: `--scope machine` (once, elevated) and `--scope user` (each user, never elevated) | Only the machine scope needs Administrator rights, and it runs once |
| S2 | Every machine-wide path lives under `machine_root`, `E:\projects\production\local-llm` by default | User decision: a data drive, one place to back up and to clean up |
| S3 | Ollama and the egress proxy run as NSSM services, `local-llm-ollama` and `local-llm-egress-proxy`, as `NT AUTHORITY\LocalService`, start Automatic, `AppExit Default Restart` | User decision for NSSM. LocalService is the least-privileged built-in account that can run a program at boot |
| S4 | The service names carry no company prefix | User decision |
| S5 | The proxy is shared, and the user launchers only check that it listens | A second per-user proxy cannot bind the same port, and a user must not be able to stop everyone's proxy |
| S6 | The Python that runs the proxy and the user installer is installed by uv into `<root>\python` (`--no-bin --no-registry`) | A user needs neither uv nor an elevated console. The service needs a Python that does not live in any profile |
| S7 | The machine install copies the installer to `<root>\installer` | Users run `install-user.cmd` from there, on the shared Python, with the configuration the administrator used |
| S8 | `ollama.exe` (the service) is blocked by its own firewall rule; the models step lifts that rule for the pull only | The same rule the Windows 11 plan uses; the pull happens inside the elevated machine run |
| S9 | The templates the two platforms share are copied, not moved to `shared/`; a test is to hold them identical | Each platform folder stays self-contained, and the Windows 11 templates keep matching the live `~/local-llm` |

## 3. Machine layout

```text
<root>\ollama\          ollama.exe, lib\ollama\llama-server.exe (the standalone zip)
<root>\nssm\nssm.exe    the 64-bit build of the pinned zip
<root>\python\          uv-managed Python 3.14 (cpython-3.14-windows-x86_64-none\python.exe)
<root>\bin\             opencode.exe, claude.exe, the same pins as on Windows 11
<root>\proxy\           egress_proxy.py, egress-denylist.txt, egress.log
<root>\data\ollama\     the service's USERPROFILE: .ollama\server.json, models\
<root>\logs\            the services' standard output and error
<root>\installer\       windows_server\ and shared\, copied for the users
<root>\state\           the machine journal and its backups
```

ACLs, set with `icacls /inheritance:r` and SIDs, so they hold on a localised Windows:

| Directory | Full control | Modify | Read and execute |
|---|---|---|---|
| `ollama`, `nssm`, `python`, `bin`, `proxy`, `installer` | SYSTEM, Administrators | | Users, LocalService |
| `data`, `logs` | SYSTEM, Administrators | LocalService | |
| `state` | SYSTEM, Administrators | | |
| `proxy\egress.log` (the file) | SYSTEM, Administrators | LocalService | |

`egress_proxy.py` writes `egress.log` next to itself and is not edited (the Windows 11 plan keeps it as a
deployed template). That is why the log is in `proxy\`, with an ACL of its own, and not in `logs\`.

## 4. Steps

### 4.1 Machine scope (`server_install.py --scope machine`)

| Step | Pending when | Action |
|---|---|---|
| `directories` | a directory of section 3 is missing, or another account can change it | create it, record it as a tree, set its ACL |
| `python` | `<root>\python\cpython-3.14-…\python.exe` is missing | `uv python install 3.14 --install-dir <root>\python --no-bin --no-registry` |
| `ollama` | `ollama.exe` is missing or not the pinned version | download and verify the zip, stop the service, unpack in place |
| `nssm` | `nssm.exe` is missing or its SHA-256 differs | download and verify the zip, verify the executable, write it |
| `binaries` | a harness binary is missing or its SHA-256 differs | download, verify, copy (`es.stage_binary`, shared with Windows 11) |
| `proxy` | a proxy file is missing (differing only with `--update-templates`), or the log is missing or writable by others | copy, create the log with its ACL, restart the proxy service if a file changed |
| `ollama-config` | a `server_json` key differs | merge into `<root>\data\ollama\.ollama\server.json`, restart the service |
| `installer` | a file of the copy is missing or differs | copy this folder (without `logs`), `shared\envsetup.py`, `shared\envtypes.py` and the configuration in use |
| `services` | a service is missing, stopped, or (only when this installer created it) set differently | `nssm install` and `nssm set` for each parameter, then start; wait for Ollama's API |
| `models` | a tag of `models` is missing from `ollama list` | lift the `ollama.exe` rule if it is enabled, pull, put the rule back; create the derived tags |
| `firewall` | a configured rule is missing | add it; a rule that exists but differs is reported, not changed |

NSSM settings of the two services:

| Parameter | `local-llm-ollama` | `local-llm-egress-proxy` |
|---|---|---|
| `Application`, `AppParameters` | `<root>\ollama\ollama.exe serve` | `<root>\python\…\python.exe -I "<root>\proxy\egress_proxy.py" --port 8899` |
| `AppDirectory` | `<root>\data\ollama` | `<root>\proxy` |
| `AppEnvironmentExtra` | `OLLAMA_HOST=127.0.0.1:11434`, `OLLAMA_MODELS=<root>\data\ollama\models`, `USERPROFILE=<root>\data\ollama`, and `ollama.service_env` | |
| `AppStdout`, `AppStderr` | `<root>\logs\ollama.log` | `<root>\logs\egress-proxy.log` |
| `ObjectName`, `Start`, `AppExit Default`, `DisplayName` | LocalService, `SERVICE_AUTO_START`, `Restart`, `local-llm Ollama` | the same, `local-llm egress proxy` |

`nssm get` prints UTF-16 when redirected; `nssm_lines` drops the NUL bytes and the byte-order mark.

Firewall rules: the Windows 11 display names, with the programs under `<root>`: `opencode.exe`,
`claude.exe`, `llama-server.exe` (`block_harness_and_runner`) and `ollama.exe` (`block_ollama_server`).
There is no Ollama app, so its rule is not used.

### 4.2 User scope (`server_install.py --scope user`)

| Step | Action |
|---|---|
| `local-llm` | copy the user templates to `~/local-llm`; create the profile directories (`opencode\data`, `cache`, `state`, `claude\config`); write `.claude.json` from its template, `confidential-roots.txt` from `shell.confidential_roots`, and `machine-root.cmd`, which sets `LOCAL_LLM_ROOT` for the launchers |
| `shell` | the `.bashrc` alias block and the wrappers entry at the front of the user Path (`es.shell_pending` and `es.shell_apply`, shared with Windows 11) |

The user launchers (`opencode-local.cmd`, `claude-local.cmd`) are the Windows 11 ones with two changes:
they call `machine-root.cmd`, and they start the binaries from `%LOCAL_LLM_ROOT%\bin`. `ensure-proxy.cmd`
only checks that 127.0.0.1:8899 listens and then sets the proxy variables. The cloud wrappers say "cloud
profile not installed".

### 4.3 Preflight

Machine scope, each a stop:

- Windows Server 2022 or later: `product_type` is not 1, and the build is at least 20348; 64-bit.
- An elevated console.
- `machine_root` is absolute and lies on a fixed local drive (`GetDriveTypeW` = 3): a service starting
  at boot cannot wait for a network or removable drive.
- The program does not run from under `machine_root`: the machine scope runs from a clone.
- No directory of section 3 exists unless the machine journal recorded it.
- `uv` is on PATH while the shared Python is missing.
- On a first install: the download hosts answer, and the root's drive has `minimum_free_gb` free
  (`minimum_free_gb_with_optional` with the optional models). Later runs only warn about space.

Warnings: a firewall profile that is off, and a profile whose Group Policy sets
`AllowLocalFirewallRules` to false (`Get-NetFirewallProfile -PolicyStore ActiveStore`). Either way the
block rules exist but do nothing.

User scope: the two binaries exist under `<root>\bin` (stop), the process runs as the session user
(stop), and the shared proxy listens (warning).

### 4.4 Installation sequence

`docs/host-manual-install.md` gives the administrator's part below (steps 1 to 6) as PowerShell to paste by
hand: one block for each machine step of section 4.1, each with its check.

The administrator installs once per server, and then each user installs once. This sequence is what
`README.md` will teach (step 5 of "Next step"). Steps 6 and 9 need `server_verify.py`, and removal needs
`server_uninstall.py`; neither exists yet.

The administrator, once:

1. Check the server: Windows Server 2022 or later, 64-bit; a fixed local drive for `machine_root` with
   `minimum_free_gb` free (40 GB, or 70 GB with the optional models); at least 32 GB of RAM; outbound
   HTTPS to `github.com`, `ollama.com`, `downloads.claude.ai` and `nssm.cc`; AppLocker or WDAC allowing
   executables under `machine_root`; Group Policy applying local firewall rules (section 4.3).
2. Install Git for Windows and uv with their own installers, since there is no winget.
3. Clone the repository outside `machine_root`, for example to `C:\src\my-opencode-ollama-environment`.
4. Review `windows_server\install.config.json`: `machine_root`, `models.install_optional` and the pins.
   Put the real `shell.confidential_roots` in a private copy and pass it with `--config`; every user's
   install uses that configuration, because `machine_root\installer` gets a copy of it.
5. From an elevated console: `windows_server\install-machine.cmd --dry-run`, read what is pending, then
   `windows_server\install-machine.cmd`. It runs the eleven machine steps of section 4.1, including the
   model download, and then the checks. Each run writes a log under `windows_server\logs`.
6. Check that `sc query local-llm-ollama` and `sc query local-llm-egress-proxy` show RUNNING, and run
   `windows_server\verify.cmd --scope machine`.

Each user, once, in their own session, without elevation:

7. `E:\projects\production\local-llm\installer\windows_server\install-user.cmd --dry-run`, then the
   same without `--dry-run`. It runs on the server's shared Python, so the user needs neither uv nor Git.
8. Open a new console, so that the Path entry and the aliases apply.
9. `verify.cmd` from the same folder checks the user installation. Then `opencode` or `claude` inside a
   confidential folder starts the local profile; `opencode-local` and `claude-local` start it anywhere.

Later:

- Updates: the administrator changes the pins in the configuration and runs `install-machine.cmd`
  again. A user runs `install-user.cmd --update-templates` when the templates changed.
- Removal: each user runs `uninstall-user.cmd --yes`, then the administrator runs
  `uninstall-machine.cmd --yes` from the clone, elevated. Without `--yes` both only list what they
  would revert.

## 5. Journals

The machine journal is `<root>\state\install-journal.json`, with its backups in `<root>\state\backups`.
Each user's journal is the Windows 11 one, in `%LOCALAPPDATA%`. The format, `add_once` and the
newest-first revert are those of the Windows 11 plan, section 2.9.

| Kind | Scope | Recorded by | Revert |
|---|---|---|---|
| `dir-created` (tree false) | machine | `directories`: the topmost missing parent of `<root>` | removed once empty, after the state directory |
| `dir-created` (tree true) | machine | `directories`: each directory of section 3 except `state` | deleted whole |
| `service` | machine | `services` | `sc.exe stop`, wait up to 30 seconds, `sc.exe delete` |
| `model` | machine | `models` | `ollama rm`, unless `--keep-models` |
| `firewall-rule` | machine | `firewall` | `Remove-NetFirewallRule` |
| `dir-created`, `file` | user | `local-llm` | as on Windows 11 |
| `bashrc-block`, `user-path` | user | `shell` | as on Windows 11 |

The `state` directory holds the journal itself, so it is never recorded; the uninstaller removes it
last, once the journal is empty.

## 6. Repository

```text
windows_server/
  install-machine.cmd    server_install.py --scope machine, through uv, from a clone
  uninstall-machine.cmd  server_uninstall.py --scope machine
  install-user.cmd       on <root>\python when run from <root>\installer, through uv from a clone
  uninstall-user.cmd     the same, for server_uninstall.py --scope user
  verify.cmd             the same, for server_verify.py
  server_install.py      both scopes (section 4)
  install.config.json    machine_root, the pins (Ollama zip, NSSM, the two binaries), models, firewall, shell
  machine/               egress_proxy.py, egress-denylist.txt, the two Modelfiles: identical to windows11/local-llm
  local-llm/             the user templates: the three server launchers, and bin/*.cmd and the two
                         harness configurations identical to windows11/local-llm
  home/bashrc.local-llm  identical to windows11/home
```

Shared with Windows 11, in `shared/envsetup.py`: the server configuration schema and `load_server_config`,
`pinned_binaries` and `stage_binary`, the ACL helpers (`protect_dir`, `grant_modify`, `protect_file`,
`acl_writer_sids`), the service helpers (`service_exists`, `service_running`, `remove_service`),
`ensure_dir` and `record_file`, the template and shell steps (`templates_pending`, `templates_apply`,
`shell_pending`, `shell_apply`), the reverts of the kinds both platforms record, and the verification
outcomes (`OutcomeDto`, `report_outcomes`, the proxy probes, `journal_outcome`).

## 7. Caveats for the administrator

- Ollama has no authentication: any signed-in user can call its API, including `ollama rm` on a shared
  model. Verify reports a missing model; the administrator pulls it again.
- Requests from different users queue (`OLLAMA_NUM_PARALLEL`). `qwen3-coder:30b` on CPU needs at least
  32 GB of RAM.
- AppLocker or WDAC must allow the executables under `<root>`. The default AppLocker rules allow only
  `Program Files` and `Windows`.
- The firewall rules block by program path. A user who copies `opencode.exe` elsewhere escapes them; the
  rules keep honest tools honest, they do not contain a hostile user.

## 8. Deviations from the approved plan

- No `machine-dir` or `acl` journal kinds. The directories are recorded as `dir-created` trees, and their
  ACL is not restored, because the installer only sets ACLs on directories it created (the preflight
  refuses existing ones). Uninstalling deletes those directories, and their ACLs with them.
- Services are removed with `sc.exe`, not `nssm remove`, so an uninstall works when `nssm.exe` is already
  gone.
- The shared templates stay in each platform folder (S9) instead of moving to `shared/local-llm/`.
- The proxy log stays next to the proxy, in `<root>\proxy` (section 3).
- The installer copy for the users, at `<root>\installer`, was not in the plan (S7).

## 9. State and next steps

Done on 2026-12-04:

- The shared helpers of section 6 moved out of the Windows 11 programs. ruff, pyright and the 175 tests
  stay green, so the Windows 11 behaviour is unchanged.
- `server_install.py`, `install.config.json`, the five `.cmd` files, `machine/`, `local-llm/` and
  `home/`.

Still to do: the numbered list under "Next step" at the top of this document. After the CI job is green,
the administrator makes a first real run on the target server.
