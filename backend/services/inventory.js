import express from 'express';
import cors from 'cors';
import { serverMiddleware } from './otel.js';
import { registerAdminRoutes, faultDelay, shouldCrash } from './admin.js';
import { publishMetric } from './telemetry.js';

const app = express();
const PORT = process.env.PORT || 3003;

app.use(cors());
app.use(express.json());
registerAdminRoutes(app);
app.use(serverMiddleware('inventory-service'));

let stats = {
  requests: 0,
  errors: 0,
  latencies: []
};

app.get('/health', (req, res) => {
  res.json({ status: 'HEALTHY', service: 'inventory-service' });
});

app.get('/metrics', (req, res) => {
  const recentLatencies = stats.latencies.slice(-20);
  const avgLatency = recentLatencies.length > 0
    ? Math.round(recentLatencies.reduce((a, b) => a + b, 0) / recentLatencies.length)
    : 8;
  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  res.json({
    service: 'inventory-service',
    status: errRate > 0.1 ? 'DEGRADED' : 'HEALTHY',
    metrics: {
      latency_ms: avgLatency,
      error_rate: errRate,
      memory_mb: memUsage,
      request_rate: stats.requests
    }
  });
});

app.post('/inventory', async (req, res) => {
  const delay = faultDelay();
  if (delay > 0) { await new Promise((r) => setTimeout(r, delay)); }
  if (shouldCrash()) { process.exit(1); }
  const start = Date.now();
  stats.requests += 1;

  const duration = Date.now() - start;
  stats.latencies.push(duration);

  res.json({
    success: true,
    available: true,
    latencyMs: duration
  });
});

setInterval(async () => {
  const recent = stats.latencies.slice(-20);
  const avgLatency = recent.length > 0
    ? Math.round(recent.reduce((a, b) => a + b, 0) / recent.length)
    : 8;
  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  await publishMetric('inventory-service', {
    latency_ms: avgLatency,
    error_rate: errRate,
    memory_mb: memUsage,
    request_rate: stats.requests
  });

  stats.requests = 0;
  stats.errors = 0;
  stats.latencies = [];
}, 1000);

app.listen(PORT, () => {
  console.log(`Inventory Service listening on port ${PORT}`);
});
