import { getHealth, getServices } from '../api.js';

export async function handleStatus() {
  try {
    const [health, servicesRes] = await Promise.all([
      getHealth(),
      getServices()
    ]);

    const services = servicesRes.data || [];

    console.log(`\n======================================================================`);
    console.log(`  NEXUS // CLUSTER HEALTH & TOPOLOGICAL SERVICE MESH`);
    console.log(`======================================================================`);
    console.log(`  GATEWAY STATUS:  ${health.status === 'UP' ? '[ONLINE]' : '[DEGRADED]'}`);
    console.log(`  DATABASE ENGINE: MONGO:7 (STATE: ${health.database.state})`);
    console.log(`  COORDINATION:    REDIS:7 (SESSION STORE & LOCKS ACTIVE)`);
    console.log(`  UPTIME:          ${Math.floor(health.uptime)}s`);
    console.log(`----------------------------------------------------------------------`);
    console.log(`  REGISTERED SERVICE NODES (${services.length})`);
    console.log(`----------------------------------------------------------------------`);

    for (const svc of services) {
      const statusBadge = svc.status === 'HEALTHY'
        ? '[OK]    '
        : svc.status === 'DEGRADED'
        ? '[WARN]  '
        : '[CRIT]  ';

      const deps = svc.dependencies && svc.dependencies.length > 0
        ? `-> [${svc.dependencies.join(', ')}]`
        : '-> [LEAF NODE]';

      const namePadded = svc._id.padEnd(20, ' ');
      console.log(`  ${statusBadge} ${namePadded} ${deps}`);
    }

    console.log(`======================================================================\n`);
  } catch (err) {
    console.error(`\n[ERROR] Status probe failed: ${err.message}\n`);
    process.exit(1);
  }
}
