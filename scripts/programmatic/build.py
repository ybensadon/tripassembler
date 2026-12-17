"""Build the programmatic pages (/best-places/<slug>, /between/<slug>, /where-to-stay/<slug>) from topic files.

Daily batch: append topic blocks to a file in content/programmatic/topics/ (or add a new
*.txt file there), then run from the repo root:

    env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build.py

The script geocodes new or changed topics with OpenStreetMap Nominatim (1 request per
second at most, identifying User-Agent, cached), routes between pages with the public
OSRM demo server (gentle, cached), writes content/programmatic/{best-places,between,where-to-stay}/*.json,
writes content/programmatic/build-report.json and refreshes content/page_dates.json.
Unchanged topics are not fetched again. Nothing here runs on the web server.

Where-to-stay topics (key "where-to-stay-in-<location>-<criterion>") list areas the same way as
best-places topics; areas are geocoded inside the destination's bounding box. Their example hotels
("hotels: Name @ Area | ...") must already exist in a public content/trips/*.json trip with an
official link; anything else is dropped and counted in the report.

Options: --only KEY [KEY ...] rebuild just these topics; --offline never touch the network
(cache misses count as "no geocoder result"); --cache DIR (default $TA_PG_CACHE or
scripts/programmatic/cache, which git ignores); --force rebuild every topic from the cache.
"""
import argparse, hashlib, json, math, os, re, sys, time, unicodedata, urllib.parse, urllib.request
from datetime import datetime, timezone
from itertools import combinations

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))
DATA = os.path.join(REPO, 'content', 'programmatic')
TOPICS = os.path.join(DATA, 'topics')
TRIPS = os.path.join(REPO, 'content', 'trips')
STAY_PREFIX = 'where-to-stay-in-'
REPORT = os.path.join(DATA, 'build-report.json')
BUILD_VERSION = 2
UA = 'TripAssembler-content-build/1.0 (+https://www.tripassembler.com/contact)'
NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'
OSRM_URL = 'https://router.project-osrm.org/route/v1/driving/'
NOM_GAP, OSRM_GAP = 1.1, 1.5
MIN_PLACES = 4
MIN_STOPS = 4
MIN_AREAS = 4
MAX_STOPS = 6
MAX_DETOUR_SHARE = 0.25
MAX_DETOUR_FLOOR_M = 40000
NOMINATIM = {'provider': 'OpenStreetMap Nominatim', 'endpoint': NOMINATIM_URL,
             'license': 'ODbL 1.0, © OpenStreetMap contributors', 'policy': '1 request per second, identifying User-Agent, results cached'}
OSRM = {'provider': 'OSRM (Project OSRM demo server)', 'endpoint': OSRM_URL,
        'profile': 'driving', 'data': '© OpenStreetMap contributors', 'note': 'durations are routing estimates without traffic or breaks'}
MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

# criteria value -> (noun for "Why it fits ...", label used in questions, plan prefill).
# A topic can set "noun:" and "label:" itself, so a new criterion needs no code change.
CRIT = {
    'kids': ('families with kids', 'with kids', {'who': 'Family with kids', 'interests': 'kid-friendly sights'}),
    'hiking': ('hikers', 'for hiking', {'interests': 'hiking'}),
    'couples-romantic': ('couples', 'for couples', {'who': 'Couple', 'interests': 'romantic'}),
    'first-timers': ('a first visit', 'for first timers', {'interests': 'first visit, top sights'}),
    'beaches': ('a beach trip', 'for beaches', {'interests': 'beaches'}),
    'nature-scenic': ('nature lovers', 'for nature', {'interests': 'nature, scenery'}),
    'winter': ('a winter trip', 'in winter', {'when': 'Winter'}),
    'summer': ('a summer trip', 'in summer', {'when': 'Summer'}),
    'autumn': ('an autumn trip', 'in autumn', {'when': 'Autumn'}),
    'wildlife': ('a wildlife trip', 'for wildlife', {'interests': 'safari, wildlife'}),
    'budget': ('a budget trip', 'on a budget', {'budget': 'Budget', 'interests': 'backpacking'}),
    'food': ('food lovers', 'for food', {'interests': 'food'}),
    'general': ('a first look', '', {}),
    'nightlife': ('a night out', 'for nightlife', {'interests': 'nightlife'}),
    'solo': ('solo travelers', 'for solo travelers', {'who': 'Solo traveler'}),
    'water-sports': ('water sports', 'for water sports', {'interests': 'water sports, snorkeling, surfing'}),
    'digital-nomads': ('remote work', 'for digital nomads', {'interests': 'remote work, coworking, longer stays'}),
    'skiing': ('a ski trip', 'for skiing', {'when': 'Winter', 'interests': 'skiing'}),
    'off-the-beaten-path': ('a quieter trip', 'off the beaten path', {'interests': 'off the beaten path'}),
    'pets': ('a trip with your dog', 'with pets', {'interests': 'dog-friendly'}),
    'history-culture': ('history lovers', 'for history lovers', {'interests': 'history, culture'}),
    'adventure': ('an adventure trip', 'for adventure', {'interests': 'adventure sports'}),
    'wine': ('wine lovers', 'for wine lovers', {'interests': 'wine'}),
}
for _i, _m in enumerate(MONTHS):
    CRIT['month-' + _m.lower()] = (f'a {_m} trip', f'in {_m}', {'when': _m})


def crit_info(criteria):
    parts = [p for p in (criteria or 'general').split('+') if p]
    if len(parts) == 1:
        return CRIT.get(parts[0], (parts[0].replace('-', ' '), '', {}))
    nouns, labels, plan = [], [], {}
    for p in parts:
        n, l, pl = CRIT.get(p, (p.replace('-', ' '), '', {}))
        nouns.append(n); labels.append(l); plan.update(pl)
    return (nouns[0] + ' ' + labels[1] if labels[1:] else nouns[0], ' '.join(l for l in labels if l), plan)


def _cache_dir(arg):
    return arg or os.environ.get('TA_PG_CACHE') or os.path.join(HERE, 'cache')


