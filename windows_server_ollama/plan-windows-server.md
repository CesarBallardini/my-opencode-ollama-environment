# Plan: the installer on a multi-user Windows Server

Date: 2026-12-04. The Windows 11 installer and its plan (`../windows11/plan-repo-to-install.md`,
cited below as "the Windows 11 plan") are the starting point; this document records only what differs.

## Next step

Pull request #9 (`feat/windows-server`) is merged; each step now gets a branch of its own from `main`, and
the user commits. Pick up at the first unticked step. Each step can be finished and checked on its own;
tick it here when it is done.

1. [x] **Bring `windows_server_ollama/` under the gates.** Done 2026-12-07.
   - `windows_server_ollama/server_install.py` is in ruff's `src`, and in pyright (`include`, `strict`,
     `extraPaths`) and pyrefly.
   - `windows_server_ollama/machine/` is excluded wherever `local-llm/` is: ruff, pyright, pyrefly,
     `.coveragerc`, pre-commit, and `.gitattributes` (`-text`). bandit takes the bare name `machine`,
     because a path with a slash does not match on Windows.
   - ruff, ruff format and bandit are clean, and the 175 tests pass.
   - pyright and pyrefly reported one error, `import server_verify` in `server_install.main`, until step 3
     cleared it.
2. [x] **Protect `machine_root` itself, and check the folders above it, in `server_install.py`.** Done
   2026-12-09. Found on 2026-12-07 on the target server: the root inherited `BUILTIN\Users:(OI)(CI)(F)`
   from `E:\projects\production`, and full control of the root lets any user rename a protected folder
   inside it (say `proxy`), create their own in its place, and have the LocalService services run it.
   - `es.ACL_WRITE_MASK` includes FILE_DELETE_CHILD (`0x40`), and `es.acl_writer_sids` ignores
     inherit-only entries, so CREATOR OWNER left `PARENT_WRITERS`.
   - `do_directories` gives the root an ACL of its own through `es.protect_root`: SYSTEM and
     Administrators `(OI)(CI)F`, Users and LocalService `RX` on the root alone, as step 3 of
     `docs/host-manual-install.md` does by hand. `check_directories` reports any other writer of the
     root, so `server_verify.py` does too.
   - A root that existed and that others could change gets its previous ACL recorded first, in the new
     journal kind `acl` (the access part of its SDDL); `es.revert_acl` writes it back.
     `windows11/uninstall.py` handles the kind, and `server_uninstall.py` will (step 4).
   - `parent_writer_problems` reports every folder above the root, the drive included, that anyone
     but SYSTEM, Administrators and TrustedInstaller can change: a WARN pointing to section 17 of the
     guide, since that risk is accepted on the target server (S10).
   - On the target server the root already has this ACL, set by hand in step 3 of the guide.
3. [x] **Write `windows_server_ollama/server_verify.py`** with `run_checks(ctx, scope) -> int`. Done 2026-12-07,
   before step 2, because CI failed on its missing import. Section 4.5 lists the checks;
   `tests/test_server_verify.py` covers them (12 tests, the module at 100 %). Still to do in step 5: the
   Modelfile parameters of the created tags, which Windows 11 compares and the server does not yet.
4. [ ] **Write `windows_server_ollama/server_uninstall.py`**, modelled on `windows11/uninstall.py`. It reuses the
   shared `es.revert_*` functions for the kinds of section 5.
   - The machine scope first lists the `local-llm` folders it finds under `C:\Users`.
   - It keeps `data` when `--keep-models` is given.
   - At the end it removes the `state` directory and the empty parents of `<root>` it created.
5. [ ] **Tests** in `tests/test_server_*.py`:
   - extend `FakeMachine` for `nssm.exe` and `sc.exe`;
   - state the laws for both scopes: done stays done, a dry run changes nothing, install then uninstall
     restores the machine;
   - check the server schema against `ServerConfigDto` in `tests/test_types.py`;
   - check that the templates the two platforms share are identical;
   - cover this document in `test_docs.py`.
   Started: `tests/test_server_install.py` covers the confidential roots (S15), and a real-`cmd` test in
   `tests/integration/test_real_os.py` checks that both platforms' `bin` wrappers pick the local profile
   inside a confidential root.
