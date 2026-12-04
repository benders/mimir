#!/usr/bin/env python3
"""Build the static site from data/ and the extracted icons. Stdlib only.

    scripts/build-site.py [data_dir] [icons_dir] [out_dir] [renders_dir]
        # default: data/ + .cache/dump/public/icons -> .cache/site/public

One page per item, creature, piece and status effect, plus index pages and a client-side search
index (search.json, used by site/search.js), and for crawlers and AI agents sitemap.xml, robots.txt, llms.txt and
data/*.json (#83). Hand-written Markdown pages in site/mechanics/ become the
Mechanics section (scripts/mechanics.py: renderer, formulas, charts; embedded tables read data/). Derived relations (crafted from, used in, dropped by,
crafted at) are computed here, not stored in data/. Every page sets <base href> to the site root,
so all links are root-relative and the site works from any sub-path or straight from disk.

Item stats per quality level follow the game's own formulas (assembly_valheim):
  ItemDrop.ItemData.GetDamage/GetArmor/GetMaxDurability/GetBaseBlockPower: base + (q-1) * perLevel
  Piece.Requirement.GetAmount(q):     q=1 amount; q=2,3 (q-1)*perLevel; q>=4 (4+(q-4)/2)*perLevel
  Recipe.GetRequiredStationLevel(q):  max(1, stationLevel) + q - 1
"""
import functools
import hashlib
import html
import json
import math
import re
import shutil
import sys
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import mechanics  # noqa: E402  (renderer, charts and formulas for the Mechanics section)
import well  # noqa: E402  (the home page's tech tree, #68)

DATA = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data"
ICONS = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / ".cache/dump/public/icons"
OUT = Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / ".cache/site/public"
# Location renders (scripts/extract-renders.py, #52), next to the icons by default; optional, like the icons
RENDERS = Path(sys.argv[4]) if len(sys.argv) > 4 else ICONS.parent / "renders"
STATIC = ROOT / "site"
SKILL = ROOT / "skills/mimir"  # the Claude skill (#84), published as mimir-skill.zip
MECH_SRC = STATIC / "mechanics"  # hand-written Markdown pages, see scripts/mechanics.py
# per page: the game version its cited code was verified against, and what changed since (scripts/mechanics_sources.py)
MECH_VERIFIED = json.loads((MECH_SRC / "verified.json").read_text(encoding="utf-8")) if (MECH_SRC / "verified.json").is_file() else {}


def load(name: str):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


META = load("meta")
SITE_NAME = "Mimir's Well"  # shown on the site; the project itself is "mimir"
SITE_URL = "https://mimir.slackworks.com/"  # where it is deployed (GitHub Pages): canonical links, the sitemap and llms.txt
ITEMS = {i["id"]: i for i in load("items")}
CREATURES = {c["id"]: c for c in load("creatures")}
PIECES = {p["id"]: p for p in load("pieces")}
EFFECTS = {e["id"]: e for e in load("status_effects")}
PLAYER = load("player")
# Damage types most creatures are immune to (chop, pickaxe, spirit): DPS leaves them out, with a note for the
# non-tool ones (mechanics.ignored_damage)
IGNORED = mechanics.ignored_damage([c for c in CREATURES.values() if not c.get("unobtainable")])
RECIPES = load("recipes")
SPAWNS = load("spawns")
SOURCES = {s["id"]: s for s in load("sources")}
# normalize currently emits some conversions twice (#18)
PROCESSING = list({json.dumps(p, sort_keys=True): p for p in load("processing")}.values())
HAVE_ICONS = {p.stem for p in ICONS.glob("*.png")} if ICONS.is_dir() else set()
HAVE_RENDERS = {str(p.relative_to(RENDERS).with_suffix("")) for p in RENDERS.glob("**/*.webp")} if RENDERS.is_dir() else set()
used_renders = set()
RAIDS = load("raids")
RAID_EVENTS = {e["id"]: e for e in RAIDS["events"]}
LOCATIONS = load("locations")
LOCATION_BY_ID = {x["id"]: x for x in LOCATIONS}
ROOMS = {r["id"]: r for r in load("rooms")}
ALT_BIOMES = load("alt_biomes")

TRAY = "Feaster"  # the Serving Tray (normalize.TRAY): items with `servedFrom` are set out with it
KINDS = {"item": "items", "creature": "creatures", "piece": "pieces", "effect": "effects"}
WEAPONS = {"OneHandedWeapon", "TwoHandedWeapon", "TwoHandedWeaponLeft", "Bow", "Torch"}
ARMOR = {"Helmet", "Chest", "Legs", "Shoulder"}
TYPE_LABELS = {  # index order
    "OneHandedWeapon": "One-handed weapons", "TwoHandedWeapon": "Two-handed weapons",
    "TwoHandedWeaponLeft": "Two-handed weapons (left)", "Bow": "Bows and crossbows", "Ammo": "Ammo",
    "AmmoNonEquipable": "Ammo (non-equipable)", "Shield": "Shields", "Helmet": "Helmets", "Chest": "Chest armor",
    "Legs": "Leg armor", "Shoulder": "Capes", "Utility": "Utility", "Trinket": "Trinkets", "Tool": "Tools",
    "Torch": "Torches", "Consumable": "Food and potions", "Fish": "Fish", "Material": "Materials",
    "Trophy": "Trophies", "Misc": "Miscellaneous", "Customization": "Customization",
}
PROCESS_LABELS = {"smelter": "Smelting", "cooking": "Cooking", "fermenter": "Fermenting"}

esc = html.escape
RICH_TEXT = re.compile(r"</?(?:color|b|i|size)\b[^>]*>", re.I)


def clean(s) -> str:
    """Display text: drop Unity rich-text tags (<color=orange>...)."""
    return RICH_TEXT.sub("", str(s or "")).strip()


def pretty_id(s: str) -> str:
    s = re.sub(r"^(piece_|SetEffect_|SE_|Potion_)", "", s)
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s.replace("_", " "))
    return s.strip().capitalize() if s.islower() else s.strip()


def words(key: str) -> str:
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", key).capitalize()


def num(v) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        v = round(v, 2)
        if v == int(v):
            v = int(v)
    return f"{v:,}" if isinstance(v, int) and abs(v) >= 10000 else str(v)


def duration(sec) -> str:
    if sec >= 60 and sec % 60 == 0:
        return f"{sec // 60:g} min" if isinstance(sec, int) else f"{sec / 60:g} min"
    return f"{num(sec)} s"


def pct(v) -> str:
    return f"{num(round(v * 100, 1))}%"


def rng(lo, hi) -> str:
    """A range for display; one value when the top isn't above the bottom (Ashlands trees have stackMin 2, stackMax 1,
    which DropTable.AddItemToList rolls as Random.Range(2, 2) = 2)."""
    return num(lo) if hi <= lo else f"{num(lo)}–{num(hi)}"


def drop_amount(d: dict) -> str:
    """Drop amounts are Random.Range(min, max) on ints, whose upper bound is exclusive (CharacterDrop.GenerateDropList)."""
    lo, hi = d.get("min", 1), d.get("max", 1)
    return rng(lo, hi - 1 if hi > lo else hi)


def stars(lo, hi) -> str:
    """Spawn data holds creature levels; stars = level - 1 (Character.SetLevel, 1 = no star)."""
    return rng(max(0, lo - 1), max(0, hi - 1))


def mech_link(page_id: str, text: str) -> str:
    """Link to a mechanics page; plain text if the page has no source (so data pages never link to nothing)."""
    if not (MECH_SRC / f"{page_id}.md").is_file():
        return esc(text)
    return f'<a href="mechanics/{page_id}.html">{esc(text)}</a>'


# --- entity registry and links --------------------------------------------------------------

def icon_of(kind: str, e: dict):
    """Creatures have no icon of their own; use their trophy's."""
    if kind == "creature":
        return next((ITEMS[d["item"]].get("icon") for d in e.get("drops", [])
                     if ITEMS.get(d["item"], {}).get("type") == "Trophy"), None)
    return e.get("icon")


def entity(kind: str, id_: str):
    return {"item": ITEMS, "creature": CREATURES, "piece": PIECES, "effect": EFFECTS}[kind].get(id_)


def has_page(kind: str, id_: str) -> bool:
    e = entity(kind, id_)
    return e is not None and not e.get("unobtainable") \
        and not (kind == "item" and (e.get("internal") or e.get("enemyOnly"))) and id_ not in MERGED[kind]


def original(item_id: str) -> str:
    """The player item an enemy-only copy imitates (FW_HelmetBronze -> HelmetBronze), else the id itself."""
    orig = item_id.split("_", 1)[-1]
    if ITEMS.get(item_id, {}).get("enemyOnly") and orig in ITEMS and ITEMS[orig].get("name") == ITEMS[item_id].get("name"):
        return orig
    return item_id


def base_name(kind: str, id_: str) -> str:
    e = entity(kind, id_)
    name = clean(e.get("name")) if e else ""
    return name if name and "$" not in name else pretty_id(id_)  # unresolved $token: the prefab id, prettified


def name_of(kind: str, id_: str) -> str:
    id_ = MERGED[kind].get(id_, id_)
    q = QUALIFIED[kind].get(id_)
    return f"{base_name(kind, id_)} ({q})" if q else base_name(kind, id_)


def href(kind: str, id_: str) -> str:
    return f"{KINDS[kind]}/{quote(id_)}.html"


def icon(name, cls="ico", alt: str = "") -> str:
    """`alt`: only for a page's own icon (header); next to a name it would be read twice."""
    if not name or name not in HAVE_ICONS:
        return f'<span class="{cls} noico"></span>'
    return f'<img class="{cls}" src="icons/{quote(name)}.png" alt="{esc(alt)}" loading="lazy">'


def link(kind: str, id_: str, qty=None) -> str:
    id_ = MERGED[kind].get(id_, id_)
    e = entity(kind, id_)
    q = f'<span class="qty">×{esc(str(qty))}</span>' if qty is not None else ""
    label = f'{icon(icon_of(kind, e) if e else None)}<span>{esc(name_of(kind, id_))}</span>{q}'
    if has_page(kind, id_):
        return f'<a class="ref" href="{href(kind, id_)}">{label}</a>'
    return f'<span class="ref">{label}</span>'


def lure_text(lu: dict) -> str:
    """When a lure (WispSpawner) makes another: its conditions and odds."""
    return (f'{"at night, " if lu.get("night") else ""}under {pct(lu["maxCover"])} cover: a try every 10 s, '
            f'at least {duration(lu["interval"])} apart, {pct(lu["chance"])} each; up to {num(lu["max"])} within '
            f'{num(lu["area"])} m')


def source_name(s: dict) -> str:
    if s.get("name") and "$" not in s["name"]:
        return clean(s["name"])
    parent = next((p for p in SOURCES.values() if p.get("becomes") == s["id"]), None)
    if parent:
        return f"{source_name(parent)} ({s['kind']})"
    return pretty_id(s["id"])


def biome_stage(b: str) -> int:
    """A biome's progression stage index; Ocean (not a stage) counts as the first."""
    return STAGES.index(b) if b in STAGES else 0


def first_stage(s: dict) -> dict:
    """The source whose placement a later stage of a multi-stage object shares (giant_brain_frac -> giant_brain):
    walks `becomes` back while the stage has no biomes, locations or planters of its own."""
    while not (s.get("biomes") or s.get("locations") or s.get("placedBy")) and s.get("id") in BECOMES_FROM:
        s = BECOMES_FROM[s["id"]]
    return s


