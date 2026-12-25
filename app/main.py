
import os
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from google import genai

load_dotenv()

app = FastAPI(
    title="Intelligent AI Assistant",
    description="A Gemini-powered AI assistant API",
    version="1.0.0"
)

api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    raise ValueError("Gemini API key not found in .env file")

client = genai.Client(api_key=api_key)


class QuestionRequest(BaseModel):
    question: str


@app.get("/")
def home():
    return {
        "message": "Intelligent AI Assistant is running successfully!"
    }


@app.post("/ask")
def ask_ai(request: QuestionRequest):
    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=request.question
        )

        return {
            "question": request.question,
            "answer": response.text
        }

    except Exception as e:
        print("GEMINI ERROR:", repr(e))
        raise HTTPException(
            status_code=500,
            detail="Unable to generate an AI response. Check your API configuration and try again."
        ) from e

