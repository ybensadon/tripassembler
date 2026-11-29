#!/usr/bin/env python3
"""Add a general getting_there block to every curated trip JSON file.

Curated pages have no traveler origin. Copy stays approximate: real airports,
typical routings, no flight numbers, no schedules, no prices.
"""
import copy
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import trip_seo

TRIPS = os.path.join(ROOT, "content", "trips")

EAST = (
    "Usually the simplest trip from the East Coast. "
    "A one-stop can cost less and takes longer."
)
EAST_TIP = (
    "Nonstops from the large Northeast airports are the common pattern. "
    "Confirm the season with the airline before you count on one."
)
WEST_SAVE = "A nonstop avoids a connection and usually costs more than stopping once."
WEST_STOP = (
    "One stop is the normal pattern from the West Coast. "
    "It adds several hours, and it is often the routing that actually exists."
)
LONDON_HOP = "A short nonstop from London. A one-stop is rarely worth it on this city pair."
CHEAPER = "Usually cheaper than the obvious nonstop, and it adds time on the ground or a connection."
NO_FARE = "Fares move with the season and the day of the week. This is a pattern, not a quote."


def flight(routing, airlines, travel_time, stops, tradeoff, tip):
    return {
        "routing": routing,
        "airlines": airlines,
        "travel_time": travel_time,
        "stops": stops,
        "tradeoff": tradeoff,
        "tip": tip,
    }


def airport(code, name, why):
    return {"code": code, "name": name, "why": why}


def transfer(mode, time, cost, detail):
    return {"mode": mode, "time": time, "cost": cost, "detail": detail}


def drive(route, distance, hours, scenic_stops, notes):
    return {
        "route": route,
        "distance": distance,
        "hours": hours,
        "scenic_stops": scenic_stops,
        "notes": notes,
    }


def spec(mode, reason, airports, flights, ground, tips, drive_option=None):
    return {
        "mode": mode,
        "reason": reason,
        "airports": airports,
        "flights": flights,
        "transfer": ground,
        "tips": tips,
        "drive": drive_option,
    }


TIPS = [
    "Compare a nonstop with a one-stop on your dates before you pay extra for the shorter trip.",
    NO_FARE,
    "Tell the transfer the neighborhood, not only the city. Shoulder season and midweek departures are usually the cheaper pattern.",
]


