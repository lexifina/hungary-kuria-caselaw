"""Protected cases left out of the Hungarian case-law repos (as the Finnish and Brazilian builds do: family, child,
health and sexual-offence matters are never published, not even as metadata).

`by_meta(rec)` reads the eakta listing record (cited provisions, subject summary) so the decision is never fetched;
`by_text(text)` reads the head of the decision (parties, "A per tárgya", the charges) after fetching.
Each returns a short reason code or ''."""
from __future__ import annotations

import re

# Provisions whose citation marks a protected matter.
LAW_RULES = [
    ('family', r'2013\. évi V\. törvény[^;]*?\b4:\d'),                    # Ptk. Negyedik Könyv: Családjog
    ('family', r'1952\. évi IV\. törvény'),                                # Csjt.
    ('child', r'1997\. évi XXXI\. törvény'),                               # Gyvt.
    ('capacity', r'2013\. évi V\. törvény[^;]*?\b2:(19|2\d|3\d|40)\b'),   # Ptk. gondnokság, cselekvőképesség
    ('health', r'1997\. évi CLIV\. törvény'),                              # Eütv.
    ('violence', r'2009\. évi LXXII\. törvény'),                           # Hketv. (távoltartás)
]
# Btk. sections (2012. évi C.: 105-120 juveniles, 196-212/A sexual and child; 1978. évi IV.: 107-123 juveniles,
# 192/A-210/A child and sexual) and Be. (2017. évi XC. 678-704 juveniles; 1998. évi XIX. 448-455).
SEC_RULES = [
    ('juvenile', r'2012\. évi C\. törvény', 105, 120), ('sexual', r'2012\. évi C\. törvény', 196, 212),
    ('juvenile', r'1978\. évi IV\. törvény', 107, 123), ('sexual', r'1978\. évi IV\. törvény', 193, 210),
    ('juvenile', r'2017\. évi XC\. törvény', 678, 704), ('juvenile', r'1998\. évi XIX\. törvény', 448, 455),
]
WORDS = [
    ('family', r'házasság\w* felbont|házasság\w* érvénytelen|gyermek\w* elhelyez|gyermekelhelyez|szülői felügyelet|'
               r'kapcsolattart|gyermektart|rokontart|házastársi tart|apaság|származás megállapít|örökbefogad|'
               r'házassági vagyon|házastársi közös vagyon|házastársi vagyon|élettársi vagyon|közös vagyon megosztás|'
               r'családi jogáll|gyámhatóság|gyámság|családvédelm'),
    ('capacity', r'gondnokság alá|cselekvőképesség\w* korlátoz|cselekvőképtelen|támogatott döntéshozatal'),
    ('child', r'kiskorú veszélyeztet|gyermekkorú|fiatalkorú|gyermekvédelmi gondoskodás|nevelésbe vét|gyermekpornográf|'
              r'kiskorú\w* sértett'),
    ('sexual', r'szexuális|nemi erőszak|nemi élet|szeméremsért|nemi erkölcs|kerítés bűntett|prostitúció|vérfertőzés'),
    ('health', r'kényszergyógykezel|pszichiátriai|orvosi műhib|egészségügyi szolgáltatással összefüggő|'
               r'egészségügyi ellátással összefüggő|gyógykezelés\w* során|kórház\w* kártérít|elmebetegség|'
               r'kötelező gyógykezel|egészségügyi dokumentáci'),
    ('violence', r'kapcsolati erőszak|távoltartás'),
]
_words = [(k, re.compile(p, re.I)) for k, p in WORDS]
_laws = [(k, re.compile(p)) for k, p in LAW_RULES]


def _sec_hits(cites: str) -> str:
    for part in re.split(r';|</br>|<br>', cites or ''):
        for k, act, lo, hi in SEC_RULES:
            if re.search(act, part):
                m = re.search(r'(\d+)(?:/[A-Z])?\. §', part.split('törvény', 1)[-1])
                if m and lo <= int(m.group(1)) <= hi:
                    return k
    return ''


def by_meta(rec: dict) -> str:
    cites = rec.get('Jogszabalyhelyek') or ''
    for k, rx in _laws:
        if rx.search(cites):
            return k
    k = _sec_hits(cites)
    if k:
        return k
    head = ' '.join(str(rec.get(x) or '') for x in ('Rezume', 'Ugytargy', 'JogTerulet'))
    for k, rx in _words:
        if rx.search(head):
            return k
    return ''


def head_of(text: str) -> str:
    """The parts of a decision that name the matter: its first 2,500 characters (parties, "A per tárgya", the
    charges) and any "tárgya:" line."""
    lines = [ln for ln in text.splitlines() if re.search(r'tárgya\s*:', ln)]
    return text[:2500] + '\n' + '\n'.join(lines[:5])


def by_text(text: str) -> str:
    h = head_of(text or '')
    for k, rx in _words:
        if rx.search(h):
            return k
    return ''
