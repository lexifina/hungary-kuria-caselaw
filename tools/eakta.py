"""eakta.birosag.hu "Anonimizált határozatok" (BHGY, OBH): list every decision, then fetch each one's text.

  python eakta.py list     # partitions the search below its 10,000-hit window; writes eakta/list.jsonl
  python eakta.py fetch    # one DownloadHatarozatMobile per decision (DOCX, sometimes PDF), 5 in flight
  python eakta.py all      # list then fetch

The search (POST /AnonimizaltHatarozat/Search) returns at most 100 rows a page and nothing past row 10,000 of any
query, and shows its count as "10000+". So the listing walks court -> decision year -> case group (ügycsoport) ->
decision kind -> legal field until each query holds fewer than 10,000, and pages each one in publication order.
Protected cases are dropped from the queue by their cited provisions (protect.by_meta) and never fetched.
Image-only PDFs (no text layer) are listed in eakta/image_only.tsv and not OCR'd."""
from __future__ import annotations

import gzip
import json
import math
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import io
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import WORK, Client, Log, Stop, jdump, exit_if_running  # noqa: E402
import protect  # noqa: E402

LANE = 'eakta'
BASE = 'https://eakta.birosag.hu'
SEARCH = BASE + '/AnonimizaltHatarozat/Search?Area='
DOWNLOAD = BASE + '/AnonimizaltHatarozat/DownloadHatarozatMobile'
D = WORK / LANE
INFLIGHT = 5
CAP = 10000
OPTIONS = json.loads((Path(__file__).resolve().parent / 'eakta_options.json').read_text(encoding='utf-8'))
YEARS = [str(y) for y in range(1994, 2027)]
log = Log(LANE)
cli = Client('eakta.birosag.hu', log)


def search(f: dict, start: int = 0, count: int = 100, sort: str = 'IndexelesIdejeNovekvo') -> dict:
    body = dict(f, Rendezes=sort, ResultCount=count, ResultStartIndex=start)
    r = cli.request('POST', SEARCH, json=body, headers={'X-Requested-With': 'XMLHttpRequest'})
    d = r.json()
    if not d.get('Success', True) and d.get('Message'):
        raise RuntimeError(f'search said: {d.get("Message")}')
    return d


def n_of(f: dict) -> int:
    return int(search(f, 0, 1).get('Count') or 0)


def splits(f: dict) -> list[dict]:
    """The next finer partition of a query that hits the 10,000 cap."""
    if 'MeghozoBirosag' not in f:
        return [dict(f, MeghozoBirosag=b) for b in OPTIONS['MeghozoBirosag']]
    if 'MeghozatalIdejeTol' not in f:
        return [dict(f, MeghozatalIdejeTol='1900', MeghozatalIdejeIg='1993')] + \
               [dict(f, MeghozatalIdejeTol=y, MeghozatalIdejeIg=y) for y in YEARS]
    for key in ('Ugycsoport', 'HatarozatFajta', 'JogTerulet', 'HatarozatTipus', 'Kollegium'):
        if key not in f:
            return [dict(f, **{key: v}) for v in OPTIONS[key]]
    return []