SPECS = {
    "paris": spec(
        "fly",
        "From North America this is a flight into Paris. From London, Brussels, or Amsterdam the train is often the easier arrival. This trip then stays in {area}.",
        [
            airport("CDG", "Paris Charles de Gaulle", "The main long-haul airport. RER B runs toward the center."),
            airport("ORY", "Paris Orly", "Closer in for some neighborhoods, and more of a European airport than a long-haul one."),
        ],
        [
            flight("New York, Boston, or Washington to CDG", "Air France, Delta, and other transatlantic airlines that commonly fly these city pairs", "about 7 to 8 hours eastbound", "nonstop", EAST, EAST_TIP),
            flight("San Francisco or Los Angeles to CDG", "Air France and United are typical when a West Coast nonstop is scheduled", "about 11 hours nonstop, longer with a connection", "nonstop or 1-stop", WEST_SAVE, "If the nonstop is not on your dates, one connection via the East Coast, London, or Amsterdam is the ordinary backup."),
            flight("London to Paris by Eurostar", "Eurostar", "a bit over two hours, city center to city center", "train", "The train usually beats a flight once you count the airports. A short-haul flight into CDG or ORY is the alternative.", "St Pancras to Gare du Nord, then the metro toward the neighborhood."),
        ],
        transfer("RER B or a taxi", "about 45 to 70 minutes from CDG", "The train is the cheaper typical choice. A taxi costs more, especially late.", "From CDG, RER B toward Châtelet is the usual ride, then a short metro or taxi to {area}. Orly is Orlyval plus RER, or a taxi."),
        TIPS,
    ),
    "london": spec(
        "fly",
        "Heathrow is the long-haul arrival. A low-cost ticket into Gatwick, Stansted, or Luton can be cheaper and means a longer train. This trip stays in {area}.",
        [
            airport("LHR", "London Heathrow", "The main long-haul airport. The Elizabeth line reaches the center."),
            airport("LGW", "London Gatwick", "A common long-haul and leisure airport. The train into London is longer than Heathrow's."),
            airport("LCY", "London City", "Short European flights only. Useful if the fare and the neighborhood both fit."),
        ],
        [
            flight("New York, Boston, or Washington to LHR", "British Airways, Virgin Atlantic, American, Delta, and United commonly cover these pairs", "about 7 to 8 hours eastbound", "nonstop", EAST, EAST_TIP),
            flight("San Francisco or Los Angeles to LHR", "British Airways and United are typical on the nonstop", "about 10 to 11 hours", "nonstop", WEST_SAVE, "A one-stop via the East Coast or another European hub is the cheaper-and-longer backup."),
            flight("A low-cost arrival into LGW, STN, or LTN", "European low-cost carriers, plus some long-haul flights into Gatwick", "similar air time, plus a longer train", "nonstop or 1-stop", CHEAPER, "Stansted and Luton are the airports to check when the Heathrow fare looks high. Budget the train into the center."),
        ],
        transfer("Elizabeth line, Heathrow Express, or a taxi", "about 30 to 60 minutes from Heathrow", "Contactless rail is the cheaper typical arrival. A taxi costs more.", "From Heathrow, the Elizabeth line is the usual ride toward {area}. Gatwick uses the Thameslink or Gatwick Express and takes longer."),
        [
            "An open-jaw ticket, into London and home from Paris or Amsterdam, is worth comparing if you will leave by train.",
            NO_FARE,
            "Name the neighborhood to the taxi. Heathrow and Gatwick are not interchangeable once you are tired.",
        ],
    ),
    "amsterdam": spec(
        "fly",
        "Schiphol is the airport, and the train to Centraal is the normal arrival. From London, Paris, or Brussels the train can beat a short flight. This trip stays in {area}.",
        [airport("AMS", "Amsterdam Schiphol", "One airport for the city. The station is under the terminal.")],
        [
            flight("New York, Boston, or Washington to AMS", "KLM, Delta, and United commonly fly these pairs", "about 7 to 8 hours eastbound", "nonstop", EAST, EAST_TIP),
            flight("San Francisco or Los Angeles to AMS", "KLM and United are typical when the nonstop is scheduled", "about 10 to 11 hours nonstop", "nonstop or 1-stop", WEST_SAVE, "A single connection on the East Coast or in another European hub is the backup."),
            flight("London to Amsterdam", "KLM, British Airways, and the Eurostar", "about an hour in the air, or a bit under four hours on the train", "nonstop", "The train from London avoids both airports and is often the calmer arrival.", "The flight looks shorter and still needs Schiphol plus the train."),
        ],
        transfer("Train to Centraal, then tram, walk, or taxi", "about 15 to 20 minutes to Centraal", "The train is the cheaper typical choice. A taxi from Schiphol costs more.", "Take the train to Centraal, then continue to {area}. Bikes and trams cover the last stretch. Do not plan on a car in the center."),
        TIPS,
    ),
    "lisbon": spec(
        "fly",
        "Lisbon Airport is close to the city. East Coast nonstops are common. The West Coast is usually one stop. This trip stays in {area}.",
        [airport("LIS", "Humberto Delgado Airport", "The city airport. The metro runs into the center.")],
        [
            flight("New York, Boston, or Washington to LIS", "TAP Air Portugal and US airlines that commonly fly the East Coast to Lisbon", "about 7 hours eastbound", "nonstop", EAST, EAST_TIP),
            flight("San Francisco or Los Angeles to LIS", "TAP and partner airlines", "about 12 to 16 hours with the usual connection", "1-stop", WEST_STOP, "A nonstop from California appears in some seasons. Do not count on it."),
            flight("London to LIS", "TAP, British Airways, and low-cost carriers", "about 2.5 to 3 hours", "nonstop", LONDON_HOP, "A one-stop via Madrid or Paris is the cheaper pattern some weeks and adds time."),
        ],
        transfer("Metro or taxi", "about 20 to 45 minutes", "The metro is the cheaper typical ride. A taxi is short and costs more.", "The red metro line runs from the airport toward the center, then a short ride or walk to {area}. A taxi is the easier option with bags on the hills."),
        TIPS,
    ),
    "rome": spec(
        "fly",
        "Fiumicino is the airport to use. Ciampino is the secondary field for some European low-cost flights and a less simple arrival. This trip stays in {area}.",
        [
            airport("FCO", "Rome Fiumicino", "The main airport. The Leonardo Express goes to Termini."),
            airport("CIA", "Rome Ciampino", "Some European low-cost flights. Only worth it when the fare is clearly better."),
        ],
        [
            flight("New York, Boston, or Washington to FCO", "ITA Airways, Delta, United, and American commonly cover parts of this", "about 8 to 9 hours eastbound", "nonstop", EAST, EAST_TIP),
            flight("San Francisco or Los Angeles to FCO", "A connection on a US airline and a European partner", "about 14 to 18 hours", "1-stop", WEST_STOP, "One stop in the East or in another European hub is the ordinary West Coast trip."),
            flight("London to FCO, or a low-cost flight into CIA", "British Airways, ITA, and European low-cost carriers", "about 2.5 hours", "nonstop", CHEAPER, "Ciampino can be the cheaper London fare. The bus into the center takes longer than the Fiumicino train."),
        ],
        transfer("Leonardo Express or taxi", "about half an hour to Termini by train", "The train is the cheaper typical choice. Taxis into the center use a fare the airport publishes.", "From Fiumicino, train to Termini or a taxi onward to {area}. Skip Ciampino unless the fare is the reason you picked it."),
        TIPS,
    ),
    "barcelona": spec(
        "fly",
        "El Prat is the airport. The Aerobús and the metro both reach the center. This trip stays in {area}.",
        [airport("BCN", "Barcelona El Prat", "The city airport. Aerobús goes to Plaça Catalunya.")],
        [
            flight("New York or another East Coast hub to BCN", "Iberia, Level, Delta, and United have flown parts of this market", "about 8 hours eastbound when a nonstop is scheduled", "nonstop or 1-stop", EAST, "An East Coast nonstop is common in the warmer months and less certain in winter. A connection in Madrid or another hub is the backup."),
            flight("San Francisco or Los Angeles to BCN", "A connection via the East Coast, Madrid, or another European hub", "about 14 to 18 hours", "1-stop", WEST_STOP, "Do not count on a West Coast nonstop."),
            flight("London to BCN", "British Airways, Vueling, and other short-haul airlines", "about 2 hours", "nonstop", LONDON_HOP, "A fare into Girona or Reus is a different airport and a long bus. Skip it unless the savings are obvious."),
        ],
        transfer("Aerobús, metro, or taxi", "about 30 to 50 minutes", "The Aerobús or metro is the cheaper typical arrival. A taxi costs more and helps late with bags.", "Come into the center, then continue to {area}. A car is a liability in these neighborhoods."),
        TIPS,
    ),
    "athens": spec(
        "fly",
        "The metro from the airport fits a center stay. Glyfada and the coast are a taxi. This trip stays in {area}.",
        [airport("ATH", "Athens International", "The airport for the city. One metro line runs toward Syntagma.")],
        [
            flight("New York, Boston, or Washington to ATH", "Delta, American, United, and European airlines that commonly fly the East Coast to Athens", "about 9 to 10 hours eastbound", "nonstop", EAST, EAST_TIP),
            flight("San Francisco or Los Angeles to ATH", "A connection in the East, in London, or in another European hub", "about 15 to 20 hours", "1-stop", WEST_STOP, "Two stops is a bad day. Prefer a single connection."),
            flight("London to ATH", "British Airways, Aegean, and low-cost carriers", "about 3.5 hours", "nonstop", LONDON_HOP, "A one-stop can be cheaper and is rarely shorter."),
        ],
        transfer("Airport metro or taxi", "about 40 to 60 minutes to the center", "The metro is the cheaper typical ride into town. A taxi costs more and is the practical arrival for the southern coast.", "For a center base in {area}, take the metro toward Syntagma and finish by metro or taxi. For Glyfada or Vouliagmeni, take a taxi from the airport."),
        TIPS,
    ),
    "vienna": spec(
        "fly",
        "The City Airport Train is the short arrival. A nonstop from the US exists from only a handful of cities. This trip stays in {area}.",
        [airport("VIE", "Vienna Airport", "The city airport. The City Airport Train runs to Wien Mitte.")],
        [
            flight("A US East Coast or Midwest nonstop to VIE, when it is scheduled", "Austrian Airlines and partners", "about 8 to 9 hours from the Northeast", "nonstop or 1-stop", "A nonstop is the simple version and is not on sale from every US city. One stop in Europe is the reliable plan.", "Check Austrian and its partners. If your city is not on the nonstop list, connect once."),
            flight("San Francisco or Los Angeles to VIE", "A connection via the East Coast or a European hub", "about 14 to 18 hours", "1-stop", WEST_STOP, "One stop is the West Coast trip to count on."),
            flight("London to VIE", "Austrian, British Airways, and low-cost carriers", "about 2 to 2.5 hours", "nonstop", LONDON_HOP, "From Prague or Budapest the train is a few hours and a real alternative to flying."),
        ],
        transfer("City Airport Train or S-Bahn", "about 15 to 30 minutes to the center", "The S-Bahn is the cheaper typical ride. The City Airport Train is faster and costs more.", "Arrive at Wien Mitte or the main station area, then the U-Bahn or a short taxi to {area}."),
        TIPS,
    ),
    "prague": spec(
        "fly",
        "Treat a US nonstop as a bonus. One stop in Europe is the plan that keeps working. This trip stays in {area}.",
        [airport("PRG", "Václav Havel Airport", "Prague's airport. The center is a taxi, Bolt, or bus-and-metro away.")],
        [
            flight("US East Coast to PRG", "A connection on a European airline, sometimes a seasonal nonstop", "about 12 to 16 hours with one stop", "1-stop", "One stop is the trip to book. A seasonal nonstop saves time and usually costs more when it exists.", "Do not build the week around a nonstop until you see it on your dates."),
            flight("US West Coast to PRG", "A connection, sometimes two, via the East or Europe", "about 15 to 20 hours", "1-stop", WEST_STOP, "Prefer a single connection over a two-stop fare that only looks cheaper."),
            flight("London to PRG", "British Airways, easyJet, and other short-haul airlines", "about 2 hours", "nonstop", LONDON_HOP, "From Vienna or Berlin the train is a few hours and worth comparing with a flight."),
        ],
        transfer("Taxi, Bolt, or bus plus metro", "about 30 to 50 minutes", "A rideshare or the bus is the cheaper typical arrival. A prebooked car costs more and helps with bags in Malá Strana lanes.", "Go directly toward {area}. The airport bus is fine if you can handle stairs with luggage."),
        TIPS,
    ),
    "budapest": spec(
        "fly",
        "Same pattern as Prague: one European connection from North America, a short nonstop from London. This trip stays in {area}.",
        [airport("BUD", "Budapest Airport", "The city airport. The 100E bus and taxis both reach the center.")],
        [
            flight("US East Coast to BUD", "A connection on a European airline. A nonstop is occasional, not the plan.", "about 12 to 16 hours with one stop", "1-stop", "One stop is the reliable routing. A rare nonstop saves time and usually costs more.", "Connect in a Western European hub unless your dates show a direct flight."),
            flight("US West Coast to BUD", "One connection, sometimes two", "about 16 to 21 hours", "1-stop", WEST_STOP, "Keep it to one stop if you can."),
            flight("London to BUD", "British Airways, Wizz Air, Ryanair, and others", "about 2.5 hours", "nonstop", CHEAPER, "A low-cost fare is often the cheap London trip. Check which terminal and how early the return leaves."),
        ],
        transfer("100E bus or taxi", "about 30 to 50 minutes to central Pest", "The bus is the cheaper typical ride. A taxi costs more.", "Come into the center, then walk or take a short taxi to {area}. Say so if you are traveling with a dog, and book a car that has agreed."),
        TIPS,
    ),
    "dubrovnik": spec(
        "fly",
        "The airport is small and more of the nonstops are summer flights from Europe. From North America, connect. This trip stays in {area}.",
        [airport("DBV", "Dubrovnik Airport", "The local airport. The road into town is slow.")],
        [
            flight("US East Coast to DBV", "A connection via a European hub", "about 12 to 18 hours", "1-stop", "One stop is the trip. A second stop is how these fares get painful.", "London, Frankfurt, Munich, and Istanbul are typical connection cities. The nonstop from the US is not the pattern."),
            flight("US West Coast to DBV", "Usually two flights, sometimes with a long European layover", "about 16 to 22 hours", "1-stop", "This is a long day from California. One stop is the version to prefer.", "Do not add a tight connection. The last flight into Dubrovnik is often early."),
            flight("London to DBV", "British Airways and low-cost carriers, mostly in the warmer months", "about 2.5 to 3 hours when a nonstop is operating", "nonstop or 1-stop", "A summer nonstop is the simple trip. Out of season, a connection is normal and can be cheaper.", "If the nonstop is not on your dates, connect once. Do not assume winter looks like August."),
        ],
        transfer("Taxi or shuttle", "about 30 to 50 minutes, longer in traffic", "A shuttle is the cheaper typical ride. A taxi costs more.", "The road into Pile or Lapad is slow. Name {area} when you book the car, and leave a margin on the way back to the airport."),
        [
            "If you are already in Split, the coastal drive is a few hours. It is a long day, not a quick transfer.",
            NO_FARE,
            "Summer flights fill. Book the arrival earlier than you would for a big-city airport.",
        ],
        drive(
            "Split to Dubrovnik along the coast",
            "about 230 km",
            "a few hours",
            "A stop in Ston is the classic one, and it turns the drive into most of a day.",
            "Only if you are already on the Croatian coast. Flying into DBV is the plan from overseas.",
        ),
    ),
    "split": spec(
        "fly",
        "Split's airport follows the same seasonal pattern as Dubrovnik. The center is a bus or taxi from the airport. This trip stays in {area}.",
        [airport("SPU", "Split Airport", "The airport for the city. The port is in town, not at the terminal.")],
        [
            flight("US East Coast to SPU", "A connection via a European hub", "about 12 to 17 hours", "1-stop", "One stop is the routing to plan. A nonstop from the US is not the pattern.", "Connect in London or another European hub."),
            flight("US West Coast to SPU", "One connection if you are lucky with the bank of flights, otherwise a long day", "about 16 to 22 hours", "1-stop", WEST_STOP, "Leave a long connection. The last hop into Split is often a smaller aircraft."),
            flight("London to SPU", "British Airways and low-cost carriers, with more nonstops in summer", "about 2.5 to 3 hours when nonstop", "nonstop or 1-stop", "A summer nonstop is the simple version. Out of season, connecting is normal.", "Check the month. A fare that looks cheap in July may not exist in November."),
        ],
        transfer("Airport bus or taxi", "about 30 to 45 minutes to the Riva", "The bus is the cheaper typical ride. A taxi costs more.", "Come to the center, then walk to {area} if you are on the palace wall or Bačvice. Žnjan is a further local bus or taxi."),
        TIPS,
    ),
    "santorini": spec(
        "fly",
        "From North America you connect, usually in Athens. The island airport is JTR. A ferry from Piraeus is the option if you are already in Athens. This trip stays in {area}.",
        [
            airport("JTR", "Santorini Airport", "The island airport. Fira is a short ride. Oia is longer."),
            airport("ATH", "Athens International", "The usual place to change planes, or to start the ferry."),
        ],
        [
            flight("US East Coast to JTR via ATH", "A transatlantic airline into Athens, then a short Aegean or Sky Express hop", "about 12 to 16 hours including the connection", "1-stop", "Via Athens is the reliable shape. A single ticket is calmer than two separate bookings on a tight connection.", "Leave room in Athens. A missed island flight is the whole afternoon."),
            flight("US West Coast to JTR", "Usually two stops, West Coast to a hub and then Athens and the island", "about 18 to 24 hours", "1-stop", "This is a long journey. A one-stop into Athens plus the short island flight is the version to aim for.", "Do not book the last island flight of the day if the Athens connection is tight."),
            flight("London or another European city to JTR", "British Airways, easyJet, Aegean, and seasonal charters", "about 4 hours from London when a nonstop is operating", "nonstop or 1-stop", "A summer nonstop from London or northern Europe saves the Athens stop. Out of season, fly via Athens.", "Seasonal nonstops end. Check the month before you treat a nonstop as the plan."),
        ],
        transfer("Prebooked transfer or bus", "about 15 to 40 minutes, depending on the village", "A shared bus is the cheaper typical ride into Fira. A private transfer costs more and is the sane choice for Oia or a cliff hotel with bags.", "The airport is on the island. Continue to {area}. Sunset buses jam. A rental car helps a Pyrgos stay and is a burden in Fira."),
        [
            "The ferry from Piraeus takes several hours and is the no-flight option only if you are already in Athens.",
            "Book the Athens connection with spare time. Island flights are short and not frequent.",
            NO_FARE,
        ],
    ),
    "mykonos": spec(
        "fly",
        "Same idea as Santorini: connect in Athens unless a seasonal European nonstop is actually on your dates. This trip stays in {area}.",
        [
            airport("JMK", "Mykonos Airport", "A small island airport. Ornos and Tourlos are close. Ano Mera is not a walk."),
            airport("ATH", "Athens International", "The usual connection, or the start of the ferry."),
        ],
        [
            flight("US East Coast to JMK via ATH", "A transatlantic flight into Athens, then a short domestic hop", "about 12 to 16 hours", "1-stop", "Via Athens is the plan. A seasonal nonstop from Europe is a bonus, not a promise.", "Leave a gap in Athens."),
            flight("US West Coast to JMK", "A long one-stop or two-stop trip via Athens", "about 18 to 24 hours", "1-stop", WEST_STOP, "Do not book the last island flight against a tight connection."),
            flight("London to JMK", "British Airways and seasonal European flights, or via Athens", "about 4 hours when a nonstop is operating", "nonstop or 1-stop", "A summer nonstop is the short version. The rest of the year, connect in Athens.", "The ferry from Piraeus is several hours if you are already in Athens and do not want another flight."),
        ],
        transfer("Hotel transfer, taxi, or bus", "about 10 to 30 minutes for Ornos or Chora", "A prebooked transfer is the calmer arrival. The bus is cheaper and a poor bet with a lot of luggage or a dog.", "Continue to {area}. The airport is close to Ornos. Ano Mera needs a car or a patient bus, not a walk."),
        TIPS,
    ),
    "iceland": spec(
        "fly",
        "Keflavík is the airport, about 45 minutes from the city. East Coast nonstops are common. This trip stays in {area}.",
        [airport("KEF", "Keflavík International", "The airport for Reykjavík. It is not in the city.")],
        [
            flight("New York, Boston, or Washington to KEF", "Icelandair and other airlines that commonly fly the East Coast to Iceland", "about 5 to 6 hours", "nonstop", EAST, "This is one of the shorter transatlantic flights. A connection is rarely the point unless the fare is much better."),
            flight("US West Coast to KEF", "Icelandair from some West Coast cities, otherwise one stop", "about 8 to 12 hours", "nonstop or 1-stop", "A nonstop is less common than from the East Coast. One stop adds several hours.", "Seattle and other West Coast nonstops come and go. Check the dates."),
            flight("London to KEF", "Icelandair and British Airways", "about 3 hours", "nonstop", LONDON_HOP, "A one-stop is not the usual reason to pick London."),
        ],
        transfer("Flybus or a rental car", "about 45 minutes", "The bus is the cheaper typical ride into town. A car costs more and is the right tool if you are leaving the city the next morning.", "Come into Reykjavík and continue to {area}. The harbor hotels do not need a car at night."),
        [
            "The drive from the airport is the arrival, not a road trip from another country.",
            NO_FARE,
            "If you rent a car for the Golden Circle, pick it up at the airport and still sleep in the city.",
        ],
    ),
    "marrakech": spec(
        "fly",
        "Menara is a short ride from the medina gates. London and Paris have nonstops. North America connects in Europe. This trip stays in {area}.",
        [airport("RAK", "Marrakech Menara", "The city airport. Riads meet cars at a gate, not deep in the medina.")],
        [
            flight("US East Coast to RAK", "A connection via Europe, often London, Paris, or Madrid", "about 12 to 16 hours", "1-stop", "One stop is the trip. A nonstop from the US is not the pattern.", "Book the connection with enough time. Menara is not a huge airport, and the last hop is short."),
            flight("US West Coast to RAK", "One long connection, or two", "about 16 to 22 hours", "1-stop", WEST_STOP, "Prefer one stop in Europe over a fare that changes planes twice."),
            flight("London or Paris to RAK", "British Airways, easyJet, Royal Air Maroc, Transavia, and others", "about 3.5 hours from London, a bit less from Paris", "nonstop", "A nonstop from London or Paris is the simple version and often the cheaper one.", "A low-cost fare can be the bargain. Check the bag rules before you treat it as cheaper."),
        ],
        transfer("Prebooked car to a medina gate", "about 15 to 30 minutes", "A riad car is the calm arrival. A petite taxi costs less if you agree the price first.", "Have the stay meet you for {area}. Do not plan on driving into the medina."),
        TIPS,
    ),
    "essaouira": spec(
        "fly",
        "Mogador has limited flights. The reliable arrival is Marrakech, then a transfer of about three hours. This trip stays in {area}.",
        [
            airport("RAK", "Marrakech Menara", "The practical long-haul airport for this trip."),
            airport("ESU", "Essaouira Mogador", "A small airport with limited European flights. Do not build the trip on it unless the flight is actually on sale."),
        ],
        [
            flight("US East Coast to RAK, then the road to Essaouira", "A European connection into Marrakech", "about 12 to 16 hours, plus about three hours on the road", "1-stop", "Flying into Marrakech and driving is the plan that works in every season.", "Do not book a tight arrival and a same-evening dinner in Essaouira."),
            flight("London or Paris to RAK, then the road", "The same nonstops as Marrakech", "about 3 to 4 hours in the air, plus about three hours by car", "nonstop", "A nonstop into Marrakech plus a private transfer is the simple version.", "A flight into ESU is a bonus when it exists, not the backbone."),
            flight("A seasonal flight into ESU", "Limited European service", "shorter door to door only when the flight is real", "nonstop or 1-stop", "It can save the Marrakech drive. It is the wrong bet if the flight is only rumored.", "If ESU is not on your dates, ignore it."),
        ],
        transfer("Private transfer or bus from Marrakech", "about three hours", "A shared bus or grand-taxi seat costs less. A private car costs more and is the comfortable version with bags.", "Go to {area}. Inside Essaouira you walk. The medina is small."),
        [
            "The road from Marrakech is the spine of this trip. Do not schedule it as a quick hop.",
            NO_FARE,
            "If a direct flight into Essaouira is on sale for your week, it is worth a look. If it is not, use Marrakech.",
        ],
        drive(
            "Marrakech to Essaouira on the coast road",
            "about 180 km",
            "about 2.5 to 3.5 hours",
            "A short stop where the argan country starts is enough. The point is the town, not a second destination.",
            "The road is the normal way in. There is no border to cross.",
        ),
    ),
    "cape-town": spec(
        "fly",
        "From London this is a long nonstop. From North America it is a connection. The Atlantic seaboard is a taxi, not a train. This trip stays in {area}.",
        [airport("CPT", "Cape Town International", "The city airport. The Waterfront is closer than Camps Bay or Bantry Bay.")],
        [
            flight("London to CPT", "British Airways and Virgin Atlantic", "about 11 to 12 hours", "nonstop", "The nonstop is the simple trip from London and usually worth it versus a connection.", "A one-stop via the Gulf or Johannesburg can be cheaper and adds many hours."),
            flight("US East Coast to CPT", "A connection via Europe, the Gulf, or Johannesburg", "about 18 to 24 hours", "1-stop", "There is no nonstop from North America to count on. One stop is the shape to book.", "Leave a real connection. This is a long day."),
            flight("US West Coast to CPT", "One long connection, often via Europe or the Gulf", "about 20 to 28 hours", "1-stop", "Even longer than from the East Coast. One stop still beats two.", "Do not add a same-night plan that depends on the flight being early."),
        ],
        transfer("Rideshare or a prebooked car", "about 25 to 50 minutes", "A rideshare is the cheaper typical arrival. A hotel car costs more.", "Go to {area}. Camps Bay and Bantry Bay are a coastal ride, not the airport train."),
        TIPS,
    ),
    "dubai": spec(
        "fly",
        "Use Dubai International unless a fare into Al Maktoum is clearly better. Nonstops from large US and European cities are common. This trip stays in {area}.",
        [
            airport("DXB", "Dubai International", "The airport to choose. Metro or taxi depending on the neighborhood."),
            airport("DWC", "Al Maktoum International", "The secondary airport. A longer ride into Marina or Jumeirah."),
        ],
        [
            flight("New York, Washington, or other large East Coast cities to DXB", "Emirates and other long-haul airlines", "about 12 to 14 hours", "nonstop", "A nonstop is the normal shape from the biggest US cities. A one-stop can be cheaper and adds a long sit.", "If your city has no nonstop, one stop in Europe is the backup."),
            flight("Los Angeles or San Francisco to DXB", "Emirates is the typical nonstop when it is scheduled", "about 15 to 16 hours nonstop", "nonstop or 1-stop", WEST_SAVE, "A one-stop can undercut the nonstop and makes a long flight longer."),
            flight("London to DXB", "Emirates, British Airways, and others", "about 7 hours", "nonstop", "The nonstop is the simple trip. A one-stop is rarely shorter.", "DWC is the fare to open only when it is meaningfully cheaper. The transfer into town is the cost you do not see."),
        ],
        transfer("Taxi or metro", "about 20 to 50 minutes from DXB, depending on the neighborhood", "The metro is cheaper when the hotel is near a station. A taxi costs more and is the honest ride to a beach hotel in the heat.", "Continue to {area}. Do not walk a summer noon between the metro and a beach resort."),
        TIPS,
    ),
    "tokyo": spec(
        "fly",
        "Haneda is the better arrival for the city. Narita is the other long-haul airport and a longer train. This trip stays in {area}.",
        [
            airport("HND", "Tokyo Haneda", "Closer to the city. Trains and taxis are both reasonable."),
            airport("NRT", "Narita", "The other long-haul airport. Narita Express or the Skyliner, then a connection."),
        ],
        [
            flight("US West Coast to HND or NRT", "JAL, ANA, and United are typical", "about 11 to 12 hours", "nonstop", "A nonstop from California is the normal trip. Haneda usually wins on the ground.", "If both airports are on sale, prefer Haneda unless Narita is clearly cheaper."),
            flight("US East Coast to HND or NRT", "The same airlines, nonstop from several Northeast cities", "about 14 hours", "nonstop", EAST, "A one-stop via the West Coast or another hub can be cheaper and adds time."),
            flight("London to HND", "JAL, ANA, and British Airways", "about 11 to 12 hours", "nonstop", "The nonstop is the simple trip from London.", "A one-stop via the Gulf or Europe's other hubs is the cheaper-and-longer backup."),
        ],
        transfer("Train or taxi", "about 30 to 50 minutes from Haneda, about 60 to 90 from Narita", "The train is the cheaper typical arrival. A taxi from Haneda is plausible with bags. A taxi from Narita is a long expensive ride.", "Buy an IC card at the airport if you will ride trains, then continue to {area}."),
        TIPS,
    ),
    "kyoto": spec(
        "train",
        "Kyoto has no major international airport. Land at Kansai, or in Tokyo and take the Shinkansen. This trip stays in {area}.",
        [
            airport("KIX", "Kansai International", "The best airport for Kyoto. The Haruka train runs to Kyoto Station."),
            airport("ITM", "Osaka Itami", "Domestic flights. A train into Osaka, then onward to Kyoto."),
            airport("HND", "Tokyo Haneda", "Only if the long-haul fare is much better. You still need the Shinkansen."),
        ],
        [
            flight("US West Coast to KIX", "JAL, ANA, and partners, sometimes via Tokyo", "about 12 to 16 hours", "nonstop or 1-stop", "A nonstop into Kansai saves the Tokyo train. A Haneda fare can be cheaper and adds the Shinkansen.", "Prefer KIX when the fares are close."),
            flight("US East Coast to KIX or HND", "The same airlines", "about 14 to 18 hours plus the train if you land in Tokyo", "nonstop or 1-stop", "Landing in Tokyo is common and turns arrival day into a train day.", "If you connect in Haneda, do not also plan a temple that evening."),
            flight("London to KIX", "Often one stop, sometimes a nonstop when it is scheduled", "about 12 to 16 hours", "nonstop or 1-stop", "One stop is a normal London routing. A Tokyo landing plus the Shinkansen is the other shape.", "The Haruka is the calm last stretch once you are at Kansai."),
        ],
        transfer("Haruka train to Kyoto Station, then taxi", "about 75 to 90 minutes from KIX to Kyoto Station", "The train is the cheaper typical arrival. A taxi from the station to a southern Higashiyama ryokan is a short extra.", "This trip stays in {area}. Aman and the northern hills are a car from the station. A central stay can be a taxi of a few minutes."),
        [
            "Do not fly into a Tokyo airport and pretend Kyoto is a short ride.",
            NO_FARE,
            "The Haruka is the arrival to book with the flight, not a puzzle to solve at the curb.",
        ],
    ),
    "osaka": spec(
        "fly",
        "Kansai is the international airport. Itami is domestic. Namba and Umeda are different train rides. This trip stays in {area}.",
        [
            airport("KIX", "Kansai International", "The international airport. Nankai goes to Namba. The Haruka is easier for Umeda and Shin-Osaka."),
            airport("ITM", "Osaka Itami", "Domestic flights. Closer to the city than Kansai."),
        ],
        [
            flight("US West Coast to KIX", "JAL, ANA, and partners", "about 12 to 15 hours", "nonstop or 1-stop", "A nonstop into Kansai is the simple day. Via Tokyo adds a train.", "If the cheap fare lands at Haneda, add the Shinkansen or a domestic hop. It is not free time."),
            flight("US East Coast to KIX", "Often one stop in the West or in Tokyo", "about 15 to 19 hours", "1-stop", "One stop is the normal East Coast trip.", "Prefer a daylight arrival. Osaka train connections are easier when you are awake."),
            flight("London to KIX", "One stop is common. A nonstop exists in some seasons.", "about 12 to 16 hours", "nonstop or 1-stop", "A one-stop can be the cheaper fare and the one that is actually on sale.", "Check whether you land at Kansai or have to finish in Tokyo."),
        ],
        transfer("Nankai, Haruka, or a taxi at the end", "about 40 to 70 minutes from KIX", "The airport train is the cheaper typical arrival. A taxi from the station costs more.", "For Namba, the Nankai railway is direct. For Umeda, the Haruka toward Shin-Osaka is simpler. This trip stays in {area}."),
        TIPS,
    ),
    "bangkok": spec(
        "fly",
        "Suvarnabhumi is the long-haul airport. Don Mueang is the secondary field many low-cost flights use. From North America, one stop is the pattern. This trip stays in {area}.",
        [
            airport("BKK", "Suvarnabhumi", "The main long-haul airport. The Airport Rail Link runs toward the city."),
            airport("DMK", "Don Mueang", "Low-cost and some domestic flights. A less convenient ride to the center."),
        ],
        [
            flight("US West Coast to BKK", "A connection via Tokyo, Seoul, Taipei, Singapore, or the Gulf", "about 18 to 24 hours", "1-stop", "One stop is the trip. A nonstop from the US is not the pattern.", "The Gulf and East Asia are the usual hubs."),
            flight("US East Coast to BKK", "One stop via Europe, the Gulf, or East Asia", "about 18 to 24 hours", "1-stop", "Similar total time to the West Coast, sometimes longer. One stop is still the goal.", "Do not add a same-night plan that needs the flight to be early."),
            flight("London to BKK", "British Airways, Thai Airways, and others", "about 11 to 12 hours", "nonstop", "The nonstop is the simple trip from London. A one-stop can be cheaper.", "Don Mueang is the fare to treat carefully. The city transfer is longer."),
        ],
        transfer("Airport Rail Link plus BTS or taxi, or a hotel car", "about 45 to 80 minutes", "The rail link is the cheaper typical arrival. A taxi or hotel car costs more and is the right call with a dog or a lot of bags.", "Continue to {area}. With a pet, book a hotel car that has agreed. Do not improvise a taxi."),
        TIPS,
    ),
    "phuket": spec(
        "fly",
        "Phuket is a connection, often with a short last hop from Bangkok. The airport is in the north of the island. This trip stays in {area}.",
        [airport("HKT", "Phuket International", "The island airport. Patong and Kata are a taxi across the island.")],
        [
            flight("US cities to HKT", "A connection in Bangkok, Singapore, or the Middle East, sometimes plus a domestic hop", "about 20 to 28 hours", "1-stop", "A nonstop from North America is not the pattern. One connection plus the short last flight is the shape to aim for.", "A separate Bangkok-Phuket ticket is how people miss the last flight. Prefer one booking."),
            flight("London to HKT", "One stop, or a seasonal nonstop or charter when it is actually scheduled", "about 12 to 16 hours", "nonstop or 1-stop", "A seasonal nonstop saves the connection. The rest of the year, one stop is normal.", "Do not trust a blog that says the nonstop runs all year."),
            flight("Bangkok to HKT as the last hop", "Thai Airways, Bangkok Airways, and low-cost domestic carriers", "about 1.5 hours", "nonstop", "This is the cheap-looking last leg and the one that strands you if it is a separate ticket.", "If you connect in Bangkok, leave more than a sprint between flights."),
        ],
        transfer("Prebooked taxi", "about 45 to 90 minutes", "A hotel shuttle can be the cheaper shared ride. A private taxi costs more and is the one to book for a late landing.", "The airport is in the north. {area} is not next door. Old Town is a bit closer than the west-coast beaches. Patong to Kata is a further hop, not an airport fact."),
        TIPS,
    ),
    "bali": spec(
        "fly",
        "Ngurah Rai is the airport, and the arrival from North America or the UK is a connection. There is no train. This trip stays in {area}.",
        [airport("DPS", "Ngurah Rai International", "Denpasar. Close to Sanur and Nusa Dua. Farther to Canggu and Ubud.")],
        [
            flight("US West Coast to DPS", "A connection via Singapore, Seoul, Tokyo, Taipei, Doha, or Hong Kong", "about 18 to 26 hours", "1-stop", "One stop is the trip. A nonstop from the US mainland is not the pattern.", "Singapore and the Gulf are the hubs people actually use."),
            flight("US East Coast to DPS", "One long connection, sometimes two", "about 20 to 28 hours", "1-stop", "Keep it to one stop if the fare allows.", "Do not land and drive to Ubud the same hour you wanted a beach swim."),
            flight("London to DPS", "One stop via Singapore, the Gulf, or another Asian hub", "about 16 to 20 hours", "1-stop", "A nonstop is not the ordinary London trip. One stop is the plan.", "A low-cost hop after a long flight is how bags get lost. Prefer one ticket."),
        ],
        transfer("Prepaid taxi or hotel car", "about 20 to 40 minutes for Sanur or Nusa Dua, longer for Seminyak, Canggu, or Ubud", "A prepaid airport taxi is the usual arrival. A private driver costs more and is worth it for Ubud.", "Go to {area}. Scooters are a local habit and a common injury. Skip one if you do not ride at home."),
        TIPS,
    ),
    "singapore": spec(
        "fly",
        "Changi is the airport. Nonstops exist from London and from a few US cities. Sentosa is an extra train after you reach the center. This trip stays in {area}.",
        [airport("SIN", "Singapore Changi", "The airport. The MRT runs toward town.")],
        [
            flight("San Francisco, Los Angeles, or Seattle to SIN", "Singapore Airlines and United, when a nonstop is scheduled", "about 15 to 17 hours", "nonstop or 1-stop", WEST_SAVE, "If your dates have no nonstop, one stop in East Asia is the backup."),
            flight("New York or another East Coast city to SIN", "Singapore Airlines has flown very long nonstops from the Northeast. Otherwise one stop.", "about 18 to 19 hours nonstop, longer with a stop", "nonstop or 1-stop", "The nonstop saves a connection and is a very long flight. A one-stop can be easier to sleep through and sometimes cheaper.", "Do not assume every East Coast city has the nonstop."),
            flight("London to SIN", "Singapore Airlines and British Airways", "about 13 hours", "nonstop", "The nonstop is the simple trip. A one-stop via the Gulf can be cheaper.", "Changi is built for a long-haul arrival. You do not need a complicated transfer."),
        ],
        transfer("MRT or taxi", "about 30 to 50 minutes to the center", "The MRT is the cheaper typical ride. A taxi costs more.", "Come into the city, then continue to {area}. Sentosa is the MRT to HarbourFront plus the Sentosa Express or a cable car."),
        TIPS,
    ),
    "sydney": spec(
        "fly",
        "The airport train is the sane arrival for the center. California has nonstops. The East Coast and London usually connect. This trip stays in {area}.",
        [airport("SYD", "Sydney Airport", "The city airport. The train reaches Circular Quay.")],
        [
            flight("Los Angeles or San Francisco to SYD", "Qantas, United, Delta, and American have flown this market", "about 15 hours", "nonstop", "The nonstop is the normal West Coast trip and a long day. A one-stop is rarely shorter.", "Prefer a daylight landing if you can. The train is easier when you are awake."),
            flight("US East Coast to SYD", "One stop on the West Coast or in Asia", "about 22 to 26 hours", "1-stop", "One stop is the East Coast trip. Two stops is how the fare gets worse.", "A stop in California or in Asia is the usual shape."),
            flight("London to SYD", "One stop via Asia, the Gulf, or the US", "about 22 to 26 hours", "1-stop", "A nonstop from London is not the ordinary ticket. One stop is the plan.", "Qantas has flown very long one-stop routings via Perth. Treat that as a specific fare, not the default."),
        ],
        transfer("Airport train", "about 15 to 25 minutes to Circular Quay", "The train is the cheaper typical arrival. A taxi costs more and matters with sleeping children and a lot of bags.", "The train fits {area} when you are at The Rocks or Circular Quay. Darling Harbour is a short walk or a connection after that. A car is a parking problem."),
        TIPS,
    ),
    "maldives": spec(
        "fly",
        "You land at Malé and leave the airport on the resort's boat or seaplane. From North America that is at least one stop. This trip continues to {area}.",
        [airport("MLE", "Velana International", "The airport on Malé. There is no road to the resort islands.")],
        [
            flight("London to MLE", "British Airways and other airlines that have flown the nonstop", "about 10 to 11 hours", "nonstop", "A nonstop from London is the simple trip when it is on sale. A one-stop via the Gulf can be cheaper.", "Confirm the nonstop for your month. It is not a rumor, and it is not every airline."),
            flight("US East Coast to MLE", "One stop, often in the Gulf or in Europe", "about 16 to 22 hours", "1-stop", "One stop is the plan. A nonstop from the US is not the pattern.", "Doha, Dubai, Abu Dhabi, and London are typical places to change."),
            flight("US West Coast to MLE", "One stop via the Gulf or Asia, sometimes two", "about 20 to 28 hours", "1-stop", "Keep it to one stop. You still have a boat or a seaplane after you land.", "Do not land at dusk and expect a seaplane. Those flights are daylight."),
        ],
        transfer("Resort speedboat or seaplane", "often under 45 minutes by boat in North Malé Atoll. A seaplane to an outer atoll is a short flight and a daylight operation.", "The resort quotes the transfer with the room. It is a real part of the cost, and it is not a city taxi fare.", "This trip continues to {area}. Book the boat or seaplane with the hotel. There is no inter-island dinner plan."),
        [
            "Speedboats can run after dark. Seaplanes generally do not. A late landing means a boat island or a night in Malé.",
            "Do not buy a separate seaplane ticket you cannot change if the long flight is late.",
            NO_FARE,
        ],
    ),
    "new-york": spec(
        "fly",
        "JFK and Newark take the long flights. LaGuardia is for shorter domestic trips. This trip stays in {area}.",
        [
            airport("JFK", "John F. Kennedy International", "The main long-haul airport in Queens. AirTrain connects to the subway and the LIRR."),
            airport("EWR", "Newark Liberty", "The other long-haul airport. AirTrain to a New Jersey train, or a car into Manhattan."),
            airport("LGA", "LaGuardia", "Shorter domestic flights. Not the airport for a Europe nonstop."),
        ],
        [
            flight("London or another European city to JFK or EWR", "British Airways, Virgin Atlantic, American, Delta, United, and the European airlines", "about 7 to 8 hours westbound from London", "nonstop", "A nonstop into JFK or Newark is the normal trip from Western Europe.", "LaGuardia is the wrong airport for this routing."),
            flight("Los Angeles or San Francisco to JFK, EWR, or LGA", "JetBlue, Delta, United, and American", "about 5 to 6 hours", "nonstop", "Nonstops are plentiful. Newark or JFK versus LaGuardia is a ground-time choice, not a missing flight.", "A one-stop is rarely shorter. It can be cheaper."),
            flight("A cheaper day into EWR or LGA instead of JFK", "The same US airlines, plus some international flights into Newark", "similar air time", "nonstop", CHEAPER, "An open-jaw, into one airport and home from another, is a normal New York trick. Compare it."),
        ],
        transfer("AirTrain plus subway, or a car service", "about 45 to 80 minutes", "AirTrain and the subway are the cheaper typical arrival. A car service costs more and is the easier version with bags or a dog.", "Come into Manhattan and continue to {area}. Do not rent a car for the city itself."),
        [
            "Midweek is usually cheaper than Friday. That is a pattern, not a fare.",
            "JFK, Newark, and LaGuardia are three different rides. Pick the airport for the neighborhood, not only the headline price.",
            "A car service is the luxury version of leaving. The subway is the normal one.",
        ],
    ),
    "miami": spec(
        "fly",
        "Miami International is the main airport. Fort Lauderdale is the alternate and often the cheaper ticket, with a longer ride to the beach. This trip stays in {area}.",
        [
            airport("MIA", "Miami International", "Closer to Miami Beach and the Grove."),
            airport("FLL", "Fort Lauderdale-Hollywood", "The secondary airport. Low-cost carriers use it. Farther from South Beach."),
        ],
        [
            flight("US East Coast to MIA", "American and other US airlines", "about 2.5 to 3.5 hours from the Northeast", "nonstop", "Nonstops are the normal domestic trip. A connection is rarely shorter.", "Fort Lauderdale can undercut Miami and adds ground time to the beach."),
            flight("Los Angeles or San Francisco to MIA", "American, United, and others", "about 5 to 6 hours", "nonstop", "Nonstops exist. A one-stop can be cheaper and takes longer.", "Check both MIA and FLL. The cheaper airport is not always the cheaper day."),
            flight("London or another European city to MIA", "British Airways and other European airlines that fly into Miami", "about 9 hours from London", "nonstop", "Several European cities have nonstops into MIA. If yours does not, one stop in the Northeast or in Madrid is the backup.", "FLL is less often the European arrival. Do not assume the cheap domestic airport is the international one."),
        ],
        transfer("Taxi or rideshare", "about 20 to 40 minutes from MIA to South Beach, longer from FLL", "A rideshare is the usual arrival. A prebooked car costs more and is the safer plan with a dog.", "Go to {area}. South Beach does not need a rental car. The Grove does, once the Everglades are the point."),
        TIPS,
    ),
    "los-angeles": spec(
        "fly",
        "LAX is the long-haul airport. Burbank is the closer domestic field for the Valley. Traffic decides the rest. This trip stays in {area}.",
        [
            airport("LAX", "Los Angeles International", "The main airport. Santa Monica and downtown are both traffic-dependent rides."),
            airport("BUR", "Hollywood Burbank", "A domestic alternate when the stay is in the Valley."),
        ],
        [
            flight("New York or another East Coast city to LAX", "JetBlue, Delta, United, and American", "about 5 to 6 hours", "nonstop", "Nonstops are the normal trip. A one-stop can be cheaper and is rarely shorter.", "Burbank is worth a look for a Valley stay. It is the wrong airport for a Santa Monica week if the fare is only a little cheaper."),
            flight("London to LAX", "British Airways, American, United, and Virgin Atlantic", "about 11 hours", "nonstop", "The nonstop is the simple trip from London.", "Other European cities often connect. One stop is normal if London is not your start."),
            flight("A cheaper domestic fare into BUR, SNA, or ONT", "US airlines and low-cost carriers", "similar air time, different ground time", "nonstop", CHEAPER, "Ontario and Santa Ana are real airports and long rides to Santa Monica. Use them only when the savings survive the transfer."),
        ],
        transfer("Rideshare or taxi", "about 30 to 70 minutes from LAX, depending on traffic and the neighborhood", "A rideshare is the usual arrival. A rental car makes sense if you will leave the block every day.", "Go to {area}. Santa Monica is a traffic question, not a fixed minute count. Downtown is the same."),
        TIPS,
    ),
    "cancun": spec(
        "fly",
        "Cancún has nonstops from a large number of US cities. Europe is a mix of nonstops and connections. The Hotel Zone is a taxi. This trip stays in {area}.",
        [airport("CUN", "Cancún International", "The airport for the Hotel Zone and for the drive south to Tulum.")],
        [
            flight("A US city to CUN", "American, United, Delta, JetBlue, Southwest, and others", "about 2.5 to 5 hours depending on the coast", "nonstop", "A nonstop is the normal US trip, including from many cities that are not hubs.", "A connection is the cheaper week sometimes and the worse day."),
            flight("London or another European city to CUN", "Some nonstops exist, including from London in season. Otherwise one stop.", "about 10 hours from London when nonstop", "nonstop or 1-stop", "A nonstop is the simple summer trip from a few European cities. A connection via the US or Madrid is the backup.", "Do not treat a winter nonstop as guaranteed just because August had one."),
            flight("A cheaper US departure on a Tuesday into CUN", "The same airlines", "the same air time", "nonstop", "The cheaper pattern here is the day and the season, not a secret airport.", "Spring break and Christmas are the expensive weeks. That is a pattern, not a quote."),
        ],
        transfer("Taxi or hotel shuttle", "about 20 to 40 minutes to the Hotel Zone", "A shuttle can be cheaper. A taxi is the direct ride.", "Go to {area}. A rental car is useless beside an all-inclusive and necessary only if you are leaving the zone."),
        TIPS,
    ),
    "tulum": spec(
        "fly",
        "There is no Tulum airport to rely on. Fly to Cancún and go south. This trip stays in {area}.",
        [airport("CUN", "Cancún International", "The airport for this trip. The Hotel Zone is not where you are sleeping.")],
        [
            flight("A US city to CUN, then the road south", "The same airlines as Cancún", "the flight, plus about 90 minutes to two hours of driving", "nonstop", "The nonstop into Cancún is the simple arrival. The drive is the second half.", "A late landing plus the beach road is a long night. Land earlier than you would for a Hotel Zone stay."),
            flight("London or Europe to CUN, then the road", "A nonstop in some seasons, otherwise one stop", "about 10 hours from London when nonstop, plus the drive", "nonstop or 1-stop", "Connect if your city has no nonstop. Do not add Tulum as if it were the Cancún curb.", "The toll highway is the faster road."),
            flight("A cheaper day into CUN", "US and low-cost airlines", "the same air time", "nonstop", "Tuesday and shoulder season are the cheaper pattern. The drive does not get cheaper.", "Compare Fort Lauderdale only if you are willing to reposition. It is not the Tulum airport."),
        ],
        transfer("Prebooked car or bus to town plus a taxi", "about 90 minutes to two hours from CUN", "The ADO bus to Tulum town costs less. A private car costs more and is the right door-to-door ride for a beach-road hotel.", "This trip stays in {area}. The bus stops in town. The beach road still needs a car or a taxi from there."),
        [
            "Do not rent a scooter to solve the beach road unless you already ride rough tracks.",
            NO_FARE,
            "Build the drive into arrival day. It is not a 20-minute Hotel Zone taxi.",
        ],
        drive(
            "Cancún to Tulum on the toll road",
            "about 130 km",
            "about 90 minutes to two hours",
            "A cenote stop turns it into half a day. On arrival day, skip it.",
            "The cuota is tolled and faster. The free road is slower. There is no border.",
        ),
    ),
    "miami-everglades": spec(
        "drive",
        "Fly into Miami, then rent a car. The Everglades is a drive from the Grove, not a taxi you hail at the hotel. This trip stays in {area}.",
        [
            airport("MIA", "Miami International", "The closer airport for Coconut Grove."),
            airport("FLL", "Fort Lauderdale-Hollywood", "Often cheaper, and a longer start to a day that already includes a drive."),
        ],
        [
            flight("US East Coast to MIA", "American and other US airlines", "about 2.5 to 3.5 hours from the Northeast", "nonstop", "The nonstop into Miami leaves you a car ride from the park, which is the point.", "FLL can be cheaper and starts you farther from the Grove."),
            flight("US West Coast to MIA", "American, United, and others", "about 5 to 6 hours", "nonstop", WEST_SAVE, "A one-stop can be cheaper. You still need the car."),
            flight("London to MIA", "British Airways and other airlines that fly the nonstop", "about 9 hours", "nonstop", "A European nonstop into MIA is the simple arrival. You are not driving from London.", "Pick up the car at the airport or the next morning. The park is a daytime trip."),
        ],
        transfer("Rental car", "about 20 to 35 minutes from MIA to Coconut Grove", "A rideshare covers the airport. The park day needs the car you rented.", "Sleep in {area}. Shark Valley and the main park entrances are about an hour from the Grove, depending on the gate."),
        [
            "The park roads are a daytime drive. Do not arrive at dusk and call it a visit.",
            NO_FARE,
            "Alligator Alley, if you cross to the west side, is a toll road. The short Everglades day from the Grove usually is not.",
        ],
        drive(
            "Coconut Grove to the Everglades",
            "about 40 to 70 miles, depending on the entrance",
            "about an hour to the main entrances",
            "Shark Valley is the short walk on a boardwalk. The east entrance is the longer scenic drive.",
            "A rental car is the plan. There is no useful train. Go in daylight.",
        ),
    ),
    "banff": spec(
        "drive",
        "Banff has no airport. Fly to Calgary and drive. This trip stays in {area}.",
        [airport("YYC", "Calgary International", "The airport for Banff. The drive is part of arriving, not an optional excursion.")],
        [
            flight("US cities to YYC", "Air Canada, WestJet, and US airlines, nonstop from some cities and one stop from many", "about 4 hours from the Northeast when nonstop, otherwise longer", "nonstop or 1-stop", "A nonstop into Calgary is the simple day. A connection is normal from smaller cities.", "Do not fly to Edmonton and call it the same drive."),
            flight("London or Europe to YYC", "One stop is the normal pattern. A seasonal nonstop shows up in some summers.", "about 12 to 16 hours with one stop", "1-stop", "One stop is the plan. A summer nonstop from London is a bonus when it is on sale.", "You still have a 90-minute drive after you land."),
            flight("A cheaper connection via Toronto or Vancouver", "Air Canada and partners", "longer than a nonstop into Calgary", "1-stop", CHEAPER, "A WestJet or Air Canada connection can be the fare that exists. Leave time to pick up the car in daylight if you can."),
        ],
        transfer("Rental car on the Trans-Canada Highway", "about 90 minutes to two hours", "The car is the arrival. A shuttle exists and is the worse version with luggage and a dawn plan.", "Drive to {area}. You need a Parks Canada pass. Roam buses help once you are in town. They are a poor airport strategy."),
        [
            "Winter tires are not a suggestion in winter.",
            "There is no useful passenger train from the airport to the hotel.",
            NO_FARE,
        ],
        drive(
            "Calgary to Banff on the Trans-Canada Highway",
            "about 130 km",
            "about 90 minutes to two hours",
            "The mountains start before the town. Save Lake Louise for a day when you are not also landing.",
            "No border if you landed in Calgary. The park pass is checked. The drive from the US border is a different, longer day.",
        ),
    ),
    "oahu": spec(
        "fly",
        "Honolulu is the airport. West Coast nonstops are the usual US trip. There is no drive from the mainland. This trip stays in {area}.",
        [airport("HNL", "Daniel K. Inouye International", "The airport for Waikiki. A taxi or shuttle is about half an hour.")],
        [
            flight("US West Coast to HNL", "Hawaiian, United, Alaska, Delta, and others", "about 5 to 6 hours", "nonstop", "The nonstop is the normal trip from California.", "A one-stop is rarely shorter."),
            flight("US East Coast to HNL", "One stop, often on the West Coast", "about 11 to 14 hours", "1-stop", "One stop is the East Coast plan. A nonstop is not the pattern.", "The West Coast connection is the usual shape."),
            flight("London or Europe to HNL", "At least one stop, often two, via the US or Asia", "about 18 to 24 hours", "1-stop", "This is a long journey. One stop is the version to prefer, and two is common.", "Do not plan a North Shore drive the hour you land."),
        ],
        transfer("Taxi or shuttle", "about 25 to 40 minutes to Waikiki", "A shuttle can be cheaper. A taxi is direct.", "Go to {area}. Waikiki does not need a car. Rent one on the day you want Kailua or the North Shore."),
        TIPS,
    ),
    "maui": spec(
        "fly",
        "Kahului is the airport. West Coast nonstops are common. East Coast trips connect. You want a car. This trip stays in {area}.",
        [airport("OGG", "Kahului Airport", "Maui's main airport. It is not next to Wailea or Napili.")],
        [
            flight("US West Coast to OGG", "Hawaiian, United, Alaska, Delta, and others", "about 5 to 6 hours", "nonstop", "A nonstop to Kahului is the normal California trip.", "A connection in Honolulu is the backup and adds an island change."),
            flight("US East Coast to OGG", "One stop on the West Coast or in Honolulu", "about 11 to 15 hours", "1-stop", "One stop is the East Coast plan.", "Do not book the last connection of the day if you still have to drive to Napili."),
            flight("London or Europe to OGG", "At least two flights, usually via the US West Coast or Honolulu", "a very long day", "1-stop", "Expect two flights. A single transatlantic nonstop onto Maui is not the pattern.", "Sleep before you drive the Hana road. That road is not the arrival."),
        ],
        transfer("Rental car", "about 25 to 40 minutes to Kihei or Wailea, about 45 to 70 minutes to Napili", "The car is the arrival. A shuttle may exist and may refuse a tight schedule.", "Pick up the car at Kahului and drive to {area}. There is no useful train."),
        [
            "Kahului is not Honolulu. A fare that lands on Oahu still needs another flight.",
            NO_FARE,
            "Wailea is the shorter drive. Napili and Kapalua are the longer one. Read the hotel, not the island.",
        ],
    ),
    "deauville": spec(
        "train",
        "Fly into Paris, then take the train from Saint-Lazare. Deauville is not a long-haul airport. This trip stays in {area}.",
        [
            airport("CDG", "Paris Charles de Gaulle", "The long-haul airport, then a train across Paris to Saint-Lazare."),
            airport("ORY", "Paris Orly", "The other Paris airport. You still end at Saint-Lazare."),
        ],
        [
            flight("US East Coast to CDG, then the train", "Air France, Delta, and the other Paris airlines", "about 7 to 8 hours, plus the train", "nonstop", "The nonstop into Paris is the simple flight. The train is the second half.", "Do not schedule a Deauville dinner against a late CDG landing and a Saint-Lazare connection."),
            flight("US West Coast to CDG, then the train", "Air France and United when the nonstop exists, otherwise one stop", "about 11 hours or more, plus the train", "nonstop or 1-stop", WEST_SAVE, "One stop can be cheaper. You still cross Paris to the station."),
            flight("London to Paris by train, then Saint-Lazare", "Eurostar, then a French train", "most of a day, not a single hour", "train", "From London this is two trains, and it is still calmer than three airports.", "A flight into a small Normandy field is not the plan."),
        ],
        transfer("Train from Paris Saint-Lazare to Trouville-Deauville", "about two hours, then a short walk", "The train is the arrival. A taxi from Paris would cost more and is not the point.", "The station is about a 10-minute walk from the center hotels in {area}. Trouville is the bridge."),
        [
            "August weekends and the film festival sell the cheaper rooms first. Book the train when you book the hotel.",
            NO_FARE,
            "Honfleur is a bus of about half an hour once you are there. It is not the way you arrive from overseas.",
        ],
        drive(
            "Paris to Deauville on the A13",
            "about 200 km",
            "about 2 to 2.5 hours without heavy traffic",
            "Honfleur is a short detour at the end, not a second city.",
            "The autoroute is tolled. The train is the simpler arrival with luggage. There is no border.",
        ),
    ),
    "brighton": spec(
        "train",
        "Brighton is a train from London, about an hour. Gatwick is the nearest major airport. This trip stays in {area}.",
        [
            airport("LGW", "London Gatwick", "The closest major airport. About half an hour by train to Brighton."),
            airport("LHR", "London Heathrow", "A long-haul arrival, then London, then the Brighton train."),
        ],
        [
            flight("US East Coast to LHR, then the train", "The usual London airlines", "about 7 to 8 hours, plus the train", "nonstop", "Heathrow is the simple long-haul landing. Brighton is still a train after London.", "Gatwick can be the shorter ground trip if the flight actually lands there."),
            flight("US West Coast to LHR or LGW", "British Airways, United, and others into London", "about 10 to 11 hours, plus the train", "nonstop", WEST_SAVE, "A Gatwick long-haul fare skips one London transfer. Check it."),
            flight("A European city to LGW, then the Brighton train", "Low-cost and short-haul airlines", "a short flight plus about half an hour on the train", "nonstop", CHEAPER, "Gatwick is the airport that makes Brighton feel close. Stansted does not."),
        ],
        transfer("Train from London or from Gatwick", "about an hour from London Victoria or London Bridge, about half an hour from Gatwick", "The train is the arrival. A taxi from London is the expensive version of the same hour.", "Walk from Brighton station to {area}. The seafront hotels are in the center."),
        [
            "Do not rent a car at Heathrow for a seafront hotel you can walk to.",
            NO_FARE,
            "The London-Brighton train is the trip. Gatwick is the shortcut when the flight cooperates.",
        ],
        drive(
            "London to Brighton on the M23 and A23",
            "about 50 to 55 miles",
            "about 1.5 to 2.5 hours, depending on traffic",
            "The point is the beach, not a stop on the motorway.",
            "No border. London traffic is the delay. The train is the calmer arrival.",
        ),
    ),
    "reykjavik": spec(
        "fly",
        "Same arrival as any Reykjavík trip: Keflavík, then about 45 minutes. This trip stays in {area}.",
        [airport("KEF", "Keflavík International", "The airport. Reykjavík city hotels are a bus or a car away.")],
        [
            flight("New York, Boston, or Washington to KEF", "Icelandair and other East Coast airlines", "about 5 to 6 hours", "nonstop", EAST, EAST_TIP),
            flight("US West Coast to KEF", "A nonstop from some cities, otherwise one stop", "about 8 to 12 hours", "nonstop or 1-stop", "Less reliable than an East Coast nonstop. One stop is a normal backup.", "Check Seattle and the other West Coast cities for the season you mean."),
            flight("London to KEF", "Icelandair and British Airways", "about 3 hours", "nonstop", LONDON_HOP, "This is a short north-Atlantic hop, not a connection puzzle."),
        ],
        transfer("Flybus or rental car", "about 45 minutes", "The bus is the cheaper ride into town. The car costs more.", "Continue to {area}. The harbor does not need the car at night."),
        TIPS,
    ),
}


