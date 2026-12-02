"""Unit and golden-file tests for scripts/normalize.py, on the synthetic dump in fixture.py.

    python3 -m unittest discover -s tests                         # or: make test
    MIMIR_UPDATE_GOLDEN=1 python3 -m unittest tests/test_normalize.py   # rewrite tests/golden/ after a deliberate change
"""
import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
GOLDEN = TESTS / "golden"
sys.path.insert(0, str(TESTS))
import fixture  # noqa: E402

spec = importlib.util.spec_from_file_location("normalize", ROOT / "scripts/normalize.py")
N = importlib.util.module_from_spec(spec)
spec.loader.exec_module(N)


class FixtureCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.raw = fixture.write_dump(Path(cls.tmp.name) / "raw")
        cls.out = Path(cls.tmp.name) / "out"
        N.setup(cls.raw, cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        N.unresolved.clear()
        N.skipped_refs.clear()


class Helpers(FixtureCase):
    def test_text_resolves_tokens(self):
        self.assertEqual(N.text("$item_wood"), "Twig")
        self.assertEqual(N.text("  A $item_ore lump "), "A Rustore lump")
        self.assertEqual(N.unresolved, set())

    def test_text_strips_rich_text(self):
        self.assertEqual(N.text("$enemy_chief"), "Chief")
        self.assertTrue(N.styled("$enemy_chief"))
        self.assertFalse(N.styled("$enemy_pup"))
        self.assertEqual(N.text("<b>bold</b> and <size=20>big</size>"), "bold and big")
        self.assertEqual(N.text("a <3 b"), "a <3 b")  # not a tag
        self.assertTrue(N.creature("Chief", N.PREFABS["Chief"])["named"])

    def test_text_keeps_and_records_unknown_tokens(self):
        self.assertEqual(N.text("$item_nope"), "$item_nope")
        self.assertEqual(N.unresolved, {"item_nope"})

    def test_text_empty(self):
        self.assertIsNone(N.text(None))
        self.assertIsNone(N.text(""))
        self.assertIsNone(N.text("   "))

    def test_ref_and_icon(self):
        self.assertEqual(N.ref({"$ref": "Wood"}), "Wood")
        self.assertEqual(N.ref({"$asset": "Mat"}), "Mat")
        self.assertIsNone(N.ref("Wood"))
        self.assertIsNone(N.ref(None))
        self.assertEqual(N.icon({"$sprite": "Sword (gold)"}), "Sword__gold_")
        self.assertIsNone(N.icon({"$ref": "Wood"}))

    def test_prune(self):
        self.assertEqual(N.prune({"a": 0, "b": 0.0, "c": False, "d": "", "e": [], "f": {}, "g": None,
                                  "h": {"x": 0}, "keep": 1, "t": True, "s": "x"}),
                         {"keep": 1, "t": True, "s": "x"})
        # list elements are pruned inside but never dropped, so ranges like [0, 1000] survive
        self.assertEqual(N.prune({"r": [0, 1000], "l": [{"a": 0, "b": 2}]}), {"r": [0, 1000], "l": [{"b": 2}]})

    def test_damage_maps(self):
        self.assertEqual(N.damages({"m_slash": 5, "m_fire": 0}), {"slash": 5})
        self.assertEqual(N.damages(None), {})
        self.assertEqual(N.modifiers({"m_fire": "Weak", "m_frost": "Normal"}), {"fire": "Weak"})
        self.assertEqual(N.modifier_list([{"m_type": "Fire", "m_modifier": "Resistant"},
                                          {"m_type": "Pierce", "m_modifier": "Normal"}]), {"fire": "Resistant"})

    def test_drop_table(self):
        self.assertIsNone(N.drop_table(None))
        self.assertIsNone(N.drop_table(fixture.drop_table()))
        t = N.drop_table(fixture.drop_table(("Ore", 1, 2, 1), ("vfx_Poof", 1, 1, 1), dropMax=3))
        self.assertEqual(t["max"], 3)
        self.assertEqual([d["item"] for d in t["items"]], ["Ore"])
        self.assertEqual(N.skipped_refs, {"vfx_Poof"})

    def test_requirements(self):
        r = N.requirements([fixture.req("Ingot", 4, 2, recover=False), fixture.req("Fish", upgrader=True),
                            {**fixture.req("x"), "m_resItem": None}])
        self.assertEqual([x["item"] for x in r], ["Ingot", "Fish"])
        self.assertTrue(r[0]["noRecover"])
        self.assertTrue(r[1]["upgrader"])

    def test_has_component_without_fields(self):
        p = fixture.prefab("P", fixture.comp("Player", {}), fixture.comp("Player", {"m_x": 1}, path="child"))
        self.assertTrue(N.has(p, "Player"))
        self.assertEqual(N.comp(p, "Player"), {})  # falsy: why has() exists
        self.assertFalse(N.has(fixture.prefab("Q", fixture.comp("Player", {}, path="child")), "Player"))


class Entities(FixtureCase):
    def test_item_fields(self):
        i = N.item("Sword", N.PREFABS["Sword"])
        self.assertEqual(i["name"], "Test Sword")
        self.assertEqual(i["variants"], ["Sword", "Sword__gold_"])
        self.assertFalse(i["internal"])
        self.assertEqual(i["damages"], {"slash": 30, "fire": 5})
        self.assertEqual(i["modifiers"], {"movement": -0.05})
        self.assertEqual(i["set"], {"name": "tester", "size": 2, "effect": "SE_Fizz"})
        self.assertEqual(i["durability"]["max"], 100)
        self.assertIsNone(i["secondaryAttack"])  # no animation = no attack

    def test_item_without_icon_is_internal(self):
        self.assertTrue(N.item("Bite", N.PREFABS["Bite"])["internal"])

    def test_item_fields_pruned_by_type(self):
        items = [N.item(n, N.PREFABS[n]) for n in ("Helmet", "Buckler", "Sword", "Mead", "Bite")]
        N.prune_item_fields(items)
        helmet, buckler, sword, mead, bite = items
        self.assertEqual(helmet["armor"], 4)
        self.assertNotIn("block", helmet)
        self.assertNotIn("armor", buckler)  # #7: shields don't count towards armor
        self.assertEqual((buckler["skill"], buckler["block"]), ("Blocking", 20))
        self.assertNotIn("backstab", buckler)
        self.assertNotIn("armor", sword)
        self.assertEqual(sword["skill"], "Swords")
        self.assertFalse({"armor", "block", "skill", "backstab", "attackForce", "parryBonus"} & mead.keys())
        self.assertIn("backstab", bite)  # internal attack items keep everything

    def test_adrenaline_fields(self):
        items = [N.item(n, N.PREFABS[n]) for n in ("Charm", "Buckler", "Sword", "Mead")]
        N.prune_item_fields(items)
        charm, buckler, sword, mead = items
        self.assertEqual(charm["adrenaline"], {"max": 40, "effect": "SE_Fizz"})
        self.assertNotIn("blockAdrenaline", charm)  # trinkets don't block
        self.assertEqual((buckler["blockAdrenaline"], buckler["parryAdrenaline"]), (3, 0))
        self.assertEqual((sword["attack"]["adrenaline"], sword["attack"]["useAdrenaline"]), (2, 0))
        self.assertIsNone(mead["adrenaline"])
        a = N.player()["adrenaline"]
        self.assertEqual((a["degen"], a["perfectDodge"], a["nonBlockDamage"]), ([[0, 2], [1, 3]], 4, -1))

    def test_anim_seconds(self):
        ev = [[0.2, "Speed", 2.0], [0.4, "Hit"], [0.6, "Speed", 0.5]]
        self.assertEqual(N.anim_seconds(ev, 0, 1.0, 1.0, 1.0), (0.2 + 0.4 / 2 + 0.4 / 0.5, 0.5))
        self.assertEqual(N.anim_seconds(ev, 0, 0.5, 1.0, 2.0), (0.2 / 2 + 0.3 / 4, 2.0))  # state speed multiplies
        self.assertEqual(N.anim_seconds(ev, 0.3, 0.5, 2.0, 1.0), (0.1, 2.0))  # events before start don't apply

    def test_attack_timing(self):
        sword = N.item("Sword", N.PREFABS["Sword"])["attack"]
        # swing0 stops at Chain (0.6): 0.2 + 0.4/2; its speed 2 carries into swing1 (state speed 2): 0.1/4 + 0.7/1
        self.assertEqual(sword["chain"], [{"time": 0.4, "hits": 1}, {"time": 0.725, "hits": 2}])
        self.assertEqual(sword["lastChainMultiplier"], 2)
        self.assertEqual(sword["cycle"], round(0.4 + 0.725 + 3 * N.HIT_FREEZE, 3))  # + the freeze per melee hit
        self.assertNotIn("chain", N.item("SP_Sword", N.PREFABS["SP_Sword"])["attack"])  # looping: no exit time
        self.assertNotIn("chain", N.item("Bite", N.PREFABS["Bite"])["attack"])  # creature attack: not the player's animator
        bow = N.item("Longbow", N.PREFABS["Longbow"])["attack"]
        self.assertEqual((bow["draw"], "cycle" in bow), (2.5, False))  # skill-dependent: mechanics.attack_cycle
        xbow = N.item("Arbal", N.PREFABS["Arbal"])["attack"]
        self.assertEqual((xbow["reload"], xbow["reloadDone"], "cycle" in xbow), (4, 1.0, False))
        self.assertEqual(N.tool_hits("BombBolt"), [{"toolTier": 6, "damages": {"blunt": 50, "pickaxe": 40}}])
        self.assertEqual(N.tool_hits("SpitBolt"), [])  # inherits nothing, but deals no tool damage
        javelin = N.item("Javelin", N.PREFABS["Javelin"])["attack"]
        self.assertTrue(javelin["thrown"])  # the projectile respawns the item: no repeatable cycle
        self.assertEqual((javelin["chain"], "cycle" in javelin), ([{"time": 1.0, "hits": 1}], False))

    def test_staff_timing(self):
        rod = N.item("FrostRod", N.PREFABS["FrostRod"])["attack"]  # held: one burst per interval, paid per burst
        self.assertEqual((rod["looping"], rod["burstInterval"], rod["perBurst"], rod["cycle"]), (True, 0.2, True, 0.2))
        thunder = N.item("ThunderRod", N.PREFABS["ThunderRod"])["attack"]
        self.assertEqual((thunder["reload"], thunder["reloadEitr"], thunder["reloadDone"], thunder["projectiles"]), (2, 25, 0, 12))

    def test_attack_hits(self):
        self.assertIsNone(N.attack_hits("Bite"))  # melee: the item's own damage
        self.assertEqual(N.attack_hits("Spit"), [{"kind": "area", "damages": {"poison": 9}}])  # the pool, not the bolt
        # only the splinters deal damage, each the whole attack's
        self.assertEqual(N.attack_hits("ClusterRod"), [{"kind": "projectile", "damages": {"fire": 12}, "inherits": True, "count": 4}])
        # the bolt carries the rod's damage; every Aoe child of what it spawns deals its own, and the chain spreads
        self.assertEqual(N.attack_hits("ThunderRod"), [
            {"kind": "projectile", "damages": {"lightning": 20}, "inherits": True},
            {"kind": "area", "damages": {"lightning": 400}}, {"kind": "area", "damages": {"lightning": 80}},
            {"kind": "chain", "damages": {"lightning": 75}}])
        self.assertIsNone(N.attack_hits("Longbow"))  # no projectile of its own

    def test_creature_splits_attacks_and_equipment(self):
        c = N.creature("Raider", N.PREFABS["Raider"])
        self.assertEqual(c["attacks"], ["Bite"])
        self.assertEqual(c["equipment"], ["FW_Helmet"])
        self.assertEqual([d["item"] for d in c["drops"]], ["Ore"])
        self.assertFalse(c["drops"][0]["levelChanceOnly"])
        p = copy.deepcopy(N.PREFABS["Raider"])
        N.comp(p, "CharacterDrop")["m_drops"][0]["m_levelMultiplierNotAmount"] = True  # a trophy: stars raise the chance only
        self.assertTrue(N.creature("Raider", p)["drops"][0]["levelChanceOnly"])
        self.assertIn("vfx_Poof", N.skipped_refs)
        self.assertEqual(c["tameable"]["food"], ["Fish"])

    def test_tameable_breeding_saddle_and_growth(self):
        t = N.creature("Raider", N.PREFABS["Raider"])["tameable"]
        self.assertEqual((t["searchRange"], t["eatRange"], t["alertRange"]), (8, 1.5, 7))
        self.assertFalse(t["startsTamed"])
        # the Sadle sits on a child object; its item comes from Tameable.m_saddleItem
        self.assertEqual(t["saddle"], {"item": "Saddle", "stamina": 150, "runDrain": 2, "swimDrain": 6,
                                       "regen": 0.3, "regenHungry": 0.15})
        self.assertEqual(t["procreation"], {"offspring": "Pup", "interval": 20, "range": 12, "max": 6,
                                            "partnerRange": 2, "pregnancyChance": 0.25, "pregnancyTime": 40,
                                            "lovePoints": 2, "minLevel": 0})
        self.assertTrue(t["flees"])
        self.assertEqual(N.creature("Raider", N.PREFABS["Raider"])["trample"],
                         {"speed": 4, "damages": {"blunt": 15, "chop": 25}, "interval": 3, "enemies": True,
                          "objects": True})
        self.assertIsNone(N.creature("Pup", N.PREFABS["Pup"])["trample"])
        self.assertEqual(N.creature("Pup", N.PREFABS["Pup"])["growTime"], 900)
        egg = N.item("Egg", N.PREFABS["Egg"])["hatch"]
        self.assertEqual(egg, {"creature": "Pup", "time": 500, "tamed": True, "fire": True, "roof": False,
                               "cover": None})  # no roof needed: no cover share either
        self.assertIsNone(N.item("Fish", N.PREFABS["Fish"])["hatch"])

    def test_creature_regen_time_only_when_not_default(self):
        self.assertIsNone(N.creature("Chief", N.PREFABS["Chief"])["regenTime"])
        self.assertEqual(N.creature("Chief_p2", N.PREFABS["Chief_p2"])["regenTime"], 1800)
        self.assertEqual(N.player()["dayLength"], 600)

    def test_creature_weak_spots(self):
        self.assertEqual(N.creature("Chief_p2", N.PREFABS["Chief_p2"])["weakSpots"], [
            {"name": "horn", "damageModifiers": {"blunt": "Weak"}},
            {"name": "gem", "damageModifiers": {"pierce": "VeryWeak", "spirit": "Immune"}, "count": 2}])
        self.assertEqual(N.creature("Chief", N.PREFABS["Chief"])["weakSpots"], [])

    def test_player_multiplayer_constants(self):
        self.assertEqual(N.player()["multiplayer"], {"range": 50, "maxPlayers": 3, "healthScalePerPlayer": 0.5,
                                                     "damageScalePerPlayer": 0.1})

    def test_player_is_not_a_creature(self):
        self.assertIsNone(N.creature("Player", N.PREFABS["Player"]))
        self.assertFalse(N.is_creature("Player"))
        self.assertTrue(N.is_creature("Raider"))

    def test_station_extension(self):
        tools = N.piece_tools()
        a = N.piece("Anvil", N.PREFABS["Anvil"], tools)
        self.assertEqual((a["extends"], a["station"], a["tools"]), ("Bench", "Bench", ["Hammer"]))
        b = N.piece("Bench", N.PREFABS["Bench"], tools)
        self.assertIsNone(b["extends"])
        self.assertEqual(b["craftingStation"]["buildRange"], 20)

    def test_processing_skips_incomplete_and_duplicate_conversions(self):
        p = N.processing("Kiln", N.PREFABS["Kiln"])
        self.assertEqual([(x["from"], x["to"], x["fuel"]) for x in p], [("Ore", "Ingot", "Wood")])
        kiln = json.loads(json.dumps(N.PREFABS["Kiln"]))  # no source item: made from the fuel (the Frigid Kiln)
        N.comp(kiln, "Smelter")["m_conversion"] = [{"m_from": None, "m_to": {"$ref": "Ingot"}}]
        self.assertEqual([(x["from"], x["fuel"], x.get("fuelOnly")) for x in N.processing("Kiln", kiln)],
                         [("Wood", "Wood", True)])

    def test_sources(self):
        self.assertIsNone(N.source("Boulder", N.PREFABS["Boulder"]))  # yields nothing
        self.assertIsNone(N.source("Wood", N.PREFABS["Wood"]))
        bush = N.source("Bush", N.PREFABS["Bush"])
        self.assertEqual((bush["kind"], bush["name"], bush["pickable"]["item"]), ("pickable", "Twig Bush", "Wood"))
        rock = N.source("OreRock", N.PREFABS["OreRock"])
        self.assertEqual(rock["minToolTier"], 2)

    def test_destructible_source(self):
        hive = N.source("WildHive", N.PREFABS["WildHive"])  # a destroyable object that isn't a Piece
        self.assertEqual((hive["kind"], hive["health"], [d["item"] for d in hive["drops"]["items"]]),
                         ("destructible", 20, ["Wood", "Ore"]))

    def test_pickable_item_source(self):
        t = N.source("Treasure", N.PREFABS["Treasure"])  # one random item; a 0..0 stack is the item's own
        self.assertEqual((t["kind"], t["pickable"]), ("pickable", {"oneOf": [{"item": "Wood", "min": 2, "max": 4},
                                                                              {"item": "Ore"}]}))
        self.assertEqual(N.source("Gift", N.PREFABS["Gift"])["pickable"], {"item": "Ore", "amount": 3})
        self.assertEqual(N.picked_items(t), {"Wood", "Ore"})

    def test_place_sources(self):
        sources = {s["id"]: s for n, p in N.PREFABS.items() if not p["isItem"] and (s := N.source(n, p))}
        N.place_sources(list(sources.values()))
        self.assertEqual(sources["Bush"]["biomes"], ["Meadows", "Swamp"])  # enabled vegetation, merged
        self.assertEqual(sources["OreRock"]["locations"][0], {"location": "Lair", "dungeon": False})
        self.assertEqual(sources["WildHive"]["locations"], [{"location": "Lair", "dungeon": True}])  # via a room
        # inactive in Lair: never placed; but under a RandomSpawn ancestor it is, with or without a netview's own
        self.assertEqual(sources["Treasure"]["locations"], [{"location": "Lair", "dungeon": False, "chance": 90}])
        self.assertNotIn("locations", sources["Gift"])  # disabled, RandomSpawn on itself
        # in an outdoor camp's rooms: which rooms, with the chance per room; not for a cave's rooms
        village = next(x for x in sources["OreRock"]["locations"] if x["location"] == "Village")
        self.assertEqual(village, {"location": "Village", "dungeon": True,
                                   "rooms": [{"room": "village_hut", "chance": 50}, {"room": "village_well"}]})
        self.assertTrue(all("rooms" not in x for x in sources["WildHive"]["locations"]))
        self.assertEqual(sources["Stub"]["placedBy"], ["Sapling"])
        self.assertEqual(sources["Glow"]["placedBy"], ["Lure"])
        self.assertNotIn("biomes", sources["Stub"])
        self.assertEqual(sources["Lode"]["foundWith"], ["Dowser"])  # sunk into the ground, with a beacon
        self.assertNotIn("foundWith", sources["Bush"])

    def test_place_pieces(self):
        pieces = [N.piece(n, p, N.piece_tools()) for n, p in N.PREFABS.items() if N.has(p, "Piece")]
        N.place_pieces(pieces)
        by = {p["id"]: p for p in pieces}
        self.assertEqual(by["piece_bench"]["locations"], [{"location": "Lair", "dungeon": False}])
        self.assertNotIn("locations", by["Bench"])  # not placed
        self.assertNotIn("locations", by["Anvil"])

    def test_tray_food_is_not_a_piece(self):
        tools = N.piece_tools()
        self.assertEqual(tools["Mead"], ["Feaster"])
        self.assertTrue(N.tray_food(N.piece("Mead", N.PREFABS["Mead"], tools)))  # the item itself, one material
        self.assertFalse(N.tray_food(N.piece("Platter", N.PREFABS["Platter"], tools)))
        self.assertFalse(N.tray_food(N.piece("Bench", N.PREFABS["Bench"], tools)))
        self.assertTrue(N.tray_food(N.piece("Feast", N.PREFABS["Feast"], tools)))

    def test_unplaced_sources_dont_count(self):
        items = [{"id": "Rock"}, {"id": "Seed"}]
        src = lambda i, **kw: {"id": i, "kind": "rock", "drops": {"items": [{"item": "Rock"}]}, **kw}
        self.assertEqual(N.reachable(items, [], [], [], [], [src("a")], [])[0], set())
        self.assertEqual(N.reachable(items, [], [], [], [], [src("a", biomes=["Meadows"])], [])[0], {"Rock"})
        stages = [src("log", becomes="stub"), {"id": "stub", "kind": "log", "drops": {"items": [{"item": "Seed"}]}}]
        self.assertEqual(N.reachable(items, [], [], [], [], stages, [])[0], set())
        stages[0]["locations"] = [{"location": "X", "dungeon": False}]
        self.assertEqual(N.reachable(items, [], [], [], [], stages, [])[0], {"Rock", "Seed"})  # a stage of a placed one

    def test_served_feast(self):  # eaten from the one set out with the Serving Tray: after its material and the tray
        items = [{"id": "Wood"}, {"id": "Meat"}, {"id": N.TRAY}, {"id": "Mat"}, {"id": "Feast", "servedFrom": "Mat"}]
        recipes = [{"item": N.TRAY, "enabled": True, "resources": [{"item": "Wood"}]},
                   {"item": "Mat", "enabled": True, "resources": [{"item": "Meat"}]}]
        sources = [{"id": "tree", "kind": "tree", "biomes": ["Meadows"], "drops": {"items": [{"item": "Wood"}]}},
                   {"id": "bush", "kind": "pickable", "biomes": ["Swamp"], "pickable": {"item": "Meat", "amount": 1}}]
        args = items, [], [], recipes, [], sources, []
        reach = N.reachable(*args)
        self.assertIn("Feast", reach[0])
        ways = {}
        got = {k: N.STAGES[v] for k, v in N.stages(*args, reach=reach, ways=ways)[0].items()}
        self.assertEqual(got["Feast"], "Swamp")
        self.assertEqual(ways["item"]["Feast"], {"how": "serve", "from": "Mat", "needs": [("item", "Mat", None), ("item", N.TRAY, None)]})
        self.assertNotIn("Feast", N.reachable([{"id": "Feast", "servedFrom": "Mat"}, {"id": "Mat"}], [], [], [], [], [], [])[0])

    def test_stages(self):
        src = lambda i, kind="rock", **kw: {"id": i, "kind": kind, **kw}
        drops = lambda *xs: {"items": [{"item": x} for x in xs]}
        items = [{"id": x} for x in ("Wood", "Ore", "Bar", "Sword", "Club", "Gem", "Coins", "Charm", "Chest", "Hammer",
                                      "Pebble")]
        items += [{"id": "Pick", "toolTier": 2, "damages": {"pickaxe": 10}}, {"id": "Axe", "toolTier": 3, "damages": {"chop": 9}},
                  {"id": "Bomb", "toolTier": 6, "toolHits": [{"toolTier": 6, "damages": {"blunt": 40}}]}]
        items += [{"id": x} for x in ("Ice", "Nugget", "Rubble", "Blood", "Scute")]
        pieces = [{"id": "bench", "enabled": True, "tools": ["Hammer"], "resources": [{"item": "Wood"}]},
                  {"id": "ext", "enabled": True, "tools": ["Hammer"], "extends": "bench", "resources": [{"item": "Bar"}]},
                  {"id": "smelter", "enabled": True, "tools": ["Hammer"], "resources": [{"item": "Wood"}]}]
        recipes = [{"item": "Hammer", "enabled": True, "resources": [{"item": "Wood"}]},
                   {"item": "Pick", "enabled": True, "station": "bench", "resources": [{"item": "Gem"}]},
                   {"item": "Axe", "enabled": True, "station": "bench", "resources": [{"item": "Wood"}]},
                   {"item": "Club", "enabled": True, "station": "bench", "resources": [{"item": "Wood"}]},
                   {"item": "Bomb", "enabled": True, "station": "bench", "resources": [{"item": "Wood"}]},
                   {"item": "Bar", "enabled": True, "upgradeOnly": True, "resources": [{"item": "Wood"}]},  # upgrades one
                   {"item": "Sword", "enabled": True, "station": "bench", "stationLevel": 2, "resources": [{"item": "Wood"}]}]
        procs = [{"station": "smelter", "from": "Ore", "to": "Bar"}]
        sources = [src("tree", "tree", biomes=["Meadows"], drops=drops("Wood")),
                   src("vein", biomes=["Meadows"], minToolTier=2, drops=drops("Ore"),  # the pick needs a Mountain gem
                       damageModifiers={"chop": "Immune", "blunt": "Immune"}),
                   src("pond", biomes=["Meadows"], drops=drops("Ice"), damageModifiers={  # tier 0, but only a pick hurts it
                       t: "Immune" for t in ("blunt", "slash", "pierce", "chop", "fire", "frost", "lightning", "poison", "spirit")}),
                   src("shell", biomes=["Meadows"], drops=drops("Scute"), damageModifiers={  # pickaxe, lightning
                       t: "Ignore" for t in ("blunt", "slash", "pierce", "chop", "fire", "frost", "poison", "spirit")}),
                   src("troll", biomes=["Meadows"], minToolTier=6, drops=drops("Nugget"), damageModifiers={"chop": "Immune"}),
                   src("wall", biomes=["Meadows"], minToolTier=7, drops=drops("Rubble")),  # nothing a player holds breaks it
                   src("chest", "container", locations=[{"location": "Peak"}], drops=drops("Gem")),
                   src("purse", "container", locations=[{"location": "Camp"}], drops=drops("Coins")),
                   src("wreck", "destructible", locations=[{"location": "Shore"}], drops=drops("Pebble")),
                   src("orb", "destructible", locations=[{"location": "Peak"}], startsEvent="Siege"),
                   src("core", "destructible", stopsEvent="siege", drops=drops("Blood")),  # the siege places it
                   {"id": "Vendor", "kind": "trader", "locations": [{"location": "Camp", "biomes": ["Meadows"]}],
                    "sells": [{"item": "Charm", "requiredKey": "defeated_boss"}],
                    "takes": [{"item": "Chest", "setsKey": "Quest1"}]}]
        creatures = [{"id": "Boss", "boss": True, "defeatKey": "defeated_boss", "drops": [{"item": "Chest"}]},
                     {"id": "Raider"}, {"id": "Ghost"}, {"id": "Giant"}, {"id": "Serpent"}]
        spawn_list = [{"creature": "Boss", "source": "location", "biomes": ["BlackForest"], "summon": {"item": "Wood", "amount": 2}},
                      {"creature": "Raider", "source": "raid", "biomes": ["Meadows"], "requiredGlobalKeys": ["defeated_boss"]},
                      {"creature": "Ghost", "source": "raid", "biomes": ["Meadows"], "requiredGlobalKeys": ["quest1"]},
                      {"creature": "Giant", "source": "world", "biomes": ["Meadows", "DeepNorth"], "requiredEvent": "siege"},
                      {"creature": "Serpent", "source": "world", "biomes": ["Ocean"]}]
        location_list = [{"id": "Peak", "biomes": ["Mountain"]}, {"id": "Camp", "biomes": ["Meadows"]},
                         {"id": "Shore", "biomes": ["Swamp", "Ocean"]}]
        args = items, creatures, pieces, recipes, procs, sources, spawn_list, location_list
        reach = tuple(set(d) for d in N.stages(*args))
        self.assertEqual(reach, N.reachable(*args[:-1]))  # the first pass: soft requirements don't count
        got = {k: N.STAGES[v] for d in N.stages(*args, reach=reach) for k, v in d.items()}
        self.assertEqual(got["Wood"], "Meadows")
        self.assertEqual(got["Club"], "Meadows")
        self.assertEqual(got["Ore"], "Mountain")  # Meadows rock, but only the Mountain pick can mine it
        self.assertEqual(got["Bar"], "Mountain")
        self.assertEqual(got["Sword"], "Mountain")  # bench level 2 needs the extension, which costs Bar
        self.assertEqual(got["Boss"], "BlackForest")
        self.assertEqual(got["Raider"], "Swamp")  # a boss's key opens the next stage
        self.assertEqual(got["Charm"], "Swamp")
        self.assertEqual(got["Chest"], "Swamp")  # a boss's drop belongs to the stage it opens
        self.assertEqual(got["Ghost"], "Swamp")  # the key comes from handing over the Boss's chest
        self.assertEqual(got["Giant"], "Mountain")  # its event starts when the orb on the Peak is destroyed
        self.assertEqual(got["Serpent"], "Meadows")  # the open sea counts from the start
        self.assertEqual(got["Pebble"], "Swamp")  # a shore location: Ocean next to land is that land's shore
        self.assertEqual(got["Ice"], "Mountain")  # the Mountain pick, though the rock has no minimum tier
        self.assertEqual(got["Scute"], "Mountain")  # bare hands deal only blunt, not lightning
        self.assertEqual(got["Nugget"], "Meadows")  # the bomb's explosion has the tier
        self.assertNotIn("Rubble", got)
        self.assertEqual(got["Blood"], "Mountain")  # the siege's core: the siege starts at the Peak
        ways = {}
        N.stages(*args, reach=reach, ways=ways)
        way = lambda kind, k: (ways[kind][k]["how"], ways[kind][k].get("from"), ways[kind][k]["needs"])
        self.assertEqual(way("item", "Sword"), ("craft", None, [("item", "Wood", None), ("piece", "bench", None),
                                                               ("piece", "ext", None)]))  # level 2: an extension
        self.assertEqual(way("item", "Bar"), ("process", "smelter", [("item", "Ore", None), ("piece", "smelter", None)]))
        self.assertEqual(way("item", "Ore"), ("source", "vein", [("item", "Pick", None)]))  # the tool that mines it
        self.assertEqual(way("creature", "Raider")[2], [("creature", "Boss", None)])  # the boss that sets its key
        self.assertEqual(way("item", "Charm"), ("trader", "Vendor", [("item", "Coins", None), ("creature", "Boss", None)]))
        self.assertEqual(way("item", "Pebble")[0], "source")  # loot, recorded as a source
        self.assertEqual(way("item", "Nugget"), ("source", "troll", [("item", "Bomb", None)]))
        self.assertEqual(way("creature", "Boss")[2], [("item", "Wood", 2)])  # its offering

        N.STAGE_OVERRIDES["Club"] = "Plains"
        try:
            got = N.stages(*args, reach=reach)[0]
            self.assertEqual(N.STAGES[got["Club"]], "Plains")
        finally:
            del N.STAGE_OVERRIDES["Club"]
        for e in items + creatures + pieces:
            e.pop("stage", None)
        N.mark_stages(*args)
        self.assertEqual({i["id"]: i.get("stage") for i in items}["Sword"], "Mountain")

    def test_dungeon_key(self):
        # what a location's dungeon holds is behind its door's key; outside it isn't
        items = [{"id": "Key"}, {"id": "Scrap"}, {"id": "Moss"}, {"id": "Pick", "toolTier": 1, "damages": {"pickaxe": 5}}]
        immune = {t: "Immune" for t in ("blunt", "slash", "pierce", "chop", "fire", "frost", "lightning", "poison", "spirit")}
        sources = [{"id": "chest", "kind": "container", "locations": [{"location": "Peak"}], "drops": {"items": [{"item": "Key"}]}},
                   {"id": "pile", "kind": "rock", "locations": [{"location": "Crypt", "dungeon": True}],
                    "damageModifiers": immune, "drops": {"items": [{"item": "Scrap"}]}},
                   {"id": "tuft", "kind": "pickable", "locations": [{"location": "Crypt"}], "pickable": {"item": "Moss"}}]
        recipes = [{"item": "Pick", "enabled": True, "resources": [{"item": "Moss"}]}]
        spawn_list = [{"creature": "Draugr", "source": "dungeon", "location": "Crypt", "biomes": ["Swamp"]}]
        location_list = [{"id": "Peak", "biomes": ["Mountain"]}, {"id": "Crypt", "biomes": ["Swamp"], "key": "Key"}]
        args = items, [{"id": "Draugr"}], [], recipes, [], sources, spawn_list, location_list
        reach = tuple(set(d) for d in N.stages(*args))
        self.assertIn("Scrap", reach[0])  # soft: the key never makes it unreachable
        ways = {}
        got = {k: N.STAGES[v] for d in N.stages(*args, reach=reach, ways=ways) for k, v in d.items()}
        self.assertEqual((got["Scrap"], got["Draugr"], got["Moss"]), ("Mountain", "Mountain", "Swamp"))
        self.assertEqual(ways["item"]["Scrap"]["needs"], [("item", "Key", None), ("item", "Pick", None)])  # key and tool
        self.assertEqual(ways["creature"]["Draugr"]["needs"], [("item", "Key", None)])
        self.assertEqual(ways["item"]["Moss"]["needs"], [])  # outside the dungeon

    def test_found_with(self):
        # a buried vein waits for the item that finds it; a tool still breaks it
        items = [{"id": "Bone"}, {"id": "Ore"}, {"id": "Pick", "toolTier": 1, "damages": {"pickaxe": 5}}]
        sources = [{"id": "chest", "kind": "container", "locations": [{"location": "Peak"}], "drops": {"items": [{"item": "Bone"}]}},
                   {"id": "vein", "kind": "rock", "biomes": ["Meadows"], "foundWith": ["Bone"], "drops": {"items": [{"item": "Ore"}]},
                    "damageModifiers": {t: "Immune" for t in N.DAMAGE_TYPES if t != "pickaxe"}}]
        recipes = [{"item": "Pick", "enabled": True, "resources": []}]
        args = items, [], [], recipes, [], sources, [], [{"id": "Peak", "biomes": ["Mountain"]}]
        reach = tuple(set(d) for d in N.stages(*args))
        ways = {}
        self.assertEqual(N.STAGES[N.stages(*args, reach=reach, ways=ways)[0]["Ore"]], "Mountain")
        self.assertEqual(ways["item"]["Ore"]["needs"], [("item", "Bone", None), ("item", "Pick", None)])

    def test_any_one_ingredient(self):
        # a recipe that takes any one of its resources: the earliest one is enough
        items = [{"id": "Minnow"}, {"id": "Pike"}, {"id": "Fillet"}]
        sources = [{"id": "pond", "kind": "pickable", "biomes": ["Meadows"], "pickable": {"item": "Minnow"}},
                   {"id": "lake", "kind": "pickable", "biomes": ["Mountain"], "pickable": {"item": "Pike"}}]
        recipes = [{"id": "R", "item": "Fillet", "enabled": True, "anyOneIngredient": True,
                    "resources": [{"item": "Pike", "amount": 1}, {"item": "Minnow", "amount": 1}]}]
        args = items, [], [], recipes, [], sources, [], []
        reach = tuple(set(d) for d in N.stages(*args))
        ways = {}
        self.assertEqual(N.STAGES[N.stages(*args, reach=reach, ways=ways)[0]["Fillet"]], "Meadows")
        self.assertEqual(ways["item"]["Fillet"], {"how": "craft", "from": "R", "needs": [("item", "Minnow", 1)]})

    def test_usage_tags(self):
        self.assertEqual(N.usage_tags("Building, Roof"), ["Building", "Roofing"])  # the build menu's labels
        self.assertEqual(N.usage_tags(0x80 | 0x2), ["Crafting", "Furniture"])  # a number: menu order
        self.assertEqual(N.usage_tags("0"), [])  # in no build menu
        self.assertEqual(N.usage_tags(None), [])

    def test_effect_stages(self):
        items = [N.item(n, p) for n, p in N.PREFABS.items() if p["isItem"]]
        N.guardian_powers(items)
        by = {i["id"]: i for i in items}
        self.assertEqual(by["Shard"]["guardianPower"], "SE_Ward")  # the GuardStone's ItemStand takes it
        self.assertEqual(by["Bite"]["attackEffect"], "SE_Stun")
        by["Shard"]["stage"], by["Mead"]["stage"] = "Mountain", "Meadows"
        creatures = [{"id": "Raider", "attacks": ["Bite"], "stage": "Swamp"}]  # Bite is internal: its carrier counts
        effects = [{"id": x} for x in ("SE_Ward", "SE_Stun", "SE_Fizz", "SE_Wet")]
        N.effect_stages(effects, items, creatures)
        self.assertEqual([e.get("stage") for e in effects], ["Mountain", "Swamp", "Meadows", None])

    def test_ways_dont_cycle(self):
        # a crop: the planted piece (a placed item, rank 1) costs the item that a picked bush (rank 2) gives first
        items, sources = [{"id": "Kale"}], [{"id": "bush", "kind": "pickable", "biomes": ["Meadows"],
                                              "pickable": {"item": "Kale"}}]
        pieces = [{"id": "Kale", "enabled": True, "tools": [], "resources": [{"item": "Kale"}]}]
        pieces[0]["tools"] = ["Kale"]  # buildable; the tool is the seed itself
        args = items, [], pieces, [], [], sources, []
        reach = tuple(set(d) for d in N.stages(*args))
        ways = {}
        N.stages(*args, reach=reach, ways=ways)
        self.assertEqual(ways["item"]["Kale"]["how"], "source")  # not "piece": that way needs Kale itself
        self.assertEqual(ways["piece"]["Kale"]["needs"], [("item", "Kale", None)] * 2)

    def test_offspring_egg_is_reached(self):
        items, spawn_list = [{"id": "Egg"}], [{"creature": "Egg", "source": "offspring", "parent": "Hen"}]
        spawn_list.append({"creature": "Hen", "source": "world"})
        self.assertIn("Egg", N.reachable(items, [{"id": "Hen"}], [], [], [], [], spawn_list)[0])
        self.assertNotIn("Egg", N.reachable(items, [{"id": "Hen"}], [], [], [], [], spawn_list[:1])[0])

    def test_summons_and_phases(self):
        # projectile -> SpawnAbility (a non-networked prefab, from subprefabs/), and the attack's prefab being the ability
        self.assertEqual(self.spawns("summon"), [{"creature": "Imp", "source": "summon", "item": "Rod"},
                                                 {"creature": "Sprite", "source": "summon", "item": "Wand"}])
        self.assertEqual(self.spawns("phase"), [{"creature": "Chief_p2", "source": "phase", "parent": "Chief"},
                                                {"creature": "Shade", "source": "phase", "parent": "Chief"}])  # death burst

    def test_aggravatable(self):
        imp = N.creature("Imp", N.PREFABS["Imp"])
        self.assertEqual((imp["aggravatable"], imp["guardHits"]), (True, 5))
        self.assertIsNone(N.creature("Raider", N.PREFABS["Raider"])["guardHits"])

    def test_summon_staffs(self):
        rod = N.item("Rod", N.PREFABS["Rod"])["summons"]  # through the projectile; Wood isn't a creature
        self.assertEqual(rod, {"creatures": ["Imp"], "max": 2, "perQuality": False, "skill": None, "skillDamage": 0})
        wand = N.item("Wand", N.PREFABS["Wand"])["summons"]  # a Tameable summon: each player's capped at the quality
        self.assertEqual(wand, {"creatures": ["Sprite"], "max": 10, "perQuality": True, "skill": "BloodMagic", "skillDamage": 0.02})
        self.assertIsNone(N.item("Sword", N.PREFABS["Sword"])["summons"])

    def test_alt_biome_spawns(self):
        alt = [s for s in self.spawns("world") if s.get("altBiome")]
        self.assertEqual([(s["creature"], s["altBiome"], s["biomes"]) for s in alt], [("Moth", "Moths", ["Meadows"])])

    def test_alt_biomes(self):
        self.assertEqual(N.prune(N.alt_biomes()), [{  # the disabled alt is left out
            "id": "Moths", "biomes": ["Meadows", "Swamp"], "chance": 25, "min": 1, "max": 4, "minDistance": 800,
            "size": [40, 150], "height": [30, 10000], "incompatible": ["Off"], "levelUpMultiplier": 2,
            "spawns": ["Moth"],  # Pup's spawn has no biome in common with the alt
            "blocksSpawns": ["Raider"],  # by spawn entry name
            "vegetation": ["Bush"], "blocksVegetation": ["Root"],  # by vegetation name; Bush is added back
            "locations": ["Stash"], "blocksLocations": ["Camp"],
            "addEnvironments": ["Mist"], "blocksEnvironments": ["Clear"]}])

    def test_offering_of_a_group(self):
        lair = {s["creature"]: s for s in self.spawns("location") if s["location"] == "Lair"}
        self.assertEqual(lair["Singer"]["summon"], {"item": "Wood", "amount": 2})  # children named after a creature prefab; 2 placed stands

    def test_creature_piece_is_reached_when_buildable(self):
        creatures, pieces = [{"id": "Dummy"}], [{"id": "Dummy", "enabled": True, "tools": ["Hammer"], "resources": []}]
        self.assertEqual(N.reachable([], creatures, pieces, [], [], [], [])[1], {"Dummy"})
        self.assertEqual(N.reachable([], creatures, [{**pieces[0], "tools": []}], [], [], [], [])[1], set())

    def test_dlc_is_not_reached(self):  # #75: DLCMan.IsDLCInstalled gates crafting and building
        items, recipes = [{"id": "Cape"}, {"id": "Tankard", "dlc": "beta"}], [
            {"item": i, "enabled": True, "resources": []} for i in ("Cape", "Tankard")]
        pieces = [{"id": "Statue", "enabled": True, "tools": ["Hammer"], "resources": [], "dlc": "beta"}]
        self.assertEqual(N.reachable(items, [], pieces, recipes, [], [], []), ({"Cape"}, set(), set()))
        self.assertEqual(N.reachable(items, [], [{**pieces[0], "dlc": None}], recipes, [], [], [])[2], {"Statue"})

    def test_summon_and_phase_need_their_parent(self):
        items, creatures = [{"id": "Rod"}], [{"id": "Imp"}, {"id": "A"}, {"id": "B"}, {"id": "C"}]
        spawn_list = [{"creature": "Imp", "source": "summon", "item": "Rod"},
                      {"creature": "C", "source": "phase", "parent": "B"},
                      {"creature": "B", "source": "phase", "parent": "A"},
                      {"creature": "Imp", "source": "summon", "parent": "Imp2"}]
        reached = lambda sp: N.reachable(items, creatures, [], [], [], [], sp)[1]
        self.assertEqual(reached(spawn_list), set())
        self.assertEqual(reached(spawn_list + [{"creature": "A", "source": "world"}]), {"A", "B", "C"})  # chained phases
        recipes = [{"item": "Rod", "enabled": True, "resources": []}]
        self.assertEqual(N.reachable(items, creatures, [], recipes, [], [], spawn_list)[1], {"Imp"})

    def test_lures(self):
        self.assertEqual(N.piece("Lure", N.PREFABS["Lure"], {})["lures"],
                         {"source": "Glow", "interval": 20, "chance": 0.25, "max": 2, "area": 8, "night": True,
                          "maxCover": 0.5})
        self.assertIsNone(N.piece("Hive", N.PREFABS["Hive"], {})["lures"])

    def test_plant(self):
        self.assertEqual(N.piece("Sapling", N.PREFABS["Sapling"], {})["plant"],
                         {"time": [100, 150], "biomes": ["Meadows"], "cultivated": True, "shieldIn": [], "space": 0.5,
                          "vineSpace": 0, "attach": 0, "dies": False, "vine": None})
        creeper = N.piece("CreeperSapling", N.PREFABS["CreeperSapling"], {})["plant"]
        self.assertEqual((creeper["shieldIn"], creeper["attach"]), (["Mountain"], 2))  # too cold without a shield
        self.assertEqual({k: creeper["vine"][k] for k in ("interval", "directions", "berries", "health")},
                         {"interval": 60, "directions": ["left", "right", "up"], "berries": 0, "health": 20})
        self.assertIsNone(N.source("Creeper", N.PREFABS["Creeper"]))  # never bears berries
        self.assertIsNone(N.piece("Bench", N.PREFABS["Bench"], {})["plant"])

    def test_produces(self):
        hive = N.piece("Hive", N.PREFABS["Hive"], {})["produces"]
        self.assertEqual(hive, {"item": "Nectar", "secPerUnit": 600, "max": 4, "biomes": ["Meadows", "BlackForest"]})
        tap = N.piece("Tap", N.PREFABS["Tap"], {})["produces"]
        self.assertEqual((tap["item"], tap["connectsTo"]), ("Ichor", {"id": "Root", "biomes": ["Mountain", "Swamp"]}))
        self.assertEqual(N.piece("Tap2", N.PREFABS["Tap2"], {})["produces"]["connectsTo"], {"id": "Root2", "biomes": []})
        self.assertIsNone(N.piece("Bench", N.PREFABS["Bench"], {})["produces"])

    def test_status_effect_diffs_against_defaults(self):
        defaults = {d["type"]: d["fields"] for d in N.load("status_effect_defaults.json")}
        e = N.status_effect(N.load("status_effects.json")[0], defaults)
        self.assertEqual(e["name"], "Fizzy")
        self.assertEqual(e["duration"], 300)
        # changed gameplay fields only; presentation (startMessage, icon, name) never in stats
        self.assertEqual(set(e["stats"]), {"mods", "healthRegenMultiplier", "percentigeDamageModifiers"})
        self.assertEqual(e["stats"]["mods"], {"poison": "Resistant"})
        self.assertEqual(e["stats"]["percentigeDamageModifiers"], {"fire": 0.1})

    def test_biomes(self):
        self.assertEqual(N.biomes("Meadows, BlackForest"), ["Meadows", "BlackForest"])
        self.assertEqual(N.biomes("None"), [])
        self.assertEqual(N.biomes("10"), ["Swamp", "BlackForest"])
        self.assertEqual(len(N.biomes("-1")), len(N.BIOME_BITS))
        self.assertEqual(N.biomes("All"), N.biomes("-1"))

    def spawns(self, source):
        return [N.prune(s) for s in N.spawns() if s["source"] == source]

    def test_world_spawns(self):
        s = self.spawns("world")
        self.assertEqual(len(s), 6)  # disabled, devDisabled and non-creature spawners dropped; a fish is kept, so is the alt biome's Moth
        self.assertEqual([x["requiredEvent"] for x in s if x.get("requiredEvent")], ["siege"])
        self.assertEqual((s[0]["creature"], s[0]["biomes"]), ("Raider", ["Meadows", "BlackForest"]))
        self.assertEqual((s[0]["levelUpChance"], s[0]["levelUpDistance"]), (25, 500))  # SpawnSystem.GetLevelUpChance
        self.assertNotIn("levelUpChance", N.prune(s[1]))  # -1: the default 10
        self.assertEqual(s[1]["creature"], "Raider")  # placed via Spawner_Raider
        self.assertEqual(len(s[1]["biomes"]), len(N.BIOME_BITS))

    def test_raid_spawns(self):
        [r] = self.spawns("raid")  # disabled event and effect prefab dropped
        self.assertEqual((r["creature"], r["event"], r["message"]), ("Raider", "army_test", "Something stirs"))
        self.assertEqual(r["biomes"], ["Meadows", "Swamp"])  # the event's biome, not the spawner's
        self.assertEqual(r["levels"], [1, 2])
        self.assertNotIn("levelUpChance", N.prune(r))  # 0 doesn't override: still 10

    def test_raids(self):
        r = N.raids()
        self.assertEqual((r["intervalMin"], r["chance"]), (30, 10))
        [e] = r["events"]  # disabled and non-random (boss fight) events dropped
        self.assertEqual((e["id"], e["biomes"], e["duration"], e["nearBaseOnly"]), ("army_test", ["Meadows", "Swamp"], 90, True))
        self.assertEqual(e["notRequiredGlobalKeys"], ["defeated_chief"])
        self.assertEqual((e["player"]["notKnownItems"], e["player"]["notKeys"]), (["Ore"], ["GP_Chief"]))

    def test_player_base_piece(self):
        tools = N.piece_tools()
        bench = N.piece("Bench", N.PREFABS["Bench"], tools)
        self.assertEqual(bench["playerBase"], {"radius": 20, "height": 200})  # EffectArea on a child, flags "Heat, PlayerBase"
        self.assertEqual(bench["areas"], [{"kind": "build", "radius": 20, "perExtension": None},
                                          {"kind": "heat", "radius": 20}])  # the same EffectArea is also Heat
        self.assertIsNone(N.piece("Anvil", N.PREFABS["Anvil"], tools)["playerBase"])
        self.assertIsNone(N.piece("Pyre", N.PREFABS["Pyre"], tools)["playerBase"])  # scale 0

    def test_player_base_conditions(self):
        tools = N.piece_tools()
        self.assertEqual(N.piece("Torch", N.PREFABS["Torch"], tools)["playerBase"], {"radius": 20, "builtOnly": True})
        self.assertIsNone(N.piece("CampFire", N.PREFABS["CampFire"], tools)["playerBase"])  # not buildable
        self.assertEqual(N.piece("Candle", N.PREFABS["Candle"], tools)["playerBase"], {"radius": 10, "when": "fuel"})

    def test_piece_areas(self):
        dome = N.piece("Dome", N.PREFABS["Dome"], N.piece_tools())
        self.assertEqual(dome["playerBase"], {"radius": 10})  # the disabled 30 m capsule doesn't count; scale 0.5
        self.assertEqual(dome["areas"], [
            {"kind": "shield", "radius": 25},
            {"kind": "noMonsters", "radius": 25},  # 0.5 × 2 × the dome's radius
            {"kind": "spacing", "radius": 15, "pieces": ["Dome"]},
            {"kind": "mist", "radius": 12}])

    def test_location_spawns(self):
        s = {(x["creature"], x["location"]): x for x in self.spawns("location")}
        self.assertEqual(set(s), {("Raider", "Camp"), ("Pup", "Camp"), ("Chief", "Lair"),
                          ("Raider", "Lair"), ("Pup", "Lair"), ("Singer", "Lair"), ("Raider_Ranged", "Stash")})  # Ruin disabled; Lair: a Spawner_ and a creature instance
        camp = s["Raider", "Camp"]
        self.assertEqual(camp["biomes"], ["Swamp", "Plains"])
        self.assertEqual(camp["levels"], [1, 3])  # merged; swapped min/max fixed
        self.assertTrue(camp["respawning"])
        self.assertEqual(s["Chief", "Lair"]["summon"], {"item": "Ore", "amount": 3})

    def test_offering_item_stands(self):
        f = {"m_useItemStands": True, "m_itemStandPrefix": "CupHolder", "m_bossItem": None, "m_bossItems": 3}
        inst = [{"prefab": "CupHolder", "path": "a"}, {"prefab": "CupHolder", "path": "b (1)"},
                {"prefab": "CupHolder", "path": "c", "inactive": True}, {"prefab": "GuardStone", "path": "d"}]
        self.assertEqual(N.offering(f, inst), {"item": "Wood", "amount": 2})  # m_bossItems ignored; item from the stand
        self.assertEqual(N.offering({**f, "m_useItemStands": False, "m_bossItem": {"$ref": "Ore"}}, inst), {"item": "Ore", "amount": 3})

    def test_dungeon_spawns(self):
        [d] = self.spawns("dungeon")  # Crypt room and disabled room don't match the Cave generator
        self.assertEqual((d["creature"], d["location"], d["biomes"], d["levels"]), ("Pup", "Lair", ["Mountain"], [1, 2]))

    def test_location_containers(self):
        by = {c["name"]: c for c in N.location_containers()}  # empty table dropped; one source per name + table
        self.assertEqual(set(by), {"Strongbox", "$piece_other", "Crate", "$piece_stash", "Loot chest"})  # Crate: a placed prefab's Container
        box = by["Strongbox"]
        self.assertEqual(box["kind"], "container")
        self.assertEqual([d["item"] for d in box["drops"]["items"]], ["Gem", "Wood"])
        # in Camp and, as a dungeon room, in Lair; Ruin is disabled, the Crypt room's theme doesn't match Lair
        self.assertEqual([(x["location"], x["dungeon"]) for x in box["locations"]], [("Camp", False), ("Lair", True)])
        self.assertEqual(len({c["id"] for c in N.location_containers()}), 5)
        # two RandomSpawn copies, 40% and 50%: one Lair has at least one 70% of the time; no chance = always there
        self.assertEqual(by["Crate"]["locations"], [{"location": "Lair", "dungeon": False, "chance": 70}])
        self.assertNotIn("chance", by["Strongbox"]["locations"][0])
        self.assertNotIn("chance", by["Strongbox"]["locations"][1])  # dungeon rooms: never recorded
        many = {"instances": [{"prefab": "Wall", "path": f"w ({n})", "randomSpawn": {"chance": 66}} for n in range(22)]
                 + [{"prefab": "Lamp", "path": "l", "randomSpawn": {"chance": 50}},
                    {"prefab": "Lamp", "path": "l (1)", "randomSpawn": {"chance": 50}}]}
        self.assertEqual(N.place_chances(many), {"Lamp": 75})  # 1 - 0.34^22 rounds to 100: always there

    def test_fishing(self):
        [f] = N.fishing(N.spawns())
        self.assertEqual((f["id"], f["kind"], f["name"], f["biomes"]), ("Fish", "fishing", "Glimfish", ["Ocean"]))
        self.assertEqual(f["baits"], [{"item": "Wood", "chance": 1}])
        self.assertEqual([d["item"] for d in f["drops"]["items"]], ["Pearl"])

    def test_traders(self):
        [t] = N.traders()  # the id is the last path segment; the item-less vfx entry is skipped
        self.assertEqual((t["id"], t["kind"], t["name"]), ("Vendor", "trader", "Old Vendor"))
        self.assertEqual(t["sells"], [{"item": "Charm", "stack": 2, "price": 50, "requiredKey": "defeated_chief"}])
        self.assertEqual(t["upgrades"], [{"name": "Big Satchel", "tooltip": "A roomy bag.", "price": 500,  # no item, a buy key
                                          "requiredKey": "defeated_chief", "buyKey": "satchel1",
                                          "increment": {"key": "invrows", "amount": 1}}])
        self.assertEqual(t["locations"], [{"location": "Market", "biomes": ["Meadows"]}])

    def test_spawn_counts(self):
        loc = {"components": [
            {"type": "CreatureSpawner", "path": "a", "fields": {"m_creaturePrefab": {"$ref": "Raider"}}},
            {"type": "CreatureSpawner", "path": "b", "fields": {"m_creaturePrefab": {"$ref": "Raider"}}},
            {"type": "CreatureSpawner", "path": "c", "fields": {"m_creaturePrefab": {"$ref": "Raider"}}},
            {"type": "SpawnArea", "path": "d", "fields": {"m_maxNear": 4, "m_prefabs": [{"m_prefab": {"$ref": "Pup"}}]}}],
            "instances": [{"prefab": "Spawner_Raider", "path": "b", "randomSpawn": {"chance": 33}},
                          {"prefab": "Spawner_Raider", "path": "c", "inactive": True},  # never created
                          {"prefab": "Pup", "path": "e", "randomSpawn": {"chance": 50}}]}  # placed directly
        got = N.spawn_counts(loc)
        self.assertEqual(N.prune(got["Raider"]), {"min": 1, "max": 2, "mean": 1.3})
        self.assertEqual(N.prune(got["Pup"]), {"max": 1, "mean": 0.5, "atOnce": 4})

    def test_location_placement(self):
        loc = {x["id"]: x for x in N.locations()}
        p = loc["Market"]["placement"]
        self.assertEqual((p["quantity"], p["unique"], p["biomeArea"], p["minDistance"], p["maxDistance"]),
                         (5, True, "Median", 1000, 4000))
        self.assertIsNone(loc["Camp"]["placement"]["biomeArea"])  # Everything: no restriction
        p = loc["Lair"]["placement"]
        self.assertEqual((p["minDistance"], p["maxDistance"]), (600, 3000))
        self.assertEqual((p["altitude"], p["terrainDelta"], p["radius"], p["group"], p["forest"], p["vegetation"],
                          p["clearArea"]), ([4, 100], [0, 4], 20, "Lairs", [0.5, 1.2], [0, 0.8], True))
        self.assertIsNone(p["surroundCheck"])
        p = N.prune(loc["Village"]["placement"])
        self.assertNotIn("altitude", p)  # -1000..1000: no limit
        self.assertNotIn("vegetation", p)  # 0..1: no limit
        self.assertEqual((p["centerFirst"], p["surroundCheck"], p["maxDistanceFromSimilar"], p["groupMax"]),
                         (True, {"distance": 20, "layers": 2, "betterThanAverage": 0.5}, 300, "Lairs"))

    def test_dungeons(self):
        locs = N.locations()
        ids = {"WildHive", "Altar", "Pup", "OreRock"}
        rooms = {r["id"]: r for r in N.prune(N.dungeons(locs, ids))}
        loc = {x["id"]: N.prune(x) for x in locs}
        self.assertTrue(loc["Lair"]["interior"])
        self.assertEqual(loc["Lair"]["dungeon"], {"minRooms": 3, "maxRooms": 9, "requiredRooms": ["cave_a"],
                                                  "minRequired": 1, "weighted": True,
                                                  "rooms": ["cave_a", "cave_door"]})  # not disabled or other themes
        self.assertNotIn("dungeon", loc["Village"])  # a camp: rooms in the open
        self.assertEqual(set(rooms), {"cave_a", "cave_door"})
        self.assertEqual(rooms["cave_door"], {"id": "cave_door", "role": "entrance"})
        a = rooms["cave_a"]
        self.assertEqual(a["weight"], 3)
        self.assertEqual([c["id"] for c in a["contains"]][:3], ["Altar", "WildHive", "Pup"])  # placed, then spawned
        self.assertTrue(a["contains"][3]["id"].startswith("container_"))  # its loot chest

    def test_revealed_by(self):
        locs = N.locations()
        N.revealed_by(locs)
        loc = {x["id"]: N.prune(x) for x in locs}
        self.assertEqual(loc["Lair"]["revealedBy"], [{"name": "Vegvisir", "location": "Village", "chance": 25}])
        self.assertEqual(loc["Market"]["revealedBy"], [
            {"name": "Vegvisir", "location": "Lair", "dungeon": True, "rooms": [{"room": "cave_a", "chance": 20}]},
            {"name": "Map Table", "location": "Village", "all": True}])  # every copy; always there
        self.assertNotIn("revealedBy", loc["Village"])  # its own table pointing at itself
        self.assertNotIn("revealedBy", loc["Camp"])

    def test_location_name(self):
        loc = {x["id"]: x.get("name") for x in N.locations()}
        self.assertEqual(loc["Lair"], "Chief's Lair")  # an entrance Teleport's enter text
        self.assertEqual(loc["Stash"], "Hidden Stash")  # Location.m_discoverLabel
        self.assertIsNone(loc["Camp"])  # no name: the site shows the prefab's

    def test_upgrader_items(self):
        items = [N.item(x, N.PREFABS[x]) for x in ("Fish", "Wood")]
        N.upgrader_items(items, [N.recipe(r) for r in N.load("recipes.json")])
        self.assertEqual(items[0]["upgrader"], {"chance": 0.5, "breakChance": 1, "breakReturn": 0.25})
        self.assertNotIn("upgrader", items[1])  # a normal cost, not an upgrader resource

    def test_offspring(self):
        self.assertEqual([s["parent"] for s in self.spawns("offspring")], ["Raider", "Raider_Ranged", "Raider_sleeping"])
        self.assertEqual(self.spawns("egg"), [{"creature": "Pup", "source": "egg", "item": "Egg"}])
        self.assertEqual(self.spawns("growup"), [{"creature": "Raider", "source": "growup", "parent": "Pup"}])


class EnemyOnly(FixtureCase):
    def flags(self):
        items = [i for n, p in N.PREFABS.items() if p["isItem"] and (i := N.item(n, p))]
        creatures = [c for n, p in N.PREFABS.items() if (c := N.creature(n, p))]
        recipes = [N.recipe(r) for r in N.load("recipes.json")]
        procs = [x for n, p in N.PREFABS.items() for x in N.processing(n, p)]
        sources = [s for n, p in N.PREFABS.items() if not p["isItem"] and (s := N.source(n, p))]
        N.place_sources(sources)
        pieces = [x for n, p in N.PREFABS.items() if (x := N.piece(n, p, {}))]
        N.mark_enemy_only(items, creatures, recipes, procs, sources, pieces)
        return {i["id"] for i in items if i.get("enemyOnly")}

    def test_flags(self):
        flagged = self.flags()
        self.assertIn("FW_Helmet", flagged)    # carried by Raider, unobtainable
        self.assertIn("SP_Helmet", flagged)    # prefixed copy of craftable Helmet, same name
        self.assertNotIn("SP_Sword", flagged)  # different name: not a copy
        self.assertNotIn("Fish", flagged)      # unobtainable here, but not enemy gear
        self.assertNotIn("Bite", flagged)      # internal, handled separately
        self.assertNotIn("Helmet", flagged)


class Unobtainable(FixtureCase):
    def flagged(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"MIMIR_STEAM_BUILDID": "1"}):
            out = Path(tmp) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                N.main([str(self.raw), str(out)])
            entries = [e for f in ("items", "creatures", "pieces")
                       for e in json.loads((out / f"{f}.json").read_text(encoding="utf-8"))]
        N.setup(self.raw, self.out)
        return {e["id"] for e in entries if e.get("unobtainable")}

    def test_flags(self):
        flagged = self.flagged()
        self.assertIn("Wisp", flagged)       # never spawns
        self.assertIn("Dust", flagged)       # from a tap whose root isn't in the world
        self.assertNotIn("Mystery", flagged)  # internal (no icon): hidden already, not flagged twice
        self.assertNotIn("FW_Helmet", flagged)  # enemyOnly, likewise
        for x in ("Fish", "Chief", "Sword", "Gem", "Charm", "Shard", "Sapling", "Raider_Ranged"):
            self.assertNotIn(x, flagged)

    def test_reachable(self):
        items, creatures, pieces = (
            [x for n, p in N.PREFABS.items() if (x := f(n, p))]
            for f in (lambda n, p: p["isItem"] and N.item(n, p), N.creature, lambda n, p: N.piece(n, p, N.piece_tools())))
        recipes = [N.recipe(r) for r in N.load("recipes.json")]
        procs = [x for n, p in N.PREFABS.items() for x in N.processing(n, p)]
        sources = [s for n, p in N.PREFABS.items() if not p["isItem"] and (s := N.source(n, p))]
        N.place_sources(sources)
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources, N.spawns())  # without fishing
        self.assertTrue({"Wood", "Ore", "Ingot", "Sword", "Helmet"} <= got)  # source -> smelt -> craft (upgrader ignored)
        self.assertNotIn("Mead", got)  # needs Fish, which nothing yields
        self.assertNotIn("Gem", got)
        self.assertIn("Shard", got)  # the placed Altar breaks into it (m_spawnWhenDestroyed)
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources + N.location_containers(), N.spawns())
        self.assertIn("Gem", got)  # found in a chest
        fish = N.fishing(N.spawns())
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources + fish, N.spawns())
        self.assertTrue({"Fish", "Pearl", "Mead"} <= got)  # spawned, bait (Wood) reachable; its drop and dish follow
        shop = N.traders()
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources, N.spawns())
        self.assertNotIn("Charm", got)  # for sale, but Coins are unreachable
        coins = [{"id": "purse", "kind": "container", "drops": {"items": [{"item": "Coins"}]}}]
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources + shop, N.spawns())
        self.assertNotIn("Charm", got)
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources + coins + shop, N.spawns())
        self.assertIn("Charm", got)  # the global key is ignored
        self.assertTrue({"Nectar", "Ichor"} <= got)  # honey from a buildable hive, sap from one with a Root in the world
        self.assertNotIn("Dust", got)  # its Root2 isn't placed
        twin = [dict(c, drops=c["drops"] + [{"item": "Twin"}]) if c["id"] == "Raider" else c for c in creatures]
        twin.append({"id": "Twin", "drops": [{"item": "Mystery"}]})  # a creature dropped by a creature (a second phase)
        got, got_creatures, _ = N.reachable(items, twin, pieces, recipes, procs, sources, N.spawns())
        self.assertIn("Twin", got_creatures)
        self.assertIn("Mystery", got)
        no_bait = [dict(f, baits=[{"item": "Gem", "chance": 1}]) for f in fish]  # Gem is unreachable here
        got, _, _ = N.reachable(items, creatures, pieces, recipes, procs, sources + no_bait, N.spawns())
        self.assertNotIn("Fish", got)


