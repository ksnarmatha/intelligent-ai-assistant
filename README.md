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
|   |-- security.py
|   `-- schemas.py
|-- tests/
|   |-- test_auth.py
|   |-- test_auth_integration.py
|   |-- test_context.py
|   |-- test_api.py
|   |-- test_migrations.py
|   `-- test_schemas.py
|-- migrations/
|   `-- versions/
|       |-- 0001_auth_user_ownership.py
|       |-- 0002_conversation_context.py
|       `-- 0003_normalize_users_email_constraint.py
|-- .dockerignore
|-- .gitignore
|-- alembic.ini
|-- compose.yaml
|-- Dockerfile
|-- requirements.txt
`-- README.md
```

## Prerequisites

### For Docker Setup
- Docker Desktop with Docker Compose
- Google Gemini API key

### For Local Development
- Python 3.12 or later
- PostgreSQL
- Google Gemini API key

## Configuration
Create a `.env` file in the project root:

```
GEMINI_API_KEY=your_gemini_api_key
DB_USER=your_database_username
DB_PASSWORD=your_database_password
DB_HOST=localhost
DB_PORT=5432
DB_NAME=intelligent_ai_assistant
JWT_SECRET_KEY=replace_with_a_generated_secret
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=30
AI_CONTEXT_MAX_TURNS=8
AI_CONTEXT_MAX_TOKENS=6000
AI_CONTEXT_MAX_CHARS=18000
```
Never commit `.env` or share its secret values. It is excluded by `.gitignore` and `.dockerignore`.
Generate a strong JWT key locally (for example, `python -c "import secrets; print(secrets.token_urlsafe(48))"`) and use the result for `JWT_SECRET_KEY`. Do not use the example placeholder as a real key.
The `AI_CONTEXT_*` settings bound the number of earlier turns, the Gemini-counted prompt tokens, and a pre-count character ceiling. Defaults are shown above.

# Run with Docker (Recommended)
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

### 3. Install dependencies

```
python -m pip install -r requirements.txt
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

## API Endpoints

Method | Endpoint | Description

`GET` | `/` | Check whether the API is running.

`POST` | `/auth/register` | Register a user account.

`POST` | `/auth/login` | Exchange email and password for a JWT access token.

`POST` | `/ask` | Generate an AI response and save the conversation.

`GET` | `/conversations?skip=0&limit=10` | List conversations with pagination.

`GET` | `/conversations/{conversation_id}` | Retrieve a conversation by ID.

`GET` | `/conversations/{conversation_id}/messages` | Retrieve the ordered turns in an owned conversation.

`DELETE` | `/conversations/{conversation_id}` | Delete a conversation by ID.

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

History is first bounded by the configured turn count and character ceiling, then the Gemini SDK's `count_tokens` API measures the prompt (including system instructions). The builder drops the oldest complete turns until the prompt fits `AI_CONTEXT_MAX_TOKENS`; the latest question is never silently truncated. A request that cannot fit returns `413`. Character count is only a preflight bound, not an asserted token estimate.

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
The tests mock external Gemini calls and use isolated SQLite/mocked databases. They do not require live service credentials or alter the application database.

```
python -m unittest discover -s tests -v
```

## Security

- Keep Gemini API keys and database credentials in environment variables.
- Store JWT signing secrets only in `.env`; use a strong, unique secret and rotate it deliberately.
- Passwords are stored as Argon2 hashes, and protected endpoints enforce user-specific conversation ownership.
- Never commit `.env` or other secrets.
- `.dockerignore` prevents local secrets and development files from entering the Docker build context.
- The application runs as a non-root user inside its container.
- API error responses avoid exposing internal exception details.