# Slugs whose token is the gateway city, or whose base is not that city's hotel transfer.
SLUG_PATCH = {
    "fontainebleau-from-paris": {
        "mode": "train",
        "reason": "Fly into Paris, then take the train from Gare de Lyon. Fontainebleau is under an hour from the station, not a long-haul airport. This trip stays in {area}.",
        "transfer": transfer(
            "Train from Gare de Lyon to Fontainebleau-Avon, then bus or taxi",
            "under an hour on the train, plus a short local ride",
            "The train is the cheaper arrival. A taxi from Paris costs more.",
            "Paris airports first, then the train. In town, continue to {area}. You can do the château without a car.",
        ),
        "drive": drive(
            "Paris to Fontainebleau on the A6",
            "about 65 km",
            "under an hour and a half without heavy traffic",
            "Barbizon is the short stop if you want one. The forest itself is the day.",
            "The autoroute is tolled. The train is the simpler arrival. There is no border.",
        ),
        "tips": [
            "Do not rent a car at CDG for a château you can reach by train.",
            NO_FARE,
            "A taxi to a trailhead is the optional morning, not the way you arrive from overseas.",
        ],
    },
    "hakone-day-trips-from-tokyo": {
        "mode": "train",
        "reason": "Fly into Tokyo. Hakone is the Odakyu train from Shinjuku, not a separate international airport. This trip uses {area}.",
        "transfer": transfer(
            "Train from Shinjuku, after the airport train into Tokyo",
            "about an hour and a half to Hakone-Yumoto, longer to Gora",
            "The Romancecar needs a limited-express ticket plus the fare. It is still cheaper than a taxi into the mountains.",
            "Haneda is the shorter ride into Tokyo. Narita is longer. For a Marunouchi base, stop in the city. For Gora, stay on the Hakone line. This page uses {area}.",
        ),
        "drive": drive(
            "Tokyo to Hakone by train, not by an invented mountain drive",
            "about 80 km by road if you insist on a car",
            "about an hour and a half to two hours by train",
            "The mountain railway, the lake, and the open air are the stops. They are the day, not the airport.",
            "A car from Tokyo is tolls and mountain roads. The train is the plan.",
        ),
    },
    "hudson-valley-from-new-york": {
        "mode": "train",
        "reason": "Fly into New York, then Metro-North. The Hudson Valley is not its own long-haul airport. This trip uses {area}.",
        "transfer": transfer(
            "AirTrain into the city, then Metro-North from Grand Central",
            "about an hour and a half from Grand Central to Beacon",
            "The train is the cheaper typical ride up the river. A taxi from Beacon to Storm King is a separate cost.",
            "JFK or Newark first, then the city. Buy the Metro-North ticket before you board. {area} is the Manhattan base. Beacon is the day, not a second hotel.",
        ),
        "drive": drive(
            "Manhattan up the Hudson toward Beacon",
            "about 60 to 70 miles",
            "about 1.5 to 2.5 hours, longer on a Friday",
            "The river road is the view. Storm King is the stop, and it needs a taxi if you came by train.",
            "No border. Weekend traffic is the delay. The train is the calmer arrival if you are not carrying art-sized luggage.",
        ),
    },
    "amsterdam-hotels-with-a-pool": {
        "mode": "drive",
        "reason": "The pool that fits this search is in Akersloot, north of the city, not in a canal house. Schiphol is still the airport. This trip stays in {area}.",
        "transfer": transfer(
            "Rental car from Schiphol, or a train toward Castricum and a taxi",
            "about half an hour to 45 minutes by car",
            "The car is the honest arrival. A taxi from Castricum station works and makes every Amsterdam day harder.",
            "Do not take the Centraal train and pretend {area} is the Jordaan. Pick up the car at the airport.",
        ),
        "drive": drive(
            "Schiphol to Akersloot",
            "a short hop north of Amsterdam",
            "about half an hour to 45 minutes",
            "The dunes are the scenery once you are there. They are not on the way from the terminal.",
            "No border. A car is the point of this base. The center of Amsterdam is a drive you will do on purpose.",
        ),
    },
    "miami-everglades-day-trips": {
        "use": "miami-everglades",
    },
}


