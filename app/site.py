"""站点级公开爬虫规则和仅管理员可用的 API 文档。"""
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.responses import FileResponse


def install_site_routes(app: FastAPI, require_owner):
    rules = Path(__file__).resolve().parents[1] / "robots.txt"

    @app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/robot.txt", methods=["GET", "HEAD"], include_in_schema=False)
    async def robots():
        return FileResponse(rules, media_type="text/plain")

    # 关闭 FastAPI 默认的匿名文档入口后，仍在原路径为管理员提供文档。
    docs = APIRouter(dependencies=[Depends(require_owner)], include_in_schema=False)

    @docs.api_route("/openapi.json", methods=["GET", "HEAD"])
    def schema():
        return app.openapi()

    @docs.api_route("/docs", methods=["GET", "HEAD"])
    async def swagger():
        return get_swagger_ui_html(
            openapi_url="/openapi.json", title=f"{app.title} - Swagger UI",
            swagger_favicon_url="/static/favicon.svg", oauth2_redirect_url="/docs/oauth2-redirect",
        )

    @docs.api_route("/docs/oauth2-redirect", methods=["GET", "HEAD"])
    async def oauth_redirect():
        return get_swagger_ui_oauth2_redirect_html()

    @docs.api_route("/redoc", methods=["GET", "HEAD"])
    async def redoc():
        return get_redoc_html(
            openapi_url="/openapi.json", title=f"{app.title} - ReDoc",
            redoc_favicon_url="/static/favicon.svg", with_google_fonts=False,
        )

    app.include_router(docs)
