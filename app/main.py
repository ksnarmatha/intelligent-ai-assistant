
import os
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from google import genai

from app.database import get_db
from app.models import Conversation


# Load environment variables
load_dotenv()


# Initialize FastAPI application
app = FastAPI(
    title="Intelligent AI Assistant",
    description="A Gemini-powered AI assistant API",
    version="1.0.0"
)


# Initialize Gemini API
api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    raise ValueError("Gemini API key not found in .env file")

client = genai.Client(api_key=api_key)


# Request schema
class QuestionRequest(BaseModel):
    question: str


# Home endpoint
@app.get("/")
def home():
    return {
        "message": "Intelligent AI Assistant is running successfully!"
    }


# Ask AI endpoint
@app.post("/ask")
def ask_ai(
    request: QuestionRequest,
    db: Session = Depends(get_db)
):
    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=request.question
        )

        answer = response.text

        if not answer:
            raise HTTPException(
                status_code=500,
                detail="Gemini returned an empty response."
            )

    except HTTPException:
        raise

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


# Get all conversations with pagination
@app.get("/conversations")
def get_conversations(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db)
):
    conversations = (
        db.query(Conversation)
        .order_by(Conversation.created_at.desc())
        .offset(skip)
        .limit(limit)
        .all()
    )

    return conversations


# Get conversation by ID
@app.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: int,
    db: Session = Depends(get_db)
):
    conversation = db.query(Conversation).filter(
        Conversation.id == conversation_id
    ).first()

    if conversation is None:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found"
        )

    return conversation


# Delete conversation by ID
@app.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: int,
    db: Session = Depends(get_db)
):
    conversation = db.query(Conversation).filter(
        Conversation.id == conversation_id
    ).first()

    if conversation is None:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found"
        )

    db.delete(conversation)
    db.commit()

    return {
        "message": "Conversation deleted successfully",
        "id": conversation_id
    }
