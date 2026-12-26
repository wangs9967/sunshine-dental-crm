from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Request
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError
from starlette.responses import FileResponse, JSONResponse

from app.auth.routes import Authenticated, Sessions, Settings, require_permission
from app.http import APIError, SuccessEnvelope, success

router = APIRouter(prefix="/api/v1", tags=["product-images"])
ProductWriter = Annotated[Authenticated, Depends(require_permission("R15"))]
ImageType = Literal["image/jpeg", "image/png", "image/webp"]
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
IMAGE_TYPES = {extension: mime for mime, extension in EXTENSIONS.items()}
TICKET_SECONDS = 300


class ImageUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content_type: ImageType
    size: Annotated[int, Field(strict=True, gt=0, le=5 * 1024 * 1024)]


class ImageTicket(BaseModel):
    object_key: str
    upload_url: str
    upload_token: str
    expires_at: datetime


def image_path(directory: Path | None, key: str) -> Path | None:
    stem, _, extension = key.removeprefix("products/").partition(".")
    if (directory is None or not key.startswith("products/") or len(stem) != 32
            or any(character not in "0123456789abcdef" for character in stem) or extension not in IMAGE_TYPES):
        return None
    return directory / f"{stem}.{extension}"


def image_url(key: str) -> str:
    return "/api/v1/product-images/" + key


@router.post("/admin/product-images/upload-tickets", status_code=201, response_model=SuccessEnvelope[ImageTicket])
def issue_upload_ticket(request: Request, body: ImageUpload, session: ProductWriter,
                        sessions: Sessions, settings: Settings) -> JSONResponse:
    if settings.product_image_directory is None:
        raise APIError(503, "IMAGE_STORAGE_UNAVAILABLE", "商品图片存储未配置")
    key = f"products/{uuid4().hex}.{EXTENSIONS[body.content_type]}"
    token = token_urlsafe(32)
    ticket = f"{session.identity.account_id}:{key}:{body.content_type}:{body.size}"
    try:
        sessions.cache.setex(f"product-image:{token}", TICKET_SECONDS, ticket)
    except RedisError as exc:
        raise APIError(503, "IMAGE_STORAGE_UNAVAILABLE", "商品图片上传暂不可用") from exc
    return success(request, ImageTicket(
        object_key=key, upload_url=f"/api/v1/admin/product-images/{key}",
        upload_token=token, expires_at=datetime.now(UTC) + timedelta(seconds=TICKET_SECONDS),
    ), status=201)


def valid_image(data: bytearray, mime: str) -> bool:
    formats = [mime.removeprefix("image/").upper()]
    try:
        with Image.open(BytesIO(data), formats=formats) as image:
            if Image.MAX_IMAGE_PIXELS and image.width * image.height > Image.MAX_IMAGE_PIXELS:
                return False
            image.verify()
        # verify() checks container integrity but does not decode the pixels.
        with Image.open(BytesIO(data), formats=formats) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return False
    return True


@router.put("/admin/product-images/{key:path}", response_model=SuccessEnvelope[dict[str, str]])
async def upload_product_image(
    request: Request, key: str, session: ProductWriter, sessions: Sessions, settings: Settings,
    x_upload_token: Annotated[str, Header(min_length=43, max_length=43)],
) -> JSONResponse:
    path = image_path(settings.product_image_directory, key)
    if path is None:
        raise APIError(404, "NOT_FOUND", "图片上传地址无效")
    mime = IMAGE_TYPES[path.suffix[1:]]
    ticket_key = f"product-image:{x_upload_token}"
    try:
        ticket = await run_in_threadpool(sessions.cache.get, ticket_key)
    except RedisError as exc:
        raise APIError(503, "IMAGE_STORAGE_UNAVAILABLE", "商品图片上传暂不可用") from exc
    prefix = f"{session.identity.account_id}:{key}:{mime}:"
    if not isinstance(ticket, str) or not ticket.startswith(prefix):
        raise APIError(403, "INVALID_UPLOAD_TICKET", "图片上传凭据无效或已过期")
    size = int(ticket.removeprefix(prefix))
    if request.headers.get("content-type") != mime:
        raise APIError(422, "INVALID_IMAGE", "图片类型与上传凭据不符")
    image = bytearray()
    async for chunk in request.stream():
        if len(image) + len(chunk) > size:
            raise APIError(422, "INVALID_IMAGE", "图片大小与上传凭据不符")
        image.extend(chunk)
    if len(image) != size or not await run_in_threadpool(valid_image, image, mime):
        raise APIError(422, "INVALID_IMAGE", "图片格式或大小无效")
    try:
        consumed = await run_in_threadpool(sessions.cache.getdel, ticket_key)
    except RedisError as exc:
        raise APIError(503, "IMAGE_STORAGE_UNAVAILABLE", "商品图片上传暂不可用") from exc
    if consumed != ticket:
        raise APIError(403, "INVALID_UPLOAD_TICKET", "图片上传凭据无效或已过期")
    def save() -> None:
        temporary = path.with_suffix(".upload")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(image)
            temporary.replace(path)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise APIError(503, "IMAGE_STORAGE_UNAVAILABLE", "商品图片保存失败") from exc

    await run_in_threadpool(save)
    return success(request, {"object_key": key, "url": image_url(key)})


@router.get("/product-images/{key:path}", response_class=FileResponse)
def read_product_image(key: str, settings: Settings) -> FileResponse:
    path = image_path(settings.product_image_directory, key)
    if path is None or not path.is_file():
        raise APIError(404, "NOT_FOUND", "图片不存在")
    return FileResponse(path, media_type=IMAGE_TYPES[path.suffix[1:]], headers={"X-Content-Type-Options": "nosniff"})