6. [ ] **Docs**:
   - `windows_server_ollama/README.md`: the prerequisites without winget, the two scopes, the caveats of section 7;
   - the Windows Server row in the root `README.md`;
   - `development.md`;
   - the description in `pyproject.toml`.
7. [ ] **CI**: a `windows-2025` e2e job, the version of the target server (section 1): machine install with
   the models skipped, user install, verify, user uninstall, machine uninstall.
8. [ ] **`make qa`**, then hand the user the commands, in order:
   - `git add -A`, then `git status`;
   - `git commit -e -m ...`;
   - the push, and the PR title: `feat: add Windows Server installers for Ollama and llama.cpp` once
     the llama.cpp variant is in, set with `gh pr edit 9 --title`.

Status on 2026-12-08:

- Committed on the branch: the installer (`server_install.py`), verification (`server_verify.py`), the three
  models (S12, S14), every folder confidential (S15), and the `bin` wrapper fix on both platforms (a
  `findstr` search string ending in `\"` never matched any confidential root). The folder is renamed
  `windows_server_ollama/`, to make room for `windows_server_llamacpp/`.
- All gates pass; 200 tests, coverage 90 % (2026-12-09, with step 2).
- The target server is installed by hand from `docs/host-manual-install.md` through step 14; one user's
  `install-user.cmd` ran, with 11 PASS. The new models and the fixed wrappers reach it through section 18
  of the guide.
- `windows_server_llamacpp/` (2026-12-08): llama.cpp beside this variant, to compare the two on the target
  server. A benchmark script and a manual guide, no installer program; it reuses this variant's NSSM,
  binaries and proxy. Whether it gets an installer depends on the benchmark.

## 1. Target

A domain-joined Windows Server 2022 (build 20348) or later, with several users signed in over RDP, and
direct outbound internet access. Every user shares one Ollama and one set of models.

The first target server runs Windows Server 2025 Standard (build 26100), CPU only, with 255 GB of RAM: the
three models of S12 and S14 stay loaded together. Its preflight of 2026-12-07, run by hand from
`docs/host-manual-install.md`, passed: a fixed data drive with ample space, every download host reachable, and
Group Policy applying local firewall rules. The Private firewall profile is off there, which matters only for a
network adapter on a Private network.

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
| S10 | On the first target server, `E:\projects` and `E:\projects\production` keep their ACL, which gives every user full control, so any user can rename them (2026-12-07) | The administrator's decision: those folders are not to be changed this time. The accepted risk: any user could take over the shared services, and so read other users' prompts and code. `docs/host-manual-install.md`, section 17, explains it and how to fix it |
| S11 | Downloads run Windows' own `curl.exe`, by its full path, in the installer (`es.download`, shared with Windows 11) and in the guide; a transfer that stops early is resumed, up to three attempts, then fails (2026-12-07) | On the target server, Invoke-WebRequest left the 1.6 GB Ollama zip at 82 % without an error, and `http.client` does the same; only the hash check caught it. `curl.exe --continue-at -` fetched the rest. The full path keeps a `curl.exe` that a user could plant earlier on PATH from running as administrator |
| S12 | The server runs one model, `qwen3-coder-q8-64k` (`qwen3-coder:30b-a3b-q8_0`, `num_ctx 65536`), and no optional ones; Ollama is pinned to 0.40.21. Windows 11 keeps its models and its 0.40.14 pin (2026-12-07) | The administrator's choice: Q8 is close to full precision, for about 1.7 times the memory read per token of Q4_K_M on a CPU-only server. A new derived tag, rather than `qwen3-coder-32k` from a new base, because the installer decides a model is in place by its tag |
| S13 | Nothing of the machine install stays in a profile: downloads and uv's cache go to `<root>\tmp` (administrators only), the Ollama service's `TEMP` and `TMP` to `<root>\data\tmp` (2026-12-07) | The administrator's requirement: every file Ollama, its models and the install use lives under `machine_root`. Two things still use a profile: each user's `~/local-llm`, by design (the user scope), and the Python that `uv run` fetches to run `install-machine.cmd` itself, in uv's per-user folders |
| S14 | The server adds two models to S12's: `qwen3-coder-q4-64k` (`qwen3-coder:30b-a3b-q4_K_M`) and `gpt-oss-64k` (`gpt-oss:20b`), both at `num_ctx 65536` and installed by default; `qwen3-coder-q8-64k` stays the default of OpenCode and Claude Code. `minimum_free_gb` goes to 90 (2026-12-08) | The administrator's choice, to compare speed and quality on code review. Both are mixtures of experts with about 3.5B active parameters, so on a CPU they read about 2 GB per token, against 3.5 GB for Q8. Ollama loads one model at a time when two do not fit in memory, so the 48 GB minimum holds |
| S15 | Every folder on the server is confidential: the server's `shell.confidential_roots` lists every drive root, `A:\` to `Z:\`, so the wrappers always start the local profile. `--update-templates` also writes each user's `confidential-roots.txt` from the configuration again (2026-12-08) | The administrator's decision. The server installs no cloud profile, so outside a confidential root `opencode` and `claude` could only refuse to start. The wrappers stay identical to the Windows 11 ones; the list of drive roots names no host or private folder |

