$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)

$lg = ".venv\Scripts\lg.exe"
$gh = if (Get-Command gh -ErrorAction SilentlyContinue) { "gh" } else { "C:\Program Files\GitHub CLI\gh.exe" }
$branch = "fix/demo-app-proxy"
$scanArgs = @(
  "scan", "demo_app",
  "--service", "demo-app",
  "--host", "geoapify=api.geoapify.com",
  "--host", "open-meteo=api.open-meteo.com",
  "--host", "frankfurter=api.frankfurter.dev",
  "--sandbox-gate", "https://localhost:8443",
  "--format", "text",
  "--fail-on-new-high"
)

Write-Host "`n[1/5] Scanning demo_app for direct vendor calls..." -ForegroundColor Cyan
$output = & $lg @scanArgs
$output | ForEach-Object { Write-Host $_ }
Write-Host "initial scan exit=$LASTEXITCODE"

Write-Host "`n[2/5] Applying all emitted --apply <id> patches..." -ForegroundColor Cyan
$ids = $output | Select-String -Pattern "--apply (\S+)" -AllMatches | ForEach-Object {
  $_.Matches | ForEach-Object { $_.Groups[1].Value }
}
foreach ($id in $ids) {
  Write-Host "Applying patch $id..."
  & $lg @scanArgs --apply $id | Out-Null
}
if (-not $ids) {
  Write-Host "No pending patches to apply." -ForegroundColor Yellow
}

Write-Host "`n[3/5] Rescanning demo_app and writing SARIF report..." -ForegroundColor Cyan
& $lg @scanArgs
Write-Host "rescan text exit=$LASTEXITCODE"
$sarifArgs = $scanArgs -replace "^text$", "sarif"
& $lg @sarifArgs > demo_app\scan.sarif
Write-Host "sarif scan exit=$LASTEXITCODE -> demo_app\scan.sarif"

Write-Host "`n[4/5] Committing and pushing demo_app/ to branch $branch..." -ForegroundColor Cyan
git checkout -B $branch
git add demo_app/
git commit -m "Auto-patch demo_app vendor calls through LicenseGate"
if ($LASTEXITCODE -ne 0) {
  Write-Host "No new changes to commit on demo_app/." -ForegroundColor Yellow
}
git push -u origin $branch

Write-Host "`n[5/5] Opening pull request with gh..." -ForegroundColor Cyan
& $gh auth status
if ($LASTEXITCODE -ne 0) {
  Write-Host "Not authenticated with GitHub CLI. Run '$gh auth login' first, then re-run this script." -ForegroundColor Yellow
  exit 1
}
& $gh pr create --base main --head $branch `
  --title "Route demo_app vendor calls through LicenseGate" `
  --body "Auto-patched direct vendor calls in demo_app/ using lg scan --apply. SARIF report attached in demo_app/scan.sarif."