class Net:
    def __init__(self, cache, offline):
        self.cache, self.offline = cache, offline
        os.makedirs(cache, exist_ok=True)
        self.nom = self._load('nominatim.json'); self.rt = self._load('osrm.json')
        self.last = {'nom': 0.0, 'osrm': 0.0}; self.fetches = {'nom': 0, 'osrm': 0}; self.dirty = 0; self.misses = 0

    def _load(self, name):
        p = os.path.join(self.cache, name)
        return json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}

    def save(self):
        for name, data in (('nominatim.json', self.nom), ('osrm.json', self.rt)):
            tmp = os.path.join(self.cache, name + '.tmp')
            json.dump(data, open(tmp, 'w', encoding='utf-8'), indent=0, ensure_ascii=False)
            os.replace(tmp, os.path.join(self.cache, name))
        self.dirty = 0

    def _get(self, url, kind, gap):
        wait = self.last[kind] + gap - time.time()
        if wait > 0: time.sleep(wait)
        req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en'})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=40) as resp:
                    self.last[kind] = time.time(); self.fetches[kind] += 1
                    return json.loads(resp.read().decode('utf-8'))
            except Exception as exc:  # noqa: BLE001 - retry politely, then give up
                self.last[kind] = time.time()
                code = getattr(exc, 'code', None)
                if code == 400: return {'code': 'InvalidQuery'}
                print('  retry', kind, attempt, exc, file=sys.stderr)
                time.sleep(10 * (attempt + 1))
        return None

    def nominatim(self, q, ccs):
        key = q + '|' + ','.join(ccs)
        if key not in self.nom:
            if self.offline: self.misses += 1; return {'fetched_at': None, 'results': []}
            params = {'q': q, 'format': 'jsonv2', 'addressdetails': 1, 'limit': 5,
                      'countrycodes': ','.join(ccs), 'accept-language': 'en'}
            data = self._get(NOMINATIM_URL + '?' + urllib.parse.urlencode(params), 'nom', NOM_GAP)
            if data is None: self.misses += 1; return {'fetched_at': None, 'results': []}  # not cached: retried next run
            self.nom[key] = {'fetched_at': now(), 'results': data or []}
            self.dirty += 1
            if self.dirty >= 25: self.save()
        return self.nom[key]

    def osrm(self, points, full=False):
        coords = ';'.join(f"{lon:.5f},{lat:.5f}" for lat, lon in points)
        opts = 'overview=simplified&geometries=geojson' if full else 'overview=false'
        key = coords + '|' + opts
        if key not in self.rt:
            if self.offline: self.misses += 1; return {'fetched_at': None, 'response': None}
            data = self._get(OSRM_URL + coords + '?' + opts, 'osrm', OSRM_GAP)
            if data is None: self.misses += 1; return {'fetched_at': None, 'response': None}
            self.rt[key] = {'fetched_at': now(), 'response': data}
            self.dirty += 1
            if self.dirty >= 25: self.save()
        return self.rt[key]


def now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def norm(text):
    text = unicodedata.normalize('NFKD', str(text)).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', ' ', text).strip()


def slugify(text):
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '-', text).strip('-')


GENERIC = set('the of and de del la le les el al national park lake lakes river valley island islands falls waterfall waterfalls gorge mount mountain beach bay city provincial reserve game forest conservation area marine natural group atoll pass temple castle cave sanctuary'.split())
OK_CLASSES = {'place', 'boundary', 'natural', 'tourism', 'leisure', 'historic', 'waterway', 'landuse', 'mountain_pass', 'water'}


def plausible(res, ccs, bbox, terms):
    cc = (res.get('address') or {}).get('country_code', '')
    if cc not in ccs: return 'country %s not in %s' % (cc, ccs)
    cls, typ = res.get('category') or res.get('class'), res.get('type')
    if cls not in OK_CLASSES and not (cls == 'amenity' and typ in ('place_of_worship', 'monastery')) \
            and not (cls == 'man_made' and typ in ('bridge', 'tower', 'reservoir_covered')) \
            and not (cls == 'building' and typ in ('church', 'cathedral', 'mosque', 'temple', 'castle', 'palace')) \
            and not (cls == 'aerialway' and typ in ('station',)) and not (cls == 'railway' and typ == 'funicular') \
            and not (cls == 'highway' and typ in ('mountain_pass',)):
        return 'not a place (%s=%s)' % (cls, typ)
    lat, lon = float(res['lat']), float(res['lon'])
    if bbox:
        s, n, w, e = bbox
        if not (s - 0.05 <= lat <= n + 0.05): return 'outside region bbox'
        if (e - w) < 180 and not (w - 0.05 <= lon <= e + 0.05): return 'outside region bbox'
    hay = norm(res.get('display_name', '')) + ' ' + norm(res.get('name', ''))
    squashed = hay.replace(' ', '')
    if terms and not any(t in hay.split() or t in hay or t in squashed for t in terms):
        return 'name mismatch: ' + res.get('display_name', '')[:60]
    return ''


def terms_for(*names):
    out = []
    for name in names:
        for t in norm(name).split():
            if len(t) >= 4 and t not in GENERIC: out.append(t)
    return out


def geocode(net, label, geo, ccs, bbox, country_name):
    tried, last = [], 'no geocoder result'
    qs = ([geo] if geo == label else [geo, label])
    if country_name and country_name != 'Multi-country': qs.append(geo + ', ' + country_name)
    for q in qs:
        if q in tried: continue
        tried.append(q)
        got = net.nominatim(q, ccs)
        for res in got['results'] or []:
            why = plausible(res, ccs, bbox, terms_for(label, geo))
            if not why:
                addr = res.get('address') or {}
                area = addr.get('state') or addr.get('region') or addr.get('county') or addr.get('province') or ''
                return {'lat': round(float(res['lat']), 5), 'lon': round(float(res['lon']), 5),
                        'osm_type': res.get('osm_type'), 'osm_id': res.get('osm_id'),
                        'osm_class': res.get('category'), 'osm_kind': res.get('type'),
                        'display_name': res.get('display_name'), 'country_code': addr.get('country_code'),
                        'area': area, 'query': q, 'fetched_at': got['fetched_at']}, ''
            last = why
    return None, last


