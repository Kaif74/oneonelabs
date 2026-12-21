from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlmodel import Session, select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import EndUser, utcnow
from app.schemas import EndUserCreate, EndUserList, EndUserRead, EndUserUpdate

router = APIRouter(tags=["end-users"], prefix="/end-users")


def _read(user: EndUser) -> EndUserRead:
    # SQLAlchemy reserves "metadata"; the stored caller metadata is metadata_json.
    return EndUserRead(
        id=user.id,
        name=user.name,
        email=user.email,
        phone=user.phone,
        tags=user.tags,
        metadata=user.metadata_json,
        first_seen_at=user.first_seen_at,
        last_seen_at=user.last_seen_at,
        created_at=user.created_at,
    )


def _save(session: Session, user: EndUser) -> EndUserRead:
    session.add(user)
    session.flush()
    session.refresh(user)
    # Build the response while a failure can still roll back the change.
    result = _read(user)
    session.commit()
    return result


@router.get("", response_model=EndUserList)
def list_end_users(
    session: WorkspaceSessionDep,
    pagination: PaginationDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> EndUserList:
    limit, offset = pagination
    filters = []
    if q and q.strip():
        term = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(EndUser.name).like(term),
                func.lower(EndUser.email).like(term),
                func.lower(EndUser.phone).like(term),
            )
        )
    total = session.exec(
        select(func.count()).select_from(EndUser).where(*filters)
    ).one()
    users = session.exec(
        select(EndUser)
        .where(*filters)
        .order_by(EndUser.last_seen_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return EndUserList(
        items=[_read(item) for item in users],
        total=total,
    )


@router.post("", response_model=EndUserRead, status_code=status.HTTP_201_CREATED)
def create_end_user(payload: EndUserCreate, session: WorkspaceSessionDep) -> EndUserRead:
    data = payload.model_dump()
    metadata_json = data.pop("metadata", {})
    user = EndUser(
        id=f"eu_{uuid4().hex}",
        metadata_json=metadata_json,
        **data,
    )
    return _save(session, user)


@router.get("/{end_user_id}", response_model=EndUserRead)
def get_end_user(end_user_id: str, session: WorkspaceSessionDep) -> EndUserRead:
    user = session.get(EndUser, end_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="End user not found")
    return _read(user)


@router.patch("/{end_user_id}", response_model=EndUserRead)
def update_end_user(
    end_user_id: str, payload: EndUserUpdate, session: WorkspaceSessionDep
) -> EndUserRead:
    user = session.get(EndUser, end_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="End user not found")
    data = payload.model_dump(exclude_unset=True)
    metadata_json = data.pop("metadata", None)
    for field, value in data.items():
        setattr(user, field, value)
    if metadata_json is not None:
        user.metadata_json = metadata_json
    user.updated_at = utcnow()
    return _save(session, user)


@router.delete("/{end_user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_end_user(end_user_id: str, session: WorkspaceSessionDep) -> Response:
    user = session.get(EndUser, end_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="End user not found")
    session.delete(user)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
