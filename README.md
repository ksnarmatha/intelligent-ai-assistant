# Intelligent AI Assistant

A Gemini-powered AI Assistant API built with Python, FastAPI, and PostgreSQL.

## Features

- Generate AI responses using the Google Gemini API.
- Store conversations in PostgreSQL.
- List conversations with pagination.
- Retrieve a conversation by ID.
- Delete a conversation by ID.
- Validate requests and return structured error responses.
- Log application errors without exposing exception details in API responses.
- Run automated API and schema tests.

## Tech Stack

- Python 3.12
- FastAPI and Uvicorn
- Google Gemini API (`google-genai`)
- PostgreSQL
- SQLAlchemy and psycopg2
- Pydantic
- Git and GitHub

## Project Structure

```text
intelligent-ai-assistant/
|-- app/
|   |-- database.py
|   |-- main.py
|   |-- models.py
|   `-- schemas.py
|-- tests/
|   |-- test_api.py
|   `-- test_schemas.py
|-- .gitignore
|-- requirements.txt
`-- README.md
```

## Setup and Installation

1. Clone the repository and enter the project directory:

   ```powershell
   git clone https://github.com/ksnarmatha/intelligent-ai-assistant.git
   Set-Location intelligent-ai-assistant
   ```

2. Create and activate a virtual environment on Windows:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. Install dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

## Configuration

Create a `.env` file in the project root with your own Gemini and PostgreSQL credentials:

```dotenv
GEMINI_API_KEY=your_gemini_api_key
DB_USER=your_database_username
DB_PASSWORD=your_database_password
DB_HOST=localhost
DB_PORT=5432
DB_NAME=intelligent_ai_assistant
```

Never commit `.env` or share its secret values. It is excluded by `.gitignore`.

### PostgreSQL setup

Install and start PostgreSQL before running the API. The commands below use the PostgreSQL command-line client (`psql`) and create a local role, database, and table for a fresh setup. If you already have these, use your existing values in `.env` and skip the creation commands.

Connect as a PostgreSQL administrator:

```powershell
psql -U postgres -h localhost -p 5432
```

In the `psql` prompt, create an application role and set its password. `\password` prompts for the password without putting it in the command:

```sql
CREATE ROLE intelligent_ai_assistant LOGIN;
\password intelligent_ai_assistant
CREATE DATABASE intelligent_ai_assistant OWNER intelligent_ai_assistant;
\q
```

Connect to the new database as the application role (enter the password when prompted):

```powershell
psql -U intelligent_ai_assistant -h localhost -p 5432 -d intelligent_ai_assistant
```

Create the `conversations` table expected by `app/models.py`:

```sql
CREATE TABLE conversations (
    id SERIAL PRIMARY KEY,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
\q
```

Set `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, and `DB_NAME` in `.env` to match this setup. The application does not create the database/table or run migrations at startup; apply schema changes to PostgreSQL yourself.

## Run the Application

From the project root, with the virtual environment activated and `.env` configured:

```powershell
python -m uvicorn app.main:app --reload
```

Open the interactive API documentation at <http://127.0.0.1:8000/docs>.

## API Endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/` | Check that the API is running. |
| `POST` | `/ask` | Generate an AI response and save the conversation. |
| `GET` | `/conversations?skip=0&limit=10` | List conversations with pagination (`limit` from 1 to 100). |
| `GET` | `/conversations/{conversation_id}` | Retrieve a conversation by ID. |
| `DELETE` | `/conversations/{conversation_id}` | Delete a conversation by ID. |

The `/ask` endpoint accepts a JSON body such as:

```json
{
  "question": "What is machine learning?"
}
```

Questions are trimmed, must not be empty, and may contain at most 4,000 characters. Errors use a structured response; successful response shapes remain endpoint-specific.

Error responses have this shape:

```json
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

Validation errors return `422`, missing conversations return `404`, Gemini rate limits return `429`, upstream Gemini failures return `502`, database/service availability failures return `503`, and request timeouts return `504`.

## Run Tests

The tests mock external Gemini and database operations; they do not require live service credentials:

```powershell
python -m unittest discover -s tests -v
```

## Security

- Keep Gemini API keys and database credentials in environment variables.
- Do not commit `.env` or other secrets.
- API error responses avoid returning internal exception details.
