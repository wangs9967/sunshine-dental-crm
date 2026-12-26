import os
import secrets
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import URL, create_engine, inspect, insert, select, update
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, OperationalError

from app.db.models import (
    Account, Base, ConsumptionPointsEvent, ExchangeOrder, Member, OperationLog, PointsAccount, PointsRecord,
    PointsRequestIdempotency, Product, RedemptionCredential,
)

BACKEND = Path(__file__).resolve().parents[1]
FROZEN_SQL = BACKEND.parent / "sql" / "database-v1.sql"
REVISION = "0001_frozen_schema"
POINTS_REVISION = "0002_consumption_points"
POINTS_TABLES = {"consumption_points_events", "points_request_idempotencies"}
SNAPSHOT = BACKEND / "alembic" / "versions" / f"{REVISION}.sql"


def test_frozen_revision_snapshot() -> None:
    assert SNAPSHOT.read_text(encoding="utf-8") == FROZEN_SQL.read_text(encoding="utf-8")
    frozen_tables = [table for table in Base.metadata.tables.values() if table.name not in POINTS_TABLES]
    assert len(frozen_tables) == 18
    assert sum(len(table.columns) for table in frozen_tables) == 186
    assert POINTS_TABLES <= set(Base.metadata.tables)


@pytest.fixture
def isolated_postgres() -> Iterator[tuple[Engine, Engine, Engine]]:
    if os.environ.get("SUNSHINE_TEST_POSTGRES") != "1":
        pytest.skip("Set SUNSHINE_TEST_POSTGRES=1 to start a disposable PostgreSQL 16 container")

    password = secrets.token_urlsafe(24)
    container = subprocess.check_output(
        [
            "docker", "run", "--rm", "-d", "-p", "127.0.0.1::5432",
            "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=sunshine_migration_test",
            os.environ.get("SUNSHINE_TEST_POSTGRES_IMAGE", "postgres:16"),
        ],
        env={**os.environ, "POSTGRES_PASSWORD": password},
        text=True,
        timeout=120,
    ).strip()

    engines: list[Engine] = []
    try:
        port = int(subprocess.check_output(
            ["docker", "port", container, "5432/tcp"], text=True, timeout=15,
        ).strip().rsplit(":", 1)[1])
        url = URL.create(
            "postgresql+psycopg", username="postgres", password=password,
            host="127.0.0.1", port=port, database="sunshine_migration_test",
        )
        engine = create_engine(url, connect_args={"connect_timeout": 2})
        engines.append(engine)
        deadline = time.monotonic() + 45
        while True:
            try:
                with engine.connect() as connection:
                    version = int(connection.exec_driver_sql("SHOW server_version_num").scalar_one())
                break
            except OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
        assert 160000 <= version < 170000
        print(f"Isolated PostgreSQL server_version_num={version}")

        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE sunshine_ddl_reference")
            connection.exec_driver_sql("CREATE DATABASE sunshine_orm_reference")
        reference = create_engine(url.set(database="sunshine_ddl_reference"))
        orm = create_engine(url.set(database="sunshine_orm_reference"))
        engines.extend((reference, orm))
        yield engine, reference, orm
    finally:
        for engine in engines:
            engine.dispose()
        subprocess.run(["docker", "stop", container], check=True, capture_output=True, timeout=30)


def run_alembic(engine: Engine, *arguments: str) -> str:
    url = engine.url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=BACKEND,
        env={
            **os.environ,
            "POSTGRES_HOST": str(url.host),
            "POSTGRES_PORT": str(url.port),
            "POSTGRES_DB": str(url.database),
            "POSTGRES_USER": str(url.username),
            "POSTGRES_PASSWORD": str(url.password),
            "BUSINESS_TIMEZONE": "Asia/Shanghai",
            "PYTHONIOENCODING": "utf-8",
        },
        capture_output=True, encoding="utf-8", timeout=45,
    )
    assert result.returncode == 0, result.stderr.replace(str(url.password), "[redacted]")
    return result.stdout


