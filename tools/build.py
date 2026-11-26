"""Build one Hungarian case-law repo from the fetched records, straight into git fast-import.

  python build.py <group> <out repo dir> --today YYYY-MM-DD --retrieved YYYY-MM-DD

group: kuria | itelotablak | torvenyszekek | jarasbirosagok   (eakta.birosag.hu, BHGY)
       alkotmanybirosag                                       (api.alkotmanybirosag.hu)

One file and one commit per decision (Kind: court), dated noon Europe/Budapest on the day decided, in date order;
then one Lexifina documentation commit (README.md in Hungarian, README.en.md, LICENSE, REPRODUCE.md, corpus.json,
decision-index.tsv, tools/). Protected cases (protect.py) are left out entirely; image-only PDFs are left out and
counted (no OCR)."""
from __future__ import annotations

import argparse
import gzip
import html
import json
import re
import subprocess
import sys
import unicodedata
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import WORK  # noqa: E402
import protect  # noqa: E402

BUD = ZoneInfo('Europe/Budapest')
COMMITTER = b'Lexifina <corpus@lexifina.com>'
MONTHS = {m: i for i, m in enumerate(['január', 'február', 'március', 'április', 'május', 'június', 'július',
                                      'augusztus', 'szeptember', 'október', 'november', 'december'], 1)}
RX_DAY = re.compile(r'((?:19|20)\d\d)\s*\.?\s*(?:évi?\s+)?(' + '|'.join(MONTHS) + r')\s*(?:hó\s*)?(?:napj\w*\s*)?(\d{1,2})\b', re.I)
RX_NUM = re.compile(r'((?:19|20)\d\d)\.\s*(\d{1,2})\.\s*(\d{1,2})\.')
GROUPS = {
    'kuria': ('A Kúria', 'the Kúria (Supreme Court of Hungary)'),
    'itelotablak': ('Az ítélőtáblák', 'the five regional courts of appeal (ítélőtáblák)'),
    'torvenyszekek': ('A törvényszékek', 'the twenty regional courts (törvényszékek)'),
    'jarasbirosagok': ('A járásbíróságok és a közigazgatási és munkaügyi bíróságok',
                       'the district courts (járásbíróságok, kerületi bíróságok) and the administrative and labour courts (2013-2020)'),
    'alkotmanybirosag': ('Az Alkotmánybíróság', 'the Constitutional Court of Hungary (Alkotmánybíróság)'),
}


def slug(s: str) -> str:
    s = unicodedata.normalize('NFKD', s.lower())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+', '-', s).strip('-')


def group_of(court: str) -> str:
    if court == 'Kúria':
        return 'kuria'
    if 'Ítélőtábla' in court:
        return 'itelotablak'
    if 'Törvényszék' in court:
        return 'torvenyszekek'
    return 'jarasbirosagok'


def valid(y, m, d) -> str:
    try:
        return date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return ''


