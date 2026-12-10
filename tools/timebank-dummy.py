#!/usr/bin/env python3
"""timebank-dummy — write test exchanges into real member ledgers, and clear them again.

Runs on the Pi5, with Marvin's own code, so a test transaction is built exactly as
a real one: Marvin's build_page, ledger_line, period_page and add_ledger_line.
Reconciled exchanges are written the way the Ledger Verification Tool's Reconcile
writes them: a fork of the page on the other side's site, and a line linking the
original page.

Every write is recorded in a manifest, one per batch, in ~/timebank-dummy/:
pages created, and lines added to pages that already existed. Clear reads the
manifest and undoes exactly that:

  - a page the batch created is moved to the site's recycle folder, unless
    someone has edited it since (a journal entry not from this batch) — then it
    is left and reported;
  - a line the batch added to an existing page is removed with a journal edit;
  - the sites are reindexed.

  ~/.venvs/marvin/bin/python timebank-dummy.py seed  [--batch NAME] [--dry-run]
  ~/.venvs/marvin/bin/python timebank-dummy.py clear  --batch NAME  [--dry-run]
  ~/.venvs/marvin/bin/python timebank-dummy.py list

Every page and journal entry it writes carries the provenance
"timebank-dummy <batch>", and every transaction page opens with a Test Data note.
"""
import argparse
import copy
import datetime as dt
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.expanduser("~/marvin"))
from marvin import fedwiki, thankyou as T  # noqa: E402

# TIMEBANK_FARM points at a copy of the farm, for a rehearsal: no reindex then
FARM = os.environ.get("TIMEBANK_FARM") or os.path.expanduser("~/.wiki")
STATE = os.environ.get("TIMEBANK_STATE") or os.path.expanduser("~/timebank-dummy")
REHEARSAL = bool(os.environ.get("TIMEBANK_FARM"))
T.FARM = FARM


def reindex(site):
    if REHEARSAL:
        fedwiki.delete_indexes(os.path.join(FARM, site))
        return "(rehearsal: indexes deleted, not rebuilt)"
    return T.reindex(site)
DOC_SITE = "ledger.timebank.private.fish"   # home of [[Test Ledger Data]]

LEDGERS = {
    "david": ("https", "ledger.timebank.private.fish", "davids-ledger", "David"),
    "daniella": ("https", "daniella.timebank.live", "daniellas-ledger", "Daniella"),
    "max": ("https", "max.timebank.live", "maxs-ledger", "Max"),
    "mitch": ("https", "mitch.timebank.live", "mitchs-ledger", "Mitch"),
}

# (date, giver, receiver, hours, what, detail, kind, state[, other side's hours])
#   kind  thanks — written by the receiver; invoice — written by the giver
#   state reconciled — the other side forked the page and froze the line in
#         awaiting   — nothing on the other side yet
#         dialogue   — the other side forked the page but has not logged it
#         disputed   — the other side logged a different amount
EXCHANGES = [
    ("2026-11-03", "max", "daniella", 2, "fixing the bike",
     "Trued the back wheel, new brake pads, and a lesson in doing it next time.", "thanks", "reconciled"),
    ("2026-11-05", "mitch", "david", 3, "domain set-up for the retreat",
     "Registered the retreat's names, pointed them at the Pi5 and wrote down how.", "invoice", "reconciled"),
    ("2026-11-08", "daniella", "max", 1.5, "proofreading the funding bid",
     "A first pass through the bid: tense, tone and the budget table.", "invoice", "reconciled"),
    ("2026-11-12", "david", "mitch", 2, "a Pi5 install walkthrough",
     "Flashed a card together and went through the farm set-up step by step.", "thanks", "reconciled"),
    ("2026-11-14", "daniella", "david", 4, "cooking for the retreat",
     "Soup and bread for twelve on the first evening.", "thanks", "reconciled"),
    ("2026-11-15", "max", "mitch", 1, "photographs of the retreat",
     "Twenty photographs, picked and resized for the wiki.", "invoice", "reconciled"),
    ("2026-11-19", "mitch", "daniella", 2.5, "moving furniture",
     "Two trips with the van and the heavy shelves up the stairs.", "thanks", "reconciled"),
    ("2026-11-22", "david", "max", 1, "the Signal group set-up",
     "Made the group, added everyone and wrote the welcome message.", "invoice", "awaiting"),
    ("2026-11-26", "daniella", "mitch", 3, "facilitating the planning call",
     "Held the agenda, kept time and wrote up the actions.", "invoice", "dialogue"),
    ("2026-11-28", "max", "david", 6, "ledger badge mock-ups",
     "Three rounds of sketches for the balance badge, the last one in colour.", "invoice", "reconciled"),
    ("2026-12-01", "mitch", "max", 0.5, "a lift to the station",
     "", "thanks", "awaiting"),
    ("2026-12-02", "david", "daniella", 2, "transcribing voice notes",
     "Twelve voice notes from the retreat, transcribed and named.", "invoice", "reconciled"),
    ("2026-12-03", "daniella", "max", 2, "proofreading the funding bid",
     "The second pass, after the budget changed.", "invoice", "awaiting"),
    ("2026-12-04", "max", "daniella", 3, "garden clearing",
     "Cut back the brambles and took four bags to the tip.", "thanks", "disputed", 2.5),
    ("2026-12-04", "mitch", "david", 1.5, "a review of the Caddy config",
     "Read through the site blocks and caught two typos.", "thanks", "awaiting"),
]


