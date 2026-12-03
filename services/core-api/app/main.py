from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.db import probe_db
from app.litellm import probe_litellm
from app.routers import costs, grounding, personas, projects, reports, simulations, workspaces

app = FastAPI(title="crowdlens-core-api")


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": "INTERNAL", "message": str(exc.detail)}},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Normalize 422 validation errors to 400 VALIDATION per api-surface.md
    errors = exc.errors()
    msg = "; ".join(f"{err.get('loc', [])}: {err.get('msg')}" for err in errors)
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={"error": {"code": "VALIDATION", "message": msg}},
    )


# Include resource routers
app.include_router(workspaces.router)
app.include_router(projects.router)
app.include_router(grounding.router)
app.include_router(reports.router)
app.include_router(costs.router)
app.include_router(personas.router)
app.include_router(simulations.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/v1/health")
async def api_health(response: Response) -> dict:
    db_ok = probe_db()
    litellm_ok = await probe_litellm()

    result = {
        "api": "ok",
        "db": "ok" if db_ok else "down",
        "litellm": "ok" if litellm_ok else "down",
    }

    if not db_ok or not litellm_ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return result
