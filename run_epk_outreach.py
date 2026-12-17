"""Build the EPK Award outreach list: emerging and second-tier artists with a public contact email.

What it does, in a loop until ``--target`` artists are collected:

1. Finds artist leads with the module's search library (Spotify, link-in-bio, Bandcamp,
   SoundCloud, Instagram, X, YouTube, EPK and artist sites) and the MusicBrainz / Wikidata
   indie directory. Each round rotates genres, cities and search wording.
2. Looks up each lead's publicly listed contact email with the existing waterfall
   (Spotify bio and links, Instagram bio, Facebook page, X bio, YouTube about page, website
   and link-in-bio contact pages). No logins, no CAPTCHA solving, no gated email buttons.
3. Drops established artists: anyone with a Spotify world rank (a charting artist), more
   than ``--max-listeners`` monthly listeners or ``--max-followers`` followers, a
   playback/film genre, a name on the giants list, or a label address (T-Series, Saregama...).
4. Keeps one row per email and writes the Excel file.

Run from the repo root with the project virtualenv:

    .venv\\Scripts\\python.exe run_epk_outreach.py --target 2000

Stopping and resuming: progress is saved after every category in data/epk_outreach/
(accepted.jsonl, rejected.jsonl, state.json). Stop with Ctrl+C or --max-hours, then run the
same command again and it carries on. The scrape history skips artists already checked.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from backend import artist_directory, relevance, scrape_history, spotify_provider
from backend.artist_discovery import _CURATED_CATEGORIES, _enrich_candidate, discover_artists
from backend.email_extractor import EMAIL_RE
from backend.email_verifier import verify_mx
from backend.export_excel import _write_sheet

ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "data" / "epk_outreach"

# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------

# Established artists to drop even when Spotify stats are missing or the lead came from
# Instagram/YouTube. Extend with --giants-file (one name per line).
GIANTS = (
    "A R Rahman", "AR Rahman", "Arijit Singh", "Shreya Ghoshal", "Karan Aujla", "Diljit Dosanjh",
    "Badshah", "Yo Yo Honey Singh", "Honey Singh", "Neha Kakkar", "Sonu Nigam", "Atif Aslam",
    "Pritam", "Vishal-Shekhar", "Shankar Ehsaan Loy", "Anirudh Ravichander", "Sid Sriram",
    "AP Dhillon", "Divine", "King", "Shubh", "Sidhu Moose Wala", "Jubin Nautiyal", "Armaan Malik",
    "Darshan Raval", "Guru Randhawa", "B Praak", "Jasleen Royal", "Sunidhi Chauhan", "Kumar Sanu",
    "Udit Narayan", "Alka Yagnik", "Lata Mangeshkar", "Kishore Kumar", "Mohammed Rafi",
    "Sachet Tandon", "Tanishk Bagchi", "Mithoon", "Amit Trivedi", "Vishal Mishra", "Raftaar",
    "Emiway Bantai", "MC Stan", "Hanumankind", "Yuvan Shankar Raja", "Devi Sri Prasad",
    "Thaman S", "Ilaiyaraaja", "Harris Jayaraj", "G V Prakash Kumar", "Sachin-Jigar",
    "Salim-Sulaiman", "Mika Singh", "Kailash Kher", "Shaan", "KK", "Asees Kaur", "Tulsi Kumar",
    "Dhvani Bhanushali", "Ammy Virk", "Jass Manak", "Gippy Grewal", "Babbu Maan", "Satinder Sartaaj",
    "Prateek Kuhad", "Ritviz", "Anuv Jain", "Lucky Ali", "Papon", "Mohit Chauhan",
)

# Label and distributor accounts, by name and by email domain. Their addresses reach a
# label, not the artist.
LABEL_NAME_TOKENS = (
    "t-series", "tseries", "t series", "zee music", "saregama", "sony music", "universal music",
    "warner music", "tips official", "tips music", "speed records", "yrf", "eros now",
    "aditya music", "lahari", "think music", "white hill", "desi melodies", "times music",
    "venus", "shemaroo", "geet mp3",
)
LABEL_EMAIL_DOMAINS = (
    "tseries.com", "tseries.net", "saregama.com", "sonymusic.com", "umusic.com",
    "universalmusic.com", "warnermusic.com", "zee.esselgroup.com", "zeemusic.com",
    "tips.in", "tipsmusic.in", "speedrecords.in", "yrf.com", "erosintl.com", "adityamusic.com",
    "laharimusic.com", "timesmusic.com", "shemaroo.com",
)

# ---------------------------------------------------------------------------
# Search breadth (no city or genre restriction: rotate widely instead)
# ---------------------------------------------------------------------------

GENRE_POOL = (
    "indie pop", "indie folk", "hip hop", "rap", "indie rock", "rock", "electronic", "lo-fi",
    "singer-songwriter", "r&b", "pop", "sufi", "folk fusion", "metal", "jazz", "classical fusion",
    "punjabi", "bedroom pop", "alt pop", "acoustic", "ghazal", "dream pop", "edm", "trap",
)
EXTRA_INDIA_CITIES = (
    "Lucknow", "Indore", "Bhopal", "Surat", "Nagpur", "Bhubaneswar", "Dehradun", "Patna",
    "Ranchi", "Varanasi", "Coimbatore", "Mysore", "Thiruvananthapuram", "Vadodara", "Ludhiana",
    "Amritsar", "Srinagar", "Raipur", "Visakhapatnam", "Madurai", "Mangalore", "Kozhikode",
    "Siliguri", "Gangtok", "Agartala", "Noida", "Gurgaon", "Navi Mumbai", "Thane", "Nashik",
)
INDIA_CITIES = (
    "Mumbai", "Delhi", "Bangalore", "Pune", "Chennai", "Kolkata", "Hyderabad", "Goa", "Kochi",
    "Jaipur", "Chandigarh", "Ahmedabad", "Guwahati", "Shillong",
) + EXTRA_INDIA_CITIES
DIRECTORY_TAG_POOL = (
    "indie pop", "indie folk", "indie rock", "desi hip hop", "independent music", "singer-songwriter",
    "lo-fi", "bedroom pop", "indie electronic", "folk fusion", "hip hop", "rock", "metal", "electronic",
    "pop", "jazz", "fusion", "sufi", "rap", "alternative rock", "punk", "experimental", "ambient",
    "acoustic", "blues",
)
REGIONS = {"india": "in-en", "united states": "us-en", "usa": "us-en", "united kingdom": "uk-en",
           "uk": "uk-en", "canada": "ca-en", "australia": "au-en"}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _say(msg: str) -> None:
    print(msg, flush=True)


def norm_name(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").casefold())


def load_emails_from_files(paths: list[str]) -> set[str]:
    """Every email address in the given files (txt, csv or xlsx): used to skip people."""
    out: set[str] = set()
    for p in paths or []:
        path = Path(p)
        if not path.exists():
            _say(f"[warn] exclude file not found: {path}")
            continue
        if path.suffix.lower() in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for v in row:
                        if isinstance(v, str):
                            out.update(m.group(0).lower() for m in EMAIL_RE.finditer(v))
        else:
            text = path.read_text(encoding="utf-8", errors="ignore")
            out.update(m.group(0).lower() for m in EMAIL_RE.finditer(text))
    return out


_TITLE_JUNK = (
    re.compile(r"\s+Official:\s.*$", re.I),            # Linktree "Name Official: Instagram, X"
    re.compile(r"\s*[|\-–—]\s*(Linktree|Beacons|bio\.link|Bandcamp|SoundCloud|Instagram|YouTube).*$", re.I),
    re.compile(r"'s\s+(Linktree|links)$", re.I),
    re.compile(r"\s*\(@[\w.]+\).*$"),                    # "Name (@handle) • Instagram photos"
)
# Accounts that aren't an artist: magazines, media and event companies, labels, agencies.
_NON_ARTIST = re.compile(
    r"(magazine|entertainment|records|recordings|productions|promotions|\.com\b|\.in\b|\.net\b"
    r"|\b(media|label|events?|agency|studios?|network|academy|school|radio|fm|podcast|news|"
    r"official page|group|management|festival|club|cafe|bar|pvt|ltd|llp|inc)\b)", re.I)


def clean_name(raw: str | None) -> str:
    name = (raw or "").strip()
    for rx in _TITLE_JUNK:
        name = rx.sub("", name).strip()
    return name


def chunk(pool: tuple[str, ...], index: int, size: int) -> list[str]:
    start = (index * size) % len(pool)
    return [pool[(start + i) % len(pool)] for i in range(size)]


class SpotifyLookup:
    """Spotify stats by exact artist name, cached. Unknown when no exact match."""

    def __init__(self) -> None:
        self._cache: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def by_name(self, name: str | None) -> dict[str, Any]:
        key = norm_name(name)
        if not key:
            return {}
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        stats: dict[str, Any] = {}
        try:
            res = spotify_provider.resolve(name)
            match_id = None
            if res.resolved and res.id and norm_name(res.name) == key:
                match_id = res.id
            else:
                for c in res.candidates or []:
                    if norm_name(c.name) == key:
                        match_id = c.id
                        break
            if match_id:
                prof = spotify_provider.fetch_artist(match_id, include_raw=False)
                st = prof.stats or {}
                stats = {
                    "monthly_listeners": st.get("monthly_listeners"),
                    "followers": st.get("followers"),
                    "world_rank": st.get("world_rank"),
                    "spotify_url": f"https://open.spotify.com/artist/{match_id}",
                }
        except Exception:  # noqa: BLE001 — a failed lookup only means "unknown"
            stats = {}
        with self._lock:
            self._cache[key] = stats
        return stats


# ---------------------------------------------------------------------------
# Evaluation of one lead
# ---------------------------------------------------------------------------


def lead_key(c: dict[str, Any]) -> str:
    return scrape_history.key_for(c)


def evaluate(c: dict[str, Any], args: argparse.Namespace, spotify: SpotifyLookup,
             giants: set[str]) -> dict[str, Any]:
    """Enrich one lead and decide. Returns {"status": accepted|rejected|no_email|error, ...}."""
    try:
        enr = _enrich_candidate(c, max_web_pages=args.pages)
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "cand": c, "reason": str(exc)}
    c["enrichment"] = enr
    name = clean_name(enr.get("name") or c.get("name"))
    base = {"cand": c, "enr": enr, "name": name}

    # Label / company accounts and the giants list.
    lname = name.casefold()
    if any(tok in lname for tok in LABEL_NAME_TOKENS):
        return {**base, "status": "rejected", "tier": "label", "reason": "label or company account"}
    if not args.keep_companies and _NON_ARTIST.search(name):
        return {**base, "status": "rejected", "tier": "not an artist",
                "reason": "looks like a company, magazine, label or venue"}
    if norm_name(name) in giants:
        return {**base, "status": "rejected", "tier": "giant", "reason": "on the giants list"}

    # Emails first: no email means no point in a Spotify lookup.
    emails = []
    for e in enr.get("emails") or []:
        addr = (e.get("email") or "").strip().lower()
        if not addr:
            continue
        domain = addr.partition("@")[2]
        if any(domain == d or domain.endswith("." + d) for d in LABEL_EMAIL_DOMAINS):
            continue
        emails.append(e)
    if not emails:
        reason = "label email only" if enr.get("emails") else "no public email found"
        return {**base, "status": "no_email", "reason": reason}

    # Popularity: Spotify leads carry their own stats; others are looked up by exact name.
    anchor = (enr.get("emails_result") or {}).get("anchor") or {}
    stats = {
        "monthly_listeners": enr.get("monthly_listeners"),
        "followers": anchor.get("followers"),
        "world_rank": enr.get("world_rank"),
        "spotify_url": c.get("url") if c.get("platform") == "spotify" else None,
    }
    if c.get("platform") != "spotify" and stats["monthly_listeners"] is None and stats["world_rank"] is None:
        looked = spotify.by_name(name)
        stats.update({k: v for k, v in looked.items() if v is not None})

    cls = relevance.classify(stats["monthly_listeners"], stats["world_rank"], enr.get("genres"),
                             ceiling=args.max_listeners)
    tier, keep, reason = cls["tier"], cls["relevant"], cls["reason"]
    if keep and stats["followers"] is not None and stats["followers"] > args.max_followers:
        tier, keep, reason = "established", False, f"{stats['followers']:,} Spotify followers above {args.max_followers:,}"
    if keep and args.min_listeners and stats["monthly_listeners"] is not None \
            and stats["monthly_listeners"] < args.min_listeners:
        tier, keep, reason = "too small", False, f"{stats['monthly_listeners']:,} monthly listeners below {args.min_listeners:,}"
    if keep and tier == "unknown" and args.drop_unknown:
        keep, reason = False, "no popularity data (dropped by --drop-unknown)"
    if not keep:
        return {**base, "status": "rejected", "tier": tier, "reason": reason, "stats": stats}

    # Optional domain check: drop addresses whose domain can't receive mail.
    if args.verify_mx:
        good = []
        for e in emails:
            mx = verify_mx(e["email"])
            if mx.get("mx_valid") is not False:
                good.append(e)
        emails = good
        if not emails:
            return {**base, "status": "no_email", "reason": "email domain has no mail server"}

    return {**base, "status": "accepted", "tier": tier, "reason": reason, "stats": stats, "emails": emails}


def to_row(result: dict[str, Any]) -> dict[str, Any]:
    c, enr, stats = result["cand"], result["enr"], result.get("stats") or {}
    emails = result["emails"]
    best = emails[0]  # merge_hits ranks by role and source weight
    sources = best.get("sources") or []
    found_on = ", ".join(dict.fromkeys(s.get("platform") for s in sources if s.get("platform")))
    found_url = next((s.get("url") for s in sources if s.get("url")), "")
    socials = [c.get("url")] + list(enr.get("socials") or [])
    if stats.get("spotify_url"):
        socials.append(stats["spotify_url"])
    socials = [s for s in dict.fromkeys(socials) if isinstance(s, str) and s.startswith("http")]
    return {
        "Artist Name": result["name"],
        "Email": best["email"],
        "Source": c.get("platform") or "",
        "Social Links": "\n".join(socials[:12]),
        "Email Found On": found_on,
        "Email Source URL": found_url,
        "Email Role": best.get("role") or "",
        "Other Emails": "\n".join(e["email"] for e in emails[1:4]),
        "Monthly Listeners": stats.get("monthly_listeners") if stats.get("monthly_listeners") is not None else "",
        "Spotify Followers": stats.get("followers") if stats.get("followers") is not None else "",
        "Tier": result.get("tier") or "",
        "Profile URL": c.get("url") or "",
        "Found At": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


ARTIST_COLUMNS = [
    ("Artist Name", 28), ("Email", 36), ("Source", 13), ("Social Links", 52), ("Email Found On", 18),
    ("Email Source URL", 46), ("Email Role", 11), ("Other Emails", 32), ("Monthly Listeners", 14),
    ("Spotify Followers", 14), ("Tier", 11), ("Profile URL", 44), ("Found At", 16),
]
REJECT_COLUMNS = [("Artist Name", 28), ("Source", 13), ("Tier", 13), ("Reason", 60),
                  ("Monthly Listeners", 14), ("Profile URL", 44)]
SUMMARY_COLUMNS = [("Measure", 36), ("Value", 60)]


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


class Store:
    def __init__(self, state_dir: Path) -> None:
        self.dir = state_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.accepted_path = self.dir / "accepted.jsonl"
        self.rejected_path = self.dir / "rejected.jsonl"
        self.state_path = self.dir / "state.json"
        self.accepted: list[dict[str, Any]] = self._read(self.accepted_path)
        self.rejected: list[dict[str, Any]] = self._read(self.rejected_path)
        self.state: dict[str, Any] = (json.loads(self.state_path.read_text(encoding="utf-8"))
                                      if self.state_path.exists() else {})
        self.counts: dict[str, int] = self.state.get("counts") or {}

    @staticmethod
    def _read(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
        return rows

    def add_accepted(self, row: dict[str, Any]) -> None:
        self.accepted.append(row)
        with self.accepted_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def add_rejected(self, row: dict[str, Any]) -> None:
        self.rejected.append(row)
        with self.rejected_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def bump(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n

    def save_state(self, **pos: Any) -> None:
        self.state.update(pos)
        self.state["counts"] = self.counts
        self.state["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        self.state_path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")


def write_excel(store: Store, path: Path, args: argparse.Namespace) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Artists"
    _write_sheet(ws, ARTIST_COLUMNS, store.accepted[: args.target])
    _write_sheet(wb.create_sheet("Filtered out"), REJECT_COLUMNS, store.rejected)
    c = store.counts
    summary = [
        ("Artists with an email (this file)", min(len(store.accepted), args.target)),
        ("Target", args.target),
        ("Leads checked", c.get("checked", 0)),
        ("Dropped as established, label or giant", c.get("rejected", 0)),
        ("No public email found", c.get("no_email", 0)),
        ("Duplicate or excluded email", c.get("duplicate", 0)),
        ("Errors", c.get("error", 0)),
        ("Filters", f"no Spotify world rank; <= {args.max_listeners:,} monthly listeners; "
                    f"<= {args.max_followers:,} Spotify followers; no playback/film genre; "
                    f"giants list; no label accounts or label email domains"
                    + ("; unknown popularity dropped" if args.drop_unknown else "; unknown popularity kept (Tier = unknown)")),
        ("Locations", ", ".join(args.locations)),
        ("Updated", dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
    ]
    _write_sheet(wb.create_sheet("Summary"), SUMMARY_COLUMNS,
                 [{"Measure": k, "Value": v} for k, v in summary])
    tmp = path.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    try:
        tmp.replace(path)
    except PermissionError:
        _say(f"[warn] {path.name} is open in Excel; latest copy saved as {tmp.name}")


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------


def process_leads(leads: list[dict[str, Any]], *, args, store: Store, spotify: SpotifyLookup,
                  giants: set[str], seen_emails: set[str], hist: dict[str, Any],
                  history_path: str | None, deadline: float, label: str) -> int:
    """Enrich and evaluate leads (optionally in parallel). Returns artists accepted."""
    accepted = 0
    if not leads:
        return 0
    lock = threading.Lock()

    def work(c: dict[str, Any]) -> dict[str, Any]:
        if args.delay:
            time.sleep(args.delay)
        return evaluate(c, args, spotify, giants)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = []
        for c in leads:
            futures.append(pool.submit(work, c))
        for fut in as_completed(futures):
            res = fut.result()
            c = res["cand"]
            with lock:
                store.bump("checked")
                if res.get("enr") is not None:
                    scrape_history.record(hist, c, res["enr"])
                status = res["status"]
                if status == "accepted":
                    row = to_row(res)
                    email = row["Email"].lower()
                    if email in seen_emails or len(store.accepted) >= args.target:
                        store.bump("duplicate")
                    else:
                        seen_emails.add(email)
                        for e in res["emails"]:
                            seen_emails.add(e["email"].lower())
                        store.add_accepted(row)
                        accepted += 1
                        _say(f"   + {len(store.accepted):>4}/{args.target}  {row['Artist Name'][:34]:<34} "
                             f"{row['Email']:<38} [{row['Source']}, {row['Tier']}]")
                elif status == "rejected":
                    store.bump("rejected")
                    stats = res.get("stats") or {}
                    store.add_rejected({
                        "Artist Name": res.get("name") or c.get("name") or "",
                        "Source": c.get("platform") or "", "Tier": res.get("tier") or "",
                        "Reason": res.get("reason") or "",
                        "Monthly Listeners": stats.get("monthly_listeners") or "",
                        "Profile URL": c.get("url") or "",
                    })
                    _say(f"   - dropped {(res.get('name') or '')[:34]:<34} {res.get('reason')}")
                else:
                    store.bump(status)
            if len(store.accepted) >= args.target or time.time() > deadline:
                for f in futures:
                    f.cancel()
                break
    scrape_history.save(history_path, hist)
    _say(f"   [{label}] leads={len(leads)} accepted={accepted} total={len(store.accepted)}/{args.target}")
    return accepted


def run(args: argparse.Namespace) -> int:
    state_dir = Path(args.state_dir) if args.state_dir else STATE_DIR
    store = Store(state_dir)
    excel = Path(args.excel)
    if not excel.is_absolute():
        excel = ROOT / excel
    history_path = args.history or str(state_dir / "scrape_history.json")
    hist = scrape_history.load(history_path)

    giants = {norm_name(n) for n in GIANTS}
    if args.giants_file:
        for line in Path(args.giants_file).read_text(encoding="utf-8").splitlines():
            if line.strip():
                giants.add(norm_name(line))

    seen_emails = {r["Email"].lower() for r in store.accepted}
    for r in store.accepted:
        seen_emails.update(x.strip().lower() for x in (r.get("Other Emails") or "").splitlines() if x.strip())
    excluded = load_emails_from_files(args.exclude)
    seen_emails |= excluded
    if excluded:
        _say(f">> Excluding {len(excluded):,} emails from {len(args.exclude)} file(s) (existing Songdew users etc.)")

    categories = [c for c in (args.category or _CURATED_CATEGORIES) if c != "curated_lists"]
    spotify = SpotifyLookup()
    deadline = time.time() + args.max_hours * 3600 if args.max_hours else float("inf")
    start_round = int(store.state.get("round", 0))
    start_loc = int(store.state.get("location_index", 0))
    start_cat = int(store.state.get("category_index", 0))
    _say(f">> EPK outreach list: target {args.target}, have {len(store.accepted)}. "
         f"Locations={args.locations}, categories={categories}, workers={args.workers}.")
    _say(f">> State: {state_dir}  |  Excel: {excel}")

    stall = 0
    try:
        # --max-rounds counts from where the last run stopped, so re-running always continues.
        last_round = start_round + args.max_rounds
        for rnd in range(start_round, last_round):
            if len(store.accepted) >= args.target or time.time() > deadline:
                break
            before = len(store.accepted)
            genres = chunk(GENRE_POOL, rnd, 4)
            _say(f"\n== Round {rnd + 1} (up to {last_round} this run)  genres={genres}")

            # Verified indie directory, once per round, with a fresh tag set.
            if args.directory and rnd >= start_round and start_loc == 0 and start_cat == 0:
                tags = tuple(chunk(DIRECTORY_TAG_POOL, rnd, 5))
                try:
                    dir_leads, errs = artist_directory.build_candidates(
                        country=args.directory_country, tags=tags, limit_per_tag=args.directory_limit,
                        include_wikidata=rnd == 0, progress=_say)
                except Exception as exc:  # noqa: BLE001
                    dir_leads, errs = [], [str(exc)]
                fresh = [c for c in dir_leads if not scrape_history.is_seen(hist, c)]
                process_leads(fresh[: args.max_leads], args=args, store=store, spotify=spotify,
                              giants=giants, seen_emails=seen_emails, hist=hist,
                              history_path=history_path, deadline=deadline, label=f"directory {tags}")
                write_excel(store, excel, args)

            for li, loc in enumerate(args.locations):
                if rnd == start_round and li < start_loc:
                    continue
                is_india = loc.casefold() == "india"
                for ci, cat in enumerate(categories):
                    if rnd == start_round and li == start_loc and ci < start_cat:
                        continue
                    if len(store.accepted) >= args.target or time.time() > deadline:
                        break
                    _say(f"-- [{loc} / {cat}] searching...")
                    try:
                        res = discover_artists(
                            "", location=loc, cities=list(INDIA_CITIES) if is_india else None,
                            genres=genres, categories=(cat,), region=REGIONS.get(loc.casefold(), "wt-wt"),
                            max_per_query=args.per_query, enrich=False, skip_scraped=True,
                            history_path=history_path, max_listeners=None, variant=rnd,
                        )
                    except Exception as exc:  # noqa: BLE001 — one category never kills the run
                        store.bump("error")
                        _say(f"   [x] search failed: {exc}")
                        continue
                    fresh = [c for c in res.get("candidates") or [] if not scrape_history.is_seen(hist, c)]
                    process_leads(fresh[: args.max_leads], args=args, store=store, spotify=spotify,
                                  giants=giants, seen_emails=seen_emails, hist=hist,
                                  history_path=history_path, deadline=deadline, label=f"{loc} / {cat}")
                    store.save_state(round=rnd, location_index=li, category_index=ci + 1)
                    write_excel(store, excel, args)
                start_cat = 0
            start_loc = 0
            store.save_state(round=rnd + 1, location_index=0, category_index=0)

            gained = len(store.accepted) - before
            stall = stall + 1 if gained == 0 else 0
            _say(f"== Round {rnd + 1} done: +{gained}, total {len(store.accepted)}/{args.target}")
            if stall >= args.stall_limit:
                _say(f"[exhausted] {stall} rounds with no new artists. Add --locations or --category, "
                     "or raise --per-query.")
                break
    except KeyboardInterrupt:
        _say("\n[stop] Interrupted. Progress is saved; run the same command to resume.")
    finally:
        scrape_history.save(history_path, hist)
        store.save_state()
        write_excel(store, excel, args)

    done = min(len(store.accepted), args.target)
    _say(f"\n== {done} artists with an email written to {excel}")
    if done < args.target:
        _say("   Target not reached yet. Run the same command again to continue.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Collect emerging/second-tier artists with a public email for the EPK Award outreach.")
    p.add_argument("--target", type=int, default=2000, help="Artists with an email to collect (default 2000)")
    p.add_argument("--excel", default="epk_outreach_artists.xlsx", help="Output workbook")
    p.add_argument("--locations", nargs="*", default=["India"], help="Countries to search (default India)")
    p.add_argument("--category", nargs="*", default=None, help="Limit to these search categories")
    p.add_argument("--max-listeners", type=int, default=relevance.DEFAULT_LISTENER_CEILING,
                   help="Drop artists above this many Spotify monthly listeners (default 500000)")
    p.add_argument("--max-followers", type=int, default=500_000,
                   help="Drop artists above this many Spotify followers (default 500000)")
    p.add_argument("--min-listeners", type=int, default=0, help="Optionally drop artists below this many monthly listeners")
    p.add_argument("--drop-unknown", action="store_true", help="Drop artists whose popularity can't be checked")
    p.add_argument("--keep-companies", action="store_true",
                   help="Keep names that look like companies (Records, Media, Events, Studio...)")
    p.add_argument("--giants-file", default=None, help="Extra names to exclude, one per line")
    p.add_argument("--exclude", nargs="*", default=[], help="Files whose emails to skip, e.g. a Songdew user export")
    p.add_argument("--verify-mx", action="store_true", help="Drop emails whose domain has no mail server")
    p.add_argument("--workers", type=int, default=1, choices=range(1, 5), metavar="1-4",
                   help="Leads checked in parallel (default 1; more is faster but hits rate limits sooner)")
    p.add_argument("--delay", type=float, default=1.0, help="Seconds each worker waits between artists")
    p.add_argument("--pages", type=int, default=6, help="Website pages crawled per artist")
    p.add_argument("--per-query", type=int, default=30, help="Search results requested per query")
    p.add_argument("--max-leads", type=int, default=80, help="Max leads checked per category per round")
    p.add_argument("--max-rounds", type=int, default=60, help="Max rounds")
    p.add_argument("--stall-limit", type=int, default=3, help="Stop after this many rounds with nothing new")
    p.add_argument("--max-hours", type=float, default=0, help="Stop cleanly after this many hours (0 = no limit)")
    p.add_argument("--no-directory", dest="directory", action="store_false", help="Skip the MusicBrainz/Wikidata directory")
    p.add_argument("--directory-country", default="IN", help="Directory country code (default IN)")
    p.add_argument("--directory-limit", type=int, default=25, help="Directory artists per tag")
    p.add_argument("--state-dir", default=None, help="Where progress is kept (default data/epk_outreach)")
    p.add_argument("--history", default=None, help="Scrape-history file (default inside the state dir)")
    p.add_argument("--reset", action="store_true", help="Start from scratch: clear this run's saved progress")
    args = p.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except (ValueError, OSError):
                pass

    if args.reset:
        d = Path(args.state_dir) if args.state_dir else STATE_DIR
        for name in ("accepted.jsonl", "rejected.jsonl", "state.json", "scrape_history.json"):
            (d / name).unlink(missing_ok=True)
        _say(f"[reset] Cleared saved progress in {d}")
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
