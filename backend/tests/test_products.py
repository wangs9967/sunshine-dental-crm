from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.db.models import Member, OperationLog, Product, ProductStockRecord
from app.main import app
from test_auth import AuthFixture, add_login_account, assert_error, auth, auth_infrastructure, bearer
from test_permissions import add_employee, add_member, phones

ADMIN = "/api/v1/admin/products"
MEMBER = "/api/v1/products"
IMAGE_TICKETS = "/api/v1/admin/product-images/upload-tickets"


def create(auth: AuthFixture, **fields: object) -> dict:
    response = auth.client.post(ADMIN, headers=bearer(auth.tokens.access_token),
                                json={"name": "护理礼包", "points_price": "680", **fields})
    assert response.status_code == 201, response.text
    return response.json()["data"]


def stock(auth: AuthFixture, product: str, delta: int, key: str):
    return auth.client.post(f"{ADMIN}/{product}/stock-adjustments",
                            headers={**bearer(auth.tokens.access_token), "Idempotency-Key": key},
                            json={"quantity_delta": delta, "reason": "盘点调整"})


def member_headers(auth: AuthFixture) -> dict[str, str]:
    with Session(auth.engine) as db:
        member_id = add_member(db)
        actor = db.get_one(Member, member_id).account_id
        db.commit()
    return bearer(auth.service.issue(actor, "member", "miniprogram").access_token)


def test_product_lifecycle_and_member_visibility(auth: AuthFixture, phones: None) -> None:
    headers = bearer(auth.tokens.access_token)
    viewer = member_headers(auth)
    row = create(auth, category="护理用品", sort_order=1)
    second = create(auth, name="儿童套装", category="儿童专区")
    admin = f"{ADMIN}/{row['id']}"
    member = f"{MEMBER}/{row['id']}"
    assert (row["status"], row["stock"], row["version"], row["per_user_monthly_limit"]) == ("draft", 0, 1, None)
    assert_error(auth.client.get(member, headers=viewer), 404, "NOT_FOUND")
    published = auth.client.patch(admin, headers=headers, json={
        "expected_version": 1, "status": "published", "per_user_monthly_limit": 2, "points_price": "9007199254740993",
    })
    assert published.status_code == 200, published.text
    assert published.json()["data"]["version"] == 2
    assert_error(auth.client.patch(admin, headers=headers, json={
        "expected_version": 1, "name": "stale",
    }), 409, "VERSION_CONFLICT")
    shown = auth.client.get(member, headers=viewer).json()["data"]
    assert shown["in_stock"] is False and shown["per_user_monthly_limit"] == 2
    assert shown["points_price"] == "9007199254740993"
    assert {"stock", "status", "cover_image_key", "image_keys", "version"}.isdisjoint(shown)
    listing = auth.client.get(MEMBER, headers=viewer, params={"category": "护理用品", "q": "礼包"}).json()["data"]
    assert [item["id"] for item in listing["items"]] == [row["id"]]
    assert auth.client.get(MEMBER, headers=viewer, params={"q": "儿童"}).json()["data"]["total"] == 0
    assert_error(auth.client.get(f"{MEMBER}/{second['id']}", headers=viewer), 404, "NOT_FOUND")
    assert stock(auth, row["id"], 7, "in").status_code == 201
    assert auth.client.get(member, headers=viewer).json()["data"]["in_stock"] is True
    kept = auth.client.patch(admin, headers=headers, json={"expected_version": 2, "description": "到店领取"})
    assert kept.json()["data"]["per_user_monthly_limit"] == 2
    cleared = auth.client.patch(admin, headers=headers, json={
        "expected_version": 3, "status": "off_shelf", "per_user_monthly_limit": None,
    })
    assert cleared.json()["data"]["per_user_monthly_limit"] is None
    assert cleared.json()["data"]["stock"] == 7
    assert_error(auth.client.get(member, headers=viewer), 404, "NOT_FOUND")
    assert auth.client.get(MEMBER, headers=viewer).json()["data"]["total"] == 0
    denied = auth.client.patch(admin, headers=headers, json={"expected_version": 4, "stock": 100})
    assert_error(denied, 422, "VALIDATION_ERROR")


