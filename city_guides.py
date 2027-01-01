"""Structured city data for the destinations index and the city guides.

Pure data and helpers. app.py renders the HTML.

- Countries come from trip_seo.CITIES.
- Photos are verified Unsplash picks (Unsplash License), hotlinked from
  images.unsplash.com with the photographer credited and
  utm_source=tripassembler&utm_medium=referral on both credit links.
- Climate is one qualitative season per month, read from the
  "when to go" copy in hub_copy.py. A month that copy does not describe is
  "n" (not covered). No temperatures or rainfall figures are invented.
- Guide sections are the hub_copy paragraphs, split by topic.
- Topic tags come from each trip's own fields (who it is for, its
  constraints, its hook, and its nightly budget), not from the title.
"""
import re
from urllib.parse import quote

import hub_copy
import trip_seo


UTM = "utm_source=tripassembler&utm_medium=referral"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MONTH_LETTERS = ("J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D")

# One letter per month, January first.
CLIMATE_LEGEND = (
    ("g", "Best months"),
    ("h", "Hot, busy or pricey"),
    ("w", "Wetter or stormier"),
    ("c", "Cold, dark or quiet"),
    ("n", "Not covered"),
)
CLIMATE_LABELS = dict(CLIMATE_LEGEND)

PHOTOS = {
    'athens': {
        "id": '1595410604352-56442920c89e',
        "name": "Lazarescu Alexandra",
        "handle": 'lazares',
        "page": 'https://unsplash.com/photos/city-buildings-near-mountain-under-blue-sky-during-daytime-afmMFZtKmSI',
        "alt": "City buildings near mountain under blue sky during daytime",
    },
    'bali': {
        "id": '1604999333679-b86d54738315',
        "name": "Guillaume Marques",
        "handle": 'mrqs_g',
        "page": 'https://unsplash.com/photos/brown-and-green-temple-near-body-of-water-under-blue-and-white-cloudy-sky-during-daytime-bnMPFPuSCI0',
        "alt": "Brown and green temple near body of water under blue and white cloudy sky during daytime",
    },
    'banff': {
        "id": '1760546070855-cacf7cf8cf51',
        "name": "Annabel Coope",
        "handle": 'annabelcoope',
        "page": 'https://unsplash.com/photos/mountain-town-street-with-shops-and-large-mountain-backdrop-ZJnqfj7qSvA',
        "alt": "Mountain town street with shops and large mountain backdrop",
    },
    'bangkok': {
        "id": '1523731407965-2430cd12f5e4',
        "name": "Andreas Brücker",
        "handle": 'andreasbruecker',
        "page": 'https://unsplash.com/photos/bangkok-cityscape-at-twilight-g5Uh7nP60FA',
        "alt": "Bangkok cityscape at twilight",
    },
    'barcelona': {
        "id": '1583422409516-2895a77efded',
        "name": "Logan Armstrong",
        "handle": 'loganstrongarms',
        "page": 'https://unsplash.com/photos/aerial-view-of-city-buildings-during-daytime-hVhfqhDYciU',
        "alt": "Aerial view of city buildings during daytime",
    },
    'brighton': {
        "id": '1556292877-913332494cdf',
        "name": "Ben Guerin",
        "handle": 'bjhguerin',
        "page": 'https://unsplash.com/photos/people-near-seashore-viewing-sea-eKcYTT9mgMI',
        "alt": "People near seashore viewing sea",
    },
    'budapest': {
        "id": '1616432902940-b7a1acbc60b3',
        "name": "Ervin Lukacs",
        "handle": 'lukerv4',
        "page": 'https://unsplash.com/photos/hungarian-parliament-building-in-budapest-sMyQb3i9bNA',
        "alt": "Hungarian Parliament Building in Budapest",
    },
    'cancun': {
        "id": '1510097467424-192d713fd8b2',
        "name": "Gerson Repreza",
        "handle": 'gersonrepreza',
        "page": 'https://unsplash.com/photos/aerial-photo-of-white-buildings-PW3tJkRkSy8',
        "alt": "Aerial photo of white buildings",
    },
    'cape-town': {
        "id": '1580060839134-75a5edca2e99',
        "name": "Tobias Reich",
        "handle": 'electerious',
        "page": 'https://unsplash.com/photos/aerial-view-of-city-near-mountain-during-daytime-1GgWbP74phY',
        "alt": "Aerial view of city near mountain during daytime",
    },
    'deauville': {
        "id": '1726175860023-d45297f648f3',
        "name": "Nastia Petruk",
        "handle": 'mineral_of_demon',
        "page": 'https://unsplash.com/photos/a-row-of-multicolored-buildings-sitting-next-to-each-other-oxqlQzVOXKg',
        "alt": "A row of multicolored buildings sitting next to each other",
    },
    'dubai': {
        "id": '1512453979798-5ea266f8880c',
        "name": "David Rodrigo",
        "handle": 'david__r',
        "page": 'https://unsplash.com/photos/burj-khalifa-and-highway-in-dubai-Fr6zexbmjmc',
        "alt": "Burj Khalifa and highway in Dubai",
    },
    'dubrovnik': {
        "id": '1414862625453-d87604a607e4',
        "name": "Ivan Ivankovic",
        "handle": 'fjaka',
        "page": 'https://unsplash.com/photos/white-and-red-concrete-houses-beside-sea-M0uDTaOUZmw',
        "alt": "White and red concrete houses beside sea",
    },
    'essaouira': {
        "id": '1624802746702-60ca95bdb605',
        "name": "rigel",
        "handle": 'rigels',
        "page": 'https://unsplash.com/photos/brown-brick-building-near-body-of-water-during-daytime-No_Y3bn4lNQ',
        "alt": "Brown brick building near body of water during daytime",
    },
    'london': {
        "id": '1513635269975-59663e0ac1ad',
        "name": "Benjamin Davies",
        "handle": 'bendavisual',
        "page": 'https://unsplash.com/photos/aerial-photography-of-london-skyline-during-daytime-Oja2ty_9ZLM',
        "alt": "Aerial photography of London skyline during daytime",
    },
    'los-angeles': {
        "id": '1580655653885-65763b2597d0',
        "name": "Jake Blucker",
        "handle": 'jakeblucker',
        "page": 'https://unsplash.com/photos/palm-trees-lining-street-at-sunset-8LlJNFLTEm0',
        "alt": "Palm trees lining street at sunset",
    },
    'maldives': {
        "id": '1590523277543-a94d2e4eb00b',
        "name": "Mike Swigunski",
        "handle": 'mike_swigunski',
        "page": 'https://unsplash.com/photos/brown-wooden-cottage-on-blue-body-of-water-during-daytime-k9Zeq6EH_bk',
        "alt": "Brown wooden cottage on blue body of water during daytime",
    },
    'miami': {
        "id": '1605723517503-3cadb5818a0c',
        "name": "Denys Kostyuchenko",
        "handle": 'dennycshots',
        "page": 'https://unsplash.com/photos/silhouette-of-palm-trees-near-body-of-water-during-sunset-FQjUaIMQF3Q',
        "alt": "Silhouette of palm trees near body of water during sunset",
    },
    'mykonos': {
        "id": '1601581875309-fafbf2d3ed3a',
        "name": "Johnny Africa",
        "handle": 'johnnyafrica',
        "page": 'https://unsplash.com/photos/tables-and-chairs-on-mykonos-patio-_ZX0S27D3fw',
        "alt": "Tables and chairs on Mykonos patio",
    },
    'new-york': {
        "id": '1568515387631-8b650bbcdb90',
        "name": "Jermaine Ee",
        "handle": 'eejermaine',
        "page": 'https://unsplash.com/photos/new-york-central-park-A2CChTZvzTE',
        "alt": "New York Central Park",
    },
    'oahu': {
        "id": '1542082873-c1d89ae3a6ad',
        "name": "Samantha Sophia",
        "handle": 'samanthasophia',
        "page": 'https://unsplash.com/photos/group-of-people-on-beach-surrounded-by-green-leafed-trees-hYYbvVY4re8',
        "alt": "Group of people on beach surrounded by green leafed trees",
    },
    'osaka': {
        "id": '1590253230532-a67f6bc61c9e',
        "name": "Richard Tao",
        "handle": 'richardtao28',
        "page": 'https://unsplash.com/photos/people-walking-on-street-near-buildings-during-daytime-dvBD4UvobSw',
        "alt": "People walking on street near buildings during daytime",
    },
    'paris': {
        "id": '1499856871958-5b9627545d1a',
        "name": "Léonard Cotte",
        "handle": 'ettocl',
        "page": 'https://unsplash.com/photos/pont-alexandre-iii-bridge-in-paris-R5scocnOOdM',
        "alt": "Pont Alexandre III bridge in Paris",
    },
    'phuket': {
        "id": '1551418843-01c6b62e864d',
        "name": "The DK Photography",
        "handle": 'deepain108',
        "page": 'https://unsplash.com/photos/two-brown-boats-on-seashore-z6-wQHB6p2Y',
        "alt": "Two brown boats on seashore",
    },
    'prague': {
        "id": '1715388302950-6ad4ad794d07',
        "name": "Mikhail Mamaev",
        "handle": 'mikhail_mamaev',
        "page": 'https://unsplash.com/photos/a-large-building-with-a-clock-on-the-side-of-it-RgjKRsBAzu4',
        "alt": "A large building with a clock on the side of it",
    },
    'reykjavik': {
        "id": '1786484808199-02350d700fde',
        "name": "Oskar Kadaksoo",
        "handle": 'oskark',
        "page": 'https://unsplash.com/photos/reykjavik-skyline-and-hallgrimskirkja-church-ycZfsztO1Ww',
        "alt": "Reykjavik skyline and Hallgrimskirkja church",
    },
    'santorini': {
        "id": '1570077188670-e3a8d69ac5ff',
        "name": "Pretty Pink",
        "handle": 'infinitexplorer',
        "page": 'https://unsplash.com/photos/santorini-greece-kYxgm42SQso',
        "alt": "Santorini, Greece",
    },
    'singapore': {
        "id": '1525625293386-3f8f99389edd',
        "name": "Hu Chen",
        "handle": 'huchenme',
        "page": 'https://unsplash.com/photos/marina-bay-sands-singapore-__cBlRzLSTg',
        "alt": "Marina Bay Sands, Singapore",
    },
    'split': {
        "id": '1555990538-c48ab0a194b5',
        "name": "Spencer Davis",
        "handle": 'spencerdavis',
        "page": 'https://unsplash.com/photos/aerial-view-of-building-near-body-of-water-HjHnI35B4YY',
        "alt": "Aerial view of building near body of water",
    },
    'sydney': {
        "id": '1624138784614-87fd1b6528f8',
        "name": "Caleb",
        "handle": 'calebrussell',
        "page": 'https://unsplash.com/photos/sydney-opera-house-near-body-of-water-during-daytime-JmuyB_LibRo',
        "alt": "Sydney opera house near body of water during daytime",
    },
    'tulum': {
        "id": '1775159363607-c78429fe81af',
        "name": "Jennifer Simmons",
        "handle": 'jennygasoline',
        "page": 'https://unsplash.com/photos/ancient-ruins-on-a-cliff-overlooking-the-ocean-c1p-bA1R9Dk',
        "alt": "Ancient ruins on a cliff overlooking the ocean",
    },
    'vienna': {
        "id": '1519923041107-e4dc8d9193da',
        "name": "Jacek Dylag",
        "handle": 'dylu',
        "page": 'https://unsplash.com/photos/aerial-view-of-a-city-during-sunset-IiQXLbTTQCw',
        "alt": "Aerial view of a city during sunset",
    },
    'hakone': {
        "id": '1509023464722-18d996393ca8',
        "name": "Clay Banks",
        "handle": 'claybanks',
        "page": 'https://unsplash.com/photos/mount-fuji-at-night-in-japan-u27Rrbs9Dwc',
        "alt": "Mount Fuji at night in Japan",
    },
    'tokyo-hero': {
        "id": '1513407030348-c983a97b98d8',
        "name": "Louie Martinez",
        "handle": 'thetalkinglens',
        "page": 'https://unsplash.com/photos/tokyo-tower-illuminated-at-dusk-with-city-skyline-IocJwyqRv3M',
        "alt": "Tokyo tower illuminated at dusk with city skyline",
    },
    'shinjuku': {
        "id": '1617870314635-fc819547ec11',
        "name": "Pema G. Lama",
        "handle": 'peemaglama',
        "page": 'https://unsplash.com/photos/red-lanterns-in-shinjuku-city-alley-6cfK0SEtpbY',
        "alt": "Red lanterns in Shinjuku City alley",
    },
    'passport-map': {
        "id": '1650526087824-163941841b52',
        "name": "Leandro Barreto",
        "handle": 'lpbarreto',
        "page": 'https://unsplash.com/photos/a-map-of-the-world-with-pins-on-it-nomAp6_KVXU',
        "alt": "A map of the world with pins on it",
    },
    'notebook': {
        "id": '1488646953014-85cb44e25828',
        "name": "Annie Spratt",
        "handle": 'anniespratt',
        "page": 'https://unsplash.com/photos/flat-lay-photography-of-camera-book-and-bag-qyAka7W5uMY',
        "alt": "Flat lay photography of camera, book, and bag",
    },
    'amsterdam': {
        "id": '1584003564911-a7a321c84e1c',
        "name": "Gaurav Jain",
        "handle": 'gj098',
        "page": 'https://unsplash.com/photos/bicycles-on-amsterdam-canal-bridge-2K2SR19RLg8',
        "alt": "Bicycles on Amsterdam canal bridge",
    },
    'kyoto': {
        "id": '1545569341-9eb8b30979d9',
        "name": "Su San Lee",
        "handle": 'blackodc',
        "page": 'https://unsplash.com/photos/E_eWwM29wfU',
        "alt": "Pagoda surrounded by trees",
    },
    'lisbon': {
        "id": '1585208798174-6cedd86e019a',
        "name": "Aayush Gupta",
        "handle": 'aayush_gupta',
        "page": 'https://unsplash.com/photos/ljhCEaHYWJ8',
        "alt": "Yellow tram in historic Lisbon street",
    },
    'marrakech': {
        "id": '1597212618440-806262de4f6b',
        "name": "Paul Macallan",
        "handle": 'pemacallan',
        "page": 'https://unsplash.com/photos/CFKksjYRSQ8',
        "alt": "Koutoubia Mosque minaret in Marrakesh",
    },
    'maui': {
        "id": '1678156913491-d9a6b5f33db1',
        "name": "Luke Scarpino",
        "handle": 'lrscarpino',
        "page": 'https://unsplash.com/photos/ngRNC_h2G8E',
        "alt": "A beach with palm trees and a mountain",
    },
    'rome': {
        "id": '1552832230-c0197dd311b5',
        "name": "David Köhler",
        "handle": 'davidkhlr',
        "page": 'https://unsplash.com/photos/VFRTXGw1VjU',
        "alt": "Colosseum arena photography",
    },
    'tokyo': {
        "id": '1540959733332-eab4deabeeaf',
        "name": "Jezael Melgoza",
        "handle": 'jezar',
        "page": 'https://unsplash.com/photos/layMbSJ3YOE',
        "alt": "People walking on road near well-lit buildings",
    },
    'kyoto-street': {
        "id": '1624253321171-1be53e12f5f4',
        "name": "Roméo A.",
        "handle": 'gronemo',
        "page": 'https://unsplash.com/photos/SlIl9eZjWUc',
        "alt": "Pagoda on narrow street in Kyoto",
    },
}

