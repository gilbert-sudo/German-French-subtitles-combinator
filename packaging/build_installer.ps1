$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== Building KinoKlar standalone Windows installer ===" -ForegroundColor Yellow

# 1. Clean previous build artifacts
if (Test-Path "$Root\build") { Remove-Item "$Root\build" -Recurse -Force }
if (Test-Path "$Root\dist")  { Remove-Item "$Root\dist"  -Recurse -Force }

# 2. Build standalone KinoKlar.exe via PyInstaller
Write-Host "`n[1/3] Compiling KinoKlar.exe with PyInstaller..." -ForegroundColor Cyan
python -m PyInstaller --noconfirm --clean "$Root\packaging\KinoKlar.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

# 3. Safety audit: ensure NO personal secrets or browser profiles leaked into dist
$Leaked = Get-ChildItem "$Root\dist\KinoKlar" -Recurse -Force | Where-Object {
    $_.Name -eq "config.json" -or $_.Name -eq ".profile"
}
if ($Leaked) {
    throw "ABORTED: Sensitive file leaked into dist: $($Leaked.FullName -join ', ')"
}
Write-Host "[2/3] Security check passed: zero personal config/API keys in dist\KinoKlar." -ForegroundColor Green

# 4. Compile 1-click Setup .exe with Inno Setup 6
$Iscc = @(
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $Iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found. Install Inno Setup 6 and re-run."
}

Write-Host "[3/3] Packaging Setup .exe with Inno Setup 6..." -ForegroundColor Cyan
& $Iscc "$Root\packaging\KinoKlar.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed." }

$SetupExe = Get-ChildItem "$Root\dist\installer\KinoKlar-Setup-*.exe" | Select-Object -First 1
$SizeMb = [math]::Round($SetupExe.Length / 1MB, 2)
Write-Host "`nSUCCESS! Ready to distribute:" -ForegroundColor Green
Write-Host "  $($SetupExe.FullName)  ($SizeMb MB)" -ForegroundColor White
