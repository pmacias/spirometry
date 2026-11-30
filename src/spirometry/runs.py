"""Run tables: parse the raw export into Parquet tables plus a DuckDB file of views.

Two inputs. Pages (the default): sts2_snapshot/page_*.jsonl.gz (gzipped JSONL, one raw run
per line), one page per worker process, one Parquet file per page per table:

    <out>/runs/page_NNNNN.parquet         one row per record (co-op copies kept)
    <out>/run_players/page_NNNNN.parquet  one row per record x player
    <out>/card_offers/page_NNNNN.parquet  one row per card in card_choices (every source)
    <out>/shop_offers/page_NNNNN.parquet  shop offers: solo shelf + rebuilt purchases; co-op raw
    <out>/build_info.parquet              parser version, build time, counts
    <out>/runs.duckdb                     views over the Parquet files (absolute paths),
                                          plus runs_dedup, card_offers_dedup, primary_offers
                                          (one record per run_key), and offers_with_version
                                          (primary_offers joined to reference/card_versions.csv)
                                          when that file exists

Per-build files (parser 1.8.0, --builds-dir): <dir>/<build_id>.jsonl.gz as
scripts/fetch_builds.py saves them. Each file is split into parts of --part-size lines (default
1,000, the old page size); the main process streams the file and hands parts to the workers,
one Parquet file per part per table:

    <out>/<table>/<build_id>.part_NNNNN.parquet

Base tables keep every row and carry flags; filtering happens in the views. With pages,
source_page is the page file's number and source_line the record's 0-based line in it. With
per-build files, source_file is the build file's name and source_line the record's 0-based
line in the whole file (not in the part; the part is source_line // part_size). Exact repeats
of a record (same run_hash, e.g. pages downloaded twice) are dropped, keeping the first by
(source_page or source_file, source_line), and counted in build_info. Column definitions:
notes/run_schema.md and the decision log in PLAN.md.

Sealed builds (spirometry.blind: after v0.107.1, and any build_id that isn't a version) are
skipped, file by file and record by record, and counted in build_info, unless
--include-sealed. Reproducing a pre-1.8.0 page build exactly (the 2,071-page snapshot holds
v0.108.0-v0.111.0 records) needs --include-sealed.

Player IDs (Steam IDs in co-op) and the uploader's player_token are replaced by a keyed hash
(HMAC-SHA256, first 16 hex characters). The key comes from the SPIROMETRY_SALT environment
variable or the git-ignored file .spirometry_salt in the working directory; `init-salt`
creates that file. Keep the key: a new key gives new hashes. Solo player id 1 stays '1'.

Usage (from the repo root):
    python -m spirometry.runs init-salt                  # once: create .spirometry_salt
    python -m spirometry.runs build [--snapshot sts2_snapshot] [--out data/runs]
                                    [--workers N] [--pages N] [--include-sealed]
    python -m spirometry.runs build --builds-dir sts2_builds/2026-11-30 [--out data/runs_v2]
                                    [--part-size 1000] [--max-parts N] [--workers N]
"""
import argparse, concurrent.futures, csv, datetime, gzip, hashlib, hmac, json, os
import itertools, pathlib, re, secrets, shutil, sys, time

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from spirometry import blind

PARSER_VERSION = "1.8.0"
REF = pathlib.Path("reference")
SALT_ENV = "SPIROMETRY_SALT"
SALT_FILE = pathlib.Path(".spirometry_salt")
TABLES = ["runs", "run_players", "card_offers", "shop_offers"]
PAGE_RE = re.compile(r"page_(\d+)\.jsonl\.gz$")
BUILD_FILE_SUFFIX = ".jsonl.gz"
PART_SIZE = 1000               # lines per part of a per-build file (the old page size)

LASTING_CANDY = "RELIC.LASTING_CANDY"
# Reward screens that get set_idx; event_combat = a ? event that turned into a fight
# (rooms [event, monster]), whose list is the fight's reward (event cards go to cards_gained).
# primary_offers takes the same sources. A tuple, so its repr is a SQL list.
COMBAT_SOURCES = ("combat", "elite", "boss", "event_combat")
# Mod markers: a quoted id with a '-' ("CARD.MULTIPLAYEREXPANDED-VULTURE"), BaseLib's
# save_dict_* keys, a mod modifier, a character outside the five real ones
# (CHARACTER.WATCHER has no '-'), an enchantment outside the game's list
# (ENCHANTMENT.RUNE_OF_CORRUPTION), on any card or in cards_enchanted, or an event,
# encounter or monster id outside the game's lists (EVENT.NINE_TAILED_FOX_EVENT).
VANILLA_CHARACTERS = {"CHARACTER.IRONCLAD", "CHARACTER.SILENT", "CHARACTER.DEFECT",
                      "CHARACTER.REGENT", "CHARACTER.NECROBINDER"}
MOD_ID_RE = re.compile(r'"[A-Z][A-Z_]*\.[A-Za-z0-9_]*-')
ENCHANTMENT_RE = re.compile(r'"ENCHANTMENT\.([^"]*)"')
ENTITY_RE = re.compile(r'"((?:EVENT|ENCOUNTER|MONSTER)\.[^"]*)"')
ENTITY_LISTS = {"EVENT": "events", "ENCOUNTER": "encounters", "MONSTER": "monsters"}
MPT_SOURCE = {"monster": "combat", "elite": "elite", "boss": "boss", "ancient": "ancient",
              "shop": "shop", "rest_site": "rest_site", "treasure": "treasure"}
# Starting deck sizes, checked against deck_size_start on 2 fetched pages (2026-09-28): every
# one of 1,411 solo runs without modifiers matched (Ascender's Bane in the final deck of
# every A5+ run whose implied start was one card larger).
STARTING_DECK = {"CHARACTER.IRONCLAD": 10, "CHARACTER.SILENT": 12, "CHARACTER.DEFECT": 10,
                 "CHARACTER.REGENT": 10, "CHARACTER.NECROBINDER": 10}
ASCENDERS_BANE_FROM = 5
ROOM_SOURCE = {"monster": "combat", "elite": "elite", "boss": "boss", "event": "event",
               "shop": "shop", "rest_site": "rest_site", "treasure": "treasure"}

