"""Stockage des PDF dans RustFS (compatible S3).

RUSTFS_ENDPOINT cible le service S3 ; en cluster, il cible son répartiteur.
"""
import os

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

BUCKET = os.getenv("RUSTFS_BUCKET", "tickets")
_client = None


def client():
    global _client
    if _client is None:
        _client = boto3.client(
            "s3",
            endpoint_url=os.environ["RUSTFS_ENDPOINT"],
            aws_access_key_id=os.environ["RUSTFS_ACCESS_KEY"],
            aws_secret_access_key=os.environ["RUSTFS_SECRET_KEY"],
            region_name="us-east-1",
            config=Config(
                s3={"addressing_style": "path"},   # nécessaire hors AWS
                connect_timeout=5,
                read_timeout=30,
                retries={"max_attempts": 3},
            ),
        )
    return _client


def ensure_bucket() -> None:
    try:
        client().head_bucket(Bucket=BUCKET)
    except ClientError as error:
        if error.response["Error"]["Code"] not in ("404", "NoSuchBucket", "NotFound"):
            raise
        client().create_bucket(Bucket=BUCKET)


def store_pdf(order_id: int, data: bytes) -> str:
    # Clé déterministe : rejouer un job écrase le même fichier au lieu d'en créer un second
    key = f"tickets/order_{order_id}.pdf"
    client().put_object(Bucket=BUCKET, Key=key, Body=data, ContentType="application/pdf")
    return key


def get_pdf(key: str):
    return client().get_object(Bucket=BUCKET, Key=key)