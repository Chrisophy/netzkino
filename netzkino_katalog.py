# -*- coding: utf-8 -*-
# Netzkino-Katalog (täglicher GitHub-Lauf)
# IT('s) Possible
# 2026.11.29
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

# Abfrage-Kennungen und Adressen wie im Scraper netzkino.py
BASE = 'https://www.netzkino.de/'
GQL = 'https://data.netzkino.de/netzkino/graphql'
URL_CAT = BASE + 'kategorie/%s'
HASH_CAT = '5e84446505b1211c3d48d08b06685d4f081e984ec35d6dddde9a57183220fea8'
HASH_ALL = '51eb32b81108d564d20969692d53311885bc80b2d1a7041ce5cba1398923caa6'
HASH_DETAILS = '692ee5a44d28183d6e0bf48b40343c2d231a5d1fcce5483c81f146936f00bf97'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')
WORKERS = 6
VERSION = 1
FILME = 'filme.json.gz'
SERIEN = 'serien.json.gz'
FRIST = [0.0]


def log(text):
    print(text, flush=True)


def http_get(url, timeout=20):
    kopf = {'User-Agent': UA}
    ip = os.environ.get('NETZKINO_XFF', '').strip()
    if ip:
        kopf['X-Forwarded-For'] = ip
    for versuch in range(3):
        try:
            req = urllib.request.Request(url, headers=kopf)
            with urllib.request.urlopen(req, timeout=timeout) as antwort:
                return antwort.read().decode('utf-8', errors='ignore')
        except urllib.error.HTTPError as e:
            if e.code in (400, 401, 403, 404, 410):
                return None
        except Exception:
            pass
        time.sleep(1.5 * (versuch + 1))
    return None


def gql(op, hash_, variablen):
    ext = json.dumps({'persistedQuery': {'version': 1, 'sha256Hash': hash_}})
    url = '%s?extensions=%s&variables=%s&operationName=%s' % (
        GQL, urllib.parse.quote(ext), urllib.parse.quote(json.dumps(variablen)), urllib.parse.quote(op))
    text = http_get(url)
    if not text:
        return {}
    try:
        body = json.loads(text)
    except ValueError:
        return {}
    daten = body.get('data') if isinstance(body, dict) else None
    return daten if isinstance(daten, dict) else {}


def next_data(url):
    html = http_get(url)
    if not html:
        return None
    treffer = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not treffer:
        return None
    try:
        return json.loads(treffer.group(1))
    except ValueError:
        return None


def finde_abfrage(nd, namen):
    try:
        for q in nd.get('props', {}).get('__dehydratedState', {}).get('queries', []):
            schluessel = q.get('queryKey') or []
            if not schluessel or schluessel[0] not in namen:
                continue
            daten = (q.get('state') or {}).get('data') or {}
            if isinstance(daten, dict):
                return daten.get('data') or daten
    except (AttributeError, TypeError):
        pass
    return None


def bild(knoten, *schluessel):
    if isinstance(knoten, dict):
        for k in schluessel:
            b = knoten.get(k)
            if isinstance(b, dict) and b.get('masterUrl'):
                return str(b['masterUrl'])
    return ''


def bereinige(text):
    return re.sub(r'<[^>]+>', '', str(text or '')).strip()


def namen_liste(obj, *schluessel):
    quelle = None
    for k in schluessel:
        quelle = obj.get(k)
        if quelle:
            break
    if isinstance(quelle, dict):
        quelle = quelle.get('nodes') or []
    out = []
    if isinstance(quelle, list):
        for x in quelle:
            if isinstance(x, dict):
                n = x.get('title') or x.get('name')
                if n:
                    out.append(str(n))
            elif isinstance(x, str):
                out.append(x)
    return out