def read_schema(connection: Connection) -> dict[str, list[tuple]]:
    # Use PostgreSQL's canonical definitions, including index predicates, INCLUDE,
    # column order, server defaults, FK actions, and trigger/function bodies.
    queries = {
        "tables": """
            SELECT c.relname FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
              AND c.relname <> 'alembic_version' ORDER BY 1
        """,
        "columns": """
            SELECT c.relname, a.attnum, a.attname, format_type(a.atttypid, a.atttypmod),
                   a.attnotnull, pg_get_expr(d.adbin, d.adrelid)
            FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
            LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
              AND c.relname <> 'alembic_version' AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY 1, 2
        """,
        "constraints": """
            SELECT c.relname, p.conname, p.contype, pg_get_constraintdef(p.oid)
            FROM pg_constraint p JOIN pg_class c ON c.oid = p.conrelid
            WHERE c.relnamespace = 'public'::regnamespace AND c.relname <> 'alembic_version'
            ORDER BY 1, 2
        """,
        "indexes": """
            SELECT c.relname, i.relname, pg_get_indexdef(x.indexrelid)
            FROM pg_index x JOIN pg_class c ON c.oid = x.indrelid
            JOIN pg_class i ON i.oid = x.indexrelid
            WHERE c.relnamespace = 'public'::regnamespace AND c.relname <> 'alembic_version'
              AND NOT EXISTS (SELECT FROM pg_constraint p
                              WHERE p.conindid = x.indexrelid AND p.contype IN ('p', 'u'))
            ORDER BY 1, 2
        """,
        "triggers": """
            SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid), t.tgenabled
            FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
            WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal
            ORDER BY 1, 2
        """,
        "functions": """
            SELECT p.proname, pg_get_functiondef(p.oid) FROM pg_proc p
            WHERE p.pronamespace = 'public'::regnamespace ORDER BY 1, 2
        """,
    }
    return {
        name: [tuple(row) for row in connection.exec_driver_sql(query)]
        for name, query in queries.items()
    }


def assert_ledger_triggers(connection: Connection, *tables: str) -> None:
    for table in tables:
        for sql in (
            f"UPDATE {table} SET id = id WHERE false",
            f"DELETE FROM {table} WHERE false",
            # Include dependent tables so PostgreSQL reaches the append-only trigger.
            f"TRUNCATE {table} CASCADE",
        ):
            with pytest.raises(DBAPIError) as caught, connection.begin_nested():
                connection.exec_driver_sql(sql)
            assert getattr(caught.value.orig, "sqlstate", None) == "55000"
            assert f"Ledger {table} is append-only" in str(caught.value.orig)


def assert_redemption_constraints(connection: Connection) -> None:
    issued_at = datetime(2026, 11, 19, 4, tzinfo=UTC)
    expires_at = issued_at + timedelta(minutes=2)
    account_id = connection.execute(insert(Account).returning(Account.id)).scalar_one()
    member_id = connection.execute(insert(Member).values(
        account_id=account_id, member_no="test-member", name="Test Member",
        birthday=date(2000, 1, 1), phone_ciphertext=b"test", phone_search_hash=b"test",
        register_source="direct",
    ).returning(Member.id)).scalar_one()
    product_id = connection.execute(insert(Product).values(
        name="Test Product", points_price=1,
    ).returning(Product.id)).scalar_one()
    order_id = connection.execute(insert(ExchangeOrder).values(
        order_no="test-order", member_id=member_id, product_id=product_id,
        product_snapshot={}, points_cost_total=1, idempotency_key="test-request",
        request_fingerprint=bytes(32), created_at=issued_at,
    ).returning(ExchangeOrder.id)).scalar_one()
    issue = insert(RedemptionCredential).values(
        exchange_order_id=order_id, issued_at=issued_at, expires_at=expires_at,
    ).returning(RedemptionCredential.id)
    first = connection.execute(issue.values(token_hash=b"a" * 32)).scalar_one()
    with pytest.raises(DBAPIError, match="uq_credentials_unclosed_order"), connection.begin_nested():
        connection.execute(issue.values(token_hash=b"b" * 32))

    consume = update(RedemptionCredential).values(
        consumed_at=issued_at + timedelta(seconds=1), consumed_by_account_id=account_id,
    )
    connection.execute(consume.where(RedemptionCredential.id == first))
    second = connection.execute(issue.values(token_hash=b"b" * 32)).scalar_one()
    with pytest.raises(DBAPIError, match="uq_credentials_consumed_order"), connection.begin_nested():
        connection.execute(consume.where(RedemptionCredential.id == second))


