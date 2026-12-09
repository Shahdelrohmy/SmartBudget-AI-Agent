"""Tool registry (MCP-style: name, description, Pydantic args, typed result).

A future ERP adapter would add another module here exposing the same
interface (`NAME`, `Args`, `Result`, `execute`, a @tool wrapper). Nothing in
the graph knows what system sits behind a tool.
"""
from . import add_transaction, daily_limit, recent_expenses, spending_status, surplus

# Read-only tools the LLM may choose from in the ask_money loop.
READ_TOOLS = {
    m.NAME: m for m in (spending_status, daily_limit, surplus, recent_expenses)
}
# Writers are called by graph code only, never offered to the model.
WRITE_TOOLS = {add_transaction.NAME: add_transaction}
ALL_TOOLS = {**READ_TOOLS, **WRITE_TOOLS}


def describe_read_tools() -> list[dict]:
    return [{"name": m.NAME, "description": m.DESCRIPTION, "args": m.Args.model_json_schema().get("properties", {})}
            for m in READ_TOOLS.values()]