def details_aus(obj):
    if not isinstance(obj, dict):
        return {}
    plot = obj.get('longSynopsis') or obj.get('shortSynopsis') or obj.get('synopsis') or obj.get('description') or obj.get('teaser') or ''
    jahr = obj.get('productionYear') or obj.get('year') or ''
    dauer = obj.get('duration') or obj.get('runtime') or 0
    try:
        dauer = int(dauer)
        if 0 < dauer < 300:
            dauer *= 60
    except (TypeError, ValueError):
        dauer = 0
    wertung = obj.get('imDbRating') or obj.get('imdbRating') or obj.get('rating') or 0.0
    try:
        wertung = float(wertung)
    except (TypeError, ValueError):
        wertung = 0.0
    return {'plot': bereinige(plot), 'year': str(jahr) if jahr else '', 'genre': namen_liste(obj, 'genres', 'categories'),
            'duration': dauer, 'rating': wertung, 'director': namen_liste(obj, 'directors', 'director')}


def knoten_zu_eintrag(knoten):
    if not isinstance(knoten, dict):
        return None
    film = knoten.get('contentMovie') or knoten.get('movie')
    serie = knoten.get('contentSeries') or knoten.get('series')
    if not film and not serie:
        if knoten.get('numberOfSeasons') is not None or knoten.get('seasons') is not None or knoten.get('type') == 'series' or knoten.get('isSeries'):
            serie = knoten
        elif knoten.get('id') or knoten.get('title') or knoten.get('slug'):
            film = knoten
    art, obj = ('m', film) if isinstance(film, dict) and film.get('title') else (('s', serie) if isinstance(serie, dict) and serie.get('title') else (None, None))
    if not art:
        return None
    eintrag = details_aus(obj)
    eintrag.update({'title': str(obj.get('title') or ''), 'url': str(obj.get('slug') or obj.get('id') or ''), 'art': art,
                    'poster': bild(obj, 'coverImage', 'widescreenImage'), 'fanart': bild(obj, 'widescreenImage', 'headerImage24By9')})
    return eintrag if eintrag['url'] else None


def kategorie_slugs(slug):
    slug = str(slug or '').strip().strip('/')
    if not slug:
        return []
    out = [slug]
    if slug.endswith('-frontpage') and slug[:-10].rstrip('-'):
        out.append(slug[:-10].rstrip('-'))
    elif slug.endswith('_frontpage') and slug[:-11].rstrip('_'):
        out.append(slug[:-11].rstrip('_'))
    return out


def kategorie_alle(slug):
    beste = []
    for aktuell in kategorie_slugs(slug):
        eintraege, nach, seite = [], None, 1
        while True:
            var = {'slug': aktuell}
            if nach:
                var['after'] = nach
            daten = gql('CategoryDataBySlug', HASH_CAT, var)
            kat = daten.get('category')
            inhalt = kat.get('content') if isinstance(kat, dict) else None
            if not isinstance(inhalt, dict):
                break
            for k in inhalt.get('nodes') or []:
                e = knoten_zu_eintrag(k)
                if e:
                    eintraege.append(e)
            info = inhalt.get('pageInfo') or {}
            ende = info.get('endCursor')
            if info.get('hasNextPage') and ende and ende != nach and seite < 100:
                nach, seite = ende, seite + 1
            else:
                break
        if len(eintraege) > len(beste):
            beste = eintraege
        if beste:
            break
    return beste


def genre_liste():
    daten = gql('AllContent', HASH_ALL, {'parentSlug': 'netzkino-genre', 'featuredSlug': 'keinefeatured'})
    eltern = daten.get('parentCategory') if isinstance(daten, dict) else None
    unter = (eltern or {}).get('subcategories') or {} if isinstance(eltern, dict) else {}
    out = []
    for k in (unter.get('nodes') or []) if isinstance(unter, dict) else []:
        if isinstance(k, dict) and k.get('slug') and k.get('title'):
            out.append((str(k['slug']), str(k['title'])))
    return out


def unterkategorien(slug):
    nd = None
    for url in (URL_CAT % slug, BASE + slug):
        nd = next_data(url)
        if nd:
            break
    if not nd:
        return []
    daten = finde_abfrage(nd, ['CategoryDataBySlug', 'AllContent', 'CategoryData'])
    kat = (daten.get('category') or daten.get('parentCategory')) if isinstance(daten, dict) else None
    unter = (kat or {}).get('subcategories') or {} if isinstance(kat, dict) else {}
    out = []
    for k in (unter.get('nodes') or []) if isinstance(unter, dict) else []:
        if isinstance(k, dict) and k.get('slug') and k.get('title'):
            out.append((str(k['slug']), str(k['title'])))
    return out


