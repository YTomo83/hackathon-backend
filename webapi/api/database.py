"""環境変数を使ってMySQLの接続設定を作る。"""

import os
import ssl

from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine


def create_ssl_context():
    # CA証明書でサーバーを検証する。ファイルがなければ起動時にエラーになる。
    context = ssl.create_default_context(cafile=os.environ["DB_SSL_CA"])
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    check_hostname = os.environ.get("DB_SSL_CHECK_HOSTNAME", "true").lower()
    if check_hostname not in ("true", "false"):
        raise ValueError("DB_SSL_CHECK_HOSTNAME must be true or false")
    # インスタンス専用CAでIP接続する場合のみfalseを検討する。
    # falseでもCA検証は継続する。共有CAではtrueと証明書に合うDNS名を使う。
    context.check_hostname = check_hostname == "true"

    cert = os.environ.get("DB_SSL_CERT")
    key = os.environ.get("DB_SSL_KEY")
    if bool(cert) != bool(key):
        raise ValueError("DB_SSL_CERT and DB_SSL_KEY must be set together")
    if cert:
        # Cloud SQLがクライアント証明書を要求する場合に提示する。
        context.load_cert_chain(certfile=cert, keyfile=key)
    return context


def create_db_engine():
    # Cloud RunはUnixソケット、ローカルはTCP＋SSLで接続する。
    # ソケットが指定されている場合は、ローカル用の設定を使わない。
    socket_path = os.environ.get("INSTANCE_UNIX_SOCKET")
    options = {"connect_timeout": 10, "init_command": "SET time_zone = '+00:00'"}
    host, port = None, None
    if socket_path:
        options["unix_socket"] = socket_path
    else:
        host = os.environ["DB_HOST"]
        port = int(os.environ.get("DB_PORT", "3306"))
        if not 1 <= port <= 65535:
            raise ValueError("DB_PORT must be between 1 and 65535")
        options["ssl"] = create_ssl_context()

    # 必須設定は[]で読み、未設定なら起動時に気付けるようにする。
    # URL.create()ならパスワードに@や/があっても正しく扱える。
    url = URL.create(
        "mysql+asyncmy",
        username=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        database=os.environ["DB_NAME"],
        host=host,
        port=port,
        query={"charset": "utf8mb4"},
    )
    # プロセスごとの接続は最大2本。再利用する前に接続の生存確認を行う。
    # 実際のDBへの接続は、APIから最初に問い合わせたときに行われる。
    return create_async_engine(
        url, connect_args=options, pool_pre_ping=True,
        pool_size=2, max_overflow=0, pool_timeout=10, hide_parameters=True,
    )
