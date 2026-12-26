from datetime import UTC, datetime
from hashlib import sha256
from json import dumps
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from app.access_routes import PageNumber, PageSize, SearchText
from app.auth.routes import Authenticated, Database, MemberSession, Settings, require_permission
from app.config import AuthSettings
from app.db.models import OperationLog, Product, ProductStockRecord
from app.directory import Page, count_rows
from app.http import APIError, SuccessEnvelope, success
from app.product_images import ProductWriter, image_path, image_url

router = APIRouter(prefix="/api/v1", tags=["products"])
Management = Annotated[Authenticated, Depends(require_permission("R11"))]
StockWriter = Annotated[Authenticated, Depends(require_permission("R16"))]
Status = Literal["draft", "published", "off_shelf"]
Category = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[^\x00]+$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^\x00]*$")]
Key = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Int32 = Annotated[int, Field(strict=True, ge=-(2**31), le=2**31 - 1)]
PositiveInt32 = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]


class ProductFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: Category | None = None
    description: Text | None = None
    cover_image_key: Key | None = None
    image_keys: list[Key] = Field(default_factory=list)
    per_user_monthly_limit: PositiveInt32 | None = None
    points_price: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")] | None = None

    @field_validator("points_price")
    @classmethod
    def price_range(cls, price: str | None) -> str | None:
        if price is not None and int(price) > 2**63 - 1:
            raise ValueError("积分价格超出存储范围")
        return price


class ProductCreate(ProductFields):
    name: Name
    points_price: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,18}$")]
    sort_order: Int32 = 0


class ProductUpdate(ProductFields):
    expected_version: PositiveInt32
    name: Name | None = None
    sort_order: Int32 | None = None
    status: Literal["published", "off_shelf"] | None = None

    @model_validator(mode="after")
    def validate_updates(self) -> "ProductUpdate":
        if any(field in self.model_fields_set and getattr(self, field) is None
               for field in ("name", "points_price", "sort_order", "status")):
            raise ValueError("商品必填字段不能清空")
        if self.model_fields_set == {"expected_version"}:
            raise ValueError("没有要更新的商品字段")
        return self


class ProductView(BaseModel):
    id: UUID
    name: str
    category: str | None
    description: str | None
    cover_url: str | None
    image_urls: list[str]
    points_price: str
    per_user_monthly_limit: int | None
    in_stock: bool


class AdminProductView(ProductView):
    stock: int
    status: Status
    sort_order: int
    version: int
    cover_image_key: str | None
    image_keys: list[str]


class StockAdjustment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity_delta: Int32
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]

    @field_validator("quantity_delta")
    @classmethod
    def nonzero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("库存变动不能为零")
        return value


class StockRecordView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    product_id: UUID
    exchange_order_id: UUID | None
    operator_account_id: UUID | None
    change_type: str
    quantity_delta: int
    stock_before: int
    stock_after: int
    reason: str | None
    created_at: datetime


def product_view(row: Product) -> ProductView:
    return ProductView(
        id=row.id, name=row.name, category=row.category, description=row.description, points_price=str(row.points_price),
        cover_url=image_url(row.cover_image_key) if row.cover_image_key else None,
        image_urls=[image_url(key) for key in row.image_keys], per_user_monthly_limit=row.per_user_monthly_limit,
        in_stock=row.stock > 0,
    )


def admin_view(row: Product) -> AdminProductView:
    return AdminProductView(
        **product_view(row).model_dump(), stock=row.stock, status=row.status, sort_order=row.sort_order,
        version=row.version, cover_image_key=row.cover_image_key, image_keys=row.image_keys,
    )


def product_query(q: str, category: str | None, status: Status | None) -> Select[Product]:
    query = select(Product)
    if keyword := q.strip():
        query = query.where(Product.name.icontains(keyword, autoescape=True))
    if category is not None:
        query = query.where(Product.category == category)
    if status is not None:
        query = query.where(Product.status == status)
    return query.order_by(Product.sort_order, Product.id)