def hav(a, b):
    r = 6371.0
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


# ---- topic files ----

def parse_topics(folder=TOPICS):
    pages, seen = [], set()
    for name in sorted(os.listdir(folder)):
        if not name.endswith('.txt'): continue
        cur, raw = None, []
        for line_no, line in enumerate(open(os.path.join(folder, name), encoding='utf-8'), start=1):
            line = line.rstrip('\n')
            if line.startswith('#') and cur is None: continue
            if line.startswith('== '):
                if cur: cur['_raw'] = '\n'.join(raw).strip(); pages.append(cur)
                key = line[3:].strip()
                if key in seen: raise SystemExit(f'{name}:{line_no}: duplicate topic {key}')
                seen.add(key)
                cur, raw = {'key': key, 'items': [], '_file': name}, [line]
                continue
            if cur is None or not line.strip(): continue
            raw.append(line)
            if line.startswith('- '):
                if ' :: ' not in line: raise SystemExit(f'{name}:{line_no}: item needs "Name :: why"')
                body, why = line[2:].split(' :: ', 1)
                m = re.match(r'^(.*?)\s*\{(.*)\}\s*$', body)
                nm, geo = (m.group(1).strip(), m.group(2).strip()) if m else (body.strip(), body.strip())
                cur['items'].append({'name': nm, 'geo': geo, 'why': why.strip()})
            else:
                if ':' not in line: raise SystemExit(f'{name}:{line_no}: expected "field: value"')
                k, v = line.split(':', 1)
                cur[k.strip()] = v.strip()
        if cur: cur['_raw'] = '\n'.join(raw).strip(); pages.append(cur)
    for p in pages:
        if p['key'].startswith(STAY_PREFIX):
            p['template'] = 'where-to-stay'
        else:
            p['template'] = 'between' if p['key'].endswith('-road-trip') else 'best-places'
        need = ['query', 'country', 'h1', 'cc', 'season', 'intro'] + (['a', 'b'] if p['template'] == 'between' else ['destination', 'criteria'])
        miss = [f for f in need if not p.get(f)]
        if miss: raise SystemExit(f"{p['_file']}: topic {p['key']} is missing {', '.join(miss)}")
    return pages


def source_hash(topic, extra=''):
    return hashlib.sha256((str(BUILD_VERSION) + '\n' + topic['_raw'] + extra).encode('utf-8')).hexdigest()[:16]


def endpoint(text):
    m = re.match(r'^(.*?)\s*\{(.*)\}\s*$', text)
    return (m.group(1).strip(), m.group(2).strip()) if m else (text.strip(), text.strip())


# ---- geocode + route ----

def verify_best_places(net, t):
    ccs = t['cc'].split(',')
    region_q = t.get('region') or t['country']
    if region_q == 'Multi-country': region_q = ''
    box = None
    if region_q:
        got = net.nominatim(region_q, ccs)
        for res in got['results'] or []:
            if (res.get('address') or {}).get('country_code') in ccs and res.get('boundingbox'):
                box = [float(x) for x in res['boundingbox']]; break
    places, rejected = [], []
    for item in t['items']:
        g, why = geocode(net, item['name'], item['geo'], ccs, box, t['country'])
        if g: places.append(dict(item, **g))
        else: rejected.append({'name': item['name'], 'reason': why})
    # Two names that geocode to the same OSM object count once.
    seen, uniq = set(), []
    for p in places:
        k = (p['osm_type'], p['osm_id'])
        if k in seen: rejected.append({'name': p['name'], 'reason': 'same OpenStreetMap place as an earlier item'}); continue
        seen.add(k); uniq.append(p)
    return {'template': 'best-places', 'places': uniq, 'rejected': rejected, 'region_bbox': box, 'region_query': region_q}


def verify_between(net, t):
    ccs = t['cc'].split(',')
    ends, reasons = [], []
    for side in ('a', 'b'):
        label, geo = endpoint(t[side])
        g, why = geocode(net, label, geo, ccs, None, t['country'])
        if not g: reasons.append('endpoint %s not geocoded (%s)' % (label, why))
        ends.append(dict({'name': label, 'geo': geo}, **(g or {})))
    stops, rejected, route = [], [], None
    if not reasons:
        A, B = (ends[0]['lat'], ends[0]['lon']), (ends[1]['lat'], ends[1]['lon'])
        direct = net.osrm([A, B])['response']
        if not direct or direct.get('code') != 'Ok':
            reasons.append('no road route between the endpoints')
        else:
            d0 = direct['routes'][0]['distance']; t0 = direct['routes'][0]['duration']
            limit = max(MAX_DETOUR_SHARE * d0, MAX_DETOUR_FLOOR_M)
            for item in t['items']:
                g, why = geocode(net, item['name'], item['geo'], ccs, None, t['country'])
                if not g: rejected.append({'name': item['name'], 'reason': why}); continue
                S = (g['lat'], g['lon'])
                via = net.osrm([A, S, B])['response']
                if not via or via.get('code') != 'Ok':
                    rejected.append({'name': item['name'], 'reason': 'no road route via this stop'}); continue
                extra = via['routes'][0]['distance'] - d0
                if extra > limit:
                    rejected.append({'name': item['name'], 'reason': 'detour %d km off the A-to-B route (limit %d km)' % (extra / 1000, limit / 1000)}); continue
                kx = math.cos(math.radians((A[0] + B[0]) / 2))
                ax, ay, bx, by, sx, sy = A[1] * kx, A[0], B[1] * kx, B[0], S[1] * kx, S[0]
                tt = ((sx - ax) * (bx - ax) + (sy - ay) * (by - ay)) / (((bx - ax) ** 2 + (by - ay) ** 2) or 1)
                stops.append(dict(item, **g, detour_m=round(max(extra, 0)), t=round(tt, 4)))
            stops.sort(key=lambda x: x['t'])
            stops = stops[:MAX_STOPS]
            pts = [A] + [(x['lat'], x['lon']) for x in stops] + [B]
            full = net.osrm(pts, full=True)
            resp = full['response']
            if not resp or resp.get('code') != 'Ok':
                reasons.append('route via the stops failed')
            else:
                r0 = resp['routes'][0]
                names = [ends[0]['name']] + [x['name'] for x in stops] + [ends[1]['name']]
                leg_out = []
                for i, leg in enumerate(r0['legs']):
                    if leg.get('distance') is None or leg.get('duration') is None:
                        reasons.append('missing leg %d' % (i + 1)); continue
                    leg_out.append({'from': names[i], 'to': names[i + 1], 'distance_m': round(leg['distance']), 'duration_s': round(leg['duration'])})
                if len(leg_out) != len(names) - 1: reasons.append('missing route legs')
                geom = [[round(c[0], 4), round(c[1], 4)] for c in r0['geometry']['coordinates']]
                route = {'legs': leg_out, 'distance_m': round(r0['distance']), 'duration_s': round(r0['duration']),
                         'direct_distance_m': round(d0), 'direct_duration_s': round(t0), 'geometry': geom,
                         'fetched_at': full['fetched_at']}
    return {'template': 'between', 'ends': ends, 'stops': stops, 'rejected': rejected, 'route': route, 'reasons': reasons}


