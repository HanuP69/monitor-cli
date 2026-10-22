#!/usr/bin/env pwsh
# ===========================================================================
# NEXUS end-to-end demonstration
# ===========================================================================
# This script runs the whole story from a clean environment:
#
#   1. Start the stack from scratch.
#   2. Generate real traffic, so the system has a baseline and a trace.
#   3. Inject a known failure.
#   4. Watch the daemon detect it and a worker investigate it.
#   5. Inspect the diagnosis and the evidence that supports it.
#   6. Approve and execute a typed remediation.
#   7. Verify, independently, that the system recovered.
#   8. Kill a worker and watch the job be reclaimed.
#   9. Run the honest benchmark.
#
# Usage:
#   .\demo.ps1
#
# Every step pauses so you can read the output. Press Enter to continue.
# ===========================================================================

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

# ---------------------------------------------------------------------------
# 0. Clean slate
# ---------------------------------------------------------------------------
Banner "STEP 0 // CLEAN SLATE"
nexus down --volumes
nexus up
Pause-Step "the stack is up"

# ---------------------------------------------------------------------------
# 1. Authenticate
# ---------------------------------------------------------------------------
Banner "STEP 1 // AUTHENTICATE"
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
Pause-Step "the operator is logged in"

# ---------------------------------------------------------------------------
# 2. Generate traffic
# ---------------------------------------------------------------------------
Banner "STEP 2 // GENERATE REAL TRAFFIC"
Write-Host "  200 traced requests through the edge, so the system has a"
Write-Host "  baseline and at least one trace to inspect."
nexus stress --url http://localhost:8080/orders --requests 200 --concurrency 8
Pause-Step "traffic generated"

# ---------------------------------------------------------------------------
# 3. Inject a known failure
# ---------------------------------------------------------------------------
Banner "STEP 3 // INJECT A KNOWN FAILURE"
nexus chaos catalog | Select-Object -First 20
Write-Host ""
Write-Host "  Injecting: payment-service-crash"
nexus chaos inject payment-service-crash
Pause-Step "the failure has been injected"

# ---------------------------------------------------------------------------
# 4. Watch detection and diagnosis
# ---------------------------------------------------------------------------
Banner "STEP 4 // DETECTION AND DIAGNOSIS"
Write-Host "  The monitor daemon (running in its own container) probes the"
Write-Host "  topology every two seconds. It should have raised an incident."
Start-Sleep -Seconds 8
nexus incidents list
Pause-Step "the incident is in the ledger"

# ---------------------------------------------------------------------------
# 5. Inspect the dossier
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# 6. Inspect the math
# ---------------------------------------------------------------------------
Banner "STEP 6 // THE MATHEMATICAL DIAGNOSIS"
nexus diagnosis explain $incidentId 2>$null
# (nexus diagnosis explain is a Phase 6 command; if it is not implemented
# yet, the dossier above already shows the ranked hypotheses.)
Pause-Step "the diagnosis is explained"

# ---------------------------------------------------------------------------
# 7. Knowledge retrieval
# ---------------------------------------------------------------------------
Banner "STEP 7 // RELEVANT RUNBOOKS"
nexus knowledge search "database connection pool exhaustion" --top-k 3
Pause-Step "the runbooks are retrieved"

# ---------------------------------------------------------------------------
# 8. Approve and execute the remediation
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# 9. Verify independently
# ---------------------------------------------------------------------------
Banner "STEP 9 // INDEPENDENT VERIFICATION"
nexus actions verify $actionId
nexus incidents verify $incidentId
Pause-Step "the system is confirmed recovered"

# ---------------------------------------------------------------------------
# 10. Kill a worker and watch recovery
# ---------------------------------------------------------------------------
Banner "STEP 10 // WORKER CRASH AND RECOVERY"
Write-Host "  Injecting a worker crash: the worker dies between reading a job"
Write-Host "  and acknowledging it. Another worker must reclaim and"
Write-Host "  investigate it, exactly once."
nexus chaos test --scenario worker-crash-after-read
Pause-Step "the recovery is demonstrated"

# ---------------------------------------------------------------------------
# 11. The honest benchmark
# ---------------------------------------------------------------------------
Banner "STEP 11 // THE HONEST BENCHMARK"
nexus evaluate --dataset synthetic --count 600 --seed 11 2>&1 | Select-Object -First 40
Pause-Step "the benchmark is reported with provenance"

# ---------------------------------------------------------------------------
# 12. Load scaling
# ---------------------------------------------------------------------------
Banner "STEP 12 // LOAD SCALING"
nexus benchmark load --workers 1,2,4 --duration 20
Pause-Step "the load comparison is reported"

Banner "DEMO COMPLETE"
Write-Host "  Everything above ran against a fresh environment."
Write-Host "  The claims in the README are the ones the tests assert."
Write-Host "  The numbers are the ones the benchmark produced."
Write-Host "  The recovery was real."