def assert_consumption_points_constraints(
    connection: Connection, member_id: UUID, operator_id: UUID, record_id: UUID,
) -> None:
    event = insert(ConsumptionPointsEvent).returning(ConsumptionPointsEvent.id)
    credit = {
        "event_type": "credit", "amount_cents": 100, "member_id": member_id,
        "operator_account_id": operator_id, "consumption_reference": "receipt-1",
        "delta_points": 10, "points_record_id": record_id,
    }
    credit_id = connection.execute(event.values(**credit)).scalar_one()
    other_credit_id = connection.execute(event.values(**{
        **credit, "consumption_reference": "receipt-2", "amount_cents": 9,
        "delta_points": 0, "points_record_id": None,
    })).scalar_one()
    refund = {
        "event_type": "refund", "amount_cents": 1, "member_id": member_id,
        "operator_account_id": operator_id, "refund_reference": "refund-1",
        "delta_points": 0, "original_credit_id": credit_id,
    }
    refund_id = connection.execute(event.values(**refund)).scalar_one()
    connection.execute(event.values(**{**refund, "original_credit_id": other_credit_id}))

    for values, constraint in (
        ({**credit, "consumption_reference": "receipt-2", "delta_points": 0, "points_record_id": None},
         "uq_consumption_points_credit_reference"),
        ({**credit, "consumption_reference": "receipt-3"}, "uq_consumption_points_record"),
        (refund, "uq_consumption_points_refund_reference"),
        ({**refund, "amount_cents": 0}, "ck_consumption_points_amount"),
        ({**refund, "event_type": "unknown"}, "ck_consumption_points_event_shape"),
        ({**refund, "refund_reference": None}, "ck_consumption_points_event_shape"),
        ({**refund, "refund_reference": " \t"}, "ck_consumption_points_event_shape"),
        ({**refund, "original_credit_id": None}, "ck_consumption_points_event_shape"),
        ({**refund, "original_credit_id": uuid4()}, "fk_consumption_points_original"),
        ({**credit, "delta_points": -10}, "ck_consumption_points_event_shape"),
        ({**refund, "delta_points": 1, "points_record_id": record_id}, "ck_consumption_points_event_shape"),
        ({**refund, "delta_points": -1}, "ck_consumption_points_record_link"),
        ({**refund, "points_record_id": record_id}, "ck_consumption_points_record_link"),
    ):
        with pytest.raises(DBAPIError, match=constraint), connection.begin_nested():
            connection.execute(event.values(**values))

    request = insert(PointsRequestIdempotency)
    binding = {
        "operation": "credit", "actor_account_id": operator_id, "idempotency_key": "Key.1",
        "request_fingerprint": bytes(32), "event_id": credit_id,
    }
    connection.execute(request.values(**binding))
    connection.execute(request.values(**{**binding, "idempotency_key": "key.1"}))
    connection.execute(request.values(**{**binding, "operation": "refund", "event_id": refund_id}))
    other_operator = connection.execute(insert(Account).returning(Account.id)).scalar_one()
    connection.execute(request.values(**{**binding, "actor_account_id": other_operator}))
    assert len(connection.scalars(
        select(PointsRequestIdempotency.id).where(PointsRequestIdempotency.event_id == credit_id),
    ).all()) == 3

    for values, constraint in (
        (binding, "uq_points_request_scope"),
        ({**binding, "operation": "adjust"}, "ck_points_request_operation"),
        ({**binding, "idempotency_key": "bad key"}, "ck_points_request_key_format"),
        ({**binding, "idempotency_key": "bad-fingerprint", "request_fingerprint": bytes(31)},
         "ck_points_request_fingerprint_size"),
        ({**binding, "idempotency_key": "missing-event", "event_id": uuid4()}, "fk_points_request_event"),
    ):
        with pytest.raises(DBAPIError, match=constraint), connection.begin_nested():
            connection.execute(request.values(**values))


