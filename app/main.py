
import os
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session
from google import genai

from app.database import get_db
from app.models import Conversation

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
def ask_ai(
    request: QuestionRequest,
    db: Session = Depends(get_db)
):
    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash",
            contents=request.question
        )

        answer = response.text

    except Exception as e:
        print("GEMINI ERROR:", repr(e))
        raise HTTPException(
            status_code=500,
            detail="Unable to generate AI response."
        )

    try:
        conversation = Conversation(
            question=request.question,
            answer=answer
        )

        db.add(conversation)
        db.commit()
        db.refresh(conversation)

        return {
            "id": conversation.id,
            "question": conversation.question,
            "answer": conversation.answer,
            "created_at": conversation.created_at
        }

    except Exception as e:
        db.rollback()
        print("DATABASE ERROR:", repr(e))
        raise HTTPException(
            status_code=500,
            detail="Unable to save conversation."
        )
