"""Personalised venue recommendations.

Explore's "Recommended" order learns from what each person does in the app: the sports they book
and follow, venues they book, favourite, rate and look at, the days and hours they usually play,
their usual price and the area they play in. People with little or no history (and guests) get a
quality, popularity and proximity ranking instead, and personal signals fade in as history grows.

Privacy: only the person's own activity is used for their own list, the only new data kept is a
per-venue view counter (deleted after 180 days, on account deletion, and when the person turns
personalisation off), and the device location is never stored.
"""
