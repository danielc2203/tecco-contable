from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DataError
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import (
    servicios,
    web,
    web_automatizacion,
    web_contabilidad,
    web_emision,
    web_impuestos,
    web_nomina,
    web_nomina_electronica,
    web_productos,
)
from app.config import config


def crear_app() -> FastAPI:
    cfg = config()
    app = FastAPI(title="TECCO Contable", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=cfg.secret_key,
        session_cookie="tecco_sesion",
        max_age=8 * 60 * 60,
        same_site="lax",
        https_only=cfg.cookie_segura,
    )
    app.mount("/static", StaticFiles(directory="app/static"), name="static")
    app.include_router(web.router)
    app.include_router(web_automatizacion.router)
    app.include_router(web_emision.router)
    app.include_router(web_contabilidad.router)
    app.include_router(web_nomina.router)
    app.include_router(web_nomina_electronica.router)
    app.include_router(web_impuestos.router)
    app.include_router(web_productos.router)

    @app.middleware("http")
    async def cabeceras(request: Request, siguiente):
        respuesta = await siguiente(request)
        respuesta.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'"
        )
        respuesta.headers["X-Content-Type-Options"] = "nosniff"
        respuesta.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static"):
            respuesta.headers["Cache-Control"] = "no-store"
        return respuesta

    def mensaje(request: Request, estado: int, titulo: str, detalle: str):
        return web.pagina(request, "mensaje.html", estado=estado, titulo=titulo, detalle=detalle)

    @app.exception_handler(web.RequiereIngreso)
    def _(request: Request, exc):
        request.session.clear()
        return RedirectResponse("/ingresar", status_code=303)

    @app.exception_handler(web.RequiereCambioClave)
    def _(request: Request, exc):
        return RedirectResponse("/clave", status_code=303)

    @app.exception_handler(web.RequiereSegundoPaso)
    def _(request: Request, exc):
        return RedirectResponse("/segundo-paso", status_code=303)

    @app.exception_handler(web.TokenInvalido)
    def _(request: Request, exc):
        return mensaje(
            request, 403, "El formulario venció", "Vuelve a la página anterior y recárgala."
        )

    @app.exception_handler(servicios.SinPermiso)
    def _(request: Request, exc):
        return mensaje(
            request, 403, "Tu rol no permite esta acción", "Pídele acceso a quien administra."
        )

    @app.exception_handler(servicios.NoExiste)
    def _(request: Request, exc):
        return mensaje(request, 404, "No encontrado", "Ese registro no existe en esta empresa.")

    @app.exception_handler(servicios.ErrorNegocio)
    def _(request: Request, exc):
        return mensaje(request, 422, "Datos no válidos", str(exc) or "Revisa el formulario.")

    # DataError: un número o un carácter que PostgreSQL no admite.
    @app.exception_handler(DataError)
    @app.exception_handler(RequestValidationError)
    def _(request: Request, exc):
        return mensaje(request, 422, "Datos no válidos", "Revisa el formulario e intenta de nuevo.")

    @app.exception_handler(HTTPException)
    def _(request: Request, exc: HTTPException):
        return mensaje(
            request, exc.status_code, "No encontrado" if exc.status_code == 404 else "Error",
            "Revisa la dirección.",
        )  # fmt: skip

    return app
