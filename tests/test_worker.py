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


async def test_process_pending_returns_false_when_no_pending(test_engine, coupon_id):
    async with test_engine.begin() as conn:
        assert await process_pending(conn) is False


async def test_process_pending_returns_true_when_processed(test_engine, coupon_id):
    async with test_engine.begin() as conn:
        await conn.execute(insert(issue_request).values(coupon_id=coupon_id, user_id=7))

    async with test_engine.begin() as conn:
        assert await process_pending(conn) is True
