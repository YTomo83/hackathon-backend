"""FastAPIの起動設定、ルーターの登録、疎通確認API。"""

# os は環境変数を読むため、asynccontextmanager は起動と終了の処理をまとめるために使う。
import os
from contextlib import asynccontextmanager

# FastAPI はアプリを作るクラス。Request は受け取ったリクエスト、JSONResponse は JSON 形式の応答を表す。
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
# Firebase Admin SDK の初期化と終了、SQLAlchemy のエラー処理に使う。
from firebase_admin import delete_app, initialize_app
from sqlalchemy.exc import SQLAlchemyError

# 先頭に「.」が付いた import は、同じ api パッケージ内のコードを読み込む。
from .application.catalog import BrowseCatalog, PublishItem
from .application.purchases import Purchases
from .application.users import RegisterUser
from .database import create_db_engine
from .infrastructure.firebase_identity import FirebaseIdentityVerifier
from .infrastructure.mysql_catalog import MySQLCatalogRepository
from .infrastructure.mysql_purchases import MySQLPurchaseRepository
from .infrastructure.mysql_users import MySQLUserRepository
from .presentation.catalog import router as catalog_router
from .presentation.purchases import router as purchases_router
from .presentation.users import router as users_router


# FastAPI が起動時に呼ぶ関数。yield の前で準備し、終了時に残りを実行する。
@asynccontextmanager
async def lifespan(app: FastAPI):
    # app.state に置いた部品は各 API から参照できる。DB エンジンは接続を再利用するためのプールを持つ。
    # プールはここで用意し、実際の MySQL 接続は最初の DB 操作で開く。
    app.state.db = create_db_engine()
    # None は値が未設定であることを表す。認証の設定がある場合に下で値を入れる。
    app.state.register_user = None
    firebase_app = None
    try:
        # 商品データを MySQL で読み書きする部品を作り、閲覧と出品の処理で共有する。
        # 公開の商品閲覧は、Firebase の設定が空でも使えるよう先に準備する。
        catalog_repository = MySQLCatalogRepository(app.state.db)
        app.state.browse_catalog = BrowseCatalog(catalog_repository)
        app.state.publish_item = PublishItem(catalog_repository)
        app.state.purchases = Purchases(MySQLPurchaseRepository(app.state.db))

        # 環境変数が未設定なら空文字を使い、strip() で前後の空白を取り除く。
        project_id = os.environ.get("FIREBASE_PROJECT_ID", "").strip()
        if project_id:
            # サーバー側の Firebase Admin SDK を初期化し、HTTP 通信の待ち時間を10秒に設定する。
            firebase_app = initialize_app(options={"projectId": project_id, "httpTimeout": 10})
            # トークンの検証で本人を特定し、MySQL でユーザーを取得・登録する処理を組み立てる。
            app.state.register_user = RegisterUser(
                FirebaseIdentityVerifier(firebase_app), MySQLUserRepository(app.state.db)
            )

        # ここまで準備できたら、FastAPI がリクエストの受付を始める。
        yield
    finally:
        # サーバー終了時や準備中に例外が起きたとき、作成した Firebase アプリと DB 接続を片付ける。
        if firebase_app is not None:
            delete_app(firebase_app)
        # await で非同期の終了処理が完了するまで待つ。
        await app.state.db.dispose()


# FastAPI アプリを作り、起動と終了に使う関数を渡す。
app = FastAPI(lifespan=lifespan)
# ルーターは HTTP メソッドとパスを処理関数に結び付ける。
app.include_router(users_router)
app.include_router(catalog_router)
app.include_router(purchases_router)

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
    # GET は取得、PUT はユーザー登録・取得、POST は出品と購入に使う。
    allow_methods=["GET", "PUT", "POST"],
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
