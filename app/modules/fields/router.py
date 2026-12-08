import uuid

from fastapi import APIRouter, UploadFile, status

from app.api.deps import CurrentOwner, SessionDep
from app.modules.companies.service import get_owned_company
from app.modules.fields import service
from app.modules.fields.schemas import FieldCreate, FieldOut, FieldUpdate
from app.modules.media.storage import save_image

public_router = APIRouter(prefix="/fields", tags=["fields"])
owner_router = APIRouter(prefix="/owner", tags=["owner · fields"])


@public_router.get("/{field_id}", response_model=FieldOut)
async def get_field(field_id: uuid.UUID, session: SessionDep) -> FieldOut:
    return service.field_out(await service.get_public_field(session, field_id))


@owner_router.post("/companies/{company_id}/fields", response_model=FieldOut, status_code=status.HTTP_201_CREATED)
async def create_field(company_id: uuid.UUID, data: FieldCreate, owner: CurrentOwner, session: SessionDep) -> FieldOut:
    company = await get_owned_company(session, company_id, owner, for_update=True)
    return await service.create_field(session, company, data)


@owner_router.get("/fields/{field_id}", response_model=FieldOut)
async def get_my_field(field_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> FieldOut:
    return service.field_out(await service.get_owned_field(session, field_id, owner))


@owner_router.patch("/fields/{field_id}", response_model=FieldOut)
async def update_field(field_id: uuid.UUID, data: FieldUpdate, owner: CurrentOwner, session: SessionDep) -> FieldOut:
    field = await service.get_owned_field(session, field_id, owner, for_update=True)
    return await service.update_field(session, field, data)


@owner_router.post("/fields/{field_id}/photos", response_model=FieldOut, status_code=status.HTTP_201_CREATED)
async def upload_photo(field_id: uuid.UUID, file: UploadFile, owner: CurrentOwner, session: SessionDep) -> FieldOut:
    field = await service.get_owned_field(session, field_id, owner, for_update=True)
    path = await save_image(file, f"fields/{field_id}")
    return await service.add_photo(session, field, path)


@owner_router.delete("/fields/{field_id}/photos/{photo_id}", response_model=FieldOut)
async def delete_photo(field_id: uuid.UUID, photo_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> FieldOut:
    field = await service.get_owned_field(session, field_id, owner, for_update=True)
    return await service.delete_photo(session, field, photo_id)
