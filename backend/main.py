import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from models import PlanRequest, PlanResult
from planner import generate_plan
from providers import Providers, request_providers
from revisions import (
    ExpiredRevision,
    InvalidRevision,
    RevisionRequest,
    add_revision_token,
    merge,
    restore,
    revise_plan,
)


logger = logging.getLogger(__name__)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def field_errors(error, *, prefix: str = "") -> dict[str, str]:
    fields = {}
    for problem in error.errors():
        path = problem["loc"]
        if path and path[0] == "body":
            path = path[1:]
        field = ".".join(str(part) for part in path) or "_request"
        if problem["type"] == "json_invalid":
            field = "_request"
        fields.setdefault(prefix + field, problem["msg"].removeprefix("Value error, "))
    return fields


def invalid_input(fields: dict[str, str]) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "status": "invalid_input",
            "message": "Check the highlighted inputs and try again.",
            "field_errors": fields,
            "trace": [],
        },
    )


@app.exception_handler(RequestValidationError)
async def invalid_plan(_request: Request, error: RequestValidationError) -> JSONResponse:
    return invalid_input(field_errors(error))


@app.exception_handler(Exception)
async def unexpected_error(_request: Request, error: Exception) -> JSONResponse:
    logger.error("Planner request failed (%s)", type(error).__name__)
    return JSONResponse(
        status_code=500,
        content={
            "status": "server_error",
            "message": "Something went wrong while planning your Saturday. Please try again.",
            "trace": [],
        },
    )


@app.post("/api/plan", response_model=PlanResult, response_model_exclude_none=True)
async def plan(request: PlanRequest, providers: Annotated[Providers, Depends(request_providers)]) -> PlanResult:
    return add_revision_token(await generate_plan(request, providers), request)


@app.post("/api/plan/revise", response_model=PlanResult, response_model_exclude_none=True)
async def revise(
    request: RevisionRequest, providers: Annotated[Providers, Depends(request_providers)]
) -> PlanResult | JSONResponse:
    try:
        context = restore(request.revision_token)
    except InvalidRevision:
        return invalid_input({"revision_token": "This revision token is invalid. Generate a fresh plan."})
    except ExpiredRevision:
        return JSONResponse(
            status_code=410,
            content={
                "status": "revision_expired",
                "message": "Your revision window expired. Generate a fresh plan from your current inputs.",
                "trace": [],
            },
        )
    try:
        revised = merge(context, request.changes)
    except ValidationError as error:
        return invalid_input(field_errors(error, prefix="changes."))
    if revised == context.request:
        return invalid_input({"changes": "Change the budget or time before revising the plan."})
    return add_revision_token(await revise_plan(revised, context, providers), revised, previous=context)
