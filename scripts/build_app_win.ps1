<#
Build "Mangletron XP" for Windows x64 from this checkout (unsigned).

  scripts\build_app_win.ps1                 # fetch cores + ffmpeg, build, zip
  scripts\build_app_win.ps1 -SkipFetch      # reuse an existing deps folder

Environment (all optional):
  MXP_BUILD_ROOT  scratch root for venv, build, dist and zip (default $env:TEMP\mxp-build)
  MXP_DEPS        folder holding *_libretro.dll and ffmpeg.exe (default <repo>\windows-deps)
  MXP_PYTHON      Python used for the build venv (default: python on PATH, 3.11 recommended)
#>
param([switch]$SkipFetch)
$ErrorActionPreference = "Stop"

$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Root = if ($env:MXP_BUILD_ROOT) { $env:MXP_BUILD_ROOT } else { Join-Path $env:TEMP "mxp-build" }
$Deps = if ($env:MXP_DEPS) { $env:MXP_DEPS } else { Join-Path $Repo "windows-deps" }
$Py   = if ($env:MXP_PYTHON) { $env:MXP_PYTHON } else { "python" }
$Version = "2.0.04"

function Say($m) { Write-Host "`n== $m" }
function Run($exe, $argv) { & $exe @argv; if ($LASTEXITCODE -ne 0) { throw "$exe failed ($LASTEXITCODE)" } }

New-Item -ItemType Directory -Force $Root | Out-Null

Say "dependencies"
if (-not $SkipFetch) { Run $Py @((Join-Path $Repo "scripts\fetch_windows_deps.py"), "--dest", $Deps) }
foreach ($c in "fceumm", "sameboy", "mgba", "pcsx_rearmed", "blastem") {
    if (-not (Test-Path (Join-Path $Deps "${c}_libretro.dll"))) { throw "missing core ${c}_libretro.dll in $Deps" }
}
$Ffmpeg = Join-Path $Deps "ffmpeg.exe"
if (-not (Test-Path $Ffmpeg)) { throw "missing ffmpeg.exe in $Deps" }

Say "build environment"
$Venv = Join-Path $Root "venv"
if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) { Run $Py @("-m", "venv", $Venv) }
$VPy = Join-Path $Venv "Scripts\python.exe"
Run $VPy @("-m", "pip", "-q", "install", "--disable-pip-version-check", "-r", (Join-Path $Repo "packaging\requirements-app.txt"))

Say "pyinstaller"
$Dist = Join-Path $Root "dist"; $Work = Join-Path $Root "build"
Remove-Item -Recurse -Force $Dist, $Work -ErrorAction SilentlyContinue
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:MXP_REPO = $Repo; $env:MXP_CORES = $Deps; $env:MXP_FFMPEG = $Ffmpeg; $env:MXP_VERSION = $Version
Run $VPy @("-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", $Dist, "--workpath", $Work,
           (Join-Path $Repo "packaging\mangletron_win.spec"))
$App = Join-Path $Dist "Mangletron XP"
if (-not (Test-Path (Join-Path $App "Mangletron XP.exe"))) { throw "PyInstaller made no exe" }

Say "content check"
$Res = Join-Path $App "_internal"
foreach ($c in "fceumm", "sameboy", "mgba", "pcsx_rearmed", "blastem") {
    if (-not (Test-Path (Join-Path $Res "cores\${c}_libretro.dll"))) { throw "core $c not in the bundle" }
}
if (-not (Test-Path (Join-Path $Res "bin\ffmpeg.exe"))) { throw "ffmpeg.exe not in the bundle" }
foreach ($f in Get-ChildItem (Join-Path $Repo "packaging\licences") -File) {
    if (-not (Test-Path (Join-Path $Res "licences\$($f.Name)"))) { throw "licence file $($f.Name) not in the bundle" }
}
Run (Join-Path $Res "bin\ffmpeg.exe") @("-hide_banner", "-version") | Out-Null

$Zip = Join-Path $Root "Mangletron-XP-$Version-win-x64.zip"
Remove-Item -Force $Zip -ErrorAction SilentlyContinue
Compress-Archive -Path $App -DestinationPath $Zip

Say "done"
"app: $App"
"zip: $Zip"