def ref(key):
    scheme, site, slug, _ = LEDGERS[key]
    return {"scheme": scheme, "site": site, "slug": slug, "url": f"{scheme}://{site}/view/{slug}"}


def name(key):
    return LEDGERS[key][3]


def ledger_title(key):
    return f"{name(key)}'s Ledger"


def page_path(site, slug):
    return os.path.join(FARM, site, "pages", slug)


def plan_for(x):
    date, giver, receiver, hours, what, detail, kind, state = x[:8]
    writer = receiver if kind == "thanks" else giver
    other = giver if kind == "thanks" else receiver
    u = {"kind": kind, "who": name(other), "what": what, "detail": detail or None, "date": date,
         "amount": hours, "unit": "hours", "agreed": None, "surplus": None,
         "category": None, "start": None, "end": None, "expenses": None}
    title = (f"{what[0].upper() + what[1:]} from {name(giver)}" if kind == "thanks"
             else f"{what[0].upper() + what[1:]} for {name(receiver)}")
    return {"u": u, "site": ref(writer)["site"], "ledger": ref(writer), "ledger_title": ledger_title(writer),
            "giver": ref(giver), "giver_title": ledger_title(giver),
            "receiver": ref(receiver), "receiver_title": ledger_title(receiver),
            "other": ref(other), "other_title": ledger_title(other),
            "title": title, "sender": name(writer), "source": "test data",
            "message": "(test data: no one sent this to Marvin)", "chat_kind": "test"}


def test_note(batch):
    return fedwiki.make_item(
        f"**Test data.** This exchange is made up, written by timebank-dummy (batch {batch}) for the group "
        f"to explore the ledgers with. No one sent it to Marvin. It is cleared with the rest of its batch: "
        f"see [[Test Ledger Data]].")


def mark_page(page, batch, site_of_page=None):
    """Marvin's page, with the made-up quote replaced by the Test Data note."""
    story = page["story"]
    cut = next((k for k, i in enumerate(story) if (i.get("text") or "").startswith("# Where it came from")), None)
    end = next((k for k, i in enumerate(story) if (i.get("text") or "").startswith("# Sign-off")), None)
    if cut is not None and end is not None:
        del story[cut:end]
    lead = story[0]
    lead["text"] = re.sub(r"Marvin wrote this page on (.+?)'s site after reading it back in the chat\.",
                          r"timebank-dummy wrote this page on \1's site, as Marvin would.", lead.get("text") or "")
    story.insert(0, test_note(batch))
    # Marvin seeds the journal with a fork event per site the page's internal
    # links name; keep those, and add the home of [[Test Ledger Data]]
    sites = [e["site"] for e in page.get("journal", []) if e.get("type") == "fork" and e.get("site")]
    page["journal"] = [{"type": "create", "item": {"title": page["title"], "story": copy.deepcopy(story)},
                        "date": int(time.time() * 1000), "provenance": f"timebank-dummy {batch}"}]
    for site in sites + [DOC_SITE]:
        if site != site_of_page:
            fedwiki.seed_fork(page, site)
    return page