def cmd_list():
    D.mkdir(parents=True, exist_ok=True)
    done_p = D / 'leaves_done.txt'
    done = set(done_p.read_text(encoding='utf-8').splitlines()) if done_p.exists() else set()
    plan_p = D / 'leaves.json'
    if plan_p.exists():
        leaves = json.loads(plan_p.read_text(encoding='utf-8'))
    else:
        leaves, capped = [], []
        frontier = splits({})
        while frontier:
            with ThreadPoolExecutor(INFLIGHT) as ex:
                counts = list(ex.map(n_of, frontier))
            nxt = []
            for f, n in zip(frontier, counts):
                if n == 0:
                    continue
                if n >= CAP:
                    sub = splits(f)
                    if sub:
                        nxt += sub
                        continue
                    capped.append(f)
                leaves.append({'f': f, 'n': n})
            log(f'list: partition level done, {len(leaves)} leaves ({sum(x["n"] for x in leaves)} rows), {len(nxt)} to split')
            frontier = nxt
        plan_p.write_text(json.dumps(leaves, ensure_ascii=False, indent=0), encoding='utf-8')
        if capped:
            log(f'list: {len(capped)} queries still at the cap after every split: {jdump(capped)[:800]}')
    total = sum(x['n'] for x in leaves)
    log(f'list: {len(leaves)} leaves, {total} rows by count; {len(done)} leaves already paged')
    out_lock = threading.Lock()
    out = open(D / 'list.jsonl', 'a', encoding='utf-8')
    jobs = []
    for lf in leaves:
        key = jdump(lf['f'])
        if key in done:
            continue
        jobs.append(lf)

    def page_leaf(lf):
        f, n = lf['f'], lf['n']
        rows = []
        for i in range(math.ceil(min(n, CAP) / 100)):
            d = search(f, i * 100, 100)
            rows += d.get('List') or []
        with out_lock:
            for r in rows:
                r.pop('Szoveg', None)
                r.pop('RezumeSzovegKornyezet', None)
                out.write(jdump(r) + '\n')
            out.flush()
            with open(done_p, 'a', encoding='utf-8') as fh:
                fh.write(jdump(f) + '\n')
        return len(rows), n

    got = 0
    t0 = time.time()
    with ThreadPoolExecutor(INFLIGHT) as ex:
        futs = [ex.submit(page_leaf, lf) for lf in jobs]
        for k, fu in enumerate(as_completed(futs), 1):
            g, n = fu.result()
            got += g
            if g < min(n, CAP) - 5:
                log(f'list: a leaf gave {g} of {n} rows')
            if k % 25 == 0 or k == len(futs):
                log(f'list: {k}/{len(futs)} leaves paged, {got} rows, {got / max(1, time.time() - t0):.1f} rows/s')
    out.close()
    ids = {json.loads(l)['IndexId'] for l in open(D / 'list.jsonl', encoding='utf-8')}
    log(f'list: done; {len(ids)} distinct decisions listed (counts summed {total})')


def cmd_relist():
    """Paging in publication order repeats some rows and skips others where many share one publication time (bulk
    loads). For each leaf whose distinct rows fall short of its count, page it again in other orders until it is
    complete or the orders are used up."""
    leaves = json.loads((D / 'leaves.json').read_text(encoding='utf-8'))
    have = {}
    for line in open(D / 'list.jsonl', encoding='utf-8'):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        y = r.get('HatarozatEve')
        have.setdefault((r.get('MeghozoBirosag'), y), set()).add(r['IndexId'])

    def got(f):
        b = f['MeghozoBirosag']
        if 'MeghozatalIdejeTol' not in f:
            return set().union(*[v for (c, y), v in have.items() if c == b] or [set()])
        lo, hi = int(f['MeghozatalIdejeTol']), int(f['MeghozatalIdejeIg'])
        return set().union(*[v for (c, y), v in have.items() if c == b and isinstance(y, int) and lo <= y <= hi] or [set()])

    short = [(lf, got(lf['f'])) for lf in leaves]
    short = [(lf, g) for lf, g in short if len(g) < lf['n']]
    log(f'relist: {len(short)} leaves short by {sum(lf["n"] - len(g) for lf, g in short)} rows')
    lock = threading.Lock()
    out = open(D / 'list.jsonl', 'a', encoding='utf-8')

    def redo(item):
        lf, g = item
        g = set(g)
        added = 0
        for sort in ('IndexelesIdejeCsokkeno', 'HatarozatEveNovekvo', 'HatarozatEveCsokkeno', 'BirosagiSzint'):
            for i in range(math.ceil(min(lf['n'], CAP) / 100)):
                rows = [r for r in (search(lf['f'], i * 100, 100, sort).get('List') or []) if r['IndexId'] not in g]
                with lock:
                    for r in rows:
                        r.pop('Szoveg', None)
                        r.pop('RezumeSzovegKornyezet', None)
                        out.write(jdump(r) + '\n')
                        g.add(r['IndexId'])
                    out.flush()
                added += len(rows)
            if len(g) >= lf['n']:
                break
        return added, lf['n'] - len(g)

    tot = left = 0
    with ThreadPoolExecutor(INFLIGHT) as ex:
        for a, l in ex.map(redo, short):
            tot += a
            left += max(0, l)
    out.close()
    log(f'relist: done; {tot} rows added, {left} still missing by count')


# ---------- text ----------
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def _para(p) -> str:
    out = []
    for el in p.iter():
        t = el.tag
        if t == W + 't' and el.text:
            out.append(el.text)
        elif t in (W + 'tab',):
            out.append(' ')
        elif t in (W + 'br', W + 'cr'):
            out.append('\n')
    return re.sub(r'[ \t ]+', ' ', ''.join(out)).strip()