# token -> guide data. Keys:
#   photo        hero photo key in PHOTOS
#   card_photo   trip-card photo key (defaults to photo)
#   climate      12 letters, January first (see CLIMATE_LEGEND)
#   when_title   heading for the "When to go" section
#   airports     (IATA code, name, short note) from trip_seo's arrival copy
#   sections     topic of each hub_copy paragraph, in order
#   district_photos  neighborhood name -> photo key
CITY_GUIDES = {
    "amsterdam": {
        "photo": "amsterdam",
        "climate": "ccnngghhggnc",
        "when_title": "Late spring and early autumn are the walking months",
        "airports": (("AMS", "Schiphol", "Train to Centraal, well under half an hour"),),
    },
    "athens": {
        "photo": "athens",
        "climate": "ccnggghhgnnc",
        "when_title": "April to June, and September, work for the city and the sea",
        "airports": (("ATH", "Athens International", "Metro to the center, usually under an hour"),),
    },
    "bali": {
        "photo": "bali",
        "climate": "wwwgggggggww",
        "when_title": "April into October is the drier stretch",
        "airports": (("DPS", "Ngurah Rai", "Denpasar. Use a prepaid car; there is no train"),),
    },
    "banff": {
        "photo": "banff",
        "climate": "cccnnghggnnc",
        "when_title": "June to September, when the lakes are open",
        "airports": (("YYC", "Calgary", "Then 90 minutes to two hours by road"),),
    },
    "bangkok": {
        "photo": "bangkok",
        "climate": "gghhhwwwwwgg",
        "when_title": "November to February is the kinder season",
        "airports": (
            ("BKK", "Suvarnabhumi", "Most long-haul flights; Airport Rail Link"),
            ("DMK", "Don Mueang", "The other airport, a longer ride"),
        ),
    },
    "barcelona": {
        "photo": "barcelona",
        "climate": "ccngggnhggnc",
        "when_title": "Spring and early autumn are for the old center",
        "airports": (("BCN", "El Prat", "Aerobús or metro to the center"),),
    },
    "budapest": {
        "photo": "budapest",
        "climate": "ccnngghhgnnc",
        "when_title": "May, June and September are the easy months",
        "airports": (("BUD", "Budapest Airport", "Taxi or the 100E bus to central Pest"),),
    },
    "cancun": {
        "photo": "cancun",
        "climate": "gggnnhhwwwng",
        "when_title": "Winter is the dry season, and the expensive one",
        "airports": (("CUN", "Cancún International", "The Hotel Zone is about half an hour by taxi"),),
    },
    "cape-town": {
        "photo": "cape-town",
        "climate": "gggnnwwwnngg",
        "when_title": "November to March is the warm season",
        "airports": (("CPT", "Cape Town International", "Taxi or rideshare to the Atlantic seaboard"),),
    },
    "dubai": {
        "photo": "dubai",
        "climate": "gggnnhhhhngg",
        "when_title": "November to March, when midday can be outdoors",
        "airports": (
            ("DXB", "Dubai International", "The airport to use"),
            ("DWC", "Al Maktoum", "Secondary, a longer ride into town"),
        ),
    },
    "dubrovnik": {
        "photo": "dubrovnik",
        "climate": "ccnngghhggnc",
        "when_title": "May, June, September and October",
        "airports": (("DBV", "Dubrovnik Airport", "Small; half an hour or more to Pile or Lapad"),),
    },
    "lisbon": {
        "photo": "lisbon",
        "climate": "wwggggnhgggw",
        "when_title": "Spring and autumn are the kind months",
        "airports": (("LIS", "Lisbon Airport", "Close to the city; metro or a short taxi"),),
    },
    "london": {
        "photo": "london",
        "climate": "ccggghhhggnc",
        "when_title": "Any month works; spring and early autumn walk best",
        "airports": (("LHR", "Heathrow", "Elizabeth line or Heathrow Express"),),
    },
    "los-angeles": {
        "photo": "los-angeles",
        "climate": "wwggghhhgggw",
        "when_title": "Spring and autumn are the easy months",
        "airports": (
            ("LAX", "Los Angeles International", "The long-haul airport"),
            ("BUR", "Burbank", "Closer if you stay in the Valley"),
        ),
    },
    "maldives": {
        "photo": "maldives",
        "climate": "ggggwwwwwwgg",
        "when_title": "November to April is calmer and clearer",
        "airports": (("MLE", "Velana", "Malé; then the resort boat or a seaplane"),),
    },
    "marrakech": {
        "photo": "marrakech",
        "climate": "cnggghhhnggc",
        "when_title": "Spring and autumn are the months for the medina",
        "airports": (("RAK", "Marrakech Menara", "A short ride to a medina gate"),),
    },
    "maui": {
        "photo": "maui",
        "climate": "hhhgggnngggh",
        "when_title": "Spring and autumn are the kinder beach months",
        "airports": (("OGG", "Kahului", "A rental car is the way off the airport"),),
    },
    "miami": {
        "photo": "miami",
        "climate": "hhhgghhhhngh",
        "when_title": "Spring and late autumn sit between busy and humid",
        "airports": (
            ("MIA", "Miami International", "The main airport"),
            ("FLL", "Fort Lauderdale", "Often cheaper, a longer ride to the beach"),
        ),
    },
    "mykonos": {
        "photo": "mykonos",
        "climate": "nnnngghhgnnn",
        "when_title": "May, early June and September",
        "airports": (
            ("JMK", "Mykonos Airport", "Small; Ornos is close"),
            ("ATH", "Athens", "The usual connection, or the ferry from Piraeus"),
        ),
    },
    "new-york": {
        "photo": "new-york",
        "climate": "ccnggghhgggh",
        "when_title": "Spring and early autumn are the walking months",
        "airports": (
            ("JFK", "John F. Kennedy", "Long-haul flights"),
            ("EWR", "Newark", "Long-haul flights"),
            ("LGA", "LaGuardia", "Mostly shorter domestic trips"),
        ),
    },
    "osaka": {
        "photo": "osaka",
        "climate": "ccggghhhnggc",
        "when_title": "Spring and autumn are the clear months",
        "airports": (
            ("KIX", "Kansai", "International; Nankai to Namba"),
            ("ITM", "Itami", "Domestic"),
        ),
    },
    "paris": {
        "photo": "paris",
        "climate": "ccngggnhggnc",
        "when_title": "April to June, and late September through October",
        "airports": (
            ("CDG", "Charles de Gaulle", "Most long-haul flights; RER B to the center"),
            ("ORY", "Orly", "Much of the European flying"),
        ),
    },
    "phuket": {
        "photo": "phuket",
        "climate": "ggggwwwwwwgg",
        "when_title": "November to April is the drier season",
        "airports": (("HKT", "Phuket Airport", "North of the island; about an hour to Patong"),),
    },
    "prague": {
        "photo": "prague",
        "climate": "ccnggghhggnh",
        "when_title": "Spring and early autumn are the walking months",
        "airports": (("PRG", "Prague Airport", "Often 30 to 45 minutes to the center"),),
    },
    "reykjavik": {
        "photo": "reykjavik",
        "climate": "ccccngggcccc",
        "when_title": "Long light in summer, northern lights in the dark months",
        "airports": (("KEF", "Keflavík International", "About 45 minutes by road; coaches meet flights"),),
        "sections": ("when", "around", "stay"),
    },
    "rome": {
        "photo": "rome",
        "climate": "ccnggghhggnc",
        "when_title": "Spring and October are for walking all day",
        "airports": (
            ("FCO", "Fiumicino", "Leonardo Express to Termini"),
            ("CIA", "Ciampino", "Some European low-cost flights"),
        ),
    },
    "santorini": {
        "photo": "santorini",
        "climate": "nnnngghhgnnn",
        "when_title": "May, early June and late September",
        "airports": (
            ("JTR", "Santorini Airport", "On the island; Fira is a short ride"),
            ("ATH", "Athens", "The usual connection, or the ferry from Piraeus"),
        ),
    },
    "split": {
        "photo": "split",
        "climate": "nnnngghhggnn",
        "when_title": "June and September are the target months",
        "airports": (("SPU", "Split Airport", "About half an hour to the Riva"),),
    },
    "tokyo": {
        "photo": "tokyo-hero",
        "card_photo": "tokyo",
        "climate": "ccggghhhnggc",
        "when_title": "Spring and autumn are the comfortable months",
        "airports": (
            ("HND", "Haneda", "The closer airport for the city"),
            ("NRT", "Narita", "A longer train ride, often an hour to 90 minutes"),
        ),
        "district_photos": {"Nishi-Shinjuku": "shinjuku"},
    },
    "tulum": {
        "photo": "tulum",
        "climate": "gggghhhhhhng",
        "when_title": "December to April is dry, and busy",
        "airports": (("CUN", "Cancún", "Then 90 minutes to two hours south by road"),),
    },
    "vienna": {
        "photo": "vienna",
        "climate": "ccnggghhggnh",
        "when_title": "Spring and early autumn, inside the Ring",
        "airports": (("VIE", "Vienna Airport", "City Airport Train, about a quarter of an hour"),),
    },
}