## 3. Machine layout

```text
<root>\ollama\          ollama.exe, lib\ollama\llama-server.exe (the standalone zip)
<root>\nssm\nssm.exe    the 64-bit build of the pinned zip
<root>\python\          uv-managed Python 3.14 (cpython-3.14-windows-x86_64-none\python.exe)
<root>\bin\             opencode.exe, claude.exe, the same pins as on Windows 11
<root>\proxy\           egress_proxy.py, egress-denylist.txt, egress.log
<root>\data\ollama\     the service's USERPROFILE: .ollama\server.json, models\
<root>\data\tmp\        the Ollama service's TEMP and TMP
<root>\logs\            the services' standard output and error
<root>\installer\       windows_server_ollama\ and shared\, copied for the users
<root>\tmp\             scratch of the machine install: downloads until verified, uv's cache
<root>\state\           the machine journal and its backups
```

ACLs, set with `icacls /inheritance:r` and SIDs, so they hold on a localised Windows:

| Directory | Full control | Modify | Read and execute |
|---|---|---|---|
| `ollama`, `nssm`, `python`, `bin`, `proxy`, `installer` | SYSTEM, Administrators | | Users, LocalService |
| `<root>` itself | SYSTEM, Administrators | | Users, LocalService, on the root alone |
| `data`, `data\tmp`, `logs` | SYSTEM, Administrators | LocalService | |
| `state`, `tmp` | SYSTEM, Administrators | | |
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
- No directory of section 3 exists unless the machine journal recorded it. A root that exists is fine:
  the `directories` step replaces its ACL when anyone but SYSTEM and Administrators can change it, and
  records the previous one (section 5).
- `uv` is on PATH while the shared Python is missing.
- On a first install: the download hosts answer, and the root's drive has `minimum_free_gb` free
  (`minimum_free_gb_with_optional` with the optional models). Later runs only warn about space.

Warnings: a firewall profile that is off, and a profile whose Group Policy sets
`AllowLocalFirewallRules` to false (`Get-NetFirewallProfile -PolicyStore ActiveStore`); either way the
block rules exist but do nothing. And every folder above the root, the drive included, that someone other
than SYSTEM, Administrators or TrustedInstaller can change, inherit-only entries aside (S10). Verification reports the
first two as WARN and FAIL, and the third as WARN (section 4.5).

User scope: the two binaries exist under `<root>\bin` (stop), the process runs as the session user
(stop), and the shared proxy listens (warning).

### 4.4 Installation sequence

`docs/host-manual-install.md` gives the administrator's part below (steps 1 to 6) as PowerShell to paste by
hand: one block for each machine step of section 4.1, each with its check.

The administrator installs once per server, and then each user installs once. This sequence is what
`README.md` will teach (step 6 of "Next step"). Removal needs `server_uninstall.py`, which does not exist
yet; until then section 16 of the guide removes an install by hand.

The administrator, once:

1. Check the server: Windows Server 2022 or later, 64-bit; a fixed local drive for `machine_root` with
   `minimum_free_gb` free (90 GB for the three models of S12 and S14; the server has no optional
   models); at least 48 GB of RAM; outbound HTTPS to `github.com`, `ollama.com`, `downloads.claude.ai` and `nssm.cc`; AppLocker or WDAC allowing
   executables under `machine_root`; Group Policy applying local firewall rules (section 4.3).
2. Install Git for Windows and uv with their own installers, since there is no winget.
3. Clone the repository outside `machine_root`, for example to `C:\src\my-opencode-ollama-environment`.
4. Review `windows_server_ollama\install.config.json`: `machine_root`, `models.install_optional` and the pins.
   `shell.confidential_roots` lists every drive, so every folder is confidential (S15). Only to narrow
   it, put a private copy aside and pass it with `--config`; every user's install uses that
   configuration, because `machine_root\installer` gets a copy of it.
5. From an elevated console: `windows_server_ollama\install-machine.cmd --dry-run`, read what is pending, then
   `windows_server_ollama\install-machine.cmd`. It runs the eleven machine steps of section 4.1, including the
   model download, and then the checks. Each run writes a log under `windows_server_ollama\logs`.
6. Check that `sc query local-llm-ollama` and `sc query local-llm-egress-proxy` show RUNNING, and run
   `windows_server_ollama\verify.cmd --scope machine`.

Each user, once, in their own session, without elevation:

7. `E:\projects\production\local-llm\installer\windows_server_ollama\install-user.cmd --dry-run`, then the
   same without `--dry-run`. It runs on the server's shared Python, so the user needs neither uv nor Git.
8. Open a new console, so that the Path entry and the aliases apply.
9. `verify.cmd` from the same folder checks the user installation. Then `opencode` and `claude` start the
   local profile in any folder (S15), as `opencode-local` and `claude-local` do.

After an update of the repository, section 18 of `docs/host-manual-install.md` applies: copy the installer
again, run the models step again, and each user runs `install-user.cmd --update-templates`.

Later:

- Updates: the administrator changes the pins in the configuration and runs `install-machine.cmd`
  again. A user runs `install-user.cmd --update-templates` when the templates changed.
- Removal: each user runs `uninstall-user.cmd --yes`, then the administrator runs
  `uninstall-machine.cmd --yes` from the clone, elevated. Without `--yes` both only list what they
  would revert.

### 4.5 Verification (`server_verify.py`, `verify.cmd`)

Read-only. `--scope machine` or `--scope user`; without it, both from an elevated console, the user checks
otherwise. The installer runs the checks of its own scope at the end of a run.

| Group | Check | FAIL | WARN |
|---|---|---|---|
| Shared | both services exist and run | a service missing or stopped | |
| Shared | Ollama's API: the pinned version, on loopback only | no answer, another version, another address | |
| Shared | the proxy service: a denied host refused, an allowed host answering | nothing on port 8899, a wrong answer | |
| Machine | every machine step of section 4.1 | anything pending | |
| Machine | the settings of both services, LocalService included | a setting differs | |
| Machine | the firewall rules | a rule missing | a rule differs |
| Machine | the firewall profiles | Group Policy ignores local rules | a profile is off |
| Machine | the folders above the root (S10) | | someone else can rename one |
| Machine | the machine journal | unreadable | |
| User | every user step of section 4.2 | anything pending | |
| User | `opencode` and `claude` resolve to the wrappers | | another one comes first |
| User | the user journal | unreadable | |

## 5. Journals

The machine journal is `<root>\state\install-journal.json`, with its backups in `<root>\state\backups`.
Each user's journal is the Windows 11 one, in `%LOCALAPPDATA%`. The format, `add_once` and the
newest-first revert are those of the Windows 11 plan, section 2.9.