def verify_stay(net, t):
    """Areas for a where-to-stay page: geocoded like best-places items, inside the destination's box."""
    v = verify_best_places(net, dict(t, region=t.get('region') or t['destination']))
    v['template'] = 'where-to-stay'
    return v


# ---- example hotels for where-to-stay pages (existing TripAssembler trip data only) ----

def load_trip_hotels(folder=TRIPS):
    """{normalised hotel name: [(trip, hotel)]} from public curated trips."""
    hidden = set()
    for name, key in (('private.json', 'private'), ('gone.json', 'gone')):
        try:
            hidden |= set(json.load(open(os.path.join(REPO, 'content', name), encoding='utf-8')).get(key) or [])
        except (OSError, ValueError):
            pass
    out = {}
    if not os.path.isdir(folder):
        return out
    for name in sorted(os.listdir(folder)):
        if not name.endswith('.json'):
            continue
        try:
            trip = json.load(open(os.path.join(folder, name), encoding='utf-8'))
        except ValueError:
            continue
        slug = trip.get('slug') or name[:-5]
        if slug in hidden:
            continue
        trip['slug'] = slug
        for hotel in trip.get('hotels') or []:
            if hotel.get('name'):
                out.setdefault(norm(hotel['name']), []).append((trip, hotel))
    return out


def stay_hotels(t, index):
    """Hotels named in the topic that exist in TripAssembler trip data for this destination with an official link."""
    kept, rejected, seen = [], [], set()
    dest = norm(t['destination'])
    for raw in [x.strip() for x in (t.get('hotels') or '').split(' | ') if x.strip()]:
        name, _sep, at = raw.partition(' @ ')
        name, at = name.strip(), at.strip()
        found, why = None, 'not in any public TripAssembler trip'
        for trip, hotel in index.get(norm(name), []):
            where = norm(trip.get('location') or '') + ' ' + norm(hotel.get('area') or '')
            if dest not in where:
                why = 'trip is for another destination'
                continue
            url = str(hotel.get('url') or '')
            if hotel.get('url_kind') != 'official' or not url.startswith('https://'):
                why = 'no official hotel link in the trip data'
                continue
            found = (trip, hotel)
            break
        if not found or norm(name) in seen:
            rejected.append({'name': name, 'reason': why if not found else 'listed twice'})
            continue
        seen.add(norm(name))
        trip, hotel = found
        kept.append({'name': hotel['name'], 'trip_area': hotel.get('area') or '', 'url': hotel['url'], 'area': at,
                     'source': {'trip': trip['slug'], 'title': trip.get('title') or trip['slug'],
                                'path': '/pages/' + trip['slug'] + '.html'}})
    return kept, rejected


# ---- page JSON ----

def km(m): return round(m / 1000)
def mi(m): return round(m / 1609.344)
def dist_text(m): return f"{km(m):,} km ({mi(m):,} mi)"
def dur_text(s):
    mins = int(round(s / 60.0 / 5.0) * 5) or 5
    h, m = divmod(mins, 60)
    if h and m: return f"{h} h {m:02d} min"
    if h: return f"{h} h"
    return f"{m} min"


def series(names):
    names = list(names)
    if len(names) <= 1: return ''.join(names)
    return ', '.join(names[:-1]) + ' and ' + names[-1]


def sentence_case(h1, proper):
    words = h1.split(' ')
    keep = {w.lower(): w for name in proper + MONTHS for w in name.split() if w}
    s = ' '.join(keep.get(w.lower(), w.lower()) for w in words)
    return s[0].upper() + s[1:]


def _programmatic():
    sys.path.insert(0, REPO)
    import programmatic
    return programmatic


def trim_desc(parts, limit=155):
    """Join complete-sentence parts that fit. A part that would overflow is dropped whole."""
    text = ''
    for part in parts:
        cand = (text + ' ' + part).strip()
        if len(cand) > limit or not cand.endswith(('.', '!', '?')):
            break
        text = cand
    if text:
        return text
    return _programmatic().fit_meta(parts, limit)


def trim_meta(text, limit=155):
    """Keep text only when it is already a finished sentence within the limit.

    A description that is too long is cut back to the last sentence that fits.
    It is never chopped on a word boundary mid-sentence.
    """
    prog = _programmatic()
    text = ' '.join((text or '').split())
    if prog.meta_is_complete(text, limit):
        return text
    sentences = re.findall(r'.*?[.!?](?:\s|$)', text)
    kept = ''
    for sentence in sentences:
        cand = (kept + ' ' + sentence).strip()
        if prog.meta_is_complete(cand, limit):
            kept = cand
        else:
            break
    return kept


def fit_title(h1):
    """Original heading. Append the brand only when the full title still fits in 60 characters."""
    return _programmatic().fit_document_title(h1)


def _article(h1):
    sys.path.insert(0, REPO)
    import programmatic
    return programmatic.with_article_text(h1)


def _redirect_blocklist():
    path = os.path.join(DATA, 'redirects.json')
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle) or {}
    except (OSError, ValueError):
        return set()
    return {str(key) for key in data if str(key).startswith('/')}