def test_management_permissions_and_audit(auth: AuthFixture, phones: None) -> None:
    row = create(auth)
    for role in ("manager", "employee", "member"):
        if role == "member":
            headers = member_headers(auth)
        elif role == "employee":
            with Session(auth.engine) as db:
                actor, _ = add_employee(db)
                db.commit()
            headers = bearer(auth.service.issue(actor, "employee", "miniprogram").access_token)
        else:
            actor, _, _ = add_login_account(auth.engine, role="manager")
            headers = bearer(auth.service.issue(actor, "manager", "admin_web").access_token)
        read = auth.client.get(ADMIN, headers=headers)
        history = auth.client.get(f"{ADMIN}/{row['id']}/stock-records", headers=headers)
        assert read.status_code == history.status_code == (200 if role == "manager" else 403)
        for response in (
            auth.client.post(ADMIN, headers=headers, json={"name": "未授权", "points_price": "1"}),
            auth.client.patch(f"{ADMIN}/{row['id']}", headers=headers, json={"expected_version": 1, "status": "published"}),
            auth.client.post(IMAGE_TICKETS, headers=headers, json={"content_type": "image/png", "size": 1}),
            auth.client.post(f"{ADMIN}/{row['id']}/stock-adjustments", headers={**headers, "Idempotency-Key": "deny"},
                             json={"quantity_delta": 1, "reason": "未授权"}),
        ):
            assert_error(response, 403, "FORBIDDEN")
            with Session(auth.engine) as db:
                audit = db.scalars(select(OperationLog).where(
                    OperationLog.request_id == response.headers["X-Request-ID"],
                )).one()
                assert audit.action == "permission_denied"


def test_stock_is_atomic_idempotent_and_denies_negative_quantity(auth: AuthFixture) -> None:
    row = create(auth)
    other = create(auth)
    received = stock(auth, row["id"], 3, "receive")
    assert received.status_code == 201, received.text
    replayed = stock(auth, row["id"], 3, "receive")
    assert replayed.status_code == 200 and replayed.json()["data"] == received.json()["data"]
    assert_error(stock(auth, other["id"], 3, "receive"), 409, "IDEMPOTENCY_CONFLICT")
    assert_error(stock(auth, row["id"], -4, "insufficient"), 409, "STOCK_INSUFFICIENT")
    assert stock(auth, row["id"], -3, "insufficient").status_code == 201
    headers = bearer(auth.tokens.access_token)
    listing = auth.client.get(f"{ADMIN}/{row['id']}/stock-records", headers=headers).json()["data"]
    assert [(record["stock_before"], record["stock_after"]) for record in listing["items"]] == [(3, 0), (0, 3)]
    with Session(auth.engine) as db:
        audits = db.scalars(select(OperationLog).where(OperationLog.action == "stock_adjustment",
                                                       OperationLog.target_id == UUID(row["id"]))).all()
        assert len(audits) == 2


def test_concurrent_stock_decrements_and_duplicate_requests(auth: AuthFixture) -> None:
    id = create(auth)["id"]
    assert stock(auth, id, 5, "starting").status_code == 201

    def concurrent(deltas: tuple[tuple[int, str], tuple[int, str]]) -> list[int]:
        barrier = Barrier(2)

        def submit(entry: tuple[int, str]) -> int:
            barrier.wait(timeout=10)
            return stock(auth, id, *entry).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            return sorted(pool.map(submit, deltas))

    assert concurrent(((-4, "consume-a"), (-4, "consume-b"))) == [201, 409]
    assert concurrent(((4, "same"), (4, "same"))) == [200, 201]
    with Session(auth.engine) as db:
        assert db.get_one(Product, UUID(id)).stock == 5
        rows = db.scalars(select(ProductStockRecord).where(ProductStockRecord.product_id == UUID(id))).all()
        assert sorted(row.quantity_delta for row in rows) == [-4, 4, 5]