# Integer types: SMALLINT only where the game bounds the value (act, and position / length
# within one floor's list). Values copied from the record, or counted over lists a mod or an
# edited save can grow, are INTEGER; run_time_s is BIGINT (raw seconds, no known bound).
S = pa.string(); I16 = pa.int16(); I32 = pa.int32(); I64 = pa.int64(); B = pa.bool_()
SCHEMAS = {
    "runs": pa.schema([
        ("run_hash", S), ("run_key", S), ("source_page", I32), ("source_line", I32),
        ("build_id", S), ("branch", S), ("schema_version", I32),
        ("start_time", pa.timestamp("s")), ("run_time_s", I64), ("seed", S),
        ("game_mode", S), ("modifiers", pa.list_(S)), ("is_custom", B), ("is_modded", B),
        ("mod_markers", pa.list_(S)),
        ("ascension", I32), ("n_players", I32), ("win", B), ("was_abandoned", B),
        ("abandoned_at_neow", B), ("acts", pa.list_(S)), ("acts_reached", I16),
        ("floors_reached", I32), ("act1", S), ("killed_by_encounter", S),
        ("killed_by_event", S), ("released", B), ("before_release", B), ("neow_start", B),
        ("uploader_tag", S), ("has_player_token", B), ("uploader_hash", S),
        ("platform_type", S), ("mod_entities", pa.list_(S)), ("record_digest", S),
    ]),
    "run_players": pa.schema([
        ("run_hash", S), ("run_key", S), ("source_page", I32), ("source_line", I32),
        ("player_idx", I32), ("player_hash", S), ("character", S),
        ("final_deck_size", I32), ("final_relic_count", I32), ("deck_size_start", I32),
    ]),
    "card_offers": pa.schema([
        ("run_hash", S), ("run_key", S), ("source_page", I32), ("source_line", I32),
        ("player_idx", I32), ("player_hash", S), ("character", S),
        ("act", I16), ("floor", I32), ("map_point_type", S), ("room_types", S),
        ("room_model_id", S), ("source", S), ("list_pos", I16), ("list_len", I16),
        ("list_n_picked", I16), ("screen_size", I16), ("set_idx", I16),
        ("card_id", S), ("upgraded", B), ("enchantment", S), ("enchantment_amount", I32),
        ("picked", B), ("set_picked_any", B), ("in_card_list", B), ("is_mod_card", B),
        ("is_mod_enchantment", B), ("deck_size_before", I32),
    ]),
    "shop_offers": pa.schema([
        ("run_hash", S), ("run_key", S), ("source_page", I32), ("source_line", I32),
        ("player_idx", I32), ("player_hash", S), ("character", S),
        ("act", I16), ("floor", I32), ("map_point_type", S), ("origin", S),
        ("list_pos", I16), ("card_id", S), ("upgraded", B), ("enchantment", S),
        ("enchantment_amount", I32), ("colorless", B), ("bought_colorless", B),
        ("picked", B), ("usable", B), ("in_card_list", B), ("is_mod_card", B),
    ]),
}




def schemas(src_col="source_page"):
    """SCHEMAS for one input: pages locate a record by source_page (INTEGER), per-build
    files by source_file (VARCHAR, the build file's name), in the same column position."""
    if src_col == "source_page":
        return SCHEMAS
    if src_col != "source_file":
        raise ValueError(src_col)
    return {t: pa.schema([pa.field("source_file", S) if f.name == "source_page" else f
                          for f in sch]) for t, sch in SCHEMAS.items()}


# ------------------------------------------------------------------------------ keys

def load_key(required=True):
    """HMAC key: $SPIROMETRY_SALT, else .spirometry_salt. Returns (bytes, where it came from)."""
    val = os.environ.get(SALT_ENV)
    if val:
        return val.strip().encode(), "env"
    if SALT_FILE.exists():
        val = SALT_FILE.read_text().strip()
        if val:
            return val.encode(), "file"
    if required:
        sys.exit(f"No hashing key: set {SALT_ENV} or run `python -m spirometry.runs init-salt` "
                 f"(writes {SALT_FILE}, git-ignored). Keep the key: a new one changes every hash.")
    return None, None


def init_salt():
    if SALT_FILE.exists():
        print(f"{SALT_FILE} already exists; left unchanged")
        return
    SALT_FILE.write_text(secrets.token_hex(32) + "\n")
    SALT_FILE.chmod(0o600)
    print(f"wrote {SALT_FILE} (git-ignored); back it up, a new key changes every hash")


def keyed_hash(key, value):
    return hmac.new(key, str(value).encode(), hashlib.sha256).hexdigest()[:16]


def key_fingerprint(key):
    """Identifies the key across builds without revealing it."""
    return keyed_hash(key, "spirometry-key-fingerprint")


def player_hash(key, player_id):
    return "1" if player_id == 1 else keyed_hash(key, player_id)


def run_key(seed, start_time, characters, ascension):
    """Dedup key shared by co-op copies: hash of (seed, start_time, every player's
    character sorted, ascension). Co-op copies of one run carry the same players, so they
    share it; different runs that happen to share seed and start_time (up to parser 1.5.0
    the whole key) get different keys when their characters or ascension differ. Sorted,
    because co-op copies can list the players in different orders. Not personal data."""
    chars = ",".join(sorted(str(c) for c in characters))
    return hashlib.sha256(f"{seed}|{start_time}|{chars}|{ascension}".encode()).hexdigest()[:16]


# ------------------------------------------------------------------------------ reference

def load_builds(path=REF / "builds.csv"):
    """build_id -> (branch, release_date as a date), None where builds.csv leaves it blank."""
    with open(path, newline="") as f:
        return {r["build_id"]: (r["branch"] or None,
                                datetime.date.fromisoformat(r["release_date"])
                                if r["release_date"] else None)
                for r in csv.DictReader(f)}


def load_enchantments(path=REF / "raw" / "enchantments.json"):
    """Game enchantment ids as run files write them ('ENCHANTMENT.NIMBLE'), from the cached
    /api/enchantments list (fetched by `python -m spirometry.patch_history fetch`)."""
    return {"ENCHANTMENT." + e["id"] for e in json.loads(pathlib.Path(path).read_text())}


def load_game_entities(raw=REF / "raw"):
    """Every event, encounter and monster id the game has had, as run files write them
    ('EVENT.NEOW', 'ENCOUNTER.DOORMAKER_BOSS', 'MONSTER.DOOR'): the cached Spire Codex lists
    for the stable build (raw/<name>.json) and each beta build (raw/<name>/<version>.json),
    plus every id a cached changelog adds, removes or changes (content removed before the
    beta lists begin, e.g. Toadpoles and Door in v0.103.2). Fetched by
    `python -m spirometry.patch_history fetch`."""
    raw = pathlib.Path(raw)
    ids = set()
    for prefix, name in ENTITY_LISTS.items():
        for f in [raw / f"{name}.json", *sorted((raw / name).glob("*.json"))]:
            ids |= {f"{prefix}.{e['id']}" for e in json.loads(f.read_text())}
    for f in sorted((raw / "changelogs").glob("*.json")):
        for cat in json.loads(f.read_text()).get("categories", []):
            prefix = {v: k for k, v in ENTITY_LISTS.items()}.get(cat["id"])
            if prefix:
                ids |= {f"{prefix}.{e['id']}" for k in ("added", "removed", "changed")
                        for e in cat.get(k, [])}
    return ids


def load_cards(path=REF / "raw" / "cards.json"):
    """card_id -> color ('colorless', 'ironclad', ...), for the current card list."""
    return {c["id"]: c.get("color") for c in json.loads(pathlib.Path(path).read_text())}


# ------------------------------------------------------------------------------ parsing

def source_of(map_point_type, room_types):
    """Where a floor's card_choices came from; see notes/run_schema.md."""
    if map_point_type == "unknown":
        if "event" in room_types and any(t in ("monster", "elite", "boss") for t in room_types):
            return "event_combat"
        return ROOM_SOURCE.get(room_types[-1], "other") if room_types else "other"
    return MPT_SOURCE.get(map_point_type, "other")


def screen_sizes(n, candy):
    """Screen size for a combat reward list of n cards: 3, or 3/4 with Lasting Candy (it
    adds a card on some fights only). Split only if exactly one size divides n."""
    sizes = [s for s in ((3, 4) if candy else (3,)) if n % s == 0]
    return sizes[0] if len(sizes) == 1 else None


