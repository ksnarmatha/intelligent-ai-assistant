# Intelligent AI Assistant
A Gemini-powered AI Assistant API built with Python, FastAPI, PostgreSQL, and Docker.

## Features

- Generate AI responses using the Google Gemini API.
- Store conversations in PostgreSQL.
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
|   |-- database.py
|   |-- main.py
|   |-- models.py
|   `-- schemas.py
|-- tests/
|   |-- test_api.py
|   `-- test_schemas.py
|-- .dockerignore
|-- .gitignore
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
```
Never commit `.env` or share its secret values. It is excluded by `.gitignore` and `.dockerignore`.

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

### 3. Create the database table
The PostgreSQL database and user are initialized automatically by the PostgreSQL container.

The API container can start before the application table exists because its health check only verifies that the API is responding.

Before using the `/ask` or `/conversations` endpoints, create the `conversations` table manually using the command below. Database migrations are not currently configured.

Run the following in PowerShell:

```
$dbUser = (Get-Content .env | Where-Object { $_ -match '^DB_USER=' } | Select-Object -First 1) -replace '^DB_USER=', ''
$dbName = (Get-Content .env | Where-Object { $_ -match '^DB_NAME=' } | Select-Object -First 1) -replace '^DB_NAME=', ''

docker compose exec db psql -U "$dbUser" -d "$dbName" -c "CREATE TABLE conversations (id SERIAL PRIMARY KEY, question TEXT NOT NULL, answer TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"
```
Run this only once when setting up a fresh database.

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

Create the application role and database, then create the `conversations` table according to the SQLAlchemy model in `app/models.py`.

Configure `.env` with the appropriate local PostgreSQL credentials. Use `DB_HOST=localhost`.

### 5. Run the application

```
python -m uvicorn app.main:app --reload
```
Open [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## API Endpoints

Method | Endpoint | Description

`GET` | `/` | Check whether the API is running.

`POST` | `/ask` | Generate an AI response and save the conversation.

`GET` | `/conversations?skip=0&limit=10` | List conversations with pagination.

`GET` | `/conversations/{conversation_id}` | Retrieve a conversation by ID.

`DELETE` | `/conversations/{conversation_id}` | Delete a conversation by ID.
The `/ask` endpoint accepts a JSON body:

```
{
  "question": "What is machine learning?"
}
```
Questions are trimmed, must not be empty, and may contain at most 4,000 characters.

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
The tests mock external Gemini and database operations. They do not require live service credentials.

```
python -m unittest discover -s tests -v
```

## Security

- Keep Gemini API keys and database credentials in environment variables.
- Never commit `.env` or other secrets.
- `.dockerignore` prevents local secrets and development files from entering the Docker build context.
- The application runs as a non-root user inside its container.
- API error responses avoid exposing internal exception details.
