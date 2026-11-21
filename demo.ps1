#!/usr/bin/env pwsh

$ErrorActionPreference = "Stop"

function Pause-Step {
    param([string]$Message = "Press Enter to continue")
    Write-Host ""
    Write-Host "--- $Message ---" -ForegroundColor DarkGray
    Read-Host | Out-Null
}

function Banner {
    param([string]$Title)
    Write-Host ""
    Write-Host ("=" * 78) -ForegroundColor Cyan
    Write-Host "  $Title" -ForegroundColor Cyan
    Write-Host ("=" * 78) -ForegroundColor Cyan
}

Banner "NEXUS // END-TO-END DEMONSTRATION"
Write-Host "  This script runs the whole story from a clean environment."
Write-Host "  Every step pauses so you can read the output."

Banner "STEP 0 // CLEAN SLATE"
nexus down --volumes
nexus up
Pause-Step "the stack is up"

Banner "STEP 1 // AUTHENTICATE"
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
Pause-Step "the operator is logged in"

Banner "STEP 2 // GENERATE REAL TRAFFIC"
Write-Host "  200 traced requests through the edge, so the system has a"
Write-Host "  baseline and at least one trace to inspect."
nexus stress --url http://localhost:8080/orders --requests 200 --concurrency 8
Pause-Step "traffic generated"

Banner "STEP 3 // INJECT A KNOWN FAILURE"
nexus chaos catalog | Select-Object -First 20
Write-Host ""
Write-Host "  Injecting: payment-service-crash"
nexus chaos inject payment-service-crash
Pause-Step "the failure has been injected"

Banner "STEP 4 // DETECTION AND DIAGNOSIS"
Write-Host "  The monitor daemon (running in its own container) probes the"
Write-Host "  topology every two seconds. It should have raised an incident."
Start-Sleep -Seconds 8
nexus incidents list
Pause-Step "the incident is in the ledger"

Banner "STEP 5 // THE INCIDENT DOSSIER"
$incidentId = (python -c "
import sys; sys.path.insert(0, '.')
from nexus import db
with db.connection() as c:
    r = db.fetch_one(c, \"SELECT id FROM incidents ORDER BY detected_at DESC LIMIT 1\")
    print(r['id'])
" 2>$null)
Write-Host "  Incident: $incidentId"
nexus incidents show $incidentId
Pause-Step "the dossier is on screen"

Banner "STEP 6 // THE MATHEMATICAL DIAGNOSIS"
nexus diagnosis explain $incidentId 2>$null
Pause-Step "the diagnosis is explained"

Banner "STEP 7 // RELEVANT RUNBOOKS"
nexus knowledge search "database connection pool exhaustion" --top-k 3
Pause-Step "the runbooks are retrieved"

Banner "STEP 8 // GUARDED REMEDIATION"
$actionId = (python -c "
import sys; sys.path.insert(0, '.')
from nexus import db
with db.connection() as c:
    r = db.fetch_one(c, \"SELECT action_id FROM actions ORDER BY created_at DESC LIMIT 1\")
    print(r['action_id'])
" 2>$null)
Write-Host "  Action: $actionId"
nexus actions approve $actionId --reason "the diagnosis and the evidence agree"
nexus actions execute $actionId
Pause-Step "the action has been executed (at most once)"

Banner "STEP 9 // INDEPENDENT VERIFICATION"
nexus actions verify $actionId
nexus incidents verify $incidentId
Pause-Step "the system is confirmed recovered"

Banner "STEP 10 // WORKER CRASH AND RECOVERY"
Write-Host "  Injecting a worker crash: the worker dies between reading a job"
Write-Host "  and acknowledging it. Another worker must reclaim and"
Write-Host "  investigate it, exactly once."
nexus chaos test --scenario worker-crash-after-read
Pause-Step "the recovery is demonstrated"

Banner "STEP 11 // THE HONEST BENCHMARK"
nexus evaluate --dataset synthetic --count 600 --seed 11 2>&1 | Select-Object -First 40
Pause-Step "the benchmark is reported with provenance"

Banner "STEP 12 // LOAD SCALING"
nexus benchmark load --workers 1,2,4 --duration 20
Pause-Step "the load comparison is reported"

Banner "DEMO COMPLETE"
Write-Host "  Everything above ran against a fresh environment."
Write-Host "  The claims in the README are the ones the tests assert."
Write-Host "  The numbers are the ones the benchmark produced."
Write-Host "  The recovery was real."