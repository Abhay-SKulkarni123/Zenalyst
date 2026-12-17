from __future__ import annotations

import os
import time

import psycopg
import pytest

from app.db.migrate import apply_migrations
from app.domain.build_service import create_build_job, get_job, process_build_job

TENANT = "green_valley"
DATASET = "attendance"
EXPECTED_COUNTS = (250000, 249875, 125)
FULL_CREDIT_SECONDS = 60
PARTIAL_CREDIT_SECONDS = 120

pytestmark = pytest.mark.skipif(
    os.environ.get("ZENALYST_RUN_PERFORMANCE") != "1" or not os.environ.get("DATABASE_URL"),
    reason="Set ZENALYST_RUN_PERFORMANCE=1 and DATABASE_URL to run the 250k-row benchmark.",
)


def test_green_valley_attendance_build_meets_speed_target():
    """Measure the seeded 250k-row build; 60s is full credit, 120s partial only."""
    db_url = os.environ["DATABASE_URL"]
    apply_migrations(db_url)

    with psycopg.connect(db_url) as conn:
        raw_count = conn.execute(
            """
            SELECT count(*) FROM raw_records
            WHERE tenant_id = %s AND dataset = %s
            """,
            (TENANT, DATASET),
        ).fetchone()[0]
        version_row = conn.execute(
            """
            SELECT max(version) FROM dataset_schema_versions
            WHERE tenant_id = %s AND dataset = %s
            """,
            (TENANT, DATASET),
        ).fetchone()
        if raw_count < EXPECTED_COUNTS[0] or version_row[0] is None:
            pytest.skip("Seeded term-1 Green Valley attendance data is not available.")
        version = int(version_row[0])
        # A stale worker from an interrupted earlier run must not win the claim.
        conn.execute(
            """
            UPDATE build_jobs
            SET status = 'failed',
                error = 'Marked stale by performance test.',
                completed_at = now()
            WHERE tenant_id = %s AND dataset = %s AND status IN ('queued', 'running')
            """,
            (TENANT, DATASET),
        )
        job_id = create_build_job(conn, tenant=TENANT, dataset=DATASET, version=version)

    started = time.perf_counter()
    process_build_job(db_url, job_id)
    elapsed = time.perf_counter() - started

    with psycopg.connect(db_url) as conn:
        job = get_job(conn, tenant=TENANT, job_id=job_id)

    assert job["status"] == "succeeded"
    actual = (job["rows_received"], job["rows_loaded"], job["rows_rejected"])
    assert actual == EXPECTED_COUNTS
    assert elapsed < PARTIAL_CREDIT_SECONDS, (
        f"build took {elapsed:.1f}s; the partial-credit ceiling is {PARTIAL_CREDIT_SECONDS}s"
    )
    assert elapsed < FULL_CREDIT_SECONDS, (
        f"build took {elapsed:.1f}s; only the {PARTIAL_CREDIT_SECONDS}s partial-credit target was met"
    )
