import asyncio
import logging

from firebase_admin import App, auth
from google.auth.exceptions import DefaultCredentialsError

from ..application.users import IdentityServiceUnavailable, InvalidIdentityToken


logger = logging.getLogger(__name__)


class FirebaseIdentityVerifier:
    def __init__(self, app: App):
        self.app = app

    async def verify(self, token: str) -> str:
        try:
            # SDKの同期I/O（署名検証用の公開鍵取得）をイベントループの外で行う。
            claims = await asyncio.to_thread(auth.verify_id_token, token, app=self.app)
        except (auth.CertificateFetchError, DefaultCredentialsError) as error:
            logger.warning("Firebase ID token verification unavailable: %s", type(error).__name__)
            raise IdentityServiceUnavailable from error
        except (auth.InvalidIdTokenError, ValueError) as error:
            raise InvalidIdentityToken from error

        return claims["uid"]
