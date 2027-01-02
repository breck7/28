#!/usr/bin/env python3
"""Generate the CopyOn state pages: <site>/<state>/readme.scroll for all 50 states.

Usage (from anywhere):
    python3 scripts/generate.py              # download fresh data, write pages
    python3 scripts/generate.py --offline    # reuse the cached downloads in scripts/.cache
    python3 scripts/generate.py --states hi ca

Then build with:  scroll list | scroll build   (from the site root)

Sources
    State legislators  Open States bulk CSVs   https://data.openstates.org/people/current/<st>.csv
    US Congress        unitedstates/congress-legislators
                       https://unitedstates.github.io/congress-legislators/legislators-current.json
                       https://unitedstates.github.io/congress-legislators/legislators-social-media.json
    Governors          Wikipedia "List of current United States governors" (name, party, term start)
                       National Governors Association governor pages (office phone, website)
                       and NGA social media list (X / other social)
    Captains           each state's own <code>/readme.scroll (stateCaptains block)

Votes already written in a state page are kept
when the page is regenerated, matched by office + name.
"""
import argparse, csv, datetime, email.utils, html, io, json, os, re, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE = os.path.join(HERE, ".cache")
OFFLINE = False

STATES = [
    ("al", "Alabama"), ("ak", "Alaska"), ("az", "Arizona"), ("ar", "Arkansas"), ("ca", "California"),
    ("co", "Colorado"), ("ct", "Connecticut"), ("de", "Delaware"), ("fl", "Florida"), ("ga", "Georgia"),
    ("hi", "Hawaii"), ("id", "Idaho"), ("il", "Illinois"), ("in", "Indiana"), ("ia", "Iowa"),
    ("ks", "Kansas"), ("ky", "Kentucky"), ("la", "Louisiana"), ("me", "Maine"), ("md", "Maryland"),
    ("ma", "Massachusetts"), ("mi", "Michigan"), ("mn", "Minnesota"), ("ms", "Mississippi"), ("mo", "Missouri"),
    ("mt", "Montana"), ("ne", "Nebraska"), ("nv", "Nevada"), ("nh", "New Hampshire"), ("nj", "New Jersey"),
    ("nm", "New Mexico"), ("ny", "New York"), ("nc", "North Carolina"), ("nd", "North Dakota"), ("oh", "Ohio"),
    ("ok", "Oklahoma"), ("or", "Oregon"), ("pa", "Pennsylvania"), ("ri", "Rhode Island"), ("sc", "South Carolina"),
    ("sd", "South Dakota"), ("tn", "Tennessee"), ("tx", "Texas"), ("ut", "Utah"), ("vt", "Vermont"),
    ("va", "Virginia"), ("wa", "Washington"), ("wv", "West Virginia"), ("wi", "Wisconsin"), ("wy", "Wyoming"),
]

# Chamber names as each state calls them: (upper house, lower house)
CHAMBERS = {code: ("State Senate", "State House") for code, _ in STATES}
for code in ("ca", "nv", "nj", "ny", "wi"):
    CHAMBERS[code] = ("State Senate", "State Assembly")
for code in ("md", "va", "wv"):
    CHAMBERS[code] = ("State Senate", "House of Delegates")
CHAMBERS["ne"] = ("Legislature", None)  # Nebraska is unicameral; members are senators.

NGA_SLUGS = {name: name.lower().replace(" ", "-") for _, name in STATES}

# Governor office details that the NGA pages do not list, taken from the official governor websites.
GOVERNOR_OVERRIDES = {
    # NGA still listed the previous governors for MI and NM on Jan 1, 2027, so use the official sites.
    "mi": {"website": "https://www.michigan.gov/gov", "email": "https://www.michigan.gov/gov/benson/contact"},
    "nm": {"website": "https://www.governor.nm.gov/", "phone": "505-476-2200", "social": "@govhaaland"},
    "nj": {"website": "https://www.nj.gov/governor/", "social": "@GovSherrillNJ"},
    "va": {"website": "https://www.governor.virginia.gov/", "phone": "804-786-2211"},
    "fl": {"website": "https://www.flgov.com/"},
}