def place_parts(s: dict) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Where a source is found, as (stage, html) text parts and (stage, html) render thumbnails: a fish's biomes, a
    trader's locations (with biomes), or a world source's biomes, locations (dungeon rooms marked, long lists cut) and
    the pieces that plant or build it. A location's stage is its earliest biome's."""
    if s["kind"] == "trader":
        return [(LOCATION_STAGE.get(x["location"], 0),
                 f"{esc(pretty_id(x['location']))} ({', '.join(biome_link(b) for b in x['biomes'])})")
                for x in s["locations"]], []
    s = first_stage(s)
    places = [(biome_stage(b), biome_link(b)) for b in s.get("biomes", [])]
    if s["kind"] == "fishing":
        return places, []
    locs = list({(x["location"], bool(x.get("dungeon"))): x for x in s.get("locations", [])}.values())
    locs.sort(key=lambda x: LOCATION_STAGE.get(x["location"], 0))  # the earliest shown when the list is cut
    shown = list(dict.fromkeys((LOCATION_STAGE.get(x["location"], 0), h) for x in locs[:4]
                               for h in place_html(x, LOCATION_STAGE.get(x["location"], 0))))  # Fuling villages look alike
    places += [p for p in shown if not p[1].startswith('<a class="place"')]
    if len(locs) > 4:
        places.append((min(LOCATION_STAGE.get(x["location"], 0) for x in locs[4:]), f"{len(locs) - 4} more location{'s' if len(locs) > 5 else ''}"))
    if by := [p for p in s.get("placedBy", []) if has_page("piece", p)]:
        lured = all(PIECES[p].get("lures") for p in by)
        places.append((min(stage_of("piece", p) for p in by),
                       ("lured by " if lured else "planted or built: ") + ", ".join(link("piece", p) for p in by)))
    return places, [p for p in shown if p[1].startswith('<a class="place"')]


def staged_join(parts: list[tuple[int, str]]) -> str:
    """Comma-separated (stage, html) parts, each past the reader's stage hidden with its comma. Sorted by stage so
    the hidden ones trail (a hidden part never leaves a dangling comma)."""
    out = ""
    for n, (st, h) in enumerate(sorted(parts, key=lambda p: p[0])):
        out += f'<span{stage_attr(st)}>{", " if n else ""}{h}</span>' if st else f'{", " if n else ""}{h}'
    return out


def source_places(s: dict) -> str:
    places, thumbs = place_parts(s)
    return staged_join(places) + (f'<div class="places">{"".join(h for _, h in thumbs)}</div>' if thumbs else "")


def source_stage(s: dict) -> int:
    """The earliest stage where a source is placed (its row's stage in Found in); a later stage of a multi-stage
    object takes its first stage's. One placed nowhere we know (tree stumps, ruin pieces) could be anywhere: it
    shows only with no filter."""
    places, thumbs = place_parts(s)
    if places or thumbs:
        return min(st for st, _ in places + thumbs)
    parent = next((p for p in SOURCES.values() if p.get("becomes") == s["id"]), None)
    return source_stage(parent) if parent else len(STAGES) - 1


# Player names for locations the game doesn't name (camps built by a DungeonGenerator)
LOCATION_NAMES = {"GoblinCamp2": "Fuling village", "GoblinCamp2_1": "Fuling village"}


def location_label(id_: str, variant: bool = True, part: str = "") -> str:
    """A location's player-visible name (locations.json `name`, or LOCATION_NAMES) and `part` ("dungeon"), followed
    by its prefab id to tell variants apart ("Infested Mine (Mistlands_DvergrTownEntrance1)"); the prettified id
    when it has none."""
    name = LOCATION_NAMES.get(id_) or LOCATION_BY_ID.get(id_, {}).get("name")
    label = (name or pretty_id(id_)) + (f" {part}" if part else "")
    return f"{label} ({id_})" if name and variant else label


def thumb_label(id_: str, part: str = "", after: str = "") -> str:
    """location_label for a thumbnail: the name (then `after`, markup), then the prefab id on its own smaller line,
    breaking after an underscore, or anywhere (a long id is wider than the thumbnail)."""
    label = esc(location_label(id_, variant=False, part=part)) + after
    named = LOCATION_NAMES.get(id_) or LOCATION_BY_ID.get(id_, {}).get("name")
    return label + (f' <span class="variant">{esc(id_).replace("_", "_<wbr>")}</span>' if named else "")


# Dungeons (#89): locations players enter (an interior, or a generated underground dungeon), one page per player
# name with its variants (Crypt2/3/4: Burial Chambers). Every other location world generation places gets a page
# under locations/ the same way (unnamed ones: one per prefab).
DUNGEONS: dict[str, list[str]] = {}
for _l in LOCATIONS:
    if _l.get("interior") or _l.get("dungeon"):
        DUNGEONS.setdefault(location_label(_l["id"], variant=False), []).append(_l["id"])
DUNGEON_OF = {i: name for name, ids in DUNGEONS.items() for i in ids}
PLACES: dict[str, list[str]] = {}
for _l in LOCATIONS:
    if _l["id"] not in DUNGEON_OF and (_l.get("placement") or {}).get("quantity"):
        PLACES.setdefault(location_label(_l["id"], variant=False), []).append(_l["id"])


def name_slug(name: str) -> str:
    """A page name as a file name, accents dropped (Mörkhalla -> morkhalla)."""
    return mechanics.slug(unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode())


def dungeon_href(name: str) -> str:
    return f"dungeons/{name_slug(name)}.html"


def place_href(name: str) -> str:
    return f"locations/{name_slug(name)}.html"


LOCATION_HREF = ({i: dungeon_href(n) for n, ids in DUNGEONS.items() for i in ids}
                 | {i: place_href(n) for n, ids in PLACES.items() for i in ids})
assert len({place_href(n) for n in PLACES}) == len(PLACES), "two location pages share a file name"


def location_ref(id_: str, part: str = "") -> str:
    """A location's label (location_label), linked to its page when it has one."""
    label = esc(location_label(id_, part=part))
    return f'<a href="{LOCATION_HREF[id_]}">{label}</a>' if id_ in LOCATION_HREF else label


def thumb(path: str, label: str, stage: int = 0, to: str = "") -> str:
    """A render (renders/<path>.webp) as a thumbnail linking to the full image (or `to`), with its label under it."""
    used_renders.add(path)
    src = f'renders/{quote(path)}.webp'
    return (f'<a class="place" href="{to or src}"{stage_attr(stage)}><img src="{src}" alt="" loading="lazy">'
            f'<span>{label}</span></a>')


def chance_note(chance, title: str) -> str:
    return f' <span class="chance" title="{esc(title)}">({num(chance)}% of them)</span>'


def place_html(x: dict, stage: int = 0) -> list[str]:
    """A location a source or piece is in: its render as a thumbnail linking to the full image when there is one,
    the name, and the share of copies that have it (`chance`). In an outdoor camp, each room that holds it (`rooms`:
    the bonfire of a Fuling village), with the room's render and the share of copies of that room that have it;
    in an underground dungeon, "dungeon"."""
    if x.get("rooms"):
        out = []
        for r in x["rooms"]:
            render = f'rooms/{r["room"]}' in HAVE_RENDERS
            room = esc(pretty_id(re.sub(r"^[a-z]+_", "", r["room"])))
            label = (thumb_label(x["location"], after=f": {room}") if render
                     else f'{esc(location_label(x["location"]))}: {room}')
            if "chance" in r:
                label += chance_note(r["chance"], "Rolled per copy of this part of the camp: not every one has it")
            label += location_biomes(x["location"], linked=not render)
            out.append(thumb(f'rooms/{r["room"]}', label, stage) if render else label)
        return out
    render = x["location"] in HAVE_RENDERS
    part = "dungeon" if x.get("dungeon") else ""
    name = thumb_label(x["location"], part) if render else location_ref(x["location"], part)
    if "chance" in x:
        name += chance_note(x["chance"], "Rolled when the location is placed: not every copy has it")
    name += location_biomes(x["location"], linked=not render)
    to = LOCATION_HREF.get(x["location"], "")
    return [thumb(x["location"], name, stage, to) if render else name]


def location_biomes(loc: str, linked: bool = True) -> str:
    """The biomes a location is placed in, after its name: linked, or plain inside a thumbnail (already a link)."""
    bs = LOCATION_BIOMES.get(loc, [])
    if not bs:
        return ""
    names = ", ".join(biome_link(b) if linked else esc(BIOMES.get(b, words(b))) for b in bs)
    return f' <span class="biomes">({names})</span>'


def biome_link(b: str) -> str:
    """A biome's name, linked to its page."""
    return f'<a href="biomes/{quote(b)}.html">{esc(BIOMES[b])}</a>' if b in BIOMES else esc(words(b))


def key_setter(key: str) -> dict | None:
    """The creature whose death sets a global key (shortest id of its copies), matched ignoring case as
    ZoneSystem.GetGlobalKey does."""
    setters = [c for c in CREATURES.values() if (c.get("defeatKey") or "").lower() == key.lower()
               and not c.get("unobtainable") and "nochest" not in c["id"]]
    return min(setters, key=lambda c: (len(c["id"]), c["id"])) if setters else None


def hildir_chest(key: str) -> dict | None:
    """Hildir's chest whose return sets the key (Hildir1..3)."""
    return ITEMS.get("chest_hildir" + key[6:]) if re.fullmatch(r"hildir\d", key, re.I) else None


def a_an(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def key_label(key: str, done: bool = False) -> str:
    """The condition behind a global key (trader offers, raids): the boss or creature whose death sets it, Hildir's
    returned chest, or the key. `done`: as a past deed ("defeated X") instead of an action ("defeating X")."""
    if c := key_setter(key):
        verb = ("defeated" if done else "defeating") if c.get("boss") else \
            f'{"killed" if done else "killing"}{"" if c.get("named") else " " + a_an(name_of("creature", c["id"]))}'
        return f"{verb} {link('creature', c['id'])}"
    if chest := hildir_chest(key):
        return f"{'returned' if done else 'returning'} {link('item', chest['id'])}"
    return f"<code>{esc(key)}</code>"


# --- derived relations ----------------------------------------------------------------------

crafted_by = defaultdict(list)       # item -> recipes producing it
used_in_recipe = defaultdict(list)   # item -> recipes consuming it
# --- variants: prefabs sharing a display name ------------------------------------------------
# Identical copies (Troll / Troll_sleeping, FishRaw / FishAnglerRaw) merge into one page; the rest get a qualifier
# derived from the words their ids don't share: "Skeleton (Swamp, no bow)", "Kall Fimbulbringer (phase 2)".

ID_WORDS = {"NoArcher": "noarcher", "NonSleeping": "nonsleeping", "DualWield": "dualwield", "DeepNorth": "deepnorth",
            "deepNorth": "deepnorth"}
QUALIFIERS = {  # id word -> label; "" drops the word
    "sleeping": "sleeping", "nonsleeping": "awake", "nochest": "raid", "ranged": "archer", "noarcher": "no bow",
    "deepnorth": "Deep North", "meadows": "Meadows", "mountains": "Mountain", "mountain": "Mountain",
    "swamps": "Swamp", "swamp": "Swamp", "ashlands": "Ashlands", "dualwield": "dual-wield", "p2": "phase 2",
    "p3": "phase 3", "fem": "female", "tenta": "", "piece": "", "treasure": "", "loot": "", "notext": "no text",
    "itemstand": "", "itemstandh": "horizontal",
}


def id_words(id_: str) -> list[str]:
    for k, v in ID_WORDS.items():
        id_ = id_.replace(k, f"_{v}_")
    return [w.lower() for part in id_.split("_") for w in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", part)]


def qualifier(id_: str, others: list[str], name: str) -> str:
    """Words of the id that the other ids (or the display name) don't have, as labels."""
    common = set.intersection(*(set(id_words(o)) for o in [id_, *others]))
    named = set(re.findall(r"[a-z0-9]+", name.lower()))
    stems = {re.sub(r"\d+$", "", w) for o in others for w in id_words(o)}

    def label(w):
        m = re.fullmatch(r"([a-z]+?)0*(\d+)", w)  # corner2 next to corner, gift1 next to gift2: just the number
        return m.group(2) if m and m.group(1) in stems else QUALIFIERS.get(w, w)
    labels = [label(w) for w in id_words(id_) if w not in common and w not in named]
    return ", ".join(dict.fromkeys(x for x in labels if x))


def variants(kind: str, coll: dict, shown, primary=lambda id_: False, other="") -> tuple[dict, dict]:
    """(merged id -> page id, page id -> qualifier) for entities whose display names collide. When exactly one
    of a group is `primary` (the buildable piece), it keeps the plain name, and the others are at least `other`."""
    groups = defaultdict(list)
    for id_ in sorted(coll):
        if shown(id_):
            groups[base_name(kind, id_)].append(id_)
    merged, qualified = {}, {}
    for name, ids in groups.items():
        if len(ids) < 2:
            continue
        pages = []
        for id_ in sorted(ids, key=lambda x: (len(x), x)):  # the shortest id of identical copies keeps the page
            same = {k: v for k, v in coll[id_].items() if k not in ("id", "stage", "via")}  # stage, via: how it's reached
            twin = next((p for p in pages if {k: v for k, v in coll[p].items() if k not in ("id", "stage", "via")} == same), None)
            if twin:
                merged[id_] = twin
            else:
                pages.append(id_)
        main = [p for p in pages if primary(p)]
        for id_ in pages:
            if len(main) == 1 and id_ == main[0]:
                continue
            q = qualifier(id_, [o for o in pages if o != id_], name) if len(pages) > 1 else ""
            if len(main) == 1 and not q:
                q = other
            if q:
                qualified[id_] = q
        labels = defaultdict(list)
        for id_ in pages:
            labels[qualified.get(id_, "")].append(id_)
        for ids_ in labels.values():  # still ambiguous: fall back to the id
            if len(ids_) > 1:
                for id_ in ids_:
                    qualified[id_] = pretty_id(id_)
    return merged, qualified


MERGED, QUALIFIED = {k: {} for k in KINDS}, {k: {} for k in KINDS}
MERGED["item"], QUALIFIED["item"] = variants(
    "item", ITEMS, lambda i: not (ITEMS[i].get("internal") or ITEMS[i].get("enemyOnly") or ITEMS[i].get("unobtainable")))
MERGED["creature"], QUALIFIED["creature"] = variants("creature", CREATURES, lambda c: not CREATURES[c].get("unobtainable"))
MERGED["piece"], QUALIFIED["piece"] = variants("piece", PIECES, lambda p: not PIECES[p].get("unobtainable"), lambda p: bool(PIECES[p].get("tools")),
                                                    "world")


def variant_note(kind: str, id_: str) -> str:
    """For an entry of a merged copy shown on its page: what sets the copy apart ("sleeping")."""
    page_id = MERGED[kind].get(id_)
    return qualifier(id_, [page_id], base_name(kind, id_)) or pretty_id(id_) if page_id else ""


used_in_piece = defaultdict(list)    # item -> pieces built with it
crafted_at = defaultdict(list)       # station piece -> recipes
built_at = defaultdict(list)         # station piece -> pieces needing it nearby
extensions = defaultdict(list)       # station piece -> extension pieces
process_from = defaultdict(list)     # item -> conversions consuming it (input or fuel)
process_to = defaultdict(list)       # item -> conversions producing it
produced_by = defaultdict(list)      # item -> pieces making it on their own (beehive, sap extractor)
process_at = defaultdict(list)       # station -> conversions
dropped_by = defaultdict(list)       # item -> (creature id, drop)
found_in = defaultdict(list)         # item -> (source, text)
bait_for = defaultdict(list)         # bait item -> fish ids
sold_by = defaultdict(list)          # item -> (trader, offer)
effect_users = defaultdict(list)     # effect -> (kind, id, how): items, and creatures through their attack items
spawns_of = defaultdict(list)        # creature -> spawn entries
tool_pieces = defaultdict(list)      # tool item -> pieces
served_as = defaultdict(list)        # item set out with the Serving Tray -> the feast items eaten from it
set_members = defaultdict(list)      # set name -> items
world_copies = defaultdict(list)     # buildable piece -> world pieces with the same name (Hildir's campfire)


def world_piece(p: dict) -> bool:
    """A piece players can't build that stands in the world: a loot chest, a ruin, a trader's campfire."""
    return not p.get("tools") and bool(p.get("locations"))


def breaks_into(p: dict) -> list[tuple[str, int]]:
    """(item, amount) a world piece drops when broken: part of its cost (mechanics.world_piece_drop)."""
    if not world_piece(p) or not p.get("health"):
        return []
    return [(r["item"], mechanics.world_piece_drop(r["amount"])) for r in p.get("resources", [])
            if not r.get("noRecover") and r.get("amount")]


for r in RECIPES:
    if ITEMS.get(r.get("item"), {}).get("unobtainable"):
        continue
    if r.get("item"):
        crafted_by[r["item"]].append(r)
    for res in r["resources"]:
        used_in_recipe[res["item"]].append(r)
    if r.get("station"):
        crafted_at[r["station"]].append(r)
for p in PIECES.values():
    if p.get("unobtainable"):
        continue
    if world_piece(p):  # not built: its cost is what breaking it gives, its station doesn't matter
        for it, n in breaks_into(p):
            found_in[it].append(({"id": p["id"], "name": name_of("piece", p["id"]), "kind": "piece",
                                  "piece": p["id"], "locations": p["locations"]}, f"{n}, when broken"))
        continue
    for res in p.get("resources", []):
        used_in_piece[res["item"]].append(p)
    if p.get("station"):
        built_at[p["station"]].append(p)
    if p.get("extends"):
        extensions[p["extends"]].append(p)
    for t in p.get("tools", []):
        tool_pieces[t].append(p)
    if p.get("produces"):
        produced_by[p["produces"]["item"]].append(p)
made_by_piece = defaultdict(list)   # piece -> world sources it plants, breeds or lures (sources' placedBy)
for s in SOURCES.values():
    for p in s.get("placedBy", []):
        made_by_piece[p].append(s)
_built = {}
for p in PIECES.values():
    if p.get("tools") and has_page("piece", p["id"]):
        _built.setdefault(base_name("piece", p["id"]), p["id"])
for p in PIECES.values():
    if world_piece(p) and has_page("piece", p["id"]) and base_name("piece", p["id"]) in _built:
        world_copies[_built[base_name("piece", p["id"])]].append(p["id"])
for c in PROCESSING:
    process_from[c["from"]].append(c)
    if c.get("fuel") and c["fuel"] != c["from"]:
        process_from[c["fuel"]].append(c)
    process_to[c["to"]].append(c)
    process_at[c["station"]].append(c)
for c in CREATURES.values():
    if c.get("unobtainable"):
        continue
    for d in c.get("drops", []):
        dropped_by[d["item"]].append((c["id"], d))
for s in SOURCES.values():
    for o in s.get("sells", []):
        sold_by[o["item"]].append((s, o))
    for b in s.get("baits", []):
        bait_for[b["item"]].append(s["id"])
    if s.get("pickable"):
        pk = s["pickable"]
        if "oneOf" in pk:  # a treasure pile gives one of these at random
            for o in pk["oneOf"]:
                found_in[o["item"]].append((s, f"one of {len(pk['oneOf'])}: ×{rng(o.get('min', 1), o.get('max', 1))}"))
        else:
            found_in[pk["item"]].append((s, f"pick ×{num(pk.get('amount', 1))}"))
    dr = s.get("drops") or {}
    for it in dr.get("items", []):
        found_in[it["item"]].append((s, rng(it.get("min", 1), it.get("max", 1))))
    if s.get("becomes") in ITEMS:  # breaks into the item itself (Destructible.m_spawnWhenDestroyed)
        found_in[s["becomes"]].append((s, "1, when destroyed"))
for c in CREATURES.values():  # creature attacks (internal items) that apply an effect: the creature gives it
    if not c.get("unobtainable"):
        for a in c.get("attacks", []):
            if (eff := ITEMS.get(a, {}).get("attackEffect")) and ITEMS[a].get("internal"):
                effect_users[eff].append(("creature", c["id"], "attack"))
for i in ITEMS.values():
    if i.get("internal") or i.get("enemyOnly") or i.get("unobtainable"):
        continue
    if i.get("servedFrom"):
        served_as[i["servedFrom"]].append(i["id"])
    if i.get("consumeEffect"):
        effect_users[i["consumeEffect"]].append(("item", i["id"], "consumed"))
    if i.get("equipEffect"):
        effect_users[i["equipEffect"]].append(("item", i["id"], "equipped"))
    if i.get("attackEffect"):
        effect_users[i["attackEffect"]].append(("item", i["id"], "on hit"))
    if i.get("guardianPower"):
        effect_users[i["guardianPower"]].append(("item", i["id"], "offered at its boss stone"))
    if (i.get("adrenaline") or {}).get("effect"):
        effect_users[i["adrenaline"]["effect"]].append(("item", i["id"], "full adrenaline"))
    if i.get("set"):
        set_members[i["set"]["name"]].append(i["id"])
        if i["set"].get("effect"):
            effect_users[i["set"]["effect"]].append(("item", i["id"], f"set of {i['set']['size']}"))
for s in SPAWNS:
    spawns_of[s["creature"]].append(s)

EFFECT_GROUPS = {  # status effects index sections, in this order: (anchor, heading)
    "power": "Forsaken powers", "mead": "Meads and food", "set": "Armor set bonuses",
    "equipment": "Equipment and weapons", "debuff": "Damage and debuffs", "creature": "Creature abilities",
    "status": "Environment and status",
}
DAMAGE_EFFECTS = {"Burning", "Frost", "Lightning", "Poison", "Spirit"}  # Character.AddFireDamage/AddFrostDamage/...


def effect_group(e: dict) -> str:
    """Where a status effect goes on the index: from what gives it (effect_users), then its stats, then its id."""
    how = {(k, h.split(" ")[0]) for k, _, h in effect_users[e["id"]]}
    stats = e.get("stats") or {}
    if ("item", "offered") in how or e["id"].startswith("GP_"):
        return "power"
    if ("item", "set") in how or e["id"].startswith("SetEffect_"):  # the Fishing Hat's is its equip effect
        return "set"
    if ("item", "consumed") in how or e["id"].startswith("Potion_"):
        return "mead"
    if ("item", "equipped") in how or ("item", "full") in how or e["id"].startswith("Trinket"):
        return "equipment"
    if e["id"] in DAMAGE_EFFECTS or e["type"] == "SE_Harpooned" or (stats.get("speedModifier") or 0) < 0:
        return "debuff"  # a damage type's effect, or one that slows (Tared, Slimed, Immobilized)
    if ("creature", "attack") in how or e["id"].startswith("SE_Dvergr_"):
        return "creature"
    if ("item", "on") in how:  # a player weapon's effect on its user (staff shield)
        return "equipment"
    return "status"
for kind, rels in {"item": [crafted_by, used_in_recipe, used_in_piece, process_from, process_to, dropped_by,
                            found_in, bait_for, sold_by, tool_pieces, served_as],
                   "creature": [spawns_of],
                   "piece": [crafted_at, built_at, extensions, process_at]}.items():
    for variant, page_id in MERGED[kind].items():  # a merged copy's relations show on its page
        for rel in rels:
            if variant in rel:
                rel[page_id].extend(rel.pop(variant))

BIOMES = {  # game progression order (creatures index)
    "Meadows": "Meadows", "BlackForest": "Black Forest", "Swamp": "Swamp", "Mountain": "Mountain",
    "Plains": "Plains", "Mistlands": "Mistlands", "AshLands": "Ashlands", "DeepNorth": "Deep North", "Ocean": "Ocean",
}
STAGES = ["Meadows", "BlackForest", "Swamp", "Mountain", "Plains", "Mistlands", "AshLands", "DeepNorth",
          "PostGame"]  # normalize.STAGES
STAGE_NAMES = BIOMES | {"PostGame": "Post-game"}  # PostGame isn't a biome: after the last boss
LOCATION_BIOMES = {x["id"]: x.get("biomes", []) for x in LOCATIONS}
LOCATION_STAGE = {x["id"]: min((biome_stage(b) for b in x.get("biomes", [])), default=0) for x in LOCATIONS}  # earliest biome
STAGE_KEY = "mimir-stage"  # localStorage: the last stage the reader wants to see (index into STAGES, or "all")
# the head script setting <html data-max> before the page renders; a new reader (nothing stored) starts at Meadows
STAGE_INIT = (f'let m = null; try {{ m = localStorage.getItem("{STAGE_KEY}"); }} catch (e) {{}} '
              f'if (m !== "all") document.documentElement.dataset.max = m ?? "0";')
POSTGAME_ICON = "HelmetCrownofValheim"  # the home page's "Up to" picker: no boss closes Post-game; the Crown of Valheim
PAGE_STAGE = {k: {} for k in KINDS}  # page id -> stage index; a merged page takes its earliest copy's
for _kind, _coll in (("item", ITEMS), ("creature", CREATURES), ("piece", PIECES), ("effect", EFFECTS)):
    for _id, _e in _coll.items():
        if _e.get("stage") in STAGES:
            _page, _s = MERGED[_kind].get(_id, _id), STAGES.index(_e["stage"])
            PAGE_STAGE[_kind][_page] = min(_s, PAGE_STAGE[_kind].get(_page, _s))


def stage_of(kind: str, id_: str) -> int:
    """Progression stage of an entry's page (#24); none (couldn't be settled) counts as the first."""
    return PAGE_STAGE[kind].get(MERGED[kind].get(id_, id_), 0)


def stage_attr(stage: int) -> str:
    """data-stage for an element the stage filter hides (site/style.css rules from stage_css())."""
    return f' data-stage="{stage}"' if stage else ""


def stage_css() -> str:
    """Rules hiding everything past the reader's stage (<html data-max>, set from localStorage before the page
    renders) and showing a later page's spoiler banner instead."""
    later = [(m, s) for m in range(len(STAGES) - 1) for s in range(m + 1, len(STAGES))]
    hide = ",\n".join(f'html[data-max="{m}"] [data-stage="{s}"]' for m, s in later)
    show = ",\n".join(f'html[data-max="{m}"] p.spoiler[data-stage="{s}"]' for m, s in later)
    hint = ",\n".join(f'html[data-max="{m}"] p.stagehint[data-later="{s}"]' for m, s in later)
    return (f"\n/* stage filter (#24), generated by build-site.py */\n{hide} {{ display: none; }}\n"
            f"{show},\n{hint} {{ display: block; }}\n")


def stage_hint(fragment: str, what: str) -> str:
    """A note under staged HTML (a table), shown only while the filter hides some of it (data-later: the latest
    data-stage in it)."""
    last = max(map(int, re.findall(r'data-stage="(\d+)"', fragment)), default=0)
    return (f'<p class="note stagehint" data-later="{last}">Some {what} are hidden: they come after the biome '
            f'chosen in "Up to".</p>') if last else ""


def biome_weights(cid: str, seen: frozenset = frozenset()) -> dict[str, float]:
    """How strongly a creature belongs to each biome. Each world, location or dungeon spawn spreads one unit over
    its biomes, so a spawn limited to one biome outweighs a night spawn across five. Raids and spawns everywhere
    say nothing. Offspring and hatchlings inherit from their parents; raids are the last resort."""
    def spread(sources):
        w = defaultdict(float)
        for s in spawns_of[cid]:
            bs = [b for b in s.get("biomes", []) if b in BIOMES]
            if s.get("source", "world") in sources and 0 < len(bs) < len(BIOMES):
                for b in bs:
                    w[b] += 1 / len(bs)
        return w

    w = spread({"world", "location", "dungeon"})
    if not w:
        seen |= {cid}
        parents = [s["parent"] for s in spawns_of[cid] if s.get("source") in ("offspring", "growup", "phase")]
        parents += [e["parent"] for s in spawns_of[cid] if s.get("source") == "egg"
                    for e in spawns_of[s["item"]] if e.get("source") == "offspring"]
        for p in parents:
            if p not in seen:
                for b, v in biome_weights(p, seen).items():
                    w[b] += v
    return w or spread({"raid"})


def creature_biomes(cid: str) -> list[str]:
    """Biomes in progression order."""
    w = biome_weights(cid)
    return [b for b in BIOMES if b in w]


def home_biome(cid: str) -> str | None:
    """The biome a creature is listed under: the strongest, the earliest on a tie."""
    w = biome_weights(cid)
    order = list(BIOMES)
    return max(w, key=lambda b: (round(w[b], 6), -order.index(b))) if w else None


# --- page shell -----------------------------------------------------------------------------

written: list[Path] = []


STAGE_OPTIONS = "".join(f'<option value="{i}">{esc(STAGE_NAMES[s])}</option>' for i, s in enumerate(STAGES[:-1])) + \
    f'<option value="">{esc(STAGE_NAMES[STAGES[-1]])}</option>'  # the last stage: no filter
HEADER = f"""<header class="top">
  <a class="brand" href="index.html">{esc(SITE_NAME)}</a>
  <nav>{"".join(f'<a href="{d}/index.html">{d.capitalize()}</a>' for d in KINDS.values())}<a href="biomes/index.html">Biomes</a><a href="locations/index.html">Locations</a><a href="traders/index.html">Traders</a><a href="mechanics/index.html">Mechanics</a></nav>
  <label class="stagesel" title="Hide what you meet after this biome">Up to
  <select id="stage">{STAGE_OPTIONS}</select></label>
  <div class="search"><input id="q" type="search" placeholder="Search…  ( / )" autocomplete="off" aria-label="Search">
  <ol id="results" hidden></ol></div>
</header>
"""


DESC_MAX = 160  # what search results show of a meta description


def meta_description(title: str, body: str, desc: str = "") -> str:
    """A page's meta description (#81): `desc` (seo_* below, #92), else its entry's description (p.desc), else its
    subtitle (p.sub), else a line on the site; plain text, at most about 160 characters."""
    text = desc
    if not text:
        m = re.search(r'<p class="desc">(.*?)</p>', body, re.S) or re.search(r'<p class="sub">(.*?)</p>', body, re.S)
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).split()) if m else ""
    if len(text) < 40 and not desc:  # "In progression order.", a bare type label: not a description
        text = f"{title} in Valheim {META['gameVersion']}, from a reference rebuilt from the game data."
    if "valheim" not in text.lower():
        text = f"Valheim: {text}"
    return text if len(text) <= DESC_MAX else text[:DESC_MAX - 3].rsplit(" ", 1)[0] + "…"


INDEX_DESC = {  # the index pages' search snippets (#92)
    "items/index.html": "Every Valheim item: weapons, armor, food, meads, materials and trophies, with recipes, stats "
                        "and where to find them.",
    "creatures/index.html": "Every Valheim creature and boss by biome: health, damage, weaknesses, drops and where "
                            "they spawn.",
    "pieces/index.html": "Every Valheim building piece and crafting station: costs, comfort, stations and what you "
                         "find in the world.",
    "effects/index.html": "Every Valheim status effect: food, meads, Forsaken powers, set bonuses and debuffs, with "
                          "their stats and durations.",
    "biomes/index.html": "Valheim biomes in progression order: their creatures, bosses, resources, locations and raids.",
    "locations/index.html": "Every Valheim location world generation places, with renders: where it appears, what "
                            "spawns there and what it holds.",
    "dungeons/index.html": "Every Valheim dungeon: where it is, its rooms, creatures, chests and resources.",
    "traders/index.html": "Valheim traders Haldor, Hildir and the Bog Witch: what each sells, prices, unlocks and "
                          "where to find them.",
    "factions/index.html": "Valheim creature factions: which creatures fight each other and which leave each other "
                           "alone.",
    "mechanics/index.html": "How Valheim works, checked in the game's code: damage, blocking, food, skills, taming, "
                            "raids, progression.",
}


def page_title(title: str, kind: str = "") -> str:
    """The <title> (#92): the name, then "Valheim" and what kind of thing it is, the words people search with
    ("Bronze Sword – Valheim one-handed weapon"); the kind also tells apart pages that share a name."""
    if kind:
        return f"{title} – Valheim {kind}"
    return title if "valheim" in title.lower() else f"{title} – Valheim"


# --- search snippets (#92): a page's meta description built from its data -------------------------------------

def sentences(*parts: str) -> str:
    """Join sentences while they fit in a meta description; the first always, and a long one after a short start
    (meta_description shortens it)."""
    out = ""
    for p in parts:
        p = " ".join(clean(p).split())
        if not p:
            continue
        p = p if p[-1] in ".!?…" else p + "."
        if out and len(out) + 1 + len(p) > DESC_MAX and len(out) >= 100:
            break
        out = f"{out} {p}" if out else p
    return out


def and_list(names, n: int = 3) -> str:
    """The first `n` names, "A, B and C"."""
    names = list(dict.fromkeys(names))[:n]
    return ", ".join(names[:-1]) + f" and {names[-1]}" if len(names) > 1 else "".join(names)


ITEM_KINDS = {
    "OneHandedWeapon": "one-handed weapon", "TwoHandedWeapon": "two-handed weapon",
    "TwoHandedWeaponLeft": "two-handed weapon", "Bow": "bow", "Ammo": "ammo", "AmmoNonEquipable": "ammo",
    "Shield": "shield", "Helmet": "helmet", "Chest": "chest armor", "Legs": "leg armor", "Shoulder": "cape",
    "Utility": "utility item", "Trinket": "trinket", "Tool": "tool", "Torch": "torch", "Fish": "fish",
    "Material": "material", "Trophy": "trophy",
}


def item_kind(i: dict) -> str:
    """What an item is, in the words of a search ("one-handed weapon", "food", "mead")."""
    t = i["type"]
    if t in ("Ammo", "AmmoNonEquipable") and "bait" in i["id"].lower():
        return "fishing bait"
    if t == "Bow" and i.get("skill") == "Crossbows":
        return "crossbow"
    if t == "Consumable":
        return "food" if i.get("food") else "mead" if "mead" in name_of("item", i["id"]).lower() else "consumable"
    return ITEM_KINDS.get(t, "item")


def piece_kind(p: dict) -> str:
    if p.get("craftingStation"):
        return "crafting station"
    return "world object" if world_piece(p) else "building piece"


def creature_kind(c: dict) -> str:
    return "boss" if c.get("boss") else "creature"


def needs_names(needs: list, key: str, amounts: bool) -> list[str]:
    """Names of `needs` entries of one kind: with an amount ("8 Bronze") or without (a tool, bait)."""
    kind = {"item": "item", "piece": "piece", "creature": "creature"}[key]
    return [(f'{num(n["amount"])} ' if amounts else "") + name_of(kind, n[key])
            for n in needs if key in n and ("amount" in n) == amounts]


def places_text(places: list) -> str:
    """Where something is placed ([{location}]): the named locations, else the biomes of the unnamed ones (their
    prettified prefab ids, "Wood farm1", mean nothing to a reader)."""
    ids = [x["location"] for x in places]
    named = [location_label(i, variant=False) for i in ids if LOCATION_NAMES.get(i) or LOCATION_BY_ID.get(i, {}).get("name")]
    return and_list(named) or (f"the {and_list([BIOMES.get(b, b) for i in ids for b in LOCATION_BIOMES.get(i, [])])}"
                               if any(LOCATION_BIOMES.get(i) for i in ids) else "")


def via_text(e: dict) -> str:
    """How a player first gets an item, piece or creature (its `via`), as one sentence."""
    v = e.get("via") or {}
    how, src, needs = v.get("how"), v.get("from"), v.get("needs", [])
    cost = and_list(needs_names(needs, "item", True), 4)
    stations = needs_names(needs, "piece", False)
    if how == "craft":
        return f"Crafted{f' at the {stations[0]}' if stations else ''}{f' from {cost}' if cost else ''}"
    if how == "build":
        tools = needs_names(needs, "item", False)
        return f"Built{f' with the {tools[0]}' if tools else ''}{f' from {cost}' if cost else ''}"
    if how == "process" and src in PIECES:
        made = needs_names(needs, "item", False)
        return f"Made{f' from {made[0]}' if made else ''} in the {name_of('piece', src)}"
    if how == "drop" and src in CREATURES:
        return f"Dropped by {name_of('creature', src)}"
    if how == "trader" and src in SOURCES:
        coins = next((n["amount"] for n in needs if n.get("item") == "Coins"), None)
        return f"Sold by {source_name(SOURCES[src])}{f' for {num(coins)} coins' if coins else ''}"
    if how == "fish":
        bait = needs_names(needs, "item", False)
        return f"Caught by fishing{f' with {bait[0]}' if bait else ''}"
    if how == "produce" and src in PIECES:
        return f"Produced by the {name_of('piece', src)}"
    if how == "source" and src in SOURCES:
        s = SOURCES[src]
        where = and_list([BIOMES.get(b, b) for b in s.get("biomes", [])]) or places_text(s.get("locations", []))
        named = s.get("name") and "$" not in s["name"]
        what = {"rock": "Mined from", "tree": "Chopped from", "container": "Found in", "destructible": "From",
                "pickable": "Picked from"}.get(s["kind"], "From")
        if named:
            return f"{what} {source_name(s)}{f' in {where}' if where else ''}".replace("Found in Chest", "Found in chests")
        return f"Picked up in {where}" if where else ""
    if how == "location" and src:
        return f"Found in {places_text([{'location': src}])}"
    if how in ("offspring", "growup", "egg", "summon", "phase") and src in CREATURES:
        word = {"offspring": "Bred from", "growup": "Grows up from", "egg": "Hatches from", "summon": "Summoned by",
                "phase": "Appears when defeating"}[how]
        return f"{word} {name_of('creature', src)}"
    return ""


def seo_item(i: dict) -> str:
    stats = []
    if i.get("damages") and i["type"] in WEAPONS | {"Ammo", "AmmoNonEquipable"}:
        stats.append(", ".join(f"{num(v)} {k}" for k, v in i["damages"].items()))
    if i.get("armor") and i["type"] in ARMOR:
        stats.append(f'{num(i["armor"])} armor')
    if f := i.get("food"):
        stats.append(", ".join(f"{num(f[k])} {k}" for k in ("health", "stamina", "eitr") if f.get(k)))
    stage = PAGE_STAGE["item"].get(i["id"])
    return sentences(f'{name_of("item", i["id"])}: Valheim {item_kind(i)}{"".join(", " + s for s in stats if s)}',
                     via_text(i), f"{STAGE_NAMES[STAGES[stage]]} tier" if stage else "",
                     i.get("description", "") if "$" not in i.get("description", "") else "")


def seo_creature(c: dict) -> str:
    home = home_biome(c["id"])
    drops = [name_of("item", d["item"]) for d in sorted(c.get("drops", []), key=lambda d: -d.get("chance", 1))
             if has_page("item", d["item"])]
    weak = [k for k, v in (c.get("damageModifiers") or {}).items() if v in ("Weak", "VeryWeak")]
    return sentences(f'{name_of("creature", c["id"])}: Valheim {BIOMES[home] + " " if home else ""}{creature_kind(c)}'
                     f'{", " + num(c["health"]) + " health" if c.get("health") else ""}',
                     f"Drops {and_list(drops, 4)}" if drops else "",
                     f"Weak to {and_list(weak)}" if weak else "",
                     "" if home else via_text(c))


def seo_piece(p: dict) -> str:
    tags = and_list([t.lower() for t in p.get("tags", []) if t.lower() not in piece_kind(p)])
    where = places_text(p.get("locations", []))
    return sentences(f'{name_of("piece", p["id"])}: Valheim {piece_kind(p)}{f" ({tags})" if tags else ""}',
                     f"Found in {where}" if world_piece(p) and where else via_text(p),
                     p.get("description", "") if "$" not in p.get("description", "") else "")


def seo_effect(e: dict) -> str:
    users = and_list([name_of(k, x) for k, x, _ in effect_users[e["id"]]])
    return sentences(f'{name_of("effect", e["id"])}: Valheim status effect'
                     f'{", " + duration(e["duration"]) if e.get("duration") else ""}',
                     f"From {users}" if users else "",
                     e.get("tooltip", "") if "$" not in e.get("tooltip", "") else "")


def seo_location(name: str, ids: list, dungeon: bool) -> str:
    biomes = and_list([BIOMES.get(b, b) for i in ids for b in LOCATION_BIOMES.get(i, [])])
    creatures = [name_of("creature", s["creature"]) for s in SPAWNS
                 if s.get("location") in ids and has_page("creature", s["creature"])]
    return sentences(f'{name}: Valheim {"dungeon" if dungeon else "location"}{f" in the {biomes}" if biomes else ""}',
                     f"Creatures: {and_list(creatures, 4)}" if creatures else "")


def seo_biome(b: str, creatures: list) -> str:
    st = STAGES.index(b) if b in STAGES else None
    bosses = [name_of("creature", c) for c in creatures if CREATURES[c].get("boss")]
    others = [name_of("creature", c) for c in creatures if not CREATURES[c].get("boss")]
    return sentences(f'{BIOMES[b]}: Valheim biome{f", progression stage {st + 1}" if st is not None else ""}',
                     f"Boss: {and_list(bosses)}" if bosses else "",
                     f"Creatures: {and_list(others, 5)}" if others else "")


@functools.cache
def asset(name: str) -> str:
    """A site/ file's URL with a hash of what will be served (style.css gets stage_css() appended), so a deploy
    reaches browsers holding the previous copy (#76)."""
    data = (STATIC / name).read_bytes() + (stage_css().encode() if name == "style.css" else b"")
    return f"{quote(name)}?v={hashlib.sha256(data).hexdigest()[:10]}"


def page_url(path: str) -> str:
    """A page's absolute URL, as its canonical link and the sitemap give it: an index as its directory (#83)."""
    return SITE_URL + quote(path).removesuffix("index.html")


def breadcrumbs(path: str, title: str, body: str, kind_label: str) -> str:
    """JSON-LD BreadcrumbList (#92, schema.org): Home, the section (the visible crumb, `kind_label`), the page, so
    search results show the trail instead of the URL. The page's name is its <h1>; none for the home page."""
    if path == "index.html":
        return ""
    h1 = re.search(r"<h1>(.*?)</h1>", body, re.S)
    trail = [("Home", "index.html")]
    if m := re.fullmatch(r'<a href="([^"]+)">([^<]+)</a>', kind_label or ""):
        trail.append((html.unescape(m.group(2)), m.group(1)))
    trail.append((html.unescape(re.sub(r"<[^>]+>", "", h1.group(1))).strip() if h1 else title, path))
    data = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": n, "name": name, "item": page_url(url)}
        for n, (name, url) in enumerate(trail, 1)]}
    text = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")  # no "</script>" inside a name
    return f'<script type="application/ld+json">{text}</script>\n'


def page(path: str, title: str, body: str, kind_label: str = "", scripts=(), header: bool = True,
         kind: str = "", desc: str = "") -> None:
    """Write one page; `header` False leaves out the site header (the home page has its own search and "Up to").
    `kind` and `desc`: what it is, for the <title>, and its search snippet (page_title, meta_description)."""
    depth = path.count("/")
    base = "../" * depth or "./"
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<base href="{base}">
<title>{esc(page_title(title, kind))}</title>
<link rel="canonical" href="{esc(page_url(path))}">
<meta name="description" content="{esc(meta_description(title, body, desc or INDEX_DESC.get(path, "")))}">
{breadcrumbs(path, title, body, kind_label)}<link rel="icon" href="{asset("favicon.svg")}" type="image/svg+xml">
<link rel="preconnect" href="https://js-agent.newrelic.com" crossorigin>
<script src="{asset("newrelic.js")}" async></script>
<link rel="stylesheet" href="{asset("style.css")}">
<script>{STAGE_INIT}</script>
<script src="{asset("search.js")}" defer></script>
{"".join(f'<script src="{asset(x)}" defer></script>' for x in scripts)}</head>
<body>
{HEADER if header else ""}<main>
{f'<p class="crumb">{kind_label}</p>' if kind_label else ""}{body}
</main>
<footer>Valheim {esc(META["gameVersion"])} · data extracted from the dedicated server ·
not affiliated with Iron Gate</footer>
</body>
</html>
"""
    out = OUT / path
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    written.append(out)


def section(title: str, content: str) -> str:
    return f"<section><h2>{esc(title)}</h2>{content}</section>" if content else ""


def kv(rows) -> str:
    rows = [(k, v) for k, v in rows if v not in (None, "", [])]
    if not rows:
        return ""
    return '<dl class="kv">' + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"


def table(head, rows, cls="", stages=None) -> str:
    """`stages`: a stage per row, hiding it past the reader's stage filter."""
    if not rows:
        return ""
    th = "".join(f"<th>{h}</th>" for h in head)
    tr = "".join(f"<tr{stage_attr(stages[n]) if stages else ''}>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
                 for n, r in enumerate(rows))
    return f'<div class="tw"><table class="{cls}"><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table></div>'


def reflist(links) -> str:
    links = list(dict.fromkeys(links))
    return '<ul class="refs">' + "".join(f"<li>{l}</li>" for l in links) + "</ul>" if links else ""


def staged_list(entries) -> str:
    """A reflist of (kind, id, html) entries, each hidden past the reader's stage filter: what an entry leads to."""
    entries = list(dict.fromkeys(entries))
    return ('<ul class="refs">' + "".join(f"<li{stage_attr(stage_of(k, i))}>{h}</li>" for k, i, h in entries)
            + "</ul>") if entries else ""


def entries_stage(entries) -> str:
    """data-stage for what holds a staged_list: hidden once all its entries are."""
    return stage_attr(min((stage_of(k, i) for k, i, _ in entries), default=0))


def staged_section(title: str, entries) -> str:
    entries = list(entries)
    return f"<section{entries_stage(entries)}><h2>{esc(title)}</h2>{staged_list(entries)}</section>" if entries else ""


def header(e: dict, kind: str, subtitle: str, desc: str = "") -> str:
    d = f'<p class="desc">{esc(clean(desc))}</p>' if desc and "$" not in desc else ""  # unresolved $token
    badge = spoiler = ""
    if (page_id := MERGED.get(kind, {}).get(e["id"], e["id"])) in PAGE_STAGE.get(kind, {}):
        s = PAGE_STAGE[kind][page_id]
        label = esc(STAGE_NAMES[STAGES[s]])
        badge = (f' <a class="stage" href="mechanics/progression.html" title="Progression stage: the first biome where '
                 f'you can get it">{label}</a>')
        spoiler = (f'<p class="spoiler" data-stage="{s}">Spoiler: this is {label} content, past the stage you '
                   f'chose to see.</p>') if s else ""
    return (f'{spoiler}<div class="hero">{icon(icon_of(kind, e), "big", name_of(kind, e["id"]))}<div><h1>{esc(name_of(kind, e["id"]))}</h1>'
            f'<p class="sub">{subtitle}{badge}</p>{d}</div></div>')


