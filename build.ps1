# 在這個資料夾執行，做出 dist\MC-Server-Tool.exe
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) { python -m venv .venv }
.venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE) { throw "pip install failed" }
.venv\Scripts\python.exe check_lang.py
if ($LASTEXITCODE) { throw "translation check failed" }
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed `
  --name "MC-Server-Tool" --icon "$PSScriptRoot\icon.ico" `
  --add-data "$PSScriptRoot\ui;ui" --add-data "$PSScriptRoot\lang;lang" --add-data "$PSScriptRoot\icon.ico;." `
  --distpath dist --workpath build --specpath build app.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }
"BUILD_OK dist\MC-Server-Tool.exe"