def mod_entities(line, entities):
    """Event, encounter and monster ids in the record that aren't in the game's lists."""
    return sorted({e for e in ENTITY_RE.findall(line) if e not in entities})


def mod_markers(run, line, enchantments, entities=None):
    """Which mod markers the record carries, in a fixed order: 'dash_id', 'save_dict',
    'mod_enchantment', 'mod_modifier', 'mod_character', 'mod_entity'. `entities`
    (load_game_entities) enables the event/encounter/monster check; without it that check
    is skipped."""
    found = {
        "dash_id": bool(MOD_ID_RE.search(line)),
        "save_dict": "save_dict_" in line,
        "mod_enchantment": any("ENCHANTMENT." + e not in enchantments
                               for e in ENCHANTMENT_RE.findall(line)),
        "mod_modifier": any(m.get("id", "").endswith("_MODIFIER")
                            for m in run.get("modifiers") or []),
        "mod_character": any(p.get("character") not in VANILLA_CHARACTERS
                             for p in run.get("players") or []),
        "mod_entity": entities is not None and bool(mod_entities(line, entities)),
    }
    return [k for k, v in found.items() if v]


def is_modded(run, line, enchantments, entities=None):
    return bool(mod_markers(run, line, enchantments, entities))


def started_before_release(start_time, release_date):
    """UTC date of start_time before the build's release date; False where either is missing."""
    if release_date is None or not isinstance(start_time, (int, float)):
        return False
    return datetime.datetime.fromtimestamp(start_time, datetime.timezone.utc).date() < release_date


def neow_start(mph):
    """The run's first floor has an EVENT.NEOW room."""
    first = mph[0][0] if mph and mph[0] else {}
    return any(r.get("model_id") == "EVENT.NEOW" for r in first.get("rooms") or [])


def deck_change(st):
    """Net change in a player's deck size on one floor: cards gained minus cards removed
    (cards_transformed replaces a card by another and changes nothing)."""
    return len(st.get("cards_gained") or []) - len(st.get("cards_removed") or [])


def standard_start_deck(character, ascension):
    """The game's starting deck size: 10 cards (Silent 12), plus Ascender's Bane from
    ascension 5. Used only to check deck_size_start (build_info), never to set it."""
    base = STARTING_DECK.get(character)
    if base is None or ascension is None:
        return None
    return base + (ascension >= ASCENDERS_BANE_FROM)


def strip_card(cid):
    return cid[5:] if cid.startswith("CARD.") else cid


def none_if_none(v):
    return None if v in (None, "NONE.NONE") else v


class Table:
    def __init__(self, name, schema=None):
        self.name, self.schema = name, schema or SCHEMAS[name]
        self.cols = {f.name: [] for f in self.schema}

    def add(self, **row):
        for k, v in self.cols.items():
            v.append(row.get(k))

    def to_arrow(self):
        return pa.Table.from_pydict(self.cols, schema=self.schema)


def parse_run(run, line, page, line_no, ctx, out):
    key, builds, cards, enchs = ctx["key"], ctx["builds"], ctx["cards"], ctx["enchantments"]
    entities = ctx["entities"]
    players = run.get("players") or []
    solo = len(players) == 1
    rh = run["run_hash"]
    rk = run_key(run.get("seed"), run.get("start_time"),
                 [p.get("character") for p in players], run.get("ascension"))
    # page: the page number (source_page) or the build file's name (source_file)
    base = {"run_hash": rh, "run_key": rk, ctx.get("src_col", "source_page"): page,
            "source_line": line_no}
    pidx = {p.get("id"): i for i, p in enumerate(players)}
    phash = {p.get("id"): player_hash(key, p.get("id")) for p in players}
    pchar = {p.get("id"): p.get("character") for p in players}
    mph = run.get("map_point_history") or []
    n_floors = sum(len(a) for a in mph)
    token = run.get("player_token")
    acts = run.get("acts") or []
    build_id = run.get("build_id")
    branch, release_date = builds.get(build_id, (None, None))
    markers = mod_markers(run, line, enchs, entities)

    out["runs"].add(
        **base, build_id=build_id, branch=branch,
        schema_version=run.get("schema_version"), start_time=run.get("start_time"),
        run_time_s=run.get("run_time"), seed=run.get("seed"), game_mode=run.get("game_mode"),
        modifiers=[m.get("id") for m in run.get("modifiers") or []],
        is_custom=bool(run.get("modifiers")), is_modded=bool(markers), mod_markers=markers,
        ascension=run.get("ascension"), n_players=len(players), win=run.get("win"),
        was_abandoned=run.get("was_abandoned"),
        abandoned_at_neow=bool(run.get("was_abandoned")) and n_floors <= 1,
        acts=acts, acts_reached=len(mph), floors_reached=n_floors,
        act1=acts[0] if acts else None,
        killed_by_encounter=none_if_none(run.get("killed_by_encounter")),
        killed_by_event=none_if_none(run.get("killed_by_event")),
        released=build_id in builds,
        before_release=started_before_release(run.get("start_time"), release_date),
        neow_start=neow_start(mph), uploader_tag=run.get("_sts"),
        # player_token is only on pages downloaded from ~2026-09-25: key absent -> NULL
        has_player_token=(token is not None) if "player_token" in run else None,
        uploader_hash=keyed_hash(key, token) if token is not None else None,
        platform_type=run.get("platform_type"), mod_entities=mod_entities(line, entities),
        record_digest=hashlib.blake2b(line.encode(), digest_size=8).hexdigest())

    # Deck size at the start of each floor: the starting deck (final deck - every card gained
    # + every card removed; transforms swap one card for one) plus gains minus removals on
    # earlier floors. Gains and removals on the floor itself (its own reward pick included)
    # count from the next floor on.
    net = {pid: 0 for pid in pidx}
    for act in mph:
        for fl in act:
            for st in fl.get("player_stats") or []:
                pid = st.get("player_id")
                net[pid] = net.get(pid, 0) + deck_change(st)
    deck = {p.get("id"): len(p.get("deck") or []) - net.get(p.get("id"), 0) for p in players}

    for i, p in enumerate(players):
        out["run_players"].add(**base, player_idx=i, player_hash=phash[p.get("id")],
                               character=p.get("character"),
                               final_deck_size=len(p.get("deck") or []),
                               final_relic_count=len(p.get("relics") or []),
                               deck_size_start=deck[p.get("id")])

    # Lasting Candy: held from its floor_added_to_deck in the final relics, or from the floor
    # it was picked/bought if it was later removed (then it's not in the final relics).
    candy_from = {p.get("id"): next((r.get("floor_added_to_deck") for r in p.get("relics") or []
                                     if r.get("id") == LASTING_CANDY), None) for p in players}
    candy_dyn = {pid: False for pid in pidx}

    floor = 0
    for act_i, act in enumerate(mph, start=1):
        for fl in act:
            floor += 1
            mpt = fl.get("map_point_type")
            rooms = fl.get("rooms") or []
            rtypes = [r.get("room_type") for r in rooms]
            loc = dict(act=act_i, floor=floor, map_point_type=mpt)
            room_types = "+".join(t or "" for t in rtypes) or None
            model_ids = "+".join(r["model_id"] for r in rooms if r.get("model_id")) or None
            src = source_of(mpt, rtypes)
            for st in fl.get("player_stats") or []:
                pid = st.get("player_id")
                who = dict(player_idx=pidx.get(pid), player_hash=phash.get(pid)
                           if pid in phash else player_hash(key, pid), character=pchar.get(pid))
                if (LASTING_CANDY in (st.get("bought_relics") or [])
                        or any(c.get("choice") == LASTING_CANDY and c.get("was_picked")
                               for c in st.get("relic_choices") or [])):
                    candy_dyn[pid] = True
                cf = candy_from.get(pid)
                candy = candy_dyn.get(pid, False) or (cf is not None and floor >= cf)
                cc = st.get("card_choices") or []
                n = len(cc)
                picks = [bool(c.get("was_picked")) for c in cc]
                size = screen_sizes(n, candy) if src in COMBAT_SOURCES and n else None
                for pos, c in enumerate(cc):
                    card = c.get("card") or {}
                    cid = strip_card(card.get("id", ""))
                    ench = card.get("enchantment") or {}
                    set_idx = pos // size if size else None
                    out["card_offers"].add(
                        **base, **who, **loc, room_types=room_types, room_model_id=model_ids,
                        source=src, list_pos=pos, list_len=n, list_n_picked=sum(picks),
                        screen_size=size, set_idx=set_idx, card_id=cid,
                        upgraded=(card.get("current_upgrade_level") or 0) >= 1,
                        enchantment=ench.get("id"), enchantment_amount=ench.get("amount"),
                        picked=picks[pos],
                        set_picked_any=any(picks[set_idx * size:(set_idx + 1) * size])
                        if size else None,
                        in_card_list=cid in cards, is_mod_card="-" in cid,
                        is_mod_enchantment=ench.get("id") is not None
                        and ench.get("id") not in enchs,
                        deck_size_before=deck.get(pid))
                if src == "shop":
                    shop_rows(out["shop_offers"], base, who, loc, st, cc, solo, cards)
                if pid in deck:
                    deck[pid] += deck_change(st)
                if LASTING_CANDY in (st.get("relics_removed") or []):
                    candy_dyn[pid] = False
                    if cf is not None and cf <= floor:
                        candy_from[pid] = None


