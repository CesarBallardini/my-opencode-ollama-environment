# llama.cpp on Windows Server, beside Ollama

A second shared model server for the multi-user Windows Server of `../windows_server_ollama/`: llama.cpp's
`llama-server`, one service in router mode, with the same three models under the same names. It exists to answer one
question with numbers: on this CPU-only server, does llama.cpp review code faster than Ollama?

Status: a benchmark script and a manual install. There is no installer program yet; one follows if the numbers
justify it.

| File | What it is |
| --- | --- |
| `manual-install.md` | The install, step by step, as PowerShell to paste into an elevated console |
| `install.config.json` | Every pin and name the guide uses: the llama.cpp build, the three GGUF files, the root, the port, the service and the firewall rule |
| `machine/models.ini` | The router's model presets: one section per model, settings shared in `[*]` |
| `bench-llamacpp.ps1` | The benchmark: a `llama-bench` sweep over threads, micro-batch and NUMA, then the same review request to both servers |
| `local-llm/` | The users' launchers, `opencode-llamacpp.cmd` and `claude-llamacpp.cmd`, and OpenCode's configuration |

It depends on the Ollama variant, installed first: its NSSM, its private OpenCode and Claude Code binaries, its
egress proxy, and each user's `install-user.cmd`. The two run side by side:

| | Ollama | llama.cpp |
| --- | --- | --- |
| Root | `E:\projects\production\local-llm` | `E:\projects\production\local-llm-llamacpp` |
| Service | `local-llm-ollama` | `local-llm-llamacpp` |
| Listener | `127.0.0.1:11434` | `127.0.0.1:11435` |
| Launchers | `opencode`, `claude`, `opencode-local`, `claude-local` | `opencode-llamacpp`, `claude-llamacpp` |

`tests/test_docs.py` keeps the guide, `models.ini`, the launchers and the benchmark's defaults equal to
`install.config.json`.
