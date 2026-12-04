$ErrorActionPreference = "Continue"
$ProgressPreference    = "SilentlyContinue"

function Write-Info([string]$m) { Write-Host "[ParcellaryDB Setup] $m" -ForegroundColor Cyan }
function Write-Ok  ([string]$m) { Write-Host "[ParcellaryDB Setup] OK: $m" -ForegroundColor Green }
function Write-Warn([string]$m) { Write-Host "[ParcellaryDB Setup] WARN: $m" -ForegroundColor Yellow }
function Write-Err ([string]$m) { Write-Host "[ParcellaryDB Setup] FAIL: $m" -ForegroundColor Red }

$scriptDir      = if ($PSScriptRoot) { $PSScriptRoot } else { (Get-Location).Path }
$roamingAppData = [Environment]::GetFolderPath("ApplicationData")
$localAppData   = [Environment]::GetFolderPath("LocalApplicationData")
$tag            = "v32.1.0-NET"
$baseUrl        = "https://github.com/lokibalder12/PARCELLARYDB_RELEASES/releases/download/$tag"

$statusLog = [System.Collections.Generic.List[string]]::new()
function Record-Status([string]$item, [string]$state, [string]$detail) {
    $statusLog.Add("$state | $item — $detail") | Out-Null
}

# 1. Stop AutoCAD / Civil 3D safely if running
Write-Info "Step 1/5: Checking running AutoCAD / Civil 3D processes..."
try {
    $acadProcs = @(Get-Process -Name "acad" -ErrorAction SilentlyContinue)
    if ($acadProcs.Count -gt 0) {
        Write-Warn "Found $($acadProcs.Count) running acad.exe process(es). Attempting graceful/forced close..."
        $acadProcs | ForEach-Object {
            try { $_.CloseMainWindow() | Out-Null } catch {}
        }
        Start-Sleep -Seconds 2
        $stillRunning = @(Get-Process -Name "acad" -ErrorAction SilentlyContinue)
        if ($stillRunning.Count -gt 0) {
            $stillRunning | Stop-Process -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 2
        }
    }
    $remaining = @(Get-Process -Name "acad" -ErrorAction SilentlyContinue)
    if ($remaining.Count -eq 0) {
        Write-Ok "No acad.exe lock detected."
        Record-Status "AutoCAD Lock" "OK" "Clear"
    } else {
        Write-Warn "acad.exe still running; DLL overwrite may be blocked until closed."
        Record-Status "AutoCAD Lock" "WARN" "acad.exe still active"
    }
} catch {
    Write-Warn "Could not inspect/stop acad.exe: $($_.Exception.Message)"
    Record-Status "AutoCAD Lock" "WARN" $_.Exception.Message
}

# 2. Ensure target folders exist (even if Autodesk profile or internet is missing)
Write-Info "Step 2/5: Preparing target directories..."
$localDir  = Join-Path $localAppData "ParcellaryDB"
$venvDir   = Join-Path $localDir "venv"
$bundleDir = Join-Path $roamingAppData "Autodesk\ApplicationPlugins\ParcellaryDB.bundle"
$net8Dir   = Join-Path $bundleDir "Contents\net8"
$v2025Dir  = Join-Path $bundleDir "Contents\2025"

foreach ($d in @($localDir, $bundleDir, $net8Dir, $v2025Dir)) {
    try {
        if (-not (Test-Path $d)) {
            New-Item -ItemType Directory -Path $d -Force | Out-Null
        }
    } catch {
        Write-Warn "Could not create '$d': $($_.Exception.Message)"
    }
}
Write-Ok "Target folders ready."
Record-Status "Target Folders" "OK" $localDir

