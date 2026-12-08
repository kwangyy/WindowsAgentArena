# jiuwen agent on Windows Agent Arena

openjiuwen's cua agent (agent-core `develop`) on WAA's 154 Windows 11 tasks (12 domains, 13 of them
infeasible on purpose). The agent code (`jiuwen/cua_bridge`, `jiuwen/rails`, ...) is copied from the
jiuwen OSWorld harness; `jiuwen/waa/` is the Windows part: the win32/PowerShell desktop backend, the
`powershell` and `close_window` tools, the read-only pre-task gate, and the runners.

How a task runs: one fresh Docker container per task boots the prepared Windows image ("golden image")
with QEMU `-snapshot`, so every task starts from the same clean machine and the image is never written.
Reset and grading run inside the container with WAA's own evaluator (`jiuwen/waa/env_cmd.py`); the
agent runs on the host and drives the VM over HTTP.

```
host: run_batch.py -> run_task_waa.py ──docker run──> container (QEMU/KVM) ──> Windows 11 VM :5000
                           └── agent_waa.py (gate, then cua agent) ──HTTP :5050──────┘
```

---

## 1. What the machine needs

| | Minimum | For 2 tasks in parallel |
|---|---|---|
| CPU | x86-64 with virtualization (VT-x / AMD-V) enabled in the BIOS | 8+ cores |
| RAM | 16 GB (one 8 GB VM) | 32 GB |
| Disk | ~60 GB free: Docker image 26 GB + golden image 30 GB (+ 6 GB ISO only if you build the image) | same |
| OS | Windows 11 with WSL2 + Docker Desktop, **or** Linux with KVM + Docker | |
| Network | ~18 GB download for the Docker image | |

Put the code and the data **outside OneDrive / Dropbox** (the `.venv` is ~1 GB of small files, the image 30 GB).

Check virtualization:

- Windows: Task Manager > Performance > CPU shows "Virtualization: Enabled".
- Linux: `ls -l /dev/kvm` exists, and your user is in the `kvm` and `docker` groups.

## 2. Install the tools

**Windows**
1. WSL2: `wsl --install` (reboot), then install Docker Desktop with the WSL2 backend.
2. Give the Docker VM enough memory. Create `%USERPROFILE%\.wslconfig`:
   ```
   [wsl2]
   memory=22GB   # 8 GB per WAA VM + overhead; 22 GB fits 2 workers on a 32 GB machine
   swap=8GB
   ```
   then `wsl --shutdown` and restart Docker Desktop.