def modifiers_table(mods: dict, hide_tools: bool = False, always=()) -> str:
    """Ignore means zero damage (HitData.ApplyModifier), shown as Immune. Nearly every creature ignores chop and
    pickaxe (tool damage, irrelevant in combat), so creature pages drop those rows. Types in `always` show even when
    Normal (the data omits Normal): for those, most creatures are immune, so taking damage is the notable case."""
    mods = {k: v for k, v in (mods or {}).items() if not (hide_tools and v == "Ignore" and k in ("chop", "pickaxe"))}
    mods.update({k: "Normal" for k in always if k not in mods})
    if not mods:
        return ""
    return '<ul class="mods">' + "".join(
        f'<li class="m-{esc(v.lower())}"><span>{esc(k)}</span>{esc(words("Immune" if v == "Ignore" else v))}</li>'
        for k, v in mods.items()) + "</ul>"


def damages(d: dict) -> str:
    return ", ".join(f"{num(v)} {esc(k)}" for k, v in (d or {}).items())


# --- items ----------------------------------------------------------------------------------

def req_amount(res: dict, q: int) -> int:
    if q <= 1:
        return res.get("amount", 0)
    n = (q - 1) if q < 4 else 4 + (q - 4) / 2
    return math.floor(n * res.get("perLevel", 0) + (res.get("amount", 0) if res.get("upgrader") else 0))


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def season_note(x: dict) -> str:
    """"Seasonal: Yule (1 Dec – 6 Jan)" for a piece or recipe that is only enabled in a season."""
    s = x.get("season")
    if not s:
        return ""
    d, e = s["start"], s["end"]
    return f'Seasonal: {esc(s["name"])} ({d[0]} {MONTHS[d[1] - 1]} – {e[0]} {MONTHS[e[1] - 1]})'


def recipe_block(r: dict, max_q: int) -> str:
    station = link("piece", r["station"]) if r.get("station") else "by hand"
    base_lvl = max(1, r.get("stationLevel", 1))
    normal = [x for x in r["resources"] if not x.get("upgrader")]
    upgrader = [x for x in r["resources"] if x.get("upgrader")]
    out = f'<p>{station}{f" (level {base_lvl})" if r.get("station") else ""}'
    out += f' · makes ×{r["amount"]}</p>' if r["amount"] > 1 else "</p>"
    if r.get("season"):
        out += f"<p class=note>{season_note(r)}</p>"
    if r.get("anyOneIngredient"):
        out += "<p class=note>Needs any one of these ingredients.</p>"
    qs = range(1, max_q + 1) if not r.get("upgradeOnly") else range(2, max_q + 1)
    rows = []
    for q in qs:
        cost = [link("item", x["item"], req_amount(x, q)) for x in normal if req_amount(x, q) > 0]
        lvl = f"{base_lvl + q - 1}" if r.get("station") else ""
        rows.append([str(q), lvl, " ".join(cost)])
    if max_q > 1 or r.get("upgradeOnly"):
        out += table(["Quality", "Station level", "Cost (craft / upgrade)"], rows, "cost")
    elif rows:
        out += f'<p class="cost">{rows[0][2]}</p>'
    if upgrader:
        out += (f'<p class=note>At the {mech_link("forge-of-potential", "Forge of Potential")}: '
                + " ".join(link("item", x["item"], x.get("amount", 1)) for x in upgrader) + " per attempt</p>")
    return out


def quality_table(i: dict) -> str:
    t, mq = i["type"], i.get("maxQuality", 1)
    cols = []  # (label, base, perLevel)
    dmg, dpl = i.get("damages", {}), i.get("damagesPerLevel", {})
    for k in dict.fromkeys([*dmg, *dpl]):
        cols.append((k.capitalize(), dmg.get(k, 0), dpl.get(k, 0)))
    note, marks = "", {}  # marks: column index -> the qualities whose numbers get the * (they leave out damage)
    if t in WEAPONS and not i.get("tamedOnly") and not i.get("ammoType"):  # ammo: DPS depends on it
        stats, note = weapon_stats(i)
        for st in stats:
            marks[len(cols)] = st["starred"]
            cols.append((st["label"] + st["mark"], st["base"], st["per"]))
    if (i.get("summons") or {}).get("perQuality"):
        cols.append(("Summons following", 1, 1))  # SpawnAbility m_setMaxInstancesFromWeaponLevel: the staff's quality
    if t in ARMOR:
        cols.append(("Armor", i.get("armor", 0), i.get("armorPerLevel", 0)))
    if t in WEAPONS | {"Shield"} and i.get("block"):
        cols.append(("Block", i.get("block", 0), i.get("blockPerLevel", 0)))
    if i.get("parryForce"):
        cols.append(("Parry force", i["parryForce"], i.get("parryForcePerLevel", 0)))
    if i.get("durability"):
        cols.append(("Durability", i["durability"]["max"], i["durability"].get("perLevel", 0)))
    if not cols:
        return ""
    cell = lambda k, q, b, p: num(round(b + (q - 1) * p, 1)) + ("*" if q in marks.get(k, ()) else "")
    if mq <= 1:
        return kv((c[0], cell(k, 1, c[1], 0)) for k, c in enumerate(cols)) + note
    rows = [[str(q)] + [cell(k, q, b, p) for k, (_, b, p) in enumerate(cols)] for q in range(1, mq + 1)]
    return table(["Quality"] + [esc(c[0]) for c in cols], rows, "num") + note


def weapon_stats(i: dict, reload_skills=(0, 100)) -> tuple[list[dict], str]:
    """A weapon's attack numbers, each linear in its damage: [{label, mark (†: every projectile hitting), base
    (quality 1), per (+ per level), starred (the qualities whose number leaves out damage, *)}] and the notes for the
    marks. DPS (at each of `reload_skills` when a reload depends on skill: Dundr), damage per stamina of the primary
    attack, damage of one secondary attack."""
    dmg, dpl, mq = i.get("damages", {}), i.get("damagesPerLevel", {}), i.get("maxQuality", 1)
    skipped, a, sec = dps_skipped(i), i.get("attack"), i.get("secondaryAttack")
    starred = {q for q in range(1, mq + 1) if any(dmg.get(k, 0) + (q - 1) * dpl.get(k, 0) > 0 for k in skipped)}
    stats, note = [], ""

    def add(label, att, base, per):
        nonlocal note
        stats.append({"label": label, "mark": volley_mark(i, att), "base": base, "per": per or 0, "starred": starred})
        note = note or volley_note(i, att)

    for skill in reload_skills if (a or {}).get("reload") else (0,):
        if (d := weapon_dps(i, a, dmg, skill)) is not None and d > 0:
            add("DPS" + (f" (skill {skill})" if len(reload_skills) > 1 and a.get("reload") else ""), a, d,
                weapon_dps(i, a, dpl, skill))
    hit = lambda a, d: mechanics.shot_damage(d, a, weapon_hits(i, a), IGNORED)
    if (s := mechanics.damage_per_stamina(hit(a, dmg), a)) is not None:
        add("per Stam", a, s, mechanics.damage_per_stamina(hit(a, dpl), a))
    # one use of the secondary attack (one hit × its multiplier when its animation timing isn't known)
    once = lambda d: (mechanics.combo_damage(hit(sec, d), sec) if sec.get("chain")
                      else hit(sec, d) * (sec.get("damageMultiplier") or 1))
    if sec and (d := once(dmg)) > 0:
        add("Secondary damage", sec, d, once(dpl))
    return stats, (dps_note(i) if stats and starred else "") + note


def weapon_hits(i: dict, a: dict | None) -> list[dict] | None:
    """The item's `hits` (damage through spawned objects) belong to its primary attack (normalize.attack_hits)."""
    return i.get("hits") if a is not None and a is i.get("attack") else None


def weapon_dps(i: dict, a: dict | None, dmg: dict, skill: float = 0) -> float | None:
    """DPS of one of the weapon's attacks with damage `dmg` (a quality's, or the per-level increase): every hit and
    projectile connecting, skill roll 1, leaving out the damage types most creatures ignore."""
    if not a or not mechanics.attack_cycle(a, skill):
        return None
    return mechanics.dps(mechanics.shot_damage(dmg, a, weapon_hits(i, a), IGNORED), a, skill)


def volleys(i: dict, a: dict | None) -> int:
    """Damaging projectiles one shot of the attack makes (Dundr's 12, the Staff of Fracturing's 12 splinters)."""
    hits = [h for h in weapon_hits(i, a) or [] if h.get("inherits")]
    return ((a or {}).get("projectiles") or 1) * (max(h.get("count", 1) for h in hits) if hits else 1)


def volley_mark(i: dict, a: dict | None) -> str:
    return "†" if volleys(i, a) > 1 else ""


def volley_note(i: dict, a: dict | None) -> str:
    n = volleys(i, a)
    return f'<p class="note">† If all {n} projectiles of a shot hit the target.</p>' if n > 1 else ""


def dps_skipped(i: dict) -> list[str]:
    """The weapon's damage types that DPS leaves out and should say so: ignored by most creatures, not tool damage."""
    dealt = {*i.get("damages", {}), *i.get("damagesPerLevel", {})}
    return [t for t in IGNORED if t in dealt and t not in mechanics.TOOL_DAMAGE]


def dps_note(i: dict) -> str:
    parts = [f"{t} damage: {n} of {total} creatures are immune to it" for t in dps_skipped(i) for n, total in [IGNORED[t]]]
    return f'<p class="note">* Leaves out {"; ".join(parts)}.</p>'


def attack_text(a: dict) -> str:
    parts = [esc(words(a.get("type", "")))]
    if a.get("stamina"):
        parts.append(f"{num(a['stamina'])} stamina")
    if a.get("eitr"):
        parts.append(f"{num(a['eitr'])} eitr" + (" per shot" if a.get("perBurst") else ""))
    if a.get("damageMultiplier") and a["damageMultiplier"] != 1:
        parts.append(f"×{num(a['damageMultiplier'])} damage")
    if a.get("projectile"):
        parts.append(f"projectile {esc(pretty_id(a['projectile']))}" + (f" ×{a['projectiles']}" if a.get("projectiles") else ""))
    if a.get("thrown"):
        parts.append("thrown (the weapon lands where it hits)")
    if a.get("draw"):
        parts.append(f"full draw {num(a['draw'])} s ({num(mechanics.draw_time(a['draw'], 100))} s at skill 100)")
    if a.get("reload"):
        parts.append(f"reload {num(a['reload'])} s ({num(mechanics.reload_time(a['reload'], 100))} s at skill 100)")
    if a.get("reloadEitr"):  # drained per second of reloading; the reload gets shorter with skill, the drain doesn't
        parts.append(f"reloading drains {num(a['reloadEitr'])} eitr/s ({num(round(a['reloadEitr'] * a['reload'], 1))} per shot, "
                     f"{num(round(a['reloadEitr'] * mechanics.reload_time(a['reload'], 100), 1))} at skill 100)")
    if (a.get("draw") or a.get("reload")) and (c0 := mechanics.attack_cycle(a, 0)):
        parts.append(f"{num(round(c0, 2))} s per shot ({num(round(mechanics.attack_cycle(a, 100), 2))} s at skill 100)")
    if a.get("looping"):
        per_s = 1 / a["burstInterval"]
        parts.append(f"held: a shot every {num(a['burstInterval'])} s ({num(round(per_s, 1))} per second"
                     + (f", {num(round(a['eitr'] * per_s, 1))} eitr/s" if a.get("eitr") and a.get("perBurst") else "") + ")")
    elif a.get("cycle"):
        hits = sum(c["hits"] for c in a["chain"])
        n = len(a["chain"])
        parts.append((f"{n}-attack combo in {num(a['cycle'])} s" if n > 1 else f"{num(a['cycle'])} s")
                     + (f" ({hits} hits)" if hits != n else ""))
    return ", ".join(p for p in parts if p)


ATTACK_VARIANTS = {"hildir", "frozen", "deep", "north", "ashlands", "nochest", "summoned"}  # which creature, not which move
ATTACK_ABBREV = {"l": "left", "r": "right", "h": "horizontal", "v": "vertical"}


def id_words(s: str) -> list[str]:
    """CamelCase / snake_case id -> words; "2HAxe" -> 2H, Axe."""
    out = []
    for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+", s):
        if out and out[-1].isdigit() and w == "H":
            out[-1] += "H"
        else:
            out.append(w)
    return out


def attack_label(cid: str, aid: str, strict: bool = False) -> str:
    """A name for an internal attack item from its id: the game's own names are placeholders shared across
    creatures ("Club", "slap"). Drops the owner's words, for an aspect the boss's id (Aspect_Elder uses
    aspect_gd_king_*), the "attack" segment and variant words. `strict` drops only the first word, to tell apart two
    attacks of one creature that would get the same label."""
    rest = re.sub(r"^aspect_", "", aid, flags=re.I)
    owners = sorted((c for c in CREATURES if rest.lower().startswith(c.lower() + "_") or
                     rest.startswith(c) and rest[len(c):len(c) + 1].isupper()), key=len)
    if owners and cid.startswith("Aspect_") and not strict:  # a boss's aspect reuses the boss's attacks
        rest = rest[len(owners[-1]):].lstrip("_")
    own = {"aspect"} | ({id_words(aid)[0].lower()} if strict else {w.lower() for w in id_words(cid)})
    dropped_attack, words_ = False, []
    for seg in rest.split("_"):
        if seg.lower() == "attack" and not strict:
            dropped_attack = True
        else:
            words_ += id_words(seg)
    keep = [w for w in words_ if w.lower() not in own | ATTACK_VARIANTS
            and not (len(w) > 3 and any(len(o) > 3 and o in w.lower() for o in own))]
    keep = [w for n, w in enumerate(keep) if not n or w.lower() != keep[n - 1].lower()]  # "Staff heal heal"
    if not keep:
        return "Attack" if dropped_attack or not words_ else words_[-1].capitalize()
    text_ = " ".join(ATTACK_ABBREV.get(w.lower(), w if w[0].isdigit() or len(w) > 1 and w.isupper() else w.lower())
                     for w in keep)
    return text_[0].upper() + text_[1:]


def attack_labels(c: dict) -> dict[str, str]:
    """Labels for a creature's internal attacks, unique within the creature."""
    ids = [a for a in c.get("attacks", []) if ITEMS[a].get("internal")]
    labels = {a: attack_label(c["id"], a) for a in ids}
    for a in ids:
        if list(labels.values()).count(labels[a]) > 1:
            labels[a] = attack_label(c["id"], a, strict=True)
    return labels


def player_damage(d: dict | None) -> dict:
    """Damage that can hurt a player: the Player prefab is immune to chop and pickaxe (#46)."""
    return {k: v for k, v in (d or {}).items() if k not in mechanics.TOOL_DAMAGE}


def attack_damage(w: dict) -> str:
    """A creature attack's damage to players: the item's, or what its projectiles and area effects deal (`hits`)."""
    if not (hits := w.get("hits")):
        return damages(player_damage(w.get("damages"))) or ("—" if w.get("damages") else "")
    hits = [dict(h, damages=player_damage(h.get("damages"))) for h in hits
            if h["kind"] != "none" and (player_damage(h.get("damages")) or not h.get("damages"))]
    if not hits:
        return "—"
    return " + ".join(damages(h["damages"]) + ("" if h["kind"] == "hit" or len(hits) == 1 and h["kind"] == "projectile"
                                                else f' <span class="qty">{h["kind"]}</span>') for h in hits)


def summons_text(sm: dict) -> str:
    """A summoning staff's creatures, how many can be out and how its skill scales their damage (normalize.summon_ability)."""
    out = ", ".join(link("creature", c) for c in sm["creatures"] if has_page("creature", c)) or "—"
    if len(sm["creatures"]) > 1:
        out += " (one at random)"
    caps = []
    if sm.get("perQuality"):
        caps.append("each player's following summons of one kind are capped at the staff's quality (the oldest leaves)")
    if sm.get("max"):
        caps.append(f"no new one while {num(sm['max'])} of that creature are loaded nearby")
    if sm.get("skillDamage") and sm.get("skill"):
        f = sm["skillDamage"]
        caps.append(f"their damage × (1 + {num(f)} × {esc(words(sm['skill']))} level): ×{num(1 + f * 100)} at skill 100")
    return out + ("; " + "; ".join(caps) if caps else "")


def spawned_damage(i: dict) -> str:
    """A player weapon's `hits`: what its projectile and what that spawns deal, per shot. The weapon's own damage
    (quality-scaled) is "weapon damage"; the rest is fixed."""
    parts = []
    for h in i["hits"]:
        if h["kind"] == "none":
            return "none (summons or effects only)"
        what = "weapon damage" if h.get("inherits") else damages(h["damages"])
        parts.append(what + (f" ×{h['count']}" if h.get("count") else "")
                     + f' <span class="qty">{ {"chain": "chain, may spread"}.get(h["kind"], h["kind"]) }</span>')
    return " + ".join(parts)


# --- requirements tree (#25) ---------------------------------------------------------------
# Each reachable entry's `via` (normalize.stages()) is the way its stage comes from; following the needs gives one
# way to get it, all the way down to world sources and spawns.

HOW_LABELS = {"craft": "crafted", "build": "built", "drop": "dropped by", "produce": "produced by", "piece": "placed",
              "break": "breaks out of", "offspring": "laid by", "growup": "grows up from", "egg": "hatches from",
              "summon": "summoned by", "phase": "next phase of", "serve": "set out with the Serving Tray"}
TREE_OPEN = 2  # levels shown expanded


def short_places(biomes=(), locations=()) -> str:
    places = [BIOMES.get(b, words(b)) for b in biomes]
    locs = list(dict.fromkeys(location_label(x["location"], variant=False) for x in locations))
    return ", ".join(places[:3] + locs[:2] + (["…"] if len(locs) > 2 or len(places) > 3 else []))


BECOMES_FROM = {s["becomes"]: s for s in SOURCES.values() if s.get("becomes") in SOURCES}


def via_of(kind: str, id_: str) -> dict:
    return (entity(kind, id_) or {}).get("via") or {}


def how_text(kind: str, id_: str) -> str:
    """How an entry's `via` gets it, in a few words; the needs are its children."""
    v = via_of(kind, id_)
    how, frm = v.get("how"), v.get("from")
    if how == "process":
        conv = next((c for c in PROCESSING if c["station"] == frm and c["to"] == id_), {})
        return PROCESS_LABELS.get(conv.get("kind"), "made").lower()
    if how == "source" and frm in SOURCES:
        s = SOURCES[frm]
        placed = first_stage(s)
        where = short_places(placed.get("biomes", []), placed.get("locations", []))
        return f'{esc(s["kind"])}: {esc(source_name(s))}' + (f" ({esc(where)})" if where else "")
    if how == "fish":
        return f"fishing{' (' + esc(short_places(SOURCES[frm].get('biomes', []))) + ')' if frm in SOURCES else ''}"
    if how == "trader" and frm in SOURCES:
        return f"sold by {trader_link(SOURCES[frm])}"
    if how == "location":
        p = entity(kind, id_) or {}
        return f'found in {esc(short_places(locations=p.get("locations", [])) or pretty_id(frm))}'
    if how == "spawn":
        where = short_places(v.get("biomes", []))
        at = "" if frm in ("world", None) or frm.startswith("army_") else pretty_id(frm)
        raid = " in a raid" if frm and frm.startswith("army_") else ""
        return "spawns" + raid + (f" at {esc(at)}" if at else "") + (f" ({esc(where)})" if where else "") + \
            (", after" if v.get("needs") else "")
    return HOW_LABELS.get(how, "")


def need_role(kind: str, id_: str, n: dict) -> str:
    """A station or station upgrade among a recipe's needs, a tool among a piece's."""
    v = via_of(kind, id_)
    if "piece" in n:
        if v.get("how") == "craft":
            st = next((r.get("station") for r in RECIPES if r.get("id") == v.get("from")), None)
            return "station" if n["piece"] == st else "station upgrade" if PIECES.get(n["piece"], {}).get("extends") else ""
        if v.get("how") in ("process", "build"):
            return "station" if v["how"] == "process" or n["piece"] == (entity(kind, id_) or {}).get("station") else ""
    if "item" in n and v.get("how") == "build" and n["item"] in (entity(kind, id_) or {}).get("tools", []):
        return "tool"
    if "item" in n and v.get("how") == "fish":
        return "bait"
    if "item" in n and v.get("how") == "serve" and n["item"] != v.get("from"):
        return "tool"
    if "item" in n and v.get("how") == "process" and n["item"] != v["needs"][0].get("item"):
        return "fuel"
    if "item" in n and v.get("how") == "source":
        return "tool"
    return ""


def requirements_tree(kind: str, id_: str) -> str:
    """One way to get an entry, as a nested list: each node is something it needs and how that is got. A node
    needed more than once is expanded at its shallowest place only, the others say where."""
    def children(k, i):
        return [(next(x for x in ("item", "piece", "creature") if x in n), n) for n in via_of(k, i).get("needs", [])]

    claimed, queue = {(kind, id_): ()}, [((kind, id_), ())]  # node -> the path (child indices) it is expanded at
    while queue:
        (k, i), path = queue.pop(0)
        for n, (ck, need) in enumerate(children(k, i)):
            node = (ck, need[ck])
            if node not in claimed:
                claimed[node] = path + (n,)
                queue.append((node, path + (n,)))

    def render(k, i, path, role="", amount=None) -> str:
        home = claimed[(k, i)]
        how = how_text(k, i) if home == path else f'see {"above" if home < path else "below"}'
        name = f"<b>{esc(name_of(k, i))}</b>" if not path else link(k, i, amount)  # the root is this page
        label = (f'{name}{f" <span class=role>{esc(role)}</span>" if role else ""}'
                 f'{f" <span class=how>{how}</span>" if how else ""}')
        if home != path:
            return f"<li>{label}</li>"
        kids = "".join(render(ck, n[ck], path + (j,), need_role(k, i, n), n.get("amount"))
                       for j, (ck, n) in enumerate(children(k, i)))
        if not kids:
            return f"<li>{label}</li>"
        return f'<li><details{" open" if len(path) < TREE_OPEN else ""}><summary>{label}</summary><ul>{kids}</ul></details></li>'

    if not via_of(kind, id_):
        return ""
    if not children(kind, id_):  # needs nothing: no tree, just how it's got
        return f'<p>Get it from: {how_text(kind, id_)}</p>' if how_text(kind, id_) else ""
    return (f'<ul class="tree">{render(kind, id_, ())}</ul>'
            f'<p class="note">One way to get it: at each step the earliest stage, making it before finding it. '
            f'{mech_link("progression", "Progression")}.</p>')


def item_page(i: dict) -> None:
    t = i["type"]
    facts = [
        ("Weight", num(i["weight"])), ("Stack", num(i["stack"]) if i.get("stack", 1) > 1 else None),
        ("Value", f'{num(i["value"])} coins' if i.get("value") else None),
        ("Max quality", num(i["maxQuality"]) if i.get("maxQuality", 1) > 1 else None),
        ("Teleport", "no" if i.get("noTeleport") else None), ("DLC", esc(i["dlc"]) if i.get("dlc") else None),
        ("Saddle for", ", ".join(link("creature", c["id"]) for c in CREATURES.values()
                                 if ((c.get("tameable") or {}).get("saddle") or {}).get("item") == i["id"]
                                 and has_page("creature", c["id"])) + f': {mech_link("taming", "Taming")}'
         if any(((c.get("tameable") or {}).get("saddle") or {}).get("item") == i["id"] for c in CREATURES.values())
         else None),
        ("Hatches", hatches(i)),
    ]
    combat = []
    if t in WEAPONS | {"Shield", "Tool", "Ammo", "AmmoNonEquipable"}:
        if t != "Tool":
            combat.append(("Skill", esc(words(i["skill"])) if i.get("skill") else None))
        if i.get("attack"):
            combat.append(("Primary attack", attack_text(i["attack"])))
        if i.get("secondaryAttack"):
            combat.append(("Secondary attack", attack_text(i["secondaryAttack"])))
        if t in WEAPONS | {"Ammo", "AmmoNonEquipable"}:
            combat += [("Knockback", num(i["attackForce"]) if i.get("attackForce") else None),
                       ("Backstab", f'×{num(i["backstab"])}' if i.get("backstab") else None)]
        if t in WEAPONS | {"Shield"}:
            combat.append(("Parry bonus", f'×{num(i["parryBonus"])}' if i.get("parryBonus") else None))
            combat.append(("Adrenaline", f'+{num(i.get("blockAdrenaline", 0))} per block, '
                                         f'+{num(i.get("parryAdrenaline", 0))} per parry'))
        if i.get("tamedOnly"):
            combat.append(("Hits", f'only tamed creatures: {mech_link("taming", "Taming")}'))
        elif i.get("hits") and t in WEAPONS and not (i.get("summons") and i["hits"] == [{"kind": "none"}]):
            combat.append(("Damage dealt", spawned_damage(i)))
        if i.get("summons"):
            combat.append(("Summons", summons_text(i["summons"])))
        if {"chop", "pickaxe"} & set(i.get("damages", {})):
            combat.append(("Tool tier", num(i.get("toolTier", 0))))
    if i.get("ammoType") and t in WEAPONS | {"Ammo", "AmmoNonEquipable"}:
        combat.append(("Ammo", esc(i["ammoType"].lstrip("$").replace("ammo_", ""))))
    for k, v in (i.get("modifiers") or {}).items():
        combat.append((f"{words(k)} modifier", f"{'+' if v > 0 else ''}{num(round(v * 100))}%"))
    if i.get("durability") and not i["durability"].get("repairable"):
        combat.append(("Repairable", "no"))

    body = header(i, "item", esc(TYPE_LABELS.get(t, words(t))), i.get("description"))
    body += kv(facts)
    stat_note = ""
    if t == "Shield" or (t in WEAPONS and i.get("block") and i.get("skill") == "Blocking"):
        stat_note = f'<p class="note">How block power, parrying and stagger work: {mech_link("blocking", "Blocking")}.</p>'
    elif t in WEAPONS and any(mechanics.attack_cycle(a) for a in (i.get("attack"), i.get("secondaryAttack"))):
        dealt = not i.get("ammoType") and any(weapon_dps(i, a, i.get("damages", {})) for a in (i.get("attack"), i.get("secondaryAttack")))
        what = "attack speed and DPS are" if dealt else "attack speed is"  # no DPS: ammo decides, or nothing dealt
        stat_note = f'<p class="note">How {what} worked out, and other weapons like it: {mech_link("weapons", "Weapons")}.</p>'
    elif t in ARMOR and i.get("armor"):
        stat_note = (f'<p class="note">How armor reduces damage: {mech_link("damage-types", "Damage types and resistances")}.</p>')
    body += section("Stats", quality_table(i) + kv(combat) + stat_note)
    if i.get("damageModifiers"):
        body += section("Resistances", modifiers_table(i["damageModifiers"]) +
                        f'<p class="note">What the levels mean: {mech_link("damage-types", "Damage types and resistances")}.</p>')
    if i.get("food"):
        f = i["food"]
        body += section("Food", kv([("Health", num(f.get("health", 0))), ("Stamina", num(f.get("stamina", 0))),
                                    ("Eitr", num(f["eitr"]) if f.get("eitr") else None),
                                    ("Healing", f'{num(f["regen"])} hp/tick' if f.get("regen") else None),
                                    ("Duration", duration(f["duration"]) if f.get("duration") else None)]))
    eff = []
    if i.get("consumeEffect"):
        eff.append(("When consumed", link("effect", i["consumeEffect"])))
    if i.get("equipEffect"):
        eff.append(("When equipped", link("effect", i["equipEffect"])))
    if i.get("attackEffect"):
        eff.append(("On hit", link("effect", i["attackEffect"])))
    if deals_frost(i) and not i.get("internal"):
        eff.append(("Frost damage", f'slows the target: {mech_link("frost", "Frost")}'))
    if i.get("guardianPower"):
        eff.append(("At its boss stone", link("effect", i["guardianPower"])))
    if adr := i.get("adrenaline"):
        if adr.get("max"):
            eff.append(("Max adrenaline", f'+{num(adr["max"])}'))
        if adr.get("effect"):
            eff.append(("When adrenaline is full", link("effect", adr["effect"])))
    if i.get("set"):
        st = i["set"]
        eff.append((f"Set bonus ({st['size']} pieces)", link("effect", st["effect"]) if st.get("effect") else "—"))
        eff.append(("Set", " ".join(link("item", m) for m in set_members[st["name"]] if m != i["id"])))
    if i.get("adrenaline"):
        eff.append(("How it fills", mech_link("adrenaline", "Adrenaline")))
    body += section("Effects", kv(eff))

    if up := i.get("upgrader"):
        o = mechanics.refine_odds(up["chance"], up["breakChance"])
        body += section("Forge of Potential", kv([
            ("Upgrade chance", pct(o["success"])), ("Breaks the item", pct(o["break"]) if o["break"] else None),
            ("Lowers its level", pct(o["reduce"]) if o["reduce"] else None),
            ("Materials back when broken", pct(up["breakReturn"]) if o["break"] else None)])
            + f'<p class="note">Spent one per attempt to raise an item\'s quality: '
              f'{mech_link("forge-of-potential", "Forge of Potential")}.</p>')

    recipes = "".join(recipe_block(r, i.get("maxQuality", 1)) for r in crafted_by[i["id"]])
    body += section("Crafting", recipes)
    body += section("Requirements", requirements_tree("item", i["id"]))

    obtain = []
    for c in process_to[i["id"]]:
        obtain.append([f'{esc(PROCESS_LABELS.get(c["kind"], c["kind"]))} at {link("piece", c["station"])}',
                       f'{link("item", c["from"])}{f" ×{num(c["fuelPerProduct"])}" if c.get("fuelOnly") else ""}'
                       f' → ×{num(c["amount"])}', duration(c["time"])])  # fuelOnly: the fuel is the input
    for p in produced_by[i["id"]]:
        pr = p["produces"]
        where = " near " + esc(pretty_id(pr["connectsTo"]["id"])) if pr.get("connectsTo") else ""
        obtain.append([f'Produced by {link("piece", p["id"])}{where}', "", f'{duration(pr["secPerUnit"])} each, up to ×{num(pr["max"])}'])
    if m := i.get("servedFrom"):  # a feast: set out with the Serving Tray, then eaten from
        obtain.append([f'Set out with {link("item", TRAY)}', link("item", m), ""])
    for s, _ in found_in[i["id"]]:
        for p in s.get("placedBy", []):
            if (lu := PIECES[p].get("lures")) and has_page("piece", p):
                obtain.append([f'Lured by {link("piece", p)}', f'{esc(source_name(s))} (pick)', lure_text(lu)])
    body += section("Produced by", table(["How", "From", "Time"], obtain))
    laid = [s["parent"] for s in spawns_of[i["id"]] if s.get("source") == "offspring"]
    body += section("Laid by", reflist(link("creature", c) for c in laid))

    fish = SOURCES.get(i["id"])
    if fish and fish["kind"] == "fishing":
        how = "Caught with " + ", ".join(link("item", b["item"]) for b in fish["baits"])
        body += section("Fishing", f'<p>{how}{" in " + source_places(fish) if fish.get("biomes") else ""}.</p>')
    body += staged_section("Bait for", [("item", f, link("item", f)) for f in bait_for[i["id"]]])

    offers = [[trader_link(t), link("item", "Coins", o["price"]) + (f" for ×{num(o['stack'])}" if o["stack"] > 1 else ""),
               key_label(o["requiredKey"]) if o.get("requiredKey") else "", source_places(t)]
              for t, o in sold_by[i["id"]]]
    body += section("Sold by", table(["Trader", "Price", "After", "Where"], offers))

    found = {}  # (chance, stage, name, kind, amount, where): one row each, the surest first
    drops = defaultdict(set)  # (creature page, amount, chance) -> biomes of its copies
    for cid, d in dropped_by[i["id"]]:
        drops[MERGED["creature"].get(cid, cid), drop_amount(d), d.get("chance", 1)] |= set(creature_biomes(cid))
    for (cid, amount, chance), bs in drops.items():
        where = staged_join([(biome_stage(b), biome_link(b)) for b in BIOMES if b in bs])
        found.setdefault((chance, stage_of("creature", cid), name_of("creature", cid), "creature", amount,
                          link("creature", cid), where), None)
    rolled = False
    for s, amount in found_in[i["id"]]:
        chance = 1
        if s.get("drops") and any(d["item"] == i["id"] for d in s["drops"].get("items", [])):
            chance, rolled = mechanics.drop_table_has(s["drops"], i["id"]), True
        found.setdefault((chance, source_stage(s), source_name(s), s["kind"], amount, esc(source_name(s)),
                          source_places(s)), None)
    rows = sorted(found, key=lambda f: (-f[0], f[1], f[2], f[3], f[4]))
    note = []  # (stage, text): hidden with the rows it explains
    if creature_rows := [f[1] for f in rows if f[3] == "creature"]:
        note.append((min(creature_rows),
                     f'For creatures, amounts and chances are for an unstarred one: {mech_link("drops", "Drops")}.'))
    if rolled:
        note.append((0, 'For chests and objects, the chance that one holds it (DropTable.GetDropListItems: the number of '
                    'picks, their weights, no item twice when the table says so). A percentage under a location is '
                    'the share of its copies that have the chest or object at all.'))
    tab = table(["Source", "Kind", "Amount", "Chance", "Where"],
                [[src, esc(k), esc(a), pct(c), w] for c, _, _, k, a, src, w in rows], stages=[f[1] for f in rows])
    body += section("Found in", tab + stage_hint(tab, "sources and places") +
                    "".join(f'<p class="note"{stage_attr(st)}>{n}</p>' for st, n in note))

    used = [("item", r["item"], link("item", r["item"])) for r in used_in_recipe[i["id"]] if r.get("item")]
    used += [("piece", p["id"], link("piece", p["id"])) for p in used_in_piece[i["id"]]
             if p["id"] != i["id"]]  # not "place on table"
    used += [("item", c["to"], link("item", c["to"])) for c in process_from[i["id"]]]
    used += [("item", f, link("item", f)) for f in served_as[i["id"]]]
    body += staged_section("Used in", used)
    if i.get("buildTable"):
        body += staged_section("Builds", [("piece", p["id"], link("piece", p["id"])) for p in tool_pieces[i["id"]]])
    if i["id"] == TRAY:
        body += staged_section("Sets out", [("item", f, link("item", f)) for m in sorted(served_as) for f in served_as[m]])
    page(href("item", i["id"]), name_of("item", i["id"]), body, '<a href="items/index.html">Items</a>',
         kind=item_kind(i), desc=seo_item(i))


