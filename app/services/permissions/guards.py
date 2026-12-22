"""Route guards on top of ``Access``.

    @router.put("/{event_id:int}", dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))])

- ``Staff``: on the current roster, or a super admin. The admin app's baseline.
- ``Require(perm)``: the caller has ``perm`` (for a ``dept`` permission, in any department).
- ``Require(perm, resolver)``: the caller has ``perm`` for the department(s) the
  resolver finds from the path, e.g. the event's. See ``departments.py``.
- ``SuperAdmin``.

Every guard also runs ``authenticated_guard``, so a caller with no token is
refused by Clerk before anything is resolved.

Each guard carries an ``auth_label`` that ``tests/test_route_auth.py`` pins per route.
"""

from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.dependencies import DB
from app.exceptions import SuperAdminRequired
from app.helpers import authenticated_guard
from app.services.permissions.access import Access
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess

DepartmentResolver = Callable[[Session, dict], frozenset[int]]


def Require(perm: Perm, departments: DepartmentResolver | None = None) -> Callable[..., Access]:
    def guard(
        access: CurrentAccess, request: Request, session: DB, _credentials: Any = Depends(authenticated_guard)
    ) -> Access:
        # Held nowhere: refused before anything is looked up.
        access.require(perm)
        if departments is not None:
            params = dict(request.query_params)
            params.update(request.path_params)
            access.require_any(perm, departments(session, params))
        return access

    label = perm.value if departments is None else f"{perm.value} for {getattr(departments, 'label')}"
    guard.__name__ = f"require_{perm.name.lower()}"
    setattr(guard, "auth_label", label)
    return guard


def RequireAny(*perms: Perm) -> Callable[..., Access]:
    """Allow the caller when they hold at least one of ``perms``."""

    def guard(access: CurrentAccess, _credentials: Any = Depends(authenticated_guard)) -> Access:
        if any(access.can(p) for p in perms):
            return access
        access.require(perms[0])
        return access

    label = " or ".join(p.value for p in perms)
    guard.__name__ = "require_any_" + "_or_".join(p.name.lower() for p in perms)
    setattr(guard, "auth_label", label)
    return guard


Staff = Require(Perm.ADMIN_ACCESS)


def SuperAdmin(access: CurrentAccess, _credentials: Any = Depends(authenticated_guard)) -> Access:
    if not access.is_super_admin:
        raise SuperAdminRequired()
    return access


setattr(SuperAdmin, "auth_label", "super_admin")
