from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_
from sqlmodel import select

from app.api.deps import PaginationDep, WorkspaceSessionDep
from app.models import EndUser, utcnow
from app.schemas import EndUserCreate, EndUserList, EndUserRead, EndUserUpdate

router = APIRouter(tags=["end-users"], prefix="/end-users")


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
        items=[EndUserRead.model_validate(item, from_attributes=True) for item in users],
        total=total,
    )


@router.post("", response_model=EndUserRead, status_code=status.HTTP_201_CREATED)
def create_end_user(payload: EndUserCreate, session: WorkspaceSessionDep) -> EndUserRead:
    data = payload.model_dump()
    metadata_json = data.pop("metadata", {})
    user = EndUser(
        id=f"eu_{uuid4().hex[:12]}",
        metadata_json=metadata_json,
        **data,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return EndUserRead.model_validate(user, from_attributes=True)


@router.get("/{end_user_id}", response_model=EndUserRead)
def get_end_user(end_user_id: str, session: WorkspaceSessionDep) -> EndUserRead:
    user = session.get(EndUser, end_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="End user not found")
    return EndUserRead.model_validate(user, from_attributes=True)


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
    session.add(user)
    session.commit()
    session.refresh(user)
    return EndUserRead.model_validate(user, from_attributes=True)


@router.delete("/{end_user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_end_user(end_user_id: str, session: WorkspaceSessionDep) -> Response:
    user = session.get(EndUser, end_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="End user not found")
    session.delete(user)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