# --- creatures ------------------------------------------------------------------------------

def creature_page(c: dict) -> None:
    home = home_biome(c["id"])
    sub = " · ".join(x for x in (esc(BIOMES[home]) if home else "", "boss" if c.get("boss") else "") if x)
    sp = c.get("speed") or {}
    facts = [("Biome", ", ".join(biome_link(b) for b in creature_biomes(c["id"]))),
             ("Faction", faction_link(c["faction"]) if c.get("faction") else None),
             ("Health", num(c["health"])),
             ("Stars", f'health ×(1 + stars), damage ×(1 + 0.5 × stars): {mech_link("creature-levels", "Creature levels")}'
              if not c.get("boss") else None),
             ("Regenerates", ("never" if regen_full(c) == "never" else
                              f'all its health in {regen_full(c)} of world time, also while away or asleep')
              + f': {mech_link("healing", "Creature healing")}' if c.get("boss") else None),
             ("Speed", ", ".join(f"{k} {num(v)}" for k, v in sp.items())),
             ("Tameable", ("starts tame" if c["tameable"].get("startsTamed") else "yes")
              + f': {mech_link("taming", "Taming")}' if c.get("tameable") else None),
             ("Grows up", grows_up(c)),
             ("Afraid of fire", "yes" if c.get("afraidOfFire") else None),
             ("Avoids water", "yes" if c.get("avoidWater") else None),
             ("Group", esc(c["group"]) if c.get("group") else None)]
    body = header(c, "creature", sub) + kv(facts)
    always = [t for t in IGNORED if t not in mechanics.TOOL_DAMAGE]  # spirit
    mods = modifiers_table(c.get("damageModifiers"), hide_tools=True, always=always)
    # Character.RPC_Damage: a hit on a weak spot's collider uses the spot's modifiers instead of the body's
    for w in c.get("weakSpots", []):
        n = w.get("count", 1)
        mods += (f'<h3>Weak spot: {esc(w["name"])}{f" (×{n})" if n > 1 else ""}</h3>'
                 + modifiers_table(w.get("damageModifiers"), hide_tools=True, always=always))
    if c.get("weakSpots"):
        mods += '<p class="note">A hit on a weak spot uses its levels in place of the body\'s.</p>'
    body += section("Resistances", mods + (f'<p class="note">What the levels mean: '
                                           f'{mech_link("damage-types", "Damage types and resistances")}.</p>' if mods else ""))
    attacks, labels = [], attack_labels(c)
    for a in c.get("attacks", []):
        w = ITEMS[a]
        atk = w.get("attack") or {}
        label = (link("item", original(a)) if has_page("item", original(a))
                 else esc(labels.get(a) or clean(w.get("name")) or pretty_id(a)))
        attacks.append([label, attack_damage(w),
                        esc(words(atk.get("type", ""))), num(w["attackForce"]) if w.get("attackForce") else ""])
    body += section("Attacks", table(["Attack", "Damage", "Type", "Knockback"], attacks)
                    + ('<p class="note">Damage to players: chop and pickaxe are left out, players are immune to them.</p>'
                       if any(set(d) & mechanics.TOOL_DAMAGE for a in c.get("attacks", [])
                              for d in [ITEMS[a].get("damages") or {}] + [h.get("damages") or {}
                                                                          for h in ITEMS[a].get("hits", [])]) else ""))
    gear = [link("item", original(x)) for x in c.get("equipment", []) if not ITEMS[x].get("internal")]
    body += section("Equipment", reflist(gear) + ('<p class=note>Enemy copies of player gear; '
                                                   'their stats can differ from the items linked here.</p>'
                                                   if any(ITEMS[x].get("enemyOnly") for x in c.get("equipment", [])) else ""))
    drops = [[link("item", d["item"]) + (' <span class="qty">chance ×stars</span>' if d.get("levelChanceOnly") else
                                         ' <span class="qty">×stars</span>' if d.get("levelMultiplier") else "")
              + (' <span class="qty">×players</span>' if d.get("onePerPlayer") else ""),
              drop_amount(d), pct(d.get("chance", 1))] for d in c.get("drops", [])]
    body += section("Drops", table(["Item", "Amount", "Chance"], drops) + (
        f'<p class="note">Drops marked ×stars grow with the creature\'s stars, and low chances are pseudo-random: '
        f'{mech_link("drops", "Drops")}.</p>' if drops else ""))
    body += spawn_sections(spawns_of[c["id"]])
    body += boss_finding(c["id"])
    page(href("creature", c["id"]), name_of("creature", c["id"]), body, '<a href="creatures/index.html">Creatures</a>',
         kind=creature_kind(c), desc=seo_creature(c))


def boss_finding(cid: str) -> str:
    """Where to find a creature that lives in a location the map can be told of (a boss's altar): that location's
    stones (revealed_section), titled by it."""
    locs = sorted({s["location"] for s in spawns_of[cid] if s.get("source") in ("location", "dungeon")
                   and LOCATION_BY_ID.get(s["location"], {}).get("revealedBy")})
    if not locs:
        return ""
    names = list(dict.fromkeys(location_ref(i) for i in locs))
    return revealed_section(locs, f"<p>It is in {', '.join(names)}.</p>")


STARS_TH = mech_link("creature-levels", "Stars")


def biome_list(s: dict) -> str:
    bs = s.get("biomes", [])
    return "any biome" if len(bs) >= len(BIOMES) else ", ".join(biome_link(b) for b in bs)


def summon_note(s: dict) -> str:
    """A boss altar's spawn note; `placed`: one is already there from world generation, the offering brings another."""
    sm = s["summon"]
    how = link("item", sm["item"], sm.get("amount")) if sm.get("item") else "an offering"
    return f"already there from world generation; summoned again with {how}" if s.get("placed") else f"summoned with {how}"


def spawn_sections(spawns: list[dict]) -> str:
    """Where a creature comes from: ambient world spawns, locations and dungeons, raids, offspring, summons and boss phases."""
    by = defaultdict(list)
    for s in spawns:
        by[s.get("source", "world")].append(s)
    out = ""

    def as_variant(s):  # spawns of a merged copy (Troll_sleeping on the Troll page)
        note = variant_note("creature", s["creature"])
        return [f"as {esc(note)}"] if note else []

    rows = []
    for s in by["world"]:
        when = "day and night" if s.get("day") and s.get("night") else "day" if s.get("day") else "night"
        extra = as_variant(s)
        if s.get("altBiome"):
            extra.append(f'in <a href="{alt_biome_href(s["altBiome"], s["biomes"][0])}">{esc(s["altBiome"])}</a> regions')
        if s.get("requiredGlobalKey"):
            extra.append(f"after {key_label(s['requiredGlobalKey'])}")
        if s.get("requiredEnvironments"):
            extra.append("weather: " + ", ".join(esc(e) for e in s["requiredEnvironments"]))
        if s.get("huntPlayer"):
            extra.append("hunts player")
        rows.append([biome_list(s), when, stars(*s["levels"]), rng(*s["groupSize"]), "; ".join(extra)])
    out += section("Spawns", table(["Biome", "Time", STARS_TH, "Group", "Notes"], rows))

    rows = []
    for s in by["location"] + by["dungeon"]:
        notes = as_variant(s)
        if s["source"] == "dungeon":
            notes.append("in the dungeon")
        if s.get("respawning"):
            notes.append("respawns")
        if s.get("summon"):
            notes.append(summon_note(s))
        rows.append([location_ref(s["location"]), biome_list(s), stars(*s["levels"]) if s.get("levels") else "",
                     spawn_count(s), "; ".join(notes)])
    counted = any(r[3] for r in rows)
    if not counted:
        rows = [r[:3] + r[4:] for r in rows]
    out += section("Locations", table(["Location", "Biome", STARS_TH] + (["Count"] if counted else []) + ["Notes"], rows)
                   + (COUNT_NOTE if counted else ""))

    rows = [[raid_link(s["event"]) + "".join(f" ({n})" for n in as_variant(s)), biome_list(s), stars(*s["levels"]),
             rng(*s["groupSize"])] for s in by["raid"]]
    out += section("Raids", table(["Raid", "Biome", STARS_TH, "Group"], rows))

    born = [link("creature", s["parent"]) for s in by["offspring"] + by["growup"]] + \
           [link("item", s["item"]) for s in by["egg"]]
    out += section("Born from", reflist(born))
    summoned = [link("creature", s["parent"]) + (f" ({link('item', s['item'])})" if s.get("item") else "")
                if s.get("parent") else link("item", s["item"]) for s in by["summon"]]
    out += section("Summoned by", reflist(summoned))
    out += section("Phase of", reflist(link("creature", s["parent"]) for s in by["phase"]))
    return out


# --- biomes, factions, raids ---------------------------------------------------------------

FACTION_LABELS = {  # Character.Faction
    "Players": "Players", "AnimalsVeg": "Animals", "ForestMonsters": "Forest monsters", "Undead": "Undead",
    "Demon": "Demons", "MountainMonsters": "Mountain monsters", "SeaMonsters": "Sea monsters",
    "PlainsMonsters": "Plains monsters", "Boss": "Bosses", "MistlandsMonsters": "Mistlands monsters",
    "Dverger": "Dvergr", "PlayerSpawned": "Player-spawned", "TrainingDummy": "Training dummies", "DeepNorth": "Deep North",
}
FACTION_MEMBERS = defaultdict(list)  # faction -> creature page ids
for _c in CREATURES.values():
    if _c.get("faction") and has_page("creature", _c["id"]):
        FACTION_MEMBERS[_c["faction"]].append(_c["id"])
FACTION_ORDER = [f for f in mechanics.FACTIONS if f in FACTION_MEMBERS] + \
    sorted(f for f in FACTION_MEMBERS if f not in mechanics.FACTIONS)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def faction_name(f: str) -> str:
    return FACTION_LABELS.get(f, words(f))


def faction_link(f: str) -> str:
    return f'<a href="factions/{quote(f)}.html">{esc(faction_name(f))}</a>' if f in FACTION_MEMBERS else esc(faction_name(f))


def raid_title(id_: str) -> str:
    """A raid as players know it: its start message ("The ground is shaking"), else its id."""
    e = RAID_EVENTS.get(id_) or {}
    return e.get("message") or pretty_id(id_)


def raid_link(id_: str) -> str:
    if id_ in RAID_EVENTS and (MECH_SRC / "raids.md").is_file():
        return f'<a href="mechanics/raids.html#{quote(id_)}">{esc(raid_title(id_))}</a>'
    return esc(raid_title(id_))


def key_stage(k: str) -> int:
    """The stage where a global key is first set: a boss's defeat opens the next stage, a kill is the creature's own
    stage, a returned chest the chest's."""
    ks = [min(len(STAGES) - 1, stage_of("creature", c["id"]) + (1 if c.get("boss") else 0))
          for c in CREATURES.values() if (c.get("defeatKey") or "").lower() == k.lower()
          and has_page("creature", MERGED["creature"].get(c["id"], c["id"]))]
    if chest := hildir_chest(k):
        ks.append(stage_of("item", chest["id"]))
    return min(ks, default=0)


def raid_stage(e: dict) -> int:
    """The stage a raid can first come in: the latest of its required keys."""
    return max((key_stage(k) for k in e.get("requiredGlobalKeys", [])), default=0)


def by_home_biome(ids) -> list[tuple[str, list[str]]]:
    """Creature ids grouped by home biome, in progression order; Other last."""
    groups = defaultdict(list)
    for c in ids:
        groups[home_biome(c) or "Other"].append(c)
    return [(g, groups[g]) for g in [*BIOMES, "Other"] if g in groups]


def bosses_first(ids) -> str:
    return "".join(grid("creature", part) for part in ([i for i in ids if CREATURES[i].get("boss")],
                                                        [i for i in ids if not CREATURES[i].get("boss")]) if part)


def faction_page(f: str) -> None:
    others = [x for x in mechanics.FACTIONS if x != f and (x in FACTION_MEMBERS or x == "Players")]
    hostile = [x for x in others if mechanics.is_enemy(f, x)]
    hunted = [x for x in others if mechanics.is_enemy(x, f)]
    friendly = [x for x in others if x not in hostile and x not in hunted]
    body = (f'<div class="hero"><div><h1>{esc(faction_name(f))}</h1><p class="sub">Faction · '
            f'{plural(len(FACTION_MEMBERS[f]), "creature")}</p></div></div>')
    body += kv([("Attacks", ", ".join(faction_link(x) for x in hostile) or "nobody"),
                ("Attacked by", ", ".join(faction_link(x) for x in hunted) or "nobody"),
                ("Leaves alone", ", ".join(faction_link(x) for x in friendly))])
    body += f'<p class="note">{FACTION_RULES} <a href="factions/index.html">All factions</a>.</p>'
    groups = by_home_biome(FACTION_MEMBERS[f])
    body += section("Creatures", "".join(
        f'<h3{group_stage("creature", ids)}>{biome_link(g) if g in BIOMES else esc(g)}</h3>{bosses_first(ids)}'
        for g, ids in groups))
    page(f"factions/{quote(f)}.html", faction_name(f), body, '<a href="factions/index.html">Factions</a>',
         kind="faction", desc=sentences(f"{faction_name(f)}: Valheim creature faction",
                                        f"Members: {and_list([name_of('creature', c) for c in FACTION_MEMBERS[f]], 5)}",
                                        f"Attacks {and_list([faction_name(x) for x in hostile], 4) or 'nobody'}"))


FACTION_RULES = ("From BaseAI.IsEnemy, for untamed creatures. Creatures of one faction or one group never fight each "
                 "other. Tamed creatures attack everything except players, other tamed creatures and Dvergr that "
                 "haven't been provoked; provoked Dvergr attack players.")


def factions_index() -> None:
    cols = FACTION_ORDER
    head = "<tr><th>Attacker ↓ · target →</th>" + "".join(f'<th>{faction_link(x)}</th>' for x in cols) + "</tr>"
    rows = "".join(f'<tr><th>{faction_link(a)}</th>' + "".join(
        f'<td>{"✕" if mechanics.is_enemy(a, b) else ""}</td>' for b in cols) + "</tr>" for a in cols)
    body = (f'<h1>Factions</h1><p class="sub">Who attacks whom. Every creature belongs to one faction.</p>'
            f'<ul class="mechlist">' + "".join(
                f'<li><a href="factions/{quote(f)}.html">{esc(faction_name(f))}</a><span>{plural(len(FACTION_MEMBERS[f]), "creature")}'
                f'</span></li>' for f in cols) + '</ul>'
            f'<h2>Hostility</h2><p class="note">✕: the row\'s faction treats the column\'s as an enemy. {FACTION_RULES}</p>'
            f'<div class="tw"><table class="matrix"><thead>{head}</thead><tbody>{rows}</tbody></table></div>')
    page("factions/index.html", "Valheim creature factions", body)


GATHERED = ("pickable", "rock", "tree", "log", "destructible")  # source kinds placed by world generation


def source_items(s: dict) -> list[str]:
    """Items a world source gives: its pickable, its drops, or the item it breaks into."""
    pk = s.get("pickable") or {}
    out = [o["item"] for o in pk.get("oneOf", [])] + ([pk["item"]] if pk.get("item") else [])
    out += [d["item"] for d in (s.get("drops") or {}).get("items", [])]
    if s.get("becomes") in ITEMS:
        out.append(s["becomes"])
    nxt = SOURCES.get(s.get("becomes"))
    seen = {s["id"]}
    while nxt and nxt["id"] not in seen:  # a multi-stage object: a tree's log, a rock's fragments
        seen.add(nxt["id"])
        out += [d["item"] for d in (nxt.get("drops") or {}).get("items", [])]
        nxt = SOURCES.get(nxt.get("becomes"))
    return list(dict.fromkeys(out))


def alt_biome_href(alt: str, b: str) -> str:
    return f"biomes/{quote(b)}.html#{mechanics.slug(alt)}"


def world_object(id_: str, gives=True) -> str:
    """A vegetation prefab placed by world generation: its source name (and the items it gives), or a piece link."""
    if src := SOURCES.get(id_):
        items = [link("item", i) for i in source_items(src) if gives and not ITEMS.get(i, {}).get("unobtainable")]
        return esc(source_name(src)) + (f' ({" ".join(items)})' if items else "")
    return link("piece", id_) if has_page("piece", id_) else esc(pretty_id(id_))


def location_name(id_: str) -> str:
    return mech_link(*LOCATION_PAGES[id_]) if id_ in LOCATION_PAGES else location_ref(id_)


ALT_BIOME_NOTE = ("Some regions of a biome (a whole connected area of it) get a variant that changes what spawns and "
                  "grows there. The game doesn't name or mark them; you spot one by its creatures and plants. When a "
                  "world is made, every region at the variant's distance from the centre and of its size gets it at "
                  "the chance shown, until the world has the most it allows (AltBiomeWorldData.GenerateAltBiomes, "
                  "BiomeSector.CanAddModifier).")


def alt_biomes_section(b: str) -> str:
    out = ""
    for a in (a for a in ALT_BIOMES if b in a["biomes"]):
        count = rng(a["min"], a["max"]) if a.get("min") else f"up to {num(a['max'])}" if a.get("max") else ""
        where = [f"{num(a['chance'])}% of regions", f"{count} per world" if count else "",
                 f"{num(a['minDistance'])} m or more from the centre" if a.get("minDistance") else ""]
        others = [x for x in a["biomes"] if x != b]
        if others:
            where.append("also in " + ", ".join(biome_link(x) for x in others))
        excl = [f'<a href="{alt_biome_href(x, next((y["biomes"][0] for y in ALT_BIOMES if y["id"] == x), b))}">'
                f'{esc(x)}</a>' for x in a.get("incompatible", [])]
        weather = ([f"always {esc(words(a['environment']))}"] if a.get("environment") else []) + \
                  [f"adds {esc(words(e))}" for e in a.get("addEnvironments", [])] + \
                  ([f"no {', '.join(esc(words(e)) for e in a['blocksEnvironments'])}"] if a.get("blocksEnvironments") else [])
        rows = [
            ("Spawns", " ".join(link("creature", c) for c in a.get("spawns", []))),
            ("Doesn't spawn", " ".join(link("creature", c) for c in a.get("blocksSpawns", []))),
            ("Creature stars", f"level-up chance ×{num(a['levelUpMultiplier'])}" if a.get("levelUpMultiplier") else ""),
            ("Adds", ", ".join(dict.fromkeys(world_object(v) for v in a.get("vegetation", [])))),
            ("Removes", ", ".join(dict.fromkeys(world_object(v, gives=False) for v in a.get("blocksVegetation", [])))),
            ("Locations", ", ".join(location_name(x) for x in a.get("locations", []))),
            ("Without", ", ".join(location_name(x) for x in a.get("blocksLocations", []))),
            ("Weather", "; ".join(weather)),
            ("Never with", ", ".join(excl)),
        ]
        out += (f'<h3 id="{mechanics.slug(a["id"])}">{esc(a["id"])}</h3><p class="sub">{", ".join(w for w in where if w)}'
                f'</p>{kv(rows)}')
    return f'<p class="note">{ALT_BIOME_NOTE}</p>' + out if out else ""


def biome_page(b: str) -> None:
    st = STAGES.index(b) if b in STAGES else None
    label = esc(BIOMES[b])
    spoiler = (f'<p class="spoiler" data-stage="{st}">Spoiler: {label} is past the stage you chose to see.</p>'
               if st else "")
    badge = (f' <a class="stage" href="mechanics/progression.html" title="Progression stage">stage {st + 1} of '
             f'{len(STAGES)}</a>' if st is not None else "")
    body = f'{spoiler}<div class="hero"><div><h1>{label}</h1><p class="sub">Biome{badge}</p></div></div>'
    creatures = [c for c in CREATURES if has_page("creature", c)]
    home = [c for c in creatures if home_biome(c) == b]
    also = [c for c in creatures if c not in home and b in biome_weights(c)]
    body += section("Creatures", bosses_first(home))
    body += section("Also spawns here", grid("creature", also) +
                    '<p class="note">Their main biome is another, by where most of their spawns are.</p>' if also else "")
    raids = [e for e in RAIDS["events"] if b in e.get("biomes", [])]
    raids.sort(key=lambda e: (raid_stage(e), e["id"]))
    body += section("Raids", '<ul class="refs">' + "".join(f'<li{stage_attr(raid_stage(e))}>{raid_link(e["id"])}</li>'
                                                          for e in raids) + "</ul>" if raids else "")
    groups = {}  # (kind, items) -> source names: one row per kind and yield (four kinds of rock giving Stone)
    for src in sorted((x for x in SOURCES.values() if x["kind"] in GATHERED and b in x.get("biomes", [])),
                      key=lambda x: (x["kind"], source_name(x).lower())):
        items = tuple(i for i in source_items(src) if not ITEMS.get(i, {}).get("unobtainable"))
        if items:
            groups.setdefault((src["kind"], items), []).append(source_name(src))
    rows = [[esc(", ".join(dict.fromkeys(names))), esc(kind), " ".join(link("item", i) for i in items)]
            for (kind, items), names in groups.items()]
    body += section("Resources", table(["Source", "Kind", "Gives"], rows, "cost"))
    body += section("Traders", reflist(trader_link(t) for t in TRADERS
                                       if any(b in x["biomes"] for x in t.get("locations", []))))
    fish = [x["id"] for x in SOURCES.values() if x["kind"] == "fishing" and b in x.get("biomes", [])]
    body += staged_section("Fish", [("item", f, link("item", f)) for f in sorted(fish, key=lambda f: name_of("item", f).lower())])
    locs = sorted({(LOCATION_PAGES.get(x["id"], ("", location_label(x["id"])))[1], x["id"])
                   for x in LOCATIONS if b in x.get("biomes", [])}, key=lambda x: x[0].lower())
    locs = [mech_link(LOCATION_PAGES[i][0], n) if i in LOCATION_PAGES else location_ref(i) for n, i in locs]
    body += section("Locations", f'<p>{", ".join(locs)}</p>' if locs else "")
    body += section("Alt biomes", alt_biomes_section(b))
    page(f"biomes/{quote(b)}.html", BIOMES[b], body, '<a href="biomes/index.html">Biomes</a>',
         kind="biome", desc=seo_biome(b, home))


def biomes_index() -> None:
    items = ""
    for b in BIOMES:
        st = STAGES.index(b) if b in STAGES else 0
        n = sum(1 for c in CREATURES if has_page("creature", c) and home_biome(c) == b)
        items += (f'<li{stage_attr(st)}><a href="biomes/{quote(b)}.html">{esc(BIOMES[b])}</a>'
                  f'<span>{plural(n, "creature")}</span></li>')
    page("biomes/index.html", "Valheim biomes", f'<h1>Biomes</h1><p class="sub">In progression order.</p>'
                                        f'<ul class="mechlist">{items}</ul>')


def player_key_label(key: str) -> str:
    """A player's unique key (player-based raids): a chosen Forsaken power (Player.SetGuardianPower) or a creature
    defeated nearby (Character.OnDeath adds its m_defeatSetGlobalKey)."""
    if key in EFFECTS and has_page("effect", key):
        return f"has chosen the {link('effect', key)} power"
    if key_setter(key):
        return "has " + key_label(key, done=True)
    return f"has <code>{esc(key)}</code> (nothing sets it)"


def raid_conditions(e: dict) -> list[tuple[str, str]]:
    pl = e.get("player") or {}
    alt = []
    if pl.get("keysAny") or pl.get("knownItems"):
        alt.append("only for a player who " + " or ".join(
            [player_key_label(k) for k in pl.get("keysAny", [])] + [f"has found {link('item', i)}" for i in pl.get("knownItems", [])]))
    if pl.get("keysAll") and not (pl.get("keysAny") or pl.get("knownItems")):
        # RandEventSystem.PlayerIsReadyForEvent: with an any-list the all-list can only refuse, never admit
        alt.append("only for a player who " + " and ".join(player_key_label(k) for k in pl["keysAll"]))
    if pl.get("notKeys") or pl.get("notKnownItems"):
        alt.append("not for a player who " + " or ".join(
            [player_key_label(k) for k in pl.get("notKeys", [])] + [f"has found {link('item', i)}" for i in pl.get("notKnownItems", [])]))
    return [("Where", biome_list(e)),
            ("After", " and ".join(key_label(k) for k in e.get("requiredGlobalKeys", [])) or "from the start"),
            ("Until", " or ".join(key_label(k) for k in e.get("notRequiredGlobalKeys", []))),
            ("Needs a base", "yes" if e.get("nearBaseOnly") else "no: any player can draw it"),
            ("Lasts", (duration(e["duration"]) + ("" if e.get("pauseIfNoPlayer") else ", even with no player near"))
             if e.get("duration") else None),
            ("Player-based raids", "; ".join(alt) or "as above"),
            ("Ends with", esc(e["endMessage"]) if e.get("endMessage") else None)]


