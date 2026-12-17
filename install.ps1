# Ownbox installer for Windows. Linux and macOS use install.sh.
#
#   irm https://raw.githubusercontent.com/BogdanStamenovic/ownbox/main/install.ps1 | iex
#
# It installs Git and Python >= 3.10 through winget when they are missing (or
# scoop/choco when one of those is what the machine has; with none of them it
# installs scoop, which needs no administrator rights), clones Ownbox into
# %LOCALAPPDATA%\ownbox\tools\ownbox, builds a virtual environment, registers
# Ownbox as an installed tool so `ownbox self-update` works, and adds the
# launcher directory to the user PATH. Rerunning it upgrades in place. An
# existing pipx installation of Ownbox is removed and replaced.
#
# Environment (set before running, e.g. $env:OWNBOX_DRY_RUN = '1'):
#   OWNBOX_REPO            GitHub OWNER/NAME to install from (default BogdanStamenovic/ownbox)
#   OWNBOX_REF             branch or tag to install (default: the repository's default branch)
#   OWNBOX_SOURCE          git URL or local path to clone instead of github.com/$OWNBOX_REPO
#   OWNBOX_BIN_DIR         launcher directory (default %LOCALAPPDATA%\ownbox\bin)
#   OWNBOX_NO_MODIFY_PATH  1 leaves the user PATH alone
#   OWNBOX_NO_GH           1 skips installing the GitHub CLI
#   OWNBOX_DRY_RUN         1 prints what would happen and changes nothing

