FROM python:3.12-slim

WORKDIR /app

COPY api/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY api/main.py ./main.py
COPY api/cache.py ./cache.py
COPY api/database.py ./database.py
COPY api/recovery.py ./recovery.py
COPY api/expiration.py ./expiration.py
COPY storage/postgres-cluster/004_api_request_keys.sql ./migrations/004_api_request_keys.sql
COPY api/routes ./routes
COPY worker/storage.py ./storage.py
COPY dispatcher/proto/dispatcher.proto ./proto/dispatcher.proto

RUN mkdir -p ./src && \
    python -m grpc_tools.protoc \
    -I ./proto \
    --python_out=./src \
    --grpc_python_out=./src \
    ./proto/dispatcher.proto

ENV PYTHONPATH=/app/src:/app \
    PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--root-path", "/api"]