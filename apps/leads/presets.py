"""Industry pipeline presets. Pure data, also imported by data migrations — keep it import-free.

Each stage is (key, name, kind). ``key`` is a stable identifier used by code
(e.g. the travel "Record quote" action moves leads to ``quote_shared``); owners
may rename stages freely without breaking that behaviour.
"""

OPEN, WON, LOST = "open", "won", "lost"

PRESETS = {
    "showroom": {
        "name": "Showroom sales",
        "stages": [
            ("new", "New Enquiry", OPEN),
            ("demo", "Product Demo", OPEN),
            ("negotiation", "Negotiation", OPEN),
            ("follow_up", "Follow-up", OPEN),
            ("won", "Sale Closed", WON),
            ("lost", "Lost", LOST),
        ],
    },
    "coaching": {
        "name": "Admissions",
        "stages": [
            ("new", "New Enquiry", OPEN),
            ("counselling", "Counselling Done", OPEN),
            ("demo_class", "Demo Class", OPEN),
            ("follow_up", "Follow-up", OPEN),
            ("won", "Admission Confirmed", WON),
            ("lost", "Lost", LOST),
        ],
    },
    "agency": {
        "name": "Client projects",
        "stages": [
            ("new", "New Enquiry", OPEN),
            ("requirement", "Requirement Discussion", OPEN),
            ("proposal", "Proposal Sent", OPEN),
            ("negotiation", "Negotiation", OPEN),
            ("won", "Deal Won", WON),
            ("lost", "Lost", LOST),
        ],
    },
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