def find_product(db: Session, id: UUID, *, published: bool = False, lock: bool = False) -> Product:
    query = select(Product).where(Product.id == id)
    if published:
        query = query.where(Product.status == "published")
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise APIError(404, "NOT_FOUND", "商品不存在")
    return row


def validate_images(settings: AuthSettings, keys: list[str]) -> None:
    for key in set(keys):
        path = image_path(settings.product_image_directory, key)
        if path is None or not path.is_file():
            raise APIError(422, "INVALID_IMAGE", "请先上传属于本项目的商品图片")


def audit_product(request: Request, actor: Authenticated, row: Product, action: str,
                  before: dict[str, object] | None, after: dict[str, object]) -> OperationLog:
    return OperationLog(
        actor_account_id=actor.identity.account_id, actor_role="admin", module="products", action=action,
        target_type="product", target_id=row.id, summary="success",
        before_data=before, after_data=after, request_id=request.state.request_id,
    )


@router.get("/products", response_model=SuccessEnvelope[Page[ProductView]])
def list_products(request: Request, db: Database, session: MemberSession, page: PageNumber = 1,
                  page_size: PageSize = 20, q: SearchText = "", category: Category | None = None) -> JSONResponse:
    query = product_query(q, category, "published")
    total = count_rows(db, query)
    items = [product_view(row) for row in db.scalars(query.offset((page - 1) * page_size).limit(page_size))]
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


@router.get("/products/{id}", response_model=SuccessEnvelope[ProductView])
def get_product(request: Request, db: Database, session: MemberSession, id: UUID) -> JSONResponse:
    return success(request, product_view(find_product(db, id, published=True)))


@router.get("/admin/products", response_model=SuccessEnvelope[Page[AdminProductView]])
def list_admin_products(request: Request, db: Database, session: Management, page: PageNumber = 1,
                        page_size: PageSize = 20, q: SearchText = "", category: Category | None = None,
                        status: Status | None = None) -> JSONResponse:
    query = product_query(q, category, status)
    total = count_rows(db, query)
    items = [admin_view(row) for row in db.scalars(query.offset((page - 1) * page_size).limit(page_size))]
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


@router.get("/admin/products/{id}", response_model=SuccessEnvelope[AdminProductView])
def get_admin_product(request: Request, db: Database, session: Management, id: UUID) -> JSONResponse:
    return success(request, admin_view(find_product(db, id)))


@router.post("/admin/products", status_code=201, response_model=SuccessEnvelope[AdminProductView])
def create_product(request: Request, body: ProductCreate, db: Database,
                   session: ProductWriter, settings: Settings) -> JSONResponse:
    validate_images(settings, [*body.image_keys, *([body.cover_image_key] if body.cover_image_key else [])])
    row = Product(**body.model_dump(exclude={"points_price"}), points_price=int(body.points_price))
    db.add(row)
    db.flush()
    view = admin_view(row)
    db.add(audit_product(request, session, row, "product_create", None, {"status": row.status, "version": row.version}))
    db.commit()
    return success(request, view, status=201)


@router.patch("/admin/products/{id}", response_model=SuccessEnvelope[AdminProductView])
def edit_product(request: Request, body: ProductUpdate, db: Database, id: UUID,
                 session: ProductWriter, settings: Settings) -> JSONResponse:
    row = find_product(db, id, lock=True)
    if row.version != body.expected_version:
        raise APIError(409, "VERSION_CONFLICT", "商品已变更，请刷新后重试")
    fields = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    validate_images(settings, [*fields.get("image_keys", []), *([body.cover_image_key] if body.cover_image_key else [])])
    before = {key: getattr(row, key) for key in fields if key not in ("cover_image_key", "image_keys")}
    before["version"] = row.version
    if "points_price" in fields:
        fields["points_price"] = int(fields["points_price"])
        before["points_price"] = str(before["points_price"])
    for key, value in fields.items():
        setattr(row, key, value)
    row.version += 1
    row.updated_at = datetime.now(UTC)
    view = admin_view(row)
    after = view.model_dump(mode="json", include=set(before))
    if {"cover_image_key", "image_keys"}.intersection(fields):
        after["images_updated"] = True
    db.add(audit_product(request, session, row, "product_edit", before, after))
    db.commit()
    return success(request, view)


