"""Industry pipeline presets. Pure data, also imported by data migrations — keep it import-free.

Each stage is (key, name, kind). ``key`` is a stable identifier used by code
(e.g. the travel "Record quote" action moves leads to ``quote_shared``); owners
may rename stages freely without breaking that behaviour.
"""

OPEN, WON, LOST = "open", "won", "lost"

PRESETS = {
    "travel": {
        "name": "Tour & Travel",
        "stages": [
            ("new", "New Enquiry", OPEN),
            ("requirements", "Requirements Collected", OPEN),
            ("quote_shared", "Quote Shared", OPEN),
            ("follow_up", "Follow-up", OPEN),
            ("booking_confirmed", "Booking Confirmed", WON),
            ("trip_completed", "Trip Completed", WON),
            ("lost", "Lost", LOST),
        ],
    },
}