class Batch:
    def __init__(self, name, dry):
        self.name, self.dry = name, dry
        self.created = []   # [site, slug]
        self.lines = []     # [site, slug, line]
        self.pages = {}     # (site, slug) -> page, written at the end
        self.sites = set()

    def load(self, site, slug):
        if (site, slug) in self.pages:
            return self.pages[(site, slug)]
        p = page_path(site, slug)
        return fedwiki.load_page(p) if os.path.exists(p) else None

    def create(self, site, slug, page):
        assert not os.path.exists(page_path(site, slug)) and (site, slug) not in self.pages, (site, slug)
        self.pages[(site, slug)] = page
        self.created.append([site, slug])
        self.sites.add(site)

    def add_line(self, site, slug, page, line, date):
        item = T.add_ledger_line(page, line, date)
        assert item, f"no ledger on {site}/{slug}"
        fedwiki.add_journal(page, "edit", item, provenance=f"timebank-dummy {self.name}")
        self.pages[(site, slug)] = page
        if [site, slug] not in self.created:
            self.lines.append([site, slug, line])
        self.sites.add(site)

    def period(self, key, date):
        site = ref(key)["site"]
        summary = self.load(site, ref(key)["slug"])
        path, page, new = T.period_page(os.path.join(FARM, site), summary, date)
        slug = os.path.basename(path)
        if (site, slug) in self.pages:
            return site, slug, self.pages[(site, slug)]
        if new:
            page["journal"][0]["provenance"] = f"timebank-dummy {self.name}: a new month for this ledger"
            self.create(site, slug, page)
        return site, slug, page


def seed(args):
    b = Batch(args.batch, args.dry_run)
    out = os.path.join(STATE, f"{b.name}.json")
    if os.path.exists(out):
        sys.exit(f"batch {b.name} exists: clear it first, or pick another --batch")
    for x in EXCHANGES:
        date, giver, receiver, hours, what, detail, kind, state = x[:8]
        p = plan_for(x)
        slug = fedwiki.as_slug(p["title"])
        writer = receiver if kind == "thanks" else giver
        other = giver if kind == "thanks" else receiver
        site = p["site"]
        existing = b.load(site, slug)
        if existing and T.same_parties(existing, p):
            # another occasion of the same work: Marvin's recurrence
            added = T.occasion_items(p)
            at = next((k for k, i in enumerate(existing["story"])
                       if (i.get("text") or "").startswith(("# Watched by", "# See"))), len(existing["story"]))
            after = existing["story"][at - 1]["id"] if at else None
            for item in added:
                if item.get("type") == "markdown" and "test data" in (item.get("text") or ""):
                    item["text"] = f"{detail or what} (Test data, batch {b.name}.)"
                fedwiki.add_journal(existing, "add", item, after=after, provenance=f"timebank-dummy {b.name}")
                existing["story"].insert(at, item)
                at += 1
                after = item["id"]
            b.pages[(site, slug)] = existing
            if [site, slug] not in b.created:
                sys.exit(f"{site}/{slug} exists and is not this batch's: refusing to add to it")
        else:
            assert not existing, f"{site}/{slug} exists"
            b.create(site, slug, mark_page(T.build_page(p), b.name, site))
        # the writer's line, as Marvin writes it
        psite, pslug, period = b.period(writer, date)
        b.add_line(psite, pslug, period, T.ledger_line(p), date)
        print(f"{date}  {name(giver):8} → {name(receiver):8} {hours:>4g} h  {p['title']:42} {kind:7} {state}")
        if state == "awaiting":
            continue
        # the other side: fork the page (Reconcile, or a fork to comment)
        osite = ref(other)["site"]
        if b.load(osite, slug) is None:
            fork = copy.deepcopy(b.pages[(site, slug)])
            fork["journal"].append({"type": "fork", "site": site, "date": int(time.time() * 1000)})
            b.create(osite, slug, fork)
        if state == "dialogue":
            continue
        # the line Reconcile freezes in: it links the page where it was written,
        # and names the writer's ledger; a disputed one logs a different amount
        logged = x[8] if state == "disputed" else hours
        direction = "for" if other == giver else "from"
        line = (f"{date} [https://{site}/view/{slug} {p['title']}] {direction} "
                f"[{ref(writer)['url']} {ledger_title(writer)}]: {T._amount_text(logged, 'hours')}")
        osite2, oslug, operiod = b.period(other, date)
        b.add_line(osite2, oslug, operiod, line, date)
    manifest = {"batch": b.name, "seeded": dt.datetime.now().isoformat(timespec="seconds"),
                "created": b.created, "lines": b.lines, "sites": sorted(b.sites)}
    print(f"\n{len(b.created)} pages created, {len(b.lines)} lines added to existing pages, "
          f"on {len(b.sites)} sites")
    if b.dry:
        print("dry run: nothing written")
        return
    os.makedirs(STATE, exist_ok=True)
    json.dump(manifest, open(out, "w"), indent=2)
    for (site, slug), page in b.pages.items():
        fedwiki.save_page(page_path(site, slug), page)
    for site in sorted(b.sites):
        print(site, "sitemap", reindex(site))
    print("manifest", out)