def lead(why):
    first = why.split(' ', 1)[0]
    return why[0].lower() + why[1:] if first in ('A', 'An', 'The') else why


def article(word):
    return 'an' if word[:1].lower() in 'aeiou' else 'a'


def latest(*stamps):
    vals = [s for s in stamps if s]
    return max(vals) if vals else None


def fix_months(text):
    for m in MONTHS:
        text = re.sub(r'\b' + m.lower() + r'\b', m, text)
    return text


def page_best_places(t, v):
    places = v['places']
    slug = t['key'].replace('best-places-to-visit-in-', '')
    dest = t['destination']; country = t['country']
    noun, label_fallback, plan = crit_info(t['criteria'])
    noun = t.get('noun') or noun
    h1 = _article(t['h1'])
    tail = re.split(re.escape(dest), h1, flags=re.I)[-1].strip() if re.search(re.escape(dest), h1, flags=re.I) else ''
    label = t.get('label') or (fix_months(tail.lower()) if tail else label_fallback)
    proper = [dest, country, t.get('region') or '']
    where = dest if dest == country or not country or country == 'Multi-country' else f"{dest}, {country}"
    plan = dict(plan, where=where)
    out_places = []
    for i, p in enumerate(places, start=1):
        out_places.append({'rank': i, 'name': p['name'], 'why': p['why'], 'lat': p['lat'], 'lon': p['lon'],
                           'area': p['area'] if p['area'] and p['area'] != p['name'] else '',
                           'osm': {'type': p['osm_type'], 'id': p['osm_id'], 'class': p['osm_class'], 'kind': p['osm_kind']},
                           'geocoded_as': p['display_name']})
    for p in out_places:  # Nominatim's admin label is sometimes the wrong governorate.
        if p['name'] in ('Abydos', 'Dendera') and p['area'] == 'New Valley': p['area'] = ''
    names = [p['name'] for p in out_places]
    reasons = []
    if len(out_places) < MIN_PLACES:
        reasons.append(f"only {len(out_places)} places matched by the geocoder (minimum {MIN_PLACES})")
    status = 'unverified' if reasons else 'verified'
    q1 = sentence_case(h1, proper)
    if q1.lower().startswith('best'): q1 = 'What are the ' + q1[0].lower() + q1[1:]
    faqs = []
    if names:
        faqs.append({'question': q1 + '?', 'answer': f"Our list ranks {len(names)} places: {series(names)}. {names[0]} comes first: {lead(out_places[0]['why'])}"})
    phrase = (dest + ' ' + label).strip()
    used = {faqs[0]['question'].lower()} if faqs else set()
    for sq in t.get('also_list', []):
        q = sentence_case(sq, proper + names)
        if q.lower().startswith('best'): q = 'What are the ' + q[0].lower() + q[1:]
        if (q + '?').lower() in used: continue
        towns = [p['name'] for p in out_places if p['osm']['class'] in ('place', 'boundary')]
        what = label.replace('for ', '') if label else 'a trip'
        faqs.append({'question': q + '?', 'answer': f"For {what}, start with {series(towns[:5] or names[:5])}. Each one is on the map above with a note on why it fits."})
        used.add((q + '?').lower())
    faqs.append({'question': f"When is the best time to visit {phrase}?" if not label.startswith('in ') else f"What is {dest} like {label}?", 'answer': t['season']})
    if len(out_places) >= 2:
        pairs = [(hav((x['lat'], x['lon']), (y['lat'], y['lon'])), x['name'], y['name']) for x, y in combinations(out_places, 2)]
        far = max(pairs); near = min(pairs)
        faqs.append({'question': f"How far apart are these places in {dest}?",
                     'answer': f"As the crow flies, the places on this list are at most {round(far[0]):,} km ({round(far[0] / 1.609344):,} mi) apart, between {far[1]} and {far[2]}. {near[1]} and {near[2]} are the closest pair, about {max(1, round(near[0])):,} km apart, so they fit well on the same day or two."})
    faqs.append({'question': f"Can TripAssembler plan a trip to {phrase}?",
                 'answer': f"Yes. Tell us where you are starting from, how many nights you have and one must-have, and our AI builds a fresh, custom {dest} plan made for {noun}, with places to stay and each day laid out."})
    title = fit_title(h1)
    desc = _programmatic().compose_list_meta('best-places', h1, names)
    stamps = [p.get('fetched_at') for p in places]
    return slug, {
        'kind': 'best-places', 'slug': slug, 'path': f"/best-places/{slug}", 'suggested_page': t['key'],
        'primary_query': t['query'], 'supporting_queries': t.get('also_list', []), 'query_source': t.get('source', 'autocomplete'),
        'selection_tier': t.get('tier', ''), 'title': title, 'h1': h1, 'meta_description': desc,
        'intro': t['intro'], 'best_season': t['season'], 'destination': dest, 'country': country,
        'region': t.get('area', ''), 'country_codes': t['cc'].split(','), 'criterion': t['criteria'],
        'criterion_label': label, 'criterion_noun': noun, 'plan': plan, 'places': out_places,
        'rejected_candidates': v['rejected'], 'faqs': faqs[:6], 'source_hash': source_hash(t),
        'verification': {'status': status, 'reasons': reasons, 'min_places': MIN_PLACES, 'place_count': len(out_places),
                         'checks': ['geocoder result in an allowed country code', 'inside the region bounding box from the geocoder',
                                    'result is a place, park or natural feature', 'result name matches the candidate'],
                         'region_query': v['region_query'], 'region_bbox': v['region_bbox'],
                         'geocoder': dict(NOMINATIM, fetched_at=latest(*stamps))},
    }