def base_area(trip):
    names = []
    for area in trip.get("neighborhoods") or []:
        if isinstance(area, dict):
            name = " ".join(str(area.get("name") or "").split())
            if name:
                names.append(name)
    for name in names:
        low = name.casefold()
        if any(bit in low for bit in ("if you", "does not", "only if", "as a warning", "only as")):
            continue
        name = re.split(r",?\s+as an outing|,?\s+for dinner", name, maxsplit=1, flags=re.I)[0]
        return name.strip(" ,/")
    return names[0] if names else "the base on this page"


def _fill_area(text, area):
    return str(text or "").replace("{area}", area)


def materialize(raw, area):
    block = {
        "origin": "",
        "mode_recommendation": {
            "mode": raw["mode"],
            "reason": _fill_area(raw["reason"], area),
        },
        "best_airports": copy.deepcopy(raw["airports"]),
        "flight_options": copy.deepcopy(raw["flights"]),
        "ground_transfer": copy.deepcopy(raw["transfer"]),
        "booking_tips": list(raw["tips"]),
    }
    block["ground_transfer"]["detail"] = _fill_area(block["ground_transfer"].get("detail"), area)
    if raw.get("drive"):
        block["drive_option"] = copy.deepcopy(raw["drive"])
    else:
        block["drive_option"] = None
    return block


