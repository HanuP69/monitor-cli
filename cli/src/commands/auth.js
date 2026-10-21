import { register, login, logout, whoami } from '../api.js';
import { saveSession, clearSession, loadSession } from '../config.js';

export async function handleRegister(email, password, name, options) {
  try {
    const res = await register(email, password, name, options.role);
    saveSession(res.sessionId, res.user);
    console.log(`\n[NEXUS // AUTH] Operator registered successfully.`);
    console.log(`  User ID:   ${res.user.id}`);
    console.log(`  Email:     ${res.user.email}`);
    console.log(`  Role:      ${res.user.role}`);
    console.log(`  Session:   ${res.sessionId.substring(0, 16)}... (persisted in ~/.nexus/session.json)\n`);
  } catch (err) {
    console.error(`\n[ERROR] Registration failed: ${err.message}\n`);
    process.exit(1);
  }
}

export async function handleLogin(email, password) {
  try {
    const res = await login(email, password);
    saveSession(res.sessionId, res.user);
    console.log(`\n[NEXUS // AUTH] Login verified. Session created.`);
    console.log(`  Operator:  ${res.user.name} <${res.user.email}>`);
    console.log(`  Role:      ${res.user.role}`);
    console.log(`  Session:   ${res.sessionId.substring(0, 16)}... [TTL: 24h]\n`);
  } catch (err) {
    console.error(`\n[ERROR] Authentication failed: ${err.message}\n`);
    process.exit(1);
  }
}

export async function handleLogout() {
  try {
    await logout();
  } catch {
  } finally {
    clearSession();
    console.log(`\n[NEXUS // AUTH] Active session destroyed and local token purged.\n`);
  }
}

export async function handleWhoami() {
  const local = loadSession();
  if (!local) {
    console.log(`\n[NEXUS // AUTH] No active local session. Run 'nexus auth login'.\n`);
    return;
  }

  try {
    const res = await whoami();
    console.log(`\n[NEXUS // ACTIVE SESSION]`);
    console.log(`  User ID:   ${res.user.userId}`);
    console.log(`  Email:     ${res.user.email}`);
    console.log(`  Name:      ${res.user.name}`);
    console.log(`  Role:      ${res.user.role}`);
    console.log(`  Gateway:   ${local.gateway}`);
    console.log(`  SessionId: ${local.sessionId.substring(0, 16)}...\n`);
  } catch (err) {
    console.error(`\n[ERROR] Session verification failed: ${err.message}\n`);
  }
}