def page_between(t, v):
    ends = v['ends']; stops = v['stops']; route = dict(v['route']) if v['route'] else None
    route_fetched = route.pop('fetched_at', None) if route else None
    A = ends[0]['name'].split(' (')[0]; B = ends[1]['name'].split(' (')[0]
    x, y = t['key'][:-len('-road-trip')].split('-to-', 1)
    sa, sb = slugify(A), slugify(B)
    slug = f"{x}-and-{y}"
    if sa.startswith(y) or sb.startswith(x): slug = f"{y}-and-{x}"
    h1 = _article(t['h1'])
    reasons = list(v['reasons'])
    if len(stops) < MIN_STOPS:
        reasons.append(f"only {len(stops)} stops matched near the route (minimum {MIN_STOPS})")
    if route is None and not any('route' in r for r in reasons):
        reasons.append('no route legs')
    status = 'unverified' if reasons else 'verified'
    out_stops = [{'order': i, 'name': p['name'], 'why': p['why'], 'lat': p['lat'], 'lon': p['lon'],
                  'area': '' if (p['name'] in ('Abydos', 'Dendera') and p['area'] == 'New Valley') else (p['area'] if p['area'] and p['area'] != p['name'] else ''),
                  'detour_m': p['detour_m'],
                  'osm': {'type': p['osm_type'], 'id': p['osm_id'], 'class': p['osm_class'], 'kind': p['osm_kind']},
                  'geocoded_as': p['display_name']} for i, p in enumerate(stops, start=1)]

    def end_obj(e, short):
        return {'name': short, 'label': e['name'], 'lat': e.get('lat'), 'lon': e.get('lon'), 'geocoded_as': e.get('display_name'),
                'country_code': e.get('country_code'), 'osm': {'type': e.get('osm_type'), 'id': e.get('osm_id')}}
    names = [p['name'] for p in out_stops]
    faqs = []
    hl = h1.lower()
    if hl.startswith(('things to see', 'what to see')):
        q1 = f"What is there to see between {A} and {B}?"
    elif 'between' in hl:
        q1 = f"What are the best stops between {A} and {B}?"
    else:
        q1 = f"Where should I stop on the drive from {A} to {B}?"
    if names:
        faqs.append({'question': q1, 'answer': f"In order from {A}, good stops are {series(names)}. {names[0]} comes first: {lead(out_stops[0]['why'])}"})
    if route:
        faqs.append({'question': f"How long is the drive from {A} to {B}?",
                     'answer': f"The most direct road route is about {dist_text(route['direct_distance_m'])}, roughly {dur_text(route['direct_duration_s'])} of driving without traffic or breaks. With every stop on this page it becomes about {dist_text(route['distance_m'])} and {dur_text(route['duration_s'])} of driving."})
        cum, half, best = 0, route['distance_m'] / 2.0, None
        for leg in route['legs'][:-1]:
            cum += leg['distance_m']
            cand = (abs(cum - half), leg['to'], cum)
            if best is None or cand < best: best = cand
        if best:
            faqs.append({'question': f"What is halfway between {A} and {B}?",
                         'answer': f"On this route, {best[1]} is the stop closest to halfway, about {dist_text(best[2])} from {A} by road."})
    used = {f['question'].lower() for f in faqs}
    for sq in t.get('also_list', []):
        low = sq.lower()
        if not (slugify(A).split('-')[0] in slugify(low) and slugify(B).split('-')[0] in slugify(low)): continue
        if 'road trip' in low:
            q = f"How do I plan {article(A)} {A} to {B} road trip?"
            ans = f"Pick two or three of the stops above, then use the form to add your dates and one must-have. Our AI turns the route from {A} to {B} into a fresh, custom day-by-day plan with places to stay."
        elif 'see' in low or 'stop' in low or 'visit' in low:
            q = f"What is there to see between {A} and {B}?"
            ans = ' '.join(f"{p['name']}: {p['why']}" for p in out_stops[:3])
        elif 'route' in low:
            q = f"What is the route from {A} to {B}?"
            ans = f"The route on this page runs {A}, {', '.join(names)}, then {B}, about {dist_text(route['distance_m'])} in total." if route else ''
        else:
            q, ans = None, ''
        if q and ans and q.lower() not in used:
            faqs.append({'question': q, 'answer': ans}); used.add(q.lower())
    faqs.append({'question': f"When is the best time to drive from {A} to {B}?", 'answer': t['season']})
    if not any('plan' in f['question'].lower() for f in faqs):
        faqs.append({'question': f"Can TripAssembler plan my {A} to {B} road trip?",
                     'answer': f"Yes. Start from {A}, set {B} as the destination, and our AI builds a fresh, custom road trip plan with stops, places to stay and each day laid out."})
    title = fit_title(h1)
    desc = _programmatic().compose_list_meta(
        'between', h1, names, distance_m=route['distance_m'] if route else None)
    plan = {'origin': A, 'where': B, 'travel_mode': 'drive',
            'interests': ('Road trip with stops: ' + ', '.join(names[:4])) if names else 'Road trip'}
    stamps = [p.get('fetched_at') for p in stops] + [e.get('fetched_at') for e in ends]
    return slug, {
        'kind': 'between', 'slug': slug, 'path': f"/between/{slug}", 'suggested_page': t['key'],
        'primary_query': t['query'], 'supporting_queries': t.get('also_list', []), 'query_source': t.get('source', 'autocomplete'),
        'selection_tier': t.get('tier', ''), 'title': title, 'h1': h1, 'meta_description': desc, 'intro': t['intro'],
        'best_season': t['season'], 'country': t['country'], 'country_codes': t['cc'].split(','),
        'start': end_obj(ends[0], A), 'end': end_obj(ends[1], B), 'plan': plan, 'stops': out_stops,
        'route': route, 'rejected_candidates': v['rejected'], 'faqs': faqs[:6], 'source_hash': source_hash(t),
        'verification': {'status': status, 'reasons': reasons, 'min_stops': MIN_STOPS, 'stop_count': len(out_stops),
                         'checks': ['endpoints and stops geocoded inside the route countries', 'result is a place, park or natural feature',
                                    'result name matches the candidate', 'road detour via the stop at most 25% of the direct route or 40 km',
                                    'every leg has a routed distance and duration'],
                         'geocoder': dict(NOMINATIM, fetched_at=latest(*stamps)),
                         'router': dict(OSRM, fetched_at=route_fetched)},
    }


