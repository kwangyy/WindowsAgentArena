# jiuwen agent on Windows Agent Arena

openjiuwen's cua agent (agent-core `develop`) on WAA's 154 Windows tasks. The agent code
(`jiuwen/cua_bridge`, `jiuwen/rails`, ...) is copied from the jiuwen OSWorld harness;
`jiuwen/waa/` is the Windows part: the win32/PowerShell backend, the `powershell` and
`close_window` tools, the pre-task gate, and the per-task runner.

One task = one fresh container booted from the golden image with QEMU `-snapshot`, so every
task starts clean and the image is never written. Reset and grading run inside the
container with WAA's own `desktop_env` (`jiuwen/waa/env_cmd.py`); the agent runs on the host.

## Setup (Windows host, Docker Desktop on WSL2)

1. `docker pull windowsarena/winarena:latest` (~26 GB).
2. Windows 11 Enterprise Evaluation ISO -> golden image (~30 GB `data.img`, keep it outside
   OneDrive). Docker Desktop has no `/dev/kvm` for `--device`; `--privileged` exposes it:

   ```
   docker run -d --rm --name winarena-prep -p 8006:8006 --privileged -e RAM_SIZE=8G -e CPU_CORES=8 ^
     --mount type=bind,source=<setup.iso>,target=/custom.iso -v <storage>:/storage ^
     --cap-add NET_ADMIN --stop-timeout 120 --entrypoint /bin/bash windowsarena/winarena:latest ^
     -c "./entry.sh --prepare-image true --start-client false"
   ```

   Two things in the image's setup were broken in Dec 2026 and had to be fixed inside the VM
   (watch at http://localhost:8006) before the WAA server came up:
   - LibreOffice 24.8.2 is gone from the stable mirrors (404). Install it from
     `https://downloadarchive.documentfoundation.org/libreoffice/old/24.8.2.1/win/x86_64/LibreOffice_24.8.2.1_Win_x86-64.msi`
     (`msiexec /i ... /qn ALLUSERS=1`).
   - pywin32 312 has no `mfc140u.dll`, so the server dies on `import win32ui`:
     `%LOCALAPPDATA%\Programs\Python\Python310\python.exe -m pip install --force-reinstall pywin32==306`,
     then `schtasks /run /tn WindowsArena_OnLogon`. The container shuts Windows down and saves the image.

   GIMP puts its own Python 2.7 first on PATH; `python` in a fresh shell in the VM is 2.7.
3. `uv venv -p 3.12 .venv` and
   `uv pip install "openjiuwen[cua,observability] @ git+https://github.com/openJiuwen-ai/agent-core@5e5911dea" python-dotenv requests pytest`
   (the `observability` extra is needed: core code imports the OTLP exporter).
4. `.env` with `OPENROUTER_API_KEY` and `OPENROUTER_API_BASE`; `MODEL_NAME` in `.env` or the environment.

## Run

```
.venv\Scripts\python.exe -m jiuwen.waa.run_task_waa notepad/366de66e-cbae-4d72-b042-26390db2b145-WOS --storage <storage>
.venv\Scripts\python.exe -m jiuwen.waa.run_task_waa <task> --storage <storage> --smoke   # no model: VM, backend, grader
.venv\Scripts\python.exe -m pytest tests
```

Batch (resumable: rerun the same command to continue and retry errors; summary in `results\waa\summary_<tag>.json`):

```
.venv\Scripts\python.exe -m jiuwen.waa.run_batch --storage <storage> --tag run1 --workers 2
.venv\Scripts\python.exe -m jiuwen.waa.run_batch --storage <storage> --tag run1 --domain vlc --limit 5
```

Each worker is one 8 GB VM; two fit a 32 GB host with WSL2 given 22 GB.

Results go to `results\waa\<domain>_<task_id>[_<tag>]\`. Agent flags pass through
(`--no-gate`, `--no-gate-binding`, `--max-gui-steps 50`, ...); `--gate` and `--gate-binding`
are on by default, as in the OSWorld harness. Task lists: `src/win-arena-container/client/evaluation_examples_windows/test_all.json`.
