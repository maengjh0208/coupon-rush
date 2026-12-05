import pytest
from sqlalchemy import insert, select

from coupon_rush.tables import coupon, coupon_issue, issue_request
from coupon_rush.worker import process_pending

pytestmark = pytest.mark.anyio


async def test_process_pending_marks_request_issued(test_engine, coupon_id):
    user_id = 7
    async with test_engine.begin() as conn:
        await conn.execute(insert(issue_request).values(coupon_id=coupon_id, user_id=user_id))

    async with test_engine.begin() as conn:
        await process_pending(conn)

    async with test_engine.connect() as conn:
        status = (
            await conn.execute(
                select(issue_request.c.status).where(
                    issue_request.c.coupon_id == coupon_id, issue_request.c.user_id == user_id
                )
            )
        ).scalar_one()

    assert status == "issued"


async def test_process_pending_creates_issue_row(test_engine, coupon_id):
    user_id = 7
    async with test_engine.begin() as conn:
        await conn.execute(insert(issue_request).values(coupon_id=coupon_id, user_id=user_id))

    async with test_engine.begin() as conn:
        await process_pending(conn)

    async with test_engine.connect() as conn:
        rows = (await conn.execute(select(coupon_issue.c.coupon_id, coupon_issue.c.user_id))).all()

    assert rows == [(coupon_id, user_id)]


async def test_process_pending_increments_issued_quantity(test_engine, coupon_id):
    async with test_engine.begin() as conn:
        await conn.execute(insert(issue_request).values(coupon_id=coupon_id, user_id=7))

    async with test_engine.begin() as conn:
        await process_pending(conn)

    async with test_engine.connect() as conn:
        issued_quantity = (
            await conn.execute(select(coupon.c.issued_quantity).where(coupon.c.id == coupon_id))
        ).scalar_one()

    assert issued_quantity == 1


async def test_process_pending_marks_sold_out_when_no_stock(test_engine, create_coupon):
    user_id = 7
    coupon_id = await create_coupon(total_quantity=0)

    async with test_engine.begin() as conn:
        await conn.execute(insert(issue_request).values(coupon_id=coupon_id, user_id=user_id))

    async with test_engine.begin() as conn:
        await process_pending(conn)

    async with test_engine.connect() as conn:
        status = (
            await conn.execute(
                select(issue_request.c.status).where(
                    issue_request.c.coupon_id == coupon_id, issue_request.c.user_id == user_id
                )
            )
        ).scalar_one()
        assert status == "sold_out"

        rows = (await conn.execute(select(coupon_issue))).all()
        assert rows == []


async def test_process_pending_returns_zero_when_no_pending(test_engine, coupon_id):
    async with test_engine.begin() as conn:
        assert await process_pending(conn) == 0


async def test_process_pending_returns_processed_count_when_processed(test_engine, coupon_id):
    async with test_engine.begin() as conn:
        await conn.execute(insert(issue_request).values(coupon_id=coupon_id, user_id=7))

    async with test_engine.begin() as conn:
        assert await process_pending(conn) == 1


async def test_process_pending_issues_all_requests_in_one_call(test_engine, coupon_id):
    async with test_engine.begin() as conn:
        await conn.execute(
            insert(issue_request),
            [
                {"coupon_id": coupon_id, "user_id": 1},
                {"coupon_id": coupon_id, "user_id": 2},
            ],
        )

    async with test_engine.begin() as conn:
        assert await process_pending(conn) == 2

    async with test_engine.connect() as conn:
        issued_quantity = (
            await conn.execute(select(coupon.c.issued_quantity).where(coupon.c.id == coupon_id))
        ).scalar_one()

        assert issued_quantity == 2


async def test_process_pending_issues_in_request_order_when_stock_runs_out(test_engine, create_coupon):
    coupon_id = await create_coupon(total_quantity=1)

    async with test_engine.begin() as conn:
        await conn.execute(
            insert(issue_request),
            [
                {"coupon_id": coupon_id, "user_id": 1},
                {"coupon_id": coupon_id, "user_id": 2},
            ],
        )

    async with test_engine.begin() as conn:
        assert await process_pending(conn) == 2

    async with test_engine.connect() as conn:
        rows = (
            await conn.execute(
                select(issue_request.c.user_id, issue_request.c.status).order_by(issue_request.c.user_id)
            )
        ).all()

    assert rows == [(1, "issued"), (2, "sold_out")]


async def test_process_pending_counts_each_coupon_separately(test_engine, create_coupon):
    coupon_1 = await create_coupon()
    coupon_2 = await create_coupon()

    async with test_engine.begin() as conn:
        await conn.execute(
            insert(issue_request),
            [
                {"coupon_id": coupon_1, "user_id": 1},
                {"coupon_id": coupon_1, "user_id": 2},
                {"coupon_id": coupon_2, "user_id": 1},
                {"coupon_id": coupon_2, "user_id": 2},
                {"coupon_id": coupon_2, "user_id": 3},
            ],
        )

    async with test_engine.begin() as conn:
        await process_pending(conn)

    async with test_engine.connect() as conn:
        rows = (await conn.execute(select(coupon.c.id, coupon.c.issued_quantity).order_by(coupon.c.id))).all()

    assert rows == [(coupon_1, 2), (coupon_2, 3)]
