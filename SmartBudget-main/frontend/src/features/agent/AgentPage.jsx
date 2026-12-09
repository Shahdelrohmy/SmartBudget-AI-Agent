import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Bot,
  Check,
  Loader2,
  SendHorizontal,
  UserRound,
  Wrench,
  X,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { PageHeader } from '@/components/common/PageHeader';
import { cn } from '@/lib/utils';
import { useAgentApproval, useAgentChat } from './api';

const EXAMPLES = [
  'Lunch 120',
  'غدا ١٢٠',
  'صرفت كام على المواصلات؟',
  'Can I afford 500?',
];

const TIER_LABELS = { rules: 'Rules', fast: 'Small model', main: 'Main model' };

let nextId = 1;
const msg = (props) => ({ id: nextId++, ...props });

function ToolCalls({ calls }) {
  if (!calls?.length) return null;
  return (
    <div className="text-muted-foreground flex flex-wrap items-center gap-1.5 text-xs">
      <Wrench className="size-3" />
      {calls.map((call, i) => (
        <Badge
          key={`${call.tool}-${i}`}
          variant={call.status === 'ok' ? 'outline' : 'destructive'}
          className="font-mono font-normal"
        >
          {call.tool}
        </Badge>
      ))}
    </div>
  );
}

function Bubble({ message, onApproval, busy }) {
  const mine = message.role === 'user';
  const escalated = message.status === 'escalated';
  return (
    <div className={cn('flex gap-3', mine && 'flex-row-reverse')}>
      <div
        className={cn(
          'flex size-8 shrink-0 items-center justify-center rounded-full',
          mine ? 'bg-primary text-primary-foreground' : 'bg-muted'
        )}
      >
        {mine ? <UserRound className="size-4" /> : <Bot className="size-4" />}
      </div>
      <div
        className={cn('flex max-w-[85%] flex-col gap-2', mine && 'items-end')}
      >
        <div
          dir="auto"
          className={cn(
            'rounded-2xl px-4 py-2.5 text-sm whitespace-pre-wrap',
            mine ? 'bg-primary text-primary-foreground' : 'bg-muted',
            escalated && 'border-warning/50 bg-warning/10 border'
          )}
        >
          {message.text}
        </div>

        {escalated && (
          <div className="text-warning flex items-center gap-1.5 text-xs">
            <AlertTriangle className="size-3.5" />
            Escalated to a human · {message.reason?.replaceAll('_', ' ')} ·
            ticket {message.ticketId}
          </div>
        )}

        {message.pending && (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={busy}
              onClick={() => onApproval(message, true)}
            >
              <Check /> Approve
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => onApproval(message, false)}
            >
              <X /> Reject
            </Button>
            <span className="text-muted-foreground text-xs">
              {message.pending.kind} · {message.pending.amount} ·{' '}
              {message.pending.category}
            </span>
          </div>
        )}

        <ToolCalls calls={message.toolCalls} />
        {message.tier && (
          <span className="text-muted-foreground text-xs">
            Handled by: {TIER_LABELS[message.tier] ?? message.tier}
          </span>
        )}
      </div>
    </div>
  );
}

export function AgentPage() {
  const [input, setInput] = useState('');
  const [messages, setMessages] = useState([
    msg({
      role: 'agent',
      text: 'Hi! Tell me what you spent ("Lunch 120"), or ask about your budget ("صرفت كام على المواصلات؟"). Anything else goes to a human.',
    }),
  ]);
  const chat = useAgentChat();
  const approval = useAgentApproval();
  const endRef = useRef(null);
  const busy = chat.isPending || approval.isPending;

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'end' });
  }, [messages]);

  const fromResponse = (data) =>
    msg({
      role: 'agent',
      text: data.reply,
      status: data.status,
      reason: data.reason,
      ticketId: data.ticket_id,
      pending: data.awaiting_approval
        ? { ...data.pending, threadId: data.thread_id }
        : null,
      toolCalls: data.tool_calls,
      tier: data.tier,
    });

  const errorBubble = (error) =>
    msg({
      role: 'agent',
      text: error.message,
      status: 'escalated',
      reason: 'service unavailable',
    });

  const send = (text) => {
    const message = text.trim();
    if (!message || busy) return;
    setInput('');
    setMessages((m) => [...m, msg({ role: 'user', text: message })]);
    chat.mutate(message, {
      onSuccess: (data) => setMessages((m) => [...m, fromResponse(data)]),
      onError: (error) => setMessages((m) => [...m, errorBubble(error)]),
    });
  };

  const decide = (message, approve) =>
    approval.mutate(
      { threadId: message.pending.threadId, approve },
      {
        onSuccess: (data) =>
          setMessages((m) => [
            // the question is answered: drop its buttons
            ...m.map((x) =>
              x.id === message.id ? { ...x, pending: null } : x
            ),
            fromResponse(data),
          ]),
        onError: (error) => setMessages((m) => [...m, errorBubble(error)]),
      }
    );

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-6">
      <PageHeader
        title="Agent"
        description="Log transactions and ask about your budget in English or Arabic."
      />
      <Card className="flex min-h-[28rem] flex-col">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Bot className="text-primary size-4" /> SmartBudget assistant
          </CardTitle>
          <CardDescription>
            Large amounts and anything outside budgeting are passed to a human.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex-1 space-y-4" aria-live="polite">
          {messages.map((m) => (
            <Bubble key={m.id} message={m} onApproval={decide} busy={busy} />
          ))}
          {busy && (
            <div className="text-muted-foreground flex items-center gap-2 text-sm">
              <Loader2 className="size-4 animate-spin" /> Thinking…
            </div>
          )}
          <div ref={endRef} />
        </CardContent>
        <CardFooter className="flex-col items-stretch gap-3">
          <div className="flex flex-wrap gap-2">
            {EXAMPLES.map((example) => (
              <Button
                key={example}
                type="button"
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => send(example)}
                dir="auto"
              >
                {example}
              </Button>
            ))}
          </div>
          <form
            className="flex gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              send(input);
            }}
          >
            <Input
              dir="auto"
              value={input}
              maxLength={500}
              onChange={(event) => setInput(event.target.value)}
              placeholder="Lunch 120 · صرفت كام على المواصلات؟"
              aria-label="Message to the agent"
            />
            <Button type="submit" disabled={busy || !input.trim()}>
              <SendHorizontal /> Send
            </Button>
          </form>
        </CardFooter>
      </Card>
    </div>
  );
}