def entdecke(start, titel, runden=4):
    gefunden = set(start)
    front = sorted(start)
    eltern = {}
    for _ in range(runden):
        neu = []
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            auftraege = {pool.submit(unterkategorien, s): s for s in front}
            for f in as_completed(auftraege):
                for sub, name in f.result() or []:
                    eltern.setdefault(sub, set()).add(auftraege[f])
                    titel[sub] = name
                    if sub not in gefunden:
                        gefunden.add(sub)
                        neu.append(sub)
        front = sorted(neu)
        if not front:
            break
    return gefunden, eltern


def vorfahren(slug, eltern, gesehen=None):
    gesehen = gesehen if gesehen is not None else set()
    for e in eltern.get(slug, ()):
        if e not in gesehen:
            gesehen.add(e)
            vorfahren(e, eltern, gesehen)
    return gesehen


def einzel_details(eintrag):
    if FRIST[0] and time.time() > FRIST[0]:
        return eintrag
    url = eintrag['url']
    daten = gql('MovieDetails', HASH_DETAILS, {'movieId': url, 'externalId': url, 'slug': url, 'potentialMovieId': url})
    obj = daten.get('movie') or daten.get('series') or daten.get('contentMovie') or daten.get('contentSeries') or {}
    if isinstance(obj, dict) and obj:
        d = details_aus(obj)
        for k, v in d.items():
            if v and not eintrag.get(k):
                eintrag[k] = v
        for ziel, schl in (('poster', ('coverImage', 'widescreenImage')), ('fanart', ('widescreenImage', 'headerImage24By9'))):
            b = bild(obj, *schl)
            if b and not eintrag.get(ziel):
                eintrag[ziel] = b
    return eintrag


def lade_alt(ordner):
    alt = {}
    if not ordner:
        return alt
    for name in (FILME, SERIEN):
        try:
            with gzip.open(os.path.join(ordner, name), 'rb') as fh:
                for r in json.loads(fh.read().decode('utf-8')):
                    if isinstance(r, dict) and r.get('u'):
                        alt[r['u']] = r
        except (OSError, ValueError):
            pass
    return alt


def kompakt(e, cats, erstmals):
    r = {'t': e['title'], 'u': e['url'], 'k': e['art']}
    if e.get('year'):
        r['y'] = e['year']
    if e.get('plot'):
        r['p'] = e['plot'][:600]
    if e.get('genre'):
        r['g'] = e['genre']
    if e.get('duration'):
        r['d'] = e['duration']
    if e.get('rating'):
        r['r'] = e['rating']
    if e.get('director'):
        r['dr'] = e['director']
    if e.get('poster'):
        r['i'] = e['poster']
    if e.get('fanart'):
        r['f'] = e['fanart']
    r['c'] = sorted(cats)
    if erstmals:
        r['e'] = erstmals
    return r


