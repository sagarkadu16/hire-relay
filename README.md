# Recruiting assistant with MCP

A chat assistant for recruiters. It finds candidates, adds them to a Google Sheet and posts to Slack, and **it writes nothing until a person approves the exact content**.

> Find candidates placed this week, add them to the tracking sheet, and send the hiring channel a summary using the First week check-in template.

This is a personal project for learning the Model Context Protocol (MCP). All people and companies in it are made up.

## How it works

```mermaid
flowchart LR
    U["Browser"] --> W["Web app<br/>Streamlit + LangGraph agent"]
    W -- "user's token" --> M["MCP server<br/>checks login, role and approval"]
    M -- "service key + company" --> A["Recruiting API<br/>FastAPI"]
    A --> DB[("Postgres")]
    M -- "outbox + audit log" --> DB
    W -- "conversations" --> DB
    M --> S["Slack"]
    M --> G["Google Sheets"]
    W --> AI["AI model<br/>through OpenRouter"]
    W -. "sign-in" .-> C["AWS Cognito"]
```

When the model wants to write something:

1. The agent pauses and shows the user the exact content.
2. If the user approves, the agent signs a 60-second approval for that user, tool, content and request key.
3. The MCP server checks the approval itself, so calling it without the agent does not get around it.
4. The server saves the request key before calling Slack or Google, so one approval writes at most once.

## Setup

You need [Docker](https://docs.docker.com/get-docker/), [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org) (for the AWS CDK) and the [AWS CLI](https://aws.amazon.com/cli/), signed in to an account you own.

### 1. Create the accounts and keys

Copy the settings file, then fill it in as you go:

```bash
git clone https://github.com/sagarkadu16/hire-relay.git
cd hire-relay
cp .env.example .env
```

| Setting | Where it comes from |
|---|---|
| `POSTGRES_PASSWORD`, `SERVICE_KEY`, `APPROVAL_SIGNING_KEY` | Make a different one for each: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `OPENROUTER_API_KEY` | [OpenRouter](https://openrouter.ai/keys). Usage costs money, about $0.01 per question, so set a credit limit |
| `SLACK_WEBHOOK_URL` | A Slack [incoming webhook](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/) for a private test channel |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | The full path of a Google Cloud service account's JSON key. Enable the Google Sheets API, and keep the file outside this folder |
| `TRACKING_SHEET_ID` | A Google Sheet shared with the service account's email as Editor. First row: `Candidate ID`, `Name`, `Job title`, `Placed date`, `Request key` |
| `LANGFUSE_*` | Optional: keys from [Langfuse](https://langfuse.com), to see traces |

### 2. Create the sign-in service

This creates a Cognito user pool in your AWS account, in `ap-southeast-2`:

```bash
npx aws-cdk@2 bootstrap    # only if this account and region have never used the CDK
npx aws-cdk@2 deploy
```

Copy the three printed `Cognito...` values into `.env`, and set `COGNITO_REGION=ap-southeast-2`. Then create three test users and choose their passwords:

```bash
uv run python -m infra.create_users
```

| User | Can do |
|---|---|
| `acme-recruiter` | Read and write for Acme |
| `acme-viewer` | Only read for Acme |
| `globex-recruiter` | Read and write for Globex |

### 3. Start everything

```bash
docker compose up --build --detach
docker compose run --rm migrate python -m api.seed    # sample data; replaces any candidates
```

Open <http://localhost:8765> and sign in. Stop with `docker compose down`; your data stays.

On Linux, the container's user (ID 10001) must be able to read the Google key file.

<details>
<summary>Run the services without Docker, for development</summary>

```bash
docker compose up -d postgres
uv run python migrations/run.py
uv run python -m api.seed
uv run uvicorn api.main:app --reload        # terminal 1
uv run python -m mcp_server.server          # terminal 2
uv run streamlit run ui/app.py              # terminal 3
```

</details>

### Remove it

```bash
docker compose down --volumes    # also deletes the local data
npx aws-cdk@2 destroy
```

## Tests and evals

```bash
uv run pytest                        # free; needs Postgres running
uv run python -m evals.run --pilot   # real model, costs a few cents
```

Tests check the code. Evals check the model's choices, using the real model with fake writes.

| Evals on 27 December 2026 | |
|---|---|
| Model | `anthropic/claude-sonnet-5.6` |
| Passed | **19 of 20** (95%) |
| Runs | One per question, so an occasional failure could be missed |
| Median time | 2.5 seconds |
| Cost | $0.20 in total |

The failure: asked for "a check-in summary", the model added the candidates to the sheet, then asked which of two check-in templates to use instead of posting.

## Decisions

- **The model never sees secrets.** Tokens, company IDs, approvals and request keys are added by code.
- **The company comes from the login.** No tool accepts a company, and another company's record looks like one that does not exist.
- **A timeout is `unknown`, not `failed`.** A Slack webhook cannot be asked what happened, so the user is told to check. For Google Sheets, the server searches the sheet for the request key.
- **Only reads are retried.** Repeating a write could post twice.
- **Traces hold no content.** Only an approved list of fields is sent, never messages or names.
- **No audit record, no write.** If the approval cannot be recorded, nothing is sent.
- **A custom MCP adapter.** `langchain-mcp-adapters` 0.3.2 needs MCP SDK 1.x, and this project uses 2.x.

## Known limits

- Every company shares one Slack channel and one sheet. A real product needs one per company.
- Sign-ins and rate limits are kept in memory. Restarting the web app signs everyone out, and two copies of a service would count separately.
- The same candidate can be added to the sheet twice, by two separate requests.
- The agent and the MCP server share one signing key, so someone who broke into either could sign approvals.
- A malicious instruction in a candidate's notes could still fool the model. It cannot write without approval, but it could give a wrong answer.
