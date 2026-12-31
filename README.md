# Intelligent AI Assistant
A Gemini-powered AI Assistant API built with Python, FastAPI, PostgreSQL, and Docker.

## Features

- Generate AI responses using the Google Gemini API.
- Register users and authenticate protected API requests with JWT access tokens.
- Store conversations in PostgreSQL.
- Maintain persistent, conversation-scoped history for context-aware Gemini follow-ups.
- List conversations with pagination.
- Retrieve a conversation by ID.
- Delete a conversation by ID.
- Validate requests and return structured error responses.
- Log application errors without exposing exception details in API responses.
- Run automated API and schema tests.
- Containerized application and database using Docker Compose.
- Docker health checks configured in the Dockerfile for the API and in Docker Compose for PostgreSQL.

## Tech Stack

- Python 3.12
- FastAPI and Uvicorn
- Google Gemini API (`google-genai`)
- PostgreSQL 17
- SQLAlchemy and psycopg2
- Pydantic
- Docker and Docker Compose
- Git and GitHub

## Project Structure

```
intelligent-ai-assistant/
|-- app/
|   |-- context.py
|   |-- database.py
|   |-- main.py
|   |-- models.py
|   |-- rate_limit.py
|   |-- schemas.py
|   `-- security.py
|-- tests/
|   |-- test_api.py
|   |-- test_auth.py
|   |-- test_auth_integration.py
|   |-- test_context.py
|   |-- test_database_config.py
|   |-- test_migrations.py
|   |-- test_migrations_postgres.py
|   |-- test_rate_limit.py
|   `-- test_schemas.py
|-- migrations/
|   `-- versions/
|       |-- 0001_auth_user_ownership.py
|       |-- 0002_conversation_context.py
|       `-- 0003_normalize_users_email_constraint.py
|-- .dockerignore
|-- .env.example
|-- .github/workflows/ci.yml
|-- .gitignore
|-- alembic.ini
|-- compose.yaml
|-- Dockerfile
|-- requirements-dev.txt
|-- requirements.txt
|-- .python-version
`-- README.md
```

## Prerequisites

### For Docker Setup
- Docker Desktop with Docker Compose
- Google Gemini API key

### For Local Development
- Python 3.12
- PostgreSQL
- Google Gemini API key

## Configuration
Create a local `.env` file from the placeholders:

```
Copy-Item .env.example .env
```

For local Docker development, set `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, and `DB_NAME` in `.env`; Compose uses those values to initialize its PostgreSQL container. `DATABASE_URL` may be left blank locally. For cloud deployment, configure `DATABASE_URL` instead; it takes precedence over the local `DB_*` values.

The application requires `GEMINI_API_KEY` and `JWT_SECRET_KEY`. Generate a unique JWT key locally (for example, `python -c "import secrets; print(secrets.token_urlsafe(48))"`); do not use a placeholder as a real value. `JWT_ALGORITHM` must be `HS256`. The token lifetime uses `JWT_ACCESS_TOKEN_EXPIRE_MINUTES`; the older `ACCESS_TOKEN_EXPIRE_MINUTES` name remains supported.

Rate limiting uses the Upstash `upstash-ratelimit` Python SDK and requires
`UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` as Upstash credentials,
plus the separate `RATE_LIMIT_EMAIL_HMAC_SECRET`. The HMAC secret must contain
at least 32 UTF-8 bytes and is used to HMAC login account identifiers. Keep it
independent of both the Upstash Redis token and the JWT signing secret. Set all
three in local `.env` for development and in the deployment environment;
`.env.example` contains empty placeholders only. Missing or invalid rate-limit
configuration fails closed rather than silently bypassing rate limiting. On
Vercel, the app validates the configuration during startup; invalid or missing
configuration prevents startup. If Upstash cannot serve a limit check,
affected requests fail closed with a standardized `503` response.

Login protection uses the existing login IP `SlidingWindow` first, unchanged at
20 requests per 900 seconds. Failed account authentication is separately
limited to 20 failures per 900 seconds by a dedicated v2 Redis counter. A
successful login does not increment or reset the account-failure counter.
Unknown accounts, incorrect passwords, and inactive accounts count as failures.

Account-failure keys use
`intelligent-ai-assistant:rate-limit:login-account-failure-counter:v2` with an
HMAC-derived account identifier. Existing v1 account `SlidingWindow` keys are
not migrated or used by login authentication. Redis account-counter operations
fail closed with a generic `503` response.

