from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.core.auth import (
    LoginRateLimiter,
    clear_auth_cookie,
    create_access_token,
    get_admin_record,
    get_client_ip,
    require_auth,
    set_auth_cookie,
    set_admin_record,
    verify_password,
)
from app.schemas.api import ChangePasswordRequest, LoginRequest, SetupRequest

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/me")
async def auth_me(request: Request) -> dict:
    config = request.app.state.config
    db = request.app.state.db
    if config.auth_disabled:
        return {
            "authenticated": True,
            "auth_disabled": True,
            "needs_setup": False,
            "username": "lan-user",
        }
    admin = await get_admin_record(db)
    if admin is None:
        return {
            "authenticated": False,
            "auth_disabled": False,
            "needs_setup": True,
            "username": None,
        }
    try:
        user = await require_auth(request)
        return {
            "authenticated": True,
            "auth_disabled": False,
            "needs_setup": False,
            "username": user["username"],
        }
    except HTTPException:
        return {
            "authenticated": False,
            "auth_disabled": False,
            "needs_setup": False,
            "username": None,
        }


@router.post("/setup")
async def auth_setup(payload: SetupRequest, request: Request, response: Response) -> dict:
    config = request.app.state.config
    db = request.app.state.db
    existing = await get_admin_record(db)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Admin account is already initialized",
        )
    record = await set_admin_record(db, payload.username, payload.password)
    token = create_access_token(record["username"], request.app.state.jwt_secret)
    set_auth_cookie(response, token, request, base_path=config.normalized_base_path)
    return {"ok": True, "username": record["username"]}


@router.post("/login")
async def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict:
    config = request.app.state.config
    db = request.app.state.db
    limiter: LoginRateLimiter = request.app.state.login_limiter
    ip = get_client_ip(request)

    if limiter.is_limited(ip):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please try again later.",
        )

    admin = await get_admin_record(db)
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Admin account not initialized yet",
        )

    if payload.username.strip() != admin["username"] or not verify_password(payload.password, admin["password_hash"]):
        limiter.record_failure(ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    limiter.reset(ip)
    token = create_access_token(admin["username"], request.app.state.jwt_secret)
    set_auth_cookie(response, token, request, base_path=config.normalized_base_path)
    return {"ok": True, "username": admin["username"]}


@router.post("/logout")
async def auth_logout(request: Request, response: Response) -> dict:
    config = request.app.state.config
    clear_auth_cookie(response, base_path=config.normalized_base_path)
    return {"ok": True}


@router.post("/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    _user: dict = Depends(require_auth),
) -> dict:
    db = request.app.state.db
    admin = await get_admin_record(db)
    if admin is None:
        raise HTTPException(status_code=400, detail="Admin account not initialized")
    if not verify_password(payload.current_password, admin["password_hash"]):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    await set_admin_record(db, admin["username"], payload.new_password)
    return {"ok": True}
