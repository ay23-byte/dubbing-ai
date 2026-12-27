# Development on Windows

Windows 11 with PowerShell 7 (or Windows Terminal). WSL2 is the recommended path for the worker: the audio
stack (FFmpeg, sndfile, Python wheels) behaves exactly as it does on the Linux CI job, which removes a class
of "works on my machine" failures.

## Option A — everything on Windows

### 1. Prerequisites

```powershell
winget install OpenJS.NodeJS.LTS        # Node 22
winget install Python.Python.3.12
winget install Gyan.FFmpeg
winget install eSpeak-NG.eSpeak-NG
winget install Git.Git
```

Open a **new** terminal so `PATH` is refreshed, then:

```powershell
node --version      # v22.x
python --version    # 3.12.x
ffmpeg -version
```

If `ffmpeg` is not found, add its `bin` directory to `PATH` (the winget package usually does this).

### 2. Repository and dependencies

```powershell
git clone https://github.com/ay23-byte/dubbing-ai.git
cd dubbing-ai
npm ci --ignore-scripts

python -m venv worker\.venv
worker\.venv\Scripts\Activate.ps1
pip install -r worker\requirements-dev.txt
```

If PowerShell refuses to run the activate script:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### 3. Everyday loop

```powershell
npm run dev                     # SPA on :5173
npm run dev:api                 # API on :8787 (second terminal)
cd worker; .venv\Scripts\python -m pytest -q
npm run verify
```

### 4. Environment variables

`cp .env.example .env.local` then edit. For one session instead:

```powershell
$env:DATABASE_URL = "postgresql://dubverse:dubverse@localhost:5432/dubverse"
$env:ASR_PROVIDER = "faster_whisper"
$env:TTS_PROVIDER = "kokoro"
$env:DUBVERSE_MODEL_DIR = "$HOME\models"
```

Variables set this way apply to the current window only; the worker reads them at startup.

### 5. Common Windows-specific issues

| Symptom | Cause | Fix |
|---|---|---|
| `Activate.ps1 cannot be loaded` | execution policy | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| `ffmpeg not found` from Python | PATH set after the venv was created | reopen the terminal, or pass `FFMPEG_BINARY` |
| `OSError: [WinError 126]` importing an audio/scientific wheel | missing MSVC runtime | install "Microsoft Visual C++ Redistributable (x64)" |
| Long paths error during `npm ci` | 260-character limit | `git config --system core.longpaths true` |
| Port 5173 or 8787 in use | another dev server | `netstat -ano | findstr :5173`, then `taskkill /PID <pid> /F` |
| Worker exits with a configuration error | `DATABASE_URL` unset | that is the designed behaviour; set it or expect no jobs |

### 6. Tests that need a model file

`worker` tests skip (rather than fail) when no model file is present. To exercise them, point
`DUBVERSE_MODEL_DIR` at a real download; see `docs/PROVIDERS.md`.

## Option B — WSL2 (recommended for the worker)

```powershell
wsl --install -d Ubuntu-24.04
```

Then inside Ubuntu, follow `docs/DEVELOPMENT_LINUX.md` verbatim. Keep the repository on the Linux filesystem
(`~/dubbing-ai`, not `/mnt/c/...`): file watching, permissions and I/O are dramatically faster there, and
the browser tests are less flaky.

You can still run the SPA on Windows and the API in WSL2; point `VITE_API_PROXY_TARGET` at
`http://localhost:8787` (WSL2 forwards localhost to Windows).

## Docker Desktop

Docker Desktop with the WSL2 backend runs the development stack unchanged:

```powershell
docker compose up -d postgres migrate api worker
```

GPU support requires the NVIDIA driver plus the WSL2 CUDA runtime and `docker compose --profile gpu up`.
