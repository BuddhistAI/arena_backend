"""The S3 adapter with the real boto3 client and a stubbed answer: no network."""
import io

import boto3
from botocore.stub import Stubber

from ports.object_storage import S3ObjectStorage


def test_an_uploaded_file_can_be_read_again():
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing")
    with Stubber(client) as stub:
        stub.add_response("put_object", {})
        file = io.BytesIO(b"zip")
        S3ObjectStorage("testing", client).put("evalai/private/media.zip", file, "application/zip")
        stub.assert_no_pending_responses()
    file.seek(0)
    assert file.read() == b"zip"