def block_raids() -> str:
    """Each random raid, in progression order: when it can start and what it spawns."""
    out = ""
    for e in sorted(RAIDS["events"], key=lambda e: (raid_stage(e), e["id"])):
        rows = []
        for sp in (x for x in SPAWNS if x.get("source") == "raid" and x.get("event") == e["id"]):
            cid = MERGED["creature"].get(sp["creature"], sp["creature"])
            note = variant_note("creature", sp["creature"])
            rows.append([link("creature", cid) + (f" ({esc(note)})" if note else ""), num(sp.get("maxSpawned", 0)),
                         duration(sp["interval"]) if sp.get("interval") else "", f'{num(sp.get("chance", 100))}%',
                         rng(*sp["groupSize"]), stars(*sp["levels"])])
        st = raid_stage(e)
        out += (f'<section{stage_attr(st)}><h3 id="{esc(e["id"])}">{esc(raid_title(e["id"]))} '
                f'<span class="skill">{esc(STAGE_NAMES[STAGES[st]])} · <code>{esc(e["id"])}</code></span></h3>'
                + kv(raid_conditions(e)) + table(["Spawns", "At most", "Every", "Chance", "Group", STARS_TH], rows, "num")
                + "</section>")
    return out


def block_raid_timing() -> str:
    every, p = mechanics.raid_roll(RAIDS["intervalMin"], RAIDS["chance"])
    return kv([("Roll every", f"{num(every)} min"), ("Chance per roll", f"{num(p)}%"),
               ("Expected wait", f'{num(round(mechanics.raid_wait(RAIDS["intervalMin"], RAIDS["chance"])))} min, '
                                 f'while a raid is possible')])


def base_pieces() -> list[dict]:
    """Pieces with a PlayerBase area that players can build (has_page: not unobtainable)."""
    return [p for p in PIECES.values() if p.get("playerBase") and p.get("tools") and has_page("piece", p["id"])]


def block_player_base_radii() -> str:
    """Every buildable base piece's PlayerBase radius next to the other areas it shows or uses, by radius."""
    ps = sorted(base_pieces(), key=lambda p: (p["playerBase"]["radius"], name_of("piece", p["id"]).lower()))
    rows = [[link("piece", p["id"]), next(r for k, _, r, _ in area_rows(p) if k == "playerBase"),
             ", ".join(f'{esc(AREA_TEXT.get(k, (k,))[0].lower())} {r}' for k, _, r, _ in area_rows(p) if k != "playerBase")]
            for p in ps]
    return table(["Piece", "Player base", "Other areas"], rows, stages=[stage_of("piece", p["id"]) for p in ps])


def block_raid_base_pieces() -> str:
    """Buildable pieces that count toward a base (an EffectArea of type PlayerBase)."""
    ps = sorted((p["id"] for p in base_pieces()), key=lambda x: name_of("piece", x).lower())
    return staged_list([("piece", x, link("piece", x)) for x in ps])


# --- traders --------------------------------------------------------------------------------

TRADERS = [s for s in SOURCES.values() if s["kind"] == "trader"]
TRADER_GOODS = {  # one sentence on what each sells; data-driven fallback for a new trader
    "Haldor": "Gear for travelling and exploring (Megingjord, the Dverger Circlet, a fishing rod and bait), rare "
              "crafting materials such as Ymir Flesh and Thunder Stone, the egg that starts a chicken coop, and two "
              "pocket upgrades that each add a row to the inventory.",
    "Hildir": "Clothing and hats with no armor value, most unlocked by returning her three stolen chests, plus "
              "fireworks, sparklers and a barber kit.",
    "BogWitch": "Cooking ingredients, chiefly spice blends that unlock as each boss falls, with potion ingredients "
                "and a few curios.",
}


INVENTORY_WIDTH = 8  # slots per inventory row (Humanoid.m_inventory = new Inventory("Inventory", null, 8, 4))


def upgrade_effect(u: dict) -> str:
    """What buying a trader upgrade does (StoreGui.OnBuyItem): its player value increment, once per character."""
    inc = u.get("increment") or {}
    n = inc.get("amount", 1)
    if inc.get("key") == "invrows":
        what = f"Adds {plural(n, 'inventory row')} ({num(n * INVENTORY_WIDTH)} slots)"
    elif inc:
        what = f"Adds {num(n)} to <code>{esc(inc['key'])}</code>"
    else:
        what = f"Sets <code>{esc(u['buyKey'])}</code>"
    return what + ", once per character."


def trader_href(s: dict) -> str:
    return f"traders/{quote(s['id'])}.html"


def trader_link(s: dict) -> str:
    return f'<a href="{trader_href(s)}">{esc(source_name(s))}</a>'


def altitude_text(lo, hi) -> str:
    """A location's altitude limits (m above the water level, 30 m in world height)."""
    def at(a):
        return f"{num(-a)} m below sea level" if a < 0 else f"{num(a)} m above sea level" if a else "sea level"
    if lo <= -1000:
        return f"no higher than {at(hi)}"
    if hi >= 1000:
        return f"no lower than {at(lo)}"
    if lo >= 0:
        return f"{num(lo)}–{num(hi)} m above sea level"
    return f"between {at(lo)} and {at(hi)}"


def group_members(group: str, but: str) -> list[str]:
    """The other locations sharing a ZoneSystem placement group (ZoneLocation.m_group / m_groupMax)."""
    return [x["id"] for x in LOCATIONS if x["id"] != but and (x.get("placement") or {}).get("group") == group]


def placement_text(loc_id: str, biomes: list[str], what: str, rules: bool = False) -> str:
    """How world generation places a location (locations.json placement, ZoneSystem.GenerateLocationsTimeSliced);
    `rules` adds the checks each spot must pass, as a list (the location pages)."""
    loc = LOCATION_BY_ID.get(loc_id, {})
    pl = loc.get("placement") or {}
    where = " or ".join(biome_link(b) for b in biomes)
    if pl.get("biomeArea") == "Median" and not rules:
        where += ", away from the biome's edges"
    lo, hi = pl.get("minDistance"), pl.get("maxDistance")
    ring = (f"{num(lo)}–{num(hi)} m" if lo and hi else f"at least {num(lo)} m" if lo else f"up to {num(hi)} m"
            if hi else "")
    text = (f"World generation picks up to {num(pl.get('quantity', 1))} spots for {what} in the {where}"
            + (f", {ring} from the world centre" if ring else "")
            + (f" and at least {num(pl['minDistanceFromSimilar'])} m apart"
               if pl.get("minDistanceFromSimilar") and not rules else "")
            + ".")
    if pl.get("unique"):
        text += " The first one to be generated, when a player comes near, removes the rest: one per world."
    if pl.get("iconPlaced"):
        text += " It shows on the map once generated."
    if not rules:
        return f"<p>{text}</p>"
    out = []
    if pl.get("biomeArea") == "Median":
        out.append("away from biome edges: the zone's centre and points around it all in one biome")
    if alt := pl.get("altitude"):
        out.append(altitude_text(*alt))
    if f := pl.get("forest"):
        out.append(f"in forest: the forest noise between {num(f[0])} and {num(f[1])} (0–1 inside forests)")
    if d := pl.get("terrainDelta"):
        steep = f"at most {num(d[1])} m" + (f" and at least {num(d[0])} m" if d[0] else "")
        out.append(f"ground within {num(pl.get('radius', 0))} m of the spot rising or falling {steep}")
    if sim := pl.get("minDistanceFromSimilar"):
        g = pl.get("group")
        others = group_members(g, loc_id) if g else []
        out.append(f"at least {num(sim)} m from another copy" + (
            " or from " + ", ".join(location_ref(o) for o in others) + f" (group {esc(g)})" if others else ""))
    if far := pl.get("maxDistanceFromSimilar"):
        g = pl.get("groupMax")
        others = group_members(g, loc_id) if g else []
        out.append(f"within {num(far)} m of " + (", ".join(location_ref(o) for o in others) if others else "another copy"))
    if v := pl.get("vegetation"):
        out.append(f"the ground's vegetation between {num(v[0])} and {num(v[1])} (0 = bare, 1 = full)")
    if sc := pl.get("surroundCheck"):
        out.append(f"more vegetation within {num(sc['distance'])} m than most spots tried: at least "
                   f"{pct(sc.get('betterThanAverage', 0))} of the way from their average to the best")
    if pl.get("centerFirst"):
        out.append("zones tried from the world centre outwards")
    clear = (f"<p>Trees, rocks and other vegetation are left out within {num(pl.get('radius', 0))} m of it.</p>"
             if pl.get("clearArea") else "")
    return (f"<p>{text}</p>" + ('<p>Rules for each spot, one location per 64 m zone:</p><ul class="rules">'
                                + "".join(f"<li>{r}</li>" for r in out) + "</ul>" if out else "") + clear)


def trader_spawning(s: dict) -> str:
    """How the trader's camp is placed."""
    out = [placement_text(x["location"], x["biomes"], "the camp") for x in s.get("locations", [])]
    return "".join(out) + ('<p class="note">From ZoneSystem.GenerateLocationsTimeSliced and '
                           'ZoneSystem.RemoveUnplacedLocations.</p>' if out else "")


def trader_page(s: dict) -> None:
    biomes = list(dict.fromkeys(b for x in s.get("locations", []) for b in x["biomes"]))
    body = (f'<div class="hero"><div><h1>{esc(source_name(s))}</h1><p class="sub">Trader · '
            f'{", ".join(biome_link(b) for b in biomes)}</p></div></div>')
    goods = TRADER_GOODS.get(s["id"]) or f"Sells {len(s.get('sells', []))} items."
    body += f'<p class="desc">{esc(goods)}</p>'
    body += section("Where", trader_spawning(s))
    rows = []
    for o in sorted(s.get("sells", []), key=lambda o: (bool(o.get("requiredKey")), key_stage(o.get("requiredKey") or ""),
                                                       o.get("requiredKey") or "", name_of("item", o["item"]).lower())):
        rows.append([link("item", o["item"]), num(o["stack"]) if o.get("stack", 1) > 1 else "",
                     link("item", "Coins", o["price"]), key_label(o["requiredKey"]) if o.get("requiredKey") else "always"])
    body += section("Sells", table(["Item", "Stack", "Price", "Available after"], rows))
    ups = sorted(s.get("upgrades", []), key=lambda u: (key_stage(u.get("requiredKey") or ""), u.get("price", 0)))
    body += section("Upgrades", table(["Upgrade", "Effect", "Price", "Available after"], [
        [esc(u.get("name") or u["buyKey"]), upgrade_effect(u), link("item", "Coins", u["price"]),
         key_label(u["requiredKey"]) if u.get("requiredKey") else "always"] for u in ups],
        stages=[key_stage(u.get("requiredKey") or "") for u in ups]) + (
        '<p class="note">An upgrade is no item: buying it sets a key on the character, which hides it from the '
        'trader for good. Inventory rows are kept with the character and capped at 9 '
        '(StoreGui.OnBuyItem, Trader.GetAvailableItems, Player.SetInventorySize).</p>' if ups else ""))
    body += section("Takes", table(["Item", "Unlocks"], [
        [link("item", t["item"]), f'{sum(1 for o in s.get("sells", []) if (o.get("requiredKey") or "").lower() == t["setsKey"].lower())} items '
                                  f'in the list above'] for t in s.get("takes", [])]))
    page(trader_href(s), source_name(s), stage_mech_tables(body), '<a href="traders/index.html">Traders</a>',
         kind="trader", desc=sentences(f"{source_name(s)}: Valheim trader in the {and_list([BIOMES.get(b, b) for b in biomes])}", goods))


def traders_index() -> None:
    items = "".join(f'<li><a href="{trader_href(s)}">{esc(source_name(s))}</a><span>'
                    f'{", ".join(BIOMES.get(b, b) for x in s.get("locations", []) for b in x["biomes"])} · '
                    f'{plural(len(s.get("sells", [])), "item")}</span></li>' for s in sorted(TRADERS, key=source_name))
    page("traders/index.html", "Valheim traders", f'<h1>Traders</h1><ul class="mechlist">{items}</ul>')


# --- dungeons --------------------------------------------------------------------------------

ROOM_ROLES = {"entrance": "entrance", "endCap": "end cap", "divider": "divider"}
ROOM_ORDER = ("entrance", None, "endCap", "divider")


def dungeon_stage(name: str) -> int:
    return place_stage(DUNGEONS[name])


def place_stage(ids: list[str]) -> int:
    return min(LOCATION_STAGE.get(i, 0) for i in ids)


def spawn_count(s: dict) -> str:
    """How many of a creature one copy of a location holds (spawns.json `count`): spawners always there, every one
    there, the average with their chances; a spawn area's respawning cap."""
    c = s.get("count") or {}
    lo, hi, mean, at = c.get("min", 0), c.get("max", 0), c.get("mean"), c.get("atOnce")
    parts = []
    if hi:
        parts.append(num(hi) if lo == hi else (f"{num(lo)}–{num(hi)}" if lo else f"up to {num(hi)}")
                     + (f", {num(mean)} on average" if mean is not None else ""))
    if at:
        parts.append(f"up to {num(at)} at a time")
    return "; ".join(parts)


COUNT_NOTE = ('<p class="note">Count: per copy of the location. Each spawner makes one creature when a player comes '
              'within its trigger distance, then no more, or one again after its respawn time once that one is gone '
              '(CreatureSpawner.UpdateSpawner); spawners that may be missing from a copy (RandomSpawn) give a range and '
              'an average. A spawn area keeps spawning while a player is near, up to a cap nearby (SpawnArea.SpawnOne). '
              'Inside a generated dungeon the count depends on the rooms it is built from.</p>')


def chance_tag(c) -> str:
    return f' <span class="chance">({num(c)}%)</span>' if c is not None else ""


def given_link(i: str) -> str:
    """What a source gives: an item, or a creature it releases (a Seeker egg's Seeker Brood)."""
    return link("creature", i) if i not in ITEMS and i in CREATURES else link("item", i)


def room_holds(r: dict) -> str:
    """What a room contains: creatures, then the items its sources give and its loot chests, each with the share of
    copies of the room that have it."""
    crs, srcs = [], []
    for c in r.get("contains", []):
        ch = chance_tag(c.get("chance"))
        if c["id"] in CREATURES:
            crs.append(link("creature", c["id"]) + ch)
        elif (src := SOURCES.get(c["id"])) and src["kind"] == "container":
            srcs.append(esc(source_name(src)) + ch)
        elif src and (items := [i for i in source_items(src) if not ITEMS.get(i, {}).get("unobtainable")]):
            srcs.append(" ".join(given_link(i) for i in items) + ch)
    return "".join(f"<span>{h}</span>" for h in dict.fromkeys(crs + srcs))


def dungeon_rooms(d: dict) -> str:
    """A generated dungeon's room rules (DungeonGenerator) and its rooms."""
    req = d.get("requiredRooms", [])
    how = "by weight" if d.get("weighted") else "at random"
    text = (f"Built from up to {num(d['maxRooms'])} rooms: an entrance room, then rooms picked {how} for open "
            f"connections, {num(d['maxRooms'])} tries")
    if req:
        names = ", ".join(f"<code>{esc(x)}</code>" for x in req)
        text += (f", stopping once more than {num(d['minRooms'])} rooms are in and {num(d.get('minRequired', 1))} of "
                 f"the required rooms ({names}) are among them")
    text += (". A try fails when no room fits. Connections left open get end caps, and dividers join connections of "
             "different types.")
    rows, order = [], []
    for rid in d["rooms"]:
        r = ROOMS.get(rid, {"id": rid})
        roles = [ROOM_ROLES[r["role"]]] if r.get("role") else []
        if rid in req:
            roles.append("required")
        label = esc(pretty_id(re.sub(r"^[a-z]+_", "", rid)))
        if f"rooms/{rid}" in HAVE_RENDERS:
            label = thumb(f"rooms/{rid}", label)
        row = [label, ", ".join(roles)] + ([num(r.get("weight", 1))] if d.get("weighted") else []) + [room_holds(r)]
        rows.append(row)
        order.append((rid not in req, ROOM_ORDER.index(r.get("role")), rid.lower()))
    rows = [r for _, r in sorted(zip(order, rows), key=lambda x: x[0])]
    head = ["Room", "Role"] + (["Weight"] if d.get("weighted") else []) + ["Holds"]
    return (f"<p>{text}</p>" + table(head, rows, "cost") +
            '<p class="note">Percentages: the share of copies of that room that have it (RandomSpawn). From '
            'DungeonGenerator.GenerateDungeon, PlaceRooms, PlaceOneRoom, CheckRequiredRooms and PlaceEndCaps.</p>')


def room_name(rid: str) -> str:
    return pretty_id(re.sub(r"^[a-z]+_", "", rid))


def reveal_rows(entries: list[dict], targets: list[str] | None = None, mark_all: bool = False) -> list[tuple[int, list[str]]]:
    """Rows for stones that pin a location (locations.json `revealedBy` entries): [stone, where it stands, chance]
    (+ the location it pins, from `targets`, one per entry), with its place's stage; `mark_all` marks the stones that
    pin every copy. Variants of one place that hold
    the same stones share a row, linked to their page."""
    rows = {}
    for n, e in enumerate(entries):
        same = {k: v for k, v in e.items() if k != "location"}
        key = json.dumps([location_label(e["location"], variant=False), same, targets[n] if targets else ""], sort_keys=True)
        if key in rows:
            rows[key][0] = min(rows[key][0], LOCATION_STAGE.get(e["location"], 0))
            continue
        many = sum(1 for x in LOCATIONS if location_label(x["id"], variant=False) == location_label(e["location"], variant=False)) > 1
        label = esc(location_label(e["location"], variant=not many, part="dungeon" if e.get("dungeon") else ""))
        where = (f'<a href="{LOCATION_HREF[e["location"]]}">{label}</a>' if e["location"] in LOCATION_HREF else label)
        where += location_biomes(e["location"])
        if e.get("dungeon"):
            where += ": " + ", ".join(esc(room_name(r["room"])) + chance_tag(r.get("chance")) for r in e["rooms"])
            chance = "per room" if any("chance" in r for r in e["rooms"]) else "every copy of those rooms"
        else:
            chance = f'{num(e["chance"])}% of copies' if "chance" in e else "every copy"
        row = [esc(e.get("name") or "Vegvisir") + (" (every copy)" if mark_all and e.get("all") else ""), where, chance]
        if targets:
            row.append(("every " if e.get("all") else "the nearest ") + location_ref(targets[n]))
        rows[key] = [LOCATION_STAGE.get(e["location"], 0), row]
    return [(st, row) for st, row in rows.values()]


REVEAL_NOTE = ('<p class="note">Using the stone pins the copy of the location closest to it on the map, or every copy '
               '(Vegvisir.Interact, Game.DiscoverClosestLocation). Chance: the share of copies of the location, or of '
               'the dungeon room, that have one (RandomSpawn).</p>')


def revealed_section(ids: list[str], intro: str = "") -> str:
    """How a player finds a location: the stones (Vegvisirs) that pin it on the map, from every variant; `intro`
    (html) goes first."""
    entries = [e for i in ids for e in LOCATION_BY_ID.get(i, {}).get("revealedBy", [])]
    if not entries:
        return ""
    order = sorted(reveal_rows(entries, mark_all=not all(e.get("all") for e in entries)), key=lambda r: (r[0], r[1][1]))
    every = [bool(e.get("all")) for e in entries]
    lead = intro + ("<p>Every copy is pinned on the map by:</p>" if all(every) else
                    "<p>The nearest copy is pinned on the map by:</p>" if not any(every) else
                    "<p>The nearest copy, or every one where marked, is pinned on the map by:</p>")
    return section("How to find it", lead + table(["Stone", "In", "Chance"], [r for _, r in order], "cost",
                                                   stages=[s for s, _ in order]) + REVEAL_NOTE)


def points_to_section(ids: list[str]) -> str:
    """The locations a stone in this one (or its dungeon) pins on the map."""
    pairs = [(e, t["id"]) for t in LOCATIONS for e in t.get("revealedBy", []) if e["location"] in ids]
    rows = sorted(reveal_rows([e for e, _ in pairs], [t for _, t in pairs]), key=lambda r: r[1][3])
    return section("Points to", table(["Stone", "In", "Chance", "Pins"], [r for _, r in rows], "cost")
                   + (REVEAL_NOTE if rows else ""))


def render_figure(i: str, caption: bool) -> str:
    """A location's render, large, linking to the full image."""
    used_renders.add(i)
    src = f"renders/{quote(i)}.webp"
    return (f'<figure class="render"><a href="{src}"><img src="{src}" alt="{esc(location_label(i))}" loading="lazy">'
            f'</a>{f"<figcaption>{esc(i)}</figcaption>" if caption else ""}</figure>')


def location_page(name: str, dungeon: bool = False) -> None:
    """A dungeon's or other location's page: its render, where world generation places it (with every rule a spot
    must pass), and what is there: a trader, creatures, resources, world pieces, a dungeon's rooms."""
    ids = (DUNGEONS if dungeon else PLACES)[name]
    many = len(ids) > 1
    biomes = list(dict.fromkeys(b for i in ids for b in LOCATION_BIOMES.get(i, [])))
    body = (f'<div class="hero"><div><h1>{esc(name)}</h1><p class="sub">{"Dungeon" if dungeon else "Location"} · '
            f'{", ".join(biome_link(b) for b in biomes)}</p></div></div>')
    if many:
        body += f'<p class="desc">{len(ids)} variants: {", ".join(f"<code>{esc(i)}</code>" for i in ids)}.</p>'
    elif name != ids[0]:
        body += f'<p class="desc">Prefab <code>{esc(ids[0])}</code>.</p>'
    if figs := [render_figure(i, many) for i in ids if i in HAVE_RENDERS]:
        body += f'<div class="renders">{"".join(figs)}</div>'
    traders = [s for s in TRADERS if any(x["location"] in ids for x in s.get("locations", []))]
    if traders:
        body += f'<p>Home of {", ".join(trader_link(s) for s in traders)}.</p>'
    where = ""
    texts = {}
    for i in ids:
        loc = LOCATION_BY_ID[i]
        t = placement_text(i, loc.get("biomes", []), "each variant" if many else "it", rules=True)
        texts.setdefault(t + (f'<p>Its door takes {link("item", loc["key"])}.</p>' if loc.get("key") else ""), []).append(i)
    for t, at in texts.items():
        where += (f"<h3>{esc(', '.join(at))}</h3>" if len(texts) > 1 else "") + t
    keyed = any(LOCATION_BY_ID[i].get("key") for i in ids)
    body += section("Where", where + '<p class="note">From ZoneSystem.GenerateLocationsTimeSliced'
                    + ("; the door's key from Door.Interact" if keyed else "") + ".</p>")
    body += revealed_section(ids) + points_to_section(ids)

    # a generated dungeon's location prefab is the entrance outside; a fixed interior's holds the inside too
    outside = "at the entrance" if any(LOCATION_BY_ID[i].get("dungeon") for i in ids) else ""
    rows, stages = {}, {}
    for s in SPAWNS:
        if s.get("location") not in ids or not has_page("creature", s["creature"]):
            continue
        notes = [x for x in ["inside" if s["source"] == "dungeon" else outside] if x]
        if s.get("respawning"):
            notes.append("respawns")
        if s.get("summon"):
            notes.append(summon_note(s))
        key = (s["creature"], s["source"])
        e = rows.setdefault(key, [link("creature", s["creature"]), stars(*s["levels"]) if s.get("levels") else "",
                                  "; ".join(notes), set(), {}])
        e[3].add(s["location"])
        if n := spawn_count(s):
            e[4][s["location"]] = n
        stages[key] = stage_of("creature", s["creature"])
    crows = []
    for key in sorted(rows, key=lambda k: (k[1], name_of("creature", k[0]).lower())):
        c, st, notes, at, counts = rows[key]
        if many and len(at) < len(ids):
            notes += "; only in " + ", ".join(sorted(at))
        if len(set(counts.values())) > 1 or (counts and len(counts) < len(at)):  # variants differ
            count = "<br>".join(f"{esc(i)}: {counts.get(i, '–')}" for i in sorted(at))
        else:
            count = next(iter(counts.values()), "")
        crows.append([c, st, count, notes])
    counted = any(r[2] for r in crows)
    if not counted:
        crows = [r[:2] + r[3:] for r in crows]
    body += section("Creatures", table(["Creature", STARS_TH] + (["Count"] if counted else []) + ["Notes"], crows,
                                       stages=[stages[k] for k in sorted(rows, key=lambda k: (k[1], name_of("creature", k[0]).lower()))])
                    + (COUNT_NOTE if counted else ""))

    res = []
    for src in SOURCES.values():
        at = [x for x in src.get("locations", []) if x.get("location") in ids]
        items = [i for i in source_items(src) if not ITEMS.get(i, {}).get("unobtainable")]
        if not at or not items or src["kind"] in ("trader", "fishing"):
            continue
        inside = any(x.get("dungeon") for x in at)
        out = any(not x.get("dungeon") for x in at) and outside
        where = "inside and at the entrance" if inside and out else "inside" if inside else out
        chances = {x.get("chance") for x in at if not x.get("dungeon")} - {None}
        if chances and not inside:
            where += chance_tag(max(chances)) if dungeon else f"{num(max(chances))}%"
        res.append((src["kind"] != "container", source_stage(src), source_name(src).lower(),
                    [esc(source_name(src)), esc(src["kind"]), where, " ".join(given_link(i) for i in items)]))
    res.sort(key=lambda r: r[:3])
    res = list({json.dumps(r[3]): r for r in reversed(res)}.values())[::-1]  # same-looking copies (Skeletal Remains)
    head = ["Source", "Kind", "Where" if dungeon else "Chance", "Gives"]
    if not any(r[3][2] for r in res):  # a fixed interior or always there: no inside / entrance split, no chance
        head, res = head[:2] + head[3:], [r[:3] + (r[3][:2] + r[3][3:],) for r in res]
    chance_note_ = ('<p class="note">Chance: the share of copies of the location that have it (RandomSpawn).</p>'
                    if not dungeon and "Chance" in head else "")
    body += section("Resources", table(head, [r[3] for r in res], "cost", stages=[r[1] for r in res]) + chance_note_)

    prows, pstages = {}, {}
    for pc in PIECES.values():
        at = [x for x in pc.get("locations", []) if x.get("location") in ids]
        if not at or not has_page("piece", pc["id"]):
            continue
        inside = any(x.get("dungeon") for x in at)
        out = any(not x.get("dungeon") for x in at) and outside
        where = "inside and at the entrance" if inside and out else "inside" if inside else out
        chances = {x.get("chance") for x in at if not x.get("dungeon")} - {None}
        if chances and not inside:
            where += chance_tag(max(chances)) if dungeon else f"{num(max(chances))}%"
        prows[pc["id"]] = [link("piece", pc["id"]), where]
        pstages[pc["id"]] = stage_of("piece", pc["id"])
    order = sorted(prows, key=lambda i: name_of("piece", i).lower())
    phead = ["Piece", "Where" if dungeon else "Chance"]
    if not any(prows[i][1] for i in order):
        phead, prows = phead[:1], {i: r[:1] for i, r in prows.items()}
    body += section("Pieces", table(phead, [prows[i] for i in order], "cost", stages=[pstages[i] for i in order]))

    groups = {}
    for i in ids:
        if d := LOCATION_BY_ID[i].get("dungeon"):
            groups.setdefault(json.dumps(d, sort_keys=True), []).append(i)
    rooms = ""
    for key, at in groups.items():
        if len(groups) > 1:
            rooms += f"<h3>{esc(', '.join(at))}</h3>"
        rooms += dungeon_rooms(json.loads(key))
    if not groups and dungeon:
        rooms = "<p>A fixed interior: the same in every copy, no generated rooms.</p>"
    body += section("Rooms", rooms)
    if dungeon:
        page(dungeon_href(name), name, body, '<a href="dungeons/index.html">Dungeons</a>',
             kind="dungeon", desc=seo_location(name, ids, True))
    else:
        page(place_href(name), name, body, '<a href="locations/index.html">Locations</a>',
             kind="location", desc=seo_location(name, ids, False))