def ours(page, batch):
    """True when every journal entry is from this batch (or a fork of its pages)."""
    for e in page.get("journal", []):
        if e.get("type") == "fork":
            continue
        if not str(e.get("provenance", "")).startswith(f"timebank-dummy {batch}"):
            return False
    return True


def clear(args):
    path = os.path.join(STATE, f"{args.batch}.json")
    m = json.load(open(path))
    kept, sites = [], set(m["sites"])
    for site, slug, line in m["lines"]:
        f = page_path(site, slug)
        page = fedwiki.load_page(f)
        hit = False
        for item in page["story"]:
            if item.get("type") != "timebank":
                continue
            lines = (item.get("text") or "").split("\n")
            if line in [l.strip() for l in lines]:
                item["text"] = "\n".join(l for l in lines if l.strip() != line)
                fedwiki.add_journal(page, "edit", item, provenance=f"timebank-dummy clear {args.batch}")
                hit = True
                break
        print(("remove line" if hit else "line gone  "), site, slug, line[:70])
        if hit and not args.dry_run:
            fedwiki.save_page(f, page)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    for site, slug in m["created"]:
        f = page_path(site, slug)
        if not os.path.exists(f):
            print("page gone  ", site, slug)
            continue
        if not ours(fedwiki.load_page(f), args.batch):
            kept.append(f"{site}/{slug}")
            print("KEPT (edited since)", site, slug)
            continue
        print("recycle    ", site, slug)
        if not args.dry_run:
            rdir = os.path.join(FARM, site, "recycle")
            os.makedirs(rdir, exist_ok=True)
            shutil.move(f, os.path.join(rdir, f"{slug}.dummy-{stamp}"))
            adir = os.path.join(FARM, site, "assets", slug)
            if os.path.isdir(adir):
                shutil.move(adir, os.path.join(rdir, f"assets-{slug}.dummy-{stamp}"))
    if args.dry_run:
        print("dry run: nothing changed")
        return
    for site in sorted(sites):
        print(site, "sitemap", reindex(site))
    if kept:
        print("left in place, edited since the seed:", ", ".join(kept))
    os.rename(path, path.replace(".json", f".cleared-{stamp}.json"))
    print("cleared", args.batch)


def listing(_):
    for f in sorted(os.listdir(STATE)) if os.path.isdir(STATE) else []:
        m = json.load(open(os.path.join(STATE, f)))
        state = "cleared" if ".cleared-" in f else "live"
        print(f"{m['batch']:24} {state:8} seeded {m['seeded']}  {len(m['created'])} pages, {len(m['lines'])} lines")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["seed", "clear", "list"])
    ap.add_argument("--batch", default=f"dummy-{dt.date.today().isoformat()}")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    {"seed": seed, "clear": clear, "list": listing}[a.cmd](a)
