import http from 'http';
import https from 'https';

export async function handleStress(options) {
  const targetUrl = options.url || 'http://localhost:3001/orders';
  const totalRequests = Number(options.requests) || 300;
  const concurrency = Number(options.concurrency) || 50;
  const method = (options.method || 'POST').toUpperCase();
  const bodyData = options.data || JSON.stringify({ amount: 120, items: ['sku_load_1', 'sku_load_2'] });

  console.log('\n======================================================================');
  console.log('  NEXUS // REAL PHYSICAL CONCURRENT LOAD GENERATOR');
  console.log('======================================================================');
  console.log(`  TARGET ENDPOINT:    ${targetUrl}`);
  console.log(`  HTTP METHOD:        ${method}`);
  console.log(`  TOTAL REQUESTS:     ${totalRequests}`);
  console.log(`  CONCURRENCY WORKERS:${concurrency}`);
  console.log('----------------------------------------------------------------------\n');

  const parsed = new URL(targetUrl);
  const isHttps = parsed.protocol === 'https:';
  const transport = isHttps ? https : http;
  const agent = new transport.Agent({ keepAlive: true, maxSockets: concurrency });

  let completed = 0;
  let successCount = 0;
  let failureCount = 0;
  const latencies = [];
  const errorMap = {};

  const startTime = Date.now();
  let dispatched = 0;

  function runWorker() {
    return new Promise((resolve) => {
      function sendNext() {
        if (dispatched >= totalRequests) {
          resolve();
          return;
        }

        dispatched += 1;
        const reqStart = Date.now();

        const req = transport.request(targetUrl, {
          method,
          agent,
          headers: {
            'Content-Type': 'application/json',
            'Content-Length': Buffer.byteLength(bodyData)
          },
          timeout: 4000
        }, (res) => {
          res.resume();
          res.on('end', () => {
            const duration = Date.now() - reqStart;
            latencies.push(duration);
            completed += 1;

            if (res.statusCode >= 200 && res.statusCode < 400) {
              successCount += 1;
            } else {
              failureCount += 1;
              const key = `HTTP ${res.statusCode}`;
              errorMap[key] = (errorMap[key] || 0) + 1;
            }

            if (completed % 50 === 0 || completed === totalRequests) {
              process.stdout.write(`\r  PROGRESS: [${completed}/${totalRequests}] completed (${failureCount} errors, in-flight: ${dispatched - completed})`);
            }
            sendNext();
          });
        });

        req.on('error', (err) => {
          const duration = Date.now() - reqStart;
          latencies.push(duration);
          completed += 1;
          failureCount += 1;
          const key = err.code || err.message;
          errorMap[key] = (errorMap[key] || 0) + 1;

          if (completed % 50 === 0 || completed === totalRequests) {
            process.stdout.write(`\r  PROGRESS: [${completed}/${totalRequests}] completed (${failureCount} errors, in-flight: ${dispatched - completed})`);
          }
          sendNext();
        });

        req.on('timeout', () => {
          req.destroy(new Error('TIMEOUT'));
        });

        if (method === 'POST' || method === 'PUT') {
          req.write(bodyData);
        }
        req.end();
      }

      sendNext();
    });
  }

  const workers = [];
  for (let i = 0; i < concurrency; i++) {
    workers.push(runWorker());
  }

  await Promise.all(workers);
  const totalElapsed = (Date.now() - startTime) / 1000;

  latencies.sort((a, b) => a - b);
  const p50 = latencies[Math.floor(latencies.length * 0.5)] || 0;
  const p90 = latencies[Math.floor(latencies.length * 0.9)] || 0;
  const p99 = latencies[Math.floor(latencies.length * 0.99)] || 0;
  const rps = (totalRequests / Math.max(totalElapsed, 0.001)).toFixed(1);

  console.log('\n\n======================================================================');
  console.log('  LOAD TEST RESULTS');
  console.log('======================================================================');
  console.log(`  DURATION:           ${totalElapsed.toFixed(2)} seconds`);
  console.log(`  THROUGHPUT:         ${rps} req/sec`);
  console.log(`  SUCCESSFUL (2xx):   ${successCount} (${((successCount / totalRequests) * 100).toFixed(1)}%)`);
  console.log(`  FAILED (5xx/ERR):   ${failureCount} (${((failureCount / totalRequests) * 100).toFixed(1)}%)`);
  console.log(`  LATENCY P50:        ${p50} ms`);
  console.log(`  LATENCY P90:        ${p90} ms`);
  console.log(`  LATENCY P99:        ${p99} ms`);
  if (Object.keys(errorMap).length > 0) {
    console.log('  ERROR BREAKDOWN:');
    for (const [err, count] of Object.entries(errorMap)) {
      console.log(`  * ${err}: ${count}`);
    }
  }
  console.log('======================================================================\n');
}
