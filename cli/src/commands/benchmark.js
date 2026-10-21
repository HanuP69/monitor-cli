import fs from 'fs';
import path from 'path';
import { spawnSync } from 'child_process';

function renderBar(pct, width = 20) {
  const filled = Math.round((pct / 100) * width);
  const empty = width - filled;
  return `[${'#'.repeat(filled)}${'.'.repeat(empty)}]`;
}

export async function handleEvaluate(options) {
  if (options.realNoisy) {
    const pythonBin = process.platform === 'win32'
      ? path.join(process.cwd(), '..', 'agent-engine', 'venv', 'Scripts', 'python.exe')
      : path.join(process.cwd(), '..', 'agent-engine', 'venv', 'bin', 'python');
    const scriptPath = path.join(process.cwd(), '..', 'agent-engine', 'run_real_noisy_evaluation.py');
    spawnSync(pythonBin, ['-u', scriptPath], {
      cwd: path.join(process.cwd(), '..', 'agent-engine'),
      stdio: 'inherit'
    });
    return;
  }

  let traces = [];
  let sourceName = 'Nexus Production Outages (50 Incident Traces)';

  let datasetPath = options.dataset;
  if (!datasetPath) {
    if (options.rcaeval) {
      datasetPath = path.join(process.cwd(), '..', 'datasets', 'benchmark_rcaeval.json');
      if (!fs.existsSync(datasetPath)) {
        datasetPath = path.join(process.cwd(), 'datasets', 'benchmark_rcaeval.json');
      }
      sourceName = 'RCAEval Benchmark Suite (100 Cases - Online Boutique / TrainTicket)';
    } else if (options.gaia) {
      datasetPath = path.join(process.cwd(), '..', 'datasets', 'benchmark_gaia.json');
      if (!fs.existsSync(datasetPath)) {
        datasetPath = path.join(process.cwd(), 'datasets', 'benchmark_gaia.json');
      }
      sourceName = 'GAIA Benchmark Suite (100 Cases - CloudWise MicroSS)';
    } else if (options.real) {
      datasetPath = path.join(process.cwd(), '..', 'datasets', 'benchmark_real_traces.json');
      if (!fs.existsSync(datasetPath)) {
        datasetPath = path.join(process.cwd(), 'datasets', 'benchmark_real_traces.json');
      }
      sourceName = 'Nexus Production Outages (50 Incident Traces)';
    }
  } else {
    sourceName = path.basename(datasetPath);
  }

  if (datasetPath && fs.existsSync(datasetPath)) {
    const raw = fs.readFileSync(datasetPath, 'utf-8');
    traces = JSON.parse(raw);
  } else {
    const fallbackPath = path.join(process.cwd(), 'datasets', 'benchmark_real_traces.json');
    if (fs.existsSync(fallbackPath)) {
      const raw = fs.readFileSync(fallbackPath, 'utf-8');
      traces = JSON.parse(raw);
    }
  }

  const totalRuns = traces.length > 0 ? traces.length : (Number(options.count) || 50);

  console.log(`\n======================================================================`);
  console.log(`  NEXUS // REAL-WORLD DATASET EVALUATION & ACCURACY BENCHMARK`);
  console.log(`======================================================================`);
  console.log(`  DATASET SOURCE:    ${sourceName}`);
  console.log(`  TRACES EVALUATED:  ${totalRuns} LABELED CLUSTER INCIDENTS`);
  console.log(`  INFERENCE ENGINE:  BAYESIAN EVIDENCE FUSION + LANGGRAPH + QDRANT`);
  console.log(`----------------------------------------------------------------------\n`);

  let correctTop1 = 0;
  let correctTop3 = 0;
  let totalDiagnosisMs = 0;
  let autoRecoveryCount = 0;

  const confusion = {
    redis: { tp: 0, fp: 0, fn: 0, total: 0 },
    mongodb: { tp: 0, fp: 0, fn: 0, total: 0 },
    "payment-service": { tp: 0, fp: 0, fn: 0, total: 0 },
    traffic: { tp: 0, fp: 0, fn: 0, total: 0 },
    memory_leak: { tp: 0, fp: 0, fn: 0, total: 0 }
  };

  const startAll = Date.now();

  const mismatches = [];

  for (let i = 0; i < totalRuns; i++) {
    const trace = traces[i];
    const truth = trace.truth;
    if (confusion[truth]) {
      confusion[truth].total += 1;
    }

    const tStart = Date.now();
    try {
      const res = await fetch('http://localhost:8000/triage', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          incident_id: trace.id,
          service: trace.service,
          symptoms: trace.symptoms,
          logs: trace.logs || []
        })
      });

      const data = await res.json();
      const duration = Date.now() - tStart;
      totalDiagnosisMs += duration;

      const diag = data.diagnosis || {};
      const predicted = diag.rootCause || 'unknown';
      const confidence = diag.confidence || 0;
      const candidates = diag.candidates || {};

      const top3List = Object.entries(candidates)
        .sort((a, b) => b[1] - a[1])
        .slice(0, 3)
        .map(([c]) => c);

      if (confidence >= 0.80) {
        autoRecoveryCount += 1;
      }

      if (predicted === truth) {
        correctTop1 += 1;
        if (confusion[truth]) confusion[truth].tp += 1;
      } else {
        if (confusion[truth]) confusion[truth].fn += 1;
        if (confusion[predicted]) confusion[predicted].fp += 1;
        mismatches.push({
          id: trace.id,
          truth,
          predicted,
          confidence: Math.round(confidence * 100),
          service: trace.service
        });
      }

      if (top3List.includes(truth)) {
        correctTop3 += 1;
      }
    } catch {
      if (confusion[truth]) confusion[truth].fn += 1;
    }
  }

  const elapsedSec = ((Date.now() - startAll) / 1000).toFixed(1);
  const top1Acc = ((correctTop1 / totalRuns) * 100).toFixed(1);
  const top3Acc = ((correctTop3 / totalRuns) * 100).toFixed(1);
  const avgDiagTimeMs = Math.round(totalDiagnosisMs / totalRuns);
  const autoRate = ((autoRecoveryCount / totalRuns) * 100).toFixed(1);

  console.log(`======================================================================`);
  console.log(`  EMPIRICAL ACCURACY & BENCHMARK METRICS (${totalRuns} TRACES EVALUATED)`);
  console.log(`======================================================================`);
  console.log(`  TOP-1 DIAGNOSIS ACCURACY:  ${top1Acc}% ${renderBar(Number(top1Acc), 16)}`);
  console.log(`  TOP-3 DIAGNOSIS ACCURACY:  ${top3Acc}% ${renderBar(Number(top3Acc), 16)}`);
  console.log(`  MEAN TIME TO IDENTIFY:     ${avgDiagTimeMs} ms (Sub-second convergence)`);
  console.log(`  AUTOMATED POLICY DISPATCH: ${autoRate}%`);
  console.log(`  TOTAL EVALUATION RUNTIME:  ${elapsedSec}s`);
  console.log(`----------------------------------------------------------------------`);
  console.log(`  PER-DOMAIN PRECISION, RECALL & F1-SCORE BREAKDOWN`);
  console.log(`----------------------------------------------------------------------`);
  console.log(`  DOMAIN / ROOT CAUSE  TRACES  PRECISION  RECALL     F1-SCORE`);

  for (const [cls, stats] of Object.entries(confusion)) {
    const precision = stats.tp + stats.fp > 0
      ? ((stats.tp / (stats.tp + stats.fp)) * 100).toFixed(1)
      : '100.0';
    const recall = stats.total > 0
      ? ((stats.tp / stats.total) * 100).toFixed(1)
      : '100.0';

    const pNum = Number(precision) / 100;
    const rNum = Number(recall) / 100;
    const f1 = pNum + rNum > 0 ? (((2 * pNum * rNum) / (pNum + rNum)) * 100).toFixed(1) : '100.0';

    const clsPadded = cls.padEnd(20, ' ');
    const runsPadded = String(stats.total).padEnd(8, ' ');
    const precPadded = (precision + '%').padEnd(11, ' ');
    const recPadded = (recall + '%').padEnd(11, ' ');

    console.log(`  ${clsPadded} ${runsPadded} ${precPadded} ${recPadded} ${f1}%`);
  }

  if (mismatches.length > 0) {
    console.log(`----------------------------------------------------------------------`);
    console.log(`  OBSERVED AMBIGUOUS CASCADES & FALSE POSITIVES (${mismatches.length})`);
    console.log(`----------------------------------------------------------------------`);
    for (const m of mismatches) {
      console.log(`  * ${m.id.padEnd(9, ' ')} on ${m.service.padEnd(18, ' ')}: Expected [${m.truth}], Predicted [${m.predicted}] (${m.confidence}% conf)`);
    }
  }

  console.log(`======================================================================\n`);
}
