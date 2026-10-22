/**
 * The sandbox admin endpoints, and the controlled fault interface.
 *
 * `POST /admin/restart` makes the service exit. The container's restart
 * policy (`restart: unless-stopped`) brings it back.
 *
 * **Why the service restarts itself rather than the executor calling
 * `docker restart`.** The executor needs the privilege to restart a
 * container, and the only way to give a process that privilege is the
 * Docker socket — which is effectively root on the host. Handing it to the
 * API would mean a compromise of the API is a compromise of the machine.
 *
 * `POST /admin/fault` puts the service into a controlled fault state. This
 * is how the fault catalogue injects *application-level* failures — a slow
 * dependency, a memory leak, a crash on demand — reproducibly, with a
 * documented revert.
 *
 * These endpoints are only reachable from inside the compose network, and
 * they only ever cause the calling process to slow down, grow, or exit.
 */

const faultState = {
  mode: 'normal',
  delayMs: 0,
  since: null,
};

/** The delay the current fault state imposes on a request. */
export function faultDelay() {
  if (faultState.mode === 'slow') {
    return faultState.delayMs;
  }
  return 0;
}

/** Should the process die because of the current fault state? */
export function shouldCrash() {
  return faultState.mode === 'crash';
}

/** Allocate memory on behalf of a simulated leak. */
export function simulateLeak(bytes) {
  const size = Number(bytes) || 8 * 1024 * 1024;
  // Deliberately retained: the point is to grow the heap.
  global.__nexusLeak = global.__nexusLeak || [];
  const block = Buffer.alloc(size);
  block.fill(0x61);
  global.__nexusLeak.push(block);
  return global.__nexusLeak.length;
}

export function registerAdminRoutes(app) {
  app.post('/admin/restart', (req, res) => {
    const reason = (req.body && req.body.reason) || 'requested by the remediation executor';

    // Answer first, then exit. The response has to reach the caller before
    // the process goes away.
    res.status(202).json({
      status: 'RESTARTING',
      service: process.env.SERVICE_NAME || 'unknown',
      reason,
    });

    // Give the response a moment to leave the socket.
    setTimeout(() => {
      console.log(JSON.stringify({
        ts: new Date().toISOString(),
        level: 'WARN',
        service: process.env.SERVICE_NAME || 'unknown',
        event_code: 'SELF_RESTART',
        message: reason,
        fields: {},
      }));
      process.exit(0);
    }, 150);
  });

  app.get('/admin/health', (req, res) => {
    res.json({
      status: 'UP',
      service: process.env.SERVICE_NAME || 'unknown',
      pid: process.pid,
      uptimeSeconds: Math.round(process.uptime()),
      fault: { ...faultState },
    });
  });

  app.post('/admin/fault', (req, res) => {
    const body = req.body || {};
    const mode = String(body.mode || 'normal').toLowerCase();

    if (!['normal', 'slow', 'crash', 'leak'].includes(mode)) {
      res.status(400).json({
        error: "mode must be one of 'normal', 'slow', 'crash', 'leak'",
      });
      return;
    }

    faultState.mode = mode;
    faultState.delayMs = Number(body.delay_ms || 0);
    faultState.since = mode === 'normal' ? null : new Date().toISOString();

    if (mode === 'crash') {
      res.status(202).json({
        status: 'CRASHING',
        service: process.env.SERVICE_NAME || 'unknown',
        mode,
      });
      setTimeout(() => {
        console.log(JSON.stringify({
          ts: new Date().toISOString(),
          level: 'ERROR',
          service: process.env.SERVICE_NAME || 'unknown',
          event_code: 'FAULT_CRASH',
          message: 'the service was told to crash',
          fields: {},
        }));
        process.exit(1);
      }, 100);
      return;
    }

    if (mode === 'leak') {
      const blocks = simulateLeak(body.bytes);
      res.json({
        status: 'LEAKING',
        service: process.env.SERVICE_NAME || 'unknown',
        mode,
        blocks,
        heapMb: Math.round(process.memoryUsage().heapUsed / 1024 / 1024),
      });
      return;
    }

    res.json({
      status: mode === 'normal' ? 'CLEARED' : 'FAULTING',
      service: process.env.SERVICE_NAME || 'unknown',
      mode,
      delayMs: faultState.delayMs,
    });
  });

  app.get('/admin/fault', (req, res) => {
    res.json({ service: process.env.SERVICE_NAME || 'unknown', ...faultState });
  });
}