Redis 6.0.1 or newer is required for the account-failure implementation.
Redis 7.4 is used for the real Redis integration-test example. Redis version
validation belongs in the integration tests, not application startup.

The context limits below have positive-integer defaults:

```
AI_CONTEXT_MAX_TURNS=8
AI_CONTEXT_MAX_TOKENS=6000
AI_CONTEXT_MAX_CHARS=18000
```
Never commit `.env` or other environment-specific secret files. `.gitignore` excludes `.env` and `.env.*` while allowing the placeholder-only `.env.example`; `.dockerignore` excludes local environment files from the build context.

## Run with Docker (Recommended)
Docker Compose runs the FastAPI application and PostgreSQL database as separate containers.

### 1. Build and start containers
From the project root:

```
docker compose up -d --build
```
The API waits for PostgreSQL to become healthy before starting.

### 2. Verify container status

```
docker compose ps
```
Both services should eventually report `healthy`.

### 3. Apply database migrations
After PostgreSQL is healthy, the API container applies Alembic migrations before starting Uvicorn. The migrations create the users table, add a nullable `user_id` foreign key, and add a self-referencing `conversation_id` to group turns. Existing conversation rows are preserved and assigned independent roots; unowned legacy conversations remain inaccessible to authenticated users.

To apply migrations manually from the project root (for example, during local development), run:

```
python -m alembic upgrade head
```
Migrations are versioned in `migrations/`; do not drop tables or the PostgreSQL volume to apply them.

### 4. Access the API

