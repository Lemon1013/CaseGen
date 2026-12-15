"""Role-wide page access, independent of object and project authorization."""

from pydantic import ValidationError
from sqlmodel import Session

from app.models.entities import SystemSetting
from app.schemas.auth import PagePermissions, USER_PAGES

_SETTING = "user_page_permissions"


def user_page_permissions(session: Session) -> PagePermissions:
    row = session.get(SystemSetting, _SETTING)
    if row is None:
        return PagePermissions(enabled=list(USER_PAGES))
    try:
        return PagePermissions.model_validate_json(row.value)
    except ValidationError:
        # Never fall back to granting access for a corrupted setting.
        return PagePermissions(enabled=[])


def save_page_permissions(session: Session, permissions: PagePermissions) -> None:
    session.merge(SystemSetting(key=_SETTING, value=permissions.model_dump_json()))
    session.commit()


def allows_page_request(session: Session, path: str) -> bool:
    page = path.removeprefix("/api/").partition("/")[0]
    if page not in USER_PAGES:
        return True
    enabled = user_page_permissions(session).enabled
    # This stateless file parser is shared by the requirement and task forms.
    if path == "/api/requirements/import-doc" and "tasks" in enabled:
        return True
    return page in enabled