# Cities with one trip and no written guide still get a photo on the index.
EXTRA_PHOTOS = {
    "brighton": "brighton",
    "deauville": "deauville",
    "essaouira": "essaouira",
    "kyoto": "kyoto-street",
    "oahu": "oahu",
    "singapore": "singapore",
    "sydney": "sydney",
}

# A trip whose card should not use its city photo.
TRIP_PHOTOS = {
    "hakone-day-trips-from-tokyo": "hakone",
    "kyoto-luxury-garden-hotels": "kyoto",
}

# Site photos that are not a city.
SITE_PHOTOS = {
    "not_found": "passport-map",
    "saved_empty": "notebook",
    "about_example": "kyoto",
}



# ---- Photos ----------------------------------------------------------------

def photo(key):
    """Photo dict for a PHOTOS key, or None."""
    data = PHOTOS.get(key or "")
    if not data:
        return None
    item = dict(data)
    item["key"] = key
    return item


def photo_src(item, width=1200, height=None):
    """Hotlinked images.unsplash.com URL at a given crop."""
    if not item or not item.get("id"):
        return ""
    url = f"https://images.unsplash.com/photo-{item['id']}?auto=format&fit=crop&q=75&w={int(width)}"
    if height:
        url += f"&h={int(height)}"
    return url