3. Git and [uv](https://docs.astral.sh/uv/): `winget install Git.Git astral-sh.uv`.

**Linux**: Docker Engine, git, uv (`curl -LsSf https://astral.sh/uv/install.sh | sh`).

Check that Docker can reach KVM (this is the one flag that matters):

```
docker run --rm --privileged alpine ls -l /dev/kvm
```

It must list `/dev/kvm`. On Docker Desktop, `--device=/dev/kvm` fails ("no such file or directory")
even when KVM works; that is why the runners use `--privileged`.

## 3. Get the code and the Python environment

```
git clone -b jiuwen-agent https://github.com/kwangyy/WindowsAgentArena.git
cd WindowsAgentArena
uv venv -p 3.12 .venv
uv pip install --python .venv "openjiuwen[cua,observability] @ git+https://github.com/openJiuwen-ai/agent-core@5e5911dea" python-dotenv requests pytest
```

The `observability` extra is required: openjiuwen's core imports the OTLP exporter it installs.

Create `.env` in the repo root (gitignored):

```
OPENROUTER_API_KEY=...
OPENROUTER_API_BASE=https://openrouter.ai/api/v1
MODEL_NAME=anthropic/claude-opus-5
```

(`MODEL_NAME` can also be set in the shell instead.) Optional: `REASONING_EFFORT`, and
`OPENJIUWEN_REFUSAL_FALLBACK_MODEL` (default `anthropic/claude-opus-4.8`).

Below, `PY` means `.venv\Scripts\python.exe` on Windows and `.venv/bin/python` on Linux. Check:

```
PY -m pytest tests          # 26 pass (on Linux the Windows-only ones skip)
```

## 4. The Docker image

```
docker pull windowsarena/winarena:latest    # ~18 GB download, 26 GB on disk
```

## 5. The golden image

The runners need a folder (`--storage`) holding the prepared Windows disk `data.img` and its
`windows.*` files.

### Option A (fast): copy it from a machine that already has one

Copy the **whole** storage folder (`data.img`, `windows.base`, `windows.boot`, `windows.mac`,
`windows.rom`, `windows.vars`, `windows.ver`). `data.img` is a 30 GB sparse file; copy it while no
container is using it. Windows: `robocopy <src> <dst> /E /J`. Linux: `cp --sparse=always` or `rsync -S`.
Then go to step 6.

### Option B: build it (about 2-4 hours, mostly downloads inside the VM)

1. Download the Windows 11 Enterprise **Evaluation** ISO (English, x64, ~8 GB) and save it as e.g.
   `D:\waa-data\setup.iso`. Make an empty `D:\waa-data\storage`. The Evaluation Center page's
   "64-bit edition (en-US)" link is a plain redirect to Microsoft's download server, so no form is needed:
   ```
   curl -L --retry 10 -C - -o D:\waa-data\setup.iso "https://go.microsoft.com/fwlink/?LinkId=2382600&clcid=0x409&culture=en-us&country=us"
   ```
   (Checked Dec 2026; if the link ID changes, take the new one from
   https://www.microsoft.com/en-us/evalcenter/download-windows-11-enterprise.)
2. Start the preparation (one line; on Linux the same with Linux paths):
   ```
   docker run -d --rm --name winarena-prep -p 8006:8006 --privileged -e RAM_SIZE=8G -e CPU_CORES=8 --mount type=bind,source=D:\waa-data\setup.iso,target=/custom.iso -v D:\waa-data\storage:/storage --cap-add NET_ADMIN --stop-timeout 120 --entrypoint /bin/bash windowsarena/winarena:latest -c "./entry.sh --prepare-image true --start-client false"
   ```
3. Watch it at http://localhost:8006 and follow `docker logs -f winarena-prep`. Windows installs
   unattended (~20 min), logs in, and a console titled "Install" runs `C:\oem\setup.ps1`, which installs
   Chrome, LibreOffice, VLC, GIMP, VS Code, Thunderbird, Python 3.10 and the WAA server. Its log is
   `C:\oem\ps_script_log.txt` inside the VM. Downloads inside the VM can take an hour or more; a
   console marked "Not Responding" during a download is normal.
4. **Two things in WAA's setup were broken in Dec 2026; fix them inside the VM before the server
   starts.** Open a command prompt in the VM (Win+R, `cmd`) once the Install console has closed:
   - **LibreOffice** fails ("Failed to download LibreOffice": 24.8.2 is gone from the stable mirrors,
     and the other mirrors return 404 too). Install the same version from the archive. The archive
     throttles each connection (~80 KB/s, so the 363 MB MSI takes an hour; one such in-VM download
     was rejected by `msiexec` with error 1620), so download it **on the host** in parallel ranges,
     check it, and hand it to the VM through the container's share (`/data` in the container is
     `\\host.lan\Data` in the VM). On the host (bash; Git Bash on Windows):
     ```
     U=https://downloadarchive.documentfoundation.org/libreoffice/old/24.8.2.1/win/x86_64/LibreOffice_24.8.2.1_Win_x86-64.msi
     S=363298816; N=16; C=$(( (S+N-1)/N ))
     for i in $(seq 0 $((N-1))); do a=$((i*C)); b=$((a+C-1)); [ $b -ge $S ] && b=$((S-1))
       curl -sSL --retry 20 --retry-all-errors -r $a-$b -o lo.part$(printf %02d $i) "$U" & done; wait
     cat lo.part* > lo.msi && rm lo.part*
     sha256sum lo.msi   # must be 8c4670cb43b5385bed7d97e1ccde55bf1fc3cf83ac15c41da8d87fd09a2f377a
     MSYS_NO_PATHCONV=1 docker cp lo.msi winarena-prep:/data/lo.msi
     ```
     Then in the VM:
     ```
     copy \\host.lan\Data\lo.msi C:\lo.msi
     msiexec /i C:\lo.msi /qn /norestart ALLUSERS=1 CREATEDESKTOPLINK=0 RebootYesNo=No
     ```
     `msiexec` returns at once; wait until `C:\Program Files\LibreOffice\program\soffice.exe` exists,
     then `del C:\lo.msi` (the VM's C: has only ~3 GB free) and, on the host,
     `MSYS_NO_PATHCONV=1 docker exec winarena-prep rm /data/lo.msi`.
   - **The WAA server crashes on start** (`ImportError: DLL load failed while importing win32ui`):
     pywin32 312 no longer ships `mfc140u.dll`. Pin 306:
     ```
     %LOCALAPPDATA%\Programs\Python\Python310\python.exe -m pip install --force-reinstall pywin32==306
     ```
   Use that full Python path: `python` in a new shell is GIMP's Python 2.7.
5. Start the server: `schtasks /run /tn WindowsArena_OnLogon`, and close your command prompt (anything
   left open is saved into the image). The container sees the server, shuts Windows down
   ("Shutdown completed!") and exits after ~3 minutes. `storage` now holds `data.img` and `windows.boot`;
   the ISO copy it made there is removed.

Check the result before relying on it (step 6). Keep a copy of the storage folder; rebuilding takes hours.

## 6. Verify

```
PY -m jiuwen.waa.run_task_waa notepad/366de66e-cbae-4d72-b042-26390db2b145-WOS --storage D:\waa-data\storage --smoke
```

No model: it boots the image, resets the task, drives the VM through the backend (screen size,
screenshot, windows), grades the untouched task and removes the container. Expect `Score: 0.0` after
3-5 minutes. Then one real task (expect `Score: 1.0`):

```
PY -m jiuwen.waa.run_task_waa notepad/366de66e-cbae-4d72-b042-26390db2b145-WOS --storage D:\waa-data\storage --time-budget 1200
```

Results: `results\waa\<domain>_<task_id>[_<tag>]\` with `result.json`, `agent.log`,
`trajectory.jsonl`, `settings.json`, and the gate's `gate.json` / `gate_trajectory.jsonl`.

## 7. Full runs

```
PY -m jiuwen.waa.run_batch --storage D:\waa-data\storage --tag opus5-run1 --workers 2
PY -m jiuwen.waa.run_batch --storage D:\waa-data\storage --tag try1 --domain vlc --domain chrome --limit 10
```

- One line per task: `[12/154] vlc/...: score 1.0 | overall 7.0/154 done 12 errors 0 | 41 min`.
  Worker *i* is at http://localhost:800(6+*i*).
- **Resume**: rerun the same command (same `--tag`). Finished tasks are skipped; crashed, timed-out or
  never-booted ones run again.
- **Summary**: `results\waa\summary_<tag>.json`, per domain and overall. `success_rate` counts every
  task in the list, unfinished ones as 0 (how the benchmark is reported); `done_rate` only finished ones.
- Unknown flags pass through to the runner and the agent: `--no-gate`, `--no-gate-binding`,
  `--max-gui-steps 50`, `--ram 6G`, ...
- Workers: each is an 8 GB VM. 2 fit in 22 GB; for 3, give WSL2/Docker more memory or pass `--ram 6G`.
  Each task takes ~3-4 min of boot and grading plus the agent's time.

**The gate** (`--gate`, `--gate-binding`, `--gate-notes`, all on by default as in the OSWorld harness)
runs a look-only pass before the agent. With `--gate-binding` an INFEASIBLE verdict that carries probe
evidence ends the task (graded as declaring it infeasible) without running the agent; otherwise its notes
go to the agent. `--no-gate-binding` makes the verdict advisory, `--no-gate` turns it off.

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `error gathering device information ... "/dev/kvm"` | Docker Desktop; use `--privileged` (the runners do). |
| `docker: ... dockerDesktopLinuxEngine` | Docker Desktop is not running. |
| `has no data.img` | `--storage` must be the folder holding `data.img`. |
| Smoke run waits for the guest for 15 min | Wrong / unprepared image, or not enough memory for the VM. Watch http://localhost:8006. |
| Port already allocated | A leftover container: `docker ps -a --filter name=waa-`, then `docker rm -f <name>`. Workers use 5050+i and 8006+i. |
| The agent's `python` acts like Python 2 | GIMP's Python 2.7 is first on the VM's PATH; the full path is `%LOCALAPPDATA%\Programs\Python\Python310\python.exe`. |
| Disk on C: not freed after deleting images (Windows) | Docker Desktop's `.vhdx` disk file does not shrink on its own. Quit Docker Desktop, `wsl --shutdown`, then compact the `.vhdx` (diskpart: `select vdisk file=<path>`, `attach vdisk readonly`, `compact vdisk`, `detach vdisk`). Docker Desktop's "Clean / Purge data" also frees it but deletes **all** images and containers. |

## 9. Cleaning up

```
docker ps -a --filter name=waa-          # leftover task containers: docker rm -f <name>
docker rmi windowsarena/winarena:latest  # the 26 GB image
```

Delete the storage folder only if you have a copy: rebuilding the golden image takes hours.
