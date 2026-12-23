import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import grpc
from fastapi import FastAPI

import dispatcher_pb2_grpc
from cache import create_cache
from database import apply_migration, create_retrying_pool
from routes.auth import get_jwt_secret
from routes import events, orders, tickets, users
from expiration import expiration_minutes, expire_unpaid_orders_forever
from recovery import retry_paid_orders_without_pdfs


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_jwt_secret()
    order_expiration = expiration_minutes()
    app.state.db = await create_retrying_pool(
        host=os.getenv("PGHOST", "postgres"),
        port=int(os.getenv("PGPORT", "5432")),
        database=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
        min_size=1,
        max_size=10,
        timeout=5,
    )
    migration_path = Path(__file__).parent / "migrations" / "004_api_request_keys.sql"
    await apply_migration(app.state.db, migration_path.read_text(encoding="utf-8"))
    app.state.cache = create_cache()
    await app.state.cache.ping()
    dispatcher_channel = grpc.aio.insecure_channel(
        os.getenv("DISPATCHER_ADDR", "nlb-dispatcher:50051")
    )
    app.state.dispatcher = dispatcher_pb2_grpc.DispatcherServiceStub(
        dispatcher_channel
    )
    background_tasks = [
        asyncio.create_task(
            retry_paid_orders_without_pdfs(app.state.db, app.state.dispatcher),
            name="paid-order-job-recovery",
        ),
        asyncio.create_task(
            expire_unpaid_orders_forever(
                app.state.db, app.state.cache, order_expiration
            ),
            name="unpaid-order-expiration",
        ),
    ]
    try:
        yield
    finally:
        for task in background_tasks:
            task.cancel()
        await asyncio.gather(*background_tasks, return_exceptions=True)
        await dispatcher_channel.close()
        await app.state.cache.close()
        await app.state.db.close()


app = FastAPI(title="Concert API", lifespan=lifespan)
app.include_router(events.router, prefix="/events", tags=["events"])
app.include_router(tickets.router, prefix="/tickets", tags=["tickets"])
app.include_router(orders.router, prefix="/orders", tags=["orders"])
app.include_router(users.router, prefix="/users", tags=["users"])


@app.get("/health")
async def health():
    return {"status": "ok"}
