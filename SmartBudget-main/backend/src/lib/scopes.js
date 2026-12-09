/**
 * Least-privilege allow-list for scoped tokens. Deny by default: an unknown
 * scope, method or path is refused.
 *
 * "agent" = what the AI agent needs and nothing else: read the data its tools
 * summarise, and add a transaction. No update, no delete, no account or
 * profile access, no AI/quota endpoints.
 */
const ALLOWED = {
  agent: [
    ['GET', /^\/agent\/me$/],
    ['GET', /^\/expenses$/],
    ['GET', /^\/incomes$/],
    ['GET', /^\/budget$/],
    ['GET', /^\/analytics\/summary$/],
    ['POST', /^\/expenses$/],
    ['POST', /^\/incomes$/],
  ],
};

/** What the scope may do, in plain words (returned by GET /agent/me). */
export const SCOPE_CAPABILITIES = {
  agent: ['read', 'add_transaction'],
  full: ['full'],
};

export function isAllowedForScope(scope, req) {
  const rules = ALLOWED[scope];
  if (!rules) return false;
  return rules.some(
    ([method, pattern]) => method === req.method && pattern.test(req.path)
  );
}
