import { useMutation } from '@tanstack/react-query';
import { api } from '@/lib/api';
import { invalidateFinancialData } from '@/lib/queryClient';

// Chat goes browser → backend (/api/v1/agent/*, behind normal sign-in) → agent
// service. The browser never talks to the agent or holds an agent token.
export function useAgentChat() {
  return useMutation({
    mutationFn: (message) => api.post('/agent/chat', { message }),
    onSuccess: (data) => {
      if (data.tool_calls?.some((t) => t.tool === 'add_transaction')) {
        invalidateFinancialData();
      }
    },
    meta: { silent: true }, // the page shows the error in the conversation
  });
}

export function useAgentApproval() {
  return useMutation({
    mutationFn: ({ threadId, approve }) =>
      api.post('/agent/approve', { thread_id: threadId, approve }),
    onSuccess: (data) => {
      if (data.status === 'ok') invalidateFinancialData();
    },
    meta: { silent: true },
  });
}
