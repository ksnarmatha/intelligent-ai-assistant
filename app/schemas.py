from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints


class QuestionRequest(BaseModel):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ]


class ValidationIssue(BaseModel):
    field: list[str]
    type: str
    message: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: list[ValidationIssue] | None = None


class ErrorResponse(BaseModel):
    success: Literal[False] = False
    error: ErrorDetail
