$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)

$lg = ".venv\Scripts\lg.exe"
$gh = if (Get-Command gh -ErrorAction SilentlyContinue) { "gh" } else { "C:\Program Files\GitHub CLI\gh.exe" }
$branch = "fix/demo-app-proxy"

Write-Host "`n[1/4] Running AST text scan on demo_app..." -ForegroundColor Cyan
& $lg scan demo_app `
  --service demo-app `
  --host geoapify=api.geoapify.com `
  --host open-meteo=api.open-meteo.com `
  --host frankfurter=api.frankfurter.dev `
  --sandbox-gate https://localhost:8443 `
  --format text `
  --fail-on-new-high
Write-Host "text scan exit=$LASTEXITCODE"

Write-Host "`n[2/4] Writing SARIF report to demo_app\scan.sarif..." -ForegroundColor Cyan
& $lg scan demo_app `
  --service demo-app `
  --host geoapify=api.geoapify.com `
  --host open-meteo=api.open-meteo.com `
  --host frankfurter=api.frankfurter.dev `
  --sandbox-gate https://localhost:8443 `
  --format sarif `
  --fail-on-new-high > demo_app\scan.sarif
Write-Host "sarif scan exit=$LASTEXITCODE -> demo_app\scan.sarif"

Write-Host "`n[3/4] Committing and pushing demo_app/ to branch $branch..." -ForegroundColor Cyan
git checkout -B $branch
git add demo_app/
git commit -m "Route demo_app vendor calls through LicenseGate"
if ($LASTEXITCODE -ne 0) {
  Write-Host "No new changes to commit on demo_app/." -ForegroundColor Yellow
}
git push -u origin $branch

Write-Host "`n[4/4] Opening pull request with gh..." -ForegroundColor Cyan
& $gh auth status
if ($LASTEXITCODE -ne 0) {
  Write-Host "Not authenticated with GitHub CLI. Run '$gh auth login' first, then re-run this script." -ForegroundColor Yellow
  exit 1
}
& $gh pr create --base main --head $branch `
  --title "Route demo_app vendor calls through LicenseGate" `
  --body "AST scan report attached in demo_app/scan.sarif. Patched direct vendor calls in demo_app/ to use LG_GATE_URL, X-LG-Key, and Frankfurter v2."
