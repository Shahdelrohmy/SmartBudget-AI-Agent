import http from 'node:http';
import jwt from 'jsonwebtoken';
import request from 'supertest';
import { describe, expect, it } from 'vitest';
import { env } from '../../src/config/env.js';
import { signAgentToken } from '../../src/modules/auth/tokens.js';
import { signUp, useTestApp } from '../helpers.js';

const t = useTestApp();

const agentApi = (app, userId) => {
  const token = signAgentToken(userId);
  const call = (method, url, body) =>
    request(app)
      [method](url)
      .set('Authorization', `Bearer ${token}`)
      .send(body);
  return {
    token,
    get: (url) => call('get', url),
    post: (url, body) => call('post', url, body),
    patch: (url, body) => call('patch', url, body),
    put: (url, body) => call('put', url, body),
    del: (url) => call('delete', url),
  };
};

const expense = { category: 'Dining', amount: 120, date: '2026-12-01' };

describe('row-level isolation (security checklist #5)', () => {
  it("user A's token can never read or write user B's expenses", async () => {
    const a = await signUp(t.app);
    const b = await signUp(t.app);
    const created = await a.post('/api/v1/expenses', expense).expect(201);
    const secret = created.body.id;

    // B's list does not contain A's data.
    const list = await b.get('/api/v1/expenses').expect(200);
    expect(list.body).toEqual([]);

    // B cannot update or delete A's record: 404 (indistinguishable from
    // "missing"), and the record is untouched.
    await b.patch(`/api/v1/expenses/${secret}`, { amount: 1 }).expect(404);
    await b.del(`/api/v1/expenses/${secret}`).expect(404);
    const stillThere = await a.get('/api/v1/expenses').expect(200);
    expect(stillThere.body).toHaveLength(1);
    expect(stillThere.body[0].amount).toBe(120);
  });

  it('holds for the agent-scoped tokens too, and a body "user" is ignored', async () => {
    const a = await signUp(t.app);
    const b = await signUp(t.app);
    await a.post('/api/v1/expenses', expense).expect(201);

    const agentB = agentApi(t.app, b.user.id);
    expect((await agentB.get('/api/v1/expenses').expect(200)).body).toEqual([]);
    const summary = (await agentB.get('/api/v1/analytics/summary').expect(200))
      .body;
    expect(summary.current.expense).toBe(0); // A's 120 is invisible to B
    expect(summary.current.byCategory).toEqual([]);

    // Trying to write as A through B's token: the "user" field is stripped,
    // the row lands in B's account.
    const res = await agentB
      .post('/api/v1/expenses', { ...expense, user: a.user.id })
      .expect(201);
    expect((await a.get('/api/v1/expenses').expect(200)).body).toHaveLength(1);
    expect((await b.get('/api/v1/expenses').expect(200)).body[0].id).toBe(
      res.body.id
    );
  });
});

