"""Tests for Drive Well's single-source educational glossary (drivewell/explain.py)."""

from __future__ import annotations

import json
import re
import unittest

from drivewell import explain, references

EXPECTED_INPUTS = (
    "car-rating",
    "vs-rating",
    "fuel-grade",
    "battery-health",
    "traffic",
    "cruising-speed",
    "temperature-cold-starts",
    "hills",
    "towing",
    "prices",
    "fuel-reserve",
    "optimize-stops",
    "cycling-aero",
)

EXPECTED_OUTPUTS = (
    "cost-range",
    "economy-used",
    "emissions",
    "factors",
    "charging-taper",
    "fuel-grades-table",
    "road-charges",
    "speeds-driven",
    "engine-warmup",
    "weather-along-way",
    "cycling-physiology",
)


class TopicsIntegrityTest(unittest.TestCase):
    def test_expected_topics_and_groups_present(self):
        self.assertEqual(len(explain.TOPICS), 24)
        for tid in EXPECTED_INPUTS:
            self.assertIn(tid, explain.TOPICS)
            self.assertEqual(explain.TOPICS[tid].group, "input", tid)
        for tid in EXPECTED_OUTPUTS:
            self.assertIn(tid, explain.TOPICS)
            self.assertEqual(explain.TOPICS[tid].group, "output", tid)
        self.assertEqual(set(explain.TOPICS), set(EXPECTED_INPUTS) | set(EXPECTED_OUTPUTS))

    def test_every_topic_has_complete_fields(self):
        for tid, topic in explain.TOPICS.items():
            self.assertIsInstance(topic, explain.Topic)
            self.assertEqual(topic.id, tid)
            self.assertIn(topic.group, ("input", "output"))
            for attr in ("title", "what", "how", "tip"):
                val = getattr(topic, attr)
                self.assertIsInstance(val, str, f"{tid}.{attr}")
                self.assertTrue(val.strip(), f"{tid}.{attr} is empty")
            self.assertIsInstance(topic.refs, tuple, tid)
            self.assertGreater(len(topic.refs), 0, f"{tid} has no references")
            self.assertEqual(len(topic.refs), len(set(topic.refs)), f"{tid} has duplicate refs")

    def test_all_refs_exist_and_are_verified(self):
        for tid, topic in explain.TOPICS.items():
            for ref_id in topic.refs:
                self.assertIn(ref_id, references.REFERENCES, f"{tid} references unknown id '{ref_id}'")
                ref = references.REFERENCES[ref_id]
                self.assertIsNotNone(ref.verified, f"{tid} references unverified id '{ref_id}'")
        phys_refs = set(explain.TOPICS["cycling-physiology"].refs)
        self.assertTrue({"bassett-1999", "jeukendrup-2014", "baker-2017", "kelly-2014-heat"}.issubset(phys_refs))

    def test_no_cli_flags_or_commands_in_topic_copy(self):
        flag_re = re.compile(r"--[a-zA-Z0-9]")
        cmd_re = re.compile(r"(?:python3?\s+-m\s+drivewell|\bdrivewell\s+[a-z])")
        for tid, topic in explain.TOPICS.items():
            for attr in ("title", "what", "how", "tip"):
                text = getattr(topic, attr)
                self.assertIsNone(flag_re.search(text), f"{tid}.{attr} contains CLI flag: {text}")
                self.assertNotIn("--", text, f"{tid}.{attr} contains double hyphen: {text}")
                self.assertNotIn("\u2014", text, f"{tid}.{attr} contains em dash: {text}")
                self.assertIsNone(cmd_re.search(text), f"{tid}.{attr} contains CLI command: {text}")