- API root: [http://localhost:8000/](http://localhost:8000/)
- Interactive API documentation: [http://localhost:8000/docs](http://localhost:8000/docs)

### 5. Stop containers

```
docker compose down
```
This stops and removes the containers but preserves PostgreSQL data in the named Docker volume.

**Warning:** The following command also deletes the database volume and its stored data:

```
docker compose down -v
```
Use it only when you intentionally want to reset the database.

## Run Locally Without Docker

### 1. Clone the repository

```
git clone https://github.com/ksnarmatha/intelligent-ai-assistant.git
Set-Location intelligent-ai-assistant
```

### 2. Create and activate a virtual environment

```
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 3. Install runtime dependencies

```
python -m pip install -r requirements.txt
```

For development and testing, also install the development dependencies:

```
python -m pip install -r requirements-dev.txt
```

### 4. Configure PostgreSQL
Install and start PostgreSQL separately.

Configure an existing application database and role. Set `.env` to the local PostgreSQL credentials, including `DB_HOST=localhost`, then apply the application schema:

```
python -m alembic upgrade head
```

### 5. Run the application

```
python -m uvicorn app.main:app --reload
```
Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Production deployment: Vercel + Neon

### Architecture

```
User -> Vercel Python Function (FastAPI) -> Neon PostgreSQL
                                       \-> Google Gemini API
GitHub -> GitHub Actions quality checks
       \-> Vercel Git integration (Preview and Production deployments)
```

The Vercel Python runtime discovers the existing `app/main.py` FastAPI instance named `app`; no separate API implementation, custom build command, or `vercel.json` is needed. `.python-version` pins the Vercel runtime to Python 3.12. Existing routes, Swagger UI (`/docs`), and the OpenAPI schema (`/openapi.json`) remain part of the same application.

### 1. Create and configure Neon

Create a Neon PostgreSQL project and database in your own Neon account. From **Connect**, copy the pooled connection string (hostname includes `-pooler`) and make sure it includes `sslmode=require`. Keep the connection string private. Neon recommends pooled URLs for serverless application requests and direct URLs for schema migrations.

### 2. Configure Vercel

1. Import this GitHub repository into Vercel and use the repository root as the project root. Keep the Python/FastAPI runtime auto-detection; do not add a `vercel.json` just to select a handler.
2. Before the first deployment, add the environment variables below in **Project Settings â†’ Environment Variables**. Set them for Production and for Preview/Development environments where you will test. Vercel's first deployment of a new project targets Production.
3. Use the pooled Neon URL for Vercel `DATABASE_URL`. Set `GEMINI_API_KEY`, generate a strong, unique `JWT_SECRET_KEY` outside Git, and configure a separate `RATE_LIMIT_EMAIL_HMAC_SECRET` with at least 32 UTF-8 bytes. Keep the HMAC secret independent of both the Upstash Redis token and JWT signing secret. Set `JWT_ALGORITHM` to `HS256`. Add the context limits and token expiry if you need values other than the defaults.
4. Select `main` as the production branch. Vercel Git integration creates Preview deployments for branch/PR updates and Production deployments from the configured production branch.

| Variable | Required | Production guidance |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Neon pooled PostgreSQL URL with TLS (`sslmode=require`). Never use the pooled URL for Alembic migrations. |
| `GEMINI_API_KEY` | Yes | Store as a Vercel environment variable; do not put it in GitHub workflow YAML. |
| `JWT_SECRET_KEY` | Yes | Strong, unique secret. Rotating it invalidates existing access tokens. |
| `UPSTASH_REDIS_REST_URL` | Yes | Upstash Redis REST URL; required for rate limiting. |
| `UPSTASH_REDIS_REST_TOKEN` | Yes | Upstash Redis REST token; used only to authenticate with Redis. |
| `RATE_LIMIT_EMAIL_HMAC_SECRET` | Yes | Separate secret with at least 32 UTF-8 bytes; used to HMAC login account identifiers. Keep it independent of the Upstash Redis token and JWT signing secret. |
| `JWT_ALGORITHM` | No | `HS256`; other algorithms are rejected. |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | No | Positive integer; defaults to `30`. |
| `AI_CONTEXT_MAX_TURNS` | No | Positive integer; defaults to `8`. |
| `AI_CONTEXT_MAX_TOKENS` | No | Positive integer; defaults to `6000`. |
| `AI_CONTEXT_MAX_CHARS` | No | Positive integer; defaults to `18000`. |

Do not configure production `DB_*` variables unless intentionally using the legacy local configuration format. The app does not run schema migrations during Vercel builds, cold starts, or requests.

### 3. Apply migrations manually and safely

Use the **direct** Neon connection URL for migrations (not the `-pooler` URL). Before changing an existing database, take a verified backup and check which schema revision it is on. From the repository root, set `DATABASE_URL` temporarily in your shell and run:

```powershell
$env:DATABASE_URL = "postgresql://<user>:<password>@<direct-neon-host>/<database>?sslmode=require"
python -m alembic current
python -m alembic upgrade head
python -m alembic current
```

The URL is a placeholder: substitute the private direct URL in your local shell; never paste credentials into source or commit them. After migration, configure the separate pooled URL as Vercel's runtime `DATABASE_URL`. Deploy only after confirming the migration completed successfully. These migrations are retained and are not run automatically in production. Docker Compose keeps its existing local-only startup migration behavior.

### 4. Verify deployment

After deployment, check the deployment URL:

- `GET /` confirms the API process responds.
- `GET /health` checks database readiness and returns `503` if the database is unavailable.
- `/docs` and `/openapi.json` load the existing API documentation.
- Register a test user, log in, then exercise a protected conversation route and a Gemini request. Use a disposable test account and do not include private data.
- Review Vercel runtime logs for failures; the API does not include exception details in responses or log Gemini exception messages.

Test a Preview deployment before merging a change into `main`. GitHub Actions CI and Vercel deployments are separate: a failed Actions workflow does **not** by itself guarantee Vercel will skip a deployment. Configure GitHub branch protection to require the CI status check before merging. If deployments must also be gated, separately configure Vercel's supported deployment checks/protection; do not assume Git integration automatically enforces an Actions result.

### Free-tier and runtime considerations

- Vercel Hobby currently documents a 300-second maximum duration for Python Functions using Fluid compute. This is a hard platform ceiling, not a latency guarantee; this app also applies a 30-second timeout to each Gemini SDK HTTP request.
- Serverless instances can cold-start or scale concurrently. The app uses SQLAlchemy `NullPool` on Vercel so request-scoped sessions close their underlying connections instead of leaving per-instance idle pools. Use Neon’s pooled `DATABASE_URL` for runtime traffic.
- Neon free-plan compute/storage/usage quotas and Vercel Hobby limits can change. Check each provider’s current plan and usage dashboards before launch; scale-to-zero can add latency to the first database request.
- GitHub Actions usage may also be subject to account/repository minutes limits. No paid service is required by these deployment instructions.

### Production security notes

- Never place secrets in this repository, workflow files, client-side code, or logs. `.env.example` contains placeholders only.
- Neon connection strings should require TLS. Use the direct URL only for deliberate migration/administrative work, and the pooled URL for application requests.
- JWT authentication has no insecure secret fallback; protect the signing key and rotate it deliberately.
- Rate limits are shared through Upstash across serverless instances: registration is limited to 5 requests/IP/hour; login to 20 requests/IP/15 minutes and 20 requests/account/15 minutes; authenticated `/ask` requests to 10 requests/user/minute and 100 requests/user/day; conversation endpoints (`GET /conversations`, `GET /conversations/{id}`, `GET /conversations/{id}/messages`, `DELETE /conversations/{id}`) are limited to 60 requests/user/minute. Login account identifiers are HMACed, and rate-limit keys do not contain raw email addresses.
- The Vercel deployment uses Vercel-managed `x-forwarded-for` only for client-IP limits. Missing or malformed production client-IP data fails closed; arbitrary forwarding headers are not trusted. If another proxy is introduced in front of Vercel, review its trusted-proxy configuration before relying on IP-based limits.
- Rate limiting fails closed: missing Upstash configuration prevents production startup, and Upstash request failures return `503` without executing the protected operation.
- CORS is not enabled because this repository contains no browser frontend or allowed-origin policy. If a separate browser frontend is introduced, add only its exact trusted origins; do not enable permissive wildcard origins by default.
- Database failures produce standardized error responses. `/health` is a database readiness probe; `/` remains a lightweight liveness check.
- Vercel runs one serverless FastAPI application; it does not provide persistent local storage. Conversation state remains in PostgreSQL.

## GitHub Actions CI

`.github/workflows/ci.yml` runs for pushes to `main` and pull requests targeting `main`. The `quality` job provisions PostgreSQL 17 for migration integration tests and Redis 7.4 for real Redis Lua integration tests. `REDIS_TEST_URL` points to the Redis service at `redis://localhost:6379/0`.

The job installs dependencies with Python 3.12 and pip caching, then runs `ruff check .`, `ruff format --check .`, and `python -m pytest -q`. It uses dummy test-only environment values and does not require production secrets.

GitHub Actions CI and Vercel deployments are separate; a failed Actions workflow does not by itself guarantee Vercel will skip a deployment. To make CI a merge gate, enable branch protection for `main` and require the `CI / quality` check before merging. If deployments must also be gated, separately configure Vercel's supported deployment checks/protection.

## API Endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/` | Check whether the API is running. |
| `GET` | `/health` | Check database readiness; returns HTTP `503` when the database is unavailable. |
| `POST` | `/auth/register` | Register a user account. |
| `POST` | `/auth/login` | Exchange email and password for a JWT access token. |
| `POST` | `/ask` | Generate an AI response and save the conversation. |
| `GET` | `/conversations?skip=0&limit=10` | List conversations with pagination. |
| `GET` | `/conversations/{conversation_id}` | Retrieve a conversation by ID. |
| `GET` | `/conversations/{conversation_id}/messages` | Retrieve the ordered turns in an owned conversation. |
| `DELETE` | `/conversations/{conversation_id}` | Delete a conversation by ID. |

The `/ask` and all `/conversations` endpoints require a valid bearer token. They only return or modify conversations owned by the authenticated user; access to another user's conversation returns `404`.

### Authentication architecture

Passwords are hashed with Argon2 and are never included in API responses. Login returns an HS256 JWT containing the user's numeric ID as a string in `sub` and an expiration in `exp`. Protected requests validate the signature and expiry, then load the active user from PostgreSQL before handling the request.

### Register and log in

Register with an email and a password between 8 and 128 characters:

```
POST /auth/register
Content-Type: application/json

{
  "email": "alice@example.com",
  "password": "a-strong-password"
}
```

Successful registration returns `201` with the public user fields only:

```json
{
  "id": 1,
  "email": "alice@example.com",
  "is_active": true
}
```

Log in with the same credentials:

```json
{
  "email": "alice@example.com",
  "password": "a-strong-password"
}
```

The response contains a signed JWT. Its `sub` claim is the user's ID as a string, and its `exp` claim enforces the configured expiration:

```json
{
  "access_token": "<JWT access token>",
  "token_type": "bearer"
}
```

Send the token as `Authorization: Bearer <access_token>` when calling `/ask` or `/conversations`. In Swagger UI at `/docs`, call `/auth/register` and `/auth/login`, select **Authorize**, and enter the returned access token to try the protected endpoints.

The `/ask` endpoint accepts a JSON body:

```
{
  "question": "What is machine learning?"
}
```
Questions are trimmed, must not be empty, and may contain at most 4,000 characters. To continue a conversation, include its `conversation_id` from the first `/ask` response:

```
{
  "question": "What are its types?",
  "conversation_id": 42
}
```

The `/ask` response includes both the turn `id` and stable `conversation_id`. Omit `conversation_id` to start a separate conversation. The API checks that the conversation root belongs to the authenticated user before loading its history.

### Milestone 6: context and persistent memory

Each `/ask` request is stored as one question/answer turn in PostgreSQL. The root turn's ID is the stable conversation ID; subsequent turns link to that root through the self-referencing `conversation_id` column. This keeps memory persistent across API restarts without in-process memory or another table.

For a follow-up, the API loads only that user's recent turns from the selected conversation. The prompt builder sends those as separate user/model messages and the latest question as a new user message. System instructions are passed separately from conversation content. These instructions establish the assistant's expected behavior, although they do not guarantee complete protection against prompt injection. The instructions tell Gemini to use relevant context, avoid inventing facts, and ask for clarification when references remain ambiguous.

History is first bounded by the configured turn count and character ceiling, then the Gemini SDK's `count_tokens` API measures conversation content only; the count request does not include `SYSTEM_INSTRUCTION`. The actual Gemini generation request still includes `SYSTEM_INSTRUCTION` separately, so its tokens are not included in the `AI_CONTEXT_MAX_TOKENS` limit. The builder drops the oldest complete turns until the counted conversation content fits that limit; the latest question is never silently truncated. A request that cannot fit returns `413`. Character count is only a preflight bound, not an asserted token estimate.

Example:

1. `POST /ask` with `{"question":"What is Machine Learning?"}`; save the returned `conversation_id`.
2. `POST /ask` with `{"question":"Explain its types.","conversation_id":42}`.
3. Continue passing the same ID for follow-ups. A request without an ID starts isolated history.

Use `GET /conversations/42/messages` to retrieve the stored, ordered turns. Requests to use a conversation owned by another user, or an unknown ID, return `404`.

## Error Handling

- Validation errors: `422`
- Missing conversations: `404`
- Gemini rate limits: `429`
- Upstream Gemini failures: `502`
- Database/service availability failures: `503`
- Request timeouts: `504`
Error responses use a structured format:

```
{
  "success": false,
  "error": {
    "code": "validation_error",
    "message": "Request validation failed.",
    "details": [
      {
        "field": ["body", "question"],
        "type": "string_too_short",
        "message": "String should have at least 1 character"
      }
    ]
  }
}
```

## Run Tests
Ordinary automated tests mock external Gemini calls and use isolated SQLite databases or mocked database dependencies. They do not require live service credentials or alter the application database.

```
python -m pytest -q
```

Real Redis login-failure integration tests require the official Redis Python
package and a dedicated disposable Redis database. Set `REDIS_TEST_URL` only
for this test module:

```powershell
docker run --rm -d --name login-failure-redis -p 6379:6379 redis:7.4
$env:REDIS_TEST_URL="redis://127.0.0.1:6379/15"
python -m pytest -v tests/test_login_failure_redis_integration.py
docker stop login-failure-redis
Remove-Item Env:REDIS_TEST_URL
```

PostgreSQL migration integration tests are separate from the ordinary test suite and require PostgreSQL 17. They run only when `MIGRATION_TEST_DATABASE_URL` is configured; otherwise, pytest skips them. The tests create and drop temporary schemas, so the configured database user must have permission to create and delete schemas.

**Use a dedicated disposable test database only. Never point `MIGRATION_TEST_DATABASE_URL` at the application database.** The integration tests are designed to clean up their temporary schemas, but the database must still be disposable and isolated from application data.

In PowerShell, set the variable to a placeholder URL for your dedicated PostgreSQL 17 test database, then run only these integration tests:

```powershell
$env:MIGRATION_TEST_DATABASE_URL = "postgresql+psycopg2://<username>:<password>@localhost:5432/<disposable_test_database>"
python -m pytest -v tests/test_migrations_postgres.py
```

Clear the variable afterwards:

```powershell
Remove-Item Env:MIGRATION_TEST_DATABASE_URL
```

## Security

- Keep Gemini API keys and database credentials in environment variables.
- Store JWT signing secrets only in local ignored environment files or the deployment provider's secret environment-variable store; use a strong, unique secret and rotate it deliberately.
- Passwords are stored as Argon2 hashes, and protected endpoints enforce user-specific conversation ownership.
- Never commit `.env`, `.env.local`, or other secrets.
- `.dockerignore` prevents local secrets and development files from entering the Docker build context.
- The application runs as a non-root user inside its container.
- API error responses avoid exposing internal exception details.
