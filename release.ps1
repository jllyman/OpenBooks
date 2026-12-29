<#
Publish a new OpenBooks version to GitHub so installed copies can update.

    .\release.ps1 1.3.0
    .\release.ps1 1.3.0 -Notes "Adds a mileage field to automotive tickets."

What it does, stopping at the first problem:
  1. Checks: GitHub CLI signed in, on the main branch, nothing uncommitted,
     the version is newer than the current one and not used yet.
  2. Asks for release notes (opens Notepad if -Notes is not given). Users
     see these in the app before they install.
  3. Sets app\version.py and runs the upgrade safety check on a COPY of your
     company file (tools\upgrade_check.py). Any lost or changed data stops it.
  4. Builds the installer and its .sha256 checksum.
  5. Shows a summary and asks you to confirm, then commits the version,
     tags it vX.Y.Z, pushes to GitHub and creates the GitHub Release.
#>
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$Notes
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$python = ".venv\Scripts\python.exe"

function Stop-Release($message) {
    Write-Host ""
    Write-Host "Release stopped: $message" -ForegroundColor Red
    exit 1
}

# 1. Checks
if ($Version -notmatch '^\d+\.\d+\.\d+$') { Stop-Release "version must look like 1.3.0" }
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { Stop-Release "GitHub CLI not found. Install it: winget install GitHub.cli" }
gh auth status *> $null
if ($LASTEXITCODE -ne 0) { Stop-Release "GitHub CLI is not signed in. Run: gh auth login" }
$branch = (git branch --show-current).Trim()
if ($branch -ne "main") { Stop-Release "releases are made from the main branch (you are on $branch)" }
if (git status --porcelain) { Stop-Release "there are uncommitted changes. Commit or undo them first." }
$current = (& $python -c "from app.version import __version__; print(__version__)").Trim()
$newer = (& $python -c "from app.version import version_tuple as v; print(v('$Version') >= v('$current'))").Trim()
if ($newer -ne "True") { Stop-Release "$Version is older than the current version $current" }
git fetch --tags --quiet origin
if (git tag --list "v$Version") { Stop-Release "tag v$Version already exists" }

# 2. Release notes
$notesFile = Join-Path $env:TEMP "openbooks-release-notes-$Version.md"
if ($Notes) {
    Set-Content -Path $notesFile -Value $Notes -Encoding utf8
} else {
    Set-Content -Path $notesFile -Encoding utf8 -Value "What's new in OpenBooks ${Version}:`r`n`r`n- "
    Write-Host "Write the release notes in Notepad, save, and close it to continue..."
    Start-Process notepad.exe -ArgumentList "`"$notesFile`"" -Wait
}
$notesText = (Get-Content $notesFile -Raw).Trim()
if (-not $notesText -or $notesText -match '^What''s new in OpenBooks [\d.]+:\s*-?$') { Stop-Release "release notes are empty" }

# 3. Version + upgrade safety check
$versionFile = "app\version.py"
$originalVersionFile = Get-Content $versionFile -Raw
(Get-Content $versionFile -Raw) -replace '__version__ = "[^"]+"', "__version__ = `"$Version`"" | Set-Content $versionFile -Encoding utf8 -NoNewline
Write-Host "Running the upgrade safety check on a copy of your company file..."
& $python tools\upgrade_check.py
if ($LASTEXITCODE -ne 0) {
    Set-Content $versionFile -Value $originalVersionFile -Encoding utf8 -NoNewline
    Stop-Release "the upgrade safety check failed (see above). Nothing was published."
}

# 4. Build
Write-Host "Building the installer..."
& "$PSScriptRoot\build_installer.bat" $Version
if ($LASTEXITCODE -ne 0) {
    Set-Content $versionFile -Value $originalVersionFile -Encoding utf8 -NoNewline
    Stop-Release "the build failed. Nothing was published."
}
$installer = "dist\OpenBooks-Setup-$Version.exe"
$hash = (Get-FileHash $installer -Algorithm SHA256).Hash.ToLower()
$checksum = "$installer.sha256"
Set-Content -Path $checksum -Value "$hash  OpenBooks-Setup-$Version.exe" -Encoding ascii

# 5. Confirm and publish
Write-Host ""
Write-Host "Ready to publish OpenBooks $Version (was $current)" -ForegroundColor Cyan
Write-Host "  Installer: $installer  ($([math]::Round((Get-Item $installer).Length / 1MB, 1)) MB)"
Write-Host "  SHA-256:   $hash"
Write-Host "  Notes:"
$notesText -split "`n" | ForEach-Object { Write-Host "    $_" }
Write-Host ""
Write-Host "This pushes main and tag v$Version to GitHub and creates a public release that every installed copy will offer."
$answer = Read-Host "Publish now? Type yes to continue"
if ($answer -ne "yes") {
    Set-Content $versionFile -Value $originalVersionFile -Encoding utf8 -NoNewline
    Stop-Release "you chose not to publish. The version number was put back; the built installer is in dist."
}

git add $versionFile
git commit -m "Release v$Version" | Out-Null
git tag -a "v$Version" -m "OpenBooks $Version"
git push origin main
if ($LASTEXITCODE -ne 0) { Stop-Release "git push failed. The release commit and tag are local only; fix the push and run: git push origin main v$Version, then gh release create." }
git push origin "v$Version"
gh release create "v$Version" $installer $checksum --title "OpenBooks $Version" --notes-file $notesFile
if ($LASTEXITCODE -ne 0) { Stop-Release "creating the GitHub release failed. The tag is pushed; retry with: gh release create v$Version $installer $checksum --title `"OpenBooks $Version`" --notes-file `"$notesFile`"" }

Write-Host ""
Write-Host "Published OpenBooks $Version. Installed copies will offer it the next time they start." -ForegroundColor Green