class PublicApiTest(unittest.TestCase):
    def test_list_topics_matches_topics_order_and_shape(self):
        items = explain.list_topics()
        self.assertEqual([i["id"] for i in items], list(explain.TOPICS))
        for item in items:
            self.assertEqual(set(item), {"id", "title", "group", "what", "how", "tip", "refs"})
            for ref in item["refs"]:
                self.assertEqual(set(ref), {"id", "title", "url", "verified"})

    def test_get_topic_resolves_refs_and_normalizes_id(self):
        topic = explain.get_topic("cruising-speed")
        self.assertEqual(topic["id"], "cruising-speed")
        self.assertEqual(topic["group"], "input")
        self.assertEqual([r["id"] for r in topic["refs"]], ["ornl-speed-2013", "truck-speed-rule"])
        for ref in topic["refs"]:
            src = references.REFERENCES[ref["id"]]
            self.assertEqual(ref["title"], src.title)
            self.assertEqual(ref["url"], src.url)
            self.assertEqual(ref["verified"], src.verified)

        # Case and underscore normalization
        self.assertEqual(explain.get_topic("  CRUISING_SPEED "), topic)

    def test_get_topic_unknown_raises_with_close_match_and_list(self):
        with self.assertRaises(ValueError) as ctx:
            explain.get_topic("crusing-speed")
        msg = str(ctx.exception)
        self.assertIn("crusing-speed", msg)
        self.assertIn("Did you mean: cruising-speed", msg)
        self.assertIn("car-rating", msg)

        with self.assertRaises(ValueError) as ctx2:
            explain.get_topic("zzzz-not-a-topic")
        msg2 = str(ctx2.exception)
        self.assertNotIn("Did you mean:", msg2)
        self.assertIn("Available topics:", msg2)

    def test_for_web_json_serializable_and_clean(self):
        payload = explain.for_web()
        self.assertEqual(set(payload), set(explain.TOPICS))
        raw = json.dumps(payload)
        self.assertNotRegex(raw, r"--[a-zA-Z]")
        for tid, item in payload.items():
            self.assertEqual(item["id"], tid)
            self.assertEqual(item, explain.get_topic(tid))


class FormatCliTest(unittest.TestCase):
    def test_format_cli_directory_plain(self):
        text = explain.format_cli()
        self.assertIn("Inputs:", text)
        self.assertIn("Outputs:", text)
        for tid, topic in explain.TOPICS.items():
            self.assertIn(tid, text)
            self.assertIn(topic.title, text)
        self.assertTrue(text.endswith("\n"))

    def test_format_cli_glossary_markdown(self):
        md = explain.format_cli(markdown=True)
        self.assertTrue(md.startswith("# Drive Well Glossary\n"))
        self.assertIn("## Inputs", md)
        self.assertIn("## Outputs", md)
        for tid, topic in explain.TOPICS.items():
            self.assertIn(f"### {topic.title} (`{tid}`)", md)
            self.assertIn(topic.what, md)
        self.assertNotIn("(None)", md)

    def test_format_cli_single_topic_plain_and_markdown(self):
        plain = explain.format_cli("emissions")
        self.assertIn("Tailpipe CO₂ vs. total well-to-wheel CO₂e (emissions, output)", plain)
        self.assertIn("What it is:", plain)
        self.assertIn("How Drive Well calculates it:", plain)
        self.assertIn("Drive well:", plain)
        self.assertIn("Sources:", plain)
        self.assertIn("https://www.gov.uk/government/publications/greenhouse-gas-reporting-conversion-factors-2026", plain)

        md = explain.format_cli("emissions", markdown=True)
        self.assertTrue(md.startswith("## Tailpipe CO₂ vs. total well-to-wheel CO₂e (`emissions`)"))
        self.assertIn("- **What it is:**", md)
        self.assertIn("- **How Drive Well calculates it:**", md)
        self.assertIn("- **Drive well:**", md)
        self.assertIn("- **Sources:**", md)
        self.assertIn("](https://www.gov.uk/government/publications/greenhouse-gas-reporting-conversion-factors-2026)", md)

    def test_format_cli_handles_url_less_reference(self):
        # fuel-grade includes 'fuel-grades' whose url is None
        plain = explain.format_cli("fuel-grade")
        self.assertIn("Drive Well fuel grade table", plain)
        self.assertNotIn(": None", plain)

        md = explain.format_cli("fuel-grade", markdown=True)
        self.assertIn("Drive Well fuel grade table", md)
        self.assertNotIn("(None)", md)

    def test_format_cli_unknown_raises(self):
        with self.assertRaises(ValueError):
            explain.format_cli("does-not-exist")


if __name__ == "__main__":
    unittest.main()
