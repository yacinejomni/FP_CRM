import logging

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from crm_core.audit.errors import AuditError
from crm_core.config import Settings, get_settings
from crm_core.events import bus
from crm_core.modules import load_modules

logger = logging.getLogger(__name__)


async def _audit_error(request: Request, exc: Exception) -> JSONResponse:
    # The flush failed, so the transaction is rolled back: say clearly that nothing was saved.
    logger.error(
        "Change refused by the audit log on %s %s: %s", request.method, request.url.path, exc
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "The change was not saved: it could not be recorded in the audit log."},
    )


def _operation_id(route: APIRoute) -> str:
    # Clean names for the generated Next.js client: contacts_list_contacts, auth_login...
    prefix = route.tags[0] if route.tags else "api"
    return f"{prefix}_{route.name}"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.check_runtime_safety()

    modules = load_modules(settings.enabled_modules_list)

    bus.clear()  # create_app may run several times (tests): avoid duplicate subscriptions
    for module in modules:
        if module.on_load:
            module.on_load()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
        generate_unique_id_function=_operation_id,
    )
    app.state.settings = settings
    app.state.modules = modules
    app.add_exception_handler(AuditError, _audit_error)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    api = APIRouter(prefix="/api")

    @api.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/modules", tags=["system"])
    def list_enabled_modules(request: Request) -> list[dict]:
        """Lets the frontend build its menu from what this deployment enables."""
        return [
            {"name": m.name, "label": m.label, "version": m.version, "is_core": m.is_core}
            for m in request.app.state.modules
        ]

    for module in modules:
        for router in module.routers:
            api.include_router(router)

    app.include_router(api)
    return app


app = create_app()
