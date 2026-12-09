import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '@/lib/api';
import { queryClient } from '@/lib/queryClient';
import { AgentPage } from './AgentPage';

vi.mock('@/lib/api', async (importOriginal) => {
  const original = await importOriginal();
  return { ...original, api: { post: vi.fn() } };
});

const renderPage = () =>
  render(
    <QueryClientProvider client={queryClient}>
      <AgentPage />
    </QueryClientProvider>
  );

const send = async (text) => {
  await userEvent.type(screen.getByLabelText('Message to the agent'), text);
  await userEvent.click(screen.getByRole('button', { name: /send/i }));
};

beforeEach(() => api.post.mockReset());

describe('AgentPage', () => {
  it('shows the reply, the tools used and which tier handled it', async () => {
    api.post.mockResolvedValueOnce({
      status: 'ok',
      reply: 'Saved expense: Dining 120 EGP',
      tier: 'rules',
      tool_calls: [{ tool: 'add_transaction', status: 'ok' }],
    });
    renderPage();
    await send('Lunch 120');

    expect(api.post).toHaveBeenCalledWith('/agent/chat', {
      message: 'Lunch 120',
    });
    expect(await screen.findByText(/Saved expense/)).toBeInTheDocument();
    expect(screen.getByText('add_transaction')).toBeInTheDocument();
    expect(screen.getByText(/Handled by: Rules/)).toBeInTheDocument();
  });

  it('marks an escalation with its reason and ticket', async () => {
    api.post.mockResolvedValueOnce({
      status: 'escalated',
      reason: 'delete_request',
      ticket_id: 'ESC-1234ABCD',
      reply: 'I can not delete data.',
      tool_calls: [],
    });
    renderPage();
    await send('delete everything');

    expect(await screen.findByText(/Escalated to a human/)).toHaveTextContent(
      'delete request'
    );
    expect(screen.getByText(/ESC-1234ABCD/)).toBeInTheDocument();
  });

  it('lets the user approve a pending high-risk transaction', async () => {
    api.post
      .mockResolvedValueOnce({
        status: 'escalated',
        reason: 'high_risk_amount',
        awaiting_approval: true,
        thread_id: 'thread-12345678',
        ticket_id: 'ESC-AAAA1111',
        pending: { kind: 'expense', amount: 6000, category: 'Dining' },
        reply: 'A human must approve it first.',
        tool_calls: [],
      })
      .mockResolvedValueOnce({
        status: 'ok',
        reply: 'Saved expense: Dining 6,000 EGP',
        tool_calls: [{ tool: 'add_transaction', status: 'ok' }],
      });
    renderPage();
    await send('Lunch 6000');
    await userEvent.click(
      await screen.findByRole('button', { name: /approve/i })
    );

    expect(api.post).toHaveBeenLastCalledWith('/agent/approve', {
      thread_id: 'thread-12345678',
      approve: true,
    });
    expect(await screen.findByText(/Saved expense/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /approve/i })).toBeNull();
  });

  it('shows service errors in the conversation instead of crashing', async () => {
    api.post.mockRejectedValueOnce(
      new Error('The AI agent is not reachable. Start it with: uvicorn ...')
    );
    renderPage();
    await send('hello');
    expect(await screen.findByText(/not reachable/)).toBeInTheDocument();
  });
});
