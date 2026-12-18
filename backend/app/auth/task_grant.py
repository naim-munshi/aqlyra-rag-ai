"""Task-only continuation grant; never accepted as a normal access token."""
from datetime import datetime, timezone
import hashlib
import hmac
from uuid import UUID

import jwt

from app.auth.security import InvalidTokenError
from app.config.settings import settings

_AUDIENCE = "aqlyra:task-continuation:v1"
_MAX_SECONDS = 21600


def _key() -> bytes:
    return hmac.new(settings.SECRET_KEY.encode("utf-8"),
                    b"aqlyra:task-continuation:key:v1", hashlib.sha256).digest()


def issue_grant(*, user_id: str, epoch: int, task_id: str, grant_id: str,
                expires_at: int) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    if not now < expires_at <= now + _MAX_SECONDS:
        raise ValueError("Invalid worker grant lifetime.")
    return jwt.encode({"sub":user_id,"ver":epoch,"task":task_id,"jti":grant_id,
                       "type":"task_continuation","aud":_AUDIENCE,"iat":now,
                       "exp":expires_at}, _key(), algorithm="HS256")


def decode_grant(token: str, task_id: str) -> tuple[str, int, str, int]:
    try:
        claims=jwt.decode(token,_key(),algorithms=["HS256"],audience=_AUDIENCE,
            options={"require":["sub","ver","task","jti","type","aud","iat","exp"]})
        if (claims["type"]!="task_continuation" or claims["task"]!=task_id
                or str(UUID(task_id))!=task_id
                or str(UUID(claims["jti"]))!=claims["jti"]
                or not isinstance(claims["sub"],str) or not claims["sub"]
                or type(claims["ver"]) is not int or claims["ver"]<0
                or type(claims["iat"]) is not int or type(claims["exp"]) is not int
                or not 0 < claims["exp"]-claims["iat"] <= _MAX_SECONDS):
            raise ValueError("Invalid task grant.")
        return claims["sub"],claims["ver"],claims["jti"],claims["exp"]
    except (jwt.PyJWTError,ValueError,TypeError,KeyError,AttributeError) as exc:
        raise InvalidTokenError("Invalid task continuation grant.") from exc