# 3. Resolve Python 3.10+ (ignoring WindowsApps) with winget + direct download fallbacks
function Find-ValidPython([string]$LocalApp, [string]$BaseDir) {
    $candidates = [System.Collections.Generic.List[string]]::new()
    foreach ($cmdName in @("python", "python3")) {
        try {
            $cmd = Get-Command $cmdName -ErrorAction SilentlyContinue
            if ($cmd -and $cmd.Source -and ($cmd.Source -notmatch '\\WindowsApps\\')) {
                $candidates.Add($cmd.Source) | Out-Null
            }
        } catch {}
    }
    foreach ($p in @(
        (Join-Path $LocalApp "Programs\Python\Python312\python.exe"),
        (Join-Path $LocalApp "Programs\Python\Python311\python.exe"),
        (Join-Path $LocalApp "Programs\Python\Python310\python.exe"),
        "C:\Python312\python.exe",
        "C:\Python311\python.exe",
        "C:\Python310\python.exe",
        (Join-Path $BaseDir "python\python.exe")
    )) {
        $candidates.Add($p) | Out-Null
    }
    foreach ($root in @((Join-Path $LocalApp "Programs\Python"), "C:\")) {
        try {
            if (Test-Path $root) {
                Get-ChildItem -Path $root -Filter "python.exe" -Recurse -Depth 3 -ErrorAction SilentlyContinue |
                    Where-Object { $_.FullName -notmatch '\\WindowsApps\\|\\venv\\' } |
                    Sort-Object FullName -Descending |
                    ForEach-Object { $candidates.Add($_.FullName) | Out-Null }
            }
        } catch {}
    }

    foreach ($c in ($candidates | Select-Object -Unique)) {
        if (-not [string]::IsNullOrWhiteSpace($c) -and (Test-Path $c) -and ($c -notmatch '\\WindowsApps\\')) {
            try {
                & $c -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
                if ($LASTEXITCODE -eq 0) {
                    return $c
                }
            } catch {}
        }
    }
    return $null
}

Write-Info "Step 3/5: Locating or installing Python 3.10+..."
$pythonExe = Find-ValidPython -LocalApp $localAppData -BaseDir $scriptDir

if (-not $pythonExe) {
    Write-Warn "No Python 3.10+ found. Trying winget, then direct python.org installer..."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        try {
            & $winget.Source install --id Python.Python.3.12 -e --silent --accept-source-agreements --accept-package-agreements 2>$null
        } catch {
            Write-Warn "winget attempt failed: $($_.Exception.Message)"
        }
    }

    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
    $pythonExe = Find-ValidPython -LocalApp $localAppData -BaseDir $scriptDir

    if (-not $pythonExe) {
        $tmpExe = Join-Path ([System.IO.Path]::GetTempPath()) "python-3.12.7-amd64.exe"
        $pyUrl  = "https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe"
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri $pyUrl -OutFile $tmpExe -UseBasicParsing -TimeoutSec 60
            if (Test-Path $tmpExe) {
                $proc = Start-Process -FilePath $tmpExe -ArgumentList "/passive", "InstallAllUsers=0", "PrependPath=1", "Include_test=0" -Wait -PassThru -ErrorAction SilentlyContinue
                if ($proc -and $proc.ExitCode -ne 0) {
                    Write-Warn "Python installer exited with code $($proc.ExitCode)."
                }
                Remove-Item $tmpExe -Force -ErrorAction SilentlyContinue
            }
        } catch {
            Write-Warn "Direct Python download/install blocked or failed (firewall/offline): $($_.Exception.Message)"
        }
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
        $pythonExe = Find-ValidPython -LocalApp $localAppData -BaseDir $scriptDir
    }
}

# 4. Create venv & install Python dependencies right after checklist/Python step
Write-Info "Step 4/5: Setting up virtual environment and Python dependencies (shapely, pandas, openpyxl)..."
$depsReady = $false
if ($pythonExe) {
    $pyVer = (& $pythonExe --version 2>&1).ToString().Trim()
    Write-Ok "Using $pyVer at '$pythonExe'."
    Record-Status "Python" "OK" "$pyVer ($pythonExe)"

    $venvPy = Join-Path $venvDir "Scripts\python.exe"
    if (-not (Test-Path $venvPy)) {
        try {
            & $pythonExe -m venv $venvDir 2>$null
        } catch {
            Write-Warn "venv creation failed: $($_.Exception.Message)"
        }
    }

    if (Test-Path $venvPy) {
        $pkgs = @("shapely", "pandas", "openpyxl")
        try {
            & $venvPy -m pip install --upgrade pip --disable-pip-version-check 2>$null
        } catch {}

        for ($attempt = 1; $attempt -le 2; $attempt++) {
            try {
                & $venvPy -m pip install --upgrade --prefer-binary @pkgs --disable-pip-version-check 2>$null
            } catch {
                Write-Warn "pip attempt $attempt threw: $($_.Exception.Message)"
            }
            & $venvPy -c "import shapely, pandas, openpyxl" 2>$null
            if ($LASTEXITCODE -eq 0) {
                $depsReady = $true
                break
            }
            if ($attempt -lt 2) {
                Write-Warn "Dependencies not yet complete after attempt $attempt; retrying in 2s..."
                Start-Sleep -Seconds 2
            }
        }
    }

    if ($depsReady) {
        Write-Ok "Verified shapely, pandas, and openpyxl in '$venvDir'."
        Record-Status "Python Deps" "OK" "shapely, pandas, openpyxl installed"
    } else {
        Write-Warn "Could not install/verify all Python packages automatically (check firewall/proxy or wheel cache)."
        Record-Status "Python Deps" "WARN" "Install incomplete; check network/firewall or wheels"
    }
} else {
    Write-Err "Python 3.10+ unavailable (likely blocked by firewall/offline without installer)."
    Record-Status "Python" "WARN" "Not installed (firewall/offline)"
    Record-Status "Python Deps" "WARN" "Skipped (no Python 3.10+)"
}