@router.get("/admin/products/{id}/stock-records", response_model=SuccessEnvelope[Page[StockRecordView]])
def list_stock_records(request: Request, db: Database, session: Management, id: UUID,
                       page: PageNumber = 1, page_size: PageSize = 20,
                       change_type: Literal["initial", "adjustment", "exchange"] | None = None,
                       start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
                       to: AwareDatetime | None = None) -> JSONResponse:
    find_product(db, id)
    if start is not None and to is not None and start >= to:
        raise APIError(422, "INVALID_TIME_RANGE", "开始时间必须早于结束时间")
    query = select(ProductStockRecord).where(ProductStockRecord.product_id == id)
    if change_type is not None:
        query = query.where(ProductStockRecord.change_type == change_type)
    if start is not None:
        query = query.where(ProductStockRecord.created_at >= start)
    if to is not None:
        query = query.where(ProductStockRecord.created_at < to)
    total = count_rows(db, query)
    rows = db.scalars(query.order_by(ProductStockRecord.created_at.desc(), ProductStockRecord.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    items = [StockRecordView.model_validate(row) for row in rows]
    return success(request, Page(items=items, page=page, page_size=page_size, total=total))


def digest(*parts: str | int) -> bytes:
    return sha256(dumps(parts, separators=(",", ":"), ensure_ascii=False).encode()).digest()


def stock_replay(db: Session, key: str, fingerprint: bytes) -> StockRecordView | None:
    record = db.scalar(select(ProductStockRecord).where(ProductStockRecord.idempotency_key == key))
    if record is None:
        return None
    if record.request_fingerprint != fingerprint:
        raise APIError(409, "IDEMPOTENCY_CONFLICT", "该请求键已用于不同的库存调整内容")
    return StockRecordView.model_validate(record)


@router.post("/admin/products/{id}/stock-adjustments", status_code=201,
             response_model=SuccessEnvelope[StockRecordView], responses={200: {"model": SuccessEnvelope[StockRecordView]}},
             openapi_extra={"parameters": [{"name": "Idempotency-Key", "in": "header", "required": True,
                                            "schema": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,128}$"}}]})
def adjust_stock(request: Request, body: StockAdjustment, db: Database, id: UUID, session: StockWriter,
                 idempotency_key: Annotated[str | None, Header(include_in_schema=False)] = None) -> JSONResponse:
    if idempotency_key is None or re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", idempotency_key) is None:
        raise APIError(400, "INVALID_IDEMPOTENCY_KEY", "请求幂等键缺失或格式无效")
    actor = session.identity.account_id
    key = f"stock-adjust:{digest(str(actor), idempotency_key).hex()}"
    fingerprint = digest(str(id), body.quantity_delta, body.reason)
    row = find_product(db, id, lock=True)
    if previous := stock_replay(db, key, fingerprint):
        return success(request, previous)
    before = row.stock
    after = before + body.quantity_delta
    if after < 0:
        raise APIError(409, "STOCK_INSUFFICIENT", "库存不足，无法扣减")
    if after > 2**31 - 1:
        raise APIError(409, "STOCK_LIMIT_EXCEEDED", "库存超出存储范围")
    now = datetime.now(UTC)
    record = ProductStockRecord(
        id=uuid4(), product_id=id, operator_account_id=actor, change_type="adjustment", quantity_delta=body.quantity_delta,
        stock_before=before, stock_after=after, reason=body.reason, created_at=now, idempotency_key=key,
        request_fingerprint=fingerprint,
    )
    row.stock = after
    row.updated_at = now
    view = StockRecordView.model_validate(record)
    db.add_all([record, audit_product(request, session, row, "stock_adjustment", {"stock": before},
                                    {"stock": after, "stock_record_id": str(record.id)})])
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) != "product_stock_records_idempotency_key_key":
            raise
        previous = stock_replay(db, key, fingerprint)
        if previous is None:
            raise
        return success(request, previous)
    return success(request, view, status=201)
