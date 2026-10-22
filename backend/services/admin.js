/**
 * The sandbox admin endpoints.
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
 * Having the service exit and be restarted by the runtime keeps the
 * executor's privileges to an ordinary HTTP call. The action is still
 * bounded by the catalogue, still scoped by the policy engine, and still
 * recorded in the audit trail; the only thing that changed is *who* performs
 * the restart.
 *
 * These endpoints are only reachable from inside the compose network, and
 * they only ever cause the calling process to exit.
 */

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
    });
  });
}