def page_stay(t, v, hotels, hotel_rejected):
    places = v['places']
    slug = t['key'][len(STAY_PREFIX):]
    dest = t['destination']; country = t['country']
    noun, label, plan = crit_info(t['criteria'])
    noun = t.get('noun') or noun
    label = t.get('label') or label
    h1 = _article(t['h1'])
    where = dest if dest == country or not country or country == 'Multi-country' else f"{dest}, {country}"
    plan = dict(plan, where=where)
    areas = []
    for i, p in enumerate(places, start=1):
        areas.append({'rank': i, 'name': p['name'], 'why': p['why'], 'lat': p['lat'], 'lon': p['lon'],
                      'area': p['area'] if p['area'] and p['area'] not in (p['name'], dest) else '',
                      'osm': {'type': p['osm_type'], 'id': p['osm_id'], 'class': p['osm_class'], 'kind': p['osm_kind']},
                      'geocoded_as': p['display_name']})
    names = [a['name'] for a in areas]
    hotels = [dict(h, area=h['area'] if h['area'] in names else '') for h in hotels]
    reasons = []
    if len(areas) < MIN_AREAS:
        reasons.append(f"only {len(areas)} areas matched by the geocoder (minimum {MIN_AREAS})")
    status = 'unverified' if reasons else 'verified'
    proper = [dest, country, t.get('region') or ''] + names
    tail = (' ' + label) if label else ''
    faqs = []
    if names:
        others = f" Other good areas are {series(names[1:])}." if len(names) > 1 else ''
        faqs.append({'question': f"What is the best area to stay in {dest}{tail}?",
                     'answer': f"For {noun}, start with {names[0]}: {lead(areas[0]['why'])}{others}"})
    used = {f['question'].lower() for f in faqs}
    for sq in t.get('also_list', [])[:1]:
        q = sentence_case(sq, proper) + '?'
        if q.lower() in used:
            continue
        faqs.append({'question': q, 'answer': f"The areas on this page are {series(names[:6])}. Each one is on the map above with a note on why it fits {noun}."})
        used.add(q.lower())
    if hotels:
        bits = [f"{h['name']} ({h['area'] or h['trip_area']})" for h in hotels]
        faqs.append({'question': f"Which hotels in {dest} appear in TripAssembler trips?",
                     'answer': f"Our {dest} trips include {series(bits)}. Each one links to its official site, where you can check current rates and rooms."})
    if len(areas) >= 2:
        pairs = [(hav((x['lat'], x['lon']), (y['lat'], y['lon'])), x['name'], y['name']) for x, y in combinations(areas, 2)]
        far = max(pairs); near = min(pairs)
        faqs.append({'question': f"How far apart are these areas in {dest}?",
                     'answer': f"As the crow flies, the areas on this page are at most {round(far[0]):,} km ({round(far[0] / 1.609344):,} mi) apart, between {far[1]} and {far[2]}. {near[1]} and {near[2]} are the closest pair, about {max(1, round(near[0])):,} km apart."})
    faqs.append({'question': f"When is the best time to visit {dest}?", 'answer': t['season']})
    faqs.append({'question': f"Can TripAssembler plan a trip to {dest}?",
                 'answer': f"Yes. Tell us where you are starting from, how many nights you have and one must-have, and our AI builds a fresh, custom {dest} plan made for {noun}, with places to stay and each day laid out."})
    title = fit_title(h1)
    desc = _programmatic().compose_list_meta('where-to-stay', h1, names, hotels=bool(hotels))
    stamps = [p.get('fetched_at') for p in places]
    return slug, {
        'kind': 'where-to-stay', 'slug': slug, 'path': f"/where-to-stay/{slug}", 'suggested_page': t['key'],
        'primary_query': t['query'], 'supporting_queries': t.get('also_list', []), 'query_source': t.get('source', 'autocomplete'),
        'selection_tier': t.get('tier', ''), 'title': title, 'h1': h1, 'meta_description': desc,
        'intro': t['intro'], 'best_season': t['season'], 'destination': dest, 'country': country,
        'country_codes': t['cc'].split(','), 'criterion': t['criteria'], 'criterion_label': label,
        'criterion_noun': noun, 'plan': plan, 'areas': areas, 'hotels': hotels,
        'rejected_candidates': v['rejected'], 'rejected_hotels': hotel_rejected, 'faqs': faqs[:6],
        'source_hash': '',
        'verification': {'status': status, 'reasons': reasons, 'min_areas': MIN_AREAS, 'area_count': len(areas),
                         'checks': ['geocoder result in an allowed country code', "inside the destination's bounding box from the geocoder",
                                    'result is a place, park or natural feature', 'result name matches the candidate',
                                    'example hotels come from TripAssembler trip data with an official link'],
                         'region_query': v['region_query'], 'region_bbox': v['region_bbox'],
                         'geocoder': dict(NOMINATIM, fetched_at=latest(*stamps)),
                         'hotels_source': 'TripAssembler trip pages (content/trips), official links only'},
    }


def gate_bucket(reason):
    r = reason.lower()
    if 'endpoint' in r: return 'endpoint not geocoded'
    if 'road route' in r or 'route via' in r or 'legs' in r: return 'no road route'
    if 'stops matched' in r: return 'fewer than 4 stops near the route'
    if 'places matched' in r: return 'fewer than 4 places matched'
    if 'areas matched' in r: return 'fewer than 4 areas matched'
    return reason


