import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import NoReturn

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from google import genai
from google.genai import types
from google.genai.errors import APIError as GeminiAPIError
from httpx import TimeoutException, TransportError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.context import (
    MAX_HISTORY_TURNS,
    MODEL_NAME,
    SYSTEM_INSTRUCTION,
    ContextWindowExceeded,
    ConversationTurn,
    PromptTokenCountError,
    build_conversation_prompt,
)
from app.database import get_db
from app.models import Conversation, User
from app.rate_limit import (
    RateLimitService,
    get_rate_limit_service,
    get_rate_limited_conversation_user,
    get_rate_limited_current_user,
    initialize_rate_limit_service,
)
from app.schemas import (
    AskResponse,
    ConversationResponse,
    ErrorResponse,
    QuestionRequest,
    TokenResponse,
    UserCreate,
    UserLogin,
    UserResponse,
    ValidationIssue,
)
from app.security import (
    create_access_token,
    hash_password,
    verify_password,
)

# Logging configuration
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if os.getenv("VERCEL") == "1":
        initialize_rate_limit_service()
    yield


# Initialize FastAPI application
app = FastAPI(
    title="Intelligent AI Assistant",
    description="A Gemini-powered AI assistant API",
    version="1.0.0",
    lifespan=lifespan,
)


# Standardized error response
def error_response(
    status_code: int,
    code: str,
    message: str,
    details: list[ValidationIssue] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:

    payload = ErrorResponse(
        error={"code": code, "message": message, "details": details}
    )

    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(exclude_none=True),
        headers=headers,
    )


# HTTP error code mapping
def http_error_code(status_code: int) -> str:
    return {
        400: "bad_request",
        401: "unauthorized",
        403: "forbidden",
        413: "payload_too_large",
        404: "not_found",
        409: "conflict",
        422: "validation_error",
        429: "too_many_requests",
        500: "internal_error",
        502: "bad_gateway",
        503: "service_unavailable",
        504: "gateway_timeout",
    }.get(status_code, "http_error")