# Everything sits inside a script block so that `irm | iex` neither leaks
# variables into the caller's session nor kills it with `exit`.
& {
    $ErrorActionPreference = 'Stop'
    Set-StrictMode -Version 2

    function Get-Setting([string]$Name, [string]$Default) {
        $value = [Environment]::GetEnvironmentVariable($Name)
        if ([string]::IsNullOrEmpty($value)) { return $Default }
        return $value
    }

    $Repo = Get-Setting 'OWNBOX_REPO' 'BogdanStamenovic/ownbox'
    $Ref = Get-Setting 'OWNBOX_REF' ''
    $Source = Get-Setting 'OWNBOX_SOURCE' "https://github.com/$Repo.git"
    $DataDir = Join-Path $env:LOCALAPPDATA 'ownbox'
    $Dest = Join-Path $DataDir 'tools\ownbox'
    $BinDir = Get-Setting 'OWNBOX_BIN_DIR' (Join-Path $DataDir 'bin')
    $DryRun = (Get-Setting 'OWNBOX_DRY_RUN' '0') -eq '1'

    function Say([string]$Message) { Write-Host "==> $Message" }
    function Fail([string]$Message) { throw "ownbox installer: $Message" }
    function Have([string]$Command) { [bool](Get-Command $Command -ErrorAction SilentlyContinue) }

    # Run a native command (or only print it), failing on a non-zero exit code;
    # PowerShell 5.1 does not do that for native programs on its own.
    function Invoke-Step([string]$Exe, [string[]]$Arguments) {
        Write-Host "  `$ $Exe $($Arguments -join ' ')"
        if ($DryRun) { return }
        & $Exe @Arguments
        if ($LASTEXITCODE -ne 0) { Fail "command failed (exit $LASTEXITCODE): $Exe $($Arguments -join ' ')" }
    }

    # Installers write PATH into the registry; this session would never see it.
    function Update-SessionPath {
        $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
        $user = [Environment]::GetEnvironmentVariable('Path', 'User')
        $env:Path = (@($machine, $user, $env:Path) | Where-Object { $_ }) -join ';'
        $shims = Join-Path (Get-Setting 'SCOOP' (Join-Path $HOME 'scoop')) 'shims'
        if ((Test-Path $shims) -and ($env:Path -notlike "*$shims*")) { $env:Path = "$env:Path;$shims" }
    }

    # --- package manager ---------------------------------------------------------

    $Pm = $null
    foreach ($candidate in 'winget', 'scoop', 'choco') {
        if (Have $candidate) { $Pm = $candidate; break }
    }
    if (-not $Pm) {
        Say 'no package manager found; installing scoop (https://scoop.sh, no admin rights needed)'
        if (-not $DryRun) {
            Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force
            $installer = Invoke-RestMethod -Uri 'https://get.scoop.sh'
            $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
                [Security.Principal.WindowsBuiltInRole]::Administrator)
            # Scoop refuses to install from an elevated shell unless told to.
            if ($isAdmin) { & ([scriptblock]::Create($installer)) -RunAsAdmin }
            else { & ([scriptblock]::Create($installer)) }
            Update-SessionPath
        }
        $Pm = 'scoop'
    }

    $Packages = @{
        winget = @{ git = 'Git.Git'; python = 'Python.Python.3.12'; gh = 'GitHub.cli' }
        scoop  = @{ git = 'git'; python = 'python'; gh = 'gh' }
        choco  = @{ git = 'git'; python = 'python'; gh = 'gh' }
    }

    function Install-Package([string]$Name) {
        $package = $Packages[$Pm][$Name]
        switch ($Pm) {
            'winget' {
                Invoke-Step 'winget' @('install', '--id', $package, '--exact', '--silent',
                    '--accept-package-agreements', '--accept-source-agreements')
            }
            'scoop' { Invoke-Step 'scoop' @('install', $package) }
            'choco' { Invoke-Step 'choco' @('install', '-y', $package) }
        }
        if (-not $DryRun) { Update-SessionPath }
    }

    # --- git ---------------------------------------------------------------------

    if (-not (Have 'git')) {
        Say 'installing Git'
        Install-Package 'git'
        if (-not $DryRun -and -not (Have 'git')) { Fail 'Git was installed but is not on PATH; open a new terminal and rerun' }
    }

    # --- python >= 3.10 ------------------------------------------------------------

    # The Microsoft Store puts a python.exe stub on PATH that only opens the Store,
    # so a candidate counts only if it actually runs and reports a good version.
    function Find-Python {
        $candidates = @(@('py', '-3'), @('python'), @('python3'))
        foreach ($candidate in $candidates) {
            if (-not (Have $candidate[0])) { continue }
            $exe = $candidate[0]
            $rest = @($candidate | Select-Object -Skip 1)
            try {
                $out = & $exe @rest -c 'import sys, venv, ensurepip; print(sys.version_info >= (3, 10)); print(sys.executable)' 2>$null
            } catch { continue }
            if ($LASTEXITCODE -eq 0 -and $out -and $out[0] -eq 'True') { return $out[1] }
        }
        return $null
    }

    $Python = Find-Python
    if (-not $Python) {
        Say 'installing Python 3.12'
        Install-Package 'python'
        if ($DryRun) { $Python = 'python' }
        else {
            $Python = Find-Python
            if (-not $Python) { Fail 'Python was installed but no Python >= 3.10 runs; open a new terminal and rerun' }
        }
    }
    Say "using Python: $Python"

    # --- GitHub CLI (optional) ------------------------------------------------------

    if ((Get-Setting 'OWNBOX_NO_GH' '0') -ne '1' -and -not (Have 'gh')) {
        Say 'installing the GitHub CLI (used for private repositories; OWNBOX_NO_GH=1 skips)'
        try { Install-Package 'gh' }
        catch { Write-Warning "could not install the GitHub CLI; public repositories still work ($_)" }
    }

    # --- checkout ---------------------------------------------------------------------

    if (Test-Path (Join-Path $Dest '.git')) {
        Say "updating the existing checkout at $Dest"
        $fetch = @('-C', $Dest, 'fetch', '--quiet', 'origin')
        if ($Ref) { $fetch += $Ref }
        Invoke-Step 'git' $fetch
        Invoke-Step 'git' @('-C', $Dest, 'merge', '--ff-only', '--quiet', 'FETCH_HEAD')
    } else {
        if (Test-Path $Dest) { Fail "$Dest exists but is not a git checkout; move it away and rerun" }
        Say "cloning $Source into $Dest"
        if (-not $DryRun) { New-Item -ItemType Directory -Force -Path (Split-Path $Dest) | Out-Null }
        $clone = @('clone', '--quiet')
        if ($Ref) { $clone += @('--branch', $Ref) }
        Invoke-Step 'git' ($clone + @($Source, $Dest))
    }

    $VenvPython = Join-Path $Dest '.venv\Scripts\python.exe'
    if (-not (Test-Path $VenvPython)) {
        Say 'creating the virtual environment'
        Invoke-Step $Python @('-m', 'venv', '--clear', (Join-Path $Dest '.venv'))
    }
    Say 'installing Ownbox into it'
    Invoke-Step $VenvPython @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '-e', $Dest)

    # --- replace a pipx installation ----------------------------------------------------

    if (Have 'pipx') {
        $listed = & pipx list --short 2>$null
        if ($LASTEXITCODE -eq 0 -and ($listed | Where-Object { $_ -match '^ownbox ' })) {
            Say 'removing the old pipx installation of Ownbox'
            Invoke-Step 'pipx' @('uninstall', 'ownbox')
        }
    }

    # --- register Ownbox as its own tool (launcher + user PATH) ------------------------------

    Say 'registering Ownbox as an installed tool'
    $env:OWNBOX_BIN_DIR = $BinDir
    Invoke-Step $VenvPython @('-m', 'ownbox', '_adopt-self', $Dest, $Repo)

    if ($DryRun) {
        Write-Host ''
        Write-Host 'Dry run: nothing was changed.'
        return
    }
    if ($env:Path -notlike "*$BinDir*") { $env:Path = "$BinDir;$env:Path" }
    & $VenvPython -m ownbox --version

    Write-Host @"

Ownbox is installed. Next steps (in a new terminal, so PATH is fresh):
  gh auth login          # once, for private repositories and higher API limits
  ownbox sync            # read your repositories
  ownbox search          # see what you can install
Upgrade later with: ownbox self-update
"@
}