def gz_bytes(liste):
    roh = json.dumps(liste, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    puffer = io.BytesIO()
    with gzip.GzipFile(fileobj=puffer, mode='wb', compresslevel=9, mtime=0) as fh:
        fh.write(roh)
    return puffer.getvalue()


def sortiere(liste):
    liste.sort(key=lambda r: (r['t'].casefold(), r['u']))
    return liste


def baue(alt_ordner, min_filme, zeitbudget):
    start = time.time()
    FRIST[0] = start + zeitbudget
    alt = lade_alt(alt_ordner)
    heute = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    titel = {}
    genres = genre_liste()
    for slug, name in genres:
        titel[slug] = name
    log('Genres: %d' % len(genres))
    startslugs = {'alle-filme', 'serien'} | {s for s, _ in genres}
    slugs, eltern = entdecke(startslugs, titel)
    log('Kategorien: %d' % len(slugs))

    eintraege = {}
    kategorien = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        auftraege = {pool.submit(kategorie_alle, s): s for s in sorted(slugs)}
        for f in as_completed(auftraege):
            slug = auftraege[f]
            for e in f.result() or []:
                vorhanden = eintraege.setdefault(e['url'], e)
                for feld in ('plot', 'year', 'poster', 'fanart', 'genre', 'duration', 'rating', 'director'):
                    if e.get(feld) and not vorhanden.get(feld):
                        vorhanden[feld] = e[feld]
                kategorien.setdefault(e['url'], set()).add(slug)
    for url, cats in kategorien.items():
        for s in list(cats):
            cats |= vorfahren(s, eltern)
    log('Titel gesamt: %d' % len(eintraege))

    for url, e in eintraege.items():
        r = alt.get(url)
        if not r:
            continue
        for feld, schl in (('plot', 'p'), ('year', 'y'), ('genre', 'g'), ('duration', 'd'), ('rating', 'r'), ('director', 'dr'), ('poster', 'i'), ('fanart', 'f')):
            if not e.get(feld) and r.get(schl):
                e[feld] = r[schl]
    fehlt = [e for e in eintraege.values() if not e.get('plot')]
    log('Details nachladen: %d' % len(fehlt))
    erledigt = 0
    if fehlt:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            auftraege = [pool.submit(einzel_details, e) for e in fehlt]
            for f in as_completed(auftraege):
                try:
                    f.result()
                    erledigt += 1
                except Exception as ex:
                    log('Details-Fehler: %s' % ex)
    log('Details geladen: %d' % erledigt)

    filme, serien = [], []
    for url, e in eintraege.items():
        erstmals = alt[url].get('e', '') if url in alt else (heute if alt else '')
        (serien if e['art'] == 's' else filme).append(kompakt(e, kategorien.get(url, set()), erstmals))
    sortiere(filme)
    sortiere(serien)

    alte_filme = sum(1 for r in alt.values() if r.get('k') == 'm')
    if len(filme) < min_filme or (alte_filme and len(filme) < alte_filme * 0.6):
        raise SystemExit('Abbruch: nur %d Filme gefunden (vorher %d). Der alte Katalog bleibt bestehen.' % (len(filme), alte_filme))
    return filme, serien, genres, titel, slugs, heute


def schreibe(ordner, filme, serien, genres, titel, slugs, heute):
    os.makedirs(ordner, exist_ok=True)
    index = {'version': VERSION, 'stand': heute,
             'genres': [{'slug': s, 'titel': n} for s, n in genres],
             'kategorien': {s: titel[s] for s in sorted(slugs) if s in titel}}
    for name, liste in ((FILME, filme), (SERIEN, serien)):
        roh = gz_bytes(liste)
        with open(os.path.join(ordner, name), 'wb') as fh:
            fh.write(roh)
        index[name.split('.')[0]] = {'datei': name, 'anzahl': len(liste), 'bytes': len(roh), 'sha256': hashlib.sha256(roh).hexdigest()}
    with open(os.path.join(ordner, 'index.json'), 'w', encoding='utf-8') as fh:
        json.dump(index, fh, ensure_ascii=False, indent=1)


def main(argv=None):
    p = argparse.ArgumentParser(description='Netzkino-Katalog erzeugen')
    p.add_argument('--alt', default='', help='Ordner mit dem Katalog vom Vortag (spart Abfragen)')
    p.add_argument('--aus', default='katalog', help='Zielordner')
    p.add_argument('--min', type=int, default=100, help='Mindestzahl Filme, sonst Abbruch')
    p.add_argument('--zeit', type=int, default=1500, help='Zeitbudget für Details in Sekunden')
    a = p.parse_args(argv)
    ergebnis = baue(a.alt, a.min, a.zeit)
    schreibe(a.aus, *ergebnis)
    log('Fertig: %d Filme, %d Serien' % (len(ergebnis[0]), len(ergebnis[1])))
    return 0


if __name__ == '__main__':
    sys.exit(main())