def photographer_url(item):
    return f"https://unsplash.com/@{quote(item.get('handle') or '')}?{UTM}"


def unsplash_url():
    return f"https://unsplash.com/?{UTM}"


def city_photo(token):
    guide = CITY_GUIDES.get(token or "")
    if guide:
        return photo(guide.get("photo"))
    return photo(EXTRA_PHOTOS.get(token or "") or token)


def city_card_photo(token):
    guide = CITY_GUIDES.get(token or "")
    if guide:
        return photo(guide.get("card_photo") or guide.get("photo"))
    return photo(EXTRA_PHOTOS.get(token or "") or token)


def trip_photo(slug, token=""):
    """Photo for a trip card: a trip-specific pick, else the city's card photo."""
    picked = photo(TRIP_PHOTOS.get(slug or ""))
    if picked:
        return picked
    if not token:
        token = trip_seo.destination_token(slug or "")
    return city_card_photo(token)


# ---- Counts ----------------------------------------------------------------

def plural(count, singular, many=None):
    return trip_seo.plural(count, singular, many)


# ---- Climate ---------------------------------------------------------------

def climate(token):
    """[(month, letter, code, label)] for 12 months, or [] when unknown."""
    code = (CITY_GUIDES.get(token or "") or {}).get("climate") or ""
    if len(code) != 12:
        return []
    return [
        (MONTHS[i], MONTH_LETTERS[i], ch, CLIMATE_LABELS.get(ch, ""))
        for i, ch in enumerate(code)
    ]


