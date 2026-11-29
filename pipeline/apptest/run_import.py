"""Run the CMU Maps importer against local dataset files and a local no-login server."""
import json
import os
import sys
import time
from pathlib import Path

DATASET = Path(sys.argv[1])                  # e.g. <repo>/datasets/new
os.environ.setdefault("SERVER_URL", "http://localhost:80")
os.environ.setdefault("AUTH_CLIENT_ID", "local-test")
os.environ.setdefault("AUTH_CLIENT_SECRET", "local-test")

import clients
from clients import _api_client


class LocalFiles:
    """Stands in for the S3 client: floorplans/<file> -> DATASET/floorplans/<file>."""

    def get_json_file(self, key):
        with open(DATASET / key, encoding="utf-8") as fh:
            return json.load(fh)


clients.get_s3_client_singleton = lambda: LocalFiles()
_api_client.ApiClient._get_token = lambda self: "local-test"   # server runs with IGNORE_LOGIN
_api_client.ApiClient.TIMEOUT = 300

from deserializer.main import main as run_import

t0 = time.time()
run_import()
print(f"IMPORT FINISHED in {time.time() - t0:.0f}s")