FIELDS = ["office", "district", "phone", "email", "social", "website", "vote"]
KEEP_FIELDS = ["vote"]


def fetch(url, name):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, name)
    if OFFLINE and os.path.exists(path):
        return open(path, "rb").read(), cached_date(path)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (CopyOn site generator)"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = resp.read()
        lm = resp.headers.get("Last-Modified")
    with open(path, "wb") as f:
        f.write(data)
    stamp = datetime.date.today()
    if lm:
        try:
            stamp = email.utils.parsedate_to_datetime(lm).date()
        except Exception:
            pass
    with open(path + ".date", "w") as f:
        f.write(stamp.isoformat())
    return data, stamp


def cached_date(path):
    try:
        return datetime.date.fromisoformat(open(path + ".date").read().strip())
    except Exception:
        return datetime.date.fromtimestamp(os.path.getmtime(path))


def clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def fmt_date(d):
    return f"{d.strftime('%B')} {d.day}, {d.year}"


# ---------- captains ----------

def load_captains():
    """Captains live in each state's own readme.scroll (the stateCaptains block). Keep them as written."""
    captains = {}
    for code in sorted(os.listdir(ROOT)):
        path = os.path.join(ROOT, code, "readme.scroll")
        if not os.path.isfile(path):
            continue
        lines = open(path, encoding="utf-8").read().split("\n")
        starts = [i for i, l in enumerate(lines) if l.startswith("stateCaptains ")]
        if not starts:
            continue
        state = lines[starts[0]][len("stateCaptains "):].strip()
        current = None
        for line in lines[starts[0] + 1:]:
            if not line.startswith(" "):
                break
            if line.startswith(" captain "):
                current = {"name": line[len(" captain "):].strip()}
                if not current["name"].lower() == "to be announced":
                    captains.setdefault(state.lower(), []).append(current)
            elif line.startswith("  ") and current is not None:
                key, _, value = line.strip().partition(" ")
                if key in ("xHandle", "email", "phone"):
                    current[key] = value.strip()
    return captains


# ---------- congress ----------

def continuous_start(terms):
    """Start of the current uninterrupted stretch in the current chamber."""
    last = terms[-1]
    start = last["start"]
    for prev, cur in zip(reversed(terms[:-1]), reversed(terms)):
        if prev["type"] != last["type"] or cur["type"] != last["type"]:
            break
        gap = (datetime.date.fromisoformat(cur["start"]) - datetime.date.fromisoformat(prev["end"])).days
        if gap > 10:
            break
        start = prev["start"]
    return start


def congress_reps(code, legislators, social):
    out = []
    for p in legislators:
        t = p["terms"][-1]
        if t["state"].lower() != code:
            continue
        s = social.get(p["id"].get("bioguide"), {})
        handle = ""
        if s.get("twitter"):
            handle = "@" + s["twitter"]
        elif s.get("facebook"):
            handle = "https://www.facebook.com/" + s["facebook"]
        elif s.get("instagram"):
            handle = "https://www.instagram.com/" + s["instagram"]
        if t["type"] == "sen":
            office, district = "US Senate", "Statewide"
        else:
            office = "US House"
            d = t.get("district", 0)
            district = "At-large" if not d else f"District {d}"
        party = t.get("party", "")
        party = {"Democrat": "Democratic"}.get(party, party)
        out.append({
            "name": clean(p["name"].get("official_full") or f"{p['name']['first']} {p['name']['last']}"),
            "office": office,
            "party": party,
            "district": district,
            "inOfficeSince": continuous_start(p["terms"]),
            "termEnds": t.get("end", ""),
            "phone": clean(t.get("phone")),
            "email": clean(t.get("contact_form")),
            "social": handle,
            "website": clean(t.get("url")),
            "_rank": 0 if t["type"] == "sen" else 1,
            "_district": t.get("district", 0) or 0,
        })
    out.sort(key=lambda r: (r["_rank"], r["_district"], r["name"]))
    return out