# 5. Fetch or fall back for ParcellaryDB.Net.dll, parcellary_engine.py, and manifest
Write-Info "Step 5/5: Staging ParcellaryDB files (with local fallback if network/firewall blocks GitHub)..."
$manifestPath = Join-Path $localDir "update_manifest.json"
$dllTmp       = Join-Path $localDir "ParcellaryDB.Net.dll"
$engTmp       = Join-Path $localDir "parcellary_engine.py"

$dlSuccess = $false
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri "$baseUrl/update_manifest.json" -OutFile $manifestPath -UseBasicParsing -TimeoutSec 20
    Invoke-WebRequest -Uri "$baseUrl/ParcellaryDB.Net.dll" -OutFile $dllTmp -UseBasicParsing -TimeoutSec 30
    Invoke-WebRequest -Uri "$baseUrl/parcellary_engine.py" -OutFile $engTmp -UseBasicParsing -TimeoutSec 30
    if ((Test-Path $dllTmp) -and (Test-Path $engTmp)) {
        $dlSuccess = $true
        Write-Ok "Downloaded release files from $baseUrl."
    }
} catch {
    Write-Warn "Release download failed (firewall/offline): $($_.Exception.Message)"
}

if (-not $dlSuccess) {
    $fallbackDll = @((Join-Path $scriptDir "ParcellaryDB.Net.dll"), (Join-Path $v2025Dir "ParcellaryDB.Net.dll"), (Join-Path $net8Dir "ParcellaryDB.Net.dll")) | Where-Object { Test-Path $_ } | Select-Object -First 1
    $fallbackEng = @((Join-Path $scriptDir "parcellary_engine.py"), (Join-Path $v2025Dir "parcellary_engine.py"), (Join-Path $net8Dir "parcellary_engine.py")) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($fallbackDll -and $fallbackEng) {
        Copy-Item $fallbackDll $dllTmp -Force -ErrorAction SilentlyContinue
        Copy-Item $fallbackEng $engTmp -Force -ErrorAction SilentlyContinue
        Write-Ok "Using local/existing files: DLL='$fallbackDll', Engine='$fallbackEng'."
        Record-Status "Add-in Binaries" "OK" "Loaded from local fallback"
    } else {
        Write-Warn "No local fallback DLL/engine found and download failed."
        Record-Status "Add-in Binaries" "WARN" "Download failed and no local fallback"
    }
} else {
    Record-Status "Add-in Binaries" "OK" "Downloaded from $tag"
}

if ((Test-Path $dllTmp) -and (Test-Path $engTmp)) {
    foreach ($dir in @($net8Dir, $v2025Dir)) {
        foreach ($f in @($dllTmp, $engTmp, $manifestPath)) {
            if (Test-Path $f) {
                try {
                    Copy-Item $f (Join-Path $dir (Split-Path $f -Leaf)) -Force
                } catch {
                    Write-Warn "Could not copy '$(Split-Path $f -Leaf)' to '$dir': $($_.Exception.Message)"
                }
            }
        }
        try { Get-ChildItem $dir -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue } catch {}
    }
    try { Get-ChildItem $localDir -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue } catch {}
}

Write-Host "`n=== ParcellaryDB Setup Summary ===" -ForegroundColor Cyan
foreach ($entry in $statusLog) {
    Write-Host "  $entry"
}
```[cite: 7, 8]

### Verification
1. Run `Install-ParcellaryDB.cmd`[cite: 7, 9] in a simulated worst-case run (e.g., firewall/offline or missing Python) and confirm it does not crash mid-way and prints the `ParcellaryDB Setup Summary` at the end.
2. When online, confirm `Python`, `Python Deps`, and `Add-in Binaries` all report `OK` and `import shapely, pandas, openpyxl` succeeds inside `%LOCALAPPDATA%\ParcellaryDB\venv\Scripts\python.exe`.