def tweak(slug, area, block):
    low = f"{slug} {area}".casefold()
    detail = block["ground_transfer"]["detail"]
    if slug.startswith("bali-"):
        if "ubud" in low:
            block["ground_transfer"]["time"] = "about 90 minutes to two hours"
            block["ground_transfer"]["detail"] = (
                f"This trip stays in {area}. Ubud is the long ride from Ngurah Rai, often 90 minutes to two hours. "
                "Use a driver. Sanur would have been the short one, and it is not this page."
            )
        elif "sanur" in low or "nusa" in low:
            block["ground_transfer"]["time"] = "about 20 to 40 minutes"
        elif "seminyak" in low or "canggu" in low or "petitenget" in low:
            block["ground_transfer"]["time"] = "about 45 to 90 minutes in traffic"
    elif slug.startswith("maui-") and "napili" in low:
        block["ground_transfer"]["time"] = "about 45 to 70 minutes"
        block["ground_transfer"]["detail"] = (
            f"Pick up the car at Kahului and drive to {area}. "
            "Napili is the longer airport ride, about 45 to 70 minutes. Wailea would have been shorter."
        )
    elif slug.startswith("maui-") and ("wailea" in low or "kihei" in low):
        block["ground_transfer"]["time"] = "about 25 to 40 minutes"
    elif "glyfada" in low or "vouliagmeni" in low:
        block["ground_transfer"]["mode"] = "Taxi"
        block["ground_transfer"]["detail"] = (
            f"This trip stays in {area}. The airport metro is for the center, not the coast. "
            "Take a taxi from ATH. Allow about an hour when you later go up to the Acropolis, not a tram to the door of the ruins."
        )
    elif slug.startswith("los-angeles-") and "burbank" in low:
        block["ground_transfer"]["detail"] = (
            f"This trip can stay in {area}. If Burbank is the hotel, a domestic fare into BUR is the closer airport. "
            "LAX is still the long-haul field, and the ride north is traffic."
        )
    elif slug.startswith("singapore-") and "sentosa" in low:
        block["ground_transfer"]["detail"] = (
            f"This trip stays in {area}. From Changi, take the MRT toward HarbourFront, "
            "then the Sentosa Express or the cable car. A taxi is the one-seat version and costs more."
        )
    elif slug.startswith("phuket-") and ("patong" in low or "kata" in low):
        block["ground_transfer"]["time"] = "about 45 to 90 minutes"
    elif not detail:
        block["ground_transfer"]["detail"] = f"This trip stays in {area}."
    return block


