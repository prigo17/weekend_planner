import logging
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from models import PlanRequest, PlanResult
from planner import generate_plan
from providers import Providers, request_providers


logger = logging.getLogger(__name__)
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(RequestValidationError)
async def invalid_plan(_request: Request, error: RequestValidationError) -> JSONResponse:
    fields = {}
    for problem in error.errors():
        path = problem["loc"][1:]
        field = ".".join(str(part) for part in path) or "_request"
        if problem["type"] == "json_invalid":
            field = "_request"
        fields.setdefault(field, problem["msg"].removeprefix("Value error, "))
    return JSONResponse(
        status_code=400,
        content={
            "status": "invalid_input",
            "message": "Check the highlighted inputs and try again.",
            "field_errors": fields,
            "trace": [],
        },
    )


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
    return await generate_plan(request, providers)