def shop_rows(tab, base, who, loc, st, cc, solo, cards):
    """Solo: the list (unsold shelf, plus any Orrery-style screen) and one row per card gained
    on the floor that wasn't picked from the list (the purchases; bought_colorless is a subset
    of cards_gained). Co-op: the list as recorded, usable = false."""
    def card_row(card, origin, pos, picked, bought_colorless=None):
        cid = strip_card(card.get("id", ""))
        ench = card.get("enchantment") or {}
        color = cards.get(cid)
        tab.add(**base, **who, **loc, origin=origin, list_pos=pos, card_id=cid,
                upgraded=(card.get("current_upgrade_level") or 0) >= 1,
                enchantment=ench.get("id"), enchantment_amount=ench.get("amount"),
                colorless=(color == "colorless") if color else None,
                bought_colorless=bought_colorless, picked=picked, usable=solo,
                in_card_list=cid in cards, is_mod_card="-" in cid)

    for pos, c in enumerate(cc):
        card_row(c.get("card") or {}, "list", pos, bool(c.get("was_picked")))
    if not solo:
        return
    picked_ids = [(c.get("card") or {}).get("id") for c in cc if c.get("was_picked")]
    bc = list(st.get("bought_colorless") or [])
    for card in st.get("cards_gained") or []:
        cid = card.get("id")
        if cid in picked_ids:
            picked_ids.remove(cid)
            continue
        in_bc = cid in bc
        if in_bc:
            bc.remove(cid)
        card_row(card, "gained", None, True, in_bc)


# ------------------------------------------------------------------------------ pages

def deck_start_check(con):
    """(solo unmodded records checked, records whose deck_size_start isn't standard)."""
    got = con.execute("""
        SELECT p.character, r.ascension, p.deck_size_start
        FROM runs r JOIN run_players p USING (run_hash)
        WHERE r.n_players = 1 AND NOT r.is_custom AND NOT r.is_modded""").fetchall()
    return len(got), sum(standard_start_deck(c, a) != n for c, a, n in got)


_CTX = {}


def _init_worker(key, builds, cards, enchantments, entities, out_dir, include_sealed=False,
                 src_col="source_page"):
    _CTX.update(key=key, builds=builds, cards=cards, enchantments=enchantments,
                entities=entities, out_dir=pathlib.Path(out_dir),
                include_sealed=include_sealed, src_col=src_col)


def locate_bad_value(tab):
    """After to_arrow() failed: the first (column, run_hash, value) that won't convert."""
    schema = tab.schema
    for name, vals in tab.cols.items():
        try:
            pa.array(vals, type=schema.field(name).type)
            continue
        except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError, TypeError, ValueError):
            pass
        for i, v in enumerate(vals):
            try:
                pa.array([v], type=schema.field(name).type)
            except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError, TypeError, ValueError):
                return name, tab.cols["run_hash"][i], v
    return None, None, None


def page_files(out_dir, page):
    return [out_dir / t / f"page_{page:05d}.parquet" for t in TABLES]


def build_id_of_file(path):
    """'v0.107.1' from '.../v0.107.1.jsonl.gz'."""
    name = pathlib.Path(path).name
    return name[:-len(BUILD_FILE_SUFFIX)] if name.endswith(BUILD_FILE_SUFFIX) else None


def part_name(source_file, part):
    return f"{build_id_of_file(source_file)}.part_{part:05d}.parquet"


def part_files(out_dir, source_file, part):
    return [out_dir / t / part_name(source_file, part) for t in TABLES]


def _parse_records(numbered_lines, src, ctx, out, stats, file_build=None):
    """Parse (line_no, line) pairs into the tables in `out`. Sealed records (spirometry.blind)
    are skipped and counted unless ctx["include_sealed"]; a record whose build_id isn't its
    file's (per-build input) is kept under its own build_id and counted."""
    include_sealed = ctx.get("include_sealed", False)
    for line_no, line in numbered_lines:
        if not line.strip():
            continue
        try:
            run = json.loads(line)
        except json.JSONDecodeError:
            stats["bad_lines"] += 1
            continue
        stats["run_hash"] = run.get("run_hash") if isinstance(run, dict) else None
        b = run.get("build_id") if isinstance(run, dict) else None
        if not include_sealed and blind.is_sealed(b):
            stats["unparseable_build" if blind.version_key(b) is None else "sealed"] += 1
            continue
        if file_build is not None and b != file_build:
            stats["build_mismatch"] += 1
        parse_run(run, line, src, line_no, ctx, out)
        stats["records"] += 1
    stats["run_hash"] = None


def _to_arrow_all(out, stats):
    arrow = {}
    for t in TABLES:
        try:
            arrow[t] = out[t].to_arrow()
        except Exception:
            col, rh, val = locate_bad_value(out[t])
            stats["run_hash"] = rh
            if col:
                stats["column"] = f"{t}.{col} = {val!r}"
            raise
    return arrow


