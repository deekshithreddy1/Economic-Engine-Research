param(
    [ValidateRange(1024,65535)][int]$Port = 8000,
    [switch]$RefreshData,
    [switch]$Reload
)
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path '.venv\Scripts\python.exe')) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create Python environment.' }
}
$projectPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $projectPython -c "import importlib.metadata as m, pathlib; rows=[x.strip().split('==') for x in pathlib.Path('requirements.txt').read_text().splitlines() if x.strip() and not x.startswith('#')]; installed={d.metadata['Name'].lower():d.version for d in m.distributions()}; raise SystemExit(not all(installed.get(n.lower())==v for n,v in rows))"
if ($LASTEXITCODE -ne 0) {
    & $projectPython -m pip install --no-cache-dir -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check internet access.' }
}
if ($RefreshData) {
    & $projectPython -m app.ingest
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Some sources failed; the dashboard will still start.' }
}
Write-Host "Open http://localhost:$Port. Press Ctrl+C to stop."
Write-Host 'Area lookups run when you click Analyze area. Use -RefreshData to refresh macroeconomic data.'
$serverArguments = @('-m','uvicorn','app.main:app','--host','127.0.0.1','--port',"$Port")
if ($Reload) { $serverArguments += @('--reload','--reload-dir','app') }
& $projectPython @serverArguments
if ($LASTEXITCODE -ne 0) { throw "Server could not start. If the port is occupied, run .\start.ps1 -Port 8001." }
