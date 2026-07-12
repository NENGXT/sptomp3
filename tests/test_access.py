import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.access import SubmissionLimiter
from backend.jobs import JOBS, create_job, get_job_payload
from backend.main import app


class SharedAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)
        self.previous_jobs = dict(JOBS)
        JOBS.clear()

    def tearDown(self) -> None:
        JOBS.clear()
        JOBS.update(self.previous_jobs)

    def test_personal_mode_does_not_require_invite(self) -> None:
        with patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False):
            config = self.client.get("/api/config").json()
            access = self.client.post("/api/access").json()
        self.assertEqual(config["mode"], "personal")
        self.assertFalse(config["invite_required"])
        self.assertFalse(config["invite_configured"])
        self.assertTrue(access["ok"])

    def test_shared_mode_requires_correct_invite(self) -> None:
        environment = {"DLDL_MODE": "shared", "DLDL_INVITE_CODE": "friend-code"}
        with patch.dict("os.environ", environment, clear=False):
            wrong = self.client.post("/api/access", headers={"X-DLDL-Invite": "wrong"}).json()
            correct = self.client.post("/api/access", headers={"X-DLDL-Invite": "friend-code"}).json()
            blocked = self.client.post(
                "/api/prepare",
                json={"track_url": "https://open.spotify.com/track/1234567890123456789012"},
            ).json()
        self.assertFalse(wrong["ok"])
        self.assertTrue(correct["ok"])
        self.assertFalse(blocked["ok"])
        self.assertEqual(JOBS, {})

    def test_job_token_is_not_exposed_and_protects_job(self) -> None:
        job = create_job()
        job.result = {"file_name": "protected.mp3", "download_url": "/downloads/protected.mp3"}
        job.set_status("done", "ready")
        environment = {"DLDL_MODE": "shared", "DLDL_INVITE_CODE": "friend-code"}
        with patch.dict("os.environ", environment, clear=False):
            query_token = self.client.get(f"/api/jobs/{job.id}?token={job.access_token}").json()
            wrong = self.client.get(f"/api/jobs/{job.id}", headers={"X-DLDL-Job-Token": "wrong"}).json()
            correct = self.client.get(
                f"/api/jobs/{job.id}", headers={"X-DLDL-Job-Token": job.access_token}
            ).json()
        self.assertFalse(query_token["ok"])
        self.assertFalse(wrong["ok"])
        self.assertTrue(correct["ok"])
        self.assertNotIn("access_token", get_job_payload(job.id))
        self.assertNotIn(job.access_token, correct["job"]["result"]["download_url"])
        self.assertEqual(correct["job"]["result"]["download_method"], "POST")

    def test_download_requires_matching_job_token_and_filename(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "protected.mp3"
            target.write_bytes(b"test-audio")
            job = create_job()
            job.result = {"file_name": target.name}
            environment = {"DLDL_MODE": "shared", "DLDL_INVITE_CODE": "friend-code"}
            with (
                patch.dict("os.environ", environment, clear=False),
                patch("backend.api.routes.DOWNLOAD_DIR", root),
            ):
                leaked_query = self.client.get(
                    f"/downloads/{target.name}?job_id={job.id}&token={job.access_token}"
                )
                wrong = self.client.post(
                    f"/downloads/{target.name}",
                    json={"job_id": job.id, "job_token": "wrong"},
                )
                correct = self.client.post(
                    f"/downloads/{target.name}",
                    json={"job_id": job.id, "job_token": job.access_token},
                )
            self.assertEqual(leaked_query.status_code, 404)
            self.assertEqual(wrong.status_code, 404)
            self.assertEqual(correct.status_code, 200)

    def test_personal_mode_keeps_direct_file_download(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "personal.mp3"
            target.write_bytes(b"test-audio")
            with (
                patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False),
                patch("backend.api.routes.DOWNLOAD_DIR", root),
            ):
                response = self.client.get(f"/downloads/{target.name}")
            self.assertEqual(response.status_code, 200)

    def test_prepare_rejects_unreasonably_large_input(self) -> None:
        with patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False):
            oversized_url = self.client.post("/api/prepare", json={"track_url": "x" * 2049})
            oversized_query = self.client.post(
                "/api/prepare",
                json={
                    "track_url": "https://open.spotify.com/track/1234567890123456789012",
                    "search_query": "x" * 301,
                },
            )
        self.assertEqual(oversized_url.status_code, 422)
        self.assertEqual(oversized_query.status_code, 422)


class SubmissionLimiterTests(unittest.TestCase):
    def test_limits_bursts_and_daily_usage(self) -> None:
        limiter = SubmissionLimiter()
        self.assertTrue(limiter.allow("friend", now=100)[0])
        self.assertTrue(limiter.allow("friend", now=101)[0])
        allowed, error = limiter.allow("friend", now=102)
        self.assertFalse(allowed)
        self.assertIn("一分钟", error or "")

    def test_removes_client_records_after_daily_window(self) -> None:
        limiter = SubmissionLimiter()
        limiter.allow("old-friend", now=1)
        limiter.allow("new-friend", now=24 * 60 * 60 + 2)
        self.assertNotIn("old-friend", limiter.day_events)
        self.assertIn("new-friend", limiter.day_events)

    def test_zero_timestamp_is_not_replaced_with_wall_clock(self) -> None:
        limiter = SubmissionLimiter()
        limiter.allow("friend", now=0)
        self.assertEqual(list(limiter.day_events["friend"]), [0])


if __name__ == "__main__":
    unittest.main()