def locations_index() -> None:
    """Every location with a page, under the earliest biome it is placed in; dungeons marked."""
    groups = defaultdict(list)
    for n, ids, d in [(n, ids, True) for n, ids in DUNGEONS.items()] + [(n, ids, False) for n, ids in PLACES.items()]:
        first = min((b for i in ids for b in LOCATION_BIOMES.get(i, [])), key=biome_stage, default="")
        groups[first].append((n, ids, d))
    out = ""
    for b in sorted(groups, key=lambda b: (biome_stage(b) if b else len(STAGES), b == "Ocean", b)):
        rows = sorted(groups[b], key=lambda r: r[0].lower())
        st = biome_stage(b) if b else 0
        thumbs, plain = [], []
        for n, ids, d in rows:
            to = dungeon_href(n) if d else place_href(n)
            tag = " · ".join(x for x in ["dungeon" if d else "", plural(len(ids), "variant") if len(ids) > 1 else ""] if x)
            if r := next((i for i in ids if i in HAVE_RENDERS), None):
                label = esc(n) + (f' <span class="variant">{tag}</span>' if tag else "")
                thumbs.append(thumb(r, label, to=to))
            else:
                plain.append(f'<li><a href="{to}">{esc(n)}</a><span>{tag}</span></li>')
        out += (f'<h2{stage_attr(st)}>{biome_link(b) if b else "Elsewhere"}</h2>'
                + (f'<div class="places"{stage_attr(st)}>{"".join(thumbs)}</div>' if thumbs else "")
                + (f'<ul class="mechlist"{stage_attr(st)}>{"".join(plain)}</ul>' if plain else ""))
    page("locations/index.html", "Valheim locations", '<h1>Locations</h1><p class="sub">Everything world generation places, '
         'under the first biome of the progression it is found in. Dungeons also have their own '
         f'<a href="dungeons/index.html">index</a>.</p>{out}')


def dungeons_index() -> None:
    names = sorted(DUNGEONS, key=lambda n: (dungeon_stage(n), n.lower()))
    items = "".join(
        f'<li{stage_attr(dungeon_stage(n))}><a href="{dungeon_href(n)}">{esc(n)}</a><span>'
        f'{", ".join(dict.fromkeys(BIOMES.get(b, b) for i in DUNGEONS[n] for b in LOCATION_BIOMES.get(i, [])))}'
        f'{" · " + plural(len(DUNGEONS[n]), "variant") if len(DUNGEONS[n]) > 1 else ""}</span></li>' for n in names)
    page("dungeons/index.html", "Valheim dungeons", '<h1>Dungeons</h1><p class="sub">Places you go inside, in progression '
         f'order.</p><ul class="mechlist">{items}</ul>')


# --- pieces ---------------------------------------------------------------------------------

def loot_table(t: dict) -> str:
    """A Container's default items (DropTable.GetDropListItems): a number of weighted picks, each a stack."""
    total = sum(d.get("weight", 1) for d in t["items"]) or 1
    lo, hi = t.get("min", 1), t.get("max", 1)
    picks = f'{rng(lo, hi)} pick{"" if lo == hi == 1 else "s"}' + (", no item twice" if t.get("oneOfEach") else "")
    if t.get("chance", 1) < 1:
        picks += f", filled {pct(t['chance'])} of the time"
    rows = [[link("item", d["item"]), rng(max(1, d.get("min", 1)), d.get("max", 1)), pct(d.get("weight", 1) / total)]
            for d in t["items"]]
    return f'<p class="note">{esc(picks)}; each pick:</p>' + table(["Item", "Stack", "Odds"], rows)


def piece_page(p: dict) -> None:
    sub = " · ".join(esc(t) for t in p.get("tags", [])) or ("Found in the world" if world_piece(p) else "")
    world = world_piece(p)
    facts = [("Built with", " ".join(link("item", t) for t in p.get("tools", []))),
             ("Requires", link("piece", p["station"]) + " nearby" if p.get("station") and not world else None),
             ("Extends", link("piece", p["extends"]) if p.get("extends") else None),
             ("Comfort", f'{num(p["comfort"]["value"])} ({esc(p["comfort"].get("group", "none"))})'
              if p.get("comfort") else None),
             ("Health", num(p["health"]) if p.get("health") else None),
             ("Material", esc(p["material"]) if p.get("material") else None),
             ("Only in", esc(p["onlyInBiome"]) if p.get("onlyInBiome") else None)]
    cs = p.get("craftingStation")
    if cs:
        facts += [("Needs roof", "yes" if cs.get("requiresRoof") else None)]
    body = header(p, "piece", sub, p.get("description")) + kv(facts)
    body += section("Areas", areas_table(p))
    if p.get("season"):
        body += f"<p class=note>{season_note(p)}</p>"
    if world:  # nobody builds it: what it holds and what breaking it gives instead of a cost
        body += section("Contains", loot_table(p["contains"]) if p.get("contains") else "")
        body += section("Breaks into", reflist(link("item", i, n) for i, n in breaks_into(p)) +
                        '<p class="note">A third of its cost, at least 1, like any piece a player didn\'t place.</p>'
                        if breaks_into(p) else "")
    else:
        body += section("Cost", reflist(link("item", r["item"], r["amount"]) for r in p.get("resources", [])))
        body += section("Also in the world", reflist(link("piece", w) for w in world_copies[p["id"]]))
        body += section("Requirements", requirements_tree("piece", p["id"]))
    body += section("Resistances", modifiers_table(p.get("damageModifiers")))
    body += staged_section("Upgrades", [("piece", e["id"], link("piece", e["id"])) for e in extensions[p["id"]]])

    by_level = defaultdict(list)
    for r in crafted_at[p["id"]]:
        if r.get("item") and has_page("item", r["item"]):
            by_level[max(1, r.get("stationLevel", 1))].append(("item", r["item"], link("item", r["item"])))
    crafts = "".join(f"<h3{entries_stage(v)}>Level {lvl}</h3>"
                     f"{staged_list(sorted(v, key=lambda x: re.sub('<[^>]+>', '', x[2])))}"
                     for lvl, v in sorted(by_level.items()))
    if crafts:
        body += f'<section{entries_stage(x for v in by_level.values() for x in v)}><h2>Crafts</h2>{crafts}</section>'
    conv = [[link("item", c["from"]), link("item", c["to"], c["amount"]), duration(c["time"]),
             link("item", c["fuel"]) if c.get("fuel") else ""] for c in process_at[p["id"]]]
    body += section("Converts", table(["Input", "Output", "Time", "Fuel"], conv))
    pr = p.get("produces")
    if pr:
        rows = [("Produces", link("item", pr["item"])), ("Rate", f'one per {duration(pr["secPerUnit"])}, holds up to {num(pr["max"])}'),
                ("Works in", ", ".join(biome_link(b) for b in pr.get("biomes", []))),
                ("Needs", esc(pretty_id(pr["connectsTo"]["id"])) + " (" + ", ".join(
                    biome_link(b) for b in pr["connectsTo"].get("biomes", [])) + ")"
                 if pr.get("connectsTo") else None)]
        body += section("Produces", kv(rows))
    body += section("Growing", growing(p["plant"])) if p.get("plant") else ""
    made = [[esc(source_name(s)), ", ".join(link("item", x) for x in source_items(s))]
            for s in sorted(made_by_piece[p["id"]], key=source_name)]
    if made:
        lu = p.get("lures")
        body += section("Lures" if lu else "Grows into", table(["What", "Gives"], made)
                        + (f'<p class="note">{esc(lure_text(lu)[0].upper())}{lure_text(lu)[1:]}.</p>' if lu else ""))
    body += staged_section("Enables building", [("piece", b["id"], link("piece", b["id"])) for b in built_at[p["id"]]])
    if world:
        body += section("Found in", f'<div>{source_places({"kind": "world", "locations": p["locations"]})}</div>')
    page(href("piece", p["id"]), name_of("piece", p["id"]), body, '<a href="pieces/index.html">Pieces</a>',
         kind=piece_kind(p), desc=seo_piece(p))


AREA_TEXT = {  # normalize.areas kind -> (label, what it does); the player-base mechanics page has the code refs
    "playerBase": ("Player base", "no world or location spawns inside (nests still spawn); counts toward raids from 20 m outside it"),
    "build": ("Build range", "pieces that need this station can be built"),
    "ward": ("Ward", "while on, only permitted players build, dig, and open doors, chests, portals and other devices"),
    "shield": ("Shield dome", "while fuelled, stops projectiles fired from outside"),
    "noMonsters": ("Monsters keep out", "untamed creatures won't chase targets inside it, or come within 7.5 m of it"),
    "mist": ("Mist clearing", "clears the Mistlands mist"),
    "heat": ("Warmth", "near a fire: warmth and resting; beds and eggs need one"),
    "fire": ("Fire", "creatures afraid of fire won't walk into it"),
    "burning": ("Flames", "a cooking station above it cooks"),
    "cozy": ("Cozy", "keeps you from getting cold"),
    "spacing": ("Spacing", "no other copy within it"),
    "teleport": ("Teleport", "teleport area"),
    "private": ("Private", "private property"),
}


def area_rows(p: dict) -> list[tuple[str, float, str, str]]:
    """(kind, radius, radius text, effect) for a piece's PlayerBase area and its other areas (normalize.areas)."""
    rows = []
    if pb := p.get("playerBase"):
        r = f'{num(pb["radius"])} m' + (f' (column {num(pb["height"])} m tall)' if pb.get("height") else "")
        cond = [c for c in ("only once a player builds it" if pb.get("builtOnly") else None,
                            {"fuel": "while it has fuel", "lit": "while lit"}.get(pb.get("when"))) if c]
        rows.append(("playerBase", pb["radius"], r,
                     AREA_TEXT["playerBase"][1] + (" (" + ", ".join(cond) + ")" if cond else "")))
    for a in p.get("areas") or []:
        label, what = AREA_TEXT.get(a["kind"], (a["kind"], ""))
        r = f'{num(a["radius"])} m' + (f' + {num(a["perExtension"])} m per extension' if a.get("perExtension") else "")
        if a.get("also"):
            what += "; " + "; ".join(AREA_TEXT[k][1] for k in a["also"] if k in AREA_TEXT)
        rows.append((a["kind"], a["radius"], r, what))
    return rows


def areas_table(p: dict) -> str:
    rows = area_rows(p)
    if not rows:
        return ""
    return table(["Area", "Radius", "Effect"], [[esc(AREA_TEXT.get(k, (k,))[0]), r, esc(w)] for k, _, r, w in rows]) + \
        f'<p class="note">Radii from the piece\'s centre. See {mech_link("player-base", "Player base")}.</p>'


def growing(pl: dict) -> str:
    """A sapling's needs (normalize.plant) and, for a vine, how it spreads (normalize.vine, mechanics.vine_growth)."""
    needs = (["cultivated ground"] if pl.get("cultivated") else []) + ["open sky"]
    needs += [f'no other plant within {num(pl["space"])} m'] if pl.get("space") else []
    needs += [f'no vine within {num(pl["vineSpace"])} m'] if pl.get("vineSpace") else []
    needs += [f'a building piece within {num(pl["attach"])} m to cling to'] if pl.get("attach") else []
    shield = ("; " + " and ".join(biome_link(b) for b in pl["shieldIn"]) + " only inside a " +
              link("piece", "piece_shieldgenerator") + " dome") if pl.get("shieldIn") else ""
    lo, hi = pl["time"]
    span = (f"{num(round(lo / 60))}–{num(round(hi / 60))} min" if lo >= 600 else f"{num(lo)}–{num(hi)} s") \
        if hi > lo else duration(lo)
    out = kv([("Grows in", ", ".join(biome_link(b) for b in pl.get("biomes", [])) + shield),
              ("Needs", esc(", ".join(needs))),
              ("Time", span
               + (", dies if a need isn't met" if pl.get("dies") else ", waits while a need isn't met"))])
    if not (v := pl.get("vine")):
        return out
    heights = range(5)
    rows = []
    for nb in (1, 2, 3):
        g = [mechanics.vine_growth(v, nb, h) for h in heights]
        rows.append([f"{nb}+" if nb == 3 else str(nb), duration(g[0]["interval"]),
                     *(pct(x["grow"]) if x["grow"] > 0 else "never" for x in g)])
    dirs = ", ".join(v.get("directions", []))
    out += "<h3>Spreading</h3>" + kv([
        ("Segment", f'{num(v["size"])} m, {num(v["health"])} health' if v.get("health") else f'{num(v["size"])} m'),
        ("Grows", f'{esc(dirs)}; sideways up to {num(v.get("width", 0))} + {num(v.get("widthPerHeight", 0))} × height '
                  f'segments from the first ({pct(v.get("ignoreLimits", 0))} of tries ignore it)'),
        ("Support", f'{pct(v.get("support", 0))} of a new segment must touch a piece or rock; a segment with nothing '
                    "behind it falls off within 7 s"),
        ("Berries", "never" if not v.get("berries") else
         f'on segments with at least 2 vine neighbours and fewer than {num(v["berries"])} berried vines around them')])
    out += table(["Neighbours", "Tries every", *(f"Height {h}" for h in heights)], rows)
    out += ('<p class="note">Chance that one try grows a new segment in a given direction, by the segment\'s vine '
            "neighbours and its height in segments above the first. Each try checks a direction with "
            f'{pct(v.get("tryChance", 0))} − {pct(-v.get("tryChancePerBranch", 0))} per neighbour past the first, then '
            f'stops instead with {pct(v["closeChance"]) + " + " if v.get("closeChance") else ""}'
            f'{pct(v.get("closeChancePerBranch", 0))} per '
            f'neighbour past the first + {pct(v.get("closeChancePerHeight", 0))} per height (at most '
            f'{pct(v.get("maxCloseChance", 0))}). Time spent unloaded is caught up. '
            "Vine.UpdateGrow, CheckGrow.</p>")
    return out


# --- status effects -------------------------------------------------------------------------

def effect_value(k: str, v) -> str:
    if isinstance(v, dict):
        return modifiers_table(v) if all(isinstance(x, str) for x in v.values()) else esc(json.dumps(v))
    if isinstance(v, list):
        return esc(", ".join(map(str, v)))
    if isinstance(v, (int, float)) and not isinstance(v, bool) and k.endswith("Multiplier"):
        return f"×{num(v)}"
    return esc(num(v)) if not isinstance(v, str) else esc(words(v))


def effect_page(e: dict) -> None:
    facts = [("Duration", duration(e["duration"]) if e.get("duration") else None),
             ("Cooldown", duration(e["cooldown"]) if e.get("cooldown") else None),
             ("Category", esc(e["category"]) if e.get("category") else None),
             ("Group", f'<a href="effects/index.html#{(g := effect_group(e))}">{esc(EFFECT_GROUPS[g])}</a>')]
    body = header(e, "effect", esc(e["type"]), e.get("tooltip")) + kv(facts)
    body += section("Stats", kv((words(k), effect_value(k, v)) for k, v in (e.get("stats") or {}).items()))
    body += section("From", reflist(f'{link(k, x)} <span class=note>{esc(how)}</span>'
                                    for k, x, how in effect_users[e["id"]]))
    page(href("effect", e["id"]), name_of("effect", e["id"]), body, '<a href="effects/index.html">Status effects</a>',
         kind="status effect", desc=seo_effect(e))


# --- mechanics pages ------------------------------------------------------------------------
# Hand-written Markdown in site/mechanics/*.md (format and directives: scripts/mechanics.py). Generated tables are
# embedded with {{directives}} that read data/, so values never go stale; the prose and formulas are the part that
# was verified against the decompiled game code.

MECH_PAGES: list[dict] = []  # {id, title, summary}, alphabetical, filled by mechanics_pages(), used by the index and search


def mech_resolve(scheme: str, id_: str):
    if scheme == "mechanic":
        return f"mechanics/{id_}.html" if (MECH_SRC / f"{id_}.md").is_file() else None
    id_ = MERGED[scheme].get(id_, id_)
    return href(scheme, id_) if has_page(scheme, id_) else None


def block_shields() -> str:
    """Every shield with its block stats and the block power it gives at skill 0 and 100 (parry in the last column)."""
    rows = []
    for i in sorted((x for x in ITEMS.values() if x["type"] == "Shield" and has_page("item", x["id"])),
                    key=lambda x: (x.get("block", 0), x["id"])):
        base, per, q = i.get("block", 0), i.get("blockPerLevel", 0), i.get("maxQuality", 1)
        parry = i.get("parryBonus", 0)
        p = parry if parry > 1 else 1
        rows.append([link("item", i["id"]), num(base), num(per), f"×{num(parry)}" if parry > 1 else "none",
                     num(mechanics.block_power(base, per, 1, 0)), num(mechanics.block_power(base, per, 1, 100)),
                     num(mechanics.block_power(base, per, q, 100)),
                     num(mechanics.block_power(base, per, q, 100, p)) if parry > 1 else "–"])
    return table(["Shield", "Block", "Per level", "Parry bonus", "Power, q1 skill 0", "q1 skill 100",
                  "max quality, skill 100", "…parried"], rows, "num")


def block_resist_creatures() -> str:
    """Creatures with Immune, Very resistant or Very weak damage types (Ignore, which every creature has for chop and
    pickaxe, is left out, as on creature pages)."""
    cols = [("Immune", "Immune"), ("VeryResistant", "Very resistant"), ("VeryWeak", "Very weak")]
    rows = []
    for c in sorted(CREATURES.values(), key=lambda x: name_of("creature", x["id"]).lower()):
        if not has_page("creature", c["id"]):
            continue
        mods = c.get("damageModifiers") or {}
        cells = [esc(", ".join(k for k, v in mods.items() if v == key)) for key, _ in cols]
        if any(cells):
            rows.append([link("creature", c["id"])] + cells)
    return table(["Creature"] + [label for _, label in cols], rows)


def block_weak_spots() -> str:
    """Creatures' weak spots (Character.m_weakSpots) and the levels in which each differs from the body's."""
    rows = []
    for c in sorted(CREATURES.values(), key=lambda x: name_of("creature", x["id"]).lower()):
        if not has_page("creature", c["id"]):
            continue
        body = c.get("damageModifiers") or {}
        for w in c.get("weakSpots", []):
            spot = w.get("damageModifiers") or {}
            diff = [f'{k} {words(spot.get(k, "Normal")).lower()} (body {words(body.get(k, "Normal")).lower()})'
                    for k in mechanics.DAMAGE_TYPES[1:] if k not in mechanics.TOOL_DAMAGE and spot.get(k, "Normal") != body.get(k, "Normal")]
            n = w.get("count", 1)
            rows.append([link("creature", c["id"]), esc(w["name"]) + (f" (×{n})" if n > 1 else ""), esc(", ".join(diff))])
    return table(["Creature", "Weak spot", "Differs from the body"], rows)


def block_resist_gear() -> str:
    rows = [[link("item", i["id"]), modifiers_table(i["damageModifiers"])]
            for i in sorted(ITEMS.values(), key=lambda x: name_of("item", x["id"]).lower())
            if i.get("damageModifiers") and has_page("item", i["id"])]
    return table(["Item", "Damage modifiers"], rows)


# --- Frost -----------------------------------------------------------------------------------

FROST = (EFFECTS.get("Frost") or {}).get("stats", {})  # SE_Frost
FROST_MULT = {m["m_modifier"]: m.get("m_multiplier", 0) for m in FROST.get("frostSlowMultipliers", [])}
FROST_MIN = FROST.get("minSpeedFactor", mechanics.FROST_MIN_SPEED)
FROST_REF_HEALTH = 1000  # the example target for the weapons table


def deals_frost(i: dict) -> bool:
    return bool((i.get("damages") or {}).get("frost") or (i.get("damagesPerLevel") or {}).get("frost"))


def block_frost_weapons() -> str:
    """Items that deal frost (base or per level), earliest stage first; slow on an example target at quality 1."""
    items = sorted((i for i in ITEMS.values() if deals_frost(i) and has_page("item", i["id"])),
                   key=lambda i: (stage_of("item", i["id"]), -(i.get("damages") or {}).get("frost", 0),
                                  name_of("item", i["id"]).lower()))
    t = FROST.get("freezeTimeEnemy", 10)
    rows = []
    for i in items:
        d, per = i.get("damages") or {}, i.get("damagesPerLevel") or {}
        other = ", ".join(f"{num(v)} {k}" for k, v in d.items() if k != "frost" and v)
        rows.append([link("item", i["id"]), esc(words(i["skill"])) if i.get("skill") not in (None, "None") else "",
                     num(d.get("frost", 0)), f'+{num(per["frost"])}' if per.get("frost") else "", esc(other),
                     num(round(mechanics.frost_duration(d.get("frost", 0), FROST_REF_HEALTH, t), 1))])
    return table(["Item", "Skill", "Frost", "Per level", "Other damage", f"Slow, {FROST_REF_HEALTH:,} hp (s)"],
                 rows, "num")


def frost_creatures(mods) -> list[dict]:
    return sorted((c for c in CREATURES.values() if has_page("creature", c["id"])
                   and (c.get("damageModifiers") or {}).get("frost") in mods),
                  key=lambda c: (stage_of("creature", c["id"]), name_of("creature", c["id"]).lower()))


def block_frost_weak() -> str:
    """Creatures weak to frost: more damage, a deeper slow, and a longer one per hit (their health)."""
    t = FROST.get("freezeTimeEnemy", 10)
    rows = []
    for c in frost_creatures(("SlightlyWeak", "Weak", "VeryWeak")):
        m = c["damageModifiers"]["frost"]
        rows.append([link("creature", c["id"]), esc(words(m)), f'×{num(mechanics.MODIFIER_MULTIPLIER[m])}',
                     pct(mechanics.frost_speed(0, m, FROST_MULT, FROST_MIN)), num(c.get("health", 0)),
                     num(round(mechanics.frost_duration(100 * mechanics.MODIFIER_MULTIPLIER[m], c.get("health", 0), t), 1))])
    return table(["Creature", "Frost", "Damage", "Slowed to", "Health", "Slow per 100 frost (s)"], rows, "num")


def block_frost_resistant() -> str:
    """Creatures that resist frost: never slowed (SE_Frost.ModifySpeed); immune ones don't get the effect at all."""
    rows = [[link("creature", c["id"]), esc(words(c["damageModifiers"]["frost"])),
             f'×{num(mechanics.MODIFIER_MULTIPLIER[c["damageModifiers"]["frost"]])}']
            for c in frost_creatures(mechanics.FROST_NO_SLOW)]
    return table(["Creature", "Frost", "Damage"], rows, "num")


def regen_full(c: dict) -> str:
    """How long a creature takes to regenerate from 0 to full health: m_regenAllHPTime."""
    t = c.get("regenTime") or mechanics.REGEN_TIME
    return ("never" if t > 1e9 else f"{num(round(t / 3600, 1))} h" if t >= 3600
            else f"{num(round(t / 60, 1))} min" if t >= 60 else f"{num(t)} s")


def regen_rows(cs: list[dict], sleeps: bool) -> list[list[str]]:
    day = PLAYER.get("dayLength", 0)
    rows = []
    for c in sorted(cs, key=lambda c: (stage_of("creature", c["id"]), c["health"], c["id"])):
        rate = mechanics.regen_rate(c["health"], c.get("regenTime"))
        row = [link("creature", c["id"]), num(c["health"]), num(round(rate, 2)), regen_full(c)]
        if sleeps:
            row += [num(round(mechanics.regen_over(c["health"], mechanics.sleep_skip(b, day), c.get("regenTime"))))
                    for b in (mechanics.AFTERNOON, mechanics.DUSK)]
        rows.append(row)
    return rows


def block_regen_bosses() -> str:
    """Bosses and their phases: health regained per second, and over the longest and a dusk-to-morning sleep."""
    cs = [c for c in CREATURES.values() if c.get("boss") and has_page("creature", c["id"])]
    return table(["Boss", "Health", "Per second", "Full again in", "Sleep from afternoon", "Sleep from dusk"],
                 regen_rows(cs, True), "num")


def block_regen_other() -> str:
    """Creatures that aren't bosses whose m_regenAllHPTime isn't the code default."""
    cs = [c for c in CREATURES.values() if c.get("regenTime") and not c.get("boss") and has_page("creature", c["id"])]
    return table(["Creature", "Health", "Per second", "Full again in"], regen_rows(cs, False), "num")


def block_sleep_skip() -> str:
    """World time a sleep skips, by bedtime (EnvMan.SkipToMorning), and the share of health that is regenerated."""
    day = PLAYER.get("dayLength", 0)
    rows = [[label, f"{num(round(mechanics.sleep_skip(b, day)))} s",
             pct(mechanics.regen_over(1, mechanics.sleep_skip(b, day)))]
            for label, b in (("Afternoon (earliest)", mechanics.AFTERNOON), ("Dusk", mechanics.DUSK),
                             ("Midnight", 0.0))]
    return table(["Bedtime", "World time skipped", "Health regenerated"], rows, "num")


def block_player_scaling() -> str:
    """Damage a creature takes and deals per player count (Game.GetDifficultyDamageScaleEnemy/Player)."""
    mp = PLAYER["multiplayer"]
    rows = [[num(n), f"×{num(round(mechanics.damage_taken_scale(n, mp), 3))}",
             f"×{num(round(1 / mechanics.damage_taken_scale(n, mp), 2))}",
             pct(1 / mechanics.damage_taken_scale(n, mp) / n),
             f"×{num(round(mechanics.damage_dealt_scale(n, mp), 2))}"]
            for n in range(1, mp["maxPlayers"] + 1)]
    return table(["Players in range", "Damage creatures take", "Effective health", "Each player's share",
                  "Damage creatures deal"], rows, "num")


def block_boss_scaling() -> str:
    """Bosses' effective health (health / damage taken scale) per player count."""
    mp = PLAYER["multiplayer"]
    cs = sorted((c for c in CREATURES.values() if c.get("boss") and has_page("creature", c["id"])),
                key=lambda c: (stage_of("creature", c["id"]), c["health"], c["id"]))
    ns = range(1, mp["maxPlayers"] + 1)
    rows = [[link("creature", c["id"])] + [num(round(c["health"] / mechanics.damage_taken_scale(n, mp))) for n in ns]
            for c in cs]
    return table(["Boss"] + [f"{n} player{'s' if n > 1 else ''}" for n in ns], rows, "num")


def block_star_spawns() -> str:
    """The highest star count each creature can spawn with, from its spawn entries (spawn data holds levels)."""
    top = {}
    for s in SPAWNS:
        if s.get("levels") and has_page("creature", MERGED["creature"].get(s["creature"], s["creature"])):
            cid = MERGED["creature"].get(s["creature"], s["creature"])
            top[cid] = max(top.get(cid, 0), s["levels"][1] - 1)
    by = defaultdict(list)
    for cid, n in top.items():
        if n >= 1:
            by[n].append(cid)
    out = ""
    for n in sorted(by):
        names = reflist(link("creature", c) for c in sorted(by[n], key=lambda x: name_of("creature", x).lower()))
        body = (f"<summary>Up to {n} star{'s' if n > 1 else ''}: {len(by[n])} "
                f"creature{'s' if len(by[n]) > 1 else ''}</summary>{names}")
        out += f"<details{'' if len(by[n]) > 20 else ' open'}>{body}</details>"
    return out


def block_star_odds() -> str:
    """Star odds for the spawn ranges that occur in the data (levels min-max) at the default 10% and SpawnArea's 15%."""
    ranges = sorted({tuple(x["levels"]) for x in SPAWNS if x.get("levels") and x["levels"][1] > 1 and x["levels"][0] >= 1})
    rows = []
    for lo, hi in ranges:
        for chance in (10, 15) if hi > lo else (10,):  # a fixed level doesn't depend on the chance
            dist = mechanics.level_distribution(chance, lo, hi)
            rows.append([f"{stars(lo, hi)} stars", f"{chance}%" if hi > lo else "–"] +
                        [pct(dist[lv]) if lv in dist else "–" for lv in range(1, 6)])
    return table(["Spawn range", "Chance per star"] + [f"{n} stars" if n != 1 else "1 star" for n in range(0, 5)], rows, "num")


def block_level_distance() -> str:
    """World and raid spawn entries that level up only beyond a distance from the world centre (SpawnSystem.Spawn),
    and entries with their own level-up chance (SpawnSystem.GetLevelUpChance)."""
    found = {}
    for s in SPAWNS:
        if (s["source"] in ("world", "raid") and (s.get("levelUpDistance") or s.get("levelUpChance"))
                and s.get("levels") and s["levels"][1] > s["levels"][0]):  # a fixed level never rolls
            cid = MERGED["creature"].get(s["creature"], s["creature"])
            if has_page("creature", cid):
                found[(name_of("creature", cid).lower(), cid, stars(*s["levels"]), s.get("levelUpChance", 10),
                       s.get("levelUpDistance", 0))] = True
    rows = [[link("creature", cid), st, f"{num(ch)}%", f"{num(d)} m" if d else "–"]
            for _, cid, st, ch, d in sorted(found)]
    return table(["Creature", "Stars", "Chance per star", "Only beyond"], rows, "num")


def block_guaranteed_stars() -> str:
    """Spawn entries whose minimum level is above 1: always starred. One row per creature, source kind and star range."""
    found: dict[tuple, list[str]] = {}
    for s in SPAWNS:
        if s.get("levels") and s["levels"][0] > 1:
            cid = MERGED["creature"].get(s["creature"], s["creature"])
            if not has_page("creature", cid):
                continue
            where = {"raid": pretty_id(s.get("event", "")), "world": ", ".join(BIOMES.get(b, words(b)) for b in s.get("biomes", []))
                     }.get(s["source"], pretty_id(s.get("location", "")))
            found.setdefault((name_of("creature", cid).lower(), cid, s["source"], stars(*s["levels"])), []).append(where)
    rows = []
    for (_, cid, source, st), wheres in sorted(found.items()):
        wheres = list(dict.fromkeys(wheres))
        text = ", ".join(wheres[:3]) + (f" and {len(wheres) - 3} more" if len(wheres) > 3 else "")
        rows.append([link("creature", cid), esc(source), esc(text), st])
    return table(["Creature", "Source", "Where", "Stars"], rows)


