#!/usr/bin/env python3
"""Upload files to Cloudflare R2. Run with --check to test the credentials only."""
import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.config import Config

TYPES = {".mp4": "video/mp4", ".srt": "application/x-subrip", ".txt": "text/plain",
         ".json": "application/json", ".jpg": "image/jpeg"}


def setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"Missing GitHub secret: {name}")
    return value


def connect():
    """Return (client, bucket name) for the R2 bucket."""
    bucket = setting("R2_BUCKET_NAME")
    client = boto3.client(
        "s3",
        endpoint_url=f"https://{setting('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com",
        aws_access_key_id=setting("R2_ACCESS_KEY_ID"),
        aws_secret_access_key=setting("R2_SECRET_ACCESS_KEY"),
        region_name="auto",
        config=Config(request_checksum_calculation="when_required",
                      response_checksum_validation="when_required",
                      retries={"max_attempts": 8, "mode": "adaptive"}),
    )
    return client, bucket


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    client, bucket = connect()

    if args.check:
        client.put_object(Bucket=bucket, Key=".write-check", Body=b"ok")
        client.delete_object(Bucket=bucket, Key=".write-check")
        print("R2 credentials work.")
        return

    folder = f"videos/{datetime.now(timezone.utc):%Y-%m-%d_%H%M%S}"
    for path in args.files:
        key = f"{folder}/{path.name}"
        client.upload_file(str(path), bucket, key,
                           ExtraArgs={"ContentType": TYPES.get(path.suffix, "application/octet-stream")})
        stored = client.head_object(Bucket=bucket, Key=key)["ContentLength"]
        if stored != path.stat().st_size:
            sys.exit(f"Upload incomplete: {key}")
        print(f"::notice::Uploaded to your bucket as {key} ({stored / 1e6:.1f} MB)")
        public = os.environ.get("R2_PUBLIC_URL", "").strip().rstrip("/")
        if public:
            print(f"{public}/{key}")


if __name__ == "__main__":
    main()
