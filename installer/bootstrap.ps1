param(
    [switch]$Repair,
    [string]$InstallDir = (Split-Path -Parent $MyInvocation.MyCommand.Path)
)

$ErrorActionPreference = "Stop"
$DataDir = Join-Path $env:LOCALAPPDATA "Conductor"
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
$LogFile = Join-Path $DataDir "bootstrap.log"

function Write-Log([string]$Message) {
    $line = "$(Get-Date -Format o) $Message"
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    Write-Host $line
}

function Find-Python311Plus {
    $candidates = @("py", "python", "python3")
    foreach ($cmd in $candidates) {
        $exe = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $exe) { continue }
        try {
            if ($cmd -eq "py") {
                $ver = & $exe.Source -3 -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null
                $pathOut = & $exe.Source -3 -c "import sys; print(sys.executable)" 2>$null
            } else {
                $ver = & $exe.Source -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')" 2>$null
                $pathOut = & $exe.Source -c "import sys; print(sys.executable)" 2>$null
            }
            if ($ver -match '^(\d+)\.(\d+)$') {
                $maj = [int]$Matches[1]
                $min = [int]$Matches[2]
                if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 11)) {
                    return $pathOut.Trim()
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

Write-Log "Conductor bootstrap started (InstallDir=$InstallDir Repair=$Repair)"

$pyExe = Find-Python311Plus
if (-not $pyExe) {
    Write-Log "ERROR: Python 3.11 or newer was not found on PATH."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Log "Attempting user-scope Python 3.12 installation via winget..."
        & $winget.Source install --id Python.Python.3.12 --scope user --silent --accept-source-agreements --accept-package-agreements
        $pyExe = Find-Python311Plus
    }
}
if (-not $pyExe) {
    Write-Log "FATAL: Install Python 3.11+ from python.org and run Repair."
    exit 1
}
Write-Log "Using Python: $pyExe"

$venvDir = Join-Path $InstallDir ".venv"
if ($Repair -and (Test-Path $venvDir)) {
    Write-Log "Removing existing venv for clean repair..."
    Remove-Item -Recurse -Force $venvDir
}

if (-not (Test-Path (Join-Path $venvDir "Scripts\python.exe"))) {
    Write-Log "Creating virtual environment at $venvDir..."
    & $pyExe -m venv $venvDir
}

$venvPy = Join-Path $venvDir "Scripts\python.exe"
$venvPip = Join-Path $venvDir "Scripts\pip.exe"
$payloadDir = Join-Path $InstallDir "payload"

if (Test-Path $payloadDir) {
    $wheels = Get-ChildItem -Path $payloadDir -Filter "*.whl" -ErrorAction SilentlyContinue
    if ($wheels.Count -gt 0) {
        $conductorWhl = $wheels | Where-Object { $_.Name -like "conductor-*.whl" } | Select-Object -First 1
        if ($wheels.Count -gt 1) {
            Write-Log "Installing offline from bundled wheelhouse in $payloadDir..."
            & $venvPip install --no-index --find-links $payloadDir conductor
        } elseif ($conductorWhl) {
            Write-Log "Installing Conductor wheel ($($conductorWhl.Name))..."
            & $venvPip install $conductorWhl.FullName
        }
    }
} elseif (Test-Path (Join-Path $InstallDir "pyproject.toml")) {
    Write-Log "Installing editable from source folder..."
    & $venvPip install -e $InstallDir
} else {
    Write-Log "ERROR: No wheel payload or source pyproject.toml found in $InstallDir"
    exit 1
}

$verCheck = & $venvPy -m conductor --version 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Log "ERROR: conductor --version failed: $verCheck"
    exit 1
}
Write-Log "Installed: $verCheck"

$gitCmd = Get-Command git -ErrorAction SilentlyContinue
if (-not $gitCmd) {
    Write-Log "WARNING: git not found on PATH. Install Git for Windows before running tasks."
} else {
    Write-Log "Found git: $(& $gitCmd.Source --version)"
}

Write-Log "Bootstrap completed successfully."
exit 0
