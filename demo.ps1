#!/usr/bin/env pwsh
$ErrorActionPreference = "Stop"
Push-Location -LiteralPath $PSScriptRoot
try {
    python -m scripts.demo
    if ($LASTEXITCODE -ne 0) { throw "NEXUS demo failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}
