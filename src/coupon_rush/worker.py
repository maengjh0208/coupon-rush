import asyncio
import os
from collections import defaultdict

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from coupon_rush.tables import coupon, coupon_issue, issue_request

POLL_INTERVAL_SECONDS = 1
BATCH_SIZE = 100


async def process_pending(conn: AsyncConnection) -> int:
    """
    pending을 최대 BATCH_SIZE건 처리하고, 처리한 건수를 반환한다
    """
    # 1. pending N건을 id 순으로 가져온다 (partial index 사용)
    pending_requests = (
        await conn.execute(
            select(issue_request.c.id, issue_request.c.coupon_id, issue_request.c.user_id)
            .where(issue_request.c.status == "pending")
            .order_by(issue_request.c.id)
            .limit(BATCH_SIZE)
        )
    ).all()

    if not pending_requests:
        return 0

    # 2. 쿠폰별로 나눈다
    coupon_group = defaultdict(list)
    for row in pending_requests:
        coupon_group[row.coupon_id].append(row)

    for coupon_id, group in coupon_group.items():
        # 3. 쿠폰 row를 잠그고 재고를 읽는다. (FOR NO KEY UPDATE LOCK: POST의 FK 검사(KEY SHARE)를 막지 않음)
        stock = (
            await conn.execute(
                select(coupon.c.total_quantity, coupon.c.issued_quantity)
                .where(coupon.c.id == coupon_id)
                .with_for_update(key_share=True)
            )
        ).one()

        # 4. 선착순으로 자른다
        remaining = max(stock.total_quantity - stock.issued_quantity, 0)
        winners, losers = group[:remaining], group[remaining:]

        # 5. UPDATE를 INSERT보다 먼저 (FK KEY SHARE / MultiXact)
        if winners:
            await conn.execute(
                update(coupon)
                .where(coupon.c.id == coupon_id)
                .values(issued_quantity=coupon.c.issued_quantity + len(winners))
            )

            await conn.execute(
                insert(coupon_issue),
                [{"coupon_id": r.coupon_id, "user_id": r.user_id} for r in winners],
            )

            await conn.execute(
                update(issue_request).where(issue_request.c.id.in_([r.id for r in winners])).values(status="issued")
            )

        if losers:
            await conn.execute(
                update(issue_request).where(issue_request.c.id.in_([r.id for r in losers])).values(status="sold_out")
            )

    return len(pending_requests)


async def main() -> None:
    engine = create_async_engine(os.environ["DATABASE_URL"])

    while True:
        async with engine.begin() as conn:
            processed = await process_pending(conn)
        if not processed:
            await asyncio.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
