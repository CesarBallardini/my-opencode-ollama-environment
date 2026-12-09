# my-opencode-ollama-environment

[![site](https://img.shields.io/website?url=https%3A%2F%2Fkatra.ballardini.com.ar%2Fposts%2Funa-llm-local-enjaulada%2F&label=site&up_message=online&down_message=offline)](https://katra.ballardini.com.ar/posts/una-llm-local-enjaulada/)

An unattended installer for a local, network-restricted coding-assistant setup on Windows: Ollama with a
preselected model, private copies of OpenCode and Claude Code configured to use only that model, an egress
proxy with a deny list, and Windows Firewall rules that block direct internet access for Ollama and the
private binaries. It can be re-run safely, and its uninstaller reverts exactly the changes it recorded.

Each kind of machine has its own folder, with its own guide, configuration and programs:

| Machine | Folder | Guide |
| --- | --- | --- |
| A Windows 11 laptop with one user | `windows11/` | `windows11/README.md` |
| A Windows Server 2022 or later with several users, one shared Ollama (in progress) | `windows_server_ollama/` | `windows_server_ollama/plan-windows-server.md` until its README exists |
| The same server, with llama.cpp beside Ollama to compare them (benchmark and manual install) | `windows_server_llamacpp/` | `windows_server_llamacpp/README.md` |

`docs/host-manual-install.md` does the machine part of the Windows Server install by hand, step by step,
for an administrator who prefers to paste commands. `shared/` holds the code every folder uses. The quality
gates, the type conventions and the test layers are described in `development.md`.

## License

MIT. See `LICENSE`.
