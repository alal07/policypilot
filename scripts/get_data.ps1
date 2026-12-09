# Fetches the course dataset into this project (Windows PowerShell).
# Copies data/, changes/ and eval/questions_public.jsonl from the course repository.
# These paths are git-ignored: the data belongs to the programme and is not redistributed here.

$ErrorActionPreference = "Stop"
$CourseRepo = "https://github.com/fnusatvik07/p1-policypilot.git"
$Root = Split-Path -Parent $PSScriptRoot
$Cache = Join-Path $Root ".course"

if (Test-Path (Join-Path $Cache ".git")) {
    Write-Host "Updating course repo in $Cache"
    git -C $Cache pull --ff-only
} else {
    Write-Host "Cloning course repo into $Cache"
    git clone --depth 1 $CourseRepo $Cache
}
if ($LASTEXITCODE -ne 0) { throw "git failed with exit code $LASTEXITCODE" }

foreach ($dir in @("data", "changes")) {
    $dest = Join-Path $Root $dir
    if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
    Copy-Item -Recurse (Join-Path $Cache $dir) $dest
    Write-Host "Copied $dir/"
}

New-Item -ItemType Directory -Force (Join-Path $Root "eval") | Out-Null
Copy-Item (Join-Path $Cache "eval/questions_public.jsonl") (Join-Path $Root "eval/questions_public.jsonl") -Force
Write-Host "Copied eval/questions_public.jsonl"
Write-Host "Done."
