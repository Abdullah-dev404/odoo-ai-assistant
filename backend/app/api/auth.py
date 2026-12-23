from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, SecretStr

from app.api.dependencies import SESSION_COOKIE, ServicesDep, TokenDep, UserDep

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: SecretStr = Field(min_length=1, max_length=200)


class UserInfo(BaseModel):
    username: str


@router.post("/login")
async def login(
    credentials: Credentials, request: Request, response: Response, services: ServicesDep
) -> UserInfo:
    result = await services.auth.login(
        credentials.username, credentials.password.get_secret_value()
    )
    if result is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong user name or password.")
    user, token = result
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=request.app.state.settings.session_hours * 3600,
        httponly=True,
        samesite="strict",  # other websites cannot act in the user's name
        secure=request.app.state.settings.app_env == "production",
    )
    return UserInfo(username=user.username)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response, services: ServicesDep, token: TokenDep = None) -> None:
    if token:
        await services.auth.logout(token)
    response.delete_cookie(SESSION_COOKIE)


@router.get("/me")
async def me(user: UserDep) -> UserInfo:
    return UserInfo(username=user.username)
