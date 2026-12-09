import { verifyAccessToken } from '../modules/auth/tokens.js';
import { forbidden, unauthorized } from '../lib/errors.js';
import { isAllowedForScope } from '../lib/scopes.js';

/**
 * Verifies the short-lived access token. Stateless by design (no DB hit per
 * request); revocation is handled by the 15-minute TTL plus refresh-token
 * sessions, which are checked against the database.
 *
 * Tokens with a `scope` claim (the AI agent's) are additionally limited to
 * the allow-list in lib/scopes.js: everything else is 403, whatever the
 * agent (or whoever stole its token) asks for.
 */
export function requireAuth(req, _res, next) {
  const header = req.get('authorization') ?? '';
  const [scheme, token] = header.split(' ');
  if (scheme !== 'Bearer' || !token) return next(unauthorized());

  let claims;
  try {
    claims = verifyAccessToken(token);
  } catch {
    return next(unauthorized('Session expired. Please sign in again.'));
  }

  req.userId = claims.sub;
  req.tokenScope = claims.scope ?? 'full';
  if (req.tokenScope !== 'full' && !isAllowedForScope(req.tokenScope, req)) {
    return next(forbidden('This token is not allowed to do that.'));
  }
  next();
}
