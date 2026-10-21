import { getGatewayUrl, loadSession } from './config.js';

export async function request(endpoint, options = {}) {
  const gateway = getGatewayUrl();
  const session = loadSession();

  const headers = {
    'Content-Type': 'application/json',
    ...(options.headers || {})
  };

  if (session && session.sessionId) {
    headers['X-Session-Id'] = session.sessionId;
    headers['Authorization'] = `Bearer ${session.sessionId}`;
  }

  const response = await fetch(`${gateway}${endpoint}`, {
    ...options,
    headers
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.error || `HTTP ${response.status}: ${response.statusText}`);
  }
  return data;
}

export async function register(email, password, name, role) {
  return await request('/api/auth/register', {
    method: 'POST',
    body: JSON.stringify({ email, password, name, role })
  });
}

export async function login(email, password) {
  return await request('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password })
  });
}

export async function logout() {
  return await request('/api/auth/logout', {
    method: 'POST'
  });
}

export async function whoami() {
  return await request('/api/auth/me');
}

export async function getHealth() {
  return await request('/api/health');
}

export async function getServices() {
  return await request('/api/services');
}

export async function getIncidents() {
  return await request('/api/incidents');
}

export async function getIncident(id) {
  return await request(`/api/incidents/${id}`);
}
