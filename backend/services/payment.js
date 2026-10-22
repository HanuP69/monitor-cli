import express from 'express';
import cors from 'cors';
import Redis from 'ioredis';
import { serverMiddleware, withSpan } from './otel.js';
import { registerAdminRoutes, faultDelay, shouldCrash } from './admin.js';
import { publishMetric, publishError } from './telemetry.js';

const app = express();
const PORT = process.env.PORT || 3002;

const redis = new Redis(process.env.REDIS_URI || 'redis://localhost:6380', {
  maxRetriesPerRequest: 1,
  retryStrategy: () => 1000
});

app.use(cors());
app.use(express.json());
registerAdminRoutes(app);
app.use(serverMiddleware('payment-service'));

let stats = {
  requests: 0,
  errors: 0,
  latencies: [],
  redisLatencies: []
};

redis.on('error', (err) => {
  stats.errors += 1;
  publishError('REDIS_ERROR', `Redis client error: ${err.message}`);
});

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
  const delay = faultDelay();
  if (delay > 0) { await new Promise((r) => setTimeout(r, delay)); }
  if (shouldCrash()) { process.exit(1); }
  const start = Date.now();
  stats.requests += 1;

  const cacheKey = `payment_idempotency:${req.body.paymentId || Date.now()}`;

  try {
    // The Redis hop is instrumented too. Without this span the database
    // operation is invisible, and a request cannot be attributed to the
    // store it touched.
    const redisDuration = await withSpan(
      'SET payment_idempotency',
      { 'db.system': 'redis', 'db.operation': 'SET' },
      async (span) => {
        const redisStart = Date.now();
        await redis.set(cacheKey, 'PROCESSED', 'EX', 60);
        const duration = Date.now() - redisStart;
        span.setAttribute('db.duration_ms', duration);
        return duration;
      },
    );

    stats.redisLatencies.push(redisDuration);
  } catch (err) {
    stats.errors += 1;
    stats.redisLatencies.push(Date.now() - start);
    publishError('REDIS_UNREACHABLE', `Redis unreachable: ${err.message}`);
    return res.status(503).json({ error: 'Payment processing failed: Redis unreachable', details: err.message });
  }

  const totalDuration = Date.now() - start;
  stats.latencies.push(totalDuration);

  res.json({
    success: true,
    paymentId: req.body.paymentId || 'pay_' + Date.now(),
    amount: req.body.amount || 100,
    status: 'SETTLED',
    latencyMs: totalDuration
  });
});

setInterval(async () => {
  const recent = stats.latencies.slice(-20);
  const avgLatency = recent.length > 0
    ? Math.round(recent.reduce((a, b) => a + b, 0) / recent.length)
    : 10;
  const recentRedis = stats.redisLatencies.slice(-20);
  const avgRedis = recentRedis.length > 0
    ? Math.round(recentRedis.reduce((a, b) => a + b, 0) / recentRedis.length)
    : 2;
  const errRate = stats.requests > 0 ? Number((stats.errors / stats.requests).toFixed(3)) : 0;
  const memUsage = Math.round(process.memoryUsage().heapUsed / 1024 / 1024);

  await publishMetric('payment-service', {
    latency_ms: avgLatency,
    redis_latency_ms: avgRedis,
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
