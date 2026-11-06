import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.access import SubmissionLimiter, token_matches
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
            job.set_status("done", "ready")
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

    def test_shared_cancel_after_completion_preserves_download_contract(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            job = create_job()
            target = root / f"track-{job.id}.mp3"
            audio = b"synthetic test payload"
            target.write_bytes(audio)
            download_url = f"/downloads/{target.name}"
            job.result = {"file_name": target.name, "download_url": download_url}
            job.set_status("done", "ready")
            job_url = f"/api/jobs/{job.id}"
            cancel_url = f"{job_url}/cancel"
            headers = {"X-DLDL-Job-Token": job.access_token}

            with (
                patch.dict("os.environ", {"DLDL_MODE": "shared"}),
                patch("backend.api.routes.DOWNLOAD_DIR", root),
            ):
                for supplied in ({}, {"X-DLDL-Job-Token": "wrong"}):
                    for response in (
                        self.client.get(job_url, headers=supplied),
                        self.client.post(cancel_url, headers=supplied),
                    ):
                        self.assertFalse(response.json()["ok"])
                        self.assertEqual(response.json()["code"], "ACCESS_DENIED")
                        self.assertNotIn("job", response.json())

                queried = self.client.get(job_url, headers=headers)
                cancelled = self.client.post(cancel_url, headers=headers)
                self.assertEqual(cancelled.json(), queried.json())
                self.assertEqual(self.client.post(cancel_url, headers=headers).json(), cancelled.json())
                completed = cancelled.json()["job"]
                self.assertEqual(completed["status"], "done")
                self.assertFalse(completed["cancel_requested"])
                self.assertEqual(completed["result"]["download_method"], "POST")
                self.assertNotIn("access_token", completed)
                self.assertNotIn(job.access_token, cancelled.text)
                self.assertNotIn("download_method", job.result)

                self.assertEqual(self.client.get(download_url).status_code, 404)
                self.assertEqual(self.client.post(download_url, json={"job_id": job.id}).status_code, 422)
                self.assertEqual(self.client.post(
                    download_url, json={"job_id": job.id, "job_token": "wrong"},
                ).status_code, 404)
                download = self.client.post(
                    completed["result"]["download_url"],
                    json={"job_id": job.id, "job_token": job.access_token},
                )
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.content, audio)
                self.assertEqual(target.read_bytes(), audio)

    def test_unicode_token_is_rejected_without_server_error(self) -> None:
        self.assertFalse(token_matches("secret", "错误口令"))
        job = create_job()
        with patch.dict("os.environ", {"DLDL_MODE": "shared"}):
            response = self.client.post(
                "/downloads/protected.mp3",
                json={"job_id": job.id, "job_token": "错误口令"},
            )
        self.assertEqual(response.status_code, 404)

    def test_unfinished_or_cancelled_job_cannot_download(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "partial.mp3").write_bytes(b"incomplete")
            job = create_job()
            job.result = {"file_name": "partial.mp3"}
            with (
                patch.dict("os.environ", {"DLDL_MODE": "shared"}),
                patch("backend.api.routes.DOWNLOAD_DIR", root),
            ):
                for status in ("queued", "downloading", "cancelled", "error"):
                    job.status = status
                    response = self.client.post(
                        "/downloads/partial.mp3",
                        json={"job_id": job.id, "job_token": job.access_token},
                    )
                    self.assertEqual(response.status_code, 404, status)

    def test_download_does_not_follow_symlinks(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "private.mp3"
            target.write_bytes(b"private")
            downloads = root / "downloads"
            downloads.mkdir()
            (downloads / "link.mp3").symlink_to(target)
            with (
                patch.dict("os.environ", {"DLDL_MODE": "personal"}),
                patch("backend.api.routes.DOWNLOAD_DIR", downloads),
            ):
                response = self.client.get("/downloads/link.mp3")
            self.assertEqual(response.status_code, 404)

    def test_personal_mode_keeps_direct_file_download(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "personal.mp3"
            target.write_bytes(b"test-audio")
            job = create_job()
            job.result = {"file_name": target.name, "download_url": f"/downloads/{target.name}"}
            job.set_status("done", "ready")
            with (
                patch.dict("os.environ", {"DLDL_MODE": "personal"}, clear=False),
                patch("backend.api.routes.DOWNLOAD_DIR", root),
            ):
                job_url = f"/api/jobs/{job.id}"
                cancelled = self.client.post(f"{job_url}/cancel").json()
                self.assertEqual(cancelled, self.client.get(job_url).json())
                result = cancelled["job"]["result"]
                self.assertNotIn("download_method", result)
                response = self.client.get(result["download_url"])
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"test-audio")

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