def block_pseudo_drops() -> str:
    """Drops whose base chance is 0.3 or less, the ones that use the pseudo-random countdown for an unstarred kill."""
    by = defaultdict(list)
    for c in CREATURES.values():
        if not has_page("creature", c["id"]):
            continue
        for d in c.get("drops", []):
            if d.get("chance", 1) <= 0.3:
                by[d["item"]].append((c["id"], d["chance"]))
    rows = [[link("item", item), " ".join(f'<span{stage_attr(stage_of("creature", c))}>{link("creature", c)}<span class="qty">{pct(p)}</span></span>'
                                           for c, p in sorted(v))]
            for item, v in sorted(by.items(), key=lambda kv: name_of("item", kv[0]).lower())]
    n = sum(len(v) for v in by.values())
    return f"<details><summary>{n} drops of {len(rows)} items have a base chance of 30% or less</summary>" + \
        table(["Item", "Creatures and chance"], rows) + "</details>" if rows else ""


def block_pseudo_table() -> str:
    rows = [[pct(p), str(mechanics.pseudo_gap_max(p)), pct(mechanics.pseudo_rate(p))] for p in (0.05, 0.1, 0.25, 0.3)]
    return table(["Base chance", "Most kills between drops", "Long-run drops per kill"], rows, "num")


def block_drops_example() -> str:
    """The Troll's drop list at 0, 1 and 2 stars, computed with the rules on the Drops page from data/."""
    c = CREATURES.get("Troll")
    if not c or not c.get("drops"):
        return ""
    rows = []
    for d in c["drops"]:
        cells = []
        for st in range(3):
            n = mechanics.star_multipliers(st)["drops"] if d.get("levelMultiplier") else 1
            p = min(1.0, d.get("chance", 1) * n)
            pseudo = d.get("chance", 1) * n <= 0.3
            lo, hi = d.get("min", 1), d.get("max", 1)
            k = 1 if d.get("levelChanceOnly") else n
            amt = rng(lo * k, (hi - 1 if hi > lo else hi) * k)
            cells.append(f"{amt} at {pct(p)}" + (" (pseudo-random)" if pseudo else ""))
        rows.append([link("item", d["item"])] + cells)
    return table(["Item", "0 stars", "1 star", "2 stars"], rows)


def block_upgrade_costs() -> str:
    rows = [[str(q), "base amount" if q == 1 else f"{num(mechanics.upgrade_cost_multiplier(q))} × per level",
             f"{num(mechanics.upgrade_cost_multiplier(q))}" if q > 1 else "–", f"+{q - 1}"] for q in range(1, 7)]
    return table(["Quality", "Cost of a resource", "Multiplier", "Station level"], rows, "num")


def block_upgrade_example() -> str:
    item = next((ITEMS[x] for x in ("SwordIron",) if x in ITEMS), None)
    rec = next((r for r in RECIPES if item and r.get("item") == item["id"]), None)
    if not rec:
        return ""
    cols = [(r, max(1, rec.get("stationLevel", 1))) for r in rec["resources"] if not r.get("upgrader")]
    q_max = item.get("maxQuality", 1)
    rows = [[str(q), str(cols[0][1] + q - 1)] + [num(req_amount(r, q)) for r, _ in cols] for q in range(1, q_max + 1)]
    head = ["Quality", "Station level"] + [esc(name_of("item", r["item"])) for r, _ in cols]
    return (f'<p>Example, {link("item", item["id"])} (from the recipe in data/): each resource column is '
            f'<code>amount</code> then <code>perLevel</code> times the multiplier.</p>' + table(head, rows, "num"))


def block_trinkets() -> str:
    """Every item with an adrenaline bar: what it adds to max adrenaline, the effect it fires when full, how long that
    lasts, and how long a full bar takes to drain from just below full (delay not included)."""
    adr = PLAYER["adrenaline"]
    rows = []
    for i in sorted((x for x in ITEMS.values() if x.get("adrenaline") and has_page("item", x["id"])),
                    key=lambda x: (x["adrenaline"].get("max", 0), x["id"])):
        a = i["adrenaline"]
        e = EFFECTS.get(a.get("effect")) or {}
        mx = a.get("max", 0)
        drain = mechanics.adrenaline_drain_time(mx, mx, adr["degen"]) if mx and adr.get("degen") else 0
        rows.append([link("item", i["id"]), num(mx), link("effect", e["id"]) if e else "—",
                     duration(e["duration"]) if e.get("duration") else "—", duration(round(drain)) if drain else "—"])
    return table(["Trinket", "Max adrenaline", "When full", "Lasts", "Full bar drains in"], rows, "num")


def block_adrenaline_attacks() -> str:
    """Player weapons whose attacks give other than the default 1 adrenaline per hit, or give adrenaline on use."""
    rows = []
    for i in sorted((x for x in ITEMS.values() if x["type"] in WEAPONS and has_page("item", x["id"])),
                    key=lambda x: name_of("item", x["id"]).lower()):
        for label, a in (("primary", i.get("attack")), ("secondary", i.get("secondaryAttack"))):
            if not a:
                continue
            hit, use = a.get("adrenaline", 0), a.get("useAdrenaline", 0)
            ranged = a.get("type") == "Projectile"
            if use or (not ranged and hit != 1):
                rows.append([link("item", i["id"]), label, esc(words(a.get("type", ""))),
                             "projectile" if ranged else num(hit), num(use) if use else ""])
    return table(["Weapon", "Attack", "Type", "Per hit", "On use"], rows, "num")


WEAPON_CATEGORIES = {  # (skill, hands) -> heading, in page order: the item type tells one hand, two, or a torch
    ("Swords", 1): "Swords", ("Swords", 2): "Two-handed swords", ("Axes", 1): "Axes", ("Axes", 2): "Battleaxes",
    ("Clubs", 1): "Clubs and maces", ("Clubs", 2): "Sledges", ("Clubs", 0): "Torches", ("Knives", 1): "Knives",
    ("Knives", 2): "Dual knives", ("Spears", 1): "Spears", ("Polearms", 2): "Atgeirs", ("Unarmed", 2): "Fists",
    ("ElementalMagic", 2): "Elemental magic staffs", ("BloodMagic", 2): "Blood magic staffs", ("Pickaxes", 2): "Pickaxes",
    ("Farming", 2): "Farming tools", ("Bows", 2): "Bows", ("Crossbows", 2): "Crossbows", ("", 1): "Bombs and throwables",
}


def weapon_category(i: dict) -> tuple[str, int]:
    hands = 0 if i["type"] == "Torch" else 2 if i["type"] in ("TwoHandedWeapon", "TwoHandedWeaponLeft", "Bow") else 1
    return i.get("skill") or "", hands


def weapon_groups(weapons) -> list[tuple[str, str, list]]:
    """(heading, skill, items) per weapon category, in WEAPON_CATEGORIES order; unknown categories last."""
    by = defaultdict(list)
    for i in weapons:
        by[weapon_category(i)].append(i)
    order = [k for k in WEAPON_CATEGORIES if k in by] + sorted(k for k in by if k not in WEAPON_CATEGORIES)
    return [(WEAPON_CATEGORIES.get(k, words(k[0]) or "Other"), k[0], by[k]) for k in order]


def category_heading(title: str, skill: str, stage: str = "") -> str:
    sk = f' <span class="skill">{mech_link("skills", words(skill) + " skill")}</span>' if skill else ""
    return f'<h3 id="{mechanics.slug(title)}"{stage}>{esc(title)}{sk}</h3>'


def block_weapons() -> str:
    """Every player weapon with a known attack cycle, by category, lowest DPS first, in the item pages' stats format at
    quality 1 (not upgraded; tooltip damage, skill roll 1): one hit's damage (hit_damage), the primary attack's hits and seconds, then
    weapon_stats (DPS, per Stam, Secondary damage), * and † on the numbers they apply to."""
    weapons = [x for x in ITEMS.values() if x["type"] in WEAPONS and has_page("item", x["id"]) and not x.get("tamedOnly")
               and not x.get("ammoType") and any(mechanics.attack_cycle(a) for a in (x.get("attack"), x.get("secondaryAttack")))]
    out = ""
    for title, skill, items in weapon_groups(weapons):
        rows = []
        for i in items:
            a, (stats, _) = i.get("attack"), weapon_stats(i, reload_skills=(0,))
            vals = {st["label"]: num(round(st["base"], 1)) + ("*" if 1 in st["starred"] else "") + st["mark"] for st in stats}
            if not vals:  # no damage at all: left out
                continue
            cycle = mechanics.attack_cycle(a)
            dmg = i.get("damages", {})  # one hit's, every type summed less those most creatures ignore (* = spirit)
            vals["Damage"] = num(mechanics.hit_damage(dmg, IGNORED)) + ("*" if 1 in stats[0]["starred"] else "")
            if cycle:
                vals |= {"Hits": num(sum(c["hits"] for c in a["chain"]) * volleys(i, a)), "Seconds": num(round(cycle, 3))}
            dps = next((st["base"] for st in stats if st["label"] == "DPS"), -1)
            rows.append(((dps, name_of("item", i["id"]).lower()), i["id"], vals))
        if not rows:
            continue
        rows.sort(key=lambda r: r[0])  # lowest DPS first
        present = {k for r in rows for k in r[2]}
        cols = [k for k in ("Damage", "Hits", "Seconds", "DPS", "per Stam", "Secondary damage") if k in present]
        body = [[link("item", iid)] + [vals.get(k, "") for k in cols] for _, iid, vals in rows]
        st = group_stage("item", [iid for _, iid, _ in rows])
        tbl = table(["Weapon"] + [esc(k) for k in cols], body, "num weapons")
        out += category_heading(title, skill, st) + tbl.replace('<div class="tw">', f'<div class="tw"{st}>', 1)
    skipped = [t for t in IGNORED if t not in mechanics.TOOL_DAMAGE]
    note = "; ".join(f"{t} damage ({n} of {total} creatures are immune to it)" for t in skipped for n, total in [IGNORED[t]])
    return (out + (f'<p class="note">* Leaves out {note}.</p>' if skipped else "")
            + ('<p class="note">† Every projectile of a shot hitting one target.</p>'
               if any(volleys(i, i.get("attack")) > 1 for i in weapons) else ""))


def block_weapons_ranged() -> str:
    """Bows and crossbows by category, fastest first: draw or reload time and seconds per shot at skill 0 and 100.
    No DPS: it depends on the ammo."""
    ranged = [x for x in ITEMS.values() if x["type"] in WEAPONS and has_page("item", x["id"]) and x.get("ammoType")
              and ((x.get("attack") or {}).get("draw") or (x.get("attack") or {}).get("reload"))
              and mechanics.attack_cycle(x["attack"])]
    out = ""
    for title, skill, items in weapon_groups(ranged):
        rows = []
        for i in sorted(items, key=lambda x: (mechanics.attack_cycle(x["attack"], 0), name_of("item", x["id"]).lower())):
            a = i["attack"]
            rows.append([link("item", i["id"]), "draw" if a.get("draw") else "reload", num(a.get("draw") or a.get("reload")),
                         num(round(mechanics.attack_cycle(a, 0), 2)), num(round(mechanics.attack_cycle(a, 100), 2))])
        out += category_heading(title, skill, group_stage("item", [i["id"] for i in items])) + table(
            ["Weapon", "Wait", "Seconds", "Per shot (skill 0)", "Per shot (skill 100)"], rows, "num")
    return out


def block_adrenaline_blockers() -> str:
    """Shields and weapons whose block or parry adrenaline differs from the ItemDrop defaults (2 and 5)."""
    rows = []
    for i in sorted((x for x in ITEMS.values() if x["type"] in WEAPONS | {"Shield"} and has_page("item", x["id"])),
                    key=lambda x: name_of("item", x["id"]).lower()):
        b, pa = i.get("blockAdrenaline", 0), i.get("parryAdrenaline", 0)
        if (b, pa) != (2, 5):
            rows.append([link("item", i["id"]), num(b), num(pa)])
    return table(["Item", "Per block", "Per parry"], rows, "num")


def block_adrenaline_sources() -> str:
    """What adds or removes adrenaline. Player values from data/player.json; the guardian power's 10 is a code constant
    (Player.m_adrenalineGuardianPower, not serialized)."""
    adr = PLAYER["adrenaline"]
    rows = [("Melee hit", "the attack's per-hit value × the creature's multiplier, for each creature hit",
             "Attack.DoMeleeAttack"),
            ("Area attack", "the attack's per-hit value × the highest multiplier among the enemies hit, once",
             "Attack.DoAreaAttack"),
            ("Projectile hit", "the projectile's value (2 by default), when it damages a creature", "Projectile.OnHit"),
            ("Attack used", "the attack's on-use value; again per burst for attacks that pay per burst",
             "Attack.OnAttackTrigger"),
            ("Block", "the blocker's per-block value, unless it is a parry; even if the block breaks", "Humanoid.BlockAttack"),
            ("Parry", "the blocker's per-parry value, if the block holds", "Humanoid.BlockAttack"),
            ("Perfect dodge", num(adr.get("perfectDodge", 0)), "Player.RPC_HitWhileDodging"),
            ("Stagger an enemy", num(adr.get("staggerEnemy", 0)) + " × the creature's multiplier", "Character.AddStaggerDamage"),
            ("Guardian power used", "10", "Player.ActivateGuardianPower"),
            ("Melee attack hits nothing", num(adr.get("attackMiss", 0)), "Attack.DoMeleeAttack"),
            ("Hit taken without blocking", num(adr.get("nonBlockDamage", 0)), "Character.RPC_Damage")]
    return table(["Event", "Adrenaline", "Method"], [[esc(a), esc(b), f"<code>{c}</code>"] for a, b, c in rows])


def block_adrenaline_effects() -> str:
    """Status effects that change adrenaline gain (SE_Stats.m_adrenalineModifier)."""
    return reflist(f'{link("effect", e["id"])} <span class=note>{"+" if v > 0 else ""}{num(round(v * 100))}% gain</span>'
                   for e in sorted(EFFECTS.values(), key=lambda x: x["id"])
                   if (v := (e.get("stats") or {}).get("adrenalineModifier")) and has_page("effect", e["id"]))


def block_stage_counts() -> str:
    """How many pages each stage has, and the boss whose defeat opens the next."""
    rows = []
    for i, st in enumerate(STAGES):
        n = {k: sum(1 for x, s in PAGE_STAGE[k].items() if s == i and has_page(k, x)) for k in ("item", "creature", "piece")}
        boss = sorted(c for c, s in PAGE_STAGE["creature"].items() if s == i and CREATURES[c].get("boss")
                      and has_page("creature", c) and (CREATURES[c].get("defeatKey") or "").startswith("defeated_"))
        rows.append([esc(STAGE_NAMES[st]), num(n["item"]), num(n["creature"]), num(n["piece"]),
                     ", ".join(link("creature", c) for c in boss)])
    return table(["Stage", "Items", "Creatures", "Pieces", "Bosses"], rows, "num")


def block_foods() -> str:
    """Every food (only Consumable items are eaten, Humanoid.UseItem; raw meat has values but is a Material): what it adds to max health, stamina and eitr, healing per 10 s and how long it lasts."""
    foods = [i for i in ITEMS.values() if i.get("food") and i["type"] == "Consumable" and has_page("item", i["id"])]
    foods.sort(key=lambda i: (stage_of("item", i["id"]), -sum(i["food"].get(k, 0) for k in ("health", "stamina", "eitr")),
                              name_of("item", i["id"]).lower()))
    rows = [[link("item", i["id"]), esc(STAGE_NAMES[STAGES[stage_of("item", i["id"])]]),
             *(num(i["food"][k]) if i["food"].get(k) else "" for k in ("health", "stamina", "eitr", "regen")),
             duration(i["food"].get("duration", 0))] for i in foods]
    return table(["Food", "Stage", "Health", "Stamina", "Eitr", "Heals / 10 s", "Lasts"], rows, "num")


def comfort_pieces() -> list[dict]:
    """Buildable pieces with comfort (world-only copies, such as Hildir's campfire, can't be placed at a base)."""
    return [p for p in PIECES.values() if p.get("comfort") and p.get("tools") and has_page("piece", p["id"])]


def block_comfort_pieces() -> str:
    """Comfort pieces by comfort group, best first: only the best of each group counts."""
    groups = defaultdict(list)
    for p in comfort_pieces():
        groups[p["comfort"].get("group")].append(p)
    rows = []
    for g in sorted(groups, key=lambda g: (g is None, g or "")):
        ps = sorted(groups[g], key=lambda p: (-p["comfort"]["value"], stage_of("piece", p["id"]), name_of("piece", p["id"]).lower()))
        rows.append([esc(words(g)) if g else "none (each counts)", num(ps[0]["comfort"]["value"]),
                     " ".join(f'<span{stage_attr(stage_of("piece", p["id"]))}>{link("piece", p["id"])}'
                              f'{" *" if p.get("season") else ""} {num(p["comfort"]["value"])}</span>' for p in ps)])
    return table(["Group", "Best", "Pieces"], rows) + '<p class="note">* seasonal: buildable only during its event.</p>'


def block_max_comfort() -> str:
    """Highest comfort level reachable with the pieces available up to each stage, and the Rested time it gives."""
    r = PLAYER["rested"]
    rows = []
    for i, st in enumerate(STAGES):
        avail = [p for p in comfort_pieces() if stage_of("piece", p["id"]) <= i]
        lvl = lambda ps: mechanics.comfort_level([(p["id"], p["comfort"]["value"], p["comfort"].get("group")) for p in ps])
        plain, seasonal = lvl([p for p in avail if not p.get("season")]), lvl(avail)
        t = mechanics.rested_time(plain, r["baseTTL"], r["ttlPerComfort"])
        rows.append([esc(STAGE_NAMES[st]), num(plain), duration(int(t)), num(seasonal) if seasonal != plain else ""])
    return table(["Up to", "Max comfort", "Rested lasts", "With seasonal pieces"], rows, "num")


def block_skills() -> str:
    """Every skill's gain step and the raises it takes to reach level 50 and 100, without and with Rested."""
    rested = 1 + (EFFECTS.get("Rested", {}).get("stats", {}).get("raiseSkillModifier") or 0)
    rows = [[esc(s["name"]), num(s["step"]), f'{mechanics.skill_raises(50, s["step"]):,}',
             f'{mechanics.skill_raises(100, s["step"]):,}', f'{mechanics.skill_raises(100, s["step"], rested):,}']
            for s in sorted(PLAYER["skills"]["list"], key=lambda s: s["name"])]
    return table(["Skill", "Gain step", "Raises to 50", "To 100", f"To 100 rested (× {num(rested)})"], rows, "num")


def block_death_penalty() -> str:
    """Skill level after repeated deaths, from 100 and from 50."""
    f = PLAYER["skills"]["deathLowerFactor"]
    rows = [[num(n), num(round(mechanics.skill_after_deaths(100, n, f), 1)),
             num(round(mechanics.skill_after_deaths(50, n, f), 1))] for n in (1, 2, 3, 5, 10, 20)]
    return table(["Deaths", "From 100", "From 50"], rows, "num")


# --- Forge of Potential ----------------------------------------------------------------------

FORGE_LOCATION = "AncientUpgradeStation"
LOCATION_PAGES = {FORGE_LOCATION: ("forge-of-potential", "Forge of Potential")}  # location -> (mechanics page, name)
IDOLS = sorted((i for i in ITEMS.values() if i.get("upgrader") and has_page("item", i["id"])),
               key=lambda i: (stage_of("item", i["id"]), i["id"]))


def idol_upgrades(idol: str) -> list[str]:
    """Items whose enabled (or seasonal) recipe takes `idol` as its upgrader resource."""
    return sorted({r["item"] for r in used_in_recipe[idol] if (r.get("enabled") or r.get("season")) and r.get("item")
                   and has_page("item", r["item"]) and any(x["item"] == idol and x.get("upgrader") for x in r["resources"])},
                  key=lambda x: name_of("item", x).lower())


def block_forge_placement() -> str:
    loc = next((l for l in LOCATIONS if l["id"] == FORGE_LOCATION), None)
    return placement_text(FORGE_LOCATION, loc["biomes"], "the forge") if loc else ""


def block_forge_idols() -> str:
    """Each idol: its odds at the forge and the items it upgrades."""
    rows = []
    for i in IDOLS:
        up = i["upgrader"]
        o = mechanics.refine_odds(up["chance"], up["breakChance"])
        ups = idol_upgrades(i["id"])
        rows.append([link("item", i["id"]), pct(o["success"]), pct(o["break"]), pct(o["reduce"]),
                     pct(up["breakReturn"]), plural(len(ups), "item")])
    head = ["Idol", "Success", "Breaks", "Level down", "Materials back", "Upgrades"]
    if all(r[3] == pct(0) for r in rows):  # no idol can lower a level: leave the column out
        head, rows = head[:3] + head[4:], [r[:3] + r[4:] for r in rows]
    return table(head, rows, "num")


def block_forge_streak() -> str:
    """Chance to gain 1..5 levels in a row, per distinct idol success chance."""
    chances = sorted({i["upgrader"]["chance"] for i in IDOLS})
    rows = [[f"+{n}"] + [pct(mechanics.refine_streak(c, n)) for c in chances] for n in range(1, 6)]
    return table(["Levels in a row"] + [f"at {pct(c)}" for c in chances], rows, "num")


def block_forge_return_example() -> str:
    """Materials a broken item gives back, per quality aimed for, for one armor recipe."""
    rec = next((r for r in RECIPES if r.get("item") == "ArmorBronzeChest"), None)
    idol = next((x for x in (rec or {}).get("resources", []) if x.get("upgrader")), None)
    if not rec or not idol or idol["item"] not in ITEMS:
        return ""
    frac = ITEMS[idol["item"]]["upgrader"]["breakReturn"]
    res = [x for x in rec["resources"] if not x.get("upgrader") and not x.get("noRecover")]
    rows = [[str(q), num(mechanics.refine_time(q))] +
            [num(mechanics.refine_return(x.get("amount", 0), x.get("perLevel", 0), q, frac)) for x in res]
            for q in range(2, ITEMS[rec["item"]].get("maxQuality", 1) + 3)]
    return (f'<p>Example, {link("item", rec["item"])} with {link("item", idol["item"])}: seconds per attempt and '
            f'what breaking it gives back, by the quality aimed for.</p>'
            + table(["Quality", "Seconds"] + [esc(name_of("item", x["item"])) for x in res], rows, "num"))


def block_forge_items() -> str:
    """Per idol, the items it upgrades."""
    return "".join(f'<h3{stage_attr(stage_of("item", i["id"]))}>{link("item", i["id"])}</h3>' + reflist(link("item", x) for x in idol_upgrades(i["id"]))
                   for i in IDOLS if idol_upgrades(i["id"]))


def tames() -> list[dict]:
    """Creatures a player tames or breeds: a Tameable with a page, and some way into the world besides a summon
    (the spiritcaller summons and Skeleton_Friendly start tamed from a staff); in progression order."""
    out = [c for c in CREATURES.values() if c.get("tameable") and has_page("creature", c["id"])
           and any(s.get("source") != "summon" for s in spawns_of[c["id"]])]
    return sorted(out, key=lambda c: (stage_of("creature", c["id"]), c["health"], c["id"]))


def young(cid: str) -> list[tuple[str, str]]:
    """What a tame's offspring goes through before it is an adult again: [(kind, id)], the egg item first."""
    t = (CREATURES[cid].get("tameable") or {}).get("procreation") or {}
    out, x = [], t.get("offspring")
    if x in ITEMS:
        out.append(("item", x))
        x = (ITEMS[x].get("hatch") or {}).get("creature")
    if x in CREATURES and x != cid:
        out.append(("creature", x))
    return out


def grow_text(kind: str, id_: str) -> str:
    """How an egg hatches or a young creature grows up (EggGrow.GrowUpdate / Growup.GrowUpdate, world time)."""
    if kind == "item":
        h = ITEMS[id_]["hatch"]
        needs = (["near a fire"] if h.get("fire") else []) + (
            [f"under a roof ({pct(h['cover'])} cover)"] if h.get("roof") else [])
        return f"hatches in {duration(h['time'])}, alone (not stacked)" + (", " + " and ".join(needs) if needs else "")
    t = CREATURES[id_].get("growTime")
    return f"grows up in {duration(t)}, anywhere" if t else ""


def grows_up(c: dict) -> str | None:
    """A young creature's Growup: the adult, after its grow time of world time since it spawned (Growup.GrowUpdate,
    BaseAI.GetTimeSinceSpawned). Nothing about where it stands or whether it is fed counts."""
    if not c.get("growTime"):
        return None
    adults = sorted({a for a, ss in spawns_of.items() for s in ss
                     if s.get("source") == "growup" and s.get("parent") == c["id"] and has_page("creature", a)})
    into = f'into {", ".join(link("creature", a) for a in adults)} ' if adults else ""
    return (f'{into}after {duration(c["growTime"])} of world time, anywhere: no food, fire or shelter needed, '
            f'keeping its stars and tameness: {mech_link("taming", "Taming")}')


def hatches(i: dict) -> str | None:
    """An egg's EggGrow conditions (EggGrow.CanGrow): alone, warm, maybe under a roof; the time restarts when they stop."""
    h = i.get("hatch")
    if not h:
        return None
    needs = ["lying alone (not stacked)"] + (["inside a fire's heat"] if h.get("fire") else []) + (
        [f"under a roof with at least {pct(h['cover'])} cover"] if h.get("roof") else [])
    into = f'into {link("creature", h["creature"])} ' if has_page("creature", h["creature"]) else ""
    return (f'{into}after {duration(h["time"])} of world time while {", ".join(needs[:-1])} and {needs[-1]}'
            if len(needs) > 1 else f'{into}after {duration(h["time"])} of world time while {needs[0]}') + \
        f'; the time restarts whenever that stops: {mech_link("taming", "Taming")}'


def block_tame_list() -> str:
    """Every tameable creature: what it eats, how long taming and a meal take, the range that alerts it."""
    rows = []
    for c in tames():
        t = c["tameable"]
        rows.append([link("creature", c["id"]), " ".join(link("item", i) for i in t.get("food", [])),
                     "starts tame" if t.get("startsTamed") else duration(mechanics.taming_seconds(t["tamingTime"])),
                     duration(t["fedDuration"]), f'{num(t["alertRange"])} m' if not t.get("startsTamed") else "",
                     "follow / stay" if t.get("commandable") else "",
                     link("item", t["saddle"]["item"]) if t.get("saddle") else ""])
    return table(["Creature", "Eats", "Taming", "Fed for", "Alerted within", "Commands", "Saddle"], rows)


def block_neutral_creatures() -> str:
    """Aggravatable creatures (BaseAI.m_aggravatable): whether their faction leaves players alone until provoked, and
    how many hits in their guard stone area each one takes before it turns (MonsterAI.OnPrivateAreaAttacked)."""
    rows = []
    for c in sorted((c for c in CREATURES.values() if c.get("aggravatable") and has_page("creature", c["id"])),
                    key=lambda c: (stage_of("creature", c["id"]), name_of("creature", c["id"]).lower())):
        f = c["faction"]
        neutral = not mechanics.is_enemy("Players", f) and not mechanics.is_enemy(f, "Players")
        rows.append([link("creature", c["id"]), faction_link(f),
                     "until provoked" if neutral else "no: hostile anyway",
                     num(c["guardHits"]) if c.get("guardHits") else ""])
    return table(["Creature", "Faction", "Neutral to players", "Guard stone area hits it lets pass"], rows)


def block_tame_breeding() -> str:
    """Procreation per tame: the love point odds, expected time to a birth, the partner range and the crowd cap."""
    rows = []
    for c in tames():
        p = c["tameable"].get("procreation")
        if not p:
            continue
        rows.append([link("creature", c["id"]), pct(1 - p["pregnancyChance"]) + f' per {duration(p["interval"])}',
                     num(p["lovePoints"]), duration(p["pregnancyTime"]),
                     f'{num(round(mechanics.breed_seconds(p) / 60, 1))} min',
                     f'{num(p["partnerRange"])} m', f'{num(p["max"])} within {num(p["range"])} m',
                     " → ".join(link(k, i) for k, i in young(c["id"]))])
    return table(["Creature", "Love point", "Points", "Pregnant for", "Birth after (avg)", "Partner within",
                  "Stops at", "Young"], rows)


def block_tame_saddles() -> str:
    """Saddled mounts: stamina, how long it lasts running and swimming at Ride skill 0 and 100, and refill times."""
    rows = []
    for c in tames():
        sd = c["tameable"].get("saddle")
        if not sd:
            continue
        rows.append([link("item", sd["item"]), link("creature", c["id"]), num(sd["stamina"]),
                     " / ".join(duration(round(mechanics.ride_seconds(sd["stamina"], sd["runDrain"], k)))
                                for k in (0, 100)),
                     " / ".join(duration(round(mechanics.ride_seconds(sd["stamina"], sd["swimDrain"], k)))
                                for k in (0, 100)),
                     " / ".join(duration(round(mechanics.saddle_refill_seconds(sd["stamina"], r) / 60) * 60)
                                for r in (sd["regen"], sd["regenHungry"])),
                     num(mechanics.mount_drown_damage(c["health"]))])
    return table(["Saddle", "Mount", "Stamina", "Running, skill 0 / 100", "Swimming, skill 0 / 100",
                  "Refill, fed / hungry", "Drowning per s"], rows)