class Seasons(FixtureCase):
    def test_season(self):
        winter = {"name": "Winter", "start": [1, 12], "end": [6, 1]}
        pieces = [N.piece(n, p, N.piece_tools()) for n, p in N.PREFABS.items() if n in ("Tree", "Bench")]
        recipes = [N.recipe(r) for r in N.load("recipes.json") if r["name"] in ("Recipe_Hat", "Recipe_Helmet")]
        N.seasons(pieces, recipes)
        by = {x["id"]: x for x in pieces + recipes}
        self.assertEqual(by["Tree"]["season"], winter)
        self.assertEqual(by["Recipe_Hat"]["season"], winter)
        self.assertNotIn("season", by["Bench"])
        self.assertNotIn("season", by["Recipe_Helmet"])

    def test_reachable(self):
        items = [N.item(n, p) for n, p in N.PREFABS.items() if p["isItem"]]
        pieces = [x for n, p in N.PREFABS.items() if (x := N.piece(n, p, N.piece_tools()))]
        recipes = [N.recipe(r) for r in N.load("recipes.json")]
        sources = [s for n, p in N.PREFABS.items() if not p["isItem"] and (s := N.source(n, p))]
        N.place_sources(sources)
        args = (items, [], pieces, recipes, [], sources, [])
        got, _, got_pieces = N.reachable(*args)
        self.assertNotIn("Hat", got)  # disabled
        self.assertNotIn("Tree", got_pieces)
        N.seasons(pieces, recipes)
        got, _, got_pieces = N.reachable(*args)
        self.assertIn("Hat", got)  # its recipe is disabled, but seasonal
        self.assertIn("Tree", got_pieces)