# ---------- governors ----------

def text_of(fragment):
    fragment = re.sub(r"<style.*?</style>|<script.*?</script>", "", fragment, flags=re.S)
    return clean(html.unescape(re.sub(r"<[^>]+>", " ", fragment)))


def parse_wiki_governors(page):
    tables = re.findall(r"<table[^>]*wikitable.*?</table>", page, re.S)
    result = {}
    rows = re.findall(r"<tr.*?</tr>", tables[0], re.S)
    for row in rows[1:]:
        cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)
        if len(cells) < 8:
            continue
        state = text_of(cells[0]).split(" (")[0]
        name = text_of(cells[2])
        party = text_of(cells[4])
        party = re.sub(r"\[.*?\]", "", party).strip()
        start = text_of(cells[7])  # cells[6] is prior experience; a colour cell sits before party
        result[state] = {"name": name, "party": party, "start": start}
    return result


def parse_date(text):
    try:
        return datetime.datetime.strptime(text, "%B %d, %Y").date().isoformat()
    except Exception:
        return ""


def nga_governor(code, name):
    slug = NGA_SLUGS[name]
    try:
        page, _ = fetch(f"https://www.nga.org/governors/{slug}/", f"nga-{code}.html")
    except Exception as e:
        print("  NGA fetch failed", code, e)
        return {}
    page = page.decode("utf-8", "replace")
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    title = html.unescape(title.group(1)).split(" - ")[0].strip() if title else ""
    text = text_of(page.replace("</p>", "\n").replace("<br>", "\n"))
    lines = [clean(html.unescape(re.sub(r"<[^>]+>", "", l))) for l in re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S).split("\n")]
    lines = [l for l in lines if l]
    phone = ""
    for i, l in enumerate(lines):
        if l in ("Phone", "Office Phone") and i + 1 < len(lines):
            phone = lines[i + 1]
            break
    phone = phone.replace(".", "-").replace("/", "-")
    site = ""
    m = re.search(r'href="([^"]+)"[^>]*>\s*Gover?nor\'s Website', page)
    if m:
        site = html.unescape(m.group(1))
    return {"name": title, "phone": phone, "website": site}


def nga_social():
    page, _ = fetch("https://www.nga.org/governors/social/", "nga-social.html")
    page = page.decode("utf-8", "replace")
    result = {}
    for row in re.findall(r"<tr.*?</tr>", page, re.S):
        cells = re.findall(r"<td>(.*?)</td>", row, re.S)
        if len(cells) < 3:
            continue
        state = text_of(cells[0])
        links = [(html.unescape(h), text_of(b)) for h, b in re.findall(r'href="([^"]+)"[^>]*>(.*?)</a>', cells[2], re.S)]
        result[state] = {"governor": text_of(cells[1]).replace("Gov. ", ""), "links": links}
    return result


def governor_rep(code, name, wiki, social):
    info = dict(wiki.get(name, {}))
    rep = {"name": info.get("name", ""), "office": "Governor", "party": info.get("party", ""), "district": "Statewide",
           "inOfficeSince": parse_date(info.get("start", "")), "phone": "", "website": "", "social": "", "email": ""}
    nga = nga_governor(code, name)
    same = nga.get("name") and rep["name"] and nga["name"].split()[-1] == rep["name"].split()[-1]
    if same:
        rep["phone"] = nga.get("phone", "")
        rep["website"] = nga.get("website", "")
    else:
        print(f"  note: NGA lists '{nga.get('name')}' for {name}; using Wikipedia's '{rep['name']}' and official-site details")
    soc = social.get(name)
    if soc and rep["name"] and soc["governor"].split()[-1] == rep["name"].split()[-1]:
        links = soc["links"]
        pick = None
        for h, label in links:
            if label.lower() == "twitter" or re.match(r"https?://(www\.)?(x|twitter)\.com/", h):
                pick = h
                break
        if not pick:
            for h, label in links:
                if label.lower() in ("facebook", "instagram", "bluesky"):
                    pick = h
                    break
        if pick:
            m = re.match(r"https?://(?:www\.)?(?:x|twitter)\.com/([^/?#]+)", pick)
            rep["social"] = "@" + m.group(1) if m else pick.split("?")[0]
        if not rep["website"]:
            for h, label in links:
                if label.lower() == "website":
                    rep["website"] = h
    for k, v in GOVERNOR_OVERRIDES.get(code, {}).items():
        if not rep.get(k):
            rep[k] = v
    return rep


