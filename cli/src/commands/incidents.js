import { getIncidents, getIncident } from '../api.js';

function renderBar(pct, width = 24) {
  const filled = Math.round((pct / 100) * width);
  const empty = width - filled;
  return `[${'#'.repeat(filled)}${'.'.repeat(empty)}]`;
}

export async function handleListIncidents() {
  try {
    const res = await getIncidents();
    const list = res.data || [];

    console.log(`\n======================================================================`);
    console.log(`  NEXUS // INCIDENT DOSSIER LEDGER (${list.length} RECORDS)`);
    console.log(`======================================================================`);
    console.log(`  ID         SEVERITY   STATUS        SERVICE            DETECTED`);
    console.log(`----------------------------------------------------------------------`);

    if (list.length === 0) {
      console.log(`  [NO INCIDENTS RECORDED IN ROLLING WINDOW]`);
    } else {
      for (const inc of list) {
        const idCol = (inc._id || '').padEnd(10, ' ');
        const sevCol = `[${inc.severity}]`.padEnd(10, ' ');
        const statCol = (inc.status || '').padEnd(13, ' ');
        const svcCol = (inc.service || '').padEnd(18, ' ');
        const timeCol = inc.detectedAt ? new Date(inc.detectedAt).toLocaleTimeString() : 'N/A';
        console.log(`  ${idCol} ${sevCol} ${statCol} ${svcCol} ${timeCol}`);
      }
    }

    console.log(`======================================================================\n`);
  } catch (err) {
    console.error(`\n[ERROR] Failed to retrieve incidents: ${err.message}\n`);
    process.exit(1);
  }
}

export async function handleTriageIncident(id) {
  try {
    const res = await getIncident(id);
    const inc = res.data;

    console.log(`\n======================================================================`);
    console.log(`  NEXUS // INCIDENT TRIAGE & FORENSIC DOSSIER: ${inc._id}`);
    console.log(`======================================================================`);
    console.log(`  SERVICE:   ${inc.service.toUpperCase()}`);
    console.log(`  SEVERITY:  [${inc.severity}]`);
    console.log(`  STATUS:    [${inc.status}]`);
    console.log(`  DETECTED:  ${inc.detectedAt ? new Date(inc.detectedAt).toUTCString() : 'N/A'}`);
    if (inc.resolvedAt) {
      console.log(`  RESOLVED:  ${new Date(inc.resolvedAt).toUTCString()}`);
    }

    const symptoms = inc.symptoms || [];
    if (symptoms.length > 0) {
      console.log(`----------------------------------------------------------------------`);
      console.log(`  RECORDED SYMPTOMATIC BREACHES (${symptoms.length})`);
      console.log(`----------------------------------------------------------------------`);
      for (const s of symptoms) {
        const z = s.zScore ? `(Z=${s.zScore.toFixed(1)})` : '';
        console.log(`  * ${s.metric.padEnd(20, ' ')} : ${s.value}ms [BASELINE: ${s.baseline}ms] ${z}`);
      }
    }

    const ev = inc.evidence || {};
    const metricCount = (ev.metric || []).length;
    const logCount = (ev.log || []).length;
    const depCount = (ev.dependency || []).length;
    const histCount = (ev.historical || []).length;

    console.log(`----------------------------------------------------------------------`);
    console.log(`  MULTI-AGENT EVIDENCE MATRIX (${metricCount + logCount + depCount + histCount} SIGNALS)`);
    console.log(`----------------------------------------------------------------------`);
    console.log(`  [01 Metric Group]     : ${metricCount} anomaly signals captured`);
    for (const m of ev.metric || []) {
      console.log(`    - ${m.metric} (z=${m.zScore || 'N/A'}, breach=${m.anomaly})`);
    }
    console.log(`  [02 Log Pattern Group]: ${logCount} log signatures extracted`);
    for (const l of ev.log || []) {
      console.log(`    - "${l.pattern}" (count=${l.count || 1})`);
    }
    console.log(`  [03 Topology Group]   : ${depCount} dependency cascade paths`);
    for (const d of ev.dependency || []) {
      console.log(`    - ${d.path} (impact=${d.impactScore || 'N/A'})`);
    }
    console.log(`  [04 Historical RAG]   : ${histCount} analog vectors retrieved`);
    for (const h of ev.historical || []) {
      console.log(`    - ${h.incident || 'HIST'} (sim=${Math.round((h.similarity || 0) * 100)}%, cause=${h.rootCause})`);
    }

    const diag = inc.diagnosis || {};
    const candidates = diag.candidates || {};
    const entries = Object.entries(candidates).sort((a, b) => b[1] - a[1]);

    if (entries.length > 0) {
      console.log(`----------------------------------------------------------------------`);
      console.log(`  BAYESIAN ROOT-CAUSE SPECTRUM [EVIDENCE-GROUPED POSTERIORS]`);
      console.log(`----------------------------------------------------------------------`);
      for (const [cause, prob] of entries) {
        const pct = Math.round(prob * 100);
        const bar = renderBar(pct, 20);
        const causeCol = cause.toUpperCase().padEnd(16, ' ');
        const isPrimary = cause === diag.rootCause ? ' <-- [PRIMARY HYPOTHESIS]' : '';
        console.log(`  ${causeCol} ${bar} ${pct}% (P=${prob.toFixed(3)})${isPrimary}`);
      }
    }

    if (diag.explanation) {
      console.log(`----------------------------------------------------------------------`);
      console.log(`  SYNTHESIS BRIEF:`);
      console.log(`  "${diag.explanation}"`);
    }

    const rec = inc.recovery || {};
    const action = rec.action || diag.recommendedAction || 'increase_connection_pool';
    const mode = rec.approvalMode || ((diag.confidence || 0) > 0.8 ? 'AUTOMATIC' : 'MANUAL APPROVAL REQUIRED');

    console.log(`----------------------------------------------------------------------`);
    console.log(`  MITIGATION VECTOR : ${action.toUpperCase()}`);
    console.log(`  POLICY DISPATCH   : [${mode}]`);
    console.log(`======================================================================\n`);
  } catch (err) {
    console.error(`\n[ERROR] Triage failed: ${err.message}\n`);
    process.exit(1);
  }
}
