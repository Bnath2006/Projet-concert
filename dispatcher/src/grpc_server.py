"""gRPC : API -> dispatcher."""
from concurrent import futures

import grpc
from redis.exceptions import RedisError

import dispatcher_pb2
import dispatcher_pb2_grpc
from jobs import JobError, JobQueue

STATES = {
    "pending": dispatcher_pb2.JOB_STATE_PENDING,
    "processing": dispatcher_pb2.JOB_STATE_PROCESSING,
    "completed": dispatcher_pb2.JOB_STATE_COMPLETED,
    "failed": dispatcher_pb2.JOB_STATE_FAILED,
}
CODES = {
    "INVALID_ARGUMENT": grpc.StatusCode.INVALID_ARGUMENT,
    "NOT_FOUND": grpc.StatusCode.NOT_FOUND,
    "FAILED_PRECONDITION": grpc.StatusCode.FAILED_PRECONDITION,
    "UNAVAILABLE": grpc.StatusCode.UNAVAILABLE,
}


class DispatcherServicer(dispatcher_pb2_grpc.DispatcherServiceServicer):
    def __init__(self, queue: JobQueue):
        self.queue = queue

    @staticmethod
    def _job_status(job_id: str, job: dict) -> dispatcher_pb2.JobStatus:
        return dispatcher_pb2.JobStatus(
            job_id=job_id,
            order_id=int(job["order_id"]),
            state=STATES.get(job["status"], dispatcher_pb2.JOB_STATE_UNSPECIFIED),
            worker_id=job.get("worker_id", ""),
            attempt=int(job.get("attempt", 0)),
            error_message=job.get("error_message", ""),
            pdf_path=job.get("pdf_path", ""),
            created_at=int(job.get("created_at", 0)),
            updated_at=int(job.get("updated_at", 0)),
        )

    def SubmitJob(self, request, context):
        if request.order_id <= 0:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "order_id invalide")
        try:
            job_id, status = self.queue.submit(request.order_id)
        except RedisError:
            context.abort(grpc.StatusCode.UNAVAILABLE, "Redis indisponible")
        return dispatcher_pb2.SubmitJobResponse(
            job_id=job_id,
            state=STATES.get(status, dispatcher_pb2.JOB_STATE_UNSPECIFIED),
        )

    def GetJobStatus(self, request, context):
        try:
            job = self.queue.get(request.job_id)
        except JobError as error:
            context.abort(CODES[error.code], error.detail)
        except RedisError:
            context.abort(grpc.StatusCode.UNAVAILABLE, "Redis indisponible")
        return self._job_status(request.job_id, job)

    def GetOrderJobStatus(self, request, context):
        if request.order_id <= 0:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "order_id invalide")
        try:
            job_id, job = self.queue.get_for_order(request.order_id)
        except JobError as error:
            context.abort(CODES[error.code], error.detail)
        except RedisError:
            context.abort(grpc.StatusCode.UNAVAILABLE, "Redis indisponible")
        return self._job_status(job_id, job)


def create_grpc_server(queue: JobQueue, port: int = 50051) -> grpc.Server:
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    dispatcher_pb2_grpc.add_DispatcherServiceServicer_to_server(DispatcherServicer(queue), server)
    if server.add_insecure_port(f"[::]:{port}") == 0:
        raise RuntimeError(f"Impossible d'ouvrir le port gRPC {port}")
    return server
