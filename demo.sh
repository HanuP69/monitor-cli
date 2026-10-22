#!/usr/bin/env bash
# ===========================================================================
# NEXUS end-to-end demonstration
# ===========================================================================
# See demo.ps1 for the full commentary. This is the bash equivalent.
# ===========================================================================

set -euo pipefail

pause() { echo; echo "--- $1 ---"; read -r _; }

echo "========================================================================"
echo "  NEXUS // END-TO-END DEMONSTRATION"
echo "========================================================================"

echo "STEP 0 // CLEAN SLATE"
nexus down --volumes
nexus up
pause "the stack is up"

echo "STEP 1 // AUTHENTICATE"
nexus auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN
pause "the operator is logged in"

echo "STEP 2 // GENERATE REAL TRAFFIC"
nexus stress --url http://localhost:8080/orders --requests 200 --concurrency 8
pause "traffic generated"

echo "STEP 3 // INJECT A KNOWN FAILURE"
nexus chaos catalog | head -20
echo ""
echo "Injecting: payment-service-crash"
nexus chaos inject payment-service-crash
pause "the failure has been injected"

echo "STEP 4 // DETECTION AND DIAGNOSIS"
sleep 8
nexus incidents list
pause "the incident is in the ledger"

echo "STEP 5 // THE INCIDENT DOSSIER"
INCIDENT_ID=$(python -c "
import sys; sys.path.insert(0, '.')
from nexus import db
with db.connection() as c:
    r = db.fetch_one(c, \"SELECT id FROM incidents ORDER BY detected_at DESC LIMIT 1\")
    print(r['id'])
")
nexus incidents show "$INCIDENT_ID"
pause "the dossier is on screen"

echo "STEP 6 // THE MATHEMATICAL DIAGNOSIS"
nexus diagnosis explain "$INCIDENT_ID" 2>/dev/null || true
pause "the diagnosis is explained"

echo "STEP 7 // RELEVANT RUNBOOKS"
nexus knowledge search "database connection pool exhaustion" --top-k 3
pause "the runbooks are retrieved"

echo "STEP 8 // GUARDED REMEDIATION"
ACTION_ID=$(python -c "
import sys; sys.path.insert(0, '.')
from nexus import db
with db.connection() as c:
    r = db.fetch_one(c, \"SELECT action_id FROM actions ORDER BY created_at DESC LIMIT 1\")
    print(r['action_id'])
")
nexus actions approve "$ACTION_ID" --reason "pool exhaustion confirmed; restarting the sandbox service"
nexus actions execute "$ACTION_ID"
pause "the action has been executed (at most once)"

echo "STEP 9 // INDEPENDENT VERIFICATION"
nexus actions verify "$ACTION_ID"
nexus incidents verify "$INCIDENT_ID"
pause "the system is confirmed recovered"

echo "STEP 10 // WORKER CRASH AND RECOVERY"
nexus chaos test --scenario worker-crash-after-read
pause "the recovery is demonstrated"

echo "STEP 11 // THE HONEST BENCHMARK"
nexus evaluate --dataset synthetic --count 600 --seed 11 2>&1 | head -40
pause "the benchmark is reported with provenance"

echo "STEP 12 // LOAD SCALING"
nexus benchmark load --workers 1,2,4 --duration 20
pause "the load comparison is reported"

echo "========================================================================"
echo "  DEMO COMPLETE"
echo "========================================================================"