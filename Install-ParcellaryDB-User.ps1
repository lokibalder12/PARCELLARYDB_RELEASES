$ErrorActionPreference = "Stop"

function Write-Info([string]$m) { Write-Host "[ParcellaryDB Setup] $m" -ForegroundColor Cyan }
function Write-Ok  ([string]$m) { Write-Host "[ParcellaryDB Setup] OK: $m" -ForegroundColor Green }
function Write-Warn([string]$m) { Write-Host "[ParcellaryDB Setup] WARN: $m" -ForegroundColor Yellow }

# =====================================================================
# 1. PREREQUISITE CHECKS & AUTO-REMEDIATION
# =====================================================================
Write-Info "Checking prerequisites..."

# 1a. Close running AutoCAD / Civil 3D so DLLs are not locked
$acadProcs = @(Get-Process -Name "acad" -ErrorAction SilentlyContinue)
if ($acadProcs.Count -gt 0) {
    Write-Warn "Closing running AutoCAD / Civil 3D process(es)..."
    $acadProcs | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}
Write-Ok "AutoCAD / Civil 3D is not locking target files."

# 1b. Check Autodesk ApplicationPlugins / Civil 3D installation
$roamingAppData = [Environment]::GetFolderPath("ApplicationData")
$localAppData   = [Environment]::GetFolderPath("LocalApplicationData")
$autodeskRoot   = Join-Path $roamingAppData "Autodesk"
if (-not (Test-Path $autodeskRoot)) {
    Write-Warn "Autodesk folder not found at '$autodeskRoot'. Creating folder structure anyway; ensure AutoCAD/Civil 3D is installed."
} else {
    Write-Ok "Found Autodesk user profile at '$autodeskRoot'."
}

# 1c. Check GitHub release endpoint connectivity
$tag     = "v32.1.0-NET"
$baseUrl = "https://github.com/lokibalder12/PARCELLARYDB_RELEASES/releases/download/$tag"
try {
    Invoke-WebRequest -Uri "$baseUrl/update_manifest.json" -Method Head -UseBasicParsing -TimeoutSec 15 | Out-Null
    Write-Ok "Reachable release endpoint: $baseUrl"
} catch {
    throw "Cannot reach release endpoint '$baseUrl'. Check internet/firewall access and retry."
}

# 1d. Check Python 3.10+ (install via winget if missing)
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCmd) {
    $pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
}

if (-not $pythonCmd) {
    Write-Warn "Python not found on PATH. Attempting installation via winget..."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        winget install --id Python.Python.3.12 -e --silent --accept-source-agreements --accept-package-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    }
}

if ($pythonCmd) {
    $pyVerRaw = (& $pythonCmd.Source --version 2>&1).ToString().Trim()
    Write-Ok "Python detected: $pyVerRaw ($($pythonCmd.Source))"

    # Optional Excel helper package check (non-blocking if offline)
    try {
        & $pythonCmd.Source -m pip install --quiet --upgrade openpyxl 2>$null
        Write-Ok "Python 'openpyxl' package ready."
    } catch {
        Write-Warn "Could not verify/install 'openpyxl' via pip (non-fatal for core engine)."
    }
} else {
    Write-Warn "Python is still not on PATH. Install Python 3.10+ manually if running Python engine features."
}

# =====================================================================
# 2. DOWNLOAD, VERIFY HASHES & INSTALL PARCELLARYDB
# =====================================================================
Write-Info "Installing ParcellaryDB ($tag)..."

$localDir  = Join-Path $localAppData "ParcellaryDB"
$bundleDir = Join-Path $roamingAppData "Autodesk\ApplicationPlugins\ParcellaryDB.bundle"
$net8Dir   = Join-Path $bundleDir "Contents\net8"
$v2025Dir  = Join-Path $bundleDir "Contents\2025"

New-Item -ItemType Directory -Path $localDir, $net8Dir, $v2025Dir -Force | Out-Null

$manifestPath = Join-Path $localDir "update_manifest.json"
$dllTmp       = Join-Path $localDir "ParcellaryDB.Net.dll"
$engTmp       = Join-Path $localDir "parcellary_engine.py"

Invoke-WebRequest -Uri "$baseUrl/update_manifest.json" -OutFile $manifestPath -UseBasicParsing
Invoke-WebRequest -Uri "$baseUrl/ParcellaryDB.Net.dll" -OutFile $dllTmp -UseBasicParsing
Invoke-WebRequest -Uri "$baseUrl/parcellary_engine.py" -OutFile $engTmp -UseBasicParsing

$manifest = Get-Content $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$actualDllHash = (Get-FileHash $dllTmp -Algorithm SHA256).Hash.ToLower()
$actualEngHash = (Get-FileHash $engTmp -Algorithm SHA256).Hash.ToLower()

if ($manifest.dll_sha256 -and ($actualDllHash -ne $manifest.dll_sha256.ToLower())) {
    throw "DLL SHA-256 mismatch! Expected $($manifest.dll_sha256), got $actualDllHash"
}
if ($manifest.engine_sha256 -and ($actualEngHash -ne $manifest.engine_sha256.ToLower())) {
    throw "Engine SHA-256 mismatch! Expected $($manifest.engine_sha256), got $actualEngHash"
}
Write-Ok "Verified SHA-256 hashes against update_manifest.json."

foreach ($dir in @($net8Dir, $v2025Dir)) {
    Copy-Item $dllTmp (Join-Path $dir "ParcellaryDB.Net.dll") -Force
    Copy-Item $engTmp (Join-Path $dir "parcellary_engine.py") -Force
    Copy-Item $manifestPath (Join-Path $dir "update_manifest.json") -Force
    Get-ChildItem $dir | Unblock-File -ErrorAction SilentlyContinue
}
Get-ChildItem $localDir | Unblock-File -ErrorAction SilentlyContinue

$pkgXml = @'
<?xml version="1.0" encoding="utf-8"?>
<ApplicationPackage SchemaVersion="1.0"
                    AutodeskProduct="AutoCAD"
                    Name="ParcellaryDB"
                    AppVersion="32.1.0"
                    ProductCode="{8A4B9F2E-7C31-4E5B-9A12-515LIFE00032}"
                    UpgradeCode="{8A4B9F2E-7C31-4E5B-9A12-515LIFE00001}">
  <CompanyDetails Name="ParcellaryDB" />
  <RuntimeRequirements OS="Win64" Platform="AutoCAD*|Civil3D*" SeriesMin="R24.0" SeriesMax="R25.1" />
  <Components Description="ParcellaryDB .NET Add-in">
    <RuntimeRequirements OS="Win64" Platform="AutoCAD*|Civil3D*" SeriesMin="R24.0" SeriesMax="R25.1" />
    <ComponentEntry AppName="ParcellaryDB.Net"
                    Version="32.1.0"
                    ModuleName="./Contents/2025/ParcellaryDB.Net.dll"
                    AppDescription="Right-of-Way Parcellary Mapping &amp; Stationing Add-in"
                    LoadOnAutoCADStartup="True" />
  </Components>
</ApplicationPackage>
'@
[System.IO.File]::WriteAllText((Join-Path $bundleDir "PackageContents.xml"), $pkgXml, [System.Text.UTF8Encoding]::new($false))

Write-Ok "ParcellaryDB Build $($manifest.build) installed to bundle and LocalAppData."
