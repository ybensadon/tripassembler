#!/usr/bin/env python3
"""Retitle curated trips and move mismatched themes onto honest slugs.

Writes content/redirects.json. Safe to re-run only on the pre-rename JSON
filenames; it no-ops when a source slug file is already gone.
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTENT = os.path.join(ROOT, "content", "trips")
REDIRECTS = os.path.join(ROOT, "content", "redirects.json")

# old slug -> (new slug or None, H1, replacement summary or None, hook or None)
# H1 is the on-page heading. "| TripAssembler" is added when the pair fits 50-60.
CHANGES = {
    "amsterdam-city-center-walkable": (None, "Walkable Hotels in Amsterdam Center", None, "4 nights · Canal belt on foot"),
    "amsterdam-mountain-or-nature-view": (
        "amsterdam-parks-and-dunes",
        "Best Parks and Dunes near Amsterdam",
        "Amsterdam has no mountains. This is four nights of the nature you can actually reach: Vondelpark, the polders of Waterland, and one dune day on the North Sea coast.",
        "4 nights · Parks, polders, dunes",
    ),
    "amsterdam-with-private-pool": (
        "amsterdam-hotels-with-a-pool",
        "Amsterdam Hotels with a Private Pool or Swimming Pool",
        "A private pool in a canal house is not a real Amsterdam product. These are hotels with an actual pool: an in-room pool suite in Akersloot, and two central hotels whose pools are shared spas.",
        "4 nights · Hotels with a pool",
    ),
    "athens-2-bedroom-under-400night": (None, "Athens Apartments with Two Bedrooms", None, None),
    "athens-near-the-beach-under-300": (None, "Beach Hotels near Athens under $300", None, None),
    "bali-2-bedroom-under-400night": (None, "Two-Bedroom Villas in Seminyak, Bali", None, None),
    "bali-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Bali", None, None),
    "bali-near-the-beach-under-300": (None, "Sanur Beach Hotels in Bali under $300", None, None),
    "bali-pet-friendly": (
        "bali-beach-week-without-pets",
        "Bali Beach Hotels, Leave the Dog Home",
        "Most Bali villas refuse pets, and rabies rules make bringing a dog a bad plan. This is a beach week in Sanur and Seminyak for travelers who will leave the dog at home.",
        "4 nights · Beach week, no pets",
    ),
    "banff-city-center-walkable": (None, "Best Walkable Hotels in Banff Town", None, None),
    "banff-mountain-or-nature-view": (None, "Best Mountain-View Hotels in Banff", None, None),
    "banff-quiet-romantic-getaway": (None, "Quiet Romantic Hotels near Lake Louise", None, None),
    "bangkok-pet-friendly": (None, "Best Pet-Friendly Hotels in Bangkok", None, None),
    "barcelona-city-center-walkable": (None, "Walkable Hotels in Barcelona Center", None, None),
    "barcelona-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Barcelona", None, None),
    "budapest-pet-friendly": (None, "Best Pet-Friendly Hotels in Budapest", None, None),
    "budapest-with-private-pool": (
        "budapest-hotels-with-a-pool",
        "Budapest Hotels with a Swimming Pool",
        "Budapest's famous baths are not a private pool in your room. This page is three well-known hotels with a real hotel pool, all of them shared, plus the thermal baths as a day out.",
        "4 nights · Hotels with a pool",
    ),
    "cancun-budget-under-200night": (None, "Budget Hotels in the Cancun Hotel Zone", None, None),
    "cancun-luxury-with-ocean-view": (None, "Oceanfront Luxury Hotels in Cancun", None, None),
    "cancun-near-the-beach-under-300": (None, "Cancun Beach Hotels under $300 a Night", None, None),
    "cape-town-luxury-with-ocean-view": (None, "Atlantic View Luxury Hotels, Cape Town", None, None),
    "cape-town-quiet-romantic-getaway": (None, "Quiet Romantic Hotels in Cape Town", None, None),
    "dubai-2-bedroom-under-400night": (None, "Dubai Two-Bedroom Apartments under $400", None, None),
    "dubai-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Dubai", None, None),
    "dubai-luxury-with-ocean-view": (None, "Best Gulf-View Luxury Hotels in Dubai", None, None),
    "dubrovnik-2-bedroom-under-400night": (None, "Two-Bedroom Apartments in Dubrovnik", None, None),
    "dubrovnik-budget-under-200night": (None, "Budget Hotels in Dubrovnik Old Town", None, None),
    "iceland-luxury-with-ocean-view": (None, "Best Harbor Luxury Hotels in Reykjavik", None, None),
    "kyoto-luxury-with-ocean-view": (
        "kyoto-luxury-garden-hotels",
        "Best Luxury Garden Hotels in Kyoto",
        "Kyoto is inland. This is four nights of the city's real luxury: a Higashiyama garden hotel, Aman Kyoto in the northern hills, and a river ryokan. The water in town is the Kamogawa.",
        "4 nights · Gardens and a ryokan",
    ),
    "lisbon-budget-under-200night": (None, "Best Budget Hotels in Lisbon Baixa", None, None),
    "lisbon-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Lisbon", None, None),
    "lisbon-with-private-pool": (
        "lisbon-hotels-with-a-pool",
        "Lisbon Hotels with a Swimming Pool",
        "A private pool in Alfama is not the product. This page is honest about Lisbon hotels that have a pool at all: one shared rooftop, and two well-known stays that do not have one.",
        "4 nights · Hotels with a pool",
    ),
    "london-budget-under-200night": (
        "london-budget-hotels",
        "Best Budget Hotels in Central London",
        "A central London room under $200 is a Premier Inn on a shoulder-season weeknight, and it misses in June, July, and on Saturdays. This is the budget version that actually exists: three central Premier Inns, and the weeks the cap fails.",
        "4 nights · Central Premier Inns",
    ),
    "london-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in London", None, None),
    "london-luxury-with-ocean-view": (
        "london-thames-luxury-hotels",
        "Luxury Thames-Side Hotels in London",
        "London hotels do not face the ocean. The luxury version of that search is a Thames-side room, a park view, or a Mayfair townhouse, with Brighton as the separate beach trip.",
        "4 nights · River, park, or Mayfair",
    ),
    "london-near-the-beach-under-300": (
        "brighton-beach-hotels-under-300",
        "Best Brighton Beach Hotels under $300",
        "London is not on a swimming beach. The trip that matches this search sleeps in Brighton, an hour from the city, in hotels that can sit under $300 off the busiest weekends.",
        "3 nights · Brighton beach",
    ),
    "london-quiet-romantic-getaway": (None, "Best Quiet Romantic Hotels in London", None, None),
    "los-angeles-2-bedroom-under-400night": (None, "Two-Bedroom Apartments in Los Angeles", None, None),
    "los-angeles-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Los Angeles", None, None),
    "maldives-2-bedroom-under-400night": (
        "maldives-midrange-resorts",
        "Midrange Maldives Resorts by Speedboat",
        "A two-bedroom overwater villa under $400 is not a real Maldives rate. These are well-known midrange islands a short boat from Male, with the prices they actually charge.",
        "4 nights · Speedboat resorts",
    ),
    "maldives-family-friendly-with-kitchen": (None, "Family Resorts a Short Boat from Male", None, None),
    "maldives-pet-friendly": (
        "maldives-short-boat-resorts",
        "Maldives Resorts a Short Boat from Male",
        "Importing a dog into the Maldives is prohibited, and no resort on this page accepts one. Leave the dog at home. This is four nights on famous islands a short speedboat from Male.",
        "4 nights · Short boat from Male",
    ),
    "maldives-with-private-pool": (None, "Maldives Villas with a Private Pool", None, None),
    "marrakech-2-bedroom-under-400night": (None, "Best Marrakech Riads with Two Bedrooms", None, None),
    "marrakech-luxury-with-ocean-view": (
        "marrakech-luxury-riad-hotels",
        "Luxury Riads in the Marrakech Medina",
        "Marrakech has no ocean. This is the luxury stay the city does have: a medina palace hotel, a garden riad, and the Atlas on the horizon rather than a sea view.",
        "4 nights · Medina luxury",
    ),
    "marrakech-near-the-beach-under-300": (
        "essaouira-beach-hotels-under-300",
        "Best Essaouira Beach Hotels under $300",
        "Marrakech is inland. The beach trip paired with it is Essaouira, on the Atlantic, where a well-known hotel can sit under $300 outside August and the holidays.",
        "4 nights · Essaouira beach",
    ),
    "marrakech-with-private-pool": (None, "Marrakech Riads with a Private Pool", None, None),
    "maui-2-bedroom-under-400night": (None, "Best Two-Bedroom Condos in Kihei, Maui", None, None),
    "maui-pet-friendly": (None, "Hawaii Animal Quarantine Before Any Pet-Friendly Maui Hotel", None, None),
    "maui-quiet-romantic-getaway": (None, "Best Quiet Romantic Hotels on Maui", None, None),
    "maui-with-private-pool": (None, "Best Wailea Villas with a Private Pool", None, None),
    "miami-luxury-with-ocean-view": (None, "Best Oceanfront Luxury Hotels in Miami", None, None),
    "miami-mountain-or-nature-view": (
        "miami-everglades-day-trips",
        "Best Everglades Day Trips from Miami",
        "Miami has no mountains. The nature trip is the Everglades, Cape Florida, and Oleta River, with a Coconut Grove base that makes those days easy.",
        "4 nights · Everglades and the cape",
    ),
    "miami-near-the-beach-under-300": (None, "South Beach Hotels under $300 a Night", None, None),
    "miami-pet-friendly": (None, "Pet-Friendly Hotels in Miami Beach", None, None),
    "mykonos-2-bedroom-under-400night": (None, "Two-Bedroom Stays in Ano Mera, Mykonos", None, None),
    "mykonos-budget-under-200night": (None, "Best Budget Hotels in Mykonos Town", None, None),
    "mykonos-city-center-walkable": (None, "Best Walkable Hotels in Mykonos Town", None, None),
    "mykonos-luxury-with-ocean-view": (None, "Ocean-View Luxury Hotels in Mykonos", None, None),
    "mykonos-pet-friendly": (None, "Best Pet-Friendly Hotels in Mykonos", None, None),
    "new-york-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in New York", None, None),
    "new-york-luxury-with-ocean-view": (
        "manhattan-luxury-hotels",
        "Luxury Hotels in Manhattan, New York",
        "Manhattan luxury hotels look at the park or the river, not the ocean. This is that stay: three classic hotels, and no pretend Atlantic view from Midtown.",
        "4 nights · Park or river views",
    ),
    "new-york-mountain-or-nature-view": (
        "hudson-valley-from-new-york",
        "Hudson Valley Day Trips from New York",
        "New York City is not a mountain town. This trip uses the Ramble in Central Park and a train up the Hudson to Dia Beacon and the valley, which is the nature day that actually works.",
        "4 nights · Park, then the Hudson",
    ),
    "new-york-pet-friendly": (None, "Best Pet-Friendly Hotels in New York", None, None),
    "new-york-quiet-romantic-getaway": (None, "Best Quiet Romantic Hotels in New York", None, None),
    "oahu-with-private-pool": (
        "oahu-houses-with-a-private-pool",
        "Oahu Vacation Houses with a Private Pool",
        "Waikiki hotel pools are shared. A private pool on Oahu is a house, usually in Kailua or on the North Shore, not a tower room on the beach.",
        "4 nights · A house with a pool",
    ),
    "osaka-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Osaka", None, None),
    "osaka-luxury-with-ocean-view": (
        "osaka-bay-view-hotels",
        "Osaka Bay Waterfront Luxury Hotels",
        "Osaka's water is the bay, not the open Pacific. These are the luxury hotels with a real bay or waterfront view, and the ones whose view is the city instead.",
        "4 nights · Bay, not open ocean",
    ),
    "osaka-with-private-pool": (
        "osaka-hotels-with-a-pool",
        "Best Osaka Hotels with a Swimming Pool",
        "Private pools are not an Osaka hotel product. This page names three excellent stays and says plainly which, if any, have a shared pool rather than inventing a villa.",
        "4 nights · Honest pool advice",
    ),
    "paris-2-bedroom-under-400night": (None, "Two-Bedroom Apartments in Paris under $400", None, None),
    "paris-city-center-walkable": (None, "Best Walkable Hotels in Central Paris", None, None),
    "paris-mountain-or-nature-view": (
        "fontainebleau-from-paris",
        "Fontainebleau Forest Trip from Paris",
        "Paris has no mountains. The nature trip is the forest at Fontainebleau, with the Bois de Vincennes and the Bois de Boulogne as the in-city green.",
        "4 nights · Forest, not mountains",
    ),
    "paris-near-the-beach-under-300": (
        "deauville-beach-hotels",
        "Best Deauville Beach Hotels from Paris",
        "Paris is inland. The beach its residents take the train to is Deauville–Trouville, about two hours from Saint-Lazare, and that is where this trip sleeps.",
        "3 nights · Deauville beach",
    ),
    "paris-with-private-pool": (
        "paris-hotels-with-a-pool",
        "Best Paris Hotels with a Swimming Pool",
        "An in-room private pool is not a central Paris product. These hotels have real pools, and every one of them is shared. Book one for the swim, not for a private villa.",
        "4 nights · Shared hotel pools",
    ),
    "phuket-budget-under-200night": (None, "Budget Beach Hotels in Patong, Phuket", None, None),
    "phuket-city-center-walkable": (None, "Walkable Hotels in Phuket Old Town", None, None),
    "prague-2-bedroom-under-400night": (None, "Prague Apartments with Two Bedrooms", None, None),
    "prague-city-center-walkable": (None, "Walkable Hotels in Prague Old Town", None, None),
    "prague-luxury-with-ocean-view": (
        "prague-river-view-hotels",
        "Prague Hotels with Vltava River Views",
        "Prague has no ocean. The luxury water view is the Vltava, with the castle across the river, at hotels that have been on that bank for years.",
        "4 nights · River and castle views",
    ),
    "prague-quiet-romantic-getaway": (None, "Best Quiet Romantic Hotels in Prague", None, None),
    "prague-with-private-pool": (
        "prague-hotels-with-a-spa-pool",
        "Best Prague Hotels with a Spa Pool",
        "Central Prague hotels do not offer a private pool. The honest version is a luxury hotel with a shared spa or vitality pool, which is what these three actually have.",
        "4 nights · Spa pools, shared",
    ),
    "rome-city-center-walkable": (None, "Best Walkable Hotels in Central Rome", None, None),
    "rome-with-private-pool": (
        "rome-hotels-with-a-pool",
        "Best Rome Hotels with a Swimming Pool",
        "A private pool inside the old walls is not a real Rome category. These are the pools that exist: a shared spa pool, a rooftop that is shut until summer 2027, and full-size outdoor pools on Monte Mario.",
        "4 nights · Shared pools only",
    ),
    "santorini-2-bedroom-under-400night": (None, "Two-Bedroom Stays in Santorini Villages", None, None),
    "santorini-budget-under-200night": (None, "Best Budget Hotels in Fira, Santorini", None, None),
    "santorini-mountain-or-nature-view": (
        "santorini-caldera-view-hotels",
        "Best Santorini Caldera View Hotels",
        "Santorini's view is the volcanic caldera, not a green mountain. This trip stays for that cliff and the hike from Fira to Oia, and says so in plain language.",
        "4 nights · Caldera, not mountains",
    ),
    "santorini-pet-friendly": (None, "Best Pet-Friendly Hotels in Santorini", None, None),
    "singapore-near-the-beach-under-300": (None, "Best Singapore Beach Hotels under $300", None, None),
    "split-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Split", None, None),
    "split-near-the-beach-under-300": (None, "Split Beach Hotels under $300 a Night", None, None),
    "split-quiet-romantic-getaway": (None, "Best Quiet Romantic Hotels in Split", None, None),
    "sydney-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Sydney", None, None),
    "tokyo-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Tokyo", None, None),
    "tokyo-mountain-or-nature-view": (
        "hakone-day-trips-from-tokyo",
        "Hakone from Tokyo: 4 Nights with One Night in Gora",
        "A Fuji view from a Shinjuku window is rare and usually a cloud. This trip puts the mountain day in Hakone or Kawaguchiko and keeps Meiji Jingu for the city morning.",
        "4 nights · Three in Tokyo, one in a Gora ryokan",
    ),
    "tulum-pet-friendly": (None, "Pet-Friendly Tulum? Beach Hotels and the Pet Rules", None, None),
    "tulum-quiet-romantic-getaway": (None, "Best Quiet Romantic Hotels in Tulum", None, None),
    "tulum-with-private-pool": (None, "Tulum Beach Hotels with a Plunge Pool", None, None),
    "vienna-2-bedroom-under-400night": (None, "Vienna Apartments with Two Bedrooms", None, None),
    "vienna-city-center-walkable": (None, "Best Walkable Hotels in Central Vienna", None, None),
    "vienna-family-friendly-with-kitchen": (None, "Family Hotels with Kitchens in Vienna", None, None),
}

DATE_FIXES = (
    (
        "closed from 5 October 2026 until summer 2027",
        "closed since 5 October 2026 and stays shut until summer 2027",
    ),
    (
        "A two-bedroom layout was announced for December 2026; before that, book the family apartment and ask how the beds are divided.",
        "A two-bedroom layout was announced for December 2026. Until that layout is actually on sale, book the family apartment and ask how the beds are divided.",
    ),
)


def walk_strings(value, fixes):
    if isinstance(value, str):
        for old, new in fixes:
            value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [walk_strings(item, fixes) for item in value]
    if isinstance(value, dict):
        return {key: walk_strings(item, fixes) for key, item in value.items()}
    return value


def main():
    raise SystemExit(
        "scripts/apply_seo.py is retired. content/trips JSON is canonical and "
        "running this would overwrite the Dec 1 2026 titles and destroy redirects.json. "
        "Edit the trip JSON files directly."
    )
    # Unreachable. Left below so the old CHANGES map stays visible as history.


def _retired_main():
    files = {name[:-5]: name for name in os.listdir(CONTENT) if name.endswith(".json")}
    missing = [slug for slug in CHANGES if slug not in files]
    extra = [slug for slug in files if slug not in CHANGES]
    if missing or extra:
        raise SystemExit(f"slug mismatch missing={missing} extra={extra}")
    titles = []
    redirects = {}
    for old, (new, title, summary, hook) in CHANGES.items():
        titles.append(title)
        if new and new != old:
            redirects[old] = new
    if len(titles) != len(set(titles)):
        dupes = [t for t in titles if titles.count(t) > 1]
        raise SystemExit(f"duplicate titles {set(dupes)}")
    bad = []
    for title in titles:
        full = title + " | TripAssembler"
        # document_title() adds the brand suffix only when the pair still fits 60.
        if 50 <= len(full) <= 60 or 45 <= len(title) <= 60:
            continue
        bad.append((len(full), title))
    if bad:
        raise SystemExit("title length\n" + "\n".join(f"{n} {t}" for n, t in bad))
    for old, (new, title, summary, hook) in CHANGES.items():
        path = os.path.join(CONTENT, files[old])
        trip = json.load(open(path, encoding="utf-8"))
        trip = walk_strings(trip, DATE_FIXES)
        dest = new or old
        trip["slug"] = dest
        trip["title"] = title
        if summary:
            trip["summary"] = summary
        if hook:
            trip["hook"] = hook
        if new and new != old:
            trip["constraints"] = [title] + [
                item for item in (trip.get("constraints") or []) if "ocean" not in str(item).lower()
            ][:3]
        out = os.path.join(CONTENT, dest + ".json")
        with open(out, "w", encoding="utf-8") as handle:
            json.dump(trip, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        if out != path:
            os.remove(path)
    with open(REDIRECTS, "w", encoding="utf-8") as handle:
        json.dump(redirects, handle, indent=2, sort_keys=True)
        handle.write("\n")
    print(f"titles {len(titles)} redirects {len(redirects)}")


if __name__ == "__main__":
    main()
