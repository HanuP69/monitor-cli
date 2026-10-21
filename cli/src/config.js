import fs from 'fs';
import path from 'path';
import os from 'os';

const CONFIG_DIR = path.join(os.homedir(), '.nexus');
const SESSION_FILE = path.join(CONFIG_DIR, 'session.json');

export function getGatewayUrl() {
  return process.env.NEXUS_GATEWAY_URL || 'http://localhost:3000';
}

export function saveSession(sessionId, user) {
  if (!fs.existsSync(CONFIG_DIR)) {
    fs.mkdirSync(CONFIG_DIR, { recursive: true });
  }
  const payload = {
    sessionId,
    user,
    gateway: getGatewayUrl(),
    savedAt: new Date().toISOString()
  };
  fs.writeFileSync(SESSION_FILE, JSON.stringify(payload, null, 2), 'utf-8');
}

export function loadSession() {
  if (!fs.existsSync(SESSION_FILE)) {
    return null;
  }
  try {
    const raw = fs.readFileSync(SESSION_FILE, 'utf-8');
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function clearSession() {
  if (fs.existsSync(SESSION_FILE)) {
    fs.unlinkSync(SESSION_FILE);
  }
}