def test_upgrade_rollback_and_schema_parity(isolated_postgres: tuple[Engine, Engine, Engine]) -> None:
    migrated, reference, orm = isolated_postgres
    with reference.begin() as connection:
        connection.exec_driver_sql(FROZEN_SQL.read_text(encoding="utf-8"), execution_options={"no_parameters": True})
        expected = read_schema(connection)
    assert len(expected["tables"]) == 18
    assert len(expected["columns"]) == 186
    assert Counter(row[2] for row in expected["constraints"]) == {"p": 18, "f": 32, "c": 18, "u": 19}
    assert len(expected["indexes"]) == 23
    assert len(expected["triggers"]) == 2
    assert [row[0] for row in expected["functions"]] == ["reject_ledger_mutation"]

    with orm.begin() as connection:
        Base.metadata.create_all(connection)
        orm_schema = read_schema(connection)
    offline_sql = run_alembic(migrated, "upgrade", "head", "--sql")
    assert "RAISE EXCEPTION 'Ledger % is append-only'" in offline_sql
    assert "CREATE TRIGGER stock_records_append_only" in offline_sql
    assert "CREATE TRIGGER consumption_points_events_append_only" in offline_sql

    run_alembic(migrated, "upgrade", REVISION)
    with migrated.begin() as connection:
        assert read_schema(connection) == expected
        account_id = connection.execute(insert(Account).returning(Account.id)).scalar_one()
        member_id = connection.execute(insert(Member).values(
            account_id=account_id, member_no="points-member", name="Points Member",
            birthday=date(2000, 1, 1), phone_ciphertext=b"test", phone_search_hash=b"test",
            register_source="direct",
        ).returning(Member.id)).scalar_one()
        connection.execute(insert(PointsAccount).values(member_id=member_id, balance=10, total_earned=10))
        record_id = connection.execute(insert(PointsRecord).values(
            member_id=member_id, delta_points=10, balance_before=0, balance_after=10, record_type="earn",
            source_type="legacy", idempotency_key="legacy-credit", request_fingerprint=bytes(32),
        ).returning(PointsRecord.id)).scalar_one()
        connection.execute(insert(OperationLog).values(
            actor_account_id=account_id, actor_role="admin", action="legacy_test", module="points",
        ))
        tables_with_data = (Account, Member, PointsAccount, PointsRecord, OperationLog)
        existing_rows = [connection.execute(select(table)).all() for table in tables_with_data]

    run_alembic(migrated, "upgrade", "head")
    assert POINTS_REVISION in run_alembic(migrated, "current")
    run_alembic(migrated, "check")
    run_alembic(migrated, "upgrade", "head")
    with migrated.connect() as connection:
        head = read_schema(connection)
        for section in ("tables", "columns", "constraints", "indexes"):
            assert head[section] == orm_schema[section], section
        for section, rows in head.items():
            assert [row for row in rows if row[0] not in POINTS_TABLES] == expected[section], section
        assert {name for (name,) in head["tables"]} - {name for (name,) in expected["tables"]} == POINTS_TABLES
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalars().all() == [POINTS_REVISION]
        assert [connection.execute(select(table)).all() for table in tables_with_data] == existing_rows
        assert_ledger_triggers(connection, "points_records", "product_stock_records", "consumption_points_events")
        assert_redemption_constraints(connection)
        assert_consumption_points_constraints(connection, member_id, account_id, record_id)

    run_alembic(migrated, "downgrade", REVISION)
    assert REVISION in run_alembic(migrated, "current")
    with migrated.connect() as connection:
        assert read_schema(connection) == expected
        assert [connection.execute(select(table)).all() for table in tables_with_data] == existing_rows

    run_alembic(migrated, "downgrade", "base")
    with migrated.connect() as connection:
        assert all(not objects for objects in read_schema(connection).values())
        assert inspect(connection).get_table_names(schema="public") == ["alembic_version"]
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").first() is None

    run_alembic(migrated, "upgrade", "head")
    assert POINTS_REVISION in run_alembic(migrated, "current")
    with migrated.connect() as connection:
        assert read_schema(connection) == head