def best_months(token):
    """'Mar–May · Oct–Nov' from the months marked best, wrapping the year end."""
    code = (CITY_GUIDES.get(token or "") or {}).get("climate") or ""
    if len(code) != 12 or "g" not in code:
        return ""
    if code == "g" * 12:
        return "All year"
    # Start scanning just after a non-best month so a Nov–Apr run stays whole.
    start = next(i for i in range(12) if code[i] != "g")
    runs = []
    current = []
    for step in range(1, 13):
        index = (start + step) % 12
        if code[index] == "g":
            current.append(index)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    runs.sort(key=lambda run: run[0] if run[0] >= start else run[0] + 12)
    runs.sort(key=lambda run: run[0])
    labels = []
    for run in runs:
        if len(run) == 1:
            labels.append(MONTHS[run[0]])
        else:
            labels.append(f"{MONTHS[run[0]]}–{MONTHS[run[-1]]}")
    return " · ".join(labels)


# ---- Guide sections ---------------------------------------------------------

DEFAULT_SECTIONS = ("when", "stay", "around", "cost")


def guide_paragraphs(token):
    """{'when': text, 'stay': text, 'around': text, 'cost': text} from hub_copy."""
    written = hub_copy.intro(token) or ""
    paragraphs = [" ".join(part.split()) for part in written.split("\n\n") if part.strip()]
    order = (CITY_GUIDES.get(token or "") or {}).get("sections") or DEFAULT_SECTIONS
    return {name: text for name, text in zip(order, paragraphs)}