# ---------- state legislators ----------

SOCIAL_HOSTS = {"facebook": "https://www.facebook.com/", "instagram": "https://www.instagram.com/", "youtube": "https://www.youtube.com/"}


def social_url(kind, value):
    value = clean(value)
    if not value:
        return ""
    if value.startswith("http"):
        return value
    if " " in value:
        return ""  # a display name, not a handle
    if kind == "twitter":
        return "@" + value.lstrip("@")
    return SOCIAL_HOSTS[kind] + value.lstrip("@")


def pick_website(links):
    links = [l.strip() for l in (links or "").split(";") if l.strip()]
    if not links:
        return ""
    gov = [l for l in links if ".gov" in l]
    pool = gov or [l for l in links if not re.search(r"facebook|twitter|instagram|linkedin|youtube|ballotpedia|wikipedia|votesmart", l)]
    if not pool:
        return ""
    current = [l for l in pool if "year=" not in l]
    return (current or pool)[0]


def district_sort_key(d):
    m = re.search(r"\d+", d or "")
    return (0, int(m.group(0)), d) if m else (1, 0, d or "")


def state_reps(code, csv_bytes):
    rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8"))))
    upper_name, lower_name = CHAMBERS[code]
    out = []
    for r in rows:
        chamber = r["current_chamber"]
        if chamber in ("upper", "legislature"):
            office, rank = upper_name, 3
        elif chamber == "lower":
            office, rank = lower_name, 4
        else:
            print("  unknown chamber", code, chamber, r["name"])
            continue
        d = clean(r["current_district"])
        if code == "me" and chamber == "lower" and d and not d.isdigit():
            district = d  # tribal representatives
        elif d:
            district = f"District {d}"
        else:
            district = ""
        social = social_url("twitter", r["twitter"]) or social_url("facebook", r["facebook"]) \
            or social_url("instagram", r["instagram"]) or social_url("youtube", r["youtube"])
        email = clean(r["email"])
        out.append({
            "name": clean(r["name"]),
            "office": office,
            "party": clean(r["current_party"]),
            "district": district,
            "phone": clean(r["capitol_voice"]) or clean(r["district_voice"]),
            "email": email,
            "social": social,
            "website": pick_website(r["links"]),
            "_rank": rank,
            "_dkey": district_sort_key(d),
        })
    out.sort(key=lambda r: (r["_rank"], r["_dkey"], r["name"]))
    return out


# ---------- writing ----------

def read_existing(path):
    """Return {(office, name): {field: value}} from flat ScrollSet records or legacy rep blocks."""
    kept = {}
    if not os.path.exists(path):
        return kept
    records = []
    current = None
    legacy = False
    for line in open(path, encoding="utf-8"):
        raw = line.rstrip("\n")
        if raw.startswith("id "):
            current = {"name": raw[3:].strip()}
            records.append(current)
            legacy = False
            continue
        if raw.startswith("rep "):
            current = {"name": raw[4:].strip()}
            records.append(current)
            legacy = True
            continue
        if current is None or not raw.strip() or raw.lstrip().startswith("//"):
            continue
        key, _, value = raw.strip().partition(" ")
        if legacy:
            if raw.startswith(" "):
                current[key] = value.strip()
            else:
                current = None
        elif not raw.startswith(" ") and key in FIELDS:
            current[key] = value.strip()
        elif not raw.startswith(" "):
            current = None
    for record in records:
        if record.get("office"):
            kept[(record["office"], record["name"])] = record
    return kept


def scroll_value(v):
    return clean(v)


