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
| `TRACE_CONTENT` | Optional: `true` also traces what the model read and wrote, masked. For local use with synthetic data only |

### 2. Create the sign-in service

This creates a Cognito user pool in your AWS account, in `ap-southeast-2`:

```bash
npx aws-cdk@2 bootstrap    # only if this account and region have never used the CDK
npx aws-cdk@2 deploy RecruitingMcpCognito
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
npx aws-cdk@2 destroy RecruitingMcpCognito    # also deletes the test users
```

If you deployed the app to AWS, [remove that first](#remove-it-from-aws).

## Run it on AWS

> **This costs about $4.30 a day for as long as it exists, even when nobody uses it.** That is an estimate from AWS's Sydney prices in December 2026, before tax and model usage. [Remove it](#remove-it-from-aws) on the same day.

```mermaid
flowchart LR
    B["Browser"] -- HTTPS --> CF["CloudFront"]
    CF -- "private connection" --> LB["Internal load balancer"]
    subgraph Private network
        LB --> W["Web app"]
        W --> M["MCP server"]
        M --> A["API"]
        W & M & A --> DB[("RDS Postgres")]
    end
    W & M -- "through NAT" --> X["OpenRouter, Slack,<br/>Google, Langfuse"]
```

Only CloudFront is public. Each service has its own database user, secrets and AWS role.

### 1. Upload the images

Finish the local setup first, because this uses the same Cognito users and the keys in your `.env`.

```bash
aws iam list-open-id-connect-providers
```

If that lists `token.actions.githubusercontent.com`, change `cdk.json` to include `"context": {"github_provider": "existing"}`. An account can have only one.

In your own copy of this project, also change `GITHUB_JOB` in [infra/images_stack.py](infra/images_stack.py). Then commit, and run:

```bash
npx aws-cdk@2 deploy RecruitingMcpImages
python3 -m infra.release push
```

### 2. Test the address with a demo page

Hourly costs start here. This takes about 20 to 30 minutes, mostly for the database and CloudFront.

```bash
TAG=$(git rev-parse HEAD)
npx aws-cdk@2 deploy RecruitingMcpMigrations RecruitingMcpApp -c stage=hello \
  --parameters RecruitingMcpMigrations:ImageTag=$TAG --parameters RecruitingMcpApp:ImageTag=$TAG
```

Open the printed `AppUrl`. You should see Streamlit's own demo. Open one of its demos and move a slider: if the page reacts, WebSockets work.

### 3. Start the real app

```bash
uv run python -m infra.set_secrets        # copies your keys from .env
python3 -m infra.release migrate          # creates the tables and database users
python3 -m infra.release seed             # sample data; replaces any candidates
npx aws-cdk@2 deploy RecruitingMcpApp     # without "hello"
```

Open the same address and sign in with one of the test users. Approved writes go to your real Slack channel and sheet.

To get the alarms by email, run this with the printed `AlarmTopicArn`, then confirm in your inbox:

```bash
aws sns subscribe --region ap-southeast-2 --protocol email --topic-arn ARN --notification-endpoint YOUR_EMAIL
```

### 4. Release from GitHub

Once, in the repository's settings:

1. Create an environment named `production`. Add yourself as a required reviewer, and allow only the `main` branch.
2. Add an Actions variable `AWS_ROLE_ARN` with the `GitHubRoleArn` printed in step 1.

Then use **Actions → Deploy → Run workflow**. It runs the checks, uploads the images, migrates the database and starts the new version. No AWS key is stored in GitHub. If a new version does not start, AWS goes back to the old one by itself.

To go back by hand, enter an older commit in `rollback_to`, or run:

```bash
python3 -m infra.release rollback COMMIT
```

A rollback does not undo database migrations, so each migration must also work with the version before it.

### Remove it from AWS

```bash
npx aws-cdk@2 destroy RecruitingMcpApp RecruitingMcpMigrations RecruitingMcpData RecruitingMcpNetwork RecruitingMcpImages
```

CloudFront can hold on to the network for a while. If that part fails, wait 15 minutes and run the command again. Then check that nothing is left. None of these should list anything from this project:

```bash
export AWS_REGION=ap-southeast-2
aws cloudformation describe-stacks --query "Stacks[?starts_with(StackName, 'RecruitingMcp')].StackName"
aws rds describe-db-instances --query "DBInstances[].DBInstanceIdentifier"
aws rds describe-db-snapshots --query "DBSnapshots[].DBSnapshotIdentifier"
aws rds describe-db-instance-automated-backups --query "DBInstanceAutomatedBackups[].DBInstanceIdentifier"
aws ec2 describe-nat-gateways --filter Name=state,Values=available,pending --query "NatGateways[].NatGatewayId"
aws ec2 describe-addresses --query "Addresses[].PublicIp"
aws elbv2 describe-load-balancers --query "LoadBalancers[].LoadBalancerName"
```

The first one should still list `RecruitingMcpCognito`. Your local setup uses it.

## Tests and evals

```bash
uv run --group infra pytest          # free; needs Postgres and Node.js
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
- **Traces hold no content by default.** Only an approved list of fields is sent, never messages or names. Locally, `TRACE_CONTENT=true` adds masked messages. Masking can miss a name typed before any lookup, or notes the model repeats, so AWS never gets this setting.
- **No audit record, no write.** If the approval cannot be recorded, nothing is sent.
- **A custom MCP adapter.** `langchain-mcp-adapters` 0.3.2 needs MCP SDK 1.x, and this project uses 2.x.

## Known limits

- Every company shares one Slack channel and one sheet. A real product needs one per company.
- Sign-ins and rate limits are kept in memory. Restarting the web app signs everyone out, and two copies of a service would count separately.
- On AWS, traffic is encrypted up to CloudFront and to the database, but is plain HTTP between the services inside the private network.
- There is one copy of everything and one NAT gateway, so a problem in one AWS zone can stop the app.
- Whoever may run the Deploy workflow has a lot of power in the AWS account, because CloudFormation makes the changes with the CDK's own role. The `production` environment's reviewer is what protects it.
- The same candidate can be added to the sheet twice, by two separate requests.
- The agent and the MCP server share one signing key, so someone who broke into either could sign approvals.
- A malicious instruction in a candidate's notes could still fool the model. It cannot write without approval, but it could give a wrong answer.