def decided_from_text(text: str, year) -> str:
    """The date line that closes the decision ("Budapest, 2023. május 24."): the last full date in the last third of
    the text, preferring one in the decision year the court lists."""
    tail = text[-max(3000, len(text) // 3):]
    found = [(m.start(), valid(m.group(1), MONTHS[m.group(2).lower()], m.group(3))) for m in RX_DAY.finditer(tail)]
    found += [(m.start(), valid(*m.groups())) for m in RX_NUM.finditer(tail)]
    found = sorted(f for f in found if f[1])
    if year:
        same = [f for f in found if f[1][:4] == str(year)]
        if same:
            return same[-1][1]
        # the court's year field is now and then one off: take the closing date line (in the last 1,500
        # characters) when it falls in the year before or after
        end = len(tail) - 1500
        near = [f for f in found if f[0] >= end and abs(int(f[1][:4]) - int(year)) == 1]
        return near[-1][1] if near else ''
    return found[-1][1] if found else ''


def ts_noon(day: str) -> tuple[int, str]:
    d = date.fromisoformat(day)
    dt = datetime(d.year, d.month, d.day, 12, tzinfo=BUD)
    off = dt.utcoffset().total_seconds() / 60
    return int(dt.timestamp()), '%+03d%02d' % (off // 60, off % 60)


# ---------- eakta ----------

def load_eakta(group: str):
    D = WORK / 'eakta'
    meta = {}
    for line in open(D / 'list.jsonl', encoding='utf-8'):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if group_of(r.get('MeghozoBirosag') or '') == group:
            meta[r['IndexId']] = r
    texts = {}
    for f in sorted(D.glob('text-*.jsonl.gz')):
        try:
            with gzip.open(f, 'rt', encoding='utf-8') as fh:
                for line in fh:
                    try:
                        t = json.loads(line)
                    except ValueError:
                        continue
                    if t['id'] in meta:
                        texts[t['id']] = t
        except (EOFError, OSError, gzip.BadGzipFile):
            pass
    return meta, texts


def eakta_records(group: str, stats: dict):
    meta, texts = load_eakta(group)
    excl = set()
    ep = WORK / 'eakta' / 'excluded.tsv'
    if ep.exists():
        excl = {l.split('\t')[0] for l in open(ep, encoding='utf-8')}
    out = []
    for i, r in meta.items():
        if i in excl or protect.by_meta(r):
            stats['protected'] += 1
            continue
        t = texts.get(i)
        if not t:
            stats['not_fetched'] += 1
            continue
        if t.get('image_only'):
            stats['image_only'] += 1
            continue
        text = (t.get('text') or '').strip()
        if not text:
            stats['no_text'] += 1
            continue
        if protect.by_text(text):
            stats['protected'] += 1
            continue
        court = r['MeghozoBirosag']
        year = r.get('HatarozatEve')
        day = decided_from_text(text, year)
        extra = []
        decided = day
        if not day:
            if not re.fullmatch(r'(19|20)\d\d', str(year or '')):
                stats['undated'] += 1
                continue
            day, decided = f'{year}-12-31', str(year)
            extra.append(f'In-force-basis: year only: the court lists the decision year {year} and the text carries no '
                         f'readable date line; dated 31 December {year}')
            stats['year_only'] += 1
        ident = r['Azonosito'].strip()
        kol = slug(r.get('Kollegium') or '') or 'egyeb'
        base = slug(ident) or i[:8]
        if group == 'kuria':
            folder = f'{kol}/{day[:4]}'
        else:
            folder = f'{slug(court)}/{kol}/{day[:4]}'
        url = ('https://eakta.birosag.hu/anonimizalt-hatarozat-pdf/?' +
               __import__('urllib.parse').parse.urlencode({'birosagName': court, 'ugyszam': ident, 'azonosito': i}))
        cites = [html.unescape(re.sub(r'<[^>]+>', '', x)).strip() for x in re.split(r'</br>|<br>|;', r.get('Jogszabalyhelyek') or '')]
        fm = {'azonosito': ident, 'birosag': court, 'kollegium': r.get('Kollegium'), 'jogterulet': r.get('JogTerulet'),
              'hatarozat_eve': year, 'meghozatal': decided, 'egyedi_azonosito': r.get('EgyediAzonosito'),
              'kapcsolodo_hatarozatok': r.get('KapcsolodoHatarozatok'), 'nem_hivatkozhato': r.get('NemHivatkozhatoSzoveg'),
              'jogszabalyhelyek': [c for c in cites if c] or None, 'elvi_tartalom': (r.get('Rezume') or '').strip() or None,
              'publikalva': (r.get('IndexelesIdeje') or '')[:10], 'forras': url,
              'forras_neve': 'Bírósági Határozatok Gyűjteménye, eakta.birosag.hu (Országos Bírósági Hivatal)',
              'forras_formatum': t.get('kind')}
        out.append({'day': day, 'decided': decided, 'court': court, 'ident': ident, 'folder': folder, 'base': base,
                    'fm': fm, 'text': text, 'url': url, 'extra': extra, 'refs': [ident, r.get('EgyediAzonosito') or '']})
    return out


# ---------- Alkotmánybíróság ----------

def html_text(h: str) -> str:
    h = re.sub(r'<a [^>]*onclick=.*?</a>', '', h or '', flags=re.S | re.I)
    h = re.sub(r'\s*\n\s*', ' ', h)  # source newlines are layout only; <br> and blocks mark the lines
    h = re.sub(r'<(br|/div|/p|/li|/tr|/h\d)\b[^>]*>', '\n', h, flags=re.I)
    h = re.sub(r'<[^>]+>', '', h)
    h = html.unescape(h).replace('­', '').replace('\r', '')
    lines = [re.sub(r'[ \t ]+', ' ', ln).strip() for ln in h.split('\n')]
    out = []
    for ln in lines:
        if not ln or re.fullmatch(r'\.', ln):
            if out and out[-1] != '':
                out.append('')
            continue
        out.append(ln)
        # a line that ends a sentence or is a short heading ends its paragraph; a hard-wrapped line (old texts) does not
        if re.search(r'[.:!?;)\]]$', ln) or len(ln) < 45:
            out.append('')
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip()


def ab_records(stats: dict):
    D = WORK / 'ab'
    recs = {}
    for f in sorted(D.glob('docs-*.jsonl.gz')):
        try:
            with gzip.open(f, 'rt', encoding='utf-8') as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if 'err' not in d:
                        recs[d['_id']] = d
        except (EOFError, OSError, gzip.BadGzipFile):
            pass
    out = []
    for i, d in recs.items():
        for k, v in list(d.items()):
            if v == 'NO_VALUE_FOR_TAG':
                d[k] = None
        num = (d.get('hatarozatszam') or d['_list'].get('sor1') or '').strip()
        text = html_text(d.get('hatarozat') or '')
        if len(text) < 200:
            stats['no_text'] += 1
            continue
        cim = d.get('cim') or ''
        if re.search(r'(ítélet|végzés|határozat)\w* elleni alkotmányjogi panasz|bírói kezdeményezés', cim) and \
                protect.by_text(cim + '\n' + text[:2500]):
            stats['protected'] += 1
            continue
        raw = ((d.get('keltezes') or {}).get('datum') or d.get('date_of_decision') or '').strip()
        m = re.match(r'(\d{4})\.(\d{2})\.(\d{2})', raw)
        day = valid(*m.groups()) if m else ''
        extra = []
        if not day:
            m = re.search(r'/((?:19|20)\d\d)\.', num)
            day = decided_from_text(text, m.group(1) if m else None)
        if not day:
            stats['undated'] += 1
            continue
        kind = 'vegzesek' if 'végzés' in num else 'hatarozatok'
        m = re.match(r'(\d+)/(\d{4})', num)
        base = (f'{m.group(1)}-{m.group(2)}-ab-' + ('vegzes' if kind == 'vegzesek' else 'hatarozat')) if m else slug(num or d.get('ugyszam') or i)
        folder = f'{kind}/{(m.group(2) if m else day[:4])}'
        url = f'https://alkotmanybirosag.hu/ugyadatlap/?id={i}'
        fm = {'hatarozatszam': num, 'ugyszam': d.get('ugyszam'), 'meghozatal': day, 'cim': cim or None,
              'eljaras_jellege': d.get('eljarasJellege') or None, 'inditvanyozo_tipusa': d.get('inditvanyozoTipusa') or None,
              'eloado_alkotmanybiro': d.get('eloadoBiro') or None, 'elso_irat': d.get('elsoirat') or None,
              'biroi_dontes': d.get('biroiDontes') or None,
              'alaptorveny_hivatkozasok': [x.strip() for x in re.split(r'<br>\s*', d.get('fundamentalLawDecisionsRef') or '') if x.strip()] or None,
              'pdf': [x.get('href') for x in d.get('dontesSzovegePdf') or []] or None,
              'forras': f'https://api.alkotmanybirosag.hu/TalalatById?id={i}', 'forras_neve': 'Alkotmánybíróság, alkotmanybirosag.hu'}
        summary = html_text(d.get('dontesosszefoglalo1') or '')
        body = text if not summary else text + '\n\n## A döntés összefoglalója (az Alkotmánybíróság közlése)\n\n' + summary
        out.append({'day': day, 'decided': day, 'court': 'Alkotmánybíróság', 'ident': num or d.get('ugyszam') or i,
                    'folder': folder, 'base': base, 'fm': fm, 'text': body, 'url': url, 'extra': extra,
                    'refs': [num, d.get('ugyszam') or '']})
    return out


def render(x: dict) -> tuple[str, bytes, bytes, bytes]:
    lines = ['---'] + [f'{k}: {json.dumps(v, ensure_ascii=False)}' for k, v in x['fm'].items() if v not in (None, '', [])]
    if x['decided'] != x['day']:
        lines.append(f'in_force: "{x["day"]}"')
    lines += ['---', '', f'# {x["court"]} {x["ident"]}', '']
    body = '\n'.join(lines) + '\n' + x['text'].replace('\r', '') + '\n'
    title = f'{x["court"]} {x["ident"]}'
    tr = ['Kind: court', f'In-force: {x["day"]}', f'Decided: {x["decided"]}', f'Court: {x["court"]}',
          f'Docket: {x["ident"]}', f'Source: {x["url"]}'] + x['extra']
    msg = title[:200] + '\n\n' + '\n'.join(tr) + '\n'
    author = (title.replace('<', '').replace('>', '') + ' <' + (slug(x['ident'])[:60] or 'decision') + '@caselaw.invalid>')
    return x['path'], body.encode('utf-8'), msg.encode('utf-8'), author.encode('utf-8')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('group', choices=list(GROUPS))
    ap.add_argument('out')
    ap.add_argument('--today', required=True)
    ap.add_argument('--retrieved', required=True)
    a = ap.parse_args()
    stats = {k: 0 for k in ('protected', 'not_fetched', 'image_only', 'no_text', 'undated', 'year_only')}
    recs = ab_records(stats) if a.group == 'alkotmanybirosag' else eakta_records(a.group, stats)
    recs = [x for x in recs if x['day'] <= a.today]
    recs.sort(key=lambda x: (x['day'], x['court'], x['ident']))
    sizes = {}
    for x in recs:
        sizes[x['folder']] = sizes.get(x['folder'], 0) + 1
    for x in recs:  # at most 1,000 entries a folder: a fuller year folder is split by month
        if sizes[x['folder']] > 1000 and not re.search(r'/\d{4}/\d\d$', x['folder']):
            x['folder'] += '/' + x['day'][5:7]
    used = set()
    for x in recs:
        p = f'{x["folder"]}/{x["base"]}.md'
        k = 2
        while p in used:
            p = f'{x["folder"]}/{x["base"]}-{k}.md'
            k += 1
        used.add(p)
        x['path'] = p
    out = Path(a.out)
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f'{out} is not empty')
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(out)], check=True)
    fi = subprocess.Popen(['git', '-C', str(out), 'fast-import', '--quiet', '--done'], stdin=subprocess.PIPE)
    w = fi.stdin.write
    index = []
    for x in recs:
        path, body, msg, author = render(x)
        ts, off = ts_noon(x['day'])
        w(b'commit refs/heads/main\nauthor %s %d %s\ncommitter %s %d %s\n' % (author, ts, off.encode(), COMMITTER, ts, off.encode()))
        w(b'data %d\n%s\n' % (len(msg), msg))
        w(b'M 100644 inline %s\ndata %d\n%s\n' % (path.encode('utf-8'), len(body), body))
        index += [f'{r}\t{x["day"]}\t{path}' for r in x['refs'] if r]
    n = len(recs)
    first = recs[0]['day'] if recs else ''
    hu, en = GROUPS[a.group]
    name = f'hungary-{"alkotmanybirosag" if a.group == "alkotmanybirosag" else a.group}-caselaw'
    docs = make_docs(a, name, hu, en, n, first, stats)
    docs['decision-index.tsv'] = 'reference\tdecided\tpath\n' + ''.join(sorted(set(l + '\n' for l in index)))
    for f in ('common.py', 'protect.py', 'eakta.py', 'ab.py', 'build.py', 'launch.py', 'push.py', 'eakta_options.json'):
        if (HERE / f).exists():
            docs[f'tools/{f}'] = (HERE / f).read_text(encoding='utf-8')
    ts, off = ts_noon(a.today)
    msg = (f'Documentation: README (magyar, English), LICENSE, REPRODUCE, corpus.json, decision-index.tsv and the tools '
           f'for {n} decisions\n').encode('utf-8')
    w(b'commit refs/heads/main\nauthor Lexifina <corpus@lexifina.com> %d %s\ncommitter %s %d %s\n' % (ts, off.encode(), COMMITTER, ts, off.encode()))
    w(b'data %d\n%s\n' % (len(msg), msg))
    for p in sorted(docs):
        b = docs[p].encode('utf-8')
        w(b'M 100644 inline %s\ndata %d\n%s\n' % (p.encode('utf-8'), len(b), b))
    w(b'done\n')
    fi.stdin.close()
    if fi.wait():
        raise SystemExit('fast-import failed')
    subprocess.run(['git', '-C', str(out), 'checkout', '-q', '-f', 'main'], check=False)
    print(json.dumps({'group': a.group, 'repo': name, 'decisions': n, 'first': first, **stats}), flush=True)


