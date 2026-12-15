import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from backend.models import DownloadError, TrackMetadata
from backend.providers.native import (
    search_audius, search_commons, search_free_to_use, search_incompetech, search_scott_buckley, search_public_originals,
)


class NativeProviderTests(unittest.TestCase):
    def setUp(self):
        self.track = TrackMetadata("Nóra - isaak remix", "Eoghan Neff, Isaak", "Nóra (isaak remix)",
                                   201, "QT3FE2575586", None, "https://open.spotify.com/track/example", "spotify")

    def client(self, result, status=200):
        def handle(request):
            self.request = request
            return httpx.Response(status, json=result)

        return self.enterContext(httpx.Client(transport=httpx.MockTransport(handle)))

    def test_audius_requires_public_full_original_and_the_correct_artist_and_version(self):
        track = {
            "title": "Eoghan Neff - Nóra (isaak remix)", "user": {"name": "isaak", "is_verified": True},
            "id": "r29pm7N", "duration": 201, "is_downloadable": True, "is_download_gated": False,
            "is_original_available": True, "access": {"download": True}, "is_available": True,
            "permalink": "/isaak/track", "download": {"url": "https://example.invalid/private"},
        }
        matches = search_audius(self.client({"data": [track]}), self.track)
        self.assertEqual(self.request.url.params["only_downloadable"], "true")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].audio_url, "https://api.audius.co/v1/tracks/r29pm7N/download")
        self.assertFalse(matches[0].isrc_verified)
        for change in (
            {"title": "Eoghan Neff - Nóra"}, {"title": "Nóra (other remix)"}, {"title": "Nóra (isaak remix) [stem]"},
            {"title": "Other Artist - Nóra (isaak remix)"}, {"duration": 196}, {"user": {"name": "isaak"}},
            {"user": {"name": "Different Isaak", "is_verified": True}}, {"isrc": "USUAN1400011"},
            {"access": {"download": False}}, {"is_downloadable": False}, {"is_download_gated": True},
            {"download_conditions": {"follow": True}}, {"is_original_available": False},
            {"is_unlisted": True}, {"is_available": False}, {"stem_of": {"track_id": 1}}, {"id": "../escape"},
        ):
            with self.subTest(change=change):
                self.assertEqual(search_audius(self.client({"data": [{**track, **change}]}), self.track), [])

    def test_verified_isrc_cannot_override_an_extended_mix_or_wrong_duration(self):
        track = replace(self.track, title="B1RD", artist="G4BBA", duration_seconds=148)
        entry = {
            "id": "y7VQW4Z", "user": {"name": "G4BBA", "is_verified": True}, "isrc": track.isrc,
            "is_available": True, "is_downloadable": True, "is_download_gated": False,
            "is_original_available": True, "access": {"download": True}, "permalink": "/g4bba/track",
        }
        for name, seconds in (("G4BBA - B1RD (Extended Mix)", 148), ("B1RD", 195)):
            client = self.client({"data": [dict(entry, title=name, duration=seconds)]})
            self.assertFalse(search_audius(client, track))

    def test_incompetech_uses_official_catalog_and_rejects_wrong_isrc_and_paths(self):
        metadata = replace(self.track, title="Sneaky Snitch", artist="Kevin MacLeod", duration_seconds=137,
                           isrc="USUAN1100772")
        row = {"title": "Sneaky Snitch", "isrc": "USUAN1100772", "length": "00:02:17", "filename": "Sneaky Snitch.mp3"}
        matches = search_incompetech(self.client([row]), metadata)
        self.assertEqual(len(matches), 1)
        self.assertTrue(matches[0].isrc_verified)
        self.assertTrue(matches[0].audio_url.endswith("/Sneaky%20Snitch.mp3"))
        for change in ({"isrc": ""}, {"isrc": "USUAN1400037"}, {"filename": "../bad.mp3"},
                       {"length": "00:00:30"}, {"title": "Sneaky Snitch (remix)"}):
            self.assertFalse(search_incompetech(self.client([{**row, **change}]), metadata))

    def test_scott_buckley_requires_credit_license_and_explicit_main_mix(self):
        track = replace(self.track, title="Hiraeth", artist="Scott Buckley", duration_seconds=346)
        url = "https://www.scottbuckley.com.au/library/wp-content/uploads/2020/06/sb_hiraeth.mp3"
        html = (f'<a href="{url}" download="song.mp3">MP3 (Full Mix)</a>'
                '<a href="https://creativecommons.org/licenses/by/4.0/" rel="license">CC</a>')
        def posts(content):
            return self.client([{"title": {"rendered": "Hiraeth"}, "content": {"rendered": content},
                                 "link": "https://www.scottbuckley.com.au/library/hiraeth/"}])
        self.assertEqual(search_scott_buckley(posts(html), track)[0].audio_url, url)
        self.assertEqual(self.request.url.params["search_columns[]"], "post_title")
        self.assertEqual(search_scott_buckley(posts(html.replace("https://", "http://")), track)[0].audio_url, url)
        for bad in (html.replace("Full Mix", "Short Mix"), html.replace("licenses", "other"),
                    html.replace("www.scottbuckley.com.au", "other.example")):
            self.assertFalse(search_scott_buckley(posts(bad), track))

    def test_commons_requires_embedded_recording_id_and_free_license(self):
        metadata = replace(self.track, title="Prelude 1 in C Major, BWV 846",
                           artist="Johann Sebastian Bach, Kimiko Ishizaka", isrc="USPMZ1419301", duration_seconds=163)
        def fields(**values):
            return [{"name": key, "value": value} for key, value in values.items()]
        def recording(isrc="USPMZ1419301", license="pd", origin="upload.wikimedia.org"):
            comments = fields(title=fields(first="Prelude No. 1 in C major, BWV 846"),
                              artist=fields(first="Kimiko Ishizaka"), isrc=fields(first=isrc))
            info = {"url": f"https://{origin}/wikipedia/commons/1/11/test.flac?utm_source=test",
                    "mime": "audio/x-flac", "descriptionurl": "https://commons.wikimedia.org/wiki/File:test.flac",
                    "extmetadata": {"License": {"value": license}},
                    "metadata": fields(playtime_seconds=162.92, flac=fields(comments=comments))}
            return self.client({"query": {"pages": [{"imageinfo": [info]}]}})
        resolved = search_commons(recording(), metadata)
        self.assertEqual(len(resolved), 1)
        self.assertTrue(resolved[0].isrc_verified)
        self.assertNotIn("?", resolved[0].audio_url)
        for bad in (recording(isrc=""), recording(isrc="USPMZ1419302"), recording(license="unknown"),
                    recording(origin="example.org")):
            self.assertFalse(search_commons(bad, metadata))

    def test_search_service_failure_is_not_a_clean_miss(self):
        for client in (self.client({}, 503), self.client({"error": {"code": "cirrussearch-too-busy-error"}})):
            with self.assertRaises(DownloadError) as error:
                search_commons(client, self.track)
            self.assertTrue(error.exception.retryable)

    def test_malformed_catalog_cannot_discard_an_independent_match(self):
        with patch("backend.providers.native.search_commons", side_effect=ValueError("malformed")), \
             patch("backend.providers.native.search_audius", return_value=["eligible"]), \
             patch("backend.providers.native.search_netease_downloads", return_value=[]), \
             patch("backend.providers.native.search_free_to_use", return_value=[]):
            with self.assertLogs("backend.providers.native", level="WARNING"):
                matches, failures = search_public_originals(self.track)
        self.assertEqual(matches, ["eligible"])
        self.assertEqual(len(failures), 1)
        self.assertTrue(failures[0].retryable)

    def test_netease_needs_current_download_permission_and_the_same_album_title_artists_and_time(self):
        from backend.downloader import netease_search_data_to_candidates
        from backend.providers.native import search_netease_downloads

        track = replace(self.track, title="乌鸦像写字台", artist="AniFace", album="乌鸦像写字台", duration_seconds=184)
        rights = {"fee": 0, "st": 0, "pl": 320000, "dl": 999000, "fl": 320000, "downloadMaxbr": 999000}
        item = {"name": track.title, "id": 2024601526, "al": {"name": track.album}, "fee": 0,
                "ar": [{"name": track.artist}], "dt": 184000, "privilege": rights}

        def matches(**changes):
            payload = {"code": 200, "result": {"songs": [{**item, **changes}]}}
            return search_netease_downloads(self.client(payload), track)

        with patch.dict("os.environ", {"DLDL_MODE": "personal"}):
            candidate, = matches()
            self.assertTrue(candidate.download_allowed)
            self.assertEqual(candidate.page_url, "https://music.163.com/song?id=2024601526")
            self.assertEqual(candidate.page_url, candidate.audio_url)
            self.assertFalse(candidate.isrc_verified)
            for change in (
                {"privilege": {}}, {"fee": 8}, {"status": -1}, {"id": "1/../../song"},
                {"dt": 196000}, {"al": {"name": "Remixes"}}, {"name": track.title + " (Live)"},
                {"ar": [{"name": track.artist}, {"name": "Other"}]}, {"isrc": "USUAN1400011"},
                *({"privilege": {**rights, **update}} for update in (
                    {"fee": 1}, {"st": -100}, {"dl": 0}, {"dl": 128000}, {"pl": 0}, {"fl": 0},
                    {"dlLevel": "none"}, {"freeTrialPrivilege": {"resConsumable": True}},
                )),
            ):
                with self.subTest(change=change):
                    self.assertFalse(matches(**change))
            with self.assertRaisesRegex(DownloadError, "429"):
                search_netease_downloads(self.client({"code": 429}), track)
            for update in ({"dl": 0}, {"st": -1}, {"freeTrialPrivilege": {"resConsumable": True}}, {"fee": 1}):
                response = {"result": {"songs": [{**item, "privilege": {**rights, **update}}]}}
                self.assertFalse(netease_search_data_to_candidates(track, response, downloads_only=True))
            lower = {"result": {"songs": [{**item, "privilege": {**rights, "dl": 128000, "pl": 128000}}]}}
            self.assertEqual(len(netease_search_data_to_candidates(track, lower, downloads_only=True)), 1)
        with patch.dict("os.environ", {"DLDL_MODE": "shared"}):
            self.assertFalse(search_netease_downloads(None, track))

    def test_free_to_use_needs_all_artists_free_release_and_official_download_in_personal_mode(self):
        track = replace(self.track, title="Our Way", artist="Luke Bergs, Nebulite", duration_seconds=151)
        identifier = "856bbb6d-b062-ad1e-c681-90dca37472c6"
        url = f"https://eu.data.freetouse.com/music/tracks/{identifier}/file/mp3/file.mp3"
        row = {
            "id": identifier, "title": "Our Way", "status": 1, "is_premium": False, "duration": 151,
            "artists": [[0, {"name": "Luke Bergs"}], [1, {"name": "Nebulite"}]], "files": {"mp3": url},
        }
        with patch.dict("os.environ", {"DLDL_MODE": "shared"}):
            self.assertFalse(search_free_to_use(self.client({"ok": True, "data": [row]}), track))
            self.assertFalse(hasattr(self, "request"))
        with patch.dict("os.environ", {"DLDL_MODE": "personal"}):
            def matches(**changes):
                return search_free_to_use(self.client({"ok": True, "data": [{**row, **changes}]}), track)
            self.assertEqual(matches()[0].page_url, "https://freetouse.com/music/luke-bergs/our-way")
            self.assertEqual(matches()[0].audio_url, url)
            self.assertFalse(matches()[0].isrc_verified)
            for change in ({"is_premium": True}, {"is_premium": None}, {"is_premium": 0}, {"status": 0},
                           {"artists": [[0, {"name": "Luke Bergs"}]]}, {"title": "Our Way (remix)"},
                           {"duration": 148}, {"id": "other"}, {"files": {"mp3": url.replace("eu.", "eu.invalid/")}}):
                with self.subTest(change=change):
                    self.assertFalse(matches(**change))
