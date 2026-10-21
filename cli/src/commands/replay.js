import fs from 'fs';
import path from 'path';

function renderBar(pct, width = 20) {
  const filled = Math.round((pct / 100) * width);
  const empty = width - filled;
  return `[${'#'.repeat(filled)}${'.'.repeat(empty)}]`;
}

export async function handleReplay(filePath) {
  const resolvedPath = path.resolve(process.cwd(), filePath);
  if (!fs.existsSync(resolvedPath)) {
    console.error(`\n[ERROR] Dataset file not found at: ${resolvedPath}\n`);
    process.exit(1);
  }

  let data;
  try {
    const raw = fs.readFileSync(resolvedPath, 'utf-8');
    data = JSON.parse(raw);
  } catch (err) {
    console.error(`\n[ERROR] Failed to parse JSON dataset: ${err.message}\n`);
    process.exit(1);
  }

  console.log(`\n======================================================================`);
  console.log(`  NEXUS // REAL-WORLD TELEMETRY REPLAY & INVESTIGATION ENGINE`);
  console.log(`======================================================================`);
  console.log(`  SOURCE FILE:    ${path.basename(resolvedPath)}`);
  console.log(`  INGESTION ORIGIN: ${data.source || 'External OTLP Stream'}`);
  console.log(`  CLUSTER:        ${data.cluster || 'k8s-cluster'}`);
  console.log(`  INCIDENT ID:    ${data.incident_id || 'PROD-INCIDENT'}`);
  console.log(`  TARGET NODE:    ${(data.service || '').toUpperCase()}`);
  console.log(`  TIMESTAMP:      ${data.timestamp || new Date().toISOString()}`);
  console.log(`----------------------------------------------------------------------`);
  console.log(`  SYMPTOMATIC BREACHES INGESTED (${(data.symptoms || []).length})`);
  console.log(`----------------------------------------------------------------------`);

  for (const s of data.symptoms || []) {
    const z = s.zScore ? `(Z=${s.zScore.toFixed(1)})` : '';
    console.log(`  * ${s.metric.padEnd(20, ' ')} : ${s.value} [BASELINE: ${s.baseline}] ${z}`);
  }

  if (data.logs && data.logs.length > 0) {
    console.log(`----------------------------------------------------------------------`);
    console.log(`  RAW LOG SIGNATURES EXTRACTED (${data.logs.length})`);
    console.log(`----------------------------------------------------------------------`);
    for (const l of data.logs) {
      console.log(`  > ${l}`);
    }
  }

  console.log(`----------------------------------------------------------------------`);
  console.log(`  DISPATCHING TO LANGGRAPH MULTI-AGENT SWARM & QDRANT RAG...`);
  console.log(`----------------------------------------------------------------------`);

  try {
    const res = await fetch('http://localhost:8000/triage', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        incident_id: data.incident_id,
        service: data.service,
        symptoms: data.symptoms
      })
    });

    const triageData = await res.json();
    const diag = triageData.diagnosis || {};
    const candidates = diag.candidates || {};
    const entries = Object.entries(candidates).sort((a, b) => b[1] - a[1]);

    const histMatches = triageData.historical_evidence || [];
    if (histMatches.length > 0) {
      console.log(`  QDRANT VECTOR MATCHES FOUND IN KNOWLEDGE BASE (${histMatches.length})`);
      for (const h of histMatches) {
        console.log(`  - ${h.document} (Cosine Sim: ${Math.round(h.similarity * 100)}%) -> Root Cause Tag: [${(h.rootCause || '').toUpperCase()}]`);
      }
      console.log(`----------------------------------------------------------------------`);
    }

    if (entries.length > 0) {
      console.log(`  BAYESIAN POSTERIOR PROBABILITY SPECTRUM`);
      console.log(`----------------------------------------------------------------------`);
      for (const [cause, prob] of entries) {
        const pct = Math.round(prob * 100);
        const bar = renderBar(pct, 20);
        const causeCol = cause.toUpperCase().padEnd(16, ' ');
        const isPrimary = cause === diag.rootCause ? ' <-- [PRIMARY HYPOTHESIS]' : '';
        console.log(`  ${causeCol} ${bar} ${pct}% (P=${prob.toFixed(3)})${isPrimary}`);
      }
      console.log(`----------------------------------------------------------------------`);
    }

    if (diag.explanation) {
      console.log(`  FORENSIC REASONING BRIEF:`);
      console.log(`  "${diag.explanation}"`);
      console.log(`----------------------------------------------------------------------`);
    }

    const action = diag.recommendedAction || 'investigate_logs';
    const mode = diag.approvalMode || 'MANUAL';

    console.log(`  RECOMMENDED ACTION : ${action.toUpperCase()}`);
    console.log(`  AUTOMATION POLICY  : [${mode}]`);
    console.log(`======================================================================\n`);
  } catch (err) {
    console.error(`\n[ERROR] Triage failed: ${err.message}. Ensure Python engine is running on :8000\n`);
  }
}
