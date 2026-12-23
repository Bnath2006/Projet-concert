import asyncio

import dispatcher_pb2
import grpc

from recovery import submit_paid_orders_without_pdfs


class FakeDatabase:
    def __init__(self, order_ids):
        self.order_ids = order_ids
        self.queries = []
        self.restored = []

    async def fetch(self, query, last_order_id, limit):
        self.queries.append((query, last_order_id, limit))
        return [
            {"id": order_id}
            for order_id in self.order_ids
            if order_id > last_order_id
        ][:limit]


    async def fetchrow(self, query, pdf_path, order_id):
        assert "pdf_path IS NULL" in query
        self.restored.append((order_id, pdf_path))
        return {"id": order_id}


class FakeDispatcher:
    def __init__(self, failing_order_ids=(), failure_code=grpc.StatusCode.UNAVAILABLE):
        self.failing_order_ids = set(failing_order_ids)
        self.failure_code = failure_code
        self.order_ids = []
        self.state = dispatcher_pb2.JOB_STATE_PENDING

    async def SubmitJob(self, request, timeout):
        assert timeout == 3
        self.order_ids.append(request.order_id)
        if request.order_id in self.failing_order_ids:
            raise grpc.aio.AioRpcError(
                self.failure_code,
                initial_metadata=(),
                trailing_metadata=(),
                details="dispatcher unavailable",
            )
        return dispatcher_pb2.SubmitJobResponse(
            job_id=f"job-{request.order_id}",
            state=self.state,
        )

    async def GetJobStatus(self, request, timeout):
        assert timeout == 3
        return dispatcher_pb2.JobStatus(
            job_id=request.job_id,
            state=self.state,
            pdf_path="tickets/order_7.pdf",
        )


def test_recovery_submits_each_paid_order_missing_a_pdf(monkeypatch):
    monkeypatch.setattr("recovery.RECOVERY_BATCH_SIZE", 2)
    db = FakeDatabase([1, 3, 5])
    dispatcher = FakeDispatcher()

    submitted = asyncio.run(submit_paid_orders_without_pdfs(db, dispatcher))

    assert submitted == 3
    assert dispatcher.order_ids == [1, 3, 5]
    assert [query[1] for query in db.queries] == [0, 3, 5]
    assert all("status = 'paid'" in query[0] for query in db.queries)
    assert all("pdf_path IS NULL" in query[0] for query in db.queries)


def test_recovery_continues_after_a_dispatcher_error():
    db = FakeDatabase([2, 4])
    dispatcher = FakeDispatcher(
        failing_order_ids={2},
        failure_code=grpc.StatusCode.INVALID_ARGUMENT,
    )

    submitted = asyncio.run(submit_paid_orders_without_pdfs(db, dispatcher))

    assert submitted == 1
    assert dispatcher.order_ids == [2, 4]


def test_recovery_stops_batch_when_dispatcher_is_unavailable():
    db = FakeDatabase([2, 4])
    dispatcher = FakeDispatcher(failing_order_ids={2})

    submitted = asyncio.run(submit_paid_orders_without_pdfs(db, dispatcher))

    assert submitted == 0
    assert dispatcher.order_ids == [2]


def test_recovery_does_nothing_when_no_orders_are_waiting():
    db = FakeDatabase([])
    dispatcher = FakeDispatcher()

    submitted = asyncio.run(submit_paid_orders_without_pdfs(db, dispatcher))

    assert submitted == 0
    assert dispatcher.order_ids == []


def test_recovery_restores_a_pdf_path_lost_during_a_database_failover():
    db = FakeDatabase([7])
    dispatcher = FakeDispatcher()
    dispatcher.state = dispatcher_pb2.JOB_STATE_COMPLETED

    asyncio.run(submit_paid_orders_without_pdfs(db, dispatcher))

    assert db.restored == [(7, "tickets/order_7.pdf")]


def test_recovery_leaves_pending_jobs_untouched():
    db = FakeDatabase([7])

    asyncio.run(submit_paid_orders_without_pdfs(db, FakeDispatcher()))

    assert db.restored == []
