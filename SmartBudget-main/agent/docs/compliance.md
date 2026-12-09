# Compliance note: Egypt's Personal Data Protection Law (Law 151 of 2020)

> This is an engineering note for a university project, **not legal advice**. Check the points below with a qualified lawyer before real users' data is processed in production.

## Where the law stands (checked on the web, December 2026)

* Law No. 151 of 2020 (the PDPL) was issued in July 2020. Its Executive Regulations were only issued in **November 2025** (Ministerial Decision 816 of 2025, reported by Clyde & Co, CMS, Baker McKenzie and Chambers). Organisations then have a one-year period to comply, so the rules are now in force or about to be.
* The regulator is the **Personal Data Protection Center (PDPC)**. Controllers and processors need a licence or permit from it.
* Three requirements matter for this agent: **explicit consent**, **data minimisation**, and **limits on cross-border transfer** (a PDPC licence/permit and an adequate level of protection in the destination, plus the person's consent where consent is the legal basis).

## What personal data the agent touches

| Data | Where it goes | Sent to the language model? |
|---|---|---|
| Amount, category, date, free-text note of a transaction | SmartBudget database (MongoDB), read/written by the agent through the REST API | **Sometimes**: the text the user typed when rules are unsure or for questions, and tool results (amounts, category names, dates, notes of recent expenses) when the model words an answer |
| User id | Used by the agent to scope tool calls; stored in the audit log | **No** |
| Name, email, password, avatar | Never read by the agent: its token cannot call `/users/me` (tested) | **No** |
| Access token | Memory only; never logged (masked in the audit log) | **No** |

## How the design meets each requirement

**1. Explicit consent.**
SmartBudget already has an AI opt-in for its other AI features. The agent page should only be used by people who agreed to AI processing of their transactions. The web page tells the user that large amounts and unclear requests go to a human. *Gap to close for production:* record the consent (who, when, which purpose) in the user profile and have the backend proxy refuse agent calls without it. This is **not implemented** in this project.

**2. Data minimisation.**
* The model sees only what it needs: the user's message and, for answering, aggregated numbers (category totals, budget remaining, a few recent expenses with date, category, amount, note). Tool results carry **no ids, names or emails** (`recent_expenses` strips them; see `app/tools/recent_expenses.py`).
* The user id is never put in a prompt.
* Rules, parsing, arithmetic, the permission checks and escalation are plain code. A clear "Lunch 120" is handled with no model call at all; questions use the small model for tool choice and the main model only for wording (see the tier share in `/health`).
* The agent token is least-privilege: read + add-transaction only, valid 10 minutes.
* The audit log stores the tool name, masked arguments, status and timing. For `add_transaction` the arguments are the transaction itself (amount, category, note), which is data already stored in SmartBudget; secrets and tokens are masked. Escalation records store only the reason, ticket id and counters, not the message.
* The LangGraph checkpoint database (`data/checkpoints.sqlite`) does keep the cleaned message text while an approval is pending. Set a retention policy (for example delete rows older than 30 days) before production.

**3. Cross-border transfer.**
* **Local-first inference:** the default models run in Ollama on the user's own machine (`LLM_BASE_URL=http://localhost:11434/v1`). No personal data leaves the device for inference.
* If you point `LLM_BASE_URL` at a hosted gateway (e.g. OmniRoute or a cloud API), the minimised prompt above is sent to that provider. If the provider is outside Egypt this is a cross-border transfer and needs the permit and consent described above. Keep the default for anything personal.
* **LangSmith is off by default** (`LANGCHAIN_TRACING_V2=false`). Turning it on sends traces (prompts, tool inputs and outputs) to LangChain's cloud, which is a cross-border transfer. Use it only with synthetic/demo data, as in the course lab (see `langsmith.md`).
* The local JSONL trace (`data/trace.jsonl`) stays on disk and contains no message text.

## Other controls that support compliance

* Row-level isolation by user id, proven with two accounts (`security_report.md`).
* Human approval for risky operations and a fixed escalation path (the agent cannot delete data at all).
* Audit trail of every tool call, including denied ones.
* Prompt-injection defences, so the agent cannot be talked into exposing or changing data.

## Not covered by this project

Data-subject rights tooling (export/erase on request through the agent), breach-notification procedure, a data-protection officer, registration/licensing with the PDPC, and formal DPIA. These are organisational duties; the code only gives you the technical base.

## Sources

* Clyde & Co, "Egypt regulatory update on data privacy" (January 2026): https://www.clydeco.com/en/insights/2026/01/egypt-regulatory-update-on-data-privacy
* CMS, "Egypt's PDPL: Executive regulations issued": https://cms.law/en/are/legal-updates/egypt-s-pdpl-executive-regulations-issued-one-year-compliance-countdown-begins
* Baker McKenzie, "Regulations issued under the Personal Data Protection Law": https://connectontech.bakermckenzie.com/?p=5800
* Chambers, "A first look at Egypt's Personal Data Protection Executive Regulations": https://chambers.com/articles/a-first-look-at-egypt-s-personal-data-protection-executive-regulations
* Text of Law 151/2020 (unofficial English translation): https://eg.andersen.com/wp-content/uploads/2026/02/Law-No.-151-of-2020.pdf