# HTTP error message
def http_error_message(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "Request failed."


# Request validation exception handler
@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:

    details = [
        ValidationIssue(
            field=[str(part) for part in error["loc"]],
            type=error["type"],
            message=error["msg"],
        )
        for error in exc.errors()
    ]

    return error_response(
        status_code=422,
        code="validation_error",
        message="Request validation failed.",
        details=details,
    )


# HTTP exception handler
@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:

    message = (
        exc.detail
        if isinstance(exc.detail, str)
        else http_error_message(exc.status_code)
    )

    return error_response(
        status_code=exc.status_code,
        code=http_error_code(exc.status_code),
        message=message,
        headers=exc.headers,
    )


# Global SQLAlchemy exception handler
@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(
    request: Request, exc: SQLAlchemyError
) -> JSONResponse:

    logger.error("Unhandled database error (%s)", type(exc).__name__)

    if isinstance(exc, IntegrityError):
        return error_response(
            status_code=409,
            code="database_conflict",
            message="Database rejected the requested change.",
        )

    if isinstance(exc, OperationalError):
        return error_response(
            status_code=503,
            code="database_unavailable",
            message="Database is temporarily unavailable.",
        )

    return error_response(
        status_code=500,
        code="database_error",
        message="Unable to complete the database operation.",
    )


# Global unexpected exception handler
@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:

    logger.error("Unhandled application error (%s)", type(exc).__name__)

    return error_response(
        status_code=500, code="internal_error", message="An unexpected error occurred."
    )


# Initialize Gemini API
api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    raise ValueError("GEMINI_API_KEY environment variable is required")

client = genai.Client(
    api_key=api_key,
    http_options=types.HttpOptions(timeout=30_000),
)


# Database error handling
def raise_database_http_exception(db: Session, error: SQLAlchemyError) -> NoReturn:

    db.rollback()

    logger.error("Database operation failed (%s)", type(error).__name__)

    if isinstance(error, IntegrityError):
        raise HTTPException(
            status_code=409, detail="Database rejected the requested change."
        ) from error

    if isinstance(error, OperationalError):
        raise HTTPException(
            status_code=503, detail="Database is temporarily unavailable."
        ) from error

    raise HTTPException(
        status_code=500, detail="Unable to complete the database operation."
    ) from error


# Home endpoint
@app.get("/")
def home():
    return {"message": "Intelligent AI Assistant is running successfully!"}


@app.get("/health")
def health_check(db: Session = Depends(get_db)):  # noqa: B008
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


# User registration
@app.post("/auth/register", status_code=201, response_model=UserResponse)
def register_user(
    request: UserCreate,
    http_request: Request,
    db: Session = Depends(get_db),  # noqa: B008
    rate_limits: RateLimitService = Depends(get_rate_limit_service),  # noqa: B008
):
    rate_limits.check_registration(http_request)
    try:
        existing_user = db.query(User).filter(User.email == request.email).first()
        if existing_user is not None:
            raise HTTPException(status_code=409, detail="Email is already registered.")

        user = User(
            email=str(request.email),
            hashed_password=hash_password(request.password),
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user

    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Email is already registered."
        ) from error

    except SQLAlchemyError as error:
        raise_database_http_exception(db, error)


# User login
@app.post("/auth/login", response_model=TokenResponse)
def login_user(
    request: UserLogin,
    http_request: Request,
    db: Session = Depends(get_db),  # noqa: B008
    rate_limits: RateLimitService = Depends(get_rate_limit_service),  # noqa: B008
):
    rate_limits.check_login(http_request, str(request.email))
    user = db.query(User).filter(User.email == request.email).first()
    if (
        user is None
        or not verify_password(request.password, user.hashed_password)
        or not user.is_active
    ):
        rate_limits.record_login_failure(
            http_request,
            str(request.email),
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    rate_limits.reset_login_failures(str(request.email))
    return TokenResponse(access_token=create_access_token({"sub": str(user.id)}))


# Ask AI endpoint
@app.post("/ask", response_model=AskResponse)
def ask_ai(
    request: QuestionRequest,
    current_user: User = Depends(get_rate_limited_current_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
):
    conversation_root = None
    history: list[ConversationTurn] = []

    if request.conversation_id is not None:
        try:
            conversation_root = (
                db.query(Conversation)
                .filter(
                    Conversation.id == request.conversation_id,
                    Conversation.conversation_id == request.conversation_id,
                    Conversation.user_id == current_user.id,
                )
                .first()
            )
            if conversation_root is None:
                raise HTTPException(status_code=404, detail="Conversation not found")

            previous_turns = (
                db.query(Conversation)
                .filter(
                    Conversation.conversation_id == request.conversation_id,
                    Conversation.user_id == current_user.id,
                )
                .order_by(Conversation.id.desc())
                .limit(MAX_HISTORY_TURNS)
                .all()
            )
            history = [
                ConversationTurn(question=turn.question, answer=turn.answer)
                for turn in reversed(previous_turns)
            ]
        except HTTPException:
            raise
        except SQLAlchemyError as error:
            raise_database_http_exception(db, error)

    try:
        try:
            prompt = build_conversation_prompt(
                history,
                request.question,
                client.models.count_tokens,
            )
        except GeminiAPIError as e:
            logger.warning("Gemini token counting returned status %s", e.code)
            if e.code in (408, 504):
                raise HTTPException(
                    status_code=504, detail="Gemini request timed out."
                ) from e
            if e.code == 429:
                raise HTTPException(
                    status_code=429,
                    detail="Gemini API rate limit exceeded. Please try again later.",
                ) from e
            raise HTTPException(
                status_code=502, detail="Unable to prepare the AI request."
            ) from e
        except TimeoutException as e:
            raise HTTPException(
                status_code=504, detail="Gemini request timed out."
            ) from e
        except TransportError as e:
            raise HTTPException(
                status_code=503,
                detail="Gemini service is temporarily unavailable.",
            ) from e
        except ContextWindowExceeded as e:
            raise HTTPException(status_code=413, detail=str(e)) from e
        except PromptTokenCountError as e:
            logger.error("Gemini returned an invalid prompt token count")
            raise HTTPException(
                status_code=502, detail="Unable to prepare the AI request."
            ) from e
        except Exception as e:
            logger.error("Prompt preparation failed (%s)", type(e).__name__)
            raise HTTPException(
                status_code=502, detail="Unable to prepare the AI request."
            ) from e

        if history and prompt.included_history_turns < len(history):
            dropped = len(history) - prompt.included_history_turns
            logger.info("Excluded %s older turns from AI prompt", dropped)

        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=prompt.contents,
            config={"system_instruction": SYSTEM_INSTRUCTION},
        )

        answer = getattr(response, "text", None)

        if not isinstance(answer, str) or not answer.strip():
            raise HTTPException(
                status_code=502, detail="Gemini returned an empty response."
            )

    except HTTPException:
        raise

    except GeminiAPIError as e:
        logger.warning("Gemini API returned status %s", e.code)

        if e.code in (408, 504):
            status_code = 504
            detail = "Gemini request timed out."

        elif e.code == 429:
            status_code = 429
            detail = "Gemini API rate limit exceeded. Please try again later."

        else:
            status_code = 502
            detail = "Unable to generate AI response."

        raise HTTPException(status_code=status_code, detail=detail) from e

    except TimeoutException as e:
        logger.warning("Gemini request timed out")

        raise HTTPException(status_code=504, detail="Gemini request timed out.") from e

    except TransportError as e:
        logger.warning("Gemini transport failed (%s)", type(e).__name__)

        raise HTTPException(
            status_code=503, detail="Gemini service is temporarily unavailable."
        ) from e

    except Exception as e:
        logger.error("Unexpected Gemini failure (%s)", type(e).__name__)

        raise HTTPException(
            status_code=500, detail="Unable to generate AI response."
        ) from e

    # Save conversation in PostgreSQL
    try:
        conversation = Conversation(
            question=request.question,
            answer=answer.strip(),
            user_id=current_user.id,
            conversation_id=(
                conversation_root.id if conversation_root is not None else None
            ),
        )

        db.add(conversation)
        db.flush()
        if conversation_root is None:
            conversation.conversation_id = conversation.id
        db.commit()
        db.refresh(conversation)

        return {
            "id": conversation.id,
            "conversation_id": conversation.conversation_id,
            "question": conversation.question,
            "answer": conversation.answer,
            "created_at": conversation.created_at,
        }

    except SQLAlchemyError as e:
        raise_database_http_exception(db, e)


# Get all conversations with pagination
@app.get("/conversations")
def get_conversations(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=10, ge=1, le=100),
    current_user: User = Depends(get_rate_limited_conversation_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[ConversationResponse]:

    try:
        conversations = (
            db.query(Conversation)
            .filter(
                Conversation.user_id == current_user.id,
                Conversation.id == Conversation.conversation_id,
            )
            .order_by(Conversation.created_at.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

    except SQLAlchemyError as e:
        raise_database_http_exception(db, e)

    return conversations


# Get conversation by ID
@app.get(
    "/conversations/{conversation_id}",
    response_model=ConversationResponse,
)
def get_conversation(
    conversation_id: int,
    current_user: User = Depends(get_rate_limited_conversation_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
):

    try:
        conversation = (
            db.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.conversation_id == conversation_id,
                Conversation.user_id == current_user.id,
            )
            .first()
        )

    except SQLAlchemyError as e:
        raise_database_http_exception(db, e)

    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    return conversation


# Get all turns in a conversation
@app.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[ConversationResponse],
)
def get_conversation_messages(
    conversation_id: int,
    current_user: User = Depends(get_rate_limited_conversation_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> list[Conversation]:
    try:
        conversation_root = (
            db.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.conversation_id == conversation_id,
                Conversation.user_id == current_user.id,
            )
            .first()
        )
        if conversation_root is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        return (
            db.query(Conversation)
            .filter(
                Conversation.conversation_id == conversation_id,
                Conversation.user_id == current_user.id,
            )
            .order_by(Conversation.id.asc())
            .all()
        )
    except HTTPException:
        raise
    except SQLAlchemyError as error:
        raise_database_http_exception(db, error)


# Delete conversation by ID
@app.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: int,
    current_user: User = Depends(get_rate_limited_conversation_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
):

    try:
        conversation = (
            db.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.conversation_id == conversation_id,
                Conversation.user_id == current_user.id,
            )
            .first()
        )

        if conversation is None:
            raise HTTPException(status_code=404, detail="Conversation not found")

        db.query(Conversation).filter(
            Conversation.conversation_id == conversation_id,
            Conversation.user_id == current_user.id,
            Conversation.id != conversation_id,
        ).delete(synchronize_session=False)
        db.delete(conversation)
        db.commit()

    except SQLAlchemyError as e:
        raise_database_http_exception(db, e)

    return {"message": "Conversation deleted successfully", "id": conversation_id}
