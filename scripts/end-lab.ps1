Set-Location (Split-Path $PSScriptRoot -Parent)
$ready = Get-Content 'runs/active.json' -Encoding UTF8 -Raw | ConvertFrom-Json
if ($ready.session -notmatch '^[a-f0-9]{32}$') { throw 'Missing session' }
New-Item -ItemType File -Path "runs\$($ready.session)\finish" -ErrorAction Stop | Out-Null
