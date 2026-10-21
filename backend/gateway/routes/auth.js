import express from 'express';
import { User } from '../models.js';
import { createSession, getSession, destroySession } from '../redis.js';

const router = express.Router();

function extractSessionId(req) {
  if (req.cookies && req.cookies.nexus_session) {
    return req.cookies.nexus_session;
  }
  const authHeader = req.headers['authorization'];
  if (authHeader && authHeader.startsWith('Bearer ')) {
    return authHeader.substring(7);
  }
  if (req.headers['x-session-id']) {
    return req.headers['x-session-id'];
  }
  return null;
}

router.post('/register', async (req, res) => {
  const { email, password, name, role } = req.body;
  if (!email || !password || !name) {
    return res.status(400).json({ success: false, error: 'email, password, and name are required' });
  }

  const existing = await User.findOne({ email });
  if (existing) {
    return res.status(409).json({ success: false, error: 'User already exists' });
  }

  const { salt, hash } = User.hashPassword(password);
  const user = await User.create({
    email,
    name,
    passwordHash: hash,
    salt,
    role: role || 'OPERATOR'
  });

  const sessionId = await createSession(user);
  res.cookie('nexus_session', sessionId, { httpOnly: true, maxAge: 86400000 });

  res.status(201).json({
    success: true,
    sessionId,
    user: {
      id: user._id,
      email: user.email,
      name: user.name,
      role: user.role
    }
  });
});

router.post('/login', async (req, res) => {
  const { email, password } = req.body;
  if (!email || !password) {
    return res.status(400).json({ success: false, error: 'email and password are required' });
  }

  const user = await User.findOne({ email });
  if (!user || !user.verifyPassword(password)) {
    return res.status(401).json({ success: false, error: 'Invalid credentials' });
  }

  const sessionId = await createSession(user);
  res.cookie('nexus_session', sessionId, { httpOnly: true, maxAge: 86400000 });

  res.json({
    success: true,
    sessionId,
    user: {
      id: user._id,
      email: user.email,
      name: user.name,
      role: user.role
    }
  });
});

router.post('/logout', async (req, res) => {
  const sessionId = extractSessionId(req);
  if (sessionId) {
    await destroySession(sessionId);
  }
  res.clearCookie('nexus_session');
  res.json({ success: true, message: 'Logged out successfully' });
});

router.get('/me', async (req, res) => {
  const sessionId = extractSessionId(req);
  if (!sessionId) {
    return res.status(401).json({ success: false, error: 'No active session' });
  }

  const session = await getSession(sessionId);
  if (!session) {
    return res.status(401).json({ success: false, error: 'Session expired or invalid' });
  }

  res.json({ success: true, user: session });
});

export default router;
export { extractSessionId };