def block_tame_boost() -> str:
    """Items whose effect has the TamingBoost attribute (Tameable.DecreaseRemainingTime doubles taming per player)."""
    fx = {e["id"] for e in EFFECTS.values() if "TamingBoost" in str((e.get("stats") or {}).get("attributes", ""))}
    rows = [[link("item", i["id"]), link("effect", i["consumeEffect"]),
             duration(EFFECTS[i["consumeEffect"]].get("duration", 0))]
            for i in ITEMS.values() if i.get("consumeEffect") in fx and i["type"] == "Consumable"  # not the mead base
            and has_page("item", i["id"])]
    return table(["Item", "Effect", "Lasts"], rows)


def block_tame_knives() -> str:
    """Weapons that hit only tamed creatures (m_tamedOnly, Attack.DoMeleeAttack / DoAreaAttack)."""
    rows = [[link("item", i["id"]), damages(i.get("damages"))]
            for i in ITEMS.values() if i.get("tamedOnly") and has_page("item", i["id"])]
    return table(["Weapon", "Damage"], rows)


TAME_NOTES = {  # a sentence on what sets a tame apart, under its heading on the taming page
    "Wolf": "The only tame that takes commands.",
    "Hen": "Hens only come from eggs (chicks grow up into them) and start tame, so there is nothing to tame. "
           "They lay eggs instead of giving birth.",
    "Asksvin": "Lays eggs, which need fire but no roof.",
}


def block_tame(cid: str) -> str:
    """One tame's section: its name, a note, and its facts (where it lives, stats, attacks, food, wild behaviour,
    its young), hidden past the reader's stage like the tables."""
    c = CREATURES.get(cid)
    if not c or not c.get("tameable") or not has_page("creature", cid):
        return ""
    t, sp = c["tameable"], c.get("speed") or {}
    labels = attack_labels(c)
    attacks = [f'{esc(labels.get(a) or clean(ITEMS[a].get("name")) or pretty_id(a))} {attack_damage(ITEMS[a])}'
               for a in c.get("attacks", [])]
    wild = ("flees from enemies further than " + f'{num(t["alertRange"])} m, fights closer' if t.get("flees")
            else "attacks enemies" if attacks else "never attacks")
    tr = c.get("trample")
    facts = [("Lives in", ", ".join(biome_link(b) for b in creature_biomes(cid))),
             ("Health", num(c["health"]) + " ×(1 + stars)"),
             ("Speed", ", ".join(f"{k} {num(v)}" for k, v in sp.items())),
             ("Attacks", "; ".join(attacks)),
             ("Running hits", f'above {num(tr["speed"])} m/s, every {duration(tr["interval"])}: '
              + damages(tr["damages"]) + (" to enemies and objects" if tr.get("enemies") else " to objects only")
              if tr else None),
             ("Behaviour", wild + ("; afraid of fire while wild" if c.get("afraidOfFire") else "")),
             ("Avoids water", "yes" if c.get("avoidWater") else None),
             ("Eats", " ".join(link("item", i) for i in t.get("food", []))),
             ("Looks for food", f'within {num(t["searchRange"])} m, eats from {num(t["eatRange"])} m'
              if t.get("searchRange") else None),
             ("Young", "; ".join(f"{link(k, i)} {esc(grow_text(k, i))}" for k, i in young(cid)))]
    name = name_of("creature", cid)
    note = f"<p>{esc(TAME_NOTES[cid])}</p>" if cid in TAME_NOTES else ""
    return (f'<section{stage_attr(stage_of("creature", cid))}><h3 id="{mechanics.slug(name)}">{esc(name)}</h3>'
            f'{note}{kv(facts)}</section>')


def mech_blocks() -> dict:
    return {"shields": block_shields, "resistant-creatures": block_resist_creatures, "weak-spots": block_weak_spots, "resistant-gear": block_resist_gear,
            "star-spawns": block_star_spawns, "star-odds": block_star_odds, "guaranteed-stars": block_guaranteed_stars,
            "level-distance": block_level_distance,
            "pseudo-drops": block_pseudo_drops, "pseudo-table": block_pseudo_table,
            "drops-example": block_drops_example, "upgrade-costs": block_upgrade_costs,
            "upgrade-example": block_upgrade_example,
            "trinkets": block_trinkets, "stage-counts": block_stage_counts, "weapons": block_weapons,
            "weapons-ranged": block_weapons_ranged, "adrenaline-attacks": block_adrenaline_attacks,
            "adrenaline-blockers": block_adrenaline_blockers, "adrenaline-effects": block_adrenaline_effects,
            "adrenaline-sources": block_adrenaline_sources,
            "foods": block_foods, "comfort-pieces": block_comfort_pieces, "max-comfort": block_max_comfort,
            "skills": block_skills, "death-penalty": block_death_penalty, "raids": block_raids,
            "raid-timing": block_raid_timing, "raid-base-pieces": block_raid_base_pieces,
            "player-base-radii": block_player_base_radii,
            "forge-placement": block_forge_placement, "forge-idols": block_forge_idols,
            "forge-streak": block_forge_streak, "forge-return-example": block_forge_return_example,
            "forge-items": block_forge_items,
            "frost-weapons": block_frost_weapons, "frost-weak": block_frost_weak,
            "frost-resistant": block_frost_resistant,
            "regen-bosses": block_regen_bosses, "regen-other": block_regen_other, "sleep-skip": block_sleep_skip,
            "player-scaling": block_player_scaling, "boss-scaling": block_boss_scaling,
            "tame-list": block_tame_list, "tame-breeding": block_tame_breeding,
            "tame-saddles": block_tame_saddles, "tame-boost": block_tame_boost, "tame-knives": block_tame_knives,
            "tame": block_tame, "neutral-creatures": block_neutral_creatures,
            "frost-chart": lambda: mechanics.frost_chart(FROST_MULT, FROST_MIN),
            "adrenaline-chart": lambda: mechanics.adrenaline_chart(PLAYER["adrenaline"]),
            "chart": lambda name: mechanics.CHARTS[name]()}


ENTITY_HREF = re.compile(r'href="(items|creatures|pieces|effects)/([^"]+)\.html"')
HREF_KIND = {v: k for k, v in KINDS.items()}


def link_stages(fragment: str) -> list[int]:
    return [stage_of(HREF_KIND[d], unquote(i)) for d, i in ENTITY_HREF.findall(fragment)]


def stage_mech_tables(content: str) -> str:
    """The stage filter for a mechanics page's tables and lists: a row or list item takes the stage of what it is
    about, the entity linked in its first cell (else its earliest link); a table hides once all its rows do."""
    def row(m):
        if "data-stage" in m.group(1):
            return m.group(0)
        cells = re.split(r"</td>", m.group(2), maxsplit=1)
        st = link_stages(cells[0]) or link_stages(m.group(2))
        return f"<tr{m.group(1)}{stage_attr(min(st))}>{m.group(2)}</tr>" if st else m.group(0)

    def body(m):
        out = re.sub(r"<tr([^>]*)>(.*?)</tr>", row, m.group(0), flags=re.S)
        return out

    def tw(m):
        rows = re.findall(r"<tbody>.*?</tbody>", m.group(2), flags=re.S)
        trs = re.findall(r"<tr([^>]*)>", rows[0]) if rows else []
        sts = [int(x.group(1)) if (x := re.search(r'data-stage="(\d+)"', a)) else 0 for a in trs]
        return f'<div class="tw"{stage_attr(min(sts))}>{m.group(2)}</div>' if sts and not m.group(1) else m.group(0)

    def li(m):
        st = link_stages(m.group(1))
        return f"<li{stage_attr(st[0])}>{m.group(1)}</li>" if st else m.group(0)

    content = re.sub(r"<tbody>.*?</tbody>", body, content, flags=re.S)
    content = re.sub(r'<div class="tw"( data-stage="\d+")?>(.*?)</div>', tw, content, flags=re.S)
    return re.sub(r'(?<=<ul class="refs">)(.*?)(?=</ul>)',
                  lambda m: re.sub(r"<li>(.*?)</li>", li, m.group(1), flags=re.S), content, flags=re.S)


def mechanics_pages() -> None:
    sources = sorted(MECH_SRC.glob("*.md")) if MECH_SRC.is_dir() else []
    for f in sources:
        meta, text = mechanics.parse_front_matter(f.read_text(encoding="utf-8"))
        ctx = mechanics.Ctx(mech_resolve, mech_blocks())
        try:
            content = stage_mech_tables(mechanics.render(text, ctx))
        except ValueError as e:
            raise SystemExit(f"{f.name}: {e}")
        cites = [x.strip() for x in meta.get("sources", "").split(";") if x.strip()]
        rec = MECH_VERIFIED.get(f.stem, {})
        stale = (f'<p class="stale"><b>Not re-checked yet:</b> the game code this page cites changed in Valheim '
                 f'{esc(rec["changedIn"])} (' + ", ".join(f"<code>{esc(x)}</code>" for x in rec["changed"]) + ').</p>'
                 if rec.get("changed") else "")
        version = f' of Valheim {esc(rec["version"])}' if rec.get("version") else ""
        cite = (f'<aside class="cite"><b>Verified</b> against the decompiled game code{version}: '
                + ", ".join(f"<code>{esc(x)}</code>" for x in cites) + ". "
                'Statements marked <i>Inferred</i> are reasoning from the code or data, not checked in the game.</aside>'
                if cites else "")
        title = meta.get("title", f.stem)
        MECH_PAGES.append({"id": f.stem, "title": title, "summary": meta.get("summary", "")})
        body = (f'<h1>{esc(title)}</h1><p class="sub">{esc(meta.get("summary", ""))}</p>{stale}'
                f'<div class="mech">{content}</div>{cite}')
        page(f"mechanics/{f.stem}.html", title, body, '<a href="mechanics/index.html">Mechanics</a>', ctx.scripts,
             kind="mechanics", desc=sentences(f'Valheim {title.lower()}: {meta.get("summary", "")}'))
    MECH_PAGES.sort(key=lambda p: p["title"].lower())
    items = "".join(f'<li><a href="mechanics/{p["id"]}.html">{esc(p["title"])}</a><span>{esc(p["summary"])}</span></li>'
                    for p in MECH_PAGES)
    body = (f'<h1>Mechanics</h1><p class="sub">How the game works, for Valheim {esc(META["gameVersion"])}.</p>'
            f'<p>Derived from the decompiled game code: every formula names the method it comes from, and anything '
            f'inferred rather than verified is marked. Tables and charts are generated from the same game data as the '
            f'rest of the site.</p>'
            f'<ul class="mechlist">{items}</ul>')
    page("mechanics/index.html", "Valheim game mechanics", body)


# --- indexes, search, home ------------------------------------------------------------------

def grid(kind: str, ids) -> str:
    ids = sorted(ids, key=lambda x: name_of(kind, x).lower())
    return '<ul class="grid">' + "".join(f"<li{stage_attr(stage_of(kind, x))}>{link(kind, x)}</li>" for x in ids) + "</ul>"


def group_stage(kind: str, ids) -> str:
    """data-stage for a group heading: hidden once everything in it is."""
    return stage_attr(min((stage_of(kind, x) for x in ids), default=0))


def index_pages() -> None:
    items = [i for i in ITEMS.values() if has_page("item", i["id"])]
    by_type = defaultdict(list)
    for i in items:
        by_type[i["type"]].append(i["id"])
    order = [t for t in TYPE_LABELS if t in by_type] + sorted(set(by_type) - set(TYPE_LABELS))
    toc = " · ".join(f'<a href="items/index.html#{t}"{group_stage("item", by_type[t])}>{esc(TYPE_LABELS.get(t, t))}</a>'
                     for t in order)
    body = f'<h1>Items</h1><p class="toc">{toc}</p>' + "".join(
        f'<h2 id="{t}"{group_stage("item", by_type[t])}>{esc(TYPE_LABELS.get(t, t))}</h2>{grid("item", by_type[t])}'
        for t in order)
    page("items/index.html", "Valheim items", body)

    groups = defaultdict(list)
    for c in CREATURES.values():
        if has_page("creature", c["id"]):
            groups[home_biome(c["id"]) or "Other"].append(c["id"])
    labels = {**BIOMES, "Other": "Other"}  # Other: boss phases, summons, prefabs worldgen never places
    order = [g for g in labels if g in groups]
    toc = " · ".join(f'<a href="creatures/index.html#{g}"{group_stage("creature", groups[g])}>{esc(labels[g])}</a>'
                     for g in order)

    factions = " · ".join(faction_link(f) for f in FACTION_ORDER)
    body = (f'<h1>Creatures</h1><p class="toc">{toc}</p><p class="toc">By <a href="factions/index.html">faction</a>: '
            f'{factions}</p>' + "".join(
                f'<h2 id="{g}"{group_stage("creature", groups[g])}>{biome_link(g) if g in BIOMES else esc(labels[g])}</h2>'
                f'{bosses_first(groups[g])}' for g in order))
    page("creatures/index.html", "Valheim creatures", body)

    groups, world = defaultdict(list), []  # the build menu's tags (a piece under each of its tags), then the world
    copies = {w for ws in world_copies.values() for w in ws}
    for p in PIECES.values():
        if not has_page("piece", p["id"]):
            continue
        if world_piece(p):
            if p["id"] not in copies or p.get("contains"):  # a plain copy of a buildable piece is linked from that
                # piece's page; loot chests stay
                world.append(p["id"])
            continue
        for t in p.get("tags") or ["Other"]:
            groups[t].append(p["id"])
    order = [t for t in META.get("pieceTags", []) + sorted(groups) if t in groups]
    order = list(dict.fromkeys(order))
    anchor = lambda t: re.sub(r"[^a-z]+", "-", t.lower()).strip("-")
    toc = " · ".join(f'<a href="pieces/index.html#{anchor(t)}"{group_stage("piece", groups[t])}>{esc(t)}</a>' for t in order)
    if world:
        toc += f' · <a href="pieces/index.html#world"{group_stage("piece", world)}>Found in the world</a>'
    body = f'<h1>Pieces</h1><p class="toc">{toc}</p>' + "".join(
        f'<h2 id="{anchor(t)}"{group_stage("piece", groups[t])}>{esc(t)}</h2>{grid("piece", groups[t])}' for t in order)
    if world:  # loot chests, ruins, props: standing in locations, not buildable
        body += (f'<h2 id="world"{group_stage("piece", world)}>Found in the world</h2><p class="note">Not buildable: '
                 f'placed in locations and dungeons.</p>{grid("piece", world)}')
    page("pieces/index.html", "Valheim building pieces", body)

    groups = defaultdict(list)
    for e in EFFECTS.values():
        if has_page("effect", e["id"]):
            groups[effect_group(e)].append(e["id"])
    order = [g for g in EFFECT_GROUPS if g in groups]
    toc = " · ".join(f'<a href="effects/index.html#{g}"{group_stage("effect", groups[g])}>{esc(EFFECT_GROUPS[g])}</a>'
                     for g in order)
    body = f'<h1>Status effects</h1><p class="toc">{toc}</p>' + "".join(
        f'<h2 id="{g}"{group_stage("effect", groups[g])}>{esc(EFFECT_GROUPS[g])}</h2>{grid("effect", groups[g])}'
        for g in order)
    page("effects/index.html", "Valheim status effects", body)

    home_page(items)


def home_page(items: list) -> None:
    """The home page (#78), with no site header, centred: the name, a line on the site and a big search box, "Show data up to…" as a listbox of the
    stages with the boss that closes each (site/home.js keeps it and localStorage in step, like the header select on
    other pages), the sections with what they hold up to that stage, then the well reaching down (scripts/well.py,
    site/well.js)."""
    trader_stage = lambda t: min((biome_stage(b) for l in t.get("locations", []) for b in l.get("biomes", [])), default=0)
    stages = {  # section -> the stage of each page it lists
        "items": [stage_of("item", i["id"]) for i in items],
        "creatures": [stage_of("creature", c) for c in CREATURES if has_page("creature", c)],
        "pieces": [stage_of("piece", p) for p in PIECES if has_page("piece", p)],
        "effects": [stage_of("effect", e) for e in EFFECTS if has_page("effect", e)],
        "biomes": [biome_stage(b) for b in BIOMES],
        "traders": [trader_stage(t) for t in TRADERS],
        "mechanics": [0] * len(MECH_PAGES)}
    cards = "".join(f'<li><a href="{d}/index.html"><b data-counts="{" ".join(str(sum(x <= m for x in st)) for m in range(len(STAGES)))}">'
                    f'{len(st)}</b>{d}</a></li>' for d, st in stages.items())
    g = well.graph({"items": list(ITEMS.values()), "pieces": list(PIECES.values()),
                    "creatures": list(CREATURES.values()), "sources": list(SOURCES.values()), "locations": LOCATIONS})
    bosses = well.stage_bosses(g)

    def disc(i, lazy=False):  # the listbox's are hidden until it opens: fetched then (#82)
        ic = well.icon(g, bosses[i]) if i in bosses else ITEMS.get(POSTGAME_ICON, {}).get("icon")
        attr = ' loading="lazy"' if lazy else ""
        img = f'<img src="icons/{ic}.png" alt=""{attr}>' if ic in HAVE_ICONS else ""
        return f'<span class="disc">{img}</span>'
    opts = "".join(f'<li role="option" id="upto-{i}" data-upto="{i if s != STAGES[-1] else ""}" aria-selected="false" '
                   f'style="--tier:{well.COL[s]}">{disc(i, lazy=True)}<span>{esc(STAGE_NAMES[s])}</span></li>' for i, s in enumerate(STAGES))
    last = len(STAGES) - 1
    tree = well.markup(g, well.layout(g), HAVE_ICONS, {b: f"biomes/{quote(b)}.html" for b in STAGES if b in BIOMES})
    body = (f'<div class="home"><div class="ask"><h1>{esc(SITE_NAME)}</h1><p class="sub">A Valheim reference, rebuilt from the game '
            f'data on every update. Valheim {esc(META["gameVersion"])}.</p><div class="search">'
            f'<input id="q" type="search" placeholder="Search items, creatures, pieces…" autocomplete="off" aria-label="Search">'
            f'<ol id="results" hidden></ol></div></div>'
            f'<div class="upto"><span id="upto-l">Show data up to…</span><div class="pick">'
            f'<button type="button" id="upto-b" aria-haspopup="listbox" aria-expanded="false" aria-labelledby="upto-l upto-b" '
            f'style="--tier:{well.COL[STAGES[-1]]}">{disc(last)}<span>{esc(STAGE_NAMES[STAGES[-1]])}</span></button>'
            f'<ul role="listbox" id="upto-list" aria-labelledby="upto-l" tabindex="-1" hidden>{opts}</ul></div></div>'
            f'<ul class="cards">{cards}</ul></div>{tree}')
    page("index.html", "Valheim reference: items, recipes, creatures, biomes", body, scripts=("home.js", "well.js"), header=False)


def search_index() -> None:
    entries = []
    labels = {"item": None, "creature": "Creature", "piece": "Piece", "effect": "Status effect"}
    for kind in KINDS:
        coll = {"item": ITEMS, "creature": CREATURES, "piece": PIECES, "effect": EFFECTS}[kind]
        for id_, e in coll.items():
            if not has_page(kind, id_):
                continue
            label = labels[kind] or TYPE_LABELS.get(e["type"], words(e["type"]))
            ic = icon_of(kind, e) if icon_of(kind, e) in HAVE_ICONS else ""
            entries.append([name_of(kind, id_), id_, href(kind, id_), ic, label, stage_of(kind, id_)])
    # same name, different prefabs (Troll / Troll_sleeping, enemy-only gear copies): show the id
    seen = defaultdict(int)
    for e in entries:
        seen[(e[0], e[4])] += 1
    for e in entries:
        if seen[(e[0], e[4])] > 1:
            e[4] = f"{e[4]} · {e[1]}"
    entries += [[p["title"], p["id"], f"mechanics/{p['id']}.html", "", "Mechanics", 0] for p in MECH_PAGES]
    entries += [[BIOMES[b], b, f"biomes/{quote(b)}.html", "", "Biome", STAGES.index(b) if b in STAGES else 0] for b in BIOMES]
    entries += [[source_name(t), t["id"], trader_href(t), "", "Trader", 0] for t in TRADERS]
    entries += [[n, ids[0], dungeon_href(n), "", "Dungeon", dungeon_stage(n)] for n, ids in DUNGEONS.items()]
    entries += [[n, ids[0], place_href(n), "", "Location", place_stage(ids)] for n, ids in PLACES.items()]
    entries += [[faction_name(f), f, f"factions/{quote(f)}.html", "", "Faction", 0] for f in FACTION_ORDER]
    entries.sort(key=lambda x: (x[0].lower(), x[2]))
    (OUT / "search.json").write_text(json.dumps(entries, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


DATA_FILES = {  # data/<name>.json, published at data/ (#83): a line on each for llms.txt
    "meta": "game version, Steam build id, dumper version, counts, the build menu's piece tags in order",
    "player": "Player constants: adrenaline gains and decay, base food health/stamina, rested, skill gain, death penalty, "
              "multiplayer scaling",
    "items": "every item: type, stats per quality, damages, attacks with timing, food, set and equip effects, stage and via",
    "recipes": "crafting recipes: item, amount, station and level, resources (amount, perLevel for each quality above 1)",
    "creatures": "creatures: health, faction, damage modifiers, attacks, drops (chance, amount, per-star), boss keys, taming",
    "spawns": "where each creature comes from: source world | raid | location | dungeon | offspring | egg | summon | phase | "
              "growup, with biomes, levels and conditions",
    "pieces": "buildable and world pieces: cost, tools, station, comfort, tags, produces, contains, locations",
    "processing": "smelter, cooking station and fermenter conversions",
    "sources": "pickables, ore, trees, rocks, loot chests, fishing and traders: what they give and where they are placed",
    "status_effects": "status effects: stats, duration, cooldown, tooltip, stage",
    "locations": "world locations: player name, biomes, placement rules, the key their dungeon door takes, interior, "
                 "generated dungeon settings and room list",
    "rooms": "dungeon rooms: role (entrance, end cap, divider), weight, what each contains (creatures, sources, chests)",
    "raids": "random events (raids): roll interval and chance, biomes, duration, the keys or player state they need",
    "alt_biomes": "alternative biome patches: chance and size, what they spawn, grow and block",
}
SITE_SECTIONS = {  # directory -> (name, what its index lists), in llms.txt order
    "items": ("Items", "by type"), "creatures": ("Creatures", "by home biome"), "pieces": ("Pieces", "by build menu tag"),
    "effects": ("Status effects", "by what gives them"), "biomes": ("Biomes", "creatures, resources, locations, raids"),
    "locations": ("Locations", "by biome: render, placement rules, creatures, resources and pieces there"),
    "dungeons": ("Dungeons", "where they are, what is inside, the rooms they are built from"),
    "traders": ("Traders", "goods by unlock stage"), "factions": ("Factions", "who attacks whom"),
    "mechanics": ("Mechanics", "game rules checked against the game code, with formulas and tables")}


def agent_files() -> None:
    """For crawlers and AI agents (#83): sitemap.xml and robots.txt; llms.txt (https://llmstxt.org), a map of the site
    and its data; and data/*.json itself, the same files the pages are built from."""
    urls = sorted(page_url(f.relative_to(OUT).as_posix()) for f in written)
    (OUT / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(f"<url><loc>{esc(u)}</loc></url>\n" for u in urls) + "</urlset>\n", encoding="utf-8")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {SITE_URL}sitemap.xml\n", encoding="utf-8")
    with zipfile.ZipFile(OUT / "mimir-skill.zip", "w", zipfile.ZIP_DEFLATED) as z:  # the skill folder at the root
        for f in sorted(SKILL.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                z.writestr(zipfile.ZipInfo(f"mimir/{f.relative_to(SKILL).as_posix()}", (2026, 1, 1, 0, 0, 0)),
                           f.read_bytes())  # fixed timestamps: the same zip from the same files
    (OUT / "data").mkdir()
    for name in DATA_FILES:
        shutil.copy2(DATA / f"{name}.json", OUT / "data" / f"{name}.json")
    pages = defaultdict(int)
    for f in written:
        if f.name != "index.html" and len(f.relative_to(OUT).parts) == 2:
            pages[f.parent.name] += 1
    sections = "".join(f"- [{name}]({SITE_URL}{d}/): {pages[d]} pages, {what}\n" for d, (name, what) in SITE_SECTIONS.items())
    mech = "".join(f"- [{p['title']}]({SITE_URL}mechanics/{quote(p['id'])}.html): {p['summary']}\n" for p in MECH_PAGES)
    data = "".join(f"- [{n}.json]({SITE_URL}data/{n}.json): {d}\n" for n, d in DATA_FILES.items())
    stages = ", ".join(STAGES)
    (OUT / "llms.txt").write_text(f"""# {SITE_NAME}

> A Valheim reference rebuilt from the game data on every game update: items, creatures, building pieces, status
> effects, biomes, traders and game mechanics. Valheim {META["gameVersion"]} (Steam build {META["steamBuildId"]}),
> public branch, vanilla. Not affiliated with Iron Gate.

Everything is extracted from the dedicated server by a plugin and normalized by scripts; nothing is entered by hand.
For questions about numbers (costs, drops, damage, spawn conditions), the JSON files under Data are the most
direct source: they are what the pages are built from.

- Ids are the game's prefab names (SwordIron, Troll, piece_workbench). Each has a page at items/<id>.html,
  creatures/<id>.html, pieces/<id>.html or effects/<id>.html; references between entries are ids.
- `stage` is the first stage of the progression where a player can get it: {stages}. PostGame is what the last
  boss opens, not a biome. The site's "Up to" filter hides later stages; pages hold everything.
- `via` is how that stage is reached: `how` (craft, build, drop, ...), `from` and `needs`. Item and piece pages
  show it as a requirements tree.
- Entries flagged `unobtainable`, `internal` (creature attacks) or `enemyOnly` are in the game files but not
  available to players, and have no page.
- Empty, zero and false values are left out of the JSON.

## Sections

- [Home]({SITE_URL}): search, and the tech tree drawn as a well, by stage
{sections}
## Mechanics

{mech}
## Data

{data}- [search.json]({SITE_URL}search.json): every page as [name, id, path, icon, label, stage index]

## Optional

- [Claude skill]({SITE_URL}mimir-skill.zip): a skill for Claude (claude.ai, Claude Code) that answers Valheim
  questions from this data with a small Python script; upload it under Settings → Capabilities → Skills
- [Source code and pipeline](https://github.com/benders/mimir): how the data is extracted, data/ in git with its history
""", encoding="utf-8")


def copy_assets() -> None:
    for f in STATIC.iterdir():
        if f.is_dir():
            if f != MECH_SRC:  # mechanics/ holds page sources, not assets
                shutil.copytree(f, OUT / f.name)
        else:
            shutil.copy2(f, OUT / f.name)
    with open(OUT / "style.css", "a", encoding="utf-8") as css:
        css.write(stage_css())
    used = {e.get("icon") for coll in (ITEMS, PIECES, EFFECTS) for e in coll.values()} & HAVE_ICONS
    (OUT / "icons").mkdir(exist_ok=True)
    for name in used:
        shutil.copy2(ICONS / f"{name}.png", OUT / "icons" / f"{name}.png")
    for name in used_renders:  # a location, or rooms/<room>
        (OUT / "renders" / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(RENDERS / f"{name}.webp", OUT / "renders" / f"{name}.webp")


def check_links() -> int:
    """Every href/src on every page must resolve to a written file (pages use <base> = site root)."""
    bad = 0
    pat = re.compile(r'(?:href|src)="([^"#]+)')
    for f in written:
        for target in pat.findall(f.read_text(encoding="utf-8")):
            target = target.split("?")[0]  # asset() versions
            if target.startswith(("http:", "https:", "../", "./")):
                continue
            if not (OUT / unquote(target)).exists():
                print(f"broken link in {f.relative_to(OUT)}: {target}", file=sys.stderr)
                bad += 1
    return bad


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    if not HAVE_ICONS:
        print(f"warning: no icons in {ICONS}; pages will have no images (run make icons)", file=sys.stderr)
    for i in ITEMS.values():
        if has_page("item", i["id"]):
            item_page(i)
    for c in CREATURES.values():
        if has_page("creature", c["id"]):
            creature_page(c)
    for p in PIECES.values():
        if has_page("piece", p["id"]):
            piece_page(p)
    for e in EFFECTS.values():
        effect_page(e)
    for b in BIOMES:
        biome_page(b)
    biomes_index()
    for f in FACTION_ORDER:
        faction_page(f)
    factions_index()
    for t in TRADERS:
        trader_page(t)
    traders_index()
    for n in DUNGEONS:
        location_page(n, dungeon=True)
    dungeons_index()
    for n in PLACES:
        location_page(n)
    locations_index()
    mechanics_pages()
    index_pages()
    search_index()
    copy_assets()
    agent_files()
    bad = check_links()
    print(f"site: {len(written)} pages, {len(list((OUT / 'icons').iterdir()))} icons -> {OUT}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
