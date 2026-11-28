"""Amsterdam walkable. The other Amsterdam themes live in med.py."""
from _common import trip, hotel, stay_area, day, sight, route, dish, faq, stop

TRIPS = []


def add(record):
    TRIPS.append(record)


add(trip(
    slug="amsterdam-city-center-walkable",
    title="Walkable Amsterdam: canals, courtyards, and one serious museum",
    location="Amsterdam, Netherlands",
    summary=(
        "Four nights on the canal belt for people who want to walk out the door and be in the city, "
        "not ride a tram to it. The plan stays inside the Singel–Herengracht–Keizersgracht–Prinsengracht "
        "ring, with one museum morning and evenings in brown cafés rather than a nightlife crawl."
    ),
    who="A couple or two friends who like walking, art, and sitting by a canal at the end of the day.",
    best_time="Late April to June, or September. King's Day (27 April) is a street party, not a walking trip. July and August are crowded and the canals can smell.",
    nights=4,
    hook="4 nights · Canal belt on foot · $180–320/night",
    constraints=["Walkable city center", "No car", "Museums and canals, not a theme park"],
    lodging="$180–320",
    daily="$260–380",
    neighborhoods=[
        stay_area("Grachtengordel (Canal Belt)", "The UNESCO canal ring is the walk. Stay on Herengracht, Keizersgracht, or Prinsengracht and the museums, Jordaan, and station are all on foot."),
        stay_area("Jordaan", "A tighter street grid of small shops and cafés just west of the Prinsengracht. Quieter at night than Leidseplein and still central."),
    ],
    hotels=[
        hotel("Pulitzer Amsterdam", "Canal belt, Reestraat", "Twenty-five restored canal houses stitched into one hotel between the Nine Streets and the Jordaan. You walk everywhere this itinerary goes.", "$280–480", "Amsterdam", "https://www.pulitzeramsterdam.com/"),
        hotel("Hotel Estheréa", "Singel", "A family-run canal house on the Singel since the 1940s. Smaller and calmer than the big design hotels, and still inside the ring.", "$190–320", "Amsterdam", "https://www.estherea.nl/"),
        hotel("The Hoxton, Amsterdam", "Herengracht", "A reliable walkable base on the Herengracht with a lobby people actually use. Rooms are compact; the location is the point.", "$180–340", "Amsterdam", "https://thehoxton.com/amsterdam/"),
    ],
    itinerary=[
        day(1, "Nine Streets and the Jordaan", "Arrive, drop bags, and learn the canal ring on foot before the museums.", "Walk from Centraal Station down Damrak only as far as you must, then cut west to the Singel and follow it to the Nine Streets (Negen Straatjes).", "Cross into the Jordaan. Noordermarkt if it is Monday or Saturday, otherwise the hofjes — the hidden courtyards — along Egelantiersgracht.", "Dinner in the Jordaan. Café de Reiger or Toscanini if you booked; a simpler stop is a broodje haring from a street stall and bitterballen afterward.", "Trams are for rain. The hotel-to-dinner walk should be under 20 minutes.", "Jordaan"),
        day(2, "Museumplein, slowly", "One museum, not three. The rest of the day is the park and the old city on foot.", "Rijksmuseum for the Gallery of Honour: The Night Watch, the dollhouses, the ship models. Two hours is enough.", "Vondelpark if you want grass, or the Van Gogh Museum if the Rijksmuseum left you wanting more. Do not do both plus the Stedelijk.", "Walk back via the Leidsegracht at dusk. Dinner around Utrechtsestraat, which has better restaurants than Leidseplein.", "Book the Rijksmuseum for a 9:00 or 10:00 entry. Afternoon tickets are a shuffle.", "Rijksmuseum"),
        day(3, "The old side, on purpose", "The medieval street pattern east of Dam Square, which most canal-belt walks skip.", "Begijnhof, then a coffee on Spui. The civic-guard courtyard is the quietest square in the center.", "Ons' Lieve Heer op Solder, the hidden Catholic church in an attic on the Oudezijds Voorburgwal, then the Waag on Nieuwmarkt.", "Dinner in De Pijp if you want a neighborhood that is not performing for visitors. It is a 25-minute walk or one tram.", "The Red Light District is on this route. Walk through; you do not need to linger.", "Begijnhof, Amsterdam"),
        day(4, "A canal, then the station", "A last morning that is still a walk, not a dash to the airport.", "Anne Frank House only if you already hold a timed ticket. If not, walk the Prinsengracht and Westerkerk instead of buying a same-day disappointment.", "The Royal Palace on Dam Square if it is open, or a last canal loop on the Herengracht.", "Leave for Schiphol from Centraal. The train is about 15 minutes. Eat before you go; the station food is a compromise.", "Anne Frank tickets go on sale about six weeks out and sell through. Have a plan that does not depend on them.", "Anne Frank House"),
    ],
    attractions=[
        sight("Rijksmuseum", "The Dutch Golden Age, in the building that was designed to hold it.", "Enter through the bike-tunnel side and go straight to the Gallery of Honour.", "Rijksmuseum"),
        sight("Anne Frank House", "The actual annex. It is small, and that is the point.", "Tickets are timed and online. Without one, see the exterior and Westerkerk.", "Anne Frank House"),
        sight("Vondelpark", "The city's front lawn, a 20-minute walk from the museums.", "The rose garden is at the far end, away from the Leidseplein entrance.", "Vondelpark"),
        sight("Begijnhof", "A 14th-century courtyard of almshouses one block from the noise of Spui.", "Keep your voice down. People live here.", "Begijnhof, Amsterdam"),
        sight("Jordaan", "The walkable neighborhood: canals, shops, and cafés with no single sight.", "Monday and Saturday mornings are Noordermarkt.", "Jordaan"),
        sight("Royal Palace of Amsterdam", "The city hall that became a palace, sitting on thousands of wooden piles on Dam Square.", "The Citizen's Hall is the room. The rest is context.", "Royal Palace of Amsterdam"),
        sight("Ons' Lieve Heer op Solder", "A complete secret church built into a canal-house attic.", "Combine it with a walk up the Zeedijk rather than a museum sprint.", "Ons' Lieve Heer op Solder"),
    ],
    scenic_routes=[
        route("Canal Ring walk", "Singel to Herengracht to Keizersgracht to Prinsengracht, starting at the flower market and ending at Westerkerk. Bridges, gables, and houseboats the whole way.", "About 6 km, 2 hours with stops"),
        route("Ferry to Amsterdam Noord", "The free ferry behind Centraal Station to Buiksloterweg. The Eye Filmmuseum and the IJ waterfront, then the same ferry back. No ticket.", "15 minutes each way"),
        route("Train to Zaanse Schans", "Windmills and wooden houses. Go early and leave by mid-afternoon so it stays a side trip, not the day.", "20 minutes from Centraal, plus a short bus"),
    ],
    transport="Walk. This itinerary does not need a tram pass if you are honest about distances. Buy a couple of single GVB rides for rain or for De Pijp. Bikes are right for locals and a menace for first-timers on the inner ring. Schiphol is a direct train from Centraal Station.",
    food=[
        dish("Bitterballen", "Any brown café in the Jordaan", "Crisp beef ragout croquettes. Mustard, not ketchup. One order is a snack, not dinner."),
        dish("Haring", "A street stall, not a restaurant", "Raw herring with onion and pickles, eaten standing up."),
        dish("Rijsttafel", "A smaller Indonesian spot on the Utrechtsestraat", "A shared table of small dishes. Order one rijsttafel for two, not two."),
        dish("Appeltaart", "Winkel 43 on the Noordermarkt, or Café Papeneiland", "Thick, not fancy. Papeneiland is the 1642 café on a canal corner."),
    ],
    tips=[
        "Book the Rijksmuseum and, if you want it, the Anne Frank House before you book dinner.",
        "Damrak, between the station and Dam Square, is the worst of the city. Leave it quickly.",
        "Many staircases are steep and rooms are small. Read the room size before you fall for a canal view.",
        "Tipping is rounding up or 5–10% if someone looked after you. It is not 20%.",
    ],
    faqs=[
        faq("Can I do this without a bike?", "Yes. This itinerary is written for walking. A bike is useful later, not required for four nights in the center."),
        faq("Is the Anne Frank House worth planning around?", "Yes, if you have a ticket. The house is the argument. The line without a ticket is not."),
        faq("How many museums in one day?", "One. Museumplein looks efficient on a map and feels like a chore if you stack the Rijksmuseum, Van Gogh, and the Stedelijk."),
        faq("What does a walkable hotel actually cost?", "A real canal-belt room is often $200–350. Under $150 usually means a tiny room, a hostel, or a hotel by the station."),
    ],
    map_places=[
        stop("Rijksmuseum", "Amsterdam", "Netherlands", "Rijksmuseum"),
        stop("Vondelpark", "Amsterdam", "Netherlands", "Vondelpark"),
        stop("Begijnhof", "Amsterdam", "Netherlands", "Begijnhof, Amsterdam"),
        stop("Jordaan", "Amsterdam", "Netherlands", "Jordaan"),
        stop("Anne Frank House", "Amsterdam", "Netherlands", "Anne Frank House"),
        stop("Amsterdam Centraal station", "Amsterdam", "Netherlands", "Amsterdam Centraal station"),
    ],
    budget_notes="Lodging is the swing factor: $180–320 for a proper small hotel on the canals, more at Pulitzer on weekends. Food can stay at $60–90 a day if you mix stalls, cafés, and one sit-down dinner. Museums are about $25 each. The walk itself is free.",
))
