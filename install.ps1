# Install SYNPS on Windows: right-click this file and choose "Run with PowerShell".
$ErrorActionPreference = "Stop"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (it also downloads Python for SYNPS)..."
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "Installing SYNPS..."
uv tool install --force "$PSScriptRoot"

$bin = uv tool dir --bin
if (-not ($env:Path -split ";" -contains $bin)) { uv tool update-shell }

Write-Host ""
Write-Host "SYNPS is installed. Next:"
Write-Host "  1. Open a new terminal."
Write-Host "  2. Go to your project folder, for example: cd D:\my-project"
Write-Host "  3. Run: synps start"
Write-Host "  4. Commit the files it lists."
if ($Host.Name -eq "ConsoleHost" -and -not $env:CI) { Read-Host "Press Enter to close" }
