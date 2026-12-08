"""The account routes — the same set every connector offers.

Mounted by the core at ``/api/plugins/lyndrix.connector.vikunja/``. The Extended
Dashboards host builds its account form from ``account_schema`` and talks to
exactly these routes.

Rights
------
Every route needs a signed-in identity (the core's ``require_api_auth``). Writing
and probing need ``accounts.manage`` — checked here, exactly that permission and
not ``api:write``, so that every refusal has the contract's error body
``{error: {code, message, field?}}``. Reading is open to any signed-in user but
shows only the labels of shared accounts; groups, addresses and flags come with
``accounts.manage``.

The personal-account model is not released yet: ``/accounts/me`` answers
``404 personal_accounts_not_supported`` and nothing is stored.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Awaitable, Callable
from typing import Any

from core.api import ApiIdentity, APIRouter, require_api_auth
from fastapi import Depends, Request
from fastapi.responses import JSONResponse

from ..logic.accounts import AccountError, AccountService
from ..model.limits import PLUGIN_ID

PERM_MANAGE = f"plugin:{PLUGIN_ID}:accounts.manage"
MAX_BODY_BYTES = 32 * 1024

PERSONAL_UNSUPPORTED = AccountError(
    "personal_accounts_not_supported", "personal accounts are not supported by this connector", status=404
)


def _failure(exc: AccountError) -> JSONResponse:
    return JSONResponse(exc.body(), status_code=exc.status)


def _guarded(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Turn an ``AccountError`` into the contract's error body."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except AccountError as exc:
            return _failure(exc)

    return wrapper


def _require_manage(identity: ApiIdentity) -> None:
    if not identity.allows(PERM_MANAGE):
        raise AccountError("forbidden", "accounts.manage is required", status=403)


async def _json_body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise AccountError("body_too_large", "the request body is too large", status=413)
    try:
        return json.loads(raw or b"null")
    except ValueError:
        raise AccountError("invalid_json", "the request body is not valid JSON", status=400) from None


def build_router(service: AccountService) -> APIRouter:
    router = APIRouter(tags=["Vikunja connector"])

    @router.get("/accounts")
    @_guarded
    async def list_accounts(identity: ApiIdentity = Depends(require_api_auth)) -> Any:
        manage = identity.allows(PERM_MANAGE)
        return {"accounts": await service.list_views(manage=manage)}

    # The fixed paths come before the {account_id} routes so they are never taken for an id.

    @router.get("/accounts/me")
    @router.put("/accounts/me")
    @router.delete("/accounts/me")
    @_guarded
    async def personal_account(identity: ApiIdentity = Depends(require_api_auth)) -> Any:
        raise PERSONAL_UNSUPPORTED

    @router.post("/accounts/test")
    @_guarded
    async def test_account(request: Request, identity: ApiIdentity = Depends(require_api_auth)) -> Any:
        _require_manage(identity)
        return await service.probe(await _json_body(request))

    @router.put("/accounts/{account_id}")
    @_guarded
    async def put_account(account_id: str, request: Request, identity: ApiIdentity = Depends(require_api_auth)) -> Any:
        _require_manage(identity)
        created, account = await service.put(account_id, await _json_body(request))
        return JSONResponse(account, status_code=201 if created else 200)

    @router.delete("/accounts/{account_id}")
    @_guarded
    async def delete_account(account_id: str, identity: ApiIdentity = Depends(require_api_auth)) -> Any:
        _require_manage(identity)
        await service.delete(account_id)
        return {"deleted": account_id}

    return router