class BuildId(FixtureCase):
    def test_env_wins(self):
        with mock.patch.dict(os.environ, {"MIMIR_STEAM_BUILDID": " 42 "}):
            self.assertEqual(N.steam_build_id(), "42")

    def test_carried_over_from_meta(self):
        with mock.patch.dict(os.environ, {"MIMIR_STEAM_BUILDID": ""}):
            self.out.mkdir(parents=True, exist_ok=True)
            (self.out / "meta.json").write_text('{"steamBuildId": "7"}')
            try:
                self.assertEqual(N.steam_build_id(), "7")
            finally:
                (self.out / "meta.json").unlink()
            self.assertEqual(N.steam_build_id(), "")


class Golden(unittest.TestCase):
    """normalize.main on the fixture must reproduce tests/golden/ exactly (and be deterministic)."""

    def test_golden(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"MIMIR_STEAM_BUILDID": "1"}):
            raw = fixture.write_dump(Path(tmp) / "raw")
            out = Path(tmp) / "out"
            with mock.patch("sys.stdout"):
                self.assertEqual(N.main([str(raw), str(out)]), 0)
            got = {f.name: f.read_text(encoding="utf-8") for f in sorted(out.glob("*.json"))}
        if os.environ.get("MIMIR_UPDATE_GOLDEN"):
            GOLDEN.mkdir(exist_ok=True)
            for f in GOLDEN.glob("*.json"):
                f.unlink()
            for name, body in got.items():
                (GOLDEN / name).write_text(body, encoding="utf-8")
            self.skipTest("golden files rewritten")
        want = {f.name: f.read_text(encoding="utf-8") for f in sorted(GOLDEN.glob("*.json"))}
        self.assertEqual(sorted(got), sorted(want), "output files differ from tests/golden/")
        for name in want:
            with self.subTest(file=name):
                self.assertEqual(json.loads(got[name]), json.loads(want[name]))
                self.assertEqual(got[name], want[name])  # formatting too: data/ diffs must stay readable


if __name__ == "__main__":
    unittest.main()
