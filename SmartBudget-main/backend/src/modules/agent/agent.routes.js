import { Router } from 'express';
import { z } from 'zod';
import { env } from '../../config/env.js';
import { validate } from '../../middleware/validate.js';
import { aiLimiter } from '../../middleware/rateLimit.js';
import { serviceUnavailable } from '../../lib/errors.js';
import { SCOPE_CAPABILITIES } from '../../lib/scopes.js';
import { signAgentToken } from '../auth/tokens.js';

/**
 * The AI agent (Python / LangGraph, see /agent) runs as a separate service.
 *
 * - GET  /agent/me      identity for the agent: who owns this token. The agent
 *                       takes its user id from here, never from model output.
 *                       The only /agent route an agent-scoped token may use.
 * - POST /agent/chat    (alias /agent/ask) browser → backend → agent proxy.
 * - POST /agent/approve resume a request that is waiting for human approval.
 * - GET  /agent/guard   budget-guard report.
 * - POST /agent/token   mint the caller's own agent token (demos, scripts).
 *
 * The proxy routes need a full user token (an agent token is rejected by
 * requireAuth's scope check) and hand the agent a fresh agent-scoped token,
 * never the user's own credential.
 */
export const agentRouter = Router();

agentRouter.get('/me', (req, res) => {
  res.json({
    userId: req.ctx.userId,
    timezone: req.ctx.timezone,
    currency: req.ctx.currency,
    scope: req.tokenScope,
    scopes: SCOPE_CAPABILITIES[req.tokenScope] ?? [],
  });
});

agentRouter.post('/token', (req, res) => {
  res.json({
    token: signAgentToken(req.userId),
    scope: 'agent',
    expiresIn: env.AGENT_TOKEN_TTL,
  });
});

async function forward(req, res, path, { method = 'POST', body } = {}) {
  let upstream;
  try {
    upstream = await fetch(`${env.AGENT_URL}${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${signAgentToken(req.userId)}`,
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(env.AGENT_PROXY_TIMEOUT_MS),
    });
  } catch {
    throw serviceUnavailable(
      `The AI agent is not reachable at ${env.AGENT_URL}. Start it with: cd agent && uvicorn app.main:app --port 8001`
    );
  }
  const payload = await upstream.json().catch(() => ({
    error: { code: 'BAD_GATEWAY', message: 'The agent sent an invalid reply.' },
  }));
  res.status(upstream.status).json(payload);
}

const ChatBody = z.object({ message: z.string().trim().min(1).max(2000) });
const ApproveBody = z.object({
  thread_id: z.string().min(8).max(64),
  approve: z.boolean(),
});

const chat = async (req, res) =>
  forward(req, res, '/agent/chat', { body: req.valid.body });

agentRouter.post('/chat', validate({ body: ChatBody }), aiLimiter, chat);
agentRouter.post('/ask', validate({ body: ChatBody }), aiLimiter, chat);
agentRouter.post(
  '/approve',
  validate({ body: ApproveBody }),
  async (req, res) =>
    forward(req, res, '/agent/approve', { body: req.valid.body })
);
agentRouter.get('/guard', async (req, res) =>
  forward(req, res, '/agent/guard', { method: 'GET' })
);