def write_state(code, name, captains, reps, dates):
    folder = os.path.join(ROOT, code)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "readme.scroll")
    kept = read_existing(path)
    lines = [
        f"// CopyOn {name}: state captains and representatives.",
        "// Generated by scripts/generate.py. Human-entered votes are kept on regeneration.",
        "",
        f"title CopyOn {name}: Captains and Representatives",
        f"description CopyOn {name}: the CopyOn captain(s) for {name} and every representative for {name}, from the U.S. Senate to the state legislature, with contact details.",
        "keywords 28th amendment, copyon, " + name.lower() + ", captains, representatives",
        "",
        "../reps.parsers",
        "../stateHeader.scroll",
        "",
        f"stateCaptains {name}",
    ]
    for c in captains.get(name.lower(), []):
        lines.append(f" captain {c.get('name', '')}".rstrip())
        for k in ("xHandle", "email", "phone"):
            if c.get(k):
                lines.append(f"  {k} {c[k]}")
    lines += ["", "ourPlan", "", "container 1320px", " addClass reps-section", " id representatives", "",
              "Representatives", " tag h2", "",
              f"{name}'s representatives: U.S. senators, U.S. House members, the governor, and every member of the state legislature. Click a column heading to sort, or use the search box and office filters.",
              ""]
    for r in reps:
        old = kept.get((r["office"], r["name"]), {})
        lines.append(f"id {scroll_value(r['name'])}")
        for f in FIELDS:
            if f == "hometown":
                v = old.get(f) or r.get(f, "")
            elif f in KEEP_FIELDS:
                v = old.get(f) or ("Unknown" if f == "vote" else "")
            else:
                v = r.get(f, "")
            v = scroll_value(v)
            if v:
                lines.append(f"{f} {v}")
        lines.append("")
    lines += ["repTable", "", f"dataAsOf {fmt_date(max(dates.values()))}"]
    lines += [
        f" source Open States (state legislators, updated {fmt_date(dates['openstates'])}) https://openstates.org/",
        f" source unitedstates/congress-legislators (Congress, updated {fmt_date(dates['congress'])}) https://github.com/unitedstates/congress-legislators",
        f" source Wikipedia list of current governors https://en.wikipedia.org/wiki/List_of_current_United_States_governors",
        f" source National Governors Association (governor contact details) https://www.nga.org/governors/",
        "",
        "clearStack",
        "",
        "stateFooter",
        "",
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def main():
    global OFFLINE
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="reuse cached downloads in scripts/.cache")
    ap.add_argument("--states", nargs="*", help="only these lowercase postal codes")
    args = ap.parse_args()
    OFFLINE = args.offline

    captains = load_captains()
    congress_bytes, congress_date = fetch("https://unitedstates.github.io/congress-legislators/legislators-current.json", "legislators-current.json")
    social_bytes, _ = fetch("https://unitedstates.github.io/congress-legislators/legislators-social-media.json", "legislators-social-media.json")
    legislators = json.loads(congress_bytes)
    social = {s["id"].get("bioguide"): s["social"] for s in json.loads(social_bytes)}
    wiki_bytes, _ = fetch("https://en.wikipedia.org/wiki/List_of_current_United_States_governors", "governors.html")
    wiki = parse_wiki_governors(wiki_bytes.decode("utf-8", "replace"))
    gov_social = nga_social()

    summary = []
    for code, name in STATES:
        if args.states and code not in args.states:
            continue
        os_bytes, os_date = fetch(f"https://data.openstates.org/people/current/{code}.csv", f"openstates-{code}.csv")
        reps = congress_reps(code, legislators, social)
        reps.append(governor_rep(code, name, wiki, gov_social))
        reps += state_reps(code, os_bytes)
        dates = {"openstates": os_date, "congress": congress_date}
        write_state(code, name, captains, reps, dates)
        counts = {}
        for r in reps:
            counts[r["office"]] = counts.get(r["office"], 0) + 1
        summary.append((code, len(reps), counts))
        print(code, len(reps), counts)
    with open(os.path.join(CACHE, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)


if __name__ == "__main__":
    main()