def block_for(trip):
    slug = trip.get("slug") or ""
    token = trip_seo.destination_token(slug, trip.get("location") or "")
    patch = SLUG_PATCH.get(slug) or {}
    if patch.get("use"):
        raw = SPECS[patch["use"]]
    else:
        if token == "reykjavik" and token not in SPECS:
            token = "iceland"
        if token not in SPECS and slug.startswith("iceland"):
            token = "iceland"
        # reykjavik token from the iceland- alias
        if token == "reykjavik":
            token = "iceland"
        raw = SPECS.get(token)
        if raw is None:
            raise KeyError(f"no getting_there spec for {slug} ({token})")
        if patch:
            raw = dict(raw)
            for key in ("mode", "reason", "transfer", "drive", "tips"):
                if key in patch:
                    raw[key] = patch[key]
    area = base_area(trip)
    return tweak(slug, area, materialize(raw, area))


_PRICE = re.compile(r"\$\s?\d")
_FLIGHT_NO = re.compile(r"\b[A-Z]{2}\s?\d{2,4}\b")


def apply(directory=TRIPS):
    names = sorted(name for name in os.listdir(directory) if name.endswith(".json"))
    if len(names) < 100:
        raise SystemExit(f"expected 100 trips, found {len(names)}")
    for name in names:
        path = os.path.join(directory, name)
        with open(path, encoding="utf-8") as handle:
            trip = json.load(handle)
        block = block_for(trip)
        blob = json.dumps(block)
        if _PRICE.search(blob):
            raise SystemExit(f"price-like text in {name}")
        if _FLIGHT_NO.search(blob):
            raise SystemExit(f"flight-number-like text in {name}")
        flights = block.get("flight_options") or []
        if not (2 <= len(flights) <= 3):
            raise SystemExit(f"{name} has {len(flights)} flights")
        if not block.get("best_airports") or not block.get("ground_transfer"):
            raise SystemExit(f"{name} is missing airports or transfer")
        trip["getting_there"] = block
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(trip, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    print(f"getting_there on {len(names)} trips")
    return 0


if __name__ == "__main__":
    raise SystemExit(apply())