def parse_page(path, ctx=None):
    """Parse one page and write its four Parquet files. Returns counts and timing. Any
    failure (unreadable gzip, a record the parser can't handle, a value that doesn't fit its
    column) skips the whole page: nothing is written for it, and stats carry the error and,
    when known, the run_hash."""
    ctx = ctx or _CTX
    path = pathlib.Path(path)
    page = int(PAGE_RE.search(path.name).group(1))
    t0 = time.perf_counter()
    out = {t: Table(t) for t in TABLES}
    stats = dict(page=page, file=path.name, records=0, bad_lines=0, error=None, run_hash=None,
                 sealed=0, unparseable_build=0, build_mismatch=0)
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            _parse_records(enumerate(f), page, ctx, out, stats)
        arrow = _to_arrow_all(out, stats)
        for t, f in zip(TABLES, page_files(ctx["out_dir"], page)):
            f.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(arrow[t], f, compression="zstd")
            stats[f"rows_{t}"] = arrow[t].num_rows
    except Exception as e:                    # report, skip the page, keep going
        stats["error"] = f"{type(e).__name__}: {e}"
        for f in page_files(ctx["out_dir"], page):
            f.unlink(missing_ok=True)
        return stats
    stats["seconds"] = time.perf_counter() - t0
    return stats


def parse_part(source_file, part, first_line, lines, ctx=None):
    """Parse one part of a per-build file (lines first_line, first_line + 1, ...) and write
    its four Parquet files; as parse_page, any failure skips the whole part."""
    ctx = ctx or _CTX
    t0 = time.perf_counter()
    schema = schemas("source_file")
    out = {t: Table(t, schema[t]) for t in TABLES}
    stats = dict(page=part, file=source_file, records=0, bad_lines=0, error=None,
                 run_hash=None, sealed=0, unparseable_build=0, build_mismatch=0)
    files = part_files(ctx["out_dir"], source_file, part)
    try:
        _parse_records(enumerate(lines, first_line), source_file, ctx, out, stats,
                       file_build=build_id_of_file(source_file))
        arrow = _to_arrow_all(out, stats)
        for t, f in zip(TABLES, files):
            f.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(arrow[t], f, compression="zstd")
            stats[f"rows_{t}"] = arrow[t].num_rows
    except Exception as e:                    # report, skip the part, keep going
        stats["error"] = f"{type(e).__name__}: {e}"
        for f in files:
            f.unlink(missing_ok=True)
        return stats
    stats["seconds"] = time.perf_counter() - t0
    return stats


