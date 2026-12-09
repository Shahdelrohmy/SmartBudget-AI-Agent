import crypto from 'node:crypto';
import jwt from 'jsonwebtoken';
import { env } from '../../config/env.js';

const ISSUER = 'smartbudget-api';
const AUDIENCE = 'smartbudget-web';

/** Scope claim of the dedicated, least-privilege AI-agent token. */
export const AGENT_SCOPE = 'agent';

/**
 * Tokens without a `scope` claim are ordinary full-access user tokens
 * (every token issued before agent scopes existed). A token with a scope may
 * only do what src/lib/scopes.js allows.
 */
export function signAccessToken(userId, { scope, expiresIn } = {}) {
  return jwt.sign(scope ? { scope } : {}, env.JWT_SECRET, {
    subject: String(userId),
    expiresIn: expiresIn ?? env.ACCESS_TOKEN_TTL,
    issuer: ISSUER,
    audience: AUDIENCE,
    algorithm: 'HS256',
  });
}

/** Short-lived token for the AI agent: read + add-transaction only. */
export const signAgentToken = (userId) =>
  signAccessToken(userId, {
    scope: AGENT_SCOPE,
    expiresIn: env.AGENT_TOKEN_TTL,
  });

export function verifyAccessToken(token) {
  return jwt.verify(token, env.JWT_SECRET, {
    issuer: ISSUER,
    audience: AUDIENCE,
    algorithms: ['HS256'],
  });
}

/** Opaque, high-entropy refresh token (not a JWT: nothing to decode). */
export const generateRefreshToken = () =>
  crypto.randomBytes(32).toString('base64url');

export const hashToken = (token) =>
  crypto.createHash('sha256').update(token).digest('hex');
