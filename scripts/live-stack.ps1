# Start an ephemeral, loopback-only integration lab. No production settings required.
param([switch]$Fifth)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$project = 'computehub-ops-lab'
$old = docker ps -aq --filter "label=com.docker.compose.project=$project"
if ($LASTEXITCODE -or $old) { throw 'Docker unavailable or this lab is already running' }
$nonce = [guid]::NewGuid().ToString('N')
$env:OPS_LAB_PASSWORD = [guid]::NewGuid().ToString('N')
$env:OPS_LAB_SESSION = $nonce
$env:OPS_LAB_SUITE = if ($Fifth) { 'fifth' } else { 'original' }
$lab = Join-Path $PWD "runs\$nonce"
New-Item -ItemType Directory -Path $lab | Out-Null
Write-Output "Lab controls: $lab"
try {
    docker compose -f compose.live.yaml -p $project up --wait --wait-timeout 160 -d
    if ($LASTEXITCODE) { throw 'Failed to start isolated services' }
    docker compose -f compose.live.yaml -p $project ps
    # JDK 17 on Windows cannot always bind its selector socket via a DOS 8.3 TEMP alias.
    mvn -q -f lab/pom.xml "-Dtest=LiveQuotaIT" "-DargLine=-Djdk.net.unixdomain.tmpdir=`"$lab`"" test
    if ($LASTEXITCODE) { throw 'Live integration test failed' }
} finally {
    docker compose -f compose.live.yaml -p $project down --timeout 12
    $env:OPS_LAB_PASSWORD = $null
    $env:OPS_LAB_SESSION = $null
    $env:OPS_LAB_SUITE = $null
}
