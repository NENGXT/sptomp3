import unittest

from fastapi.testclient import TestClient

from tools.preview_frontend import PREVIEW_JOBS, app


class FrontendPreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        PREVIEW_JOBS.clear()
        self.client = TestClient(app)

    def test_preview_walks_through_all_visible_states(self) -> None:
        response = self.client.post(
            "/api/prepare",
            json={"track_url": "https://open.spotify.com/track/preview"},
        )
        self.assertEqual(response.status_code, 200)
        job_id = response.json()["job_id"]

        metadata = self.client.get(f"/api/jobs/{job_id}").json()["job"]
        downloading = self.client.get(f"/api/jobs/{job_id}").json()["job"]
        done = self.client.get(f"/api/jobs/{job_id}").json()["job"]

        self.assertEqual(metadata["status"], "metadata")
        self.assertEqual(downloading["status"], "downloading")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["result"]["title"], "Plastic Love")
        self.assertTrue(done["result"]["cover_embedded"])

    def test_preview_reports_unknown_job(self) -> None:
        payload = self.client.get("/api/jobs/missing").json()
        self.assertFalse(payload["ok"])

    def test_preview_refuses_real_music_links(self) -> None:
        payload = self.client.post(
            "/api/prepare",
            json={"track_url": "https://open.spotify.com/track/1lbNgoJ5iMrMluCyhI4OQP"},
        ).json()

        self.assertFalse(payload["ok"])
        self.assertIn("界面预览服务器", payload["error"])
        self.assertNotIn("job_id", payload)

    def test_preview_can_trigger_long_technical_error(self) -> None:
        response = self.client.post(
            "/api/prepare",
            json={"track_url": "https://example.com/preview-error"},
        )
        job_id = response.json()["job_id"]
        self.client.get(f"/api/jobs/{job_id}")
        error = self.client.get(f"/api/jobs/{job_id}").json()["job"]

        self.assertEqual(error["status"], "error")
        self.assertIn("provider", error["message"])
        self.assertIn("spotDL-like", error["message"])

    def test_preview_can_complete_without_cover_art(self) -> None:
        response = self.client.post(
            "/api/prepare",
            json={"track_url": "https://example.com/preview-no-cover"},
        )
        job_id = response.json()["job_id"]
        self.client.get(f"/api/jobs/{job_id}")
        self.client.get(f"/api/jobs/{job_id}")
        done = self.client.get(f"/api/jobs/{job_id}").json()["job"]

        self.assertEqual(done["status"], "done")
        self.assertIsNone(done["result"]["thumbnail_url"])

    def test_preview_can_recover_after_transient_poll_failures(self) -> None:
        response = self.client.post(
            "/api/prepare",
            json={"track_url": "https://example.com/preview-flaky"},
        )
        job_id = response.json()["job_id"]

        metadata = self.client.get(f"/api/jobs/{job_id}").json()
        first_failure = self.client.get(f"/api/jobs/{job_id}").json()
        second_failure = self.client.get(f"/api/jobs/{job_id}").json()
        downloading = self.client.get(f"/api/jobs/{job_id}").json()
        done = self.client.get(f"/api/jobs/{job_id}").json()

        self.assertEqual(metadata["job"]["status"], "metadata")
        self.assertFalse(first_failure["ok"])
        self.assertFalse(second_failure["ok"])
        self.assertEqual(downloading["job"]["status"], "downloading")
        self.assertEqual(done["job"]["status"], "done")

    def test_preview_can_keep_connection_unavailable(self) -> None:
        response = self.client.post(
            "/api/prepare",
            json={"track_url": "https://example.com/preview-dead"},
        )
        job_id = response.json()["job_id"]
        metadata = self.client.get(f"/api/jobs/{job_id}").json()
        failure = self.client.get(f"/api/jobs/{job_id}").json()

        self.assertEqual(metadata["job"]["status"], "metadata")
        self.assertFalse(failure["ok"])


if __name__ == "__main__":
    unittest.main()
