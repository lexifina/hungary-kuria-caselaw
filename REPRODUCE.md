# Reproducing this repository

```
python tools/eakta.py all      # list + fetch into $HU_CASELAW_WORK
python tools/build.py kuria <empty folder> --today 2026-11-26 --retrieved 2026-11-26
```
eakta: POST /AnonimizaltHatarozat/Search, partitioned below its 10,000-row window (court, year, case group ...); one GET /AnonimizaltHatarozat/DownloadHatarozatMobile per decision (DOCX text; PDFs read with pdftotext; image-only PDFs skipped), 5 in flight.
Protected cases are dropped by tools/protect.py (cited provisions, then the head of the text).