def first_sentence(text, limit=60):
    """(lead, rest) when the opening sentence is short enough to be a heading."""
    match = re.match(r"\s*(.+?[.!?])\s+(.*)$", text or "", re.S)
    if not match:
        return "", text or ""
    lead = match.group(1).strip()
    if len(lead) > limit:
        return "", text
    return lead.rstrip("."), match.group(2).strip()


def guide(token):
    """Everything a city guide needs that is not a trip list."""
    profile = trip_seo.city_profile(token)
    data = CITY_GUIDES.get(token or "") or {}
    return {
        "token": token,
        "display": profile["display"],
        "country": profile["country"],
        "photo": city_photo(token),
        "card_photo": city_card_photo(token),
        "climate": climate(token),
        "best_months": best_months(token),
        "when_title": data.get("when_title") or "",
        "airports": tuple(data.get("airports") or ()),
        "paragraphs": guide_paragraphs(token),
        "district_photos": dict(data.get("district_photos") or {}),
        "access": trip_seo.city_access(token),
    }


# ---- Topic tags ------------------------------------------------------------

# (key, label). Order is the chip order on the index.
TAGS = (
    ("walkable", "Walkable"),
    ("pool", "Pool"),
    ("beach", "Beach"),
    ("luxury", "Luxury"),
    ("budget", "Budget"),
    ("romantic", "Romantic"),
    ("pets", "Pet-friendly"),
    ("two-bedrooms", "Two bedrooms"),
    ("nature", "Nature"),
)
TAG_CHIP_LABELS = {
    "two-bedrooms": "2 bedrooms",
}
TAG_LABELS = dict(TAGS)

