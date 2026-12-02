"""Fixed, in-memory content for the public product demo.

Nothing here comes from, or is written to, the platform database: the
demo is isolated by construction. Every item carries ``simulated: True``
so the UI can label it, and the scripted replies never call a model
provider, a tool, the sandbox or any external service.
"""

DEMO_WORKSPACE = {
    "simulated": True,
    "workspace": {"name": "Northwind Labs (demo)", "plan": "Team (demo)"},
    "projects": [
        {"id": 1, "name": "Q3 market research", "description": "Competitive landscape for edge AI hardware.", "files": 6, "members": 3},
        {"id": 2, "name": "Billing service refactor", "description": "Split invoicing from the monolith into a service.", "files": 14, "members": 4},
        {"id": 3, "name": "Support knowledge base", "description": "Customer-facing docs grounded in product manuals.", "files": 22, "members": 2},
    ],
    "agents": [
        {"key": "general", "name": "General agent", "summary": "Everyday questions, planning and routing to specialists.", "tools": ["web_search", "calculator", "memory"]},
        {"key": "research", "name": "Research agent", "summary": "Multi-source research with citations and claim verification.", "tools": ["web_search", "web_fetch", "knowledge"]},
        {"key": "writer", "name": "Writer agent", "summary": "Drafts, edits and restructures long-form documents.", "tools": ["knowledge", "memory"]},
        {"key": "coder", "name": "Coder agent", "summary": "Reads repositories, writes patches and runs tests in the sandbox.", "tools": ["code_search", "sandbox_exec", "git_diff"]},
        {"key": "database", "name": "Database agent", "summary": "Read-only SQL analysis against connected sources.", "tools": ["sql_query", "calculator"]},
    ],
    "conversations": [
        {
            "id": 101, "title": "Edge AI chip vendors", "agent": "research",
            "messages": [
                {"role": "user", "content": "Which vendors lead in low-power edge inference chips?"},
                {"role": "assistant", "content": "I compared 7 vendors across 18 sources. Three lead on performance-per-watt; two of the published benchmark claims could only be traced to a single source, so I marked them unverified. The full report with citations is attached to the Q3 market research project."},
            ],
        },
        {
            "id": 102, "title": "Invoice service boundaries", "agent": "coder",
            "messages": [
                {"role": "user", "content": "Propose the module boundary for extracting invoicing."},
                {"role": "assistant", "content": "The invoicing code touches 3 tables and 11 call sites. I propose an InvoiceService with a repository over invoices and invoice_lines, and an outbox event for payment status. A draft patch and the test run (42 passed) are in the code workspace, waiting for your approval."},
            ],
        },
    ],
    "workflows": [
        {"id": 7, "name": "Weekly competitor digest", "trigger": "schedule · Mondays 08:00", "steps": ["research", "summarize", "notify"], "last_run": "completed"},
        {"id": 8, "name": "Triage new support tickets", "trigger": "webhook", "steps": ["classify", "search knowledge base", "draft reply", "human approval"], "last_run": "awaiting_approval"},
    ],
    "goal_run": {
        "goal": "Prepare a launch brief for the billing service",
        "status": "running",
        "steps": [
            {"title": "Collect requirements from project files", "status": "completed"},
            {"title": "Research industry billing patterns", "status": "completed"},
            {"title": "Draft architecture section", "status": "running"},
            {"title": "Request human review", "status": "pending"},
        ],
    },
    "usage": {"tokens_this_month": 1_284_000, "runs_this_month": 312, "approvals_pending": 2},
}

_REPLIES = {
    "general": "Here is how I would approach that: first I classify the request, then route it to the best specialist agent and an allowed model. In a real workspace I could use your project files, memory and approved tools. (Simulated demo reply — no model was called.)",
    "research": "In a real run I would plan the research, search and fetch sources, extract claims and cross-check them, then give you a cited report with unverified claims flagged. (Simulated demo reply — no web requests were made.)",
    "writer": "I would draft this in sections, keep your house style from memory, and offer a revision pass with tracked changes. (Simulated demo reply — no model was called.)",
    "coder": "I would inspect the repository, propose a patch as a diff, and run the tests inside the confined sandbox before asking you to approve it. (Simulated demo reply — no code was executed.)",
    "database": "I would translate this into a read-only SQL query, show you the query first, and explain the result with a chart. (Simulated demo reply — no database was queried.)",
}


def demo_reply(agent: str, message: str) -> dict:
    preview = message.strip().replace("\n", " ")[:120]
    return {
        "simulated": True,
        "agent": agent,
        "reply": _REPLIES[agent],
        "echo": preview,
        "steps": [
            {"stage": "task_analysis", "detail": "Classified the request (simulated)"},
            {"stage": "routing", "detail": f"Selected the {agent} agent (simulated)"},
            {"stage": "execution", "detail": "Skipped: demo mode performs no model, tool or network calls"},
        ],
    }
