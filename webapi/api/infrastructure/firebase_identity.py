import asyncio
import logging
from time import time

from firebase_admin import App, auth
from google.auth.exceptions import DefaultCredentialsError

from ..application.users import IdentityServiceUnavailable, InvalidIdentityToken


logger = logging.getLogger(__name__)
ID_TOKEN_CLOCK_SKEW_SECONDS = 5


class FirebaseIdentityVerifier:
    def __init__(self, app: App):
        self.app = app

    async def verify(self, token: str) -> str:
        try:
            # SDKの同期I/O（署名検証用の公開鍵取得）をイベントループの外で行う。
            claims = await asyncio.to_thread(
                auth.verify_id_token, token, app=self.app, clock_skew_seconds=ID_TOKEN_CLOCK_SKEW_SECONDS,
            )
        except (auth.CertificateFetchError, DefaultCredentialsError) as error:
            logger.warning("Firebase ID token verification unavailable: %s", type(error).__name__)
            raise IdentityServiceUnavailable from error
        except (auth.InvalidIdTokenError, ValueError) as error:
            if str(error).startswith("Token used too early"):
                logger.warning("Firebase ID token issue time is ahead of the server clock")
            raise InvalidIdentityToken from error

        # SDKの許容秒数は発行・失効の両方に適用される。失効の判定は従来の時刻を使う。
        if claims["exp"] < int(time()):
            raise InvalidIdentityToken

        return claims["uid"]
