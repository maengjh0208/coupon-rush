from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from coupon_rush.tables import issue_request


async def process_pending(conn: AsyncConnection) -> None:
    """
    pending 하나 가져와서 처리한다. 루프 없이 한번만.
    """
    result = await conn.execute(
        select(issue_request.c.id).where(issue_request.c.status == "pending").order_by(issue_request.c.id).limit(1)
    )
    request_id = result.scalar_one_or_none()
    if request_id is None:
        return

    await conn.execute(update(issue_request).where(issue_request.c.id == request_id).values(status="issued"))