describe('least-privilege agent token (security checklist #6)', () => {
  it('can read and add, but a DELETE with the agent token is 403', async () => {
    const a = await signUp(t.app);
    const agent = agentApi(t.app, a.user.id);

    const created = await agent.post('/api/v1/expenses', expense).expect(201);
    await agent.get('/api/v1/expenses').expect(200);
    await agent.get('/api/v1/budget').expect(200);
    await agent.get('/api/v1/analytics/summary').expect(200);
    await agent
      .post('/api/v1/incomes', {
        source: 'Salary',
        amount: 9000,
        date: '2026-12-01',
      })
      .expect(201);

    // The point of the test: no delete, no update, nothing else.
    const del = await agent.del(`/api/v1/expenses/${created.body.id}`);
    expect(del.status).toBe(403);
    expect(del.body.error.code).toBe('FORBIDDEN');
    await agent
      .patch(`/api/v1/expenses/${created.body.id}`, { amount: 1 })
      .expect(403);
    await agent.del('/api/v1/budget').expect(403);
    await agent.get('/api/v1/users/me').expect(403);
    await agent.del('/api/v1/users/me').expect(403);
    await agent.put('/api/v1/auth/password', {}).expect(403);
    await agent.get('/api/v1/ai/insights').expect(403);
    await agent.post('/api/v1/agent/chat', { message: 'hi' }).expect(403);
    await agent.post('/api/v1/agent/token', {}).expect(403);

    // Nothing was deleted or changed.
    const rows = (await a.get('/api/v1/expenses').expect(200)).body;
    expect(rows).toHaveLength(1);
    expect(rows[0].amount).toBe(120);
  });

  it('the same DELETE works with the full user token (so the 403 is the scope)', async () => {
    const a = await signUp(t.app);
    const created = await a.post('/api/v1/expenses', expense).expect(201);
    await a.del(`/api/v1/expenses/${created.body.id}`).expect(204);
  });

  it('rejects unknown scopes and tokens signed with another secret', async () => {
    const a = await signUp(t.app);
    const sign = (claims, secret = env.JWT_SECRET) =>
      jwt.sign(claims, secret, {
        subject: a.user.id,
        expiresIn: '5m',
        issuer: 'smartbudget-api',
        audience: 'smartbudget-web',
        algorithm: 'HS256',
      });
    const get = (token) =>
      request(t.app)
        .get('/api/v1/expenses')
        .set('Authorization', `Bearer ${token}`);
    expect((await get(sign({ scope: 'admin' }))).status).toBe(403);
    expect((await get(sign({ scope: 'agent' }, 'x'.repeat(40)))).status).toBe(
      401
    );
  });

  it('GET /agent/me tells the agent who owns the token (and its scope)', async () => {
    const a = await signUp(t.app);
    const me = await agentApi(t.app, a.user.id)
      .get('/api/v1/agent/me')
      .expect(200);
    expect(me.body).toMatchObject({ userId: a.user.id, scope: 'agent' });
    expect(me.body.scopes).toEqual(['read', 'add_transaction']);
    expect(me.body.email).toBeUndefined(); // data minimisation
  });
});

describe('POST /agent/chat proxy', () => {
  it('forwards an agent-scoped token (never the user token) and relays the reply', async () => {
    const a = await signUp(t.app);
    let seen;
    const server = http.createServer((req, res) => {
      let body = '';
      req.on('data', (c) => (body += c));
      req.on('end', () => {
        seen = { url: req.url, auth: req.headers.authorization, body };
        res.setHeader('Content-Type', 'application/json');
        res.end(JSON.stringify({ status: 'ok', reply: 'hi' }));
      });
    });
    await new Promise((r) => server.listen(0, '127.0.0.1', r));
    const previous = env.AGENT_URL;
    env.AGENT_URL = `http://127.0.0.1:${server.address().port}`;
    try {
      const res = await a
        .post('/api/v1/agent/chat', { message: 'Lunch 120' })
        .expect(200);
      expect(res.body).toEqual({ status: 'ok', reply: 'hi' });
      const forwarded = seen.auth.split(' ')[1];
      expect(forwarded).not.toBe(a.token);
      expect(jwt.decode(forwarded)).toMatchObject({
        sub: a.user.id,
        scope: 'agent',
      });
      expect(JSON.parse(seen.body)).toEqual({ message: 'Lunch 120' });
    } finally {
      env.AGENT_URL = previous;
      server.close();
    }
  });

  it('says what to start when the agent is down, and needs a signed-in user', async () => {
    const a = await signUp(t.app);
    const previous = env.AGENT_URL;
    env.AGENT_URL = 'http://127.0.0.1:1';
    try {
      const res = await a
        .post('/api/v1/agent/chat', { message: 'hi' })
        .expect(503);
      expect(res.body.error.message).toContain(
        'uvicorn app.main:app --port 8001'
      );
    } finally {
      env.AGENT_URL = previous;
    }
    await request(t.app)
      .post('/api/v1/agent/chat')
      .send({ message: 'hi' })
      .expect(401);
  });
});
