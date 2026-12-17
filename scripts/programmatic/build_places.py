"""Build the place pages (/places/<slug>) from the verified /best-places and /between pages.

Run from the repo root after scripts/programmatic/build.py:

    env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_places.py [--limit 600]

Places come only from verified list and route pages and reuse the coordinates those pages
were geocoded to at build time; nothing is geocoded here. A place is every list place, route
stop and route endpoint, merged across pages (same OpenStreetMap object, or the same name
within 30 km). Places that at least two pages mention are kept, most-mentioned first, up to --limit.

Getting there is computed here, never on the web server:
- nearest airports with scheduled service, from OurAirports (public domain data);
- road times from those airports and from nearby route towns, from the public OSRM demo
  server's table service (one gentle, cached request per place).

Writes content/programmatic/places/<slug>.json (the folder is replaced); run page_dates.py after. Options: --offline (cache only), --cache DIR (default
$TA_PG_CACHE or scripts/programmatic/cache, which git ignores).
"""
import argparse, csv, io, json, math, os, re, shutil, sys, time, unicodedata, urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, REPO)
import programmatic  # noqa: E402

OUT = os.path.join(REPO, 'content', 'programmatic', 'places')
UA = 'TripAssembler-content-build/1.0 (+https://www.tripassembler.com/contact)'
AIRPORTS_URL = 'https://davidmegginson.github.io/ourairports-data/airports.csv'
OSRM_TABLE = 'https://router.project-osrm.org/table/v1/driving/'
OSRM_GAP = 1.1
MERGE_KM = 30.0
AIRPORT_KM = 250.0
TOWN_MIN_KM, TOWN_MAX_KM = 15.0, 200.0
MAX_AIRPORTS, MAX_TOWNS = 3, 3


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def km_between(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


def osm_key(item):
    osm = item.get('osm') or {}
    return f"{osm.get('type')}:{osm.get('id')}" if osm.get('id') else None


class Cache:
    def __init__(self, folder, offline):
        self.folder, self.offline = folder, offline
        os.makedirs(folder, exist_ok=True)
        self.path = os.path.join(folder, 'places_osrm_table.json')
        self.table = json.load(open(self.path, encoding='utf-8')) if os.path.exists(self.path) else {}
        self.last = 0.0
        self.fetches = 0

    def save(self):
        tmp = self.path + '.tmp'
        json.dump(self.table, open(tmp, 'w', encoding='utf-8'), indent=0)
        os.replace(tmp, self.path)

    def get(self, url, binary=False):
        wait = self.last + OSRM_GAP - time.time()
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    self.last = time.time()
                    self.fetches += 1
                    body = resp.read()
                    return body if binary else json.loads(body.decode('utf-8'))
            except Exception as exc:  # noqa: BLE001 - retry politely, then give up
                self.last = time.time()
                print('  retry', attempt, exc, file=sys.stderr)
                time.sleep(10 * (attempt + 1))
        return None

    def airports(self):
        path = os.path.join(self.folder, 'ourairports-airports.csv')
        if not os.path.exists(path):
            if self.offline:
                return []
            body = self.get(AIRPORTS_URL, binary=True)
            if not body:
                return []
            open(path, 'wb').write(body)
        out = []
        with open(path, encoding='utf-8') as handle:
            for row in csv.DictReader(handle):
                if row.get('type') not in ('large_airport', 'medium_airport'):
                    continue
                if row.get('scheduled_service') != 'yes' or not (row.get('iata_code') or '').strip():
                    continue
                try:
                    lat, lon = float(row['latitude_deg']), float(row['longitude_deg'])
                except (TypeError, ValueError):
                    continue
                out.append({'iata': row['iata_code'].strip(), 'name': row['name'].strip(),
                            'size': 'large' if row['type'] == 'large_airport' else 'medium',
                            'lat': round(lat, 5), 'lon': round(lon, 5)})
        return out

    def table_to(self, place, sources):
        """Road duration/distance from each source to the place: [(seconds, meters) or None]."""
        coords = ';'.join(f"{s['lon']:.5f},{s['lat']:.5f}" for s in sources)
        coords += f";{place['lon']:.5f},{place['lat']:.5f}"
        n = len(sources)
        query = f"?sources={';'.join(str(i) for i in range(n))}&destinations={n}&annotations=duration,distance"
        key = coords + query
        if key not in self.table:
            if self.offline:
                return [None] * n, None
            data = self.get(OSRM_TABLE + coords + query)
            if data is None:
                return [None] * n, None
            self.table[key] = {'fetched_at': now(), 'response': data}
            if self.fetches % 20 == 0:
                self.save()
        entry = self.table[key]
        data = entry['response'] or {}
        if data.get('code') != 'Ok':
            return [None] * n, entry['fetched_at']
        out = []
        for i in range(n):
            dur = (data.get('durations') or [[None]] * n)[i][0]
            dist = (data.get('distances') or [[None]] * n)[i][0]
            out.append((round(dur), round(dist)) if dur is not None and dist is not None and dur > 0 else None)
        return out, entry['fetched_at']


def collect():
    """Every place mentioned on a verified page, merged across pages."""
    groups = []  # each: {'keys': set, 'items': [(page, item, role)]}
    by_key = {}
    for page in programmatic.pages():
        if page['kind'] == 'best-places':
            items = [(p, 'list') for p in page.get('places') or []]
        else:
            items = [(s, 'stop') for s in page.get('stops') or []]
            items += [(page.get('start') or {}, 'start'), (page.get('end') or {}, 'end')]
        for item, role in items:
            if not isinstance(item.get('lat'), (int, float)) or not isinstance(item.get('lon'), (int, float)):
                continue
            key = osm_key(item)
            group = by_key.get(key) if key else None
            if group is None:
                name = programmatic.slugify(item.get('name'))
                for g in groups:
                    if g['slug'] == name and km_between(g['at'], (item['lat'], item['lon'])) <= MERGE_KM:
                        group = g
                        break
            if group is None:
                group = {'keys': set(), 'items': [], 'slug': programmatic.slugify(item.get('name')),
                         'at': (item['lat'], item['lon'])}
                groups.append(group)
            if key:
                group['keys'].add(key)
                by_key[key] = group
            group['items'].append((page, item, role))
    return groups


GEOCODE_COUNTRY_ALIASES = {'Czechia': 'Czech Republic', 'Türkiye': 'Turkey'}


def geocode_country(item):
    """The country named at the end of the item's build-time Nominatim label, or None."""
    names = programmatic.countries()
    for part in reversed([x.strip() for x in (item.get('geocoded_as') or '').split(',')]):
        part = GEOCODE_COUNTRY_ALIASES.get(part, part)
        if part in names and part != 'Multi-country':
            return part
    return None


def place_country(items, lat, lon):
    """Country of a place, never the 'Multi-country' label of a regional list.

    A single-country best-places list that mentions the place wins (so Hong Kong stays
    Hong Kong, not the 'China' in its geocode). Otherwise the geocode of the chosen
    coordinates, then an endpoint's country code, then any geocode.
    """
    listed, chosen, codes, any_geo = Counter(), Counter(), Counter(), Counter()
    for page, item, _role in items:
        if page['kind'] == 'best-places' and page.get('country') and page['country'] != 'Multi-country':
            listed[page['country']] += 1
        geo = geocode_country(item)
        if geo:
            any_geo[geo] += 1
            if (round(item['lat'], 5), round(item['lon'], 5)) == (lat, lon):
                chosen[geo] += 1
        code = programmatic.country_for_code(item.get('country_code') or '')
        if code and code != 'Multi-country':
            codes[code] += 1
    for votes in (listed, chosen, codes, any_geo):
        if votes:
            return votes.most_common(1)[0][0]
    return ''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=600)
    ap.add_argument('--offline', action='store_true')
    ap.add_argument('--cache', default=os.environ.get('TA_PG_CACHE') or os.path.join(HERE, 'cache'))
    args = ap.parse_args()
    cache = Cache(args.cache, args.offline)
    airports = cache.airports()
    if not airports:
        sys.exit('no airport data; run online once to fill the cache')

    groups = collect()
    for g in groups:
        g['pages'] = []
        for page, _item, _role in g['items']:
            if page['path'] not in g['pages']:
                g['pages'].append(page['path'])
        g['name'] = Counter(i['name'] for _p, i, _r in g['items']).most_common(1)[0][0]
    groups.sort(key=lambda g: (-len(g['pages']), g['name'].lower()))
    # Only places at least two live pages mention; a single mention is too thin for its own page.
    chosen = [g for g in groups if len(g['pages']) >= programmatic.PLACE_MIN_MENTIONS][:args.limit]

    towns = {}
    for page in programmatic.pages('between'):
        for side in ('start', 'end'):
            end = page.get(side) or {}
            if isinstance(end.get('lat'), (int, float)):
                towns.setdefault(programmatic.slugify(end.get('name')), {'name': end['name'], 'lat': end['lat'], 'lon': end['lon']})

    used, places = set(), []
    for g in chosen:
        # Coordinates: the geocode most pages agree on (first list mention breaks ties).
        coords = Counter((round(i['lat'], 5), round(i['lon'], 5)) for _p, i, _r in g['items'])
        lat, lon = coords.most_common(1)[0][0]
        country = place_country(g['items'], lat, lon)
        areas = Counter(i.get('area') for _p, i, _r in g['items'] if i.get('area') and i.get('area') != g['name'])
        area = areas.most_common(1)[0][0] if areas else ''
        slug = programmatic.slugify(g['name'])
        if slug in used:
            slug = programmatic.slugify(f"{g['name']} {area or country}")
        n = 2
        base = slug
        while slug in used:
            slug, n = f"{base}-{n}", n + 1
        used.add(slug)
        mentions, seen = [], set()
        for page, item, role in g['items']:
            if page['path'] in seen:
                continue
            seen.add(page['path'])
            mentions.append({'path': page['path'], 'kind': page['kind'], 'h1': page['h1'], 'role': role, 'item': item.get('name'),
                             'why': (item.get('why') or '').strip(), 'best_season': (page.get('best_season') or '').strip()})
        here = {'lat': lat, 'lon': lon}
        near_airports = sorted(airports, key=lambda a: km_between((lat, lon), (a['lat'], a['lon'])))[:12]
        near_airports = [a for a in near_airports if km_between((lat, lon), (a['lat'], a['lon'])) <= AIRPORT_KM][:MAX_AIRPORTS]
        near_towns = sorted(
            (t for s, t in towns.items() if s != slug and TOWN_MIN_KM <= km_between((lat, lon), (t['lat'], t['lon'])) <= TOWN_MAX_KM),
            key=lambda t: km_between((lat, lon), (t['lat'], t['lon'])))[:MAX_TOWNS]
        sources = near_airports + near_towns
        routes, fetched_at = (cache.table_to(here, sources) if sources else ([], None))
        out_airports, out_towns = [], []
        for src, rt in zip(sources, routes):
            entry = {'name': src['name'], 'lat': src['lat'], 'lon': src['lon'],
                     'straight_km': round(km_between((lat, lon), (src['lat'], src['lon'])), 1)}
            if rt:
                entry['drive_s'], entry['drive_m'] = rt
            if 'iata' in src:
                entry.update({'iata': src['iata'], 'size': src['size']})
                out_airports.append(entry)
            elif rt:
                out_towns.append(entry)
        places.append({
            'kind': 'places', 'slug': slug, 'path': f'/places/{slug}', 'name': g['name'],
            'country': country, 'area': area, 'lat': lat, 'lon': lon,
            'osm': sorted(g['keys']), 'mentions': mentions,
            'airports': out_airports, 'towns': out_towns,
            'sources': {
                'coordinates': 'reused from the verified list and route pages (OpenStreetMap Nominatim, ODbL 1.0)',
                'airports': 'OurAirports (public domain): large and medium airports with scheduled service',
                'router': {'provider': 'OSRM (Project OSRM demo server)', 'endpoint': OSRM_TABLE, 'profile': 'driving',
                           'fetched_at': fetched_at, 'data': '© OpenStreetMap contributors',
                           'note': 'durations are routing estimates without traffic or breaks'},
            },
        })
    cache.save()

    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    for place in places:
        with open(os.path.join(OUT, place['slug'] + '.json'), 'w', encoding='utf-8') as handle:
            json.dump(place, handle, indent=1, ensure_ascii=False, sort_keys=True)
            handle.write('\n')
    built = programmatic.places(indexable_only=False)
    thin = [p for p in built if not programmatic.place_indexable(p)]
    print(f'places written: {len(places)} (merged from {len(groups)} mentioned places); '
          f'indexable {len(built) - len(thin)}, thin {len(thin)}; OSRM fetches {cache.fetches}')
    reasons = Counter(r for p in thin for r in programmatic.place_problems(p))
    print('thin reasons:', dict(reasons))

    sys.path.insert(0, HERE)
    import build_related
    build_related.main([])

if __name__ == '__main__':
    main()