def drop_repeats(out_dir, src_col="source_page", part_size=PART_SIZE):
    """Drop exact repeats of a record (same run_hash), keeping the first by (source_page or
    source_file, source_line). Rewrites only the affected files (a page's, or a part's:
    source_line // part_size). Returns (n dropped, n whose content differed)."""
    runs_glob = str(out_dir / "runs" / "*.parquet")
    con = duckdb.connect()
    rep = con.execute(f"""
        SELECT {src_col}, source_line, differs FROM (
            SELECT {src_col}, source_line,
                   record_digest <> first_value(record_digest) OVER w AS differs,
                   row_number() OVER w AS rn
            FROM read_parquet('{runs_glob}')
            WINDOW w AS (PARTITION BY run_hash ORDER BY {src_col}, source_line))
        WHERE rn > 1""").fetchall()
    con.close()
    if src_col == "source_page":
        name = lambda src, line_no: f"page_{src:05d}.parquet"
    else:
        name = lambda src, line_no: part_name(src, line_no // part_size)
    by_file = {}
    for src, line_no, _ in rep:
        by_file.setdefault(name(src, line_no), set()).add(line_no)
    for fname, lines in by_file.items():
        for t in TABLES:
            f = out_dir / t / fname
            tab = pq.read_table(f)
            keep = [x not in lines for x in tab.column("source_line").to_pylist()]
            pq.write_table(tab.filter(pa.array(keep)), f, compression="zstd")
    return len(rep), sum(bool(d) for _, _, d in rep)


def table_stats(out_dir, views=None):
    """Counts on the final (repeat-free) tables for build_info. Combat lists (combat, elite,
    boss, event_combat) are counted on their list_pos = 0 row; multi-pick screens only among
    lists split into several screens. Run flags are counted on records.
    solo_run_keys_multi_record: solo run_keys with more than one record (a run uploaded
    twice under different run_hashes); primary_offers_dedup_removed: the primary offer rows
    those extra records would add without runs_dedup. old_run_keys_split /
    solo_old_run_keys_split: (seed, start_time) pairs, the run_key up to parser 1.5.0, that
    now hold more than one run_key (different runs the old key merged), over all records /
    solo records; run_keys_split_from_old_key: the run_keys in those pairs (all records).
    solo_run_keys_retried / primary_run_keys_retried: retried run_keys (runs_dedup.retried)
    among solo records / in the primary population (the runs win analyses drop).
    deck_start_checked / deck_start_nonstandard: solo records without modifiers or mods, and
    those whose deck_size_start isn't the game's starting deck (standard_start_deck)."""
    g = lambda t: f"read_parquet('{out_dir / t / '*.parquet'}')"
    con = duckdb.connect()
    for t in TABLES:
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM {g(t)}")
    con.execute(views or VIEWS)
    solo_multi = con.execute("""
        SELECT count(*) FROM (SELECT run_key FROM runs WHERE n_players = 1
                              GROUP BY run_key HAVING count(*) > 1)""").fetchone()[0]
    solo_retried, primary_retried = con.execute(f"""
        SELECT count(*) FILTER (WHERE r.n_players = 1),
               count(*) FILTER (WHERE {PRIMARY_RUN_FILTER})
        FROM runs_dedup r WHERE r.retried""").fetchone()
    deck_players, deck_nonstandard = deck_start_check(con)
    old_split, runs_split, solo_old_split = con.execute("""
        WITH k AS (SELECT seed, start_time, count(DISTINCT run_key) AS n,
                          count(DISTINCT run_key) FILTER (WHERE n_players = 1) AS n_solo
                   FROM runs GROUP BY seed, start_time)
        SELECT count(*) FILTER (WHERE n > 1), coalesce(sum(n) FILTER (WHERE n > 1), 0),
               count(*) FILTER (WHERE n_solo > 1) FROM k""").fetchone()
    primary_removed = con.execute(f"""
        SELECT (SELECT count(*) FROM card_offers o JOIN runs r USING (run_hash)
                WHERE {PRIMARY_FILTER}) - (SELECT count(*) FROM primary_offers)
        """).fetchone()[0]
    lists, lists_null, offers, offers_null, multi = con.execute(f"""
        SELECT count(*), count(*) FILTER (WHERE screen_size IS NULL), sum(list_len),
               sum(list_len) FILTER (WHERE screen_size IS NULL),
               count(*) FILTER (WHERE list_len > screen_size)
        FROM {g('card_offers')} WHERE list_pos = 0 AND source IN {COMBAT_SOURCES}
        """).fetchone()
    event_fight_lens = con.execute(f"""
        SELECT list_len, count(*) FROM {g('card_offers')}
        WHERE list_pos = 0 AND source = 'event_combat' GROUP BY 1 ORDER BY 1""").fetchall()
    flags = con.execute(f"""
        SELECT count(*) FILTER (WHERE NOT released), count(*) FILTER (WHERE before_release),
               count(*) FILTER (WHERE NOT neow_start), count(*) FILTER (WHERE is_modded),
               count(*) FILTER (WHERE uploader_tag IS NOT NULL),
               count(*) FILTER (WHERE has_player_token IS NULL),
               count(*) FILTER (WHERE has_player_token),
               count(*) FILTER (WHERE list_contains(mod_markers, 'mod_entity')),
               count(*) FILTER (WHERE mod_markers = ['mod_entity'])
        FROM {g('runs')}""").fetchone()
    multi_pick = con.execute(f"""
        SELECT count(*) FROM (
            SELECT 1 FROM {g('card_offers')} WHERE list_len > screen_size
            GROUP BY run_hash, player_idx, floor, set_idx HAVING sum(picked::INT) > 1)
        """).fetchone()[0]
    bought = con.execute(f"SELECT count(*) FROM {g('shop_offers')} WHERE origin = 'gained'"
                         ).fetchone()[0]
    counts = {t: con.execute(f"SELECT count(*) FROM {g(t)}").fetchone()[0] for t in TABLES}
    con.close()
    return {**{f"rows_{t}": n for t, n in counts.items()},
            "combat_lists": lists, "combat_lists_set_idx_null": lists_null,
            "combat_offers": offers or 0, "combat_offers_set_idx_null": offers_null or 0,
            "combat_lists_multi_screen": multi, "combat_screens_multi_pick": multi_pick,
            "event_fight_lists_by_len": ", ".join(f"{n}:{c}" for n, c in event_fight_lens),
            "shop_bought_rows": bought,
            "solo_run_keys_multi_record": solo_multi,
            "primary_offers_dedup_removed": primary_removed,
            "old_run_keys_split": old_split, "run_keys_split_from_old_key": runs_split,
            "solo_old_run_keys_split": solo_old_split,
            "solo_run_keys_retried": solo_retried, "primary_run_keys_retried": primary_retried,
            "deck_start_checked": deck_players, "deck_start_nonstandard": deck_nonstandard,
            **dict(zip(["runs_not_released", "runs_before_release", "runs_not_neow_start",
                        "runs_modded", "runs_uploader_tag", "runs_player_token_absent",
                        "runs_player_token_present", "runs_mod_entity",
                        "runs_mod_entity_only"], flags))}


# The primary population (SPIROMETRY.md, Audit decisions): the run-level part on runs r
# (spirometry.wins starts from it), and the whole filter on offers o of runs r.
PRIMARY_RUN_FILTER = """
    r.n_players = 1 AND NOT r.is_custom AND NOT r.is_modded
      AND r.released AND NOT r.before_release AND r.neow_start"""
PRIMARY_FILTER = f"""{PRIMARY_RUN_FILTER}
      AND o.source IN {COMBAT_SOURCES} AND NOT o.is_mod_card"""

# A retried run: copies of one run_key that differ in win, floors reached or abandonment
# (same seed and start time; most likely a restored save played on). Pick-rate tables keep
# one copy as usual; win analyses (spirometry.wins) drop the run. Co-op copies and exact
# double submissions agree on all three, so they aren't retried.
RETRIED_SQL = """(
        min(coalesce(win::INT, -1)) OVER k <> max(coalesce(win::INT, -1)) OVER k
        OR min(coalesce(floors_reached, -1)) OVER k <> max(coalesce(floors_reached, -1)) OVER k
        OR min(coalesce(was_abandoned::INT, -1)) OVER k
           <> max(coalesce(was_abandoned::INT, -1)) OVER k)"""

# primary_offers takes runs from runs_dedup, so a solo run uploaded twice (same run_key,
# different run_hash) counts once: the record runs_dedup keeps, first by (page, line), or
# with per-build input by (source_file, source_line) (views_for).
VIEWS = f"""
CREATE VIEW runs_dedup AS
    SELECT * EXCLUDE (rn) FROM (
        SELECT *, row_number() OVER w AS rn, count(*) OVER k AS n_copies,
               {RETRIED_SQL} AS retried
        FROM runs WINDOW w AS (PARTITION BY run_key ORDER BY source_page, source_line),
                         k AS (PARTITION BY run_key))
    WHERE rn = 1;
CREATE VIEW card_offers_dedup AS
    SELECT o.* FROM card_offers o SEMI JOIN runs_dedup d USING (run_hash);
CREATE VIEW primary_offers AS
    SELECT o.*, o.source = 'event_combat' AS event_fight, r.build_id, r.branch,
           r.ascension, r.win, r.was_abandoned, r.abandoned_at_neow, r.start_time,
           r.uploader_tag, r.retried
    FROM card_offers o JOIN runs_dedup r USING (run_hash)
    WHERE {PRIMARY_FILTER};
"""


def views_for(src_col="source_page"):
    """VIEWS for one input: copies of a run_key are ordered by (src_col, source_line)."""
    if src_col == "source_page":
        return VIEWS
    order = "ORDER BY source_page, source_line"
    assert VIEWS.count(order) == 1
    return VIEWS.replace(order, f"ORDER BY {src_col}, source_line")


# primary_offers with the card version live on the run's build (spirometry.treatment). The
# CSV is read at query time (absolute path): rebuild the views if the repo moves.
VERSION_VIEW = """
CREATE VIEW offers_with_version AS
    SELECT o.*, TRY_CAST(v.version AS INTEGER) AS card_version, v.event_ids,
           v.behavior_event_ids
    FROM primary_offers o
    LEFT JOIN read_csv('{path}', header = true, all_varchar = true) v
      ON v.card_id = o.card_id AND v.build_id = o.build_id;
"""


def write_duckdb(out_dir, info, ref=REF, views=None):
    db = out_dir / "runs.duckdb"
    con = duckdb.connect(str(db))
    for t in TABLES:
        glob = (out_dir / t).resolve() / "*.parquet"
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM read_parquet('{glob}')")
    con.execute(views or VIEWS)
    versions = pathlib.Path(ref) / "card_versions.csv"
    if versions.exists():
        con.execute(VERSION_VIEW.format(path=versions.resolve()))
    con.execute("CREATE TABLE build_info (key VARCHAR, value VARCHAR)")
    con.executemany("INSERT INTO build_info VALUES (?, ?)", [[k, str(v)] for k, v in info.items()])
    con.close()
    pq.write_table(pa.table({"key": list(info), "value": [str(v) for v in info.values()]}),
                   out_dir / "build_info.parquet")


def clear_output(out_dir):
    for t in TABLES:
        shutil.rmtree(out_dir / t, ignore_errors=True)
    for f in ("runs.duckdb", "runs.duckdb.wal", "build_info.parquet"):
        (out_dir / f).unlink(missing_ok=True)


def build(snapshot="sts2_snapshot", out="data/runs", workers=None, pages=None, key=None,
          key_source=None, ref=REF, quiet=False, builds_dir=None, part_size=PART_SIZE,
          max_parts=None, include_sealed=False):
    """Build the run tables from pages (`snapshot`) or, with `builds_dir`, from per-build
    files. Sealed builds are skipped unless include_sealed. Returns (build_info, per-file
    results)."""
    say = (lambda *a: None) if quiet else print
    t_start = time.perf_counter()
    if builds_dir is not None:
        return build_from_files(builds_dir, out, workers, key, key_source, ref, say,
                                part_size, max_parts, include_sealed, t_start)
    snapshot, out_dir = pathlib.Path(snapshot), pathlib.Path(out)
    files = sorted((p for p in snapshot.glob("page_*.jsonl.gz") if PAGE_RE.search(p.name)),
                   key=lambda p: int(PAGE_RE.search(p.name).group(1)))
    if pages:
        files = files[:pages]
    if not files:
        sys.exit(f"no page_*.jsonl.gz files in {snapshot}")
    if key is None:
        key, key_source = load_key()
    workers = workers or os.cpu_count() or 1
    builds = load_builds(ref / "builds.csv")
    cards = load_cards(ref / "raw" / "cards.json")
    enchantments = load_enchantments(ref / "raw" / "enchantments.json")
    entities = load_game_entities(ref / "raw")
    out_dir.mkdir(parents=True, exist_ok=True)
    clear_output(out_dir)
    say(f"parsing {len(files)} pages from {snapshot} with {workers} worker(s) -> {out_dir}")

    results = []
    if workers == 1:
        ctx = dict(key=key, builds=builds, cards=cards, enchantments=enchantments,
                   entities=entities, out_dir=out_dir, include_sealed=include_sealed)
        results = [parse_page(f, ctx) for f in files]
    else:
        with concurrent.futures.ProcessPoolExecutor(
                workers, initializer=_init_worker,
                initargs=(key, builds, cards, enchantments, entities, str(out_dir),
                          include_sealed)) as ex:
            futs = {ex.submit(parse_page, f): f for f in files}
            for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
                try:
                    results.append(fut.result())
                except Exception as e:        # the worker itself died (e.g. out of memory)
                    f = futs[fut]
                    page = int(PAGE_RE.search(f.name).group(1))
                    for pf in page_files(out_dir, page):
                        pf.unlink(missing_ok=True)
                    results.append(dict(page=page, file=f.name, records=0, bad_lines=0,
                                        run_hash=None, error=f"{type(e).__name__}: {e}"))
                if i % 50 == 0 or i == len(files):
                    say(f"  {i}/{len(files)} pages")
        results.sort(key=lambda r: r["page"])

    failed = [r for r in results if r["error"]]
    detail = lambda r: "; ".join(x for x in (
        r["file"], r["error"], r.get("run_hash") and f"run_hash {r['run_hash']}",
        r.get("column")) if x)
    for r in failed:
        say(f"  SKIPPED {detail(r)}")
    if len(failed) == len(results):
        sys.exit("every page failed; nothing written")
    dropped, differ = drop_repeats(out_dir)
    if not include_sealed:
        check_no_sealed(out_dir)

    tot = lambda k: sum(r.get(k, 0) for r in results if not r["error"])   # written pages
    ts = table_stats(out_dir)
    lists, lists_null = ts["combat_lists"], ts["combat_lists_set_idx_null"]
    offers, offers_null = ts["combat_offers"], ts["combat_offers_set_idx_null"]
    info = {
        "parser_version": PARSER_VERSION,
        "built_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "snapshot_dir": str(snapshot.resolve()),
        "pages_parsed": len(results) - len(failed),
        "pages_failed": ",".join(r["file"] for r in failed),
        "pages_failed_detail": " | ".join(detail(r) for r in failed),
        "first_page": results[0]["page"], "last_page": results[-1]["page"],
        "records_read": tot("records"),
        "unparseable_lines": tot("bad_lines"),
        "duplicate_records_dropped": dropped,
        "duplicates_with_different_content": differ,
        **ts,
        "key_source": key_source, "key_fingerprint": key_fingerprint(key),
        "workers": workers, "python": sys.version.split()[0],
        "duckdb": duckdb.__version__, "pyarrow": pa.__version__,
        "parse_seconds_total_cpu": round(tot("seconds"), 1),
        # parser 1.8.0: the seal (spirometry.blind); with include_sealed, every key above is
        # as parser 1.7.0 wrote it
        "input_format": "pages", "include_sealed": include_sealed,
        "sealed_after": blind.SEALED_AFTER,
        "records_sealed_skipped": tot("sealed"),
        "records_unparseable_build_skipped": tot("unparseable_build"),
    }
    write_duckdb(out_dir, info, ref)
    info["wall_seconds"] = round(time.perf_counter() - t_start, 1)
    say(f"records read {info['records_read']:,}; exact repeats dropped {dropped:,}"
        f" ({differ} with different content); unparseable lines {info['unparseable_lines']}")
    if lists:
        say(f"combat reward lists with set_idx NULL: {lists_null:,} of {lists:,} "
            f"({lists_null / lists:.2%}); offers {offers_null:,} of {offers:,} "
            f"({offers_null / offers:.2%})")
    if info["records_sealed_skipped"] or info["records_unparseable_build_skipped"]:
        say(f"sealed records skipped: {info['records_sealed_skipped']:,}; records without a "
            f"version build_id skipped: {info['records_unparseable_build_skipped']:,}")
    say(f"pages failed (skipped): {len(failed)}; wall time {info['wall_seconds']} s -> {out_dir / 'runs.duckdb'}")
    return info, results


def check_no_sealed(out_dir):
    """After a build without include_sealed: no sealed build_id may be in the runs table."""
    con = duckdb.connect()
    got = [b for (b,) in con.execute(f"""SELECT DISTINCT build_id FROM
               read_parquet('{out_dir / "runs" / "*.parquet"}')""").fetchall()]
    con.close()
    blind.assert_open(got, "the built run tables")


def _file_order(p):
    k = blind.version_key(build_id_of_file(p))
    return (k is None, k or (), pathlib.Path(p).name)


def _read_parts(files, part_size, max_parts):
    """Stream each file, yielding ("part", (source_file, part, first_line, lines)) for every
    part_size lines, or ("error", stats) when a file can't be read further (the parts
    already yielded are kept)."""
    for p in files:
        k = 0
        try:
            with gzip.open(p, "rt", encoding="utf-8") as f:
                while max_parts is None or k < max_parts:
                    lines = list(itertools.islice(f, part_size))
                    if not lines:
                        break
                    yield "part", (p.name, k, k * part_size, lines)
                    k += 1
        except Exception as e:                # truncated or corrupt gzip: report this part
            yield "error", dict(page=k, file=p.name, records=0, bad_lines=0, run_hash=None,
                                error=f"read error: {type(e).__name__}: {e}")


def build_from_files(builds_dir, out, workers, key, key_source, ref, say, part_size=PART_SIZE,
                     max_parts=None, include_sealed=False, t_start=None):
    """Per-build input (parser 1.8.0): <builds_dir>/<build_id>.jsonl.gz, each split into
    parts of part_size lines, one Parquet file per part per table, source_file /
    source_line. Sealed build files are skipped unopened (and sealed records inside open
    files skipped) unless include_sealed."""
    t_start = t_start or time.perf_counter()
    builds_dir, out_dir, ref = pathlib.Path(builds_dir), pathlib.Path(out), pathlib.Path(ref)
    files = sorted(builds_dir.glob("*" + BUILD_FILE_SUFFIX), key=_file_order)
    if not files:
        sys.exit(f"no *{BUILD_FILE_SUFFIX} files in {builds_dir}")
    sealed_files = [] if include_sealed else [
        p for p in files if blind.is_sealed(build_id_of_file(p))]
    files = [p for p in files if p not in sealed_files]
    for p in sealed_files:
        say(f"  sealed, skipped unopened: {p.name}")
    if not include_sealed:
        blind.assert_open([build_id_of_file(p) for p in files], "build files to parse")
    if not files:
        sys.exit(f"no open build files in {builds_dir}")
    if part_size < 1:
        raise ValueError("part_size must be positive")
    if key is None:
        key, key_source = load_key()
    workers = workers or os.cpu_count() or 1
    builds = load_builds(ref / "builds.csv")
    cards = load_cards(ref / "raw" / "cards.json")
    enchantments = load_enchantments(ref / "raw" / "enchantments.json")
    entities = load_game_entities(ref / "raw")
    out_dir.mkdir(parents=True, exist_ok=True)
    clear_output(out_dir)
    say(f"parsing {len(files)} build files from {builds_dir} in parts of {part_size:,} lines "
        f"with {workers} worker(s) -> {out_dir}")

    results = []
    order = {p.name: i for i, p in enumerate(files)}
    if workers == 1:
        ctx = dict(key=key, builds=builds, cards=cards, enchantments=enchantments,
                   entities=entities, out_dir=out_dir, include_sealed=include_sealed,
                   src_col="source_file")
        for kind, item in _read_parts(files, part_size, max_parts):
            results.append(item if kind == "error" else parse_part(*item, ctx))
    else:
        with concurrent.futures.ProcessPoolExecutor(
                workers, initializer=_init_worker,
                initargs=(key, builds, cards, enchantments, entities, str(out_dir),
                          include_sealed, "source_file")) as ex:
            pending = {}

            def collect(fut):
                source_file, part = pending.pop(fut)
                try:
                    results.append(fut.result())
                except Exception as e:        # the worker itself died (e.g. out of memory)
                    for pf in part_files(out_dir, source_file, part):
                        pf.unlink(missing_ok=True)
                    results.append(dict(page=part, file=source_file, records=0, bad_lines=0,
                                        run_hash=None, error=f"{type(e).__name__}: {e}"))
                if len(results) % 100 == 0:
                    say(f"  {len(results)} parts")

            for kind, item in _read_parts(files, part_size, max_parts):
                if kind == "error":
                    results.append(item)
                    continue
                while len(pending) >= 2 * workers:      # bound the lines held in memory
                    done, _ = concurrent.futures.wait(
                        pending, return_when=concurrent.futures.FIRST_COMPLETED)
                    for fut in done:
                        collect(fut)
                pending[ex.submit(parse_part, *item)] = item[:2]
            while pending:
                done, _ = concurrent.futures.wait(pending)
                for fut in done:
                    collect(fut)
    results.sort(key=lambda r: (order[r["file"]], r["page"]))

    failed = [r for r in results if r["error"]]
    detail = lambda r: "; ".join(x for x in (
        f"{r['file']} part {r['page']}", r["error"],
        r.get("run_hash") and f"run_hash {r['run_hash']}", r.get("column")) if x)
    for r in failed:
        say(f"  SKIPPED {detail(r)}")
    if len(failed) == len(results):
        sys.exit("every part failed; nothing written")
    dropped, differ = drop_repeats(out_dir, "source_file", part_size)
    if not include_sealed:
        check_no_sealed(out_dir)
    tot = lambda k: sum(r.get(k, 0) for r in results if not r["error"])   # written parts
    views = views_for("source_file")
    ts = table_stats(out_dir, views)
    ok = [r for r in results if not r["error"]]
    info = {
        "parser_version": PARSER_VERSION,
        "built_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "input_format": "build_files",
        "builds_dir": str(builds_dir.resolve()),
        "part_size": part_size, "max_parts": "" if max_parts is None else max_parts,
        "build_files": ",".join(p.name for p in files),
        "build_files_sealed_skipped": ",".join(p.name for p in sealed_files),
        "include_sealed": include_sealed, "sealed_after": blind.SEALED_AFTER,
        "parts_parsed": len(ok),
        "parts_failed": ",".join(f"{r['file']}#{r['page']}" for r in failed),
        "parts_failed_detail": " | ".join(detail(r) for r in failed),
        "records_read": tot("records"),
        "unparseable_lines": tot("bad_lines"),
        "records_sealed_skipped": tot("sealed"),
        "records_unparseable_build_skipped": tot("unparseable_build"),
        "records_build_mismatch": tot("build_mismatch"),
        "duplicate_records_dropped": dropped,
        "duplicates_with_different_content": differ,
        **ts,
        "key_source": key_source, "key_fingerprint": key_fingerprint(key),
        "workers": workers, "python": sys.version.split()[0],
        "duckdb": duckdb.__version__, "pyarrow": pa.__version__,
        "parse_seconds_total_cpu": round(tot("seconds"), 1),
        "parse_seconds_per_part_cpu": round(tot("seconds") / len(ok), 3) if ok else "",
    }
    write_duckdb(out_dir, info, ref, views)
    info["wall_seconds"] = round(time.perf_counter() - t_start, 1)
    say(f"records read {info['records_read']:,} from {len(ok)} parts; exact repeats dropped "
        f"{dropped:,} ({differ} with different content); unparseable lines "
        f"{info['unparseable_lines']}; sealed records skipped {info['records_sealed_skipped']:,}; "
        f"build_id differing from its file {info['records_build_mismatch']:,}")
    say(f"CPU per part {info['parse_seconds_per_part_cpu']} s; parts failed (skipped): "
        f"{len(failed)}; wall time {info['wall_seconds']} s -> {out_dir / 'runs.duckdb'}")
    return info, results


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m spirometry.runs",
                                 description="Build the run tables from the raw export pages.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="parse pages or per-build files into Parquet + DuckDB "
                                      "(overwrites --out)")
    b.add_argument("--snapshot", default="sts2_snapshot", help="page input (default)")
    b.add_argument("--builds-dir", default=None,
                   help="per-build input: a folder of <build_id>.jsonl.gz (fetch_builds.py)")
    b.add_argument("--out", default=None,
                   help="default data/runs (pages) or data/runs_v2 (--builds-dir)")
    b.add_argument("--workers", type=int, default=None, help="default: number of CPUs")
    b.add_argument("--pages", type=int, default=None, help="only the first N pages (quick test)")
    b.add_argument("--part-size", type=int, default=PART_SIZE,
                   help=f"per-build input: lines per part (default {PART_SIZE})")
    b.add_argument("--max-parts", type=int, default=None,
                   help="per-build input: only the first N parts of each file (quick test)")
    b.add_argument("--include-sealed", action="store_true",
                   help=f"also parse builds after {blind.SEALED_AFTER} (spirometry.blind); "
                        "needed only to reproduce a pre-1.8.0 page build exactly")
    sub.add_parser("init-salt", help=f"create {SALT_FILE} with a random key if missing")
    a = ap.parse_args(argv)
    if a.cmd == "init-salt":
        init_salt()
        return
    out = a.out or ("data/runs_v2" if a.builds_dir else "data/runs")
    info, results = build(a.snapshot, out, a.workers, a.pages, builds_dir=a.builds_dir,
                          part_size=a.part_size, max_parts=a.max_parts,
                          include_sealed=a.include_sealed)
    if info.get("pages_failed") or info.get("parts_failed"):
        sys.exit(1)


if __name__ == "__main__":
    main()
