import unittest
from unittest.mock import patch

from meteopy.utils import browser_location


class BrowserLocationTests(unittest.TestCase):
    def test_pending_location_is_applied_once_a_result_arrives(self):
        with (
            patch.object(browser_location.st, "session_state", {}),
            patch.object(browser_location, "lookup_position", side_effect=[
                {}, {"position": {"lat": 0, "lng": -122.4194}},
            ]) as lookup,
        ):
            self.assertIsNone(browser_location.get_browser_location())
            self.assertEqual((0, -122.4194), browser_location.get_browser_location())
            self.assertEqual((0, -122.4194), browser_location.get_browser_location())
            self.assertEqual(2, lookup.call_count)

    def test_failed_or_invalid_lookup_does_not_retry(self):
        for position in ({}, {"lat": 91, "lng": 0}):
            with (
                self.subTest(position=position),
                patch.object(browser_location.st, "session_state", {}),
                patch.object(browser_location, "lookup_position",
                             return_value={"position": position}) as lookup,
            ):
                self.assertIsNone(browser_location.get_browser_location())
                self.assertIsNone(browser_location.get_browser_location())
                lookup.assert_called_once()
