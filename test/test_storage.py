import os
import uuid
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

import storage


@pytest.fixture(autouse=True)
def reset_storage_client(monkeypatch):
    monkeypatch.setattr(storage, "_client", None)


def test_client_uses_path_style_s3_and_configured_credentials(monkeypatch):
    monkeypatch.setenv("RUSTFS_ENDPOINT", "http://rustfs.test:9000")
    monkeypatch.setenv("RUSTFS_ACCESS_KEY", "access-key")
    monkeypatch.setenv("RUSTFS_SECRET_KEY", "secret-key")
    create_client = Mock()
    monkeypatch.setattr(storage.boto3, "client", create_client)

    client = storage.client()

    assert client is create_client.return_value
    kwargs = create_client.call_args.kwargs
    assert kwargs["endpoint_url"] == "http://rustfs.test:9000"
    assert kwargs["aws_access_key_id"] == "access-key"
    assert kwargs["aws_secret_access_key"] == "secret-key"
    assert kwargs["config"].s3["addressing_style"] == "path"


def test_ensure_bucket_leaves_an_existing_bucket_unchanged(monkeypatch):
    s3 = Mock()
    monkeypatch.setattr(storage, "BUCKET", "tickets")
    monkeypatch.setattr(storage, "_client", s3)

    storage.ensure_bucket()

    s3.head_bucket.assert_called_once_with(Bucket="tickets")
    s3.create_bucket.assert_not_called()


def test_ensure_bucket_creates_a_missing_bucket(monkeypatch):
    s3 = Mock()
    s3.head_bucket.side_effect = ClientError(
        {"Error": {"Code": "404", "Message": "Not Found"}},
        "HeadBucket",
    )
    monkeypatch.setattr(storage, "BUCKET", "tickets")
    monkeypatch.setattr(storage, "_client", s3)

    storage.ensure_bucket()

    s3.create_bucket.assert_called_once_with(Bucket="tickets")


def test_ensure_bucket_propagates_non_missing_bucket_errors(monkeypatch):
    s3 = Mock()
    s3.head_bucket.side_effect = ClientError(
        {"Error": {"Code": "403", "Message": "Access denied"}},
        "HeadBucket",
    )
    monkeypatch.setattr(storage, "_client", s3)

    with pytest.raises(ClientError):
        storage.ensure_bucket()

    s3.create_bucket.assert_not_called()


def test_store_pdf_uploads_pdf_and_returns_its_key(monkeypatch):
    s3 = Mock()
    monkeypatch.setattr(storage, "BUCKET", "tickets")
    monkeypatch.setattr(storage, "_client", s3)

    key = storage.store_pdf(42, b"%PDF-1.4 test")

    assert key == "tickets/order_42.pdf"
    s3.put_object.assert_called_once_with(
        Bucket="tickets",
        Key=key,
        Body=b"%PDF-1.4 test",
        ContentType="application/pdf",
    )


def test_get_pdf_downloads_the_stored_object(monkeypatch):
    s3 = Mock()
    monkeypatch.setattr(storage, "BUCKET", "tickets")
    monkeypatch.setattr(storage, "_client", s3)

    result = storage.get_pdf("tickets/order_42.pdf")

    s3.get_object.assert_called_once_with(
        Bucket="tickets",
        Key="tickets/order_42.pdf",
    )
    assert result is s3.get_object.return_value


@pytest.mark.skipif(
    os.getenv("RUN_RUSTFS_INTEGRATION") != "1",
    reason="Set RUN_RUSTFS_INTEGRATION=1 to run against a live RustFS service",
)
def test_generated_pdf_round_trips_through_rustfs():
    assert os.getenv("RUSTFS_ENDPOINT"), "Set RUSTFS_ENDPOINT for RustFS integration tests"
    assert os.getenv("RUSTFS_ACCESS_KEY"), "Set RUSTFS_ACCESS_KEY for RustFS integration tests"
    assert os.getenv("RUSTFS_SECRET_KEY"), "Set RUSTFS_SECRET_KEY for RustFS integration tests"

    from pdf_generator import generate_pdf

    order_id = uuid.uuid4().int % 1_000_000_000_000_000
    pdf = generate_pdf(
        {
            "id": order_id,
            "lines": [
                {
                    "line_id": 1,
                    "quantity": 1,
                    "unit_price": 25.0,
                    "ticket_name": "Admission",
                    "event_name": "RustFS test",
                    "location": "Paris",
                    "event_date": datetime(2030, 1, 1, tzinfo=timezone.utc),
                }
            ],
        }
    )

    storage.ensure_bucket()
    key = storage.store_pdf(order_id, pdf)
    try:
        response = storage.client().get_object(Bucket=storage.BUCKET, Key=key)
        try:
            assert response["ContentType"] == "application/pdf"
            assert response["Body"].read() == pdf
            assert pdf.startswith(b"%PDF-")
        finally:
            response["Body"].close()
    finally:
        storage.client().delete_object(Bucket=storage.BUCKET, Key=key)
