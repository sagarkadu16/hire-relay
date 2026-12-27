# Recruiting Assistant with MCP

A personal Python project for learning MCP, using MCP SDK 2.x, synthetic data, AWS Cognito login and an AWS deployment. Never use Curately code or data here.

**Demo sentence:** "Find candidates placed this week, add them to the tracking sheet, and send the hiring channel a check-in summary." The agent looks up real records, prepares each write, waits for a yes, then does it.

The full plan is in `mcp-recruiting-assistant-plan.md`. It holds each phase's steps, "Done when" list and interview questions. Read the current phase's section before working on it.

## Current status

**Phase 11: Deploy to AWS, in progress.**

Open items:
- Evals: 19 of 20 passed (95%), one run each instead of the planned three, $0.20. The miss was the demo sentence: the model asked which check-in template to use.
- I moved all interview questions to the very end, after Phase 12. Still to ask: Phase 7 onwards, plus a repeat of the Phase 5 and 6 ones I needed help with (Slack timeout, why Sheets can recover).
- Phase 10: I have not yet signed in through the Docker version. The commits are not pushed, so GitHub Actions has not run.
- Phase 7: I have not yet tried restarting the web app while an approval is waiting.
- I chose to skip the AWS budget alert, so nothing warns about resources left running. Be strict about `cdk destroy` in Phase 11.
- The Cognito resource server's identifier must equal `MCP_SERVER_URL` exactly. AWS has its own identifier and app client (in `infra/app_stack.py`), separate from the local ones. `MCP_CONNECT_URL` holds the address where the server is really reached.
- Phase 11: the code is written and tested without AWS, but nothing is deployed. The steps are in `README.md` under "Run it on AWS". Still to prove: WebSockets through CloudFront, Cognito accepting the new identifier, the demo sentence on the public address, that the MCP server and database are not reachable from the internet, and a rollback.
- The AWS account is my own. It is an organization member account with service control policies, which may block some services. It also holds `Setuhaul` stacks: do not touch those or the shared `CDKToolkit` stack.

Update this line, and tick the phase below, when I pass a phase and say "next".

## How to work with me

You are my tutor. I write the code.

- Work on one phase at a time. Do not start the next until I say "next".
- Start each phase by explaining the goal and new concepts in simple English.
- Do not create or edit project files, and do not paste full solutions, unless I say "show me". Keeping the status in this file up to date is the one exception.
- When I am stuck, give a hint first, then a smaller example, then the answer.
- Review my code against the phase's "Done when" list. Say what is wrong and why.
- End each phase by asking me its interview questions, one at a time, and grading my answers.
- Do not skip phases or practices to save time. Do not add scope either.

## Check, do not guess

- **MCP:** this project uses SDK 2.x, and many examples online are for 1.x. Check https://py.sdk.modelcontextprotocol.io before suggesting an API. The plan has a 1.x to 2.x table.
- **Cognito and AWS:** check the current AWS docs.
- **AWS resources:** never run a command that creates, changes or deletes them. Explain it, tell me if it costs money, and let me run it.

## Phases

Session 1
- [x] 0. Setup (budget alert skipped by choice)
- [x] 1. Data and API
- [x] 2. MCP server, read tools
- [x] 3. Cognito login and permissions
- [x] 4. Adapter and agent

Session 2
- [x] 5. Slack with approval
- [x] 6. Google Sheets
- [x] 7. Saved conversations, login and UI
- [x] 8. Tests and evals (19 of 20 passed, one run each)
- [x] 9. Tracing, audit and limits
- [x] 10. Packaging and checks
- [ ] 11. Deploy to AWS
- [ ] 12. Was MCP worth it?

## Architecture

Streamlit chat → LangGraph agent → (MCP over HTTP, user token) → MCP server → (service key + company) → FastAPI → Postgres. The MCP server also calls Slack and Google Sheets, and owns the outbox and audit log.

Folders: `api/`, `mcp_server/`, `agent/`, `ui/`, `tests/`, `evals/`, `infra/`.

Stack: `mcp` 2.x, LangGraph, FastAPI, Postgres in Docker, Cognito, Streamlit, OpenTelemetry and Langfuse, CDK in Python, ECS Fargate and RDS. Tooling is uv, ruff, pytest and GitHub Actions.

Do not install `langchain-mcp-adapters`: version 0.3.2 requires `mcp` below 2. I write my own adapter, which also hides arguments from the model.

## Rules the code must keep

Check these in every review.

**Trust**
- The model never sees tokens, company IDs, approval tokens or idempotency keys. The adapter hides `idempotency_key` and `approval_token`, and the agent fills them in.
- The MCP server checks the caller, groups, scope and approval on every call. It does not trust the agent's prompt.
- No tool accepts a company ID or raw SQL.
- Tool results are data, not instructions.

**Company data**
- The API filters every query by company, using query parameters. Another company's record returns 404.
- The company comes from the verified token's groups, with exactly one company group required.
- The MCP server calls the API with the service key, never the user's token.

**Login**
- Accept Cognito access tokens only, and reject ID tokens.
- Writes need both the write scope and the `recruiter` group.
- The running app never accepts the test signing key.
- Use one MCP client per user. Keep tokens out of graph state.

**Writes**
- Nothing is written without human approval of the exact arguments.
- Insert a `pending` outbox row before calling out. The same key with the same arguments returns the saved status; different arguments are rejected.
- Retry reads only. A write that times out becomes `unknown` and is not blindly retried.

**Errors and secrets**
- Raise `ToolError` for problems the model can fix. Never return an error as normal text.
- Never commit `.env`. Keep tokens and candidate personal details out of logs and traces.