| Kind | Scope | Recorded by | Revert |
|---|---|---|---|
| `dir-created` (tree false) | machine | `directories`: the topmost missing parent of `<root>` | removed once empty, after the state directory |
| `dir-created` (tree true) | machine | `directories`: each directory of section 3 except `state` | deleted whole |
| `service` | machine | `services` | `sc.exe stop`, wait up to 30 seconds, `sc.exe delete` |
| `acl` | machine | `directories`: a `<root>` that existed and that others could change, before the directories inside it | write the previous access part of its ACL back |
| `model` | machine | `models` | `ollama rm`, unless `--keep-models` |
| `firewall-rule` | machine | `firewall` | `Remove-NetFirewallRule` |
| `dir-created`, `file` | user | `local-llm` | as on Windows 11 |
| `bashrc-block`, `user-path` | user | `shell` | as on Windows 11 |

The `state` directory holds the journal itself, so it is never recorded; the uninstaller removes it
last, once the journal is empty.

## 6. Repository

```text
windows_server_ollama/
  install-machine.cmd    server_install.py --scope machine, through uv, from a clone
  uninstall-machine.cmd  server_uninstall.py --scope machine
  install-user.cmd       on <root>\python when run from <root>\installer, through uv from a clone
  uninstall-user.cmd     the same, for server_uninstall.py --scope user
  verify.cmd             the same, for server_verify.py
  server_install.py      both scopes (section 4)
  server_verify.py       the read-only checks (section 4.5)
  install.config.json    machine_root, the pins (Ollama zip, NSSM, the two binaries), models, firewall, shell
  machine/               egress_proxy.py and egress-denylist.txt (Windows 11's, the denylist comments
                         naming the server's models), and the three Modelfiles: qwen3-coder-q8-64k,
                         qwen3-coder-q4-64k, and gpt-oss-64k (identical to Windows 11's)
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

- Whoever can rename a folder above `machine_root` can take over both services, and so read every user's
  prompts and code: the ACLs set inside the root cannot prevent it. On the first target server this risk is
  accepted (S10); `docs/host-manual-install.md`, section 17, explains it and how to remove it.
- Ollama has no authentication: any signed-in user can call its API, including `ollama rm` on a shared
  model. Verify reports a missing model; the administrator pulls it again.
- Requests from different users queue (`OLLAMA_NUM_PARALLEL`). Once loaded at 64k, `qwen3-coder-q8-64k`
  takes about 39 GB of memory (32.5 GB of weights, 6.4 GB of context cache), `qwen3-coder-q4-64k` about
  25 GB, and `gpt-oss-64k` about 16 GB, its cache being far smaller. Each request served in parallel adds
  that model's cache again. When a request needs a model that does not fit beside the loaded one, Ollama
  unloads the other first; users who alternate between models pay a reload from disk each time.
- AppLocker or WDAC must allow the executables under `<root>`. The default AppLocker rules allow only
  `Program Files` and `Windows`.
- The firewall rules block by program path. A user who copies `opencode.exe` elsewhere escapes them; the
  rules keep honest tools honest, they do not contain a hostile user.

## 8. Deviations from the approved plan

- No `machine-dir` journal kind. The directories are recorded as `dir-created` trees, and their ACL is not
  restored, because the installer only sets ACLs on directories it created (the preflight refuses existing
  ones). Uninstalling deletes those directories, and their ACLs with them.
- The `acl` journal kind is recorded only for `machine_root`, and only the access part of its security
  descriptor (no owner, no audit entries), which is what the installer changes.
- Services are removed with `sc.exe`, not `nssm remove`, so an uninstall works when `nssm.exe` is already
  gone.
- The shared templates stay in each platform folder (S9) instead of moving to `shared/local-llm/`.
- The proxy log stays next to the proxy, in `<root>\proxy` (section 3).
- The installer copy for the users, at `<root>\installer`, was not in the plan (S7).

## 9. State and next steps

Done by 2026-12-08:

- The shared helpers of section 6 moved out of the Windows 11 programs; the Windows 11 behaviour is
  unchanged.
- `server_install.py`, `server_verify.py`, `install.config.json`, the `.cmd` files, `machine/`,
  `local-llm/` and `home/`.
- The machine part installed by hand on the target server from `docs/host-manual-install.md`, and one user
  installed with `install-user.cmd`.

Still to do: the numbered list under "Next step" at the top of this document. After the CI job is green,
the administrator runs `install-machine.cmd` on a server without a manual install.
