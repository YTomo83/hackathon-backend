"""FastAPIアプリ、ルーター、CORS、疎通確認APIの設定。"""

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from .lifespan import lifespan
from .presentation.account_items import router as account_items_router
from .presentation.cart import router as cart_router
from .presentation.catalog import router as catalog_router
from .presentation.chat import router as chat_router
from .presentation.follows import router as follows_router
from .presentation.listing_descriptions import router as listing_descriptions_router
from .presentation.public_profiles import router as public_profiles_router
from .presentation.purchases import router as purchases_router
from .presentation.recommendations import router as recommendations_router
from .presentation.users import router as users_router


app = FastAPI(lifespan=lifespan)
# ルーターは HTTP メソッドとパスを処理関数に結び付ける。
app.include_router(users_router)
app.include_router(public_profiles_router)
app.include_router(account_items_router)
app.include_router(cart_router)
app.include_router(catalog_router)
app.include_router(chat_router)
app.include_router(follows_router)
app.include_router(listing_descriptions_router)
app.include_router(purchases_router)
app.include_router(recommendations_router)

# CORS は、React の画面と API のオリジン（通信方式・ホスト・ポート）が異なるときの通信許可を設定する。
app.add_middleware(
    CORSMiddleware,
    # ブラウザからアクセスできる画面のオリジンを指定する。上はローカル、下は Vercel の公開画面。
    allow_origins=[
        "http://localhost:5173",
        "https://hackathon-frontend-brown.vercel.app",
    ],
    # Cookie などの認証情報を伴う別オリジン通信を許可しない。
    allow_credentials=False,
    # カートの追加と削除では PUT と DELETE を使う。
    allow_methods=["GET", "PUT", "POST", "PATCH", "DELETE"],
    # Authorization で Firebase の ID トークンを、Content-Type で送信データの形式を伝える。
    allow_headers=["Authorization", "Content-Type"],
)


# 個別の処理で扱われなかった SQLAlchemy の例外が FastAPI まで届いたときに呼ばれる。
@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, error: SQLAlchemyError):
    # DB の内部情報を公開せず、処理できなかったことを HTTP 503 と固定の JSON で伝える。
    return JSONResponse(status_code=503, content={"detail": "Database operation failed"})


# @app.get は GET /hello が届いたときに下の関数を呼ぶよう登録する。
@app.get("/hello")
def hello():
    # API の稼働確認用。DB には問い合わせず、FastAPI が Python の辞書を JSON に変換して返す。
    return {"message": "Hello World!"}
