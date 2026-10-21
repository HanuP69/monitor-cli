import { getSession } from '../redis.js';
import { extractSessionId } from '../routes/auth.js';

export async function requireAuth(req, res, next) {
  const sessionId = extractSessionId(req);
  if (!sessionId) {
    return res.status(401).json({ success: false, error: 'Unauthorized: Authentication session required' });
  }

  const session = await getSession(sessionId);
  if (!session) {
    return res.status(401).json({ success: false, error: 'Unauthorized: Session expired or invalid' });
  }

  req.user = session;
  next();
}