def docx_text(b: bytes) -> str:
    z = zipfile.ZipFile(io.BytesIO(b))
    root = ET.fromstring(z.read('word/document.xml'))
    body = root.find(W + 'body')
    paras = []
    for el in list(body):
        if el.tag == W + 'p':
            s = _para(el)
            if s:
                paras.append(s)
        elif el.tag == W + 'tbl':
            for tr in el.iter(W + 'tr'):
                cells = [' '.join(x for x in (_para(p) for p in tc.iter(W + 'p')) if x) for tc in tr.iter(W + 'tc')]
                cells = [c for c in cells if c]
                if cells:
                    paras.append(' | '.join(cells))
        elif el.tag == W + 'sdt':
            for p in el.iter(W + 'p'):
                s = _para(p)
                if s:
                    paras.append(s)
    return '\n\n'.join(paras)


def pdf_text(b: bytes) -> str:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / 'a.pdf'
        p.write_bytes(b)
        r = subprocess.run(['pdftotext', '-enc', 'UTF-8', str(p), '-'], capture_output=True, timeout=300)
        return r.stdout.decode('utf-8', 'replace')


def rtf_text(b: bytes) -> str:
    from striprtf.striprtf import rtf_to_text
    m = re.search(rb'\\ansicpg(\d+)', b[:2000])
    enc = f'cp{m.group(1).decode()}' if m else 'cp1250'
    try:
        ''.encode(enc)
    except LookupError:
        enc = 'cp1250'
    t = rtf_to_text(b.decode('latin-1'), encoding=enc, errors='ignore')
    t = '\n'.join(re.sub(r'[ \t\u00a0]+', ' ', ln).strip() for ln in t.splitlines())
    return re.sub(r'\n{3,}', '\n\n', t).strip()



def doc_text(b: bytes, ctype: str) -> tuple[str, str]:
    if b[:2] == b'PK':
        try:
            return 'docx', docx_text(b)
        except (KeyError, zipfile.BadZipFile, ET.ParseError):
            return 'zip?', ''
    if b[:5] == b'%PDF-':
        return 'pdf', pdf_text(b)
    if b[:4] == b'\xd0\xcf\x11\xe0':
        return 'doc', ''
    if b[:5] == b'{\\rtf':
        return 'rtf', rtf_text(b)
    return (ctype or 'unknown')[:60], ''


GROUP_ORDER = ['Kúria', 'Ítélőtábla', 'Törvényszék']
GROUPS = {0: 'kuria', 1: 'itelotablak', 2: 'torvenyszekek', 9: 'jarasbirosagok'}


def now_s() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


def prio(r: dict) -> tuple:
    b = r.get('MeghozoBirosag') or ''
    g = next((i for i, x in enumerate(GROUP_ORDER) if x in b), 9)
    return g, b


