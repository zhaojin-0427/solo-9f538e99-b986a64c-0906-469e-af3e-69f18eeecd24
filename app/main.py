"""FastAPI 应用入口。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import services
from app.database import init_db
from app.routes import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="舞监发令服务",
    version="1.0.0",
    description=(
        "剧场合排舞监发令服务：每条提示列出各岗位口令与须先就绪的前置岗位，"
        "岗位凭稿号报就绪、前置齐备才受理；未发令可改稿，改版后受影响岗位须重报；"
        "有循环等待直接退回；现行稿全员就绪才发令，每条提示只发一次并留档。\n\n"
        "数据持久化于 SQLite，可在本页 /docs 直接演示完整流程。"
    ),
    lifespan=lifespan,
)


@app.exception_handler(services.DomainError)
async def domain_error_handler(request: Request, exc: services.DomainError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.get("/health", tags=["系统"], summary="健康检查")
def health() -> dict:
    return {"status": "ok"}


app.include_router(router)
