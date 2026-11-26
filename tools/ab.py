"""Alkotmánybíróság (alkotmanybirosag.hu): every decision (határozat and végzés) with its full text.

  python ab.py all
The site's own case search (api.alkotmanybirosag.hu, a Domino agent; no CAPTCHA on it, the reCAPTCHA key in the
site bundle is for the contact and newsletter forms) is listed one decision year at a time
(Talalat?OpenAgent=&hatarozat_evszam=<year>, at most 1,000 hits a query; no year comes near that), then each
decision's data sheet with the full text is read from TalalatById?id=<doc id>. 3 in flight: the host answers
slowly and gives 504 under load."""
from __future__ import annotations

import gzip
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import WORK, Client, Log, Stop, jdump, exit_if_running  # noqa: E402

LANE = 'ab'
API = 'https://api.alkotmanybirosag.hu'
D = WORK / LANE
INFLIGHT = 3
log = Log(LANE)
cli = Client('api.alkotmanybirosag.hu', log)


def year_list(y: int) -> list[dict]:
    r = cli.request('GET', f'{API}/Talalat?OpenAgent=&hatarozat_evszam={y}', timeout=300)
    d = r.json()
    if len(d) >= 1000:
        log(f'list: year {y} hit the 1,000 cap')
    return d


def cmd_list():
    D.mkdir(parents=True, exist_ok=True)
    done_p = D / 'years_done.txt'
    done = set(done_p.read_text().split()) if done_p.exists() else set()
    years = [y for y in range(1990, time.localtime().tm_year + 1) if str(y) not in done]
    lock = threading.Lock()
    with ThreadPoolExecutor(INFLIGHT) as ex, open(D / 'list.jsonl', 'a', encoding='utf-8') as out:
        futs = {ex.submit(year_list, y): y for y in years}
        for fu in as_completed(futs):
            y = futs[fu]
            rows = fu.result()
            with lock:
                for r in rows:
                    r = {k: (v[0] if isinstance(v, list) and len(v) == 1 else v) for k, v in r.items()}
                    r['year_query'] = y
                    out.write(jdump(r) + '\n')
                out.flush()
                with open(done_p, 'a') as fh:
                    fh.write(f'{y}\n')
            log(f'list: {y}: {len(rows)} decisions')


def doc_id(url: str) -> str:
    return url.rstrip('/').split('/')[-1].split('?')[0].upper()


def cmd_fetch():
    rows = {}
    for line in open(D / 'list.jsonl', encoding='utf-8'):
        r = json.loads(line)
        rows[doc_id(r['url'])] = r
    have = set()
    for f in D.glob('docs-*.jsonl.gz'):
        try:
            with gzip.open(f, 'rt', encoding='utf-8') as fh:
                for line in fh:
                    try:
                        have.add(json.loads(line)['_id'])
                    except (ValueError, KeyError):
                        pass
        except (EOFError, OSError, gzip.BadGzipFile):
            pass
    todo = [i for i in rows if i not in have]
    log(f'fetch: {len(rows)} listed, {len(have)} held, {len(todo)} to fetch')
    outp = D / f'docs-{time.strftime("%Y%m%d%H%M%S")}.jsonl.gz'
    wl = threading.Lock()

    def one(i):
        r = cli.request('GET', f'{API}/TalalatById?id={i}', timeout=300)
        try:
            d = r.json()
        except ValueError:
            d = {'err': r.text[:300]}
        if not isinstance(d, dict):
            d = {'err': str(d)[:300]}
        d['_id'] = i
        d['_list'] = rows[i]
        b = gzip.compress((jdump(d) + '\n').encode('utf-8'), 6)
        with wl:
            with open(outp, 'ab') as fh:
                fh.write(b)
        return 'err' in d

    t0, n, errs = time.time(), 0, 0
    try:
        with ThreadPoolExecutor(INFLIGHT) as ex:
            futs = [ex.submit(one, i) for i in todo]
            for fu in as_completed(futs):
                try:
                    errs += fu.result()
                except Stop:
                    raise
                except Exception as e:  # noqa: BLE001
                    errs += 1
                    log(f'fetch error: {type(e).__name__}: {str(e)[:200]}')
                n += 1
                if n % 250 == 0:
                    rate = n / (time.time() - t0)
                    log(f'fetch: {n}/{len(todo)} ({len(have) + n} held), {rate:.2f}/s, {errs} errors, '
                        f'ETA {(len(todo) - n) / max(rate, 1e-6) / 3600:.1f} h')
    except Stop as e:
        log(f'fetch: stopped: {e}')
        return
    log(f'fetch: done; {n} this run, {errs} errors')


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'all'
    exit_if_running(LANE, log)
    try:
        if cmd in ('list', 'all'):
            cmd_list()
        if cmd in ('fetch', 'all'):
            cmd_fetch()
    except Stop as e:
        log(f'stopped: {e}')
    except Exception:
        import traceback
        log('crash: ' + traceback.format_exc()[-1500:])
        raise
