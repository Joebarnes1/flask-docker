import tempfile
import unittest
from pathlib import Path
import sqlite3
from unittest.mock import patch

from app import FetchError, create_app, extract_experts


class ExpertListTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": str(Path(self.temp_dir.name) / "experts.sqlite3"),
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def collect(self, *, mode="retain", url="https://example.org/experts", limit="5"):
        return self.client.post(
            "/search",
            data={"url": url, "limit": limit, "mode": mode},
            follow_redirects=True,
        )

    @staticmethod
    def sample_experts(url):
        return [
            {
                "name": "Dr Alex Morgan",
                "role": "Research Scientist",
                "organisation": "European Space Agency",
                "source_link": url,
            }
        ]

    def saved_source_links(self):
        connection = sqlite3.connect(self.app.config["DATABASE"])
        try:
            return [
                row[0]
                for row in connection.execute(
                    "SELECT source_link FROM experts ORDER BY id"
                ).fetchall()
            ]
        finally:
            connection.close()

    def test_homepage_has_collection_form_and_empty_state(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="url"', response.data)
        self.assertIn(b'name="limit"', response.data)
        self.assertIn(b"Your directory starts here", response.data)

    @patch("app.fetch_experts")
    def test_successful_collection_saves_and_displays_expert(self, fetch):
        fetch.side_effect = lambda url, limit: self.sample_experts(url)
        response = self.collect()
        self.assertIn(b"1 expert added to the saved list.", response.data)
        self.assertIn(b"Dr Alex Morgan", response.data)
        fetch.assert_called_once_with("https://example.org/experts", 5)

    @patch("app.fetch_experts")
    def test_retain_adds_to_existing_records(self, fetch):
        fetch.side_effect = lambda url, limit: self.sample_experts(url)
        self.collect()
        self.collect()
        response = self.client.get("/")
        self.assertEqual(response.data.count(b"Dr Alex Morgan"), 2)

    @patch("app.fetch_experts")
    def test_replace_replaces_records_only_after_success(self, fetch):
        fetch.side_effect = [
            self.sample_experts("https://example.org/old"),
            self.sample_experts("https://example.org/new"),
        ]
        self.collect()
        response = self.collect(mode="replace")
        self.assertIn(b"1 expert replaced.", response.data)
        self.assertEqual(self.saved_source_links(), ["https://example.org/new"])

    @patch("app.fetch_experts")
    def test_failed_replace_preserves_existing_records(self, fetch):
        fetch.side_effect = [
            self.sample_experts("https://example.org/old"),
            FetchError("The page could not be reached."),
        ]
        self.collect()
        response = self.collect(mode="replace")
        self.assertIn(b"The page could not be reached.", response.data)
        self.assertIn(b"Dr Alex Morgan", response.data)
        self.assertEqual(self.saved_source_links(), ["https://example.org/old"])

    @patch("app.fetch_experts")
    def test_invalid_inputs_do_not_fetch_or_change_records(self, fetch):
        fetch.side_effect = lambda url, limit: self.sample_experts(url)
        self.collect()
        fetch.reset_mock()
        for url, limit in [
            ("", "5"),
            ("file:///etc/passwd", "5"),
            ("https://example.org", "0"),
            ("https://example.org", "abc"),
            ("https://example.org", "101"),
        ]:
            response = self.collect(url=url, limit=limit, mode="replace")
            self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()
        self.assertEqual(self.saved_source_links(), ["https://example.org/experts"])

    @patch("app.fetch_experts")
    def test_no_results_keeps_saved_records(self, fetch):
        fetch.side_effect = [self.sample_experts("https://example.org/old"), []]
        self.collect()
        response = self.collect(mode="replace")
        self.assertIn(b"No experts were found", response.data)
        self.assertIn(b"Dr Alex Morgan", response.data)

    @patch("app.fetch_experts")
    def test_profile_saves_youtube_details(self, fetch):
        fetch.side_effect = lambda url, limit: self.sample_experts(url)
        self.collect()
        profile = self.client.get("/experts/1")
        self.assertIn(b"Find them on YouTube", profile.data)
        response = self.client.post(
            "/experts/1/youtube",
            data={
                "youtube_url": "https://youtu.be/VIDEO_ID",
                "youtube_description": "Interview about space research.",
                "youtube_transcript": "Today we discuss the mission.",
            },
            follow_redirects=True,
        )
        self.assertIn(b"YouTube details saved", response.data)
        self.assertIn(b"Interview about space research.", response.data)
        self.assertIn(b"Today we discuss the mission.", response.data)

    @patch("app.fetch_experts")
    def test_records_are_available_after_app_restart(self, fetch):
        fetch.side_effect = lambda url, limit: self.sample_experts(url)
        self.collect()
        restarted_app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": self.app.config["DATABASE"],
            }
        )
        response = restarted_app.test_client().get("/")
        self.assertIn(b"Dr Alex Morgan", response.data)

    @patch("app.fetch_experts")
    def test_profile_rejects_non_youtube_video_url(self, fetch):
        fetch.side_effect = lambda url, limit: self.sample_experts(url)
        self.collect()
        response = self.client.post(
            "/experts/1/youtube",
            data={"youtube_url": "https://example.org/video"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Enter a valid YouTube video URL.", response.data)

    def test_extracts_schema_org_person_and_obeys_limit(self):
        html = """
        <script type="application/ld+json">
        {"@type":"Person","name":"Dr Alex Morgan","jobTitle":"Research Scientist",
         "worksFor":{"@type":"Organization","name":"European Space Agency"}}
        </script>
        <script type="application/ld+json">
        {"@type":"Person","name":"Sam Lee","jobTitle":"Engineer"}
        </script>
        """
        experts = extract_experts(html, "https://example.org/team", 1)
        self.assertEqual(len(experts), 1)
        self.assertEqual(experts[0]["name"], "Dr Alex Morgan")
        self.assertEqual(experts[0]["role"], "Research Scientist")
        self.assertEqual(experts[0]["organisation"], "European Space Agency")
        self.assertEqual(experts[0]["source_link"], "https://example.org/team")

    def test_extracts_people_from_common_profile_cards(self):
        html = """
        <article class="expert-card">
          <h2>Dr Alex Morgan</h2>
          <p class="role">Research Scientist</p>
          <p class="organisation">European Space Agency</p>
        </article>
        """
        experts = extract_experts(html, "https://example.org/team", 5)
        self.assertEqual(
            experts,
            [
                {
                    "name": "Dr Alex Morgan",
                    "role": "Research Scientist",
                    "organisation": "European Space Agency",
                    "source_link": "https://example.org/team",
                }
            ],
        )

    def test_extracts_individual_speakers_and_ignores_editorial_sections(self):
        html = """
        <nav><ul><li><h2>Insights</h2>
          <p>Stay informed with insights and analysis from across the global space ecosystem.</p>
        </li></ul></nav>
        <main>
          <h1>State of Space 2024</h1>
          <p>Panels bringing together leaders from around the world.</p>
          <h2>Speakers</h2>
          <div class="speaker">
            <h3>Heather Pringle</h3><p>CEO</p><p>Space Foundation</p><a>Read Bio</a>
          </div>
          <div class="speaker">
            <h3>Meghan Allen</h3><p>Senior Vice President of Government Relations</p>
            <p>Space Foundation</p><a>Read Bio</a>
          </div>
          <h2>Insights into the Space Economy and its Impact</h2>
          <p>A panel of space community leaders will share their insights.</p>
        </main>
        """
        experts = extract_experts(html, "https://example.org/speakers", 5)
        self.assertEqual(
            experts,
            [
                {
                    "name": "Heather Pringle",
                    "role": "CEO",
                    "organisation": "Space Foundation",
                    "source_link": "https://example.org/speakers",
                },
                {
                    "name": "Meghan Allen",
                    "role": "Senior Vice President of Government Relations",
                    "organisation": "Space Foundation",
                    "source_link": "https://example.org/speakers",
                },
            ],
        )


if __name__ == "__main__":
    unittest.main()
