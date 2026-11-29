"""Run the CMU Maps importer with its real S3 client against a published bucket.

Only the hard-coded bucket name is changed (to TEMP_DEV_S3_BUCKET) and the Minio
client is routed through HTTPS_PROXY; the server must run with IGNORE_LOGIN.
"""
import os
import time
from urllib.parse import urlparse

import urllib3
from minio import Minio

os.environ.setdefault("SERVER_URL", "http://localhost:80")
os.environ.setdefault("AUTH_CLIENT_ID", "local-test")
os.environ.setdefault("AUTH_CLIENT_SECRET", "local-test")
ep = urlparse(os.environ["TEMP_DEV_S3_ENDPOINT"])
os.environ["S3_ENDPOINT"] = ep.netloc
os.environ["S3_ACCESS_KEY"] = os.environ["TEMP_DEV_S3_ACCESS_KEY"]
os.environ["S3_SECRET_KEY"] = os.environ["TEMP_DEV_S3_SECRET_KEY"]

from clients import _api_client, _s3_client

_s3_client.S3Client.BUCKET_NAME = os.environ["TEMP_DEV_S3_BUCKET"]
_orig_init = _s3_client.S3Client.__init__


def _init(self):
    _orig_init(self)
    http = urllib3.ProxyManager(os.environ["HTTPS_PROXY"], cert_reqs="CERT_REQUIRED",
                                ca_certs=os.environ.get("SSL_CERT_FILE", "/root/.ccr/ca-bundle.crt"))
    self._client = Minio(self.s3_endpoint, access_key=self.access_key, secret_key=self.secret_key,
                         region=os.environ.get("TEMP_DEV_S3_REGION") or None, http_client=http)


_s3_client.S3Client.__init__ = _init
_api_client.ApiClient._get_token = lambda self: "local-test"
_api_client.ApiClient.TIMEOUT = 300

from deserializer.main import main as run_import

t0 = time.time()
run_import()
print(f"IMPORT FINISHED in {time.time() - t0:.0f}s")
