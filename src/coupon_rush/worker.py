from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from coupon_rush.tables import coupon, coupon_issue, issue_request


async def process_pending(conn: AsyncConnection) -> None:
    """
    pending 하나 가져와서 처리한다. 루프 없이 한번만.
    """
    request = (
        await conn.execute(
            select(issue_request.c.id, issue_request.c.coupon_id, issue_request.c.user_id)
            .where(issue_request.c.status == "pending")
            .order_by(issue_request.c.id)
            .limit(1)
        )
    ).one_or_none()

    if request is None:
        return

    # UPDATE를 INSERT보다 먼저: INSERT가 먼저면 FK 검사의 KEY SHARE가 hot row에 몰려 MultiXact 경합
    updated_coupon = await conn.execute(
        update(coupon)
        .where(coupon.c.id == request.coupon_id, coupon.c.total_quantity > coupon.c.issued_quantity)
        .values(issued_quantity=coupon.c.issued_quantity + 1)
    )

    if updated_coupon.rowcount == 0:
        await conn.execute(update(issue_request).where(issue_request.c.id == request.id).values(status="sold_out"))
        return

    await conn.execute(insert(coupon_issue).values(coupon_id=request.coupon_id, user_id=request.user_id))
    await conn.execute(update(issue_request).where(issue_request.c.id == request.id).values(status="issued"))
