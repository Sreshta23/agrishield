"""The worker must not hold a database transaction open while it downloads imagery.

The app role has idle_in_transaction_session_timeout = 60 s (docs/07). Downloading Sentinel scenes from Earth Engine
and calling the U-Net Space can take longer; a transaction left open meanwhile is killed by the database and the job
fails with "Unexpected processing error" (seen live on 2026-12-10 with a 70 ha field, 73 s download).
"""

from __future__ import annotations

import pytest

from .conftest import auth, drain_jobs
from .test_api_jobs_storage_contract import job_row, submitted_claim
from .test_api_workflow import JOB, request_job

pytestmark = pytest.mark.postgres


def test_no_open_transaction_while_downloading_imagery(app, client, tenant, monkeypatch):
    from agrishield import worker
    from agrishield.extensions import db

    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    job = request_job(client, analyst, claim["id"], "idle-tx-key-01", JOB).json

    open_during_download: list[bool] = []
    real_compute = worker.compute_assessment

    def spy(**kwargs):
        open_during_download.append(db.session().in_transaction())
        return real_compute(**kwargs)

    monkeypatch.setattr(worker, "compute_assessment", spy)
    assert job.get("id"), job
    assert drain_jobs(app) == 1
    row = job_row(app, job["id"])
    assert (row.status, row.error_code) == ("succeeded", None)
    assert open_during_download == [False]
