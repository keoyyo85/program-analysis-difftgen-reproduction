$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$py=Join-Path $PWD '.venv\Scripts\python.exe'
Push-Location web
try {
    npm.cmd ci --no-audit --no-fund
    if($LASTEXITCODE){throw 'npm ci failed'}
    & .\node_modules\.bin\vite.cmd build
    if($LASTEXITCODE){throw 'vite build failed'}
} finally {Pop-Location}
& $py -m PyInstaller --noconfirm --onefile --name AgentGuard --specpath build --paths "$PWD" --add-data "$PWD\web\dist;web/dist" --collect-submodules uvicorn --copy-metadata mcp --exclude-module numpy --exclude-module PIL --exclude-module pymupdf --exclude-module tkinter server.py
if($LASTEXITCODE){throw 'Packaging failed'}