def test_audit_failure_rolls_back_stock_and_leaves_key_reusable(auth: AuthFixture) -> None:
    id = create(auth)["id"]

    def fail(_mapper, _conn, log):
        if log.action == "stock_adjustment":
            raise RuntimeError("forced audit failure")

    event.listen(OperationLog, "before_insert", fail)
    try:
        failed = stock(auth, id, 3, "rollback")
    finally:
        event.remove(OperationLog, "before_insert", fail)
    assert_error(failed, 500, "INTERNAL_ERROR")
    with Session(auth.engine) as db:
        assert db.get_one(Product, UUID(id)).stock == 0
        assert not db.scalars(select(ProductStockRecord).where(ProductStockRecord.product_id == UUID(id))).all()
    assert stock(auth, id, 3, "rollback").status_code == 201


def test_image_ticket_is_bound_to_admin_and_only_uploaded_keys_can_be_saved(auth: AuthFixture, tmp_path: Path) -> None:
    app.state.auth_settings.product_image_directory = tmp_path
    headers = bearer(auth.tokens.access_token)
    image = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC")
    issued = auth.client.post(IMAGE_TICKETS, headers=headers, json={"content_type": "image/png", "size": len(image)})
    assert issued.status_code == 201, issued.text
    ticket = issued.json()["data"]
    cover = {"name": "礼包", "points_price": "1", "cover_image_key": ticket["object_key"]}
    assert_error(auth.client.post(ADMIN, headers=headers, json=cover), 422, "INVALID_IMAGE")
    actor, _, _ = add_login_account(auth.engine, role="admin")
    upload_headers = {"Content-Type": "image/png", "X-Upload-Token": ticket["upload_token"]}
    denied = auth.client.put(ticket["upload_url"], content=image,
                             headers={**bearer(auth.service.issue(actor, "admin", "admin_web").access_token), **upload_headers})
    assert_error(denied, 403, "INVALID_UPLOAD_TICKET")
    assert_error(auth.client.put(ticket["upload_url"], content=b"x" * len(image),
                                 headers={**headers, **upload_headers}), 422, "INVALID_IMAGE")
    for invalid in (image[:-1], image + b"x", image[:8] + bytes(len(image) - 8)):
        assert_error(auth.client.put(ticket["upload_url"], content=invalid,
                                     headers={**headers, **upload_headers}), 422, "INVALID_IMAGE")
    sent = auth.client.put(ticket["upload_url"], content=image, headers={**headers, **upload_headers})
    assert sent.status_code == 200, sent.text
    assert_error(auth.client.put(ticket["upload_url"], content=image,
                                 headers={**headers, **upload_headers}), 403, "INVALID_UPLOAD_TICKET")
    row = auth.client.post(ADMIN, headers=headers, json=cover)
    assert row.status_code == 201, row.text
    served = auth.client.get(row.json()["data"]["cover_url"])
    assert served.content == image and served.headers["content-type"] == "image/png"


def test_stock_key_scope_and_cross_product_race(auth: AuthFixture) -> None:
    ids = [create(auth)["id"] for _ in range(2)]
    barrier = Barrier(2)

    def submit(product: str) -> int:
        barrier.wait(timeout=10)
        return stock(auth, product, 2, "shared").status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, ids))
    assert sorted(responses) == [201, 409]
    winner = ids[responses.index(201)]
    assert_error(stock(auth, winner, 3, "shared"), 409, "IDEMPOTENCY_CONFLICT")
    url = f"{ADMIN}/{winner}/stock-adjustments"
    payload = {"quantity_delta": 2, "reason": " 盘点调整 "}
    headers = {**bearer(auth.tokens.access_token), "Idempotency-Key": "shared"}
    assert auth.client.post(url, headers=headers, json=payload).status_code == 200
    actor, _, _ = add_login_account(auth.engine, role="admin")
    headers.update(bearer(auth.service.issue(actor, "admin", "admin_web").access_token))
    assert auth.client.post(url, headers=headers, json=payload).status_code == 201
    with Session(auth.engine) as db:
        for product in ids:
            expected = 4 if product == winner else 0
            assert db.get_one(Product, UUID(product)).stock == expected
            records = db.scalars(select(ProductStockRecord).where(ProductStockRecord.product_id == UUID(product))).all()
            assert sum(record.quantity_delta for record in records) == expected
