#!/usr/bin/env python3
"""
ris_dedup.py - deduplicate RIS exports (Scopus, Web of Science, PubMed, Embase, ...)

Usage:
    python3 ris_dedup.py file1.ris file2.ris ... [-o unique.ris] [-d duplicates.ris]
    python3 ris_dedup.py *.ris #put the script and .ris files in same folder and then just run the script from that folder

Outputs:
    unique.ris      one record per paper (the most complete copy is kept)
    duplicates.ris  every removed record, unchanged except for an added
                    N1 note saying which kept record it duplicated and why

Matching rules (a record is a duplicate if ANY rule hits, unless both records
carry DOIs that differ - then they are treated as different papers):
    1. same DOI (case-insensitive, URL prefixes stripped)
    2. same normalized title + same publication year
    3. same normalized title + same first-author surname
       (catches online-first vs print year mismatches)
Very short titles (< 25 normalized chars, e.g. "Editorial", "Reply") only
match via rule 1 or when title, year AND first author all agree.
"""

import argparse
import re
import sys
import unicodedata
from collections import OrderedDict

TAG_RE = re.compile(r"^([A-Z][A-Z0-9])  -( (.*))?$")
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
SHORT_TITLE = 25


def read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc == "utf-16" and "TY  -" not in text:
                continue
            return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_ris(path):
    """Yield records as lists of (tag, value) pairs, preserving order."""
    text = read_text(path).replace("\r\n", "\n").replace("\r", "\n")
    rec = None
    for line in text.split("\n"):
        line = line.rstrip()
        m = TAG_RE.match(line)
        if m:
            tag, val = m.group(1), (m.group(3) or "")
            if tag == "TY":
                rec = [("TY", val)]
            elif rec is not None:
                if tag == "ER":
                    yield rec
                    rec = None
                else:
                    rec.append((tag, val))
        elif rec is not None and line.strip() and len(rec) > 0:
            # continuation line (wrapped abstract etc.)
            t, v = rec[-1]
            rec[-1] = (t, v + " " + line.strip())
    if rec is not None and len(rec) > 1:  # file missing final ER
        yield rec


def first(rec, *tags):
    for want in tags:
        for t, v in rec:
            if t == want and v.strip():
                return v.strip()
    return ""


def norm_doi(rec):
    d = first(rec, "DO", "DI")
    if not d:
        for t, v in rec:
            if t in ("UR", "L2", "M3", "N1", "AN", "LK"):
                m = DOI_RE.search(v)
                if m:
                    d = m.group(0)
                    break
    if not d:
        return ""
    m = DOI_RE.search(d)
    if not m:
        return ""
    return m.group(0).lower().rstrip(".,;)")


def norm_text(s):
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"<[^>]+>", "", s)          # stray HTML/MathML tags
    return re.sub(r"[^a-z0-9]", "", s.lower())


def norm_title(rec):
    t = first(rec, "TI", "T1", "CT", "BT")
    t = re.sub(r"\s*\[.*?\]\s*$", "", t)   # trailing "[Spanish]" etc.
    return norm_text(t)


def year(rec):
    m = re.search(r"(1[89]|20)\d\d", first(rec, "PY", "Y1", "DA", "Y2"))
    return m.group(0) if m else ""


def first_author(rec):
    a = first(rec, "AU", "A1", "A2")
    surname = a.split(",")[0] if "," in a else (a.split()[-1] if a.split() else "")
    return norm_text(surname)


def richness(rec):
    tags = {t for t, _ in rec}
    score = len(rec)
    score += 20 if "AB" in tags or "N2" in tags else 0
    score += 10 if "DO" in tags else 0
    score += 5 if "KW" in tags else 0
    return score


def write_ris(path, records):
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        for rec in records:
            for t, v in rec:
                f.write(f"{t}  - {v}\n")
            f.write("ER  - \n\n")


def main():
    ap = argparse.ArgumentParser(description="Deduplicate RIS files.")
    ap.add_argument("inputs", nargs="+", help="input .ris files")
    ap.add_argument("-o", "--unique", default="unique.ris")
    ap.add_argument("-d", "--duplicates", default="duplicates.ris")
    args = ap.parse_args()

    records = []  # (rec, source_file)
    for path in args.inputs:
        n = 0
        for rec in parse_ris(path):
            records.append((rec, path))
            n += 1
        print(f"  {path}: {n} records", file=sys.stderr)

    info = []
    for rec, src in records:
        info.append({
            "doi": norm_doi(rec), "title": norm_title(rec),
            "year": year(rec), "au": first_author(rec),
        })

    # Process richest records first so the best copy of each paper is kept.
    order = sorted(range(len(records)), key=lambda i: -richness(records[i][0]))

    by_doi, by_ty, by_ta, by_tya = {}, {}, {}, {}
    kept_for = {}   # dup index -> (kept index, reason)
    kept = set()

    for i in order:
        x = info[i]
        cands = []
        if x["doi"] and x["doi"] in by_doi:
            cands.append((by_doi[x["doi"]], "same DOI"))
        if x["title"]:
            long_t = len(x["title"]) >= SHORT_TITLE
            if long_t and x["year"] and (x["title"], x["year"]) in by_ty:
                cands.append((by_ty[(x["title"], x["year"])], "same title+year"))
            if long_t and x["au"] and (x["title"], x["au"]) in by_ta:
                cands.append((by_ta[(x["title"], x["au"])], "same title+first author"))
            k = (x["title"], x["year"], x["au"])
            if x["year"] and x["au"] and k in by_tya:
                cands.append((by_tya[k], "same title+year+first author"))

        match = None
        for j, reason in cands:
            dj = info[j]["doi"]
            if x["doi"] and dj and x["doi"] != dj:
                continue  # conflicting DOIs -> different papers (e.g. erratum)
            match = (j, reason)
            break

        if match:
            kept_for[i] = match
            continue

        kept.add(i)
        if x["doi"]:
            by_doi.setdefault(x["doi"], i)
        if x["title"]:
            if x["year"]:
                by_ty.setdefault((x["title"], x["year"]), i)
            if x["au"]:
                by_ta.setdefault((x["title"], x["au"]), i)
            if x["year"] and x["au"]:
                by_tya.setdefault((x["title"], x["year"], x["au"]), i)

    unique = [records[i][0] for i in range(len(records)) if i in kept]
    dups = []
    for i in range(len(records)):
        if i in kept_for:
            j, reason = kept_for[i]
            rec = list(records[i][0])
            kept_title = first(records[j][0], "TI", "T1", "CT", "BT")[:120]
            rec.append(("N1", f"DEDUP: removed from {records[i][1]} ({reason}); "
                              f"kept copy from {records[j][1]}: {kept_title}"))
            dups.append(rec)

    write_ris(args.unique, unique)
    write_ris(args.duplicates, dups)

    reasons = {}
    for _, r in kept_for.values():
        reasons[r] = reasons.get(r, 0) + 1
    print(f"\nTotal records:  {len(records)}", file=sys.stderr)
    print(f"Unique:         {len(unique)}  -> {args.unique}", file=sys.stderr)
    print(f"Duplicates:     {len(dups)}  -> {args.duplicates}", file=sys.stderr)
    for r, n in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"   {n:6d}  {r}", file=sys.stderr)


if __name__ == "__main__":
    main()
