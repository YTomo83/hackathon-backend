"""FastAPIの起動設定と疎通確認API。"""

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from firebase_admin import delete_app, initialize_app
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .application.users import RegisterUser
from .database import create_db_engine
from .infrastructure.firebase_identity import FirebaseIdentityVerifier
from .infrastructure.mysql_users import MySQLUserRepository
from .presentation.users import router as users_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 接続プールは起動時に1つ作り、終了時に閉じる。
    app.state.db = create_db_engine()
    app.state.register_user = None
    firebase_app = None
    try:
        project_id = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
        if project_id:
            firebase_app = initialize_app(options={"projectId": project_id, "httpTimeout": 10})
            app.state.register_user = RegisterUser(
                FirebaseIdentityVerifier(firebase_app), MySQLUserRepository(app.state.db)
            )
        yield
    finally:
        if firebase_app is not None:
            delete_app(firebase_app)
        await app.state.db.dispose()


app = FastAPI(lifespan=lifespan)
app.include_router(users_router)

# ローカルとVercelのReact画面から、Bearer認証付きのAPIを呼び出せるようにする。
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "https://hackathon-frontend-brown.vercel.app",
    ],
    allow_credentials=False,
    allow_methods=["GET", "PUT"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, error: SQLAlchemyError):
    # DBの内部情報やパスワードを利用者へ返さない。
    return JSONResponse(status_code=503, content={"detail": "Database operation failed"})


class Message(BaseModel):
    # 前後の空白を除き、空文字や長すぎる入力を拒否する。
    model_config = ConfigDict(str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=200)


@app.get("/hello")
def hello():
    # API自体の稼働確認。この処理ではDBへ問い合わせない。
    return {"message": "Hello World!"}


@app.post("/connection-tests", status_code=201)
async def save_message(body: Message, request: Request):
    # begin()は正常終了時に保存を確定し、失敗時には取り消す。
    async with request.app.state.db.begin() as connection:
        # 入力はSQLに連結せず、パラメーターで渡す。
        result = await connection.execute(
            text("INSERT INTO connection_tests (message) VALUES (:message)"),
            {"message": body.message},
        )
        # 自動採番されたIDで、保存した行を読み直す。
        saved = await connection.execute(
            text("SELECT id, message, created_at FROM connection_tests WHERE id = :id"),
            {"id": result.lastrowid},
        )
        row = dict(saved.mappings().one())
    return row


@app.get("/connection-tests")
async def get_messages(request: Request):
    # 無制限に取得しないよう、新しい順に100件まで返す。
    async with request.app.state.db.connect() as connection:
        result = await connection.execute(text(
            "SELECT id, message, created_at FROM connection_tests ORDER BY id DESC LIMIT 100"
        ))
        return [dict(row) for row in result.mappings()]
