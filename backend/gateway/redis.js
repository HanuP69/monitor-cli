import Redis from 'ioredis';
import crypto from 'crypto';

const REDIS_URI = process.env.REDIS_URI || 'redis://localhost:6379';
export const redis = new Redis(REDIS_URI);

const SESSION_TTL = 86400;

export async function createSession(userData) {
  const sessionId = crypto.randomBytes(32).toString('hex');
  const sessionPayload = {
    userId: userData._id.toString(),
    email: userData.email,
    name: userData.name,
    role: userData.role,
    createdAt: new Date().toISOString()
  };

  await redis.setex(`session:${sessionId}`, SESSION_TTL, JSON.stringify(sessionPayload));
  return sessionId;
}

export async function getSession(sessionId) {
  if (!sessionId) return null;
  const raw = await redis.get(`session:${sessionId}`);
  if (!raw) return null;

  await redis.expire(`session:${sessionId}`, SESSION_TTL);
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export async function destroySession(sessionId) {
  if (!sessionId) return 0;
  return await redis.del(`session:${sessionId}`);
}