def item_bucket(reason):
    r = reason.lower()
    for key in ('detour', 'name mismatch', 'outside region bbox', 'not a place', 'no geocoder result', 'country', 'same openstreetmap', 'no road route'):
        if key in r: return key
    return r


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--only', nargs='*', default=None)
    ap.add_argument('--offline', action='store_true')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--cache', default=None)
    ap.add_argument('--no-dates', action='store_true', help='skip refreshing content/page_dates.json')
    args = ap.parse_args(argv)
    topics = parse_topics()
    for t in topics:
        t['also_list'] = [q.strip() for q in (t.get('also') or '').split(' | ') if q.strip()]
    net = Net(_cache_dir(args.cache), args.offline)
    only = set(args.only or [])
    out_files = {}
    report = {'pages': {}, 'gate_drops': {}, 'item_drops': {}, 'hotel_drops': {}}
    hotel_index = load_trip_hotels()
    not_written = []
    built = kept = 0
    try:
        for n, t in enumerate(topics, start=1):
            kind = t['template']
            existing = None
            hotels = hotel_rejected = None
            if kind == 'best-places':
                guess_slug = t['key'].replace('best-places-to-visit-in-', '')
            elif kind == 'where-to-stay':
                guess_slug = t['key'][len(STAY_PREFIX):]
            else:
                guess_slug = None
            if kind == 'where-to-stay':
                hotels, hotel_rejected = stay_hotels(t, hotel_index)
                h = source_hash(t, json.dumps([hotels, hotel_rejected], sort_keys=True, ensure_ascii=False))
            else:
                h = source_hash(t)
            # Reuse the committed page when its topic text has not changed.
            for cand in ([guess_slug] if guess_slug else []) + [p for p in _between_slugs(t)]:
                path = os.path.join(DATA, kind, cand + '.json')
                if os.path.exists(path):
                    try: existing = json.load(open(path, encoding='utf-8'))
                    except ValueError: existing = None
                    break
            fresh = args.force or (only and t['key'] in only) or not existing or existing.get('source_hash') != h
            if only and t['key'] not in only:
                if not existing: continue
                fresh = False
            if fresh:
                net.misses = 0
                if kind == 'where-to-stay':
                    v = verify_stay(net, t)
                    slug, page = page_stay(t, v, hotels, hotel_rejected)
                    page['source_hash'] = h
                else:
                    v = verify_best_places(net, t) if kind == 'best-places' else verify_between(net, t)
                    slug, page = (page_best_places if kind == 'best-places' else page_between)(t, v)
                if net.misses:  # some lookups were not answered: build again next run
                    page['source_hash'] = 'incomplete'
                built += 1
                st = page['verification']['status']
                print(f"[{n}/{len(topics)}] {kind} {slug}: {st} ({len(page.get('places') or page.get('stops') or page.get('areas') or [])} kept, {len(page['rejected_candidates'])} dropped)", flush=True)
            else:
                slug, page = existing['slug'], existing
                kept += 1
            if page['verification']['status'] != 'verified' and not (page.get('places') or page.get('stops') or page.get('areas')):
                # Nothing survived the gate: no page at all (not even a noindex one), just the report.
                not_written.append({'path': page['path'], 'reasons': page['verification']['reasons']})
                continue
            if page['path'] in _redirect_blocklist():
                not_written.append({'path': page['path'], 'reasons': ['redirected; do not recreate']})
                continue
            if fresh and not existing and page.get('kind') == 'best-places':
                sys.path.insert(0, REPO)
                import programmatic
                overlap = programmatic.list_overlap(page, programmatic.pages('best-places'))
                if overlap:
                    not_written.append({'path': page['path'], 'reasons': [f'overlaps {overlap} (Jaccard >= 0.80)']})
                    continue
            out_files[(kind, slug)] = page
    finally:
        net.save()
    for kind in ('best-places', 'between', 'where-to-stay'):
        folder = os.path.join(DATA, kind)
        os.makedirs(folder, exist_ok=True)
        wanted = {slug for (k, slug) in out_files if k == kind}
        for name in os.listdir(folder):
            if name.endswith('.json') and name[:-5] not in wanted:
                os.remove(os.path.join(folder, name))
    for (kind, slug), page in sorted(out_files.items()):
        path = os.path.join(DATA, kind, slug + '.json')
        text = json.dumps(page, indent=1, ensure_ascii=False, sort_keys=True) + '\n'
        if not os.path.exists(path) or open(path, encoding='utf-8').read() != text:
            open(path, 'w', encoding='utf-8').write(text)
        st = page['verification']['status']
        report['pages'].setdefault(kind, {'verified': 0, 'unverified': 0})[st] += 1
        if st != 'verified':
            for r in page['verification']['reasons']:
                b = gate_bucket(r)
                report['gate_drops'].setdefault(b, []).append(page['path'])
        for rej in page.get('rejected_candidates') or []:
            b = item_bucket(rej['reason'])
            report['item_drops'][b] = report['item_drops'].get(b, 0) + 1
        for rej in page.get('rejected_hotels') or []:
            report['hotel_drops'][rej['reason']] = report['hotel_drops'].get(rej['reason'], 0) + 1
    report['totals'] = {'topics': len(topics), 'rebuilt': built, 'reused': kept,
                        'network_fetches': net.fetches}
    for item in not_written:
        for r in item['reasons']:
            report['gate_drops'].setdefault(gate_bucket(r), []).append(item['path'])
    report['not_written'] = sorted(i['path'] for i in not_written)
    report['gate_drops'] = {k: sorted(set(v)) for k, v in sorted(report['gate_drops'].items())}
    report['item_drops'] = dict(sorted(report['item_drops'].items()))
    report['hotel_drops'] = dict(sorted(report['hotel_drops'].items()))
    # Hubs, breadcrumbs and Related links need every page country in countries.json.
    try:
        known = set(json.load(open(os.path.join(DATA, 'countries.json'), encoding='utf-8')).get('countries') or {})
    except (OSError, ValueError):
        known = set()
    unknown = sorted({p.get('country') or 'Multi-country' for p in out_files.values()} - known)
    report['unknown_countries'] = unknown
    if unknown:
        print('add to content/programmatic/countries.json:', ', '.join(unknown), file=sys.stderr)
    rep = dict(report); rep.pop('totals')
    json.dump(rep, open(REPORT, 'w', encoding='utf-8'), indent=1, sort_keys=True); open(REPORT, 'a').write('\n')
    print(json.dumps({'pages': report['pages'], 'gate_drops': {k: len(v) for k, v in report['gate_drops'].items()}, **report['totals']}))
    if not args.no_dates:
        sys.path.insert(0, REPO)
        import page_dates
        page_dates.write_manifest()
        print('refreshed content/page_dates.json')

    sys.path.insert(0, HERE)
    import build_related
    build_related.main([])

def _between_slugs(t):
    if t['template'] != 'between': return []
    x, y = t['key'][:-len('-road-trip')].split('-to-', 1)
    return [f"{x}-and-{y}", f"{y}-and-{x}"]


if __name__ == '__main__':
    main()