def make_docs(a, name, hu, en, n, first, st) -> dict:
    eak = a.group != 'alkotmanybirosag'
    src_hu = ('Bírósági Határozatok Gyűjteménye (Országos Bírósági Hivatal), https://eakta.birosag.hu/anonimizalt-hatarozatok'
              if eak else 'Alkotmánybíróság, https://alkotmanybirosag.hu/ugykereso/ (api.alkotmanybirosag.hu)')
    layout = ('`<kollégium>/<év>/[<hó>/]<ügyszám>.md` (a month level where a year holds over 1,000)' if a.group == 'kuria' else
              '`<bíróság>/<kollégium>/<év>/[<hó>/]<ügyszám>.md` (a month level where a year holds over 1,000)' if eak else
              '`hatarozatok/<év>/<sorszám>-<év>-ab-hatarozat.md`, `vegzesek/<év>/<sorszám>-<év>-ab-vegzes.md`')
    left = (f"{st['protected']:,} protected decisions (family, child, juvenile, capacity, health, sexual-offence and "
            f"restraining-order matters) are left out entirely; {st['image_only']:,} image-only PDFs (no text layer) are "
            f"left out, not OCR'd; {st['year_only']:,} decisions whose text carries no readable date line are dated "
            f"31 December of the year the court lists (`In-force-basis: year only`).")
    left_hu = (f"{st['protected']:,} védett ügy (családjogi, gyermek-, fiatalkorú-, gondnoksági, egészségügyi, nemi "
               f"bűncselekményi és távoltartási ügyek) teljesen kimarad; {st['image_only']:,} csak képet tartalmazó PDF "
               f"(szövegréteg nélkül) kimarad; {st['year_only']:,} határozat szövegében nincs olvasható keltezés, ezek a "
               f"bíróság által megadott év december 31-ével szerepelnek (`In-force-basis: year only`).")
    readme_hu = f"""# Magyar ítélkezési gyakorlat: {hu.split(' ', 1)[1] if hu.startswith(('A ', 'Az ')) else hu}

{hu} határozatai git-történetként: határozatonként egy fájl és egy commit, a meghozatal napján (déli 12 óra,
Budapest) keltezve. {n:,} határozat, {first} és {a.retrieved} között. Forrás: {src_hu}; letöltve {a.retrieved}.

Elrendezés: {layout}. {left_hu}

A bírósági határozatok nem állnak szerzői jogi védelem alatt (Szjt. 1. § (4) bekezdés). A Lexifina munkája (elrendezés,
commitok, eszközök) CC0 1.0. English: [README.en.md](README.en.md).
"""
    readme_en = f"""# Hungarian case law: {en}

The decisions of {en} as a git history: one file and one commit per decision, dated the day it was given (noon
Europe/Budapest). {n:,} decisions from {first} to {a.retrieved}. Source: {src_hu}; retrieved {a.retrieved}.
{'The decisions are the anonymised texts the courts publish in the Bírósági Határozatok Gyűjteménye.' if eak else ''}

Layout: {layout}. {left}

| Question | Command |
|---|---|
| A decision by docket | `grep -i 'Kfv.45054/2023' decision-index.tsv` |
| Decisions given in a window | `git log --since=2024-03-01 --until=2024-03-31 --format='%ad %an' --date=short` |

Commits: author = the court and the docket number (at an address that cannot exist); committer Lexifina. Every commit
is `Kind: court` with `In-force:` and `Decided:` (the decision day), `Court:`, `Docket:`, `Source:`.

Court decisions are not protected by copyright in Hungary (Szjt. 1. § (4)). Lexifina's work (layout, commits, tools):
CC0 1.0. Magyarul: [README.md](README.md).
"""
    lic = f"""Decisions: not protected by copyright (1999. évi LXXVI. törvény (Szjt.) 1. § (4): court and official decisions).
Source: {src_hu}; retrieved {a.retrieved}.
{'The Országos Bírósági Hivatal publishes the anonymised decisions for anyone to read free of charge (Bszi. 163-166. §).' if eak else ''}

Lexifina's work (layout, commits, front matter, index, tools): CC0 1.0 Universal,
https://creativecommons.org/publicdomain/zero/1.0/
"""
    repro = f"""# Reproducing this repository

```
python tools/{'eakta.py all' if eak else 'ab.py all'}      # list + fetch into $HU_CASELAW_WORK
python tools/build.py {a.group} <empty folder> --today {a.today} --retrieved {a.retrieved}
```
{'eakta: POST /AnonimizaltHatarozat/Search, partitioned below its 10,000-row window (court, year, case group ...); one GET /AnonimizaltHatarozat/DownloadHatarozatMobile per decision (DOCX text; PDFs read with pdftotext; image-only PDFs skipped), 5 in flight.' if eak else 'Talalat?OpenAgent=&hatarozat_evszam=<year> lists each year; TalalatById?id=<id> gives the full text; 3 in flight.'}
Protected cases are dropped by tools/protect.py (cited provisions, then the head of the text).
"""
    corpus = {'corpus': f'hu/{a.group}/caselaw', 'name': f'Case law: Hungary, {en}', 'language': 'hu', 'kind': 'judgments',
              'history': 'in-force', 'history_from': first, 'record_to': a.retrieved, 'checked_on': a.today,
              'coverage': f'{n} decisions, one file and one commit each, dated the day given.',
              'record_note': 'Court decisions, not laws: every commit is Kind: court. In-force is the day the decision was given. ' + left,
              'in_force_trailer': 'In-force', 'dates': {'commit': 'decided', 'time': '12:00 Europe/Budapest'},
              'source': {'url': src_hu.split(', ')[-1].split(' ')[0], 'updated': a.retrieved},
              'licence': 'Decisions outside copyright (Szjt. 1. § (4)); Lexifina work CC0 1.0'}
    return {'README.md': readme_hu, 'README.en.md': readme_en, 'LICENSE': lic, 'REPRODUCE.md': repro,
            'corpus.json': json.dumps(corpus, ensure_ascii=False, indent=2) + '\n'}


if __name__ == '__main__':
    main()