_NO_PETS = re.compile(r"no pets|leave the dog|without pets|pet-friendly search, unmet|a no from|not pet", re.I)
_MONEY = re.compile(r"\d[\d,]*")


def _text(value):
    if isinstance(value, (list, tuple)):
        return " ".join(_text(item) for item in value)
    if isinstance(value, dict):
        return " ".join(_text(item) for item in value.values())
    return str(value or "")


def lodging_range(trip):
    """(low, high) nightly lodging in dollars from the trip's budget, or None."""
    budget = trip.get("budget") if isinstance(trip.get("budget"), dict) else {}
    text = str(budget.get("lodging_per_night") or "")
    if "$" not in text:
        return None
    values = [int(raw.replace(",", "")) for raw in _MONEY.findall(text.split("$", 1)[1])]
    if not values:
        return None
    if len(values) == 1:
        return values[0], values[0]
    return min(values), max(values)


# Request type each curated slug was written for. That is an attribute of the
# itinerary (its brief), not a word picked out of the display title.
_SLUG_TAGS = (
    (r"city-center-walkable", "walkable"),
    (r"with-private-pool|with-a-pool|spa-pool|private-pool|shared-[a-z-]*pools?$", "pool"),
    (r"near-the-beach|beach-hotels", "beach"),
    (r"luxury", "luxury"),
    (r"budget", "budget"),
    (r"quiet-romantic-getaway", "romantic"),
    (r"(?<!without-)pet-friendly", "pets"),
    (r"2-bedroom|two-bedroom", "two-bedrooms"),
    (r"mountain-or-nature-view|parks-and|day-trips|garden|-from-", "nature"),
)