def cmd_fetch():
    rows = {}
    for line in open(D / 'list.jsonl', encoding='utf-8'):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        rows[r['IndexId']] = r
    have = set()
    for f in sorted(D.glob('text-*.jsonl.gz')):
        try:
            with gzip.open(f, 'rt', encoding='utf-8') as fh:
                for line in fh:
                    try:
                        have.add(json.loads(line)['id'])
                    except (ValueError, KeyError):
                        pass
        except (EOFError, OSError, gzip.BadGzipFile):
            pass
    excl_p = D / 'excluded.tsv'
    excl = {}
    if excl_p.exists():
        for line in open(excl_p, encoding='utf-8'):
            p = line.rstrip('\n').split('\t')
            if len(p) >= 2:
                excl[p[0]] = p[1]
    newx = []
    for i, r in rows.items():
        if i not in excl:
            k = protect.by_meta(r)
            if k:
                excl[i] = k
                newx.append(f'{i}\t{k}\tmeta\n')
    if newx:
        with open(excl_p, 'a', encoding='utf-8') as fh:
            fh.writelines(newx)
    todo = sorted((r for i, r in rows.items() if i not in have and i not in excl), key=prio)
    log(f'fetch: {len(rows)} listed, {len(have)} fetched, {len(excl)} protected (left out), {len(todo)} to fetch')
    lock = threading.Lock()
    shard = [0]
    outs = {}

    def writer():
        tid = threading.get_ident()
        if tid not in outs:
            with lock:
                shard[0] += 1
                outs[tid] = D / f'text-{time.strftime("%Y%m%d%H%M%S")}-{shard[0]:02d}.jsonl.gz'
        return outs[tid]

    def one(r):
        params = {'Area': '', 'birosagName': r['MeghozoBirosag'], 'ugyszam': r['Azonosito'], 'azonosito': r['IndexId']}
        resp = cli.request('GET', DOWNLOAD, params=params)
        ct = resp.headers.get('content-type', '')
        rec = {'id': r['IndexId'], 'status': resp.status_code, 'ctype': ct[:80],
               'filename': (resp.headers.get('content-disposition') or '')[:200], 'bytes': len(resp.content)}
        if resp.status_code == 200 and not ct.startswith(('text/html', 'application/json')):
            kind, text = doc_text(resp.content, ct)
            rec['kind'], rec['text'] = kind, text
            if not text.strip() and kind != 'pdf':
                (D / 'raw').mkdir(exist_ok=True)
                (D / 'raw' / f"{r['IndexId']}.{re.sub(r'[^a-z0-9]', '', kind.split('/')[-1])[:10] or 'bin'}").write_bytes(resp.content)
            if kind == 'pdf' and len(re.sub(r'\s', '', text)) < 200:
                rec['image_only'] = True
                with lock:
                    with open(D / 'image_only.tsv', 'a', encoding='utf-8') as fh:
                        fh.write(f"{r['IndexId']}\t{r['MeghozoBirosag']}\t{r['Azonosito']}\t{len(resp.content)}\n")
        else:
            rec['err'] = resp.text[:300]
        b = gzip.compress((jdump(rec) + '\n').encode('utf-8'), 6)
        with open(writer(), 'ab') as fh:
            fh.write(b)
        return rec

    t0, n, errs, bytes_ = time.time(), 0, 0, 0
    try:
        with ThreadPoolExecutor(INFLIGHT) as ex:
            it = iter(todo)
            futs = {}
            pend = {}
            marked = set()
            sub_g = [0]

            def submit(r):
                g = GROUPS[prio(r)[0]]
                pend[g] = pend.get(g, 0) + 1
                sub_g[0] = prio(r)[0]
                futs[ex.submit(one, r)] = g

            def mark():
                for k, g in GROUPS.items():
                    if g not in marked and (k < sub_g[0] or sub_g[0] == -1) and not pend.get(g):
                        (D / f'done-{g}').write_text(now_s(), encoding='utf-8')
                        marked.add(g)
                        log(f'fetch: every {g} decision fetched')
            for r in it:
                submit(r)
                if len(futs) >= INFLIGHT * 4:
                    break
            while futs:
                fu = next(as_completed(futs))
                g = futs.pop(fu)
                pend[g] -= 1
                try:
                    rec = fu.result()
                    n += 1
                    bytes_ += rec.get('bytes', 0)
                    errs += 'err' in rec
                except Stop:
                    raise
                except Exception as e:  # noqa: BLE001
                    errs += 1
                    log(f'fetch error: {type(e).__name__}: {str(e)[:200]}')
                nxt = next(it, None)
                if nxt is not None:
                    submit(nxt)
                else:
                    sub_g[0] = -1
                mark()
                if n % 500 == 0 and n:
                    el = time.time() - t0
                    rate = n / el
                    left = len(todo) - n
                    log(f'fetch: {n}/{len(todo)} this run ({len(have) + n} held), {rate:.2f}/s, {errs} errors, '
                        f'{bytes_ / 1e6:.0f} MB, ETA {left / max(rate, 1e-6) / 3600:.1f} h')
    except Stop as e:
        log(f'fetch: stopped: {e}')
        return
    for g in GROUPS.values():
        if not (D / f'done-{g}').exists():
            (D / f'done-{g}').write_text(now_s(), encoding='utf-8')
    log(f'fetch: done; {n} fetched this run, {errs} errors')


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'all'
    exit_if_running(LANE, log)
    try:
        if cmd in ('list', 'all'):
            cmd_list()
        if cmd in ('relist', 'all', 'relist+fetch'):
            cmd_relist()
        if cmd in ('fetch', 'all', 'relist+fetch'):
            cmd_fetch()
    except Stop as e:
        log(f'stopped: {e}')
    except Exception as e:  # noqa: BLE001
        import traceback
        log('crash: ' + traceback.format_exc()[-1500:])
        raise
