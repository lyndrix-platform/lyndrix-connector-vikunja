"""A FastAPI app around the account router, with the identity set by the test.

``core.api.require_api_auth`` is replaced by a dependency that returns ``app.state.identity`` (or answers 401), so the
same tests run against the stand-in and against the real core.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request

from app.api.router import build_router
from app.logic.accounts import AccountService


def build_app(accounts: AccountService, identity=None) -> FastAPI:
    from core.api import require_api_auth

    app = FastAPI()
    app.include_router(build_router(accounts))
    app.state.identity = identity

    def current(_request: Request):
        if app.state.identity is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return app.state.identity

    app.dependency_overrides[require_api_auth] = current
    return app
