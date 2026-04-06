import unittest

from x_bookmark_export.chromium_cookies import _chrome_time_to_unix
from x_bookmark_export.client import _find_bottom_cursor, _find_total_records, _find_tweet_entries
from x_bookmark_export.discovery import _parse_descriptor


class ChromeTimeTests(unittest.TestCase):
    def test_zero_is_session_cookie(self) -> None:
        self.assertIsNone(_chrome_time_to_unix(0))

    def test_webkit_timestamp_is_converted(self) -> None:
        self.assertEqual(_chrome_time_to_unix(11_644_473_600_000_000), 0)
        self.assertEqual(_chrome_time_to_unix(11_644_473_601_000_000), 1)


class ResponseParserTests(unittest.TestCase):
    def test_bottom_cursor_is_found(self) -> None:
        payload = {
            "data": {
                "bookmark_timeline_v2": {
                    "timeline": {
                        "instructions": [
                            {
                                "entries": [
                                    {
                                        "entryId": "cursor-bottom-1",
                                        "content": {
                                            "value": "cursor-abc",
                                            "cursorType": "Bottom",
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                }
            }
        }
        self.assertEqual(_find_bottom_cursor(payload), "cursor-abc")

    def test_tweet_entries_are_found(self) -> None:
        payload = {
            "data": {
                "bookmark_timeline_v2": {
                    "timeline": {
                        "instructions": [
                            {
                                "entries": [
                                    {
                                        "entryId": "tweet-1",
                                        "sortIndex": "100",
                                        "content": {
                                            "itemContent": {
                                                "tweet_results": {
                                                    "result": {
                                                        "__typename": "Tweet",
                                                        "rest_id": "1",
                                                    }
                                                }
                                            }
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                }
            }
        }
        entries = _find_tweet_entries(payload)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["entryId"], "tweet-1")

    def test_total_records_are_found_from_bookmark_metadata(self) -> None:
        payload = {
            "data": {
                "bookmark_timeline_v2": {
                    "timeline": {
                        "metadata": {
                            "totalCount": "125",
                        }
                    }
                }
            }
        }
        self.assertEqual(_find_total_records(payload), 125)

    def test_total_records_ignore_tweet_view_counts(self) -> None:
        payload = {
            "data": {
                "bookmark_timeline_v2": {
                    "timeline": {
                        "instructions": [
                            {
                                "entries": [
                                    {
                                        "entryId": "tweet-1",
                                        "content": {
                                            "itemContent": {
                                                "tweet_results": {
                                                    "result": {
                                                        "__typename": "Tweet",
                                                        "rest_id": "1",
                                                        "views": {
                                                            "count": "999",
                                                            "state": "EnabledWithCount",
                                                        },
                                                    }
                                                }
                                            }
                                        },
                                    }
                                ]
                            }
                        ]
                    }
                }
            }
        }
        self.assertIsNone(_find_total_records(payload))


class DiscoveryParserTests(unittest.TestCase):
    def test_bookmarks_descriptor_is_parsed(self) -> None:
        snippet = (
            'e.exports={queryId:"YCrjINs3IPbkSl5FQf_tpA",operationName:"Bookmarks",'
            'operationType:"query",metadata:{featureSwitches:["a","b"],fieldToggles:["x"]}}'
        )
        descriptor = _parse_descriptor(snippet, source_path="/tmp/cache.js")
        self.assertIsNotNone(descriptor)
        assert descriptor is not None
        self.assertEqual(descriptor.query_id, "YCrjINs3IPbkSl5FQf_tpA")
        self.assertEqual(descriptor.operation_name, "Bookmarks")
        self.assertEqual(descriptor.feature_switches, ["a", "b"])
        self.assertEqual(descriptor.field_toggles, ["x"])


if __name__ == "__main__":
    unittest.main()
