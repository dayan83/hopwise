"""Whitespace-only aliases for a small reviewed set of metropolitan names.

Names, not IDs, from Transport Victoria's Belgrave, Glen Waverley and
Hurstbridge line station lists (reviewed 29 November 2026):
https://transport.vic.gov.au/route/2/belgrave-line
https://transport.vic.gov.au/route/7/glen-waverley-line
https://transport.vic.gov.au/route/8/hurstbridge-line

PTV search still verifies every identity. This is not a network catalogue,
spelling correction, route map or persistent stop-ID cache.
"""


CANONICAL_MULTIWORD_NAMES = (
    "Box Hill", "Glen Waverley", "Mount Waverley", "East Malvern", "Glen Iris",
    "East Richmond", "North Richmond", "West Richmond", "Flinders Street",
    "Southern Cross", "Melbourne Central",
)


def station_name_key(name: str) -> str:
    spaced = " ".join(name.split()).casefold().removesuffix(" station").strip()
    return "".join(spaced.split())


def canonical_search_term(query: str, *, names=CANONICAL_MULTIWORD_NAMES) -> str:
    """Rewrite a name only if one canonical spelling has the exact compact key."""
    matches = {name for name in names if station_name_key(name) == station_name_key(query)}
    return next(iter(matches)) if len(matches) == 1 else query.strip()
