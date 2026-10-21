import express from 'express';
import cors from 'cors';
import { publishMetric, publishSystemEvent } from './telemetry.js';

const app = express();
const PORT = process.env.PORT || 3001;

app.use(cors());
app.use(express.json());

let stats = {
  requests: 0,
  errors: 0,
  latencies: []
};

app.get('/health', (req, res) => {
  res.json({ status: 'HEALTHY', service: 'order-service' });
});

app.get('/metrics', (req, res) => {
  const recentLatencies = stats.latencies.slice(-20);
  const avgLatency = recentLatencies.length > 0
    ? Math.round(recentLatencies.reduce((a, b) => a + b, 0) / recentLatencies.length)
    : 15;
  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  res.json({
    service: 'order-service',
    status: errRate > 0.1 ? 'DEGRADED' : 'HEALTHY',
    metrics: {
      latency_ms: avgLatency,
      error_rate: errRate,
      memory_mb: memUsage,
      request_rate: stats.requests
    }
  });
});

app.post('/orders', async (req, res) => {
  const start = Date.now();
  stats.requests += 1;

  const orderId = 'ord_' + Date.now();
  const { amount = 150, items = ['sku_a', 'sku_b'] } = req.body;

  try {
    const invRes = await fetch('http://localhost:3003/inventory', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items })
    });

    if (!invRes.ok) {
      stats.errors += 1;
      return res.status(502).json({ error: 'Inventory reservation failed' });
    }

    const payRes = await fetch('http://localhost:3002/payments', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ orderId, amount })
    });

    if (!payRes.ok) {
      stats.errors += 1;
      publishSystemEvent('order-service', 'DOWNSTREAM_PAYMENT_FAILED', `Payment call failed with HTTP ${payRes.status}`);
      return res.status(502).json({ error: 'Payment processing failed' });
    }

    const duration = Date.now() - start;
    stats.latencies.push(duration);

    res.status(201).json({
      success: true,
      orderId,
      status: 'CONFIRMED',
      latencyMs: duration
    });
  } catch (err) {
    stats.errors += 1;
    const duration = Date.now() - start;
    stats.latencies.push(duration);
    publishSystemEvent('order-service', 'CASCADING_TIMEOUT', `Call failed: ${err.message}`);
    res.status(504).json({ error: 'Gateway Timeout on downstream call' });
  }
});

setInterval(async () => {
  const recent = stats.latencies.slice(-20);
  const avgLatency = recent.length > 0
    ? Math.round(recent.reduce((a, b) => a + b, 0) / recent.length)
    : 15;

  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  await publishMetric('order-service', {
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
  console.log(`Order Service listening on port ${PORT}`);
});
