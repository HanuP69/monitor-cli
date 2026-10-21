import express from 'express';
import cors from 'cors';
import Redis from 'ioredis';
import { publishMetric } from './telemetry.js';

const app = express();
const PORT = process.env.PORT || 3002;
const redis = new Redis(process.env.REDIS_URI || 'redis://localhost:6379', {
  maxRetriesPerRequest: 1,
  retryStrategy: () => 1000
});

redis.on('error', () => {
  stats.errors += 1;
});

app.use(cors());
app.use(express.json());

let stats = {
  requests: 0,
  errors: 0,
  latencies: [],
  redisLatencies: []
};

app.get('/health', (req, res) => {
  res.json({ status: 'HEALTHY', service: 'payment-service' });
});

app.get('/metrics', (req, res) => {
  const recentLatencies = stats.latencies.slice(-20);
  const recentRedis = stats.redisLatencies.slice(-20);
  const avgLatency = recentLatencies.length > 0
    ? Math.round(recentLatencies.reduce((a, b) => a + b, 0) / recentLatencies.length)
    : 10;
  const avgRedis = recentRedis.length > 0
    ? Math.round(recentRedis.reduce((a, b) => a + b, 0) / recentRedis.length)
    : 2;
  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  res.json({
    service: 'payment-service',
    status: errRate > 0.1 ? 'DEGRADED' : 'HEALTHY',
    metrics: {
      latency_ms: avgLatency,
      redis_latency_ms: avgRedis,
      error_rate: errRate,
      memory_mb: memUsage,
      request_rate: stats.requests
    }
  });
});

app.post('/payments', async (req, res) => {
  const start = Date.now();
  stats.requests += 1;

  const redisStart = Date.now();
  let redisDuration = 0;
  const cacheKey = `payment_idempotency:${req.body.paymentId || Date.now()}`;
  try {
    await redis.set(cacheKey, 'PROCESSED', 'EX', 60);
    redisDuration = Date.now() - redisStart;
    stats.redisLatencies.push(redisDuration);
  } catch (err) {
    stats.errors += 1;
    redisDuration = Date.now() - redisStart;
    stats.redisLatencies.push(redisDuration);
    return res.status(503).json({ error: 'Payment processing failed: Redis unreachable', details: err.message });
  }

  const totalDuration = Date.now() - start;
  stats.latencies.push(totalDuration);

  res.json({
    success: true,
    paymentId: req.body.paymentId || 'pay_' + Date.now(),
    amount: req.body.amount || 100,
    status: 'SETTLED',
    latencyMs: totalDuration,
    redisLatencyMs: redisDuration
  });
});

setInterval(async () => {
  const recentLatencies = stats.latencies.slice(-20);
  const recentRedis = stats.redisLatencies.slice(-20);
  const avgLatency = recentLatencies.length > 0
    ? Math.round(recentLatencies.reduce((a, b) => a + b, 0) / recentLatencies.length)
    : 10;
  const redisLat = recentRedis.length > 0
    ? Math.round(recentRedis.reduce((a, b) => a + b, 0) / recentRedis.length)
    : 2;
  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  await publishMetric('payment-service', {
    latency_ms: avgLatency,
    redis_latency_ms: redisLat,
    error_rate: errRate,
    memory_mb: memUsage,
    request_rate: stats.requests
  });

  stats.requests = 0;
  stats.errors = 0;
  stats.latencies = [];
  stats.redisLatencies = [];
}, 1000);

app.listen(PORT, () => {
  console.log(`Payment Service listening on port ${PORT}`);
});