def trip_tags(trip):
    """Tag keys from the trip's brief and its own fields, never its title.

    The brief is the request type in the curated slug. The fields are who
    the trip is for, its constraints, its hook, and its nightly budget.
    """
    slug = str(trip.get("slug") or "")
    who = _text(trip.get("who"))
    constraints = _text(trip.get("constraints"))
    hook = _text(trip.get("hook"))
    plan = " ".join((constraints, hook))
    found = set()
    for pattern, key in _SLUG_TAGS:
        if re.search(pattern, slug):
            found.add(key)

    def has(pattern, text=plan):
        return re.search(pattern, text, re.I) is not None

    if has(r"walkable|on foot|no car"):
        found.add("walkable")
    # No "family" tag: a kitchen is not a family signal, and the index no
    # longer has a Family chip. Who the trip is for stays in its own copy.
    if has(r"\bpools?\b") and not has(r"no (private )?pool"):
        found.add("pool")
    if has(r"beach") and not has(r"no beach|not a beach|beach is not"):
        found.add("beach")
    span = lodging_range(trip)
    if span and span[0] >= 400:
        found.add("luxury")
    if has(r"under \$(1\d\d|200)\b") or (span and span[1] <= 220):
        found.add("budget")
    if has(r"romantic|honeymoon", who + " " + plan):
        found.add("romantic")
    if (has(r"\bdogs?\b|\bpets?\b", who + " " + plan)) and not _NO_PETS.search(who + " " + plan):
        found.add("pets")
    if has(r"two bedrooms|two-bedroom|2-bedroom"):
        found.add("two-bedrooms")
    if has(r"\bparks?\b|forest|dunes|mountain view|nature|garden"):
        found.add("nature")
    if "pets" in found and _NO_PETS.search(who + " " + plan + " " + slug.replace("-", " ")):
        found.discard("pets")
    return [key for key, _label in TAGS if key in found]


def tag_counts(trips):
    counts = {key: 0 for key, _label in TAGS}
    for trip in trips:
        for key in trip_tags(trip):
            counts[key] = counts.get(key, 0) + 1
    return counts

