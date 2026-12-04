#!/usr/bin/env python3
"""Normalize a raw dump into the compact site data in data/. Stdlib only.

    scripts/normalize.py [raw_dir] [out_dir]    # default: .cache/dump/public/raw -> data/

The raw dump mirrors the game's own field layout (tens of MB). This keeps what a player looks
up, with English text resolved, ids = prefab names, and references as ids. Output is
deterministic (sorted, no timestamps) so a game update shows up as a readable git diff.

Conventions in the output:
  - Empty/zero/false/"Normal" values are omitted; a missing key means "none".
  - Damage maps use the game's damage type names without the m_ prefix (slash, fire, ...).
  - "icon" is a file name stem in the icons dir (<icon>.png).
"""
import functools
import hashlib
import json
import math
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / ".cache/dump/public/raw"
OUT = ROOT / "data"

TOKEN = re.compile(r"\$([A-Za-z0-9_]+)")
RICH_TEXT = re.compile(r"</?(?:color|b|i|size)\b[^>]*>", re.I)  # Unity rich-text tags
unresolved: set[str] = set()
skipped_refs: set[str] = set()  # references to prefabs that aren't items/creatures (projectiles, ambient fx)


def load(rel: str):
    return json.loads((RAW / rel).read_text(encoding="utf-8"))


TRANSLATIONS: dict[str, str] = {}
PREFABS: dict[str, dict] = {}
SUBPREFABS: dict[str, dict] = {}  # non-networked prefabs referenced by the above (summon abilities); lookup only
ANIMS: dict[str, dict] = {}  # player attack animator trigger -> state timing (anims/Player_animator.json, extract-anims.py)


def setup(raw: Path, out: Path = OUT) -> None:
    """Point the module at a raw dump and load the shared tables (also used by the tests)."""
    global RAW, OUT
    RAW, OUT = Path(raw), Path(out)
    TRANSLATIONS.clear()
    TRANSLATIONS.update(load("localization/English.json"))
    PREFABS.clear()
    for f in sorted((RAW / "prefabs").glob("*.json")):
        p = json.loads(f.read_text(encoding="utf-8"))
        PREFABS[p["name"]] = p
    SUBPREFABS.clear()
    if (RAW / "subprefabs").is_dir():
        for f in sorted((RAW / "subprefabs").glob("*.json")):
            p = json.loads(f.read_text(encoding="utf-8"))
            SUBPREFABS[p["name"]] = p
    ANIMS.clear()
    if (RAW / "anims/Player_animator.json").is_file():
        ANIMS.update(load("anims/Player_animator.json")["triggers"])
    unresolved.clear()
    skipped_refs.clear()


def text(s: str | None) -> str | None:
    """Resolve $tokens to English, the way the game's Localization.Localize does, as plain text."""
    t = localize(s)
    return RICH_TEXT.sub("", t).strip() or None if t else None


def styled(s: str | None) -> bool:
    """Whether the English text carries rich-text styling (named minibosses: <color=orange>Brenna</color>)."""
    return bool(RICH_TEXT.search(localize(s) or ""))


def localize(s: str | None) -> str | None:
    if not s:
        return None

    def sub(m: re.Match) -> str:
        key = m.group(1)
        if key in TRANSLATIONS:
            return TRANSLATIONS[key]
        unresolved.add(key)
        return m.group(0)

    return TOKEN.sub(sub, s).strip() or None


def ref(v) -> str | None:
    """Id of a referenced prefab or asset."""
    if isinstance(v, dict):
        return v.get("$ref") or v.get("$asset")
    return None


def icon(v) -> str | None:
    if isinstance(v, dict) and "$sprite" in v:
        return re.sub(r"[^A-Za-z0-9_.-]", "_", v["$sprite"])  # same as extract-icons.py
    return None


def prune(v):
    """Drop empty values recursively, so absent == none/zero/false."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            x = prune(x)
            if x is None or x is False or x == "" or x == [] or x == {} or (type(x) in (int, float) and x == 0):
                continue
            out[k] = x
        return out
    if isinstance(v, list):
        return [prune(x) for x in v]
    return v


def strip_m(key: str) -> str:
    return key[2:] if key.startswith("m_") else key


def damages(d: dict | None) -> dict:
    return {strip_m(k): v for k, v in (d or {}).items() if v}


def modifiers(d: dict | None) -> dict:
    """HitData.DamageModifiers struct -> {type: modifier}, non-Normal only."""
    return {strip_m(k): v for k, v in (d or {}).items() if v != "Normal"}


def modifier_list(lst: list | None) -> dict:
    """[{m_type, m_modifier}] -> {type: modifier}."""
    return {m["m_type"].lower(): m["m_modifier"] for m in lst or [] if m["m_modifier"] != "Normal"}


def drop_table(t: dict | None) -> dict | None:
    if not t or not t.get("m_drops"):
        return None
    return {
        "min": t["m_dropMin"], "max": t["m_dropMax"], "chance": t["m_dropChance"], "oneOfEach": t["m_oneOfEach"],
        "items": [{"item": ref(d["m_item"]), "min": d["m_stackMin"], "max": d["m_stackMax"], "weight": d["m_weight"]}
                  for d in t["m_drops"] if keep(ref(d["m_item"]), is_item, is_creature)],
    }


def requirements(lst: list | None) -> list:
    return [{
        "item": ref(r["m_resItem"]), "amount": r["m_amount"], "perLevel": r["m_amountPerLevel"],
        "noRecover": not r["m_recover"], "upgrader": r.get("m_upgraderResource", False),
    } for r in lst or [] if ref(r["m_resItem"])]


# ---------------------------------------------------------------------------------------------
# Prefabs

def is_item(name: str | None) -> bool:
    return name in PREFABS and PREFABS[name]["isItem"]


def is_creature(name: str | None) -> bool:
    p = PREFABS.get(name)
    return p is not None and (has(p, "Humanoid") or has(p, "Character")) and not has(p, "Player")


def keep(name: str | None, *preds) -> bool:
    """Whether a reference points at something the site shows; records the ones it drops."""
    if name is None:
        return False
    if any(p(name) for p in preds):
        return True
    skipped_refs.add(name)
    return False


def has(p: dict, type_name: str) -> bool:
    """Whether the prefab's root object has the component (comp() is falsy for one without fields)."""
    return comp(p, type_name) is not None


def comp(p: dict, type_name: str) -> dict | None:
    """Fields of a component on the prefab's root object."""
    return next((c["fields"] for c in p["components"] if c["type"] == type_name and "path" not in c), None)


def comps(p: dict, type_name: str) -> list[dict]:
    """Fields of every such component on the prefab, the root object's first (GetComponentInChildren order)."""
    return [c["fields"] for c in sorted(p["components"], key=lambda c: "path" in c) if c["type"] == type_name]


HIT_EVENTS = {"Hit", "OnAttackTrigger"}  # CharacterAnimEvent -> Humanoid.OnAttackTrigger: one damage application
HIT_FREEZE = 0.15  # Attack.DoMeleeAttack: FreezeFrame(0.15) when a melee hit connects


def anim_seconds(events: list, start: float, stop: float, speed: float, state_speed: float) -> tuple[float, float]:
    """Real seconds to play a clip from start to stop (clip seconds), and the animator speed after. Speed events
    (CharacterAnimEvent.Speed) set animator.speed mid-clip; the state's own speed multiplies it."""
    t, secs = start, 0.0
    for e in events:
        if e[1] != "Speed" or e[0] < start:
            continue
        if e[0] > stop:
            break
        secs += (e[0] - t) / (speed * state_speed)
        t, speed = e[0], e[2]
    return secs + (stop - t) / (speed * state_speed), speed


def attack_timing(a: dict) -> dict | None:
    """Player attack duration from the animator (#37). Attack.Start fires m_attackAnimation + chain level (or a random
    index); the attack lasts while the state is tagged "attack" (Player.InAttack), i.e. until its exit time. A chain
    level that isn't the last may hand over early, at its Chain event (Attack.CanStartChainAttack). Within a chain the
    animator speed carries over; after an exit it is reset to 1 (CharacterAnimEvent.CustomFixedUpdate)."""
    anim, levels, rnd = a["m_attackAnimation"], a.get("m_attackChainLevels", 0), a.get("m_attackRandomAnimations", 0)
    names = [f"{anim}{k}" for k in range(levels)] if levels > 1 else [f"{anim}{k}" for k in range(rnd)] if rnd >= 2 else [anim]
    if not all(n in ANIMS and ANIMS[n]["exit"] and ANIMS[n].get("tag", "attack") == "attack" for n in names):
        return None  # not a player animation, or a loop held until released (staff beams)
    chain, speed = [], 1.0
    for k, n in enumerate(names):
        tr = ANIMS[n]
        exit_t = tr["exit"] * tr["length"]
        chain_t = [e[0] for e in tr["events"] if e[1] == "Chain"]
        stop = min(exit_t, chain_t[0]) if levels > 1 and k < len(names) - 1 and chain_t else exit_t
        start = tr["offset"] * tr["length"]
        secs, after = anim_seconds(tr["events"], start, stop, speed if levels > 1 else 1.0, tr["speed"])
        chain.append({"time": round(secs, 3), "hits": sum(1 for e in tr["events"] if e[1] in HIT_EVENTS and start <= e[0] <= stop)})
        speed = after if stop < exit_t else 1.0
    melee = a["m_attackType"] in ("Horizontal", "Vertical")
    proj = PREFABS.get(ref(a.get("m_attackProjectile")) or "") or SUBPREFABS.get(ref(a.get("m_attackProjectile")) or "")
    # Projectile.Setup (m_respawnItemOnHit): the weapon itself flies and lands as an item (spear throw); not repeatable
    thrown = a["m_attackType"] == "Projectile" and bool(proj and (comp(proj, "Projectile") or {}).get("m_respawnItemOnHit"))
    out = {"chain": chain, "random": len(names) > 1 and levels <= 1, "thrown": thrown}
    if levels > 1 and melee:
        out["lastChainMultiplier"] = 2  # Attack.DoMeleeAttack: the last level always deals x2
    elif levels > 1 and a["m_attackType"] == "Area" and a.get("m_lastChainDamageMultiplier", 2) > 1:
        out["lastChainMultiplier"] = a.get("m_lastChainDamageMultiplier", 2)  # Attack.DoAreaAttack
    if a.get("m_bowDraw"):
        out["draw"] = a.get("m_drawDurationMin", 0)  # Humanoid.GetAttackDrawPercentage: × lerp(1, 0.2, skill)
    if a.get("m_requiresReload"):
        done = ANIMS.get(a.get("m_reloadAnimation", "") + "_done")  # Player.UpdateActionQueue sets <anim>_done
        out["reload"] = a.get("m_reloadTime", 0)  # ItemData.GetWeaponLoadingTime: × lerp(1, 0.5, skill)
        out["reloadBlock"] = a.get("m_blockReloadTime", 0)  # Attack.FireProjectileBurst: no reload queued before this
        out["reloadEitr"] = a.get("m_reloadEitrDrain", 0)  # per second of reloading (Player.UpdateActionQueue)
        # Attack.Start refuses while Player.InMinorAction: the "reload done" state, until its exit transition ends.
        # No such state (Dundr's recharge_lightningstaff): the trigger plays nothing and the next attack can start.
        out["reloadDone"] = round(done["exit"] * done["length"] / done["speed"] + (
            done["exitDuration"] if done["exitFixed"] else done["exitDuration"] * done["length"]), 3) if done else (
            0 if a.get("m_reloadAnimation") in ANIMS else None)
    bursts = a.get("m_projectileBursts", 1)
    if bursts > 1 and a.get("m_loopingAttack"):
        # Held (Player.PlayerAttackInput aborts a looping attack on release): from the trigger on, Attack.UpdateProjectile
        # fires a burst every m_burstInterval, each paying the attack's cost with m_perBurstResourceUsage
        # (Attack.FireProjectileBurst stops the attack when it can't); the cycle is one burst
        out.update(looping=True, burstInterval=a.get("m_burstInterval", 0),
                   perBurst=bool(a.get("m_perBurstResourceUsage")), cycle=a.get("m_burstInterval", 0))
    # The whole combo (or the one attack), every hit connecting. Draw and reload depend on skill: no fixed cycle
    # (mechanics.attack_cycle). Bursts that aren't held (no player weapon has any) aren't modelled.
    elif not out["random"] and not thrown and bursts <= 1 and not (a.get("m_bowDraw") or a.get("m_requiresReload")):
        out["cycle"] = round(sum(c["time"] + (HIT_FREEZE * c["hits"] if melee else 0) for c in chain), 3)
    return out


def attack(a: dict | None, player: bool = False) -> dict | None:
    if not a or not a.get("m_attackAnimation"):
        return None
    return {
        "type": a["m_attackType"], "stamina": a["m_attackStamina"], "eitr": a["m_attackEitr"],
        "health": a["m_attackHealth"], "healthPercentage": a["m_attackHealthPercentage"],
        "damageMultiplier": a["m_damageMultiplier"] if a["m_damageMultiplier"] != 1 else 0,
        "projectile": ref(a.get("m_attackProjectile")),
        "projectiles": a["m_projectiles"] if a["m_projectiles"] > 1 else 0,
        # Attack.DoMeleeAttack (per character hit) / DoAreaAttack (once, if an enemy is hit); OnAttackTrigger adds useAdrenaline
        "adrenaline": a.get("m_attackAdrenaline", 1),
        "useAdrenaline": a.get("m_attackUseAdrenaline", 0),
        **((attack_timing(a) or {}) if player else {}),
    }


def item(name: str, p: dict) -> dict | None:
    drop = comp(p, "ItemDrop")
    if not drop:
        return None
    s = drop["m_itemData"]["m_shared"]
    icons = [i for i in map(icon, s["m_icons"] or []) if i]
    food = None
    if s["m_food"] or s["m_foodStamina"] or s["m_foodEitr"]:
        food = {"health": s["m_food"], "stamina": s["m_foodStamina"], "eitr": s["m_foodEitr"],
                "duration": s["m_foodBurnTime"], "regen": s["m_foodRegen"], "drink": s["m_isDrink"]}
    durability = None
    if s["m_useDurability"]:
        durability = {"max": s["m_maxDurability"], "perLevel": s["m_durabilityPerLevel"],
                      "drain": s["m_useDurabilityDrain"], "repairable": s["m_canBeReparied"]}
    stat_mods = {strip_m(k)[: -len("Modifier")]: v for k, v in s.items()
                 if re.fullmatch(r"m_\w+Modifier", k) and type(v) in (int, float) and v}
    return {
        "id": name,
        "name": text(s["m_name"]),
        "description": text(s["m_description"]),
        "type": s["m_itemType"],
        "icon": icons[0] if icons else None,
        "variants": icons if len(icons) > 1 else None,
        "internal": not icons,  # attack/ability items creatures use, never in an inventory
        "weight": s["m_weight"],
        "value": s["m_value"],
        "stack": s["m_maxStackSize"],
        "maxQuality": s["m_maxQuality"],
        "noTeleport": not s["m_teleportable"],
        "tamedOnly": s.get("m_tamedOnly", False),  # Attack.DoMeleeAttack/DoAreaAttack: hits only tamed creatures
        "dlc": s["m_dlc"],
        "skill": s["m_skillType"] if s["m_skillType"] != "None" else None,
        "toolTier": s["m_toolTier"],
        "damages": damages(s["m_damages"]),
        "damagesPerLevel": damages(s["m_damagesPerLevel"]),
        "toolHits": tool_hits(ref(s["m_attack"].get("m_attackProjectile"))) if icons else None,
        "summons": summon_ability(ref(s["m_attack"].get("m_attackProjectile"))) if icons else None,
        "attackForce": s["m_attackForce"],
        "backstab": s["m_backstabBonus"],
        "armor": s["m_armor"],
        "armorPerLevel": s["m_armorPerLevel"],
        "block": s["m_blockPower"],
        "blockPerLevel": s["m_blockPowerPerLevel"],
        "parryForce": s["m_deflectionForce"],
        "parryForcePerLevel": s["m_deflectionForcePerLevel"],
        "parryBonus": s["m_timedBlockBonus"],
        "blockAdrenaline": s.get("m_blockAdrenaline", 2),  # Humanoid.BlockAttack, gained by the blocker
        "parryAdrenaline": s.get("m_perfectBlockAdrenaline", 5),
        # Player.AddAdrenaline: equipped items' maxAdrenaline add up; when full, each equipped item's effect fires
        "adrenaline": {"max": s.get("m_maxAdrenaline", 0), "effect": ref(s.get("m_fullAdrenalineSE"))}
        if s.get("m_maxAdrenaline") or s.get("m_fullAdrenalineSE") else None,
        "durability": durability,
        "attack": attack(s.get("m_attack"), player=bool(icons)),
        "secondaryAttack": attack(s.get("m_secondaryAttack"), player=bool(icons)),
        "ammoType": s["m_ammoType"],
        "food": food,
        "modifiers": stat_mods,
        "damageModifiers": modifier_list(s["m_damageModifiers"]),
        "equipEffect": ref(s["m_equipStatusEffect"]),
        "consumeEffect": ref(s["m_consumeStatusEffect"]),
        "attackEffect": ref(s.get("m_attackStatusEffect")),  # applied to what the attack hits (or the user: shields)
        "set": {"name": s["m_setName"], "size": s["m_setSize"], "effect": ref(s["m_setStatusEffect"])} if s["m_setName"] else None,
        "buildTable": ref(s["m_buildPieces"]),
        "hatch": hatch(p),
    }


WEAPON_TYPES = {"OneHandedWeapon", "TwoHandedWeapon", "TwoHandedWeaponLeft", "Bow", "Torch", "Tool"}
AMMO_TYPES = {"Ammo", "AmmoNonEquipable"}
# Fields only some item types use; every ItemDrop carries the defaults (armor 10, block 10, skill Swords...).
ARMOR_FIELDS = {"armor", "armorPerLevel"}  # Player.GetBodyArmor sums helmet, chest, legs and shoulder only
BLOCK_FIELDS = {"block", "blockPerLevel", "parryForce", "parryForcePerLevel", "parryBonus", "blockAdrenaline",
                "parryAdrenaline"}  # Humanoid.GetCurrentBlocker:
# the left-hand item (shield, bow, torch), else the weapon
ATTACK_FIELDS = {"tamedOnly", "skill", "toolTier", "damages", "toolHits", "summons", "damagesPerLevel", "attackForce", "backstab", "attack", "secondaryAttack",
                 "attackEffect"}


def tool_hits(target: str | None, seen: frozenset = frozenset()) -> list[dict]:
    """[{toolTier, damages}] of an Aoe an attack's projectile spawns and that keeps its own damage and tool tier
    (Aoe.Setup: no inherited HitData, or m_useAttackSettings off): BombDynamite's explosion, tier 6, the only player
    way to mine gold veins and petrified Gammeltrolls."""
    if not target or target in seen or not (p := PREFABS.get(target) or SUBPREFABS.get(target)):
        return []
    if (pr := comp(p, "Projectile")) and not pr.get("m_projectilesInheritHitData"):
        return tool_hits(ref(pr.get("m_spawnOnHit")), seen | {target})
    if pr:
        return []
    a = comp(p, "Aoe")
    d = damages(a["m_damage"]) if a else {}
    return [{"toolTier": a.get("m_toolTier", 0), "damages": d}] if d.get("chop") or d.get("pickaxe") else []


def catapult_ammo() -> set[str]:
    """Items a Catapult fires with damage: its default ammo and m_includeItemsOverride (m_onlyIncludedItemsDealDamage)."""
    out = set()
    for p in PREFABS.values():
        if c := comp(p, "Catapult"):
            out |= {ref(c["m_defaultAmmo"])} | {ref(x) for x in c.get("m_includeItemsOverride") or []}
    return out - {None}


def prune_item_fields(items: list[dict]) -> None:
    """Drop the stat fields an item's type never uses (#7, #19). Internal attack items keep everything: creatures
    use them whatever their type."""
    ammo = catapult_ammo()
    for i in items:
        if i["internal"]:
            continue
        t, drop = i["type"], set()
        if t not in {"Helmet", "Chest", "Legs", "Shoulder"}:
            drop |= ARMOR_FIELDS
        if t not in WEAPON_TYPES | {"Shield"}:
            drop |= BLOCK_FIELDS
        if t not in WEAPON_TYPES | AMMO_TYPES and i["id"] not in ammo:
            drop |= ATTACK_FIELDS - ({"skill"} if t == "Shield" else set())  # shields train Blocking
        for k in drop:
            i.pop(k, None)


def upgrader_items(items: list[dict], recipes: list[dict]) -> None:
    """Items a recipe asks for as an upgrader resource (the idols, only at a CraftingStation with m_upgrader) get
    `upgrader` {chance, breakChance, breakReturn} (InventoryGui.DoCrafting): an attempt succeeds when a roll in
    [0, 1) is <= chance, else breaks the item when breakChance >= 1 - roll, returning breakReturn of its materials."""
    used = {r["item"] for rec in recipes for r in rec["resources"] if r.get("upgrader")}
    for i in items:
        if i["id"] in used:
            s = comp(PREFABS[i["id"]], "ItemDrop")["m_itemData"]["m_shared"]
            i["upgrader"] = {"chance": s.get("m_upgradeChance", 0.65), "breakChance": s.get("m_breakChance", 0.1),
                             "breakReturn": s.get("m_breakReturnIngreientsAmount", 0.5)}


def item_type(name: str) -> str | None:
    drop = comp(PREFABS[name], "ItemDrop") if name in PREFABS else None
    return drop["m_itemData"]["m_shared"]["m_itemType"] if drop else None


def picked_items(src: dict) -> set[str]:
    """Items a pickable source gives: its `item`, or any of its `oneOf` choices."""
    pk = src.get("pickable") or {}
    return {x["item"] for x in pk.get("oneOf", [pk]) if "item" in x}


def mark_enemy_only(items: list, creatures: list, recipes: list, procs: list, sources: list, pieces: list) -> None:
    """Flag items players can't get and that only exist for enemies: no recipe, drop, source, conversion or piece
    yields them, and they are either carried by a creature (Dvergr crossbow, FW_* Fallen Warrior and SP_* Shadow
    gear) or a prefixed copy of an obtainable item with the same name (unused SP_* leftovers). Items that are merely
    unobtainable here (fishing and traders aren't modelled yet) stay visible. The site hides enemyOnly items."""
    carried = {i for c in creatures for i in c.get("attacks", []) + c.get("equipment", [])}
    obtainable = {r.get("item") for r in recipes} | {p["to"] for p in procs}
    obtainable |= {d["item"] for c in creatures for d in c.get("drops", [])}
    for src in sources:
        obtainable |= {d["item"] for d in (src.get("drops") or {}).get("items", [])}
        obtainable |= picked_items(src)
    obtainable |= {p["id"] for p in pieces}  # e.g. feast items placed as pieces
    by_id = {i["id"]: i for i in items}

    def is_copy(i: dict) -> bool:
        orig = by_id.get(i["id"].split("_", 1)[-1])
        return orig is not None and orig is not i and orig["id"] in obtainable and orig["name"] == i["name"]

    for i in items:
        if not i["internal"] and i["id"] not in obtainable and (i["id"] in carried or is_copy(i)):
            i["enemyOnly"] = True


STAGES = ("Meadows", "BlackForest", "Swamp", "Mountain", "Plains", "Mistlands", "AshLands", "DeepNorth",
          "PostGame")  # PostGame: not a biome, what the last boss's death opens (Crown Jewel, Crown of Valheim)
BIOME_STAGE = {b: i for i, b in enumerate(STAGES[:-1])} | {"Ocean": 0}  # the sea counts from the start (#24)
NEVER = len(STAGES)
STAGE_OVERRIDES: dict[str, str] = {}  # id -> stage, where the data gets the progression wrong
STAGE_IGNORED_TOOLS = {"AxeEarly"}  # Early Axes (Meadows chest axe heads, tier 2): an unusual path to FineWood


def biome_stage(bs: list | None) -> int:
    """The earliest progression stage of a list of biomes; no biome (unrestricted or unknown) is the first. Ocean
    counts only on its own: next to land biomes it is the shore of those (shipwrecks)."""
    land = [b for b in bs or () if b in BIOME_STAGE and b != "Ocean"]
    return min((BIOME_STAGE[b] for b in land or bs or () if b in BIOME_STAGE), default=0)


WAY_RANK = {  # how a thing is got, for the tech tree (#25): at the same stage, the lower rank is the way shown;
    # gathering beats a creature drop, which beats loot from a chest or prop in a location ("loot")
    "craft": 0, "process": 0, "build": 0, "serve": 0, "piece": 1, "produce": 1, "spawn": 1, "location": 1, "source": 2,
    "offspring": 2, "egg": 2, "growup": 2, "fish": 3, "drop": 3, "summon": 3, "phase": 3, "loot": 4, "trader": 5,
    "break": 6}
GATHERED = {"tree", "rock", "log", "pickable"}  # source kinds ranked as "source", the rest as "loot"
TOOLED = {"tree", "rock", "log", "destructible"}  # sources with a minimum tool tier and damage modifiers
DAMAGE_TYPES = ("blunt", "slash", "pierce", "chop", "pickaxe", "fire", "frost", "lightning", "poison", "spirit")


def stages(items: list, creatures: list, pieces: list, recipes: list, procs: list, sources: list, spawn_list: list,
           location_list=(), reach: tuple | None = None, breakage: bool = True, ways: dict | None = None
           ) -> tuple[dict, dict, dict]:
    """Progression stage (index into STAGES) of the items, creatures and pieces a player can get to, by fixed point:
    each way of getting a thing costs the latest stage among what it needs, and the thing takes its cheapest way.
    World sources, spawns, traders and located pieces start at their earliest biome (`location_list` gives a
    location's biomes; unknown = the first stage). Hard requirements decide whether a thing is reachable at all
    (reachable() lists them). With `reach` (the reachable item, creature and piece ids), soft requirements only make
    a stage later:
      - a recipe's or conversion's station, with enough extensions for its level (CraftingStation.GetLevel: 1 +
        distinct StationExtensions in range, none stack), and smelter fuel;
      - a piece's tool, station and cost;
      - a spawn's or trader offer's global key: the earliest creature that sets it as `defeatKey` (a boss's opens the
        next stage, and so do its drops), or an item a trader `takes` for it (Hildir's chests); a key nothing sets holds nothing back;
      - a world spawn's persistent event (SpawnSystem m_requiredPersistentEvent): the source that `startsEvent`; a
        source that `stopsEvent` is placed by that event (inferred: PersistentEventSystem isn't dumped);
      - the parent of offspring and hatchlings;
      - for what a location's dungeon holds (sources, chests, pieces, spawns), the `key` its door takes;
      - for a buried source in the world (`foundWith`), the earliest item that finds it;
      - for a source with `minToolTier`, a player item of that tier dealing a damage type it isn't immune to
        (MineRock.RPC_Hit, MineRock5/TreeBase/Destructible.RPC_Damage: CheckToolTier), except STAGE_IGNORED_TOOLS.
    `breakage=False` leaves out breaking world pieces for their cost (a sign's coal), an unusual route.
    A soft requirement on an unreachable thing is ignored; a
    reachable thing whose stage can't be settled (a cycle through soft requirements) is left out.
    With `reach` and `ways` (a dict), the way each stage came from goes into ways["item" | "creature" | "piece"][id]
    (the tech tree, #25): {"how" (a WAY_RANK key), "from" (recipe, station, source, creature, trader, piece or
    location id), "needs" [(kind, id, amount)] (reachable ones only), "biomes" (a spawn's)}. At the same stage the
    lower WAY_RANK wins (a source of a kind not in GATHERED ranks as "loot", but is recorded as "source"). Each need's stage is at most the thing's own, so following needs ends."""
    I, C, P, S = (defaultdict(lambda: NEVER) for _ in range(4))
    V = {id(d): {} for d in (I, C, P, S)}  # the way each stage came from
    R = {id(d): {} for d in (I, C, P, S)}  # and its WAY_RANK
    D = {"item": I, "creature": C, "piece": P}
    KIND = {id(d): kind for kind, d in D.items()}
    record = ways is not None and reach is not None
    item_ids, by_creature, by_piece = {i["id"] for i in items}, {c["id"]: c for c in creatures}, {p["id"]: p for p in pieces}
    overrides = {k: BIOME_STAGE[v] for k, v in STAGE_OVERRIDES.items()}
    changed = True

    latest = lambda ns: max((D[n[0]][n[1]] for n in ns if n[0] in D), default=0)

    def lower(d: dict, k: str, v: int, how: str = "", frm: str | None = None, needs=(), **extra) -> None:
        nonlocal changed
        if v < NEVER and k in overrides:
            v = overrides[k]
        rank, tie, again = WAY_RANK[how or "break"], False, False
        if v < d[k]:
            d[k], changed = v, True
        elif not (tie := record and v == d[k] < NEVER and rank < R[id(d)].get(k, NEVER)) and not (
                again := record and v == d[k] < NEVER and how in ("source", "loot") and frm
                and V[id(d)].get(k, {}).get("from") == frm):
            return
        if record:
            me = (KIND.get(id(d)), k)
            needs = [n for n in (needs() if callable(needs) else needs) if has(n) and n[:2] != me]
            if (tie or again) and any(leads_to(n[:2], me) for n in needs):  # a better-ranked way that goes through it
                return
            if again and latest(needs) >= latest(V[id(d)][k]["needs"]):  # the same way, needing something earlier
                return  # now (a tool settled after it)
            V[id(d)][k] = {"how": "source" if how == "loot" else how, "from": frm, "needs": needs, **extra}
            R[id(d)][k] = rank

    def leads_to(n: tuple, target: tuple) -> bool:  # whether following ways from a need gets to target
        seen, todo = set(), [n]
        while todo:
            x = todo.pop()
            if x == target:
                return True
            if x not in seen:
                seen.add(x)
                todo += [m[:2] for m in V[id(D[x[0]])].get(x[1], {}).get("needs", [])]
        return False

    def has(n: tuple) -> bool:  # a need that is reachable
        return bool(n[1]) and n[1] in reach[("item", "creature", "piece").index(n[0])]

    def soft(d: dict, ids: set, k: str | None) -> int:  # a soft requirement: 0 in the first pass or if unreachable
        return d[k] if reach and k in ids else 0

    soft_item = lambda k: soft(I, reach[0] if reach else (), k)
    soft_creature = lambda k: soft(C, reach[1] if reach else (), k)
    soft_piece = lambda k: soft(P, reach[2] if reach else (), k)
    cost = lambda rs: max((I[r["item"]] for r in rs if not r.get("upgrader")), default=0)
    soft_cost = lambda rs: max((soft_item(r["item"]) for r in rs if not r.get("upgrader")), default=0)
    cost_needs = lambda rs: [("item", r["item"], r.get("amount")) for r in rs if not r.get("upgrader")]
    source_needs = lambda sid: V[id(S)].get(sid, {}).get("needs", [])

    def with_tool(sid: str, tn: list) -> list:  # one tool for a multi-stage object (tree, log): the later one, which
        # breaks the earlier stage too; a source's other item needs are door keys and finders
        prev = source_needs(sid)
        tools = [n for n in prev if n[0] == "item" and n[1] not in not_tools] + tn
        return [n for n in prev if n[0] != "item" or n[1] in not_tools] + (
            [max(tools, key=lambda n: soft_item(n[1]))] if tools else [])

    killers, givers = defaultdict(list), defaultdict(list)  # global key (lowercase, ZoneSystem.GetKeyValue) ->
    for c in creatures:  # creatures that set it on death, items a trader takes for it
        if c.get("defeatKey"):
            killers[c["defeatKey"].lower()].append(c["id"])
    for t in sources:
        for x in t.get("takes", []):
            here = min((biome_stage(loc.get("biomes")) for loc in t.get("locations", [])), default=0)
            givers[x["setsKey"].lower()].append((x["item"], here))

    starters = defaultdict(list)  # persistent event -> sources whose destruction starts it
    for src in sources:
        if src.get("startsEvent"):
            starters[src["startsEvent"].lower()].append(src["id"])
    event = lambda e: min((S[x] if reach else 0 for x in starters[e.lower()]), default=0) if e else 0

    def key(k: str | None) -> tuple[int, list]:  # the earliest a global key can be set, and by what; one nothing
        k = (k or "").lower()  # sets doesn't hold anything back
        if k not in killers and k not in givers:
            return 0, []
        return min([(soft_creature(c) + bool(by_creature[c].get("boss")), [("creature", c, None)])
                    for c in killers[k]] + [(max(soft_item(i), h), [("item", i, None)]) for i, h in givers[k]])

    extensions = defaultdict(list)
    for p in pieces:
        if p.get("extends"):
            extensions[p["extends"]].append(p["id"])

    def station(sid: str | None, level: int = 1) -> tuple[int, list]:  # its stage and the pieces it takes
        if not sid:
            return 0, []
        s, needs = soft_piece(sid), [("piece", sid, None)]
        if reach and level > 1:
            ext = sorted((soft_piece(x), x) for x in extensions[sid] if x in reach[2])
            if len(ext) >= level - 1:
                s = max(s, ext[level - 2][0])
                needs += [("piece", x, None) for _, x in ext[:level - 1]]
        return s, needs

    def tool(src: dict) -> tuple[int, list]:  # the earliest player item that can damage a tool-only or tiered source
        if not reach or src["kind"] not in TOOLED:
            return 0, []
        tier, mods = src.get("minToolTier", 0), src.get("damageModifiers") or {}
        hurt = {t for t, m in mods.items() if m not in ("Immune", "Ignore")} | {t for t in DAMAGE_TYPES if t not in mods}
        if not tier and hurt - {"chop", "pickaxe"}:  # bare hands do
            return 0, []
        hits = lambda i: [(i.get("toolTier", 0), i.get("damages") or {})] + [
            (h["toolTier"], h["damages"]) for h in i.get("toolHits", [])]
        return min(((soft_item(i["id"]), not any(d.get(t) for _, d in hits(i) for t in hurt & {"chop", "pickaxe"}),
                     [("item", i["id"], None)]) for i in items if i["id"] in reach[0]
                    and not i.get("internal") and not i.get("enemyOnly") and i["id"] not in STAGE_IGNORED_TOOLS
                    and any(t >= tier and any(v > 0 for k, v in d.items() if k in hurt) for t, d in hits(i))),
                   default=(NEVER, False, []))[::2]  # nothing a player holds breaks it

    loc_stage = {loc["id"]: biome_stage(loc["biomes"]) for loc in location_list}
    loc_key = {loc["id"]: loc["key"] for loc in location_list if loc.get("key")}
    not_tools = set(loc_key.values()) | {i for src in sources for i in src.get("foundWith", [])}

    def inside(loc: str, dungeon: bool) -> tuple[int, list]:  # a place's stage, with the key to its dungeon
        k = loc_key.get(loc) if dungeon else None
        return max(loc_stage.get(loc, 0), soft_item(k) if k else 0), [("item", k, None)] if k else []

    placed = lambda locs: min((inside(x["location"], x.get("dungeon")) for x in locs), default=(NEVER, []))
    first_at = lambda locs: min(locs, key=lambda x: inside(x["location"], x.get("dungeon")))["location"]
    # a DLC (the "beta" entitlement of the early testers) gates crafting and building: Player.HaveRequirements,
    # InventoryGui.DoCrafting and Player.GetAvailableRecipes check DLCMan.IsDLCInstalled(m_dlc) (#75)
    dlc_items = {i["id"] for i in items if i.get("dlc")}
    buildable = {p["id"] for p in pieces if (p.get("enabled") or p.get("season")) and p.get("tools") and not p.get("dlc")}
    built = lambda pc: max(P[pc], cost(by_piece[pc]["resources"])) if pc in buildable else NEVER
    traders = [src for src in sources if src["kind"] == "trader"]
    fish = [src for src in sources if src["kind"] == "fishing"]
    world = [src for src in sources if src["kind"] not in ("fishing", "trader")]
    made = [p for p in pieces if p["id"] in buildable and (pr := p.get("produces")) and pr["item"]
            and pr.get("connectsTo", {"biomes": True}).get("biomes")]
    while changed:
        changed = False
        for p in pieces:
            if p["id"] in buildable:
                tv, tn = min(((soft_item(t) if t in item_ids else 0, [("item", t, None)]) for t in p["tools"]),
                             default=(0, []))
                sv, sn = station(p.get("station"))
                lower(P, p["id"], max(tv, soft_cost(p["resources"]), sv), "build", None,
                      lambda: tn + sn + cost_needs(p["resources"]))
            if p.get("locations"):
                lv, ln = placed(p["locations"])
                lower(P, p["id"], lv, "location", first_at(p["locations"]), ln)
                if breakage and not p.get("tools") and p.get("health"):  # breaking one drops part of its cost
                    # (Piece.DropResources)
                    for r in p.get("resources", []):
                        if not r.get("noRecover"):
                            lower(I, r["item"], P[p["id"]], "break", p["id"], [("piece", p["id"], None)])
        for src in world:  # a source counts once placed: in the world, made by an affordable piece, or a stage of one
            if (e := src.get("stopsEvent")) and starters[e.lower()]:  # PersistentEventSystem places it while its
                # event runs (its spawn lists aren't in the dump: inferred from what ends the event)
                lower(S, src["id"], event(e), "source")
            if src["kind"] == "container" or src.get("biomes") or src.get("locations"):
                lv, ln = placed(src.get("locations", []))
                fv, fn = min(((soft_item(i), [("item", i, None)]) for i in src.get("foundWith", [])
                              if not reach or i in reach[0]), default=(0, []))  # buried: found with the Wishbone
                v, vn = (max(biome_stage(src["biomes"]), fv), fn) if src.get("biomes") else (NEVER, [])
                v = min(v, 0 if src["kind"] == "container" and not src.get("locations") else NEVER)
                lower(S, src["id"], min(v, lv), "source", None, ln if lv < v else vn)
            for pc in src.get("placedBy", []):
                if pc in by_piece:
                    lower(S, src["id"], built(pc), "build", pc, [("piece", pc, None)])
            tv, tn = tool(src)
            v, how = max(S[src["id"]], tv), "source" if src["kind"] in GATHERED or tn else "loot"  # mined: gathered
            if src.get("becomes") in item_ids:  # breaks into an item (Destructible.m_spawnWhenDestroyed)
                lower(I, src["becomes"], v, how, src["id"], lambda: with_tool(src["id"], tn))
            elif src.get("becomes"):
                lower(S, src["becomes"], v, how, src["id"], lambda: with_tool(src["id"], tn))
            for it in {d["item"] for d in (src.get("drops") or {}).get("items", [])} | picked_items(src):
                lower(I, it, v, how, src["id"], lambda: with_tool(src["id"], tn))
        for r in recipes:
            if (r.get("item") and r["item"] not in dlc_items and (r.get("enabled") or r.get("season"))
                    and not r.get("upgradeOnly")):  # upgrades one
                # you have (InventoryGui.UpdateRecipeList: m_noCraftOnlyUpgrade), the Frost Foundry's Nord weapons
                sv, sn = station(r.get("station"), r.get("stationLevel", 1))
                # m_requireOnlyOneIngredient (Player.HaveRequirements): any one resource is a way of its own
                for rs in [[x] for x in r["resources"]] if r.get("anyOneIngredient") else [r["resources"]]:
                    lower(I, r["item"], max(cost(rs), sv), "craft", r.get("id"), lambda: cost_needs(rs) + sn)
        for s in spawn_list:
            src, c = s["source"], s["creature"]
            if src in ("world", "location", "dungeon", "raid"):
                keys = s.get("requiredGlobalKeys", []) + ([s["requiredGlobalKey"]] if s.get("requiredGlobalKey") else [])
                kv = [key(k) for k in keys]
                if src == "dungeon" and s.get("location") in loc_key:  # behind the location's door
                    kv.append(inside(s["location"], True))
                if off := s.get("summon"):  # a boss's offering (OfferingBowl): soft, like a key
                    kv.append((soft_item(off["item"]), [("item", off["item"], off["amount"])]))
                lower(C, c, max([biome_stage(s.get("biomes")), event(s.get("requiredEvent"))] + [v for v, _ in kv]),
                      "spawn", s.get("location") or s.get("event") or src, lambda: [n for _, ns in kv for n in ns],
                      biomes=s.get("biomes", []))
            elif src in ("offspring", "growup"):  # counted from the start, like the parent's spawn (soft)
                lower(C, c, soft_creature(s["parent"]), src, s["parent"], [("creature", s["parent"], None)])
                if src == "offspring" and c in item_ids:  # an egg laid by a creature we have
                    lower(I, c, C[s["parent"]], "offspring", s["parent"], [("creature", s["parent"], None)])
            elif src == "egg":
                lower(C, c, soft_item(s["item"]), "egg", s["item"], [("item", s["item"], None)])
            elif src in ("summon", "phase"):  # a summon needs its summoner (the creature carrying it, else the item)
                by = ("creature", s["parent"], None) if "parent" in s else ("item", s["item"], None)
                lower(C, c, C[s["parent"]] if "parent" in s else I[s["item"]], src, by[1], [by])
        for cid, cr in by_creature.items():
            for d in cr.get("drops", []):  # a boss's drops belong to the stage it opens, like its key
                lower(I, d["item"], C[cid] + bool(cr.get("boss")) if C[cid] < NEVER else NEVER,
                      "drop", cid, [("creature", cid, None)])
                if d["item"] in by_creature:  # a creature dropped by one (a miniboss's second phase)
                    lower(C, d["item"], C[cid], "drop", cid, [("creature", cid, None)])
            if cid in by_piece:  # a buildable piece that is a creature (the training dummy)
                lower(C, cid, built(cid), "piece", cid, [("piece", cid, None)])
        for t in traders:
            here = min((biome_stage(x.get("biomes")) for x in t.get("locations", [])), default=0)
            for x in t["sells"]:
                kv, kn = key(x.get("requiredKey"))
                lower(I, x["item"], max(here if reach else 0, I["Coins"], kv), "trader", t["id"],
                      [("item", "Coins", x.get("price"))] + kn)
        for p in procs:
            sv, sn = station(p["station"])
            lower(I, p["to"], max(I[p["from"]], sv, soft_item(p.get("fuel"))), "process", p["station"],
                  lambda: [("item", p["from"], None)] + sn + ([("item", p.get("fuel"), None)] if p.get("fuel") != p["from"] else []))
        for i in items:  # a feast: eaten from the one set out with the Serving Tray
            if m := i.get("servedFrom"):
                lower(I, i["id"], max(I[m], I[TRAY]), "serve", m, [("item", m, None), ("item", TRAY, None)])
        for p in pieces:  # item and piece in one
            if p["id"] in item_ids:
                lower(I, p["id"], built(p["id"]), "piece", p["id"], [("piece", p["id"], None)])
        for pc in made:  # a placed piece needs its cost; sap also its root, a world object
            root = pc["produces"].get("connectsTo")
            lower(I, pc["produces"]["item"], max(built(pc["id"]), biome_stage(root["biomes"]) if root else 0),
                  "produce", pc["id"], [("piece", pc["id"], None)])
        for f in fish:
            v, bait = min(((I[b["item"]], b["item"]) for b in f["baits"]), default=(NEVER, None))
            v = max(C[f["id"]], v)
            lower(I, f["id"], v, "fish", f["id"], [("item", bait, None)])
            for d in (f.get("drops") or {}).get("items", []):
                lower(I, d["item"], v, "fish", f["id"], [("item", bait, None)])
    if record:
        for kind, d in zip(("item", "creature", "piece"), (I, C, P)):
            ways[kind] = {k: V[id(d)][k] for k, v in d.items() if v < NEVER and k in V[id(d)]}
    return tuple({k: v for k, v in d.items() if v < NEVER} for d in (I, C, P))


def reachable(items: list, creatures: list, pieces: list, recipes: list, procs: list, sources: list,
              spawn_list: list) -> tuple[set, set, set]:
    """Ids of the items, creatures and pieces a player can get to, by fixed point from what the world offers:
    sources, spawns and enabled pieces in a build menu, then enabled recipes with reachable ingredients, drops of
    reachable creatures (a creature dropped by one, like a miniboss's second phase, is reached too), conversions
    of reachable inputs, eggs laid by a reachable creature, summons of a reachable summoner, boss phases of a reachable phase, creature-pieces (training dummy) whose cost is reachable. Pieces standing in a location (`locations`) count. Chests in locations and trader stock count (as
    sources; trader keys are ignored, Coins must be reachable), fish via their bait, honey and sap from buildable pieces whose cost is reachable (sap
    needs its root in the world). World sources count when placed (`biomes`, `locations`, `placedBy`, or a
    `becomes` stage of a placed one); a placed source whose `becomes` is an item yields it (Dvergr altar crystals).
    A piece standing in the world that can be broken yields its recoverable cost (Dvergr black marble ruins).
    Stations, tools and fuel aren't required. Incomplete while quests aren't modelled (#20). The first pass of stages()."""
    return tuple(set(d) for d in stages(items, creatures, pieces, recipes, procs, sources, spawn_list))


def seasons(pieces: list, recipes: list) -> None:
    """Tag the pieces and recipes of each SeasonalItemGroup with `season`: name and (day, month) start and end, both
    inclusive (SeasonalItemGroup.IsInSeason; an end before the start wraps over New Year). The game lets a disabled
    piece or recipe through while the season is current (PieceTable, Player.UpdateCurrentSeason)."""
    by_piece = {p["id"]: p for p in pieces}
    by_recipe = {r["id"]: r for r in recipes}
    for g in load("world/seasons.json"):
        f = g["fields"]
        s = {"name": g["name"], "start": f["_startDate"], "end": f["_endDate"]}
        for pc in f["Pieces"]:
            if ref(pc) in by_piece:
                by_piece[ref(pc)]["season"] = s
        for r in f["Recipes"]:
            if ref(r) in by_recipe:
                by_recipe[ref(r)]["season"] = s


def guardian_powers(items: list) -> None:
    """Record `guardianPower` on the items an ItemStand with a guardian power takes: a boss stone's trophy grants
    the power (ItemStand.m_guardianPower)."""
    by = {i["id"]: i for i in items}
    for p in PREFABS.values():
        for c in (c["fields"] for c in p["components"] if c["type"] == "ItemStand"):
            if gp := ref(c.get("m_guardianPower")):
                for x in c.get("m_supportedItems") or []:
                    if ref(x) in by:
                        by[ref(x)]["guardianPower"] = gp


EFFECT_FIELDS = ("consumeEffect", "equipEffect", "attackEffect", "guardianPower")


def effect_stages(effects: list, items: list, creatures: list) -> None:
    """`stage` of a status effect: the earliest stage of what gives it, an item (eaten, worn, its set, full
    adrenaline, an attack's hit, a trophy's guardian power) or a creature using an attack item. Effects nothing gives
    in the data (damage types, weather, resting) get none and count from the start."""
    order = {s: n for n, s in enumerate(STAGES)}
    carriers = defaultdict(list)  # internal attack item -> creatures with it
    for c in creatures:
        for x in c.get("attacks", []) + c.get("equipment", []):
            carriers[x].append(c)
    best = {}
    for i in items:
        given = [i.get(k) for k in EFFECT_FIELDS] + [(i.get("set") or {}).get("effect"),
                                                      (i.get("adrenaline") or {}).get("effect")]
        holders = [i] if not i.get("internal") and not i.get("enemyOnly") else carriers[i["id"]]
        stages_ = [order[h["stage"]] for h in holders if h.get("stage") in order]
        for e in filter(None, given):
            if stages_:
                best[e] = min(best.get(e, NEVER), *stages_)
    for e in effects:
        if e["id"] in best:
            e["stage"] = STAGES[best[e["id"]]]


def mark_stages(items: list, creatures: list, pieces: list, recipes: list, procs: list, sources: list,
                spawn_list: list, location_list: list) -> None:
    """Flag every item, creature and piece reachable() can't get to: unreleased, test, cheat and legacy content
    (Hive, SwordCheat, HealthUpgrade_*, OLD_wood_roof, unplaced *_sleeping variants). Internal and enemyOnly items
    are hidden already. The site hides unobtainable entries; verify_data guards against a source gap hiding real
    content (#35). Reachable ones get the `stage` (a biome in STAGES) where a player first gets them (#24); none =
    it couldn't be settled; and `via`, the way that stage comes from (the tech tree, #25; see stages())."""
    args = items, creatures, pieces, recipes, procs, sources, spawn_list, location_list
    got = tuple(set(d) for d in stages(*args))
    ways, broken = {}, {}
    staged = stages(*args, reach=got, breakage=False, ways=ways)  # breaking world pieces: only where nothing else
    # gives a stage
    staged = tuple({**more, **st} for st, more in zip(staged, stages(*args, reach=got, ways=broken)))
    for kind, entries, ids, st in zip(("item", "creature", "piece"), (items, creatures, pieces), got, staged):
        for e in entries:
            if e["id"] not in ids and not e.get("internal") and not e.get("enemyOnly"):
                e["unobtainable"] = True
            elif e["id"] in st:
                e["stage"] = STAGES[st[e["id"]]]
                if way := ways[kind].get(e["id"]) or broken[kind].get(e["id"]):
                    e["via"] = via_json(way)


def via_json(way: dict) -> dict:
    """A stages() way as stored in data/: needs as {kind: id, amount}, empty fields left out."""
    needs = [{n[0]: n[1], **({"amount": n[2]} if n[2] else {})} for n in way["needs"]]
    needs = list({json.dumps(n, sort_keys=True): n for n in needs}.values())  # a station that is also a cost
    return {k: v for k, v in {**way, "needs": needs}.items() if v}


def carried_items(c: dict) -> set[str]:
    """Item ids a Humanoid/Character carries: default, random weapon/shield/armor, random sets and items."""
    carried = set()
    for v in (c.get("m_defaultItems") or []) + (c.get("m_randomWeapon") or []) + (c.get("m_randomShield") or []) \
            + (c.get("m_randomArmor") or []):
        carried.add(ref(v))
    for s in c.get("m_randomSets") or []:
        carried.update(ref(v) for v in s["m_items"])
    carried.update(ref(r["m_prefab"]) for r in c.get("m_randomItems") or [])
    return {a for a in carried if keep(a, is_item)}


REGEN_TIME = 3600  # Character.m_regenAllHPTime code default: seconds a creature takes to regenerate all its health


def tameable(p: dict, tame: dict, ai: dict) -> dict:
    """What taming, feeding, breeding and riding read (#87). Tameable.TamingUpdate counts the taming time down while
    the creature is fed and not alerted (MonsterAI alerts it on seeing an enemy within m_alertRange); a hungry one
    looks for food on the ground within searchRange and eats it from eatRange (MonsterAI.UpdateConsumeItem).
    `procreation` is Procreation.Procreate's numbers, `saddle` the Sadle (on a child object) and its item."""
    proc = comp(p, "Procreation")
    sadle = next((c["fields"] for c in p["components"] if c["type"] == "Sadle"), None)
    return {
        "fedDuration": tame["m_fedDuration"], "tamingTime": tame["m_tamingTime"],
        "commandable": tame["m_commandable"], "startsTamed": tame.get("m_startsTamed", False),
        "food": sorted(filter(None, map(ref, ai.get("m_consumeItems") or []))),
        "searchRange": ai.get("m_consumeSearchRange", 5) if ai.get("m_consumeItems") else None,
        "eatRange": ai.get("m_consumeRange", 2) if ai.get("m_consumeItems") else None,
        "alertRange": ai.get("m_alertRange", 9999),
        # MonsterAI.UpdateAI: runs from a sensed enemy while not alerted and further than m_alertRange
        "flees": ai.get("m_fleeIfNotAlerted", False),
        "saddle": {
            "item": ref(tame["m_saddleItem"]), "stamina": sadle.get("m_maxStamina", 100),
            "runDrain": sadle.get("m_runStaminaDrain", 10), "swimDrain": sadle.get("m_swimStaminaDrain", 10),
            "regen": sadle.get("m_staminaRegen", 10), "regenHungry": sadle.get("m_staminaRegenHungry", 10),
        } if sadle and ref(tame.get("m_saddleItem")) else None,
        "procreation": {
            "offspring": ref(proc["m_offspring"]), "interval": proc.get("m_updateInterval", 10),
            "range": proc.get("m_totalCheckRange", 10), "max": proc.get("m_maxCreatures", 4),
            "partnerRange": proc.get("m_partnerCheckRange", 3),
            # Procreate returns when Random.value <= m_pregnancyChance: the chance a check does NOT add a love point
            "pregnancyChance": proc.get("m_pregnancyChance", 0.5), "pregnancyTime": proc.get("m_pregnancyDuration", 10),
            "lovePoints": proc.get("m_requiredLovePoints", 4), "minLevel": proc.get("m_minOffspringLevel", 0),
        } if proc and ref(proc.get("m_offspring")) else None,
    }


def trample(p: dict) -> dict | None:
    """MovementDamage.Update: while the creature moves faster than `speed` m/s its run Aoe (a child object) is on,
    hitting every `interval` s; `enemies` = it hits characters it is hostile to, `objects` = trees, rocks, pieces."""
    if not (md := comp(p, "MovementDamage")) or not (path := (md.get("m_runDamageObject") or {}).get("path")):
        return None
    aoe = next((c["fields"] for c in p["components"] if c["type"] == "Aoe" and c.get("path") == path), None)
    if not aoe:
        return None
    return {"speed": md.get("m_speedTreshold", 6), "damages": damages(aoe["m_damage"]),
            "interval": aoe.get("m_hitInterval", 1),
            "enemies": aoe.get("m_hitEnemy", True) and aoe.get("m_hitCharacters", True),
            "objects": aoe.get("m_hitProps", True)}


def hatch(p: dict) -> dict | None:
    """An egg item's EggGrow: what hatches, after `time` s of world time warm (EggGrow.CanGrow: alone, not in a stack,
    inside a Heat EffectArea when `fire`, under a roof with at least `cover` when `roof`)."""
    if not (e := comp(p, "EggGrow")) or not ref(e.get("m_grownPrefab")):
        return None
    roof = e.get("m_requireUnderRoof", True)
    return {"creature": ref(e["m_grownPrefab"]), "time": e.get("m_growTime", 60), "tamed": e.get("m_tamed", False),
            "fire": e.get("m_requireNearbyFire", True), "roof": roof,
            "cover": e.get("m_requireCoverPercentige", 0.7) if roof else None}


WEAK_SPOT_NAMES = {"ass": "rear"}


def weak_spots(p: dict, c: dict) -> list[dict]:
    """Character.m_weakSpots: a hit on one of these colliders takes the spot's damage modifiers in place of the body's
    (Character.Damage -> FindWeakSpotIndex, RPC_Damage -> GetDamageModifiers(weakSpot)). Only the listed ones count: a
    WeakSpot component the list leaves out is never looked up. Name from the object's name (WEAKSPOT_HEAD -> head);
    spots with the same name and modifiers merge into one with a `count` (TheHive's two eyes)."""
    out = []
    for r in c.get("m_weakSpots") or []:
        path = r.get("path") if isinstance(r, dict) else None
        w = next((x["fields"] for x in p["components"] if x["type"] == "WeakSpot" and x.get("path") == path), None)
        if w is None:
            continue
        leaf = re.sub(r" \(\d+\)$", "", path.rsplit("/", 1)[-1]).lower()
        leaf = re.sub(r"^weak_?spot_?", "", leaf) or "spot"
        spot = {"name": WEAK_SPOT_NAMES.get(leaf, leaf), "damageModifiers": modifiers(w.get("m_damageModifiers"))}
        if same := next((s for s in out if s["name"] == spot["name"]
                         and s["damageModifiers"] == spot["damageModifiers"]), None):
            same["count"] = same.get("count", 1) + 1
        else:
            out.append(spot)
    return out


def creature(name: str, p: dict) -> dict | None:
    c = comp(p, "Humanoid") or comp(p, "Character")
    if c is None or has(p, "Player"):
        return None
    carried = carried_items(c)
    # weapons (incl. the internal attack items) are attacks; armor, shields and trinkets are equipment
    attacks = {a for a in carried if item_type(a) in WEAPON_TYPES}
    drops = [{
        "item": ref(d["m_prefab"]), "min": d["m_amountMin"], "max": d["m_amountMax"], "chance": d["m_chance"],
        "onePerPlayer": d["m_onePerPlayer"], "levelMultiplier": d["m_levelMultiplier"],
        # stars multiply the chance but not the amount (trophies; CharacterDrop.GenerateDropList)
        "levelChanceOnly": d["m_levelMultiplier"] and d.get("m_levelMultiplierNotAmount", False),
    } for d in (comp(p, "CharacterDrop") or {}).get("m_drops", []) if keep(ref(d["m_prefab"]), is_item, is_creature)]
    tame = comp(p, "Tameable")
    ai = comp(p, "MonsterAI") or comp(p, "AnimalAI") or {}
    return {
        "id": name,
        "name": text(c["m_name"]),
        "named": styled(c["m_name"]),
        "faction": c["m_faction"],
        "group": c["m_group"],
        "boss": c["m_boss"],
        "defeatKey": c.get("m_defeatSetGlobalKey"),
        "health": c["m_health"],
        # BaseAI.UpdateRegeneration heals max health / this per second of world time; omitted at the code default
        "regenTime": c["m_regenAllHPTime"] if c.get("m_regenAllHPTime", REGEN_TIME) != REGEN_TIME else None,
        "damageModifiers": modifiers(c["m_damageModifiers"]),
        "weakSpots": weak_spots(p, c),
        "speed": {"walk": c["m_walkSpeed"], "run": c["m_runSpeed"], "swim": c["m_swimSpeed"] if c["m_canSwim"] else 0,
                  "fly": c["m_flyFastSpeed"] if c["m_flying"] else 0},
        "attacks": sorted(attacks),
        "equipment": sorted(carried - attacks),
        "drops": drops,
        "tameable": tameable(p, tame, ai) if tame else None,
        "growTime": (comp(p, "Growup") or {}).get("m_growTime"),  # Growup.GrowUpdate: s since spawned
        "trample": trample(p),
        "afraidOfFire": ai.get("m_afraidOfFire"),
        "avoidWater": ai.get("m_avoidWater"),
        # BaseAI.m_aggravatable: player hits and damage in its faction's guard stone area make it hostile
        # (MonsterAI.OnPrivateAreaAttacked: after more than m_privateAreaTriggerTreshold hits)
        "aggravatable": ai.get("m_aggravatable"),
        "guardHits": ai.get("m_privateAreaTriggerTreshold") if ai.get("m_aggravatable") else None,  # MonsterAI only
    }


USAGE_TAGS = {  # Piece.UsageTagFlags: flag -> (bit, the [DisplayName] token the build menu shows)
    "Misc": (0x1, "$tag_misc"), "Crafting": (0x2, "$tag_crafting"), "Building": (0x4, "$tag_building"),
    "Floor": (0x8, "$tag_floor"), "Wall": (0x10, "$tag_wall"), "Roof": (0x20, "$tag_roof"),
    "Architecture": (0x40, "$tag_architecture"), "Furniture": (0x80, "$tag_furniture"),
    "Lighting": (0x100, "$tag_lighting"), "Decor": (0x200, "$tag_decor"), "Storage": (0x400, "$tag_storage"),
    "Transport": (0x800, "$tag_transport"), "Food": (0x1000, "$tag_food"), "Meads": (0x2000, "$tag_mead"),
    "Feasts": (0x4000, "$tag_feasts"), "Defense": (0x8000, "$tag_defense"), "Stacks": (0x10000, "$tag_stacks"),
    "Stairs": (0x20000, "$tag_stairs"), "Doors": (0x40000, "$tag_doors"), "Seasonal": (0x80000, "$tag_seasonal"),
}


def usage_tags(v) -> list[str]:
    """Piece.m_usage as the build menu's tag labels, in the menu's order (BuildUi lists a piece under each of its
    tags). Flag enums serialize as "A, B" or a number; 0 = in no build menu (world copies of buildable pieces)."""
    v = str(v or "0").strip()
    bits = int(v) if v.lstrip("-").isdigit() else sum(USAGE_TAGS[t][0] for t in v.split(", ") if t in USAGE_TAGS)
    return [text(tok) for bit, tok in sorted(USAGE_TAGS.values()) if bits & bit]


def piece(name: str, p: dict, tools: dict[str, list[str]]) -> dict | None:
    pc = comp(p, "Piece")
    if not pc:
        return None
    wnt = comp(p, "WearNTear") or {}
    station = comp(p, "CraftingStation")
    ext = comp(p, "StationExtension")
    return {
        "id": name,
        "name": text(pc["m_name"]),
        "description": text(pc["m_description"]),
        "icon": icon(pc["m_icon"]),
        "enabled": pc["m_enabled"],
        "category": pc["m_category"],  # PieceTable tab of the old build menu; the menu now uses `tags`
        "tags": usage_tags(pc.get("m_usage")),
        "tools": sorted(tools.get(name, [])),
        "station": ref(pc["m_craftingStation"]),
        "resources": requirements(pc["m_resources"]),
        "comfort": {"value": pc["m_comfort"], "group": pc["m_comfortGroup"] if pc["m_comfortGroup"] != "None" else None}
        if pc["m_comfort"] else None,
        "onlyInBiome": pc["m_onlyInBiome"] if pc["m_onlyInBiome"] != "None" else None,
        "health": wnt.get("m_health"),
        "material": wnt.get("m_materialType"),
        "damageModifiers": modifiers(wnt.get("m_damages")),
        "craftingStation": {"name": text(station["m_name"]), "buildRange": station["m_rangeBuild"],
                            "requiresRoof": station["m_craftRequireRoof"], "requiresFire": station["m_craftRequireFire"]}
        if station else None,
        "extends": ref(ext["m_craftingStation"]) if ext else None,
        "produces": produces(p),
        "lures": lures(p),
        "plant": plant(p),
        "contains": drop_table((comp(p, "Container") or {}).get("m_defaultItems")),  # loot chests placed in the world
        "playerBase": player_base(p, bool(tools.get(name))),
        "areas": areas(p),
        "dlc": pc["m_dlc"],
    }


def effect_types(c: dict) -> list[str]:
    """EffectArea.m_type (a flags enum: "Heat, PlayerBase") as a list."""
    return [t for t in str(c["fields"].get("m_type", "")).split(", ") if t and t != "None"]


def collider_extent(c: dict) -> dict | None:
    """The reach of a component's trigger collider in m, with the object's scale (plugin 0.5.0 `colliders`, `scale`):
    {radius, height?} (height: a capsule's, along its axis), None without an enabled collider or with no size. A box
    counts as its largest half extent. EffectArea.IsPointInsideArea overlaps a point with the collider's real shape."""
    sc = [abs(x) for x in c.get("scale", [1, 1, 1])]
    best = None
    for k in c.get("colliders", []):
        if not k.get("enabled", True):
            continue
        if k["type"] == "CapsuleCollider":
            axis = k.get("direction", 1)
            r = k["radius"] * max(s for i, s in enumerate(sc) if i != axis)
            e = {"radius": r, "height": k["height"] * sc[axis]}
        elif k["type"] == "SphereCollider":
            e = {"radius": k["radius"] * max(sc)}
        elif k["type"] == "BoxCollider":
            e = {"radius": max(s * x / 2 for s, x in zip(sc, k["size"]))}
        else:
            continue
        if e["radius"] > 0 and (best is None or e["radius"] > best["radius"]):
            best = e
    return best


def under(path: str, obj) -> bool:
    """Whether a component path is the referenced child object (a {"$ref", "path"}) or below it."""
    top = (obj or {}).get("path")
    return bool(top) and (path == top or path.startswith(top + "/"))


def player_base(p: dict, buildable: bool = True) -> dict | None:
    """The PlayerBase area (EffectArea type PlayerBase, usually a child object): {radius, height?, builtOnly?, when?} in
    m, the largest one that can be on. Inside it world spawns and location spawners don't spawn
    (SpawnSystem.IsSpawnPointGood, CreatureSpawner.UpdateSpawner) and dropped items don't despawn
    (ItemDrop.TimedDestruction); within 20 m of a player it counts toward the raid base value (EffectArea.GetBaseValue).
    Objects disabled in the prefab don't count (the Shield Generator's spare 30 m capsule, the Dvergr ward's), nor does an
    area scaled to nothing (Eternal Pyre). A Fireplace's m_playerBaseObject is on only when a player built the piece
    (Fireplace.Start: Piece.IsPlacedByPlayer): `builtOnly`, and none at all for one players can't build (trader camp
    fires). One inside the Fireplace's fuel objects (m_fullObject / m_halfObject, off once empty) or flame objects
    (m_enabledObject*, on while burning; Fireplace.UpdateState) is on only then: `when` "fuel" / "lit", the least
    restrictive of its areas (Resin Candle: fuel)."""
    fp = comp(p, "Fireplace") or {}
    found = []
    for c in p["components"]:
        if c["type"] != "EffectArea" or "PlayerBase" not in effect_types(c) or not (e := collider_extent(c)):
            continue
        path = c.get("path", "")
        when = ("fuel" if any(under(path, fp.get(k)) for k in ("m_fullObject", "m_halfObject")) else
                "lit" if any(under(path, fp.get(k)) for k in ("m_enabledObject", "m_enabledObjectLow", "m_enabledObjectHigh"))
                else None)
        if c.get("inactive") and not when:  # disabled and nothing turns it on
            continue
        rank = {None: 0, "fuel": 1, "lit": 2}[when]
        if under(path, fp.get("m_playerBaseObject")):
            if not buildable:
                continue
            e = {**e, "builtOnly": True}
        found.append((rank, -e["radius"], e | ({"when": when} if when else {})))
    return min(found, key=lambda x: x[:2])[2] if found else None


AREA_EFFECTS = {  # EffectArea types other than PlayerBase -> area kind (see the player-base mechanics page)
    "Heat": "heat", "Fire": "fire", "Burning": "burning", "NoMonsters": "noMonsters", "WarmCozyArea": "cozy",
    "Teleport": "teleport", "PrivateProperty": "private",
}


def areas(p: dict) -> list[dict] | None:
    """The other radii a piece has, to compare with its PlayerBase area: [{kind, radius, ...}], largest first.
    build: CraftingStation.m_rangeBuild, + `perExtension` m per extension in range (CraftingStation.GetExtensions);
    ward: PrivateArea.m_radius, horizontal distance (PrivateArea.IsInside); shield: the Shield Generator's dome,
    ShieldGenerator.m_maxShieldRadius (the dome's scale follows the radius, UpdateShield); mist: a Demister's
    ParticleSystemForceField.endRange (cleared mist); spacing: Piece.m_blockRadius, no other copy of `pieces` within it
    (Player.UpdatePlacementGhost); EffectAreas of other types by AREA_EFFECTS kind (the ones under the dome scale with it:
    the shield's NoMonsters area). Effect objects disabled in the prefab are kept (fires light their _enabled object)."""
    out = []
    if st := comp(p, "CraftingStation"):
        out.append({"kind": "build", "radius": st["m_rangeBuild"], "perExtension": st.get("m_extraRangePerLevel")})
    if pa := comp(p, "PrivateArea"):
        out.append({"kind": "ward", "radius": pa["m_radius"]})
    dome = None
    if sg := comp(p, "ShieldGenerator"):
        out.append({"kind": "shield", "radius": sg["m_maxShieldRadius"]})
        dome = (sg.get("m_shieldDome") or {}).get("path")
    pc = comp(p, "Piece") or {}
    if pc.get("m_blockRadius"):
        out.append({"kind": "spacing", "radius": pc["m_blockRadius"],
                    "pieces": sorted({ref(x) for x in pc.get("m_blockingPieces") or [] if ref(x)})})
    for c in p["components"]:
        if c["type"] == "Demister" and (ff := c.get("forceField")) and ff["endRange"] > 0:
            out.append({"kind": "mist", "radius": ff["endRange"]})
        if c["type"] != "EffectArea" or not (e := collider_extent(c)):
            continue
        kinds = [AREA_EFFECTS[t] for t in effect_types(c) if t in AREA_EFFECTS]
        if not kinds:
            continue
        r = e["radius"]
        if dome and (c.get("path", "") + "/").startswith(dome + "/"):
            r *= sg["m_maxShieldRadius"]
        a = {"kind": kinds[0], "radius": round(r, 2)}
        if len(kinds) > 1:
            a["also"] = kinds[1:]
        if a not in out:
            out.append(a)
    return sorted(out, key=lambda a: -a["radius"]) or None


TRAY = "Feaster"  # the Serving Tray


def tray_food(pc: dict) -> bool:
    """A food, mead or feast set out with the Serving Tray: its only material is an item, so it isn't kept as a piece.
    For a food or mead that is the item itself; a feast's prefab is the eaten item (the stats), its material is the
    crafted one (FeastMeadows_Material): that item gets `servedFrom`."""
    return TRAY in pc["tools"] and len(pc["resources"]) == 1


def lures(p: dict) -> dict | None:
    """A WispSpawner (Wisp Fountain): the `source` it makes (a pickable), tried every 10 s (WispSpawner.Start), at
    least `interval` s after the last one, with `chance`; only at `night` and under `maxCover` cover, and while fewer
    than `max` are within `area` m (GetStatus, TrySpawn)."""
    if not (w := comp(p, "WispSpawner")):
        return None
    return {"source": ref(w["m_wispPrefab"]), "interval": w["m_spawnInterval"], "chance": w["m_spawnChance"],
            "max": w["m_maxSpawned"], "area": w["m_maxSpawnedArea"], "night": w["m_onlySpawnAtNight"],
            "maxCover": w["m_maxCover"]}  # HaveFreeSpace ignores m_dontSpawnInCover


def plant(p: dict) -> dict | None:
    """A Plant (Cultivator sapling): grows after `time` [min, max] s (Plant.GetGrowTime: a fixed point between them per
    sapling) while healthy (Plant.UpdateHealth, checked every 10 s from planting, SUpdate): in one of its `biomes`, on
    cultivated ground if `cultivated`, inside a Shield Generator's dome in the `shieldIn` biomes (too cold: Mountain and
    DeepNorth unless m_tolerateCold, too hot: AshLands unless m_tolerateHeat), with nothing above it (HaveRoof), no
    other healthy plant within `space` m and no vine within `vineSpace` m (HaveGrowSpace), and a building piece within
    `attach` m to cling to (GetClosestAttachObject; no vanilla piece sets m_noVines). An unhealthy one waits, or is
    destroyed if `dies` (Grow). `vine`: how what it grows into spreads (vine())."""
    if not (pl := comp(p, "Plant")):
        return None
    where = biomes(pl["m_biome"])
    shield = ([] if pl["m_tolerateCold"] else ["Mountain", "DeepNorth"]) + ([] if pl["m_tolerateHeat"] else ["AshLands"])
    grown = [PREFABS.get(ref(g)) for g in pl["m_grownPrefabs"]]
    return {"time": [pl["m_growTime"], max(pl["m_growTime"], pl["m_growTimeMax"])], "biomes": where,
            "cultivated": pl["m_needCultivatedGround"], "shieldIn": [b for b in shield if b in where],
            "space": pl["m_growRadius"], "vineSpace": pl["m_growRadiusVines"], "attach": pl["m_attachDistance"],
            "dies": pl["m_destroyIfCantGrow"], "vine": next((v for g in grown if g and (v := vine(g))), None)}


def vine(p: dict) -> dict | None:
    """A Vine (Ivy, Ashvine): segments `size` m square. Each segment checks every `checkEvery` s and grows once
    `interval` + `intervalPerBranch` x n s have passed since its last try (n = vine neighbours it has found minus
    one, Vine.GetBranches; time spent unloaded is caught up), trying each of its `directions` (mechanics.vine_growth
    has the odds: CheckGrowChance, CheckGrow); sideways only within `width` + `widthPerHeight` x height segments of
    the first one, up to `maxUp` segments (UpdateGrow), each check ignoring both with `ignoreLimits`; a new segment
    needs `support` of its grow sensor touching a piece or solid object, and one with nothing behind it is destroyed
    (CheckSupport, every 7 s). Berries (its Pickable) only on a segment with n > 0 and fewer than `berries` berried
    vines around it (CheckBerryBlocker): none when 0. `health` of a segment (WearNTear)."""
    if not (v := comp(p, "Vine")):
        return None
    dirs = (["left", "right"] if v["m_growSides"] else []) + (["up"] if v["m_growUp"] else []) + (["down"] if v["m_growDown"] else [])
    return {"size": v["m_size"], "checkEvery": v["m_growCheckTime"], "interval": v["m_growTime"],
            "intervalPerBranch": v["m_growTimePerBranch"], "tryChance": v["m_growCheckChance"],
            "tryChancePerBranch": v["m_growCheckChancePerBranch"], "growChance": v["m_growChance"],
            "closeChance": v["m_closeEndChance"], "closeChancePerBranch": v["m_closeEndChancePerBranch"],
            "closeChancePerHeight": v["m_closeEndChancePerHeight"], "maxCloseChance": v["m_maxCloseEndChance"],
            "width": v["m_maxGrowWidth"], "widthPerHeight": v["m_extraGrowWidthPerHeight"], "maxUp": v["m_maxGrowUp"],
            "ignoreLimits": v["m_maxGrowEdgeIgnoreChance"], "directions": dirs, "support": v["m_growCollidersMinimum"],
            "berries": v["m_maxBerriesWithinBlocker"], "health": (comp(p, "WearNTear") or {}).get("m_health")}


def produces(p: dict) -> dict | None:
    """What a placed piece makes by itself: a Beehive's honey (`secPerUnit` each, up to `max`, only when its
    `biomes` allow) or a SapCollector's sap, which needs a world object (`connectsTo`: id and the biomes it grows in,
    from ZoneSystem vegetation) below it."""
    if b := comp(p, "Beehive"):
        return {"item": ref(b["m_honeyItem"]), "secPerUnit": b["m_secPerUnit"], "max": b["m_maxHoney"],
                "biomes": biomes(b["m_biome"])}
    if s := comp(p, "SapCollector"):
        root = ref(s["m_mustConnectTo"])
        where = []
        for v in load("world/ZoneSystem.json")[0]["fields"]["m_vegetation"]:
            if v["m_enable"] and ref(v["m_prefab"]) == root:
                where += [x for x in biomes(v["m_biome"]) if x not in where]
        return {"item": ref(s["m_spawnItem"]), "secPerUnit": s["m_secPerUnit"], "max": s["m_maxLevel"],
                "connectsTo": {"id": root, "biomes": where}}
    return None


def processing(name: str, p: dict) -> list[dict]:
    """Smelter / CookingStation / Fermenter conversions, one entry per (station, from, to)."""
    out = []
    if s := comp(p, "Smelter"):
        for c in s["m_conversion"]:  # no m_from: made from the fuel alone (Smelter.m_noSourceConversion, Frigid
            # Kiln: Ice -> Liquid Frost), recorded as a conversion of the fuel
            out.append({"station": name, "kind": "smelter", "from": ref(c["m_from"]) or ref(s["m_fuelItem"]),
                        "to": ref(c["m_to"]), "amount": 1, "time": s["m_secPerProduct"], "fuel": ref(s["m_fuelItem"]),
                        "fuelPerProduct": s["m_fuelPerProduct"] if s["m_fuelItem"] else 0, "capacity": s["m_maxOre"],
                        **({"fuelOnly": True} if not c["m_from"] else {})})
    if s := comp(p, "CookingStation"):
        for c in s["m_conversion"]:
            out.append({"station": name, "kind": "cooking", "from": ref(c["m_from"]), "to": ref(c["m_to"]), "amount": 1,
                        "time": c["m_cookTime"], "fuel": ref(s.get("m_fuelItem")), "requiresFire": s["m_requireFire"]})
    if s := comp(p, "Fermenter"):
        for c in s["m_conversion"]:
            out.append({"station": name, "kind": "fermenter", "from": ref(c["m_from"]), "to": ref(c["m_to"]),
                        "amount": c["m_producedItems"], "time": s["m_fermentationDuration"]})
    # some stations list a conversion twice (blastfurnace FlametalOreNew, piece_FrostFoundry StaffSpiritCallerUncooked)
    return [x for x in {json.dumps(x, sort_keys=True): x for x in out}.values() if x["from"] and x["to"]]


def source(name: str, p: dict) -> dict | None:
    """World objects that yield items: pickables, ore veins, rocks, trees, logs, breakables."""
    entry: dict = {"id": name}
    if (pk := comp(p, "Pickable")) and (v := comp(p, "Vine")) and v["m_maxBerriesWithinBlocker"] <= 0:
        return None  # never bears (Vine.CheckBerryBlocker keeps it picked): Ivy
    if pk:
        entry.update(kind="pickable", name=text(pk["m_overrideName"]), pickable={
            "item": ref(pk["m_itemPrefab"]), "amount": pk["m_amount"], "respawnMinutes": pk["m_respawnTimeMinutes"]},
            drops=drop_table(pk["m_extraDrops"]))
    elif pi := comp(p, "PickableItem"):  # treasure piles: one of m_randomItemPrefabs, else m_itemPrefab x m_stack
        if opts := pi["m_randomItemPrefabs"]:  # PickableItem.SetupRandomPrefab: Random.Range(stackMin, stackMax + 1)
            entry.update(kind="pickable", pickable={"oneOf": [prune({"item": ref(r["m_itemPrefab"]),
                         "min": r["m_stackMin"], "max": r["m_stackMax"]}) for r in opts]})
        else:
            entry.update(kind="pickable", pickable={"item": ref(pi["m_itemPrefab"]), "amount": pi["m_stack"]})
    elif mr := comp(p, "MineRock") or comp(p, "MineRock5"):
        entry.update(kind="rock", name=text(mr["m_name"]), health=mr["m_health"], minToolTier=mr["m_minToolTier"],
                     damageModifiers=modifiers(mr.get("m_damageModifiers")), drops=drop_table(mr["m_dropItems"]))
    elif t := comp(p, "TreeBase"):
        entry.update(kind="tree", health=t["m_health"], minToolTier=t["m_minToolTier"],
                     damageModifiers=modifiers(t["m_damageModifiers"]), drops=drop_table(t["m_dropWhenDestroyed"]),
                     becomes=ref(t["m_logPrefab"]))
    elif t := comp(p, "TreeLog"):
        entry.update(kind="log", health=t["m_health"], minToolTier=t["m_minToolTier"],
                     damageModifiers=modifiers(t.get("m_damages")), drops=drop_table(t["m_dropWhenDestroyed"]),
                     becomes=ref(t.get("m_subLogPrefab")))
    elif d := comp(p, "Destructible"):
        dod = comp(p, "DropOnDestroyed") or {}
        entry.update(kind="destructible", health=d["m_health"], minToolTier=d["m_minToolTier"],
                     damageModifiers=modifiers(d["m_damages"]), drops=drop_table(dod.get("m_dropWhenDestroyed")),
                     becomes=ref(d.get("m_spawnWhenDestroyed")))
    elif (dod := comp(p, "DropOnDestroyed")) and (w := comp(p, "WearNTear")):  # wild beehives, props in locations
        entry.update(kind="destructible", health=w["m_health"], damageModifiers=modifiers(w["m_damages"]),
                     drops=drop_table(dod["m_dropWhenDestroyed"]))
    else:
        return None
    if (ev := comp(p, "TriggerPersistentEventOnDestroy")) and not ev["_stopEvent"]:
        entry["startsEvent"] = ev["_eventInternalName"]  # destroying it starts a persistent event (Fimbulvinter orb)
    elif ev:  # destroying it ends the event (Malicious Ice core): the event places it, see stages()
        entry["stopsEvent"] = ev["_eventInternalName"]
    if not entry.get("drops") and not entry.get("pickable") and not entry.get("becomes") and not entry.get("startsEvent"):
        return None
    if hover := comp(p, "HoverText"):
        entry["name"] = entry.get("name") or text(hover.get("m_text"))
    return entry


# ---------------------------------------------------------------------------------------------
# ScriptableObjects and world


def recipe(r: dict) -> dict:
    f = r["fields"]
    return {
        "id": r["name"],
        "item": ref(f["m_item"]),
        "amount": f["m_amount"],
        "enabled": f["m_enabled"],
        "station": ref(f["m_craftingStation"]),
        "stationLevel": f["m_minStationLevel"],
        "repairStation": ref(f["m_repairStation"]),
        "upgradeOnly": f["m_noCraftOnlyUpgrade"],
        "anyOneIngredient": f["m_requireOnlyOneIngredient"],
        "resources": requirements(f["m_resources"]),
    }


SE_PRESENTATION = re.compile(r"Message|Effect|Icon|Animation|^m_(name|tooltip|icon|category|ttl|cooldown|character|hitVariant)$")


def status_effect(e: dict, defaults: dict[str, dict]) -> dict:
    """Name, text and timing, plus every gameplay field that differs from the type's default."""
    f, base = e["fields"], defaults.get(e["type"], {})
    stats = {}
    for k, v in f.items():
        if SE_PRESENTATION.search(k) or v == base.get(k, object()):
            continue
        if k == "m_mods":
            v = modifier_list(v)
        elif k == "m_percentigeDamageModifiers":
            v = damages(v)
        elif isinstance(v, dict) and ("$ref" in v or "$asset" in v):
            v = ref(v)
        stats[strip_m(k)] = v
    return {
        "id": e["name"],
        "type": e["type"],
        "name": text(f.get("m_name")),
        "tooltip": text(f.get("m_tooltip")),
        "icon": icon(f.get("m_icon")),
        "category": f.get("m_category"),
        "duration": f.get("m_ttl"),
        "cooldown": f.get("m_cooldown"),
        "stats": stats,
    }


BIOME_BITS = {"Meadows": 1, "Swamp": 2, "Mountain": 4, "BlackForest": 8, "Plains": 0x10, "AshLands": 0x20,
              "DeepNorth": 0x40, "Ocean": 0x100, "Mistlands": 0x200}  # Heightmap.Biome


def biomes(v: str) -> list[str]:
    """Heightmap.Biome flags as names. Flag enums serialize as "A, B", "All", or a bare number (-1 = all bits)."""
    bits = v.strip()
    if bits == "All":
        bits = sum(BIOME_BITS.values())
    elif bits.lstrip("-").isdigit():
        bits = int(bits)
    else:
        return [b for b in bits.split(", ") if b in BIOME_BITS]
    return [b for b, bit in BIOME_BITS.items() if bits & bit]


def levels(lo: int, hi: int) -> list[int]:
    return sorted([lo, hi])  # some spawners have min/max swapped


def offered_creatures(boss: str | None) -> list[str]:
    """What an offering bowl summons: the boss creature, or a non-networked group prefab (the memorial's three
    warriors) whose child objects are named after creature prefabs ("FallenWarrior (1)")."""
    if keep(boss, is_creature):
        return [boss]
    kids = {re.sub(r" \(\d+\)$", "", c["path"].rsplit("/", 1)[-1]) for c in SUBPREFABS.get(boss, {"components": []})["components"]
            if "path" in c and c["type"] == "Humanoid"}
    return sorted(k for k in kids if is_creature(k))


def spawners_in(p: dict) -> list[dict]:
    """Creatures placed by spawners inside a location or dungeon room."""
    out = []
    for c in p["components"]:
        t, f = c["type"], c["fields"]
        if t == "CreatureSpawner" and keep(ref(f["m_creaturePrefab"]), is_creature, is_item):
            out.append({"creature": ref(f["m_creaturePrefab"]), "levels": levels(f["m_minLevel"], f["m_maxLevel"]),
                        "respawnMinutes": f["m_respawnTimeMinuts"]})
        elif t == "SpawnArea":
            out += [{"creature": ref(x["m_prefab"]), "levels": levels(x["m_minLevel"], x["m_maxLevel"]), "respawning": True}
                    for x in f["m_prefabs"] if keep(ref(x["m_prefab"]), is_creature, is_item)]
        elif t == "OfferingBowl":
            for boss in offered_creatures(ref(f["m_bossPrefab"])):
                out.append({"creature": boss, "summon": prune(offering(f, p.get("instances", [])))})
    return out


def offering(f: dict, instances: list[dict]) -> dict:
    """What an offering bowl takes. With m_useItemStands, OfferingBowl.UseItem refuses items and Interact summons once
    every ItemStand named m_itemStandPrefix... in range holds one (FindItemStands; m_bossItem/m_bossItems unused):
    one of the stand's supported item per stand placed in the location."""
    if not f.get("m_useItemStands"):
        return {"item": ref(f["m_bossItem"]), "amount": f["m_bossItems"]}
    pre = f["m_itemStandPrefix"]
    stands = [i["prefab"] for i in instances if i["prefab"].startswith(pre) and is_placed(i)]
    items = {ref(x) for s in set(stands) for x in (comp(PREFABS.get(s, {"components": []}), "ItemStand") or {}).get("m_supportedItems", [])}
    return {"item": items.pop() if len(items) == 1 else None, "amount": len(stands)}


def merge_spawners(found: list[dict]) -> list[dict]:
    """One entry per creature: widest level range; respawning if any spawner respawns. `placed` (a copy stands there
    from world generation) is kept only next to a `summon`: the Queen is in her room before anyone offers at the altar
    (ZoneSystem.SpawnLocation -> DungeonGenerator.PlaceRoom), the altar only brings another."""
    by = {}
    for x in found:
        e = by.setdefault(x["creature"], {"creature": x["creature"]})
        if "levels" in x:
            lo, hi = e.get("levels", x["levels"])
            e["levels"] = [min(lo, x["levels"][0]), max(hi, x["levels"][1])]
        if x.get("respawning") or x.get("respawnMinutes"):
            e["respawning"] = True
        if "summon" in x:
            e["summon"] = x["summon"]
        if x.get("placed"):
            e["placed"] = True
    for e in by.values():
        if "summon" not in e:
            e.pop("placed", None)
    return [by[k] for k in sorted(by)]


def load_dir(rel: str) -> dict[str, dict]:
    d = RAW / rel
    return {p["name"]: p for p in (json.loads(f.read_text(encoding="utf-8")) for f in sorted(d.glob("*.json")))} \
        if d.is_dir() else {}


def level_up(s: dict) -> dict:
    """A SpawnSystem entry's level-up rules (SpawnSystem.Spawn, GetLevelUpChance): `levelUpChance` (%) when it overrides
    the default 10 (only values above 0 do), `levelUpDistance` (m) when it levels up only farther from the centre."""
    chance = s.get("m_overrideLevelupChance", -1)
    return {"levelUpChance": chance if chance > 0 else None, "levelUpDistance": s.get("m_levelUpMinCenterDistance")}


def world_spawn(s: dict, lst: str, alt: str = "") -> dict | None:
    prefab = ref(s["m_prefab"])
    # some entries place a CreatureSpawner prefab rather than the creature itself
    if prefab in PREFABS and (cs := comp(PREFABS[prefab], "CreatureSpawner")):
        prefab = ref(cs["m_creaturePrefab"])
    if not s["m_enabled"] or s.get("m_devDisabled") or not keep(prefab, is_creature, is_item):
        return None
    return {
        "creature": prefab,
        "source": "world",
        "list": lst,
        **({"altBiome": alt} if alt else {}),
        "biomes": biomes(s["m_biome"]),
        "biomeArea": s["m_biomeArea"],
        "maxSpawned": s["m_maxSpawned"],
        "interval": s["m_spawnInterval"],
        "chance": s["m_spawnChance"],
        "groupSize": [s["m_groupSizeMin"], s["m_groupSizeMax"]],
        "levels": [s["m_minLevel"], s["m_maxLevel"]],
        **level_up(s),
        "day": s["m_spawnAtDay"],
        "night": s["m_spawnAtNight"],
        "altitude": [s["m_minAltitude"], s["m_maxAltitude"]],
        "requiredGlobalKey": s["m_requiredGlobalKey"],
        "requiredEvent": s.get("m_requiredPersistentEvent"),  # SpawnSystem: only while this persistent event runs
        "requiredEnvironments": s["m_requiredEnvironments"],
        "huntPlayer": s["m_huntPlayer"],
    }


def world_spawns() -> list[dict]:
    """SpawnSystem: the ambient spawns of each biome, and those of the alt biomes (ZoneSystem's AltBiomeList:
    random patches within a biome that add spawns, `altBiome` is the patch's name; enabled ones only, like the game).
    An alt biome's spawn needs both its own biome and the patch's (AltBiomeList: patches only in the alt's m_biome;
    SpawnSystem.UpdateSpawnList checks the spawn's), so its `biomes` are the overlap; none = it can't spawn."""
    out = []
    for lst in sorted(load("world/SpawnSystemList.json"), key=lambda s: s["name"]):
        out += filter(None, (world_spawn(s, lst["name"]) for s in lst["fields"]["m_spawners"]))
    for ref_ in load("world/ZoneSystem.json")[0]["fields"].get("m_altBiomeLists", []):
        for alt in alt_biome_list([ref_]):
            if alt["m_enabled"]:
                patch = biomes(alt["m_biome"])
                for sp in filter(None, (world_spawn(s, ref_["$ref"], alt["m_name"]) for s in alt["m_spawn"])):
                    sp["biomes"] = [b for b in sp["biomes"] if b in patch]
                    if sp["biomes"]:
                        out.append(sp)
    return out


def alt_biome_list(refs: list[dict] | None = None) -> list[dict]:
    """The AltBiome entries of ZoneSystem's AltBiomeLists (or of `refs`), in list order."""
    out = []
    for ref_ in refs if refs is not None else load("world/ZoneSystem.json")[0]["fields"].get("m_altBiomeLists", []):
        for p in SUBPREFABS.get(ref_["$ref"], {"components": []})["components"]:
            out += p["fields"].get("m_alts", []) if p["type"] == "AltBiomeList" else []
    return out


def alt_biomes() -> list[dict]:
    """Enabled alt biomes: variants of a whole contiguous biome region (BiomeSector, flood-filled on the world map).
    AltBiomeWorldData.GenerateAltBiomes walks every region of each of the alt's `biomes` in a seeded random order and
    gives it the alt with `chance` % until the alt covers `max` regions in the world (always, until it has `min`);
    BiomeSector.CanAddModifier needs the region's centre `minDistance` m from the world centre, its border length
    (map points) in `size` [min, max), its average border height in `height` [min, max), and none of the
    `incompatible` alts already on it. On such a region: `spawns` are extra SpawnSystem spawns (in spawns.json with
    `altBiome`), `blocksSpawns` the creatures of the biome's spawn entries it turns off (SpawnSystem.UpdateSpawnList,
    m_blockSpawnNames by entry name); `vegetation` / `blocksVegetation` the objects it adds / removes
    (ZoneSystem.PlaceVegetation; a removed object the alt adds back is left out), `locations` / `blocksLocations`
    likewise (ZoneSystem.GenerateLocationsTimeSliced: an added location is placed only on such a region);
    `environment` forces the weather, `addEnvironments` / `blocksEnvironments` change the biome's weather list
    (EnvMan); `levelUpMultiplier` multiplies creatures' level-up chance (BiomeSector.GetLevelUpChanceMultiplier).
    The game shows no name for a region (m_namePrefix/m_nameSuffix are empty in vanilla)."""
    zs = load("world/ZoneSystem.json")[0]["fields"]
    veg = defaultdict(list)
    for v in zs["m_vegetation"]:
        if v.get("m_name"):
            veg[v["m_name"]].append(ref(v["m_prefab"]))
    loc = {z["m_name"]: z["m_prefabName"] for z in zs["m_locations"] if z.get("m_name")}
    spawn_names = defaultdict(list)
    for lst in load("world/SpawnSystemList.json"):
        for s in lst["fields"]["m_spawners"]:
            if s.get("m_name") and s["m_enabled"] and not s.get("m_devDisabled"):
                spawn_names[s["m_name"]].append(s)
    out = []
    for a in alt_biome_list():
        if not a["m_enabled"]:
            continue
        own = biomes(a["m_biome"])
        spawns = [sp["creature"] for sp in filter(None, (world_spawn(s, "") for s in a["m_spawn"]))
                  if any(b in own for b in sp["biomes"])]
        blocked = [w["creature"] for n in a.get("m_blockSpawnNames", []) for s in spawn_names.get(n, [])
                   if (w := world_spawn(s, "")) and any(b in own for b in w["biomes"])]
        adds = [ref(v["m_prefab"]) for v in a.get("m_addVegetation", []) if v.get("m_enable")]
        removes = [p for n in a.get("m_blockVegetationNames", []) for p in veg.get(n, []) if p not in adds]
        locs = [loc.get(z["m_name"], z.get("m_prefabName")) for z in a.get("m_addLocations", []) if z.get("m_enable")]
        out.append({
            "id": a["m_name"],
            "biomes": own,
            "chance": round(a["m_chance"] * 100, 2),
            "min": a.get("m_minAmountSpawned"),
            "max": a.get("m_maxAmountSpawned"),
            "minDistance": a.get("m_minDistanceFromCenter"),
            "size": [a.get("m_minEdgeSize"), a.get("m_maxEdgeSize")],
            "height": [a.get("m_minAvgHeight"), a.get("m_maxAvgHeight")],
            "incompatible": a.get("m_incompatibleAltBiomes", []),
            "requireNeighbor": biomes(a.get("m_requireNeighbor") or "None"),
            "notNeighbor": biomes(a.get("m_notNeighbor") or "None"),
            "levelUpMultiplier": a.get("m_levelUpChanceMultiplier") if a.get("m_levelUpChanceMultiplier") != 1 else None,
            "spawns": list(dict.fromkeys(spawns)),
            "blocksSpawns": list(dict.fromkeys(blocked)),
            "vegetation": list(dict.fromkeys(adds)),
            "blocksVegetation": list(dict.fromkeys(removes)),
            "locations": list(dict.fromkeys(locs)),
            "blocksLocations": list(dict.fromkeys(loc.get(n, n) for n in a.get("m_blockLocationNames", []))),
            "environment": a.get("m_forceEnvironment"),
            "addEnvironments": [e.get("m_environment") for e in a.get("m_addEnvironments", [])],
            "blocksEnvironments": a.get("m_blockEnvironments", []),
        })
    return out


def raid_spawns() -> list[dict]:
    """RandEventSystem: raids on player bases. The event's biome applies; its spawners use All."""
    out = []
    for e in sorted(load("world/RandEventSystem.json")[0]["fields"]["m_events"], key=lambda e: e["m_name"]):
        if not e["m_enabled"] or e.get("m_devDisabled"):
            continue
        for s in e["m_spawn"]:
            if not s["m_enabled"] or s.get("m_devDisabled") or not keep(ref(s["m_prefab"]), is_creature, is_item):
                continue
            out.append({
                "creature": ref(s["m_prefab"]),
                "source": "raid",
                "event": e["m_name"],
                "message": text(e["m_startMessage"]),
                "biomes": biomes(e["m_biome"]),
                "maxSpawned": s["m_maxSpawned"],
                "interval": s["m_spawnInterval"],
                "chance": s["m_spawnChance"],
                "groupSize": [s["m_groupSizeMin"], s["m_groupSizeMax"]],
                "levels": levels(s["m_minLevel"], s["m_maxLevel"]),
                **level_up(s),
                "requiredGlobalKeys": e["m_requiredGlobalKeys"],
                "notRequiredGlobalKeys": e["m_notRequiredGlobalKeys"],
            })
    return out


def raids() -> dict:
    """RandEventSystem: how often a raid is rolled, and each random event's conditions (spawns are in spawns.json).
    Non-random events (boss fights, Fimbulvinter) only change music and weather."""
    rs = load("world/RandEventSystem.json")[0]["fields"]
    events = []
    for e in sorted(rs["m_events"], key=lambda e: e["m_name"]):
        if not e["m_enabled"] or e.get("m_devDisabled") or not e.get("m_random"):
            continue
        events.append({
            "id": e["m_name"],
            "message": text(e["m_startMessage"]),
            "endMessage": text(e.get("m_endMessage")),
            "biomes": biomes(e["m_biome"]),
            "duration": e.get("m_duration"),
            "nearBaseOnly": e.get("m_nearBaseOnly"),
            "pauseIfNoPlayer": e.get("m_pauseIfNoPlayerInArea"),
            "range": e.get("m_eventRange"),
            "requiredGlobalKeys": e["m_requiredGlobalKeys"],
            "notRequiredGlobalKeys": e["m_notRequiredGlobalKeys"],
            # with the player-based raids world modifier (GlobalKeys.PlayerEvents), these replace the global keys
            "player": {
                "knownItems": [ref(x) for x in e.get("m_altRequiredKnownItems", [])],
                "notKnownItems": [ref(x) for x in e.get("m_altRequiredNotKnownItems", [])],
                "keysAny": e.get("m_altRequiredPlayerKeysAny", []),
                "keysAll": e.get("m_altRequiredPlayerKeysAll", []),
                "notKeys": e.get("m_altNotRequiredPlayerKeys", []),
            },
            "environment": e.get("m_forceEnvironment"),
        })
    return {"intervalMin": rs.get("m_eventIntervalMin"), "chance": rs.get("m_eventChance"), "events": events}


def location_biomes() -> dict[str, list[str]]:
    """Enabled ZoneSystem location prefab -> the biomes it is placed in, in ZoneSystem order (a prefab can have
    several entries)."""
    where = defaultdict(list)
    for z in load("world/ZoneSystem.json")[0]["fields"]["m_locations"]:
        if z["m_enable"]:
            where[z["m_prefabName"]] += [b for b in biomes(z["m_biome"]) if b not in where[z["m_prefabName"]]]
    return dict(where)


def location_placement(z: dict) -> dict:
    """How world generation places a ZoneSystem location (ZoneSystem.GenerateLocationsTimeSliced): up to `quantity`
    in its biome's `biomeArea`, `minDistance`..`maxDistance` from the world centre (0 = no limit), at least
    `minDistanceFromSimilar` apart; `prioritized` ones go first with more attempts; `unique`: the first one a player's
    zone actually spawns removes the others (RemoveUnplacedLocations); `iconPlaced`: on the map once spawned.
    Two pairs of fields limit the distance from the centre (m_minDistance/m_maxDistance and
    m_minDistanceFromCenter/m_maxDistanceFromCenter, both checked): the distances are the tighter of each.
    The spot's checks, in that method's order: `altitude` [min, max] (m above the 30 m water level; omitted when
    neither end limits it: ±1000), `forest` [min, max] (WorldGenerator.GetForestFactor, only when m_inForest),
    `terrainDelta` [min, max] (height difference within `radius`, the location's m_exteriorRadius), at least
    `minDistanceFromSimilar` from a copy or a location of its `group`, at most `maxDistanceFromSimilar` from one of
    `groupMax`, `vegetation` [min, max] (the heightmap's vegetation mask: 0 = none, 1 = full; omitted when 0..1),
    `surroundCheck` {distance, layers, betterThanAverage} (m_surroundCheckVegetation: rings around the spot must hold
    more vegetation than the average of the spots tried, by that share of the way to the best). `centerFirst`: zones
    are tried outwards from m_minDistance. `clearArea`: vegetation within `radius` is not placed (ZoneSystem.PlaceVegetation)."""
    lo = max(z.get("m_minDistance") or 0, z.get("m_minDistanceFromCenter") or 0)
    hi = min([d for d in (z.get("m_maxDistance"), z.get("m_maxDistanceFromCenter")) if d] or [0])
    alt = [z.get("m_minAltitude", -1000), z.get("m_maxAltitude", 1000)]
    veg = [z.get("m_minimumVegetation", 0), z.get("m_maximumVegetation", 1)]
    return {"quantity": z.get("m_quantity"), "unique": z.get("m_unique"), "prioritized": z.get("m_prioritized"),
            "centerFirst": z.get("m_centerFirst"),
            "biomeArea": z.get("m_biomeArea") if z.get("m_biomeArea") != "Everything" else None,
            "minDistance": lo, "maxDistance": hi,
            "altitude": alt if alt[0] > -1000 or alt[1] < 1000 else None,
            "forest": [z.get("m_forestTresholdMin"), z.get("m_forestTresholdMax")] if z.get("m_inForest") else None,
            "radius": z.get("m_exteriorRadius"),
            "terrainDelta": [z.get("m_minTerrainDelta", 0), z.get("m_maxTerrainDelta", 2)],
            "minDistanceFromSimilar": z.get("m_minDistanceFromSimilar"), "group": z.get("m_group"),
            "maxDistanceFromSimilar": z.get("m_maxDistanceFromSimilar"),
            "groupMax": z.get("m_groupMax") if z.get("m_maxDistanceFromSimilar") else None,
            "vegetation": veg if veg != [0, 1] else None,
            "surroundCheck": {"distance": z.get("m_surroundCheckDistance"), "layers": z.get("m_surroundCheckLayers"),
                              "betterThanAverage": z.get("m_surroundBetterThanAverage")}
            if z.get("m_surroundCheckVegetation") else None,
            "clearArea": z.get("m_clearArea"),
            "iconPlaced": z.get("m_iconPlaced"), "iconAlways": z.get("m_iconAlways")}


def location_key(loc: dict) -> str | None:
    """The item a Door in the location opens with (Door.m_keyItem, checked in Door.Interact: the Sunken Crypt's gate
    takes the Swamp key); what the location's dungeon holds is behind it."""
    return next((ref(c["fields"]["m_keyItem"]) for c in loc.get("components", [])
                 if c.get("type") == "Door" and c.get("fields", {}).get("m_keyItem")), None)


def location_name(loc: dict) -> str | None:
    """The name a player sees for the location: its Location.m_discoverLabel (added to the player's known location
    names on entering it, Player.UpdateBiome), else an entrance Teleport's m_enterText (shown on going through it,
    Teleport.Teleport: "Infested Mine"). Variants of one location share it."""
    fields = [c.get("fields", {}) for c in loc.get("components", [])]
    return next((text(f[k]) for k in ("m_discoverLabel", "m_enterText") for f in fields if f.get(k)), None)


def locations() -> list[dict]:
    """Every enabled world location the dump has, with its player-visible `name`, the `biomes` it is placed in, its
    `placement` (from its first enabled ZoneSystem entry) and the `key` its door takes."""
    have = load_dir("locations")
    first = {}
    for z in load("world/ZoneSystem.json")[0]["fields"]["m_locations"]:
        if z["m_enable"]:
            first.setdefault(z["m_prefabName"], z)
    return [{"id": k, "name": location_name(have[k]), "biomes": v, "placement": location_placement(first[k]), "key": location_key(have[k])}
            for k, v in sorted(location_biomes().items()) if k in have]


ROOM_ROLES = ("entrance", "endCap", "divider")


def dungeons(location_list: list[dict], ids: set[str]) -> list[dict]:
    """Record `interior` (Location.m_hasInterior: entered through a Teleport into a separate space) on each location
    and, for a DungeonGenerator with the Dungeon algorithm, `dungeon`: `minRooms` / `maxRooms`, the `requiredRooms`
    of which `minRequired` must be placed, `weighted` (m_alternativeFunctionality: rooms are picked by their weight
    instead of uniformly) and the `rooms` it can use (DungeonGenerator.SetupAvailableRooms: enabled, theme overlaps).
    Returns those rooms: `role` (Room m_entrance: the start room, m_endCap: closes an open connection, m_divider:
    joins mismatched connections), `weight` (m_weight) and what each `contains` [{id, chance?}]: the `ids` (sources,
    pieces, creatures) placed in it, creatures its spawners make and its loot chests (container sources)."""
    have, rooms = load_dir("locations"), load_dir("rooms")
    themes = load("room_themes.json") if (RAW / "room_themes.json").exists() else {}

    def theme_bits(v) -> int:
        return v if isinstance(v, int) else int(v) if v.isdigit() else sum(themes.get(t, 0) for t in v.split(", "))

    def room(name: str) -> dict:
        r = rooms[name]
        chances, out = place_chances(r), {}
        for n in sorted(placed_prefabs(r)):
            if n in ids:
                out[n] = chances.get(n)
        for x in spawners_in({"components": with_instances(r), "instances": r.get("instances", [])}):
            out.setdefault(x["creature"], None)
        own = [(c, None) for c in r["components"]]
        placed = [(c, chances.get(n)) for n in sorted(placed_prefabs(r)) if n in PREFABS for c in PREFABS[n]["components"]]
        for c, chance in own + placed:
            if c["type"] == "Container" and (cid := container_id(c["fields"])):
                out[cid] = None if cid in out and out[cid] is None else chance
        rf = next((c["fields"] for c in r["components"] if c["type"] == "Room"), {})
        return {"id": name, "role": next((x for x in ROOM_ROLES if rf.get(f"m_{x}")), None),
                "weight": rf.get("m_weight", 1) if rf.get("m_weight", 1) != 1 else None,
                "contains": [{"id": k} | ({"chance": v} if v is not None else {}) for k, v in out.items()]}

    used = set()
    for loc in location_list:
        p = have[loc["id"]]
        lf = next((c["fields"] for c in p["components"] if c["type"] == "Location"), {})
        loc["interior"] = lf.get("m_hasInterior")
        g = next((c["fields"] for c in p["components"]
                  if c["type"] == "DungeonGenerator" and c["fields"].get("m_algorithm") == "Dungeon"), None)
        if not g:
            continue
        names = sorted(n for n, r in rooms.items() if r.get("enabled") and theme_bits(r["theme"]) & theme_bits(g["m_themes"]))
        used |= set(names)
        loc["dungeon"] = {"minRooms": g["m_minRooms"], "maxRooms": g["m_maxRooms"],
                          "requiredRooms": g.get("m_requiredRooms"), "minRequired": g.get("m_minRequiredRooms")
                          if g.get("m_requiredRooms") else None,
                          "weighted": bool(g.get("m_alternativeFunctionality")), "rooms": names}
    return [room(n) for n in sorted(used)]


def placed_in_locations():
    """(location, biomes, prefab, dungeon) for each enabled world location's own prefab and, as dungeon, every
    enabled room its DungeonGenerator can use (Room.Theme overlapping the generator's m_themes)."""
    locations, rooms = load_dir("locations"), load_dir("rooms")
    themes = load("room_themes.json") if (RAW / "room_themes.json").exists() else {}

    def theme_bits(v) -> int:
        return v if isinstance(v, int) else int(v) if v.isdigit() else sum(themes.get(t, 0) for t in v.split(", "))

    where = location_biomes()
    for name in sorted(where):
        if name not in locations:
            continue
        loc = locations[name]
        yield name, where[name], loc, False
        for g in (c["fields"] for c in loc["components"] if c["type"] == "DungeonGenerator"):
            bits = theme_bits(g["m_themes"])
            for r in rooms.values():
                if r.get("enabled") and theme_bits(r["theme"]) & bits:
                    yield name, where[name], r, True


def spawn_chance(p: dict, path: str) -> float:
    """Share (0..1) of copies of a location or room in which the object at `path` exists: the RandomSpawn chances on
    it and its ancestors multiplied (RandomSpawn.Randomize: each shown when Random.Range(0f, 100f) <= m_chanceToSpawn;
    a hidden ancestor hides it). Their biome, theme and elevation conditions are ignored."""
    out = 1.0
    for c in p.get("components", []):
        cp = c.get("path") or ""
        if c["type"] == "RandomSpawn" and (cp == path or path.startswith(cp + "/") or not cp):
            out *= min(c["fields"].get("m_chanceToSpawn", 100), 100) / 100
    return out


def pct_or_none(share: float) -> float | int | None:
    """A 0..1 share as a % rounded to 0.1, None when it rounds to 100."""
    c = round(100 * share, 1)
    return None if c >= 100 else int(c) if c.is_integer() else c


def revealed_by(location_list: list[dict]) -> None:
    """Record `revealedBy` on each location a Vegvisir (or Hildir's map table) points to: [{name, location, dungeon?,
    chance?, rooms?, all?}], `name` the stone's (Vegvisir.m_name). Vegvisir.Interact calls Game.DiscoverClosestLocation for each of its m_locations: the
    copy of that location closest to the stone is pinned on the map, or every copy with m_discoverAll (`all`).
    `location` is where the stone stands: in the location's own prefab (`chance`: % of its copies that have one,
    several stones rolled independently) or, with `dungeon`, in rooms its dungeon generates (`rooms` [{room,
    chance?}]: % per copy of the room). A stone in a location pointing at that same location is left out."""
    have = {x["id"] for x in location_list}
    found = defaultdict(dict)  # target -> (location, dungeon) -> {room or None: [share]}
    discover_all, names = set(), {}
    for name, _, p, dungeon in placed_in_locations():
        for c in p["components"]:
            if c["type"] != "Vegvisir":
                continue
            share = spawn_chance(p, c.get("path") or "")
            if c.get("inactive") and share == 1:
                continue  # disabled in the asset and nothing re-enables it
            for loc in c["fields"].get("m_locations", []):
                target = loc["m_locationName"]
                if target not in have or target == name:
                    continue
                names.setdefault((target, name), text(c["fields"].get("m_name")))
                if loc.get("m_discoverAll"):
                    discover_all.add((target, name))
                found[target].setdefault((name, dungeon), defaultdict(list))[p["name"] if dungeon else None].append(share)

    def either(shares: list[float]) -> float:
        return 1 - math.prod(1 - s for s in shares)

    for x in location_list:
        out = []
        for (name, dungeon), where in sorted(found.get(x["id"], {}).items()):
            e = {"name": names[x["id"], name], "location": name, "dungeon": dungeon or None}
            if dungeon:
                e["rooms"] = [{"room": r} | ({"chance": c} if (c := pct_or_none(either(s))) is not None else {})
                              for r, s in sorted(where.items())]
            else:
                e["chance"] = pct_or_none(either(where[None]))
            e["all"] = (x["id"], name) in discover_all or None
            out.append(e)
        x["revealedBy"] = out or None


def placed_prefabs(p: dict) -> set[str]:
    """Prefabs placed in a location or room: its hierarchy's network prefab `instances`. An `inactive` one (it or an
    ancestor is disabled in the asset) is skipped: ZoneSystem.SpawnLocation re-enables only objects enabled in the
    asset, so it is never created, except under a RandomSpawn ancestor (`randomSpawn.path`), which activates its own
    object when it has no ZNetView (RandomSpawn.SetSpawned; assumed to be the disabled one). A RandomSpawn `chance`
    under 100 still counts as placed: it is rolled per location."""
    return {i["prefab"] for i in p.get("instances", []) if is_placed(i)}


def is_placed(i: dict) -> bool:
    return not i.get("inactive") or "path" in i.get("randomSpawn", {})


def with_instances(p: dict) -> list[dict]:
    """Components of a location or room plus those of the prefabs it places (the dump doesn't repeat
    them in the location: a Spawner_* object's CreatureSpawner, a chest's Container)."""
    return p["components"] + [c for n in sorted(placed_prefabs(p)) if n in PREFABS for c in PREFABS[n]["components"]]


def place_chances(p: dict) -> dict[str, float]:
    """prefab -> % chance that one copy of the location or room has it, for placed instances that are all under a
    RandomSpawn rolled below 100 (RandomSpawn.Randomize: shown when Random.Range(0f, 100f) <= m_chanceToSpawn;
    copies roll independently). Prefabs with an unconditional copy are left out, and so are those whose chance
    rounds to 100 (22 stake walls at 66% each: 1 - 0.34^22). Only the nearest RandomSpawn is recorded in the dump,
    and its biome, theme and elevation conditions are ignored."""
    missing = defaultdict(lambda: 1.0)
    for i in p.get("instances", []):
        if is_placed(i):
            missing[i["prefab"]] *= 1 - min(i.get("randomSpawn", {}).get("chance", 100), 100) / 100
    pct = {n: round(100 * (1 - m), 1) for n, m in missing.items() if m > 0}
    return {n: int(c) if c.is_integer() else c for n, c in pct.items() if c < 100}


@functools.cache
def camp_locations(raw: Path) -> frozenset:
    """Locations whose DungeonGenerator lays rooms out in the open around it (m_algorithm CampRadial / CampGrid,
    DungeonGenerator.GenerateCampRadial: Fuling villages, abandoned villages) rather than as connected interiors.
    Cached per raw dump directory."""
    return frozenset(n for n, loc in load_dir("locations").items() for c in loc["components"]
                     if c["type"] == "DungeonGenerator" and c["fields"].get("m_algorithm", "").startswith("Camp"))


def add_place(places: dict, name: str, dungeon: bool, chance: float | None = None, room: str | None = None) -> None:
    """Record a {location, dungeon} entry in places[(name, dungeon)]. Outside a dungeon it has `chance` (%) when a
    copy of the location may lack the object. The dungeon entry of an outdoor camp (camp_locations) lists the
    `rooms` [{room, chance?}] that hold it, since a player sees those from outside: the generator picks rooms at
    random, so the chance is per copy of the room, not per location. Underground dungeon rooms aren't listed."""
    e = places.setdefault((name, dungeon), {"location": name, "dungeon": dungeon})
    if not dungeon:
        if chance is not None:
            e["chance"] = chance
    elif room and name in camp_locations(RAW) and all(r["room"] != room for r in e.setdefault("rooms", [])):
        e["rooms"] = sorted(e["rooms"] + [{"room": room} | ({"chance": chance} if chance is not None else {})],
                            key=lambda r: r["room"])


def spawn_counts(p: dict) -> dict[str, dict]:
    """creature -> how many one copy of a location (its own prefab, not dungeon rooms) holds. Each CreatureSpawner
    makes one creature once a player is within m_triggerDistance (respawning ones: one at a time) and a creature
    placed directly is one (CreatureSpawner.UpdateSpawner): `min` (spawners always there), `max` (every one there),
    `mean` (their RandomSpawn chances summed, when not `max`). A SpawnArea keeps spawning its weighted prefabs while a
    player is near, up to m_maxNear of them within m_nearRadius (SpawnArea.SpawnOne): `atOnce` sums those caps.
    Spawner groups (m_spawnGroupRadius) occur only in dungeon rooms and aren't modelled."""
    inst = {i["path"]: i for i in p.get("instances", [])}

    def chance(path) -> float:  # % that the object is created in a copy of the location
        i = inst.get(path)
        if i is None:
            return 100
        return min(i.get("randomSpawn", {}).get("chance", 100), 100) if is_placed(i) else 0

    acc = defaultdict(lambda: {"min": 0, "max": 0, "mean": 0.0, "atOnce": 0})

    def one(creature: str, ch: float) -> None:
        if ch > 0:
            e = acc[creature]
            e["min"] += ch >= 100
            e["max"] += 1
            e["mean"] += ch / 100

    for c in p["components"]:
        f, ch = c["fields"], chance(c.get("path"))
        if c["type"] == "CreatureSpawner" and keep(ref(f["m_creaturePrefab"]), is_creature, is_item):
            one(ref(f["m_creaturePrefab"]), ch)
        elif c["type"] == "SpawnArea" and ch > 0:
            for x in f["m_prefabs"]:
                if keep(ref(x["m_prefab"]), is_creature, is_item):
                    acc[ref(x["m_prefab"])]["atOnce"] += f["m_maxNear"]
    listed = {c.get("path") for c in p["components"]}
    for i in p.get("instances", []):
        if i["prefab"] not in PREFABS:
            continue
        if is_creature(i["prefab"]):
            one(i["prefab"], chance(i["path"]))
        elif i["path"] not in listed:  # a spawner object whose components the dump didn't repeat in the location
            for c in PREFABS[i["prefab"]]["components"]:
                if c["type"] == "CreatureSpawner" and keep(ref(c["fields"]["m_creaturePrefab"]), is_creature, is_item):
                    one(ref(c["fields"]["m_creaturePrefab"]), chance(i["path"]))
    return {k: {"min": e["min"], "max": e["max"], "atOnce": e["atOnce"],
                "mean": num_or_int(round(e["mean"], 1)) if e["mean"] < e["max"] else None} for k, e in acc.items()}


def num_or_int(v: float) -> float | int:
    return int(v) if float(v).is_integer() else v


def location_spawns() -> list[dict]:
    """Creature spawners, spawn areas and boss altars inside world locations and the dungeons they generate,
    including those of placed `Spawner_*` objects, and creatures placed directly."""
    found, biomes_of, counts = defaultdict(list), {}, {}
    for name, bs, p, dungeon in placed_in_locations():
        if not dungeon:
            counts[name] = spawn_counts(p)
        found[name, dungeon] += spawners_in({"components": with_instances(p), "instances": p.get("instances", [])})
        found[name, dungeon] += [{"creature": n, "placed": True} for n in sorted(placed_prefabs(p))
                                 if n in PREFABS and is_creature(n)]
        biomes_of[name] = bs
    out = []
    for name in sorted(biomes_of):
        for dungeon in (False, True):
            for e in merge_spawners(found[name, dungeon]):
                c = e.pop("creature")
                n = None if dungeon or "summon" in e else counts[name].get(c)
                out.append({"creature": c, "source": "dungeon" if dungeon else "location",
                            "location": name, "biomes": biomes_of[name], **e, "count": n})
    return out


def container_id(c: dict) -> str | None:
    """The source id of a loot chest (Container fields): its name and a digest of its default items; None when empty."""
    if not (table := drop_table(c["m_defaultItems"])):
        return None
    digest = hashlib.sha1(json.dumps(table, sort_keys=True).encode()).hexdigest()[:6]
    return f'container_{re.sub(r"[^a-z0-9]+", "_", (text(c["m_name"]) or "").lower()).strip("_")}_{digest}'


def location_containers() -> list[dict]:
    """Loot chests (Container default items) in locations and their dungeon rooms: one source of kind `container`
    per distinct name + drop table, with the locations it is found in (`dungeon`: in a room the location's
    dungeon generates)."""
    by = {}
    for name, bs, p, dungeon in placed_in_locations():
        chances = place_chances(p)
        own = [(c, None) for c in p["components"]]
        placed = [(c, chances.get(n)) for n in sorted(placed_prefabs(p)) if n in PREFABS for c in PREFABS[n]["components"]]
        for c, chance in ((c["fields"], ch) for c, ch in own + placed if c["type"] == "Container"):
            if not (cid := container_id(c)):
                continue
            e = by.setdefault(cid, {"id": cid, "kind": "container", "name": text(c["m_name"]),
                                    "drops": drop_table(c["m_defaultItems"]), "locations": {}})
            add_place(e["locations"], name, dungeon, chance, p["name"])
    return sorted((dict(e, locations=[e["locations"][k] for k in sorted(e["locations"])]) for e in by.values()),
                  key=lambda e: e["id"])


def scene_instances() -> dict[str, dict]:
    """prefab name -> {(location, dungeon): place entry}: the location prefab itself, or a placed instance of the
    prefab in the location or in a room its dungeon generates (with its `chance`, place_chances)."""
    found = defaultdict(dict)
    for name, bs, p, dungeon in placed_in_locations():
        chances = place_chances(p)
        for inst in placed_prefabs(p) | {p["name"]}:
            add_place(found[inst], name, dungeon, chances.get(inst), p["name"])
    return found


def place_pieces(pieces: list[dict]) -> None:
    """Record `locations` [{location, dungeon}] on pieces that can't be built (no build menu) but stand in a world
    location or one of its dungeon rooms: loot chests, ruined walls, props."""
    found = scene_instances()
    for pc in pieces:
        if not pc["tools"] and found.get(pc["id"]):
            pc["locations"] = [found[pc["id"]][k] for k in sorted(found[pc["id"]])]


def place_sources(sources: list[dict]) -> None:
    """Record where each world source is placed: `biomes` (enabled ZoneSystem vegetation), `locations`
    [{location, dungeon}] (the location is the object, or an instance of it sits in the location or in a room its
    dungeon generates), `placedBy` (pieces that create it: Plant, Procreation, WispSpawner), `foundWith` (a buried
    object with a Beacon, silver veins: the items whose equip effect finds it, the Wishbone).
    Sources with none of these are not found anywhere in the world."""
    by = {s["id"]: s for s in sources if s["kind"] not in ("fishing", "trader", "container")}
    veg, sunk = defaultdict(list), defaultdict(list)
    for v in load("world/ZoneSystem.json")[0]["fields"]["m_vegetation"]:
        if v["m_enable"] and (pid := ref(v["m_prefab"])) in by:
            veg[pid] += [b for b in biomes(v["m_biome"]) if b not in veg[pid]]
            sunk[pid].append((v.get("m_groundOffset") or 0) < 0)
    finders = sorted(n for n, p in PREFABS.items() if (c := comp(p, "ItemDrop")) and (
        c["m_itemData"]["m_shared"].get("m_equipStatusEffect") or {}).get("type") == "SE_Finder")
    found = defaultdict(dict)
    for inst, places in scene_instances().items():
        if inst in by:
            found[inst] |= places  # no overlap yet: spawner-made objects are added below
    for name, bs, p, dungeon in placed_in_locations():
        for c in with_instances(p):  # objects a spawner makes (the Charred ballista)
            if c["type"] == "CreatureSpawner" and (spawned := ref(c["fields"]["m_creaturePrefab"])) in by:
                add_place(found[spawned], name, dungeon, room=p["name"])
    made = defaultdict(set)
    for name, p in PREFABS.items():
        if not has(p, "Piece"):
            continue
        for c, field in (("Plant", "m_grownPrefabs"), ("Procreation", "m_offspring"), ("WispSpawner", "m_wispPrefab")):
            if cc := comp(p, c):
                v = cc[field]
                made[name] |= {r for x in (v if isinstance(v, list) else [v]) if (r := ref(x)) in by}
    for sid, e in by.items():
        if veg[sid]:
            e["biomes"] = veg[sid]
            # buried (ZoneSystem.PlaceVegetation: y += m_groundOffset), found by a finder's pings (SE_Finder: Beacon)
            if all(sunk[sid]) and finders and any(c["type"] == "Beacon" for c in PREFABS.get(sid, {}).get("components", [])):
                e["foundWith"] = finders
        if found[sid]:
            e["locations"] = [found[sid][k] for k in sorted(found[sid])]
        if pieces := sorted(n for n, ids in made.items() if sid in ids):
            e["placedBy"] = pieces


def fishing(spawn_list: list[dict]) -> list[dict]:
    """Fish prefabs (Fish component) as sources of kind `fishing`: the baits they take (`baits` [{item, chance}]),
    the biomes they swim in (from their spawns) and the extra drops a catch can carry. The caught fish is the
    item with the same id."""
    out = []
    for name, p in PREFABS.items():
        if not (f := comp(p, "Fish")) or not p["isItem"]:
            continue
        biomes_of = []
        for s in spawn_list:
            if s["creature"] == name and s.get("biomes"):  # world, or cave pools in dungeons
                biomes_of += [b for b in s["biomes"] if b not in biomes_of]
        out.append({"id": name, "kind": "fishing", "name": text(f["m_name"]), "biomes": biomes_of,
                    "baits": [{"item": ref(b["m_bait"]), "chance": b["m_chance"]} for b in f["m_baits"]
                              if keep(ref(b["m_bait"]), is_item)],
                    "drops": drop_table(f["m_extraDrops"])})
    return out


def traders() -> list[dict]:
    """Traders (Trader component) standing in a world location, as sources of kind `trader`: what they `sell`
    (item, stack, price in coins, `requiredKey` global key that unlocks the offer), what they `take` (an item handed
    over that `setsKey`, a global key: Hildir's quest chests; Trader.m_useItems), the `upgrades` they sell (offers with
    no item and an `m_buyKey`: Haldor's Wider/Deeper Pockets; StoreGui.OnBuyItem sets the player unique `buyKey`, so it
    is bought once per character (Trader.GetAvailableItems), and adds `increment` {key, amount} to a player value,
    "invrows" = inventory rows via Player.SetInventorySize) and the `locations` (with biomes) they are found in. The id is the trader's name in the location prefab (Haldor, Hildir, BogWitch)."""
    by = {}
    for name, bs, p, dungeon in placed_in_locations():
        for c in p["components"]:
            if c["type"] != "Trader":
                continue
            f = c["fields"]
            e = by.setdefault((c.get("path") or name).rsplit("/", 1)[-1], {"kind": "trader", "name": text(f["m_name"]),
                              "sells": [{"item": ref(i["m_prefab"]), "stack": i["m_stack"], "price": i["m_price"],
                                         "requiredKey": i["m_requiredGlobalKey"]} for i in f["m_items"]
                                        if keep(ref(i["m_prefab"]), is_item)],
                              "upgrades": [{"name": text(i.get("m_name")), "tooltip": text(i.get("m_tooltip")),
                                            "price": i["m_price"], "requiredKey": i["m_requiredGlobalKey"],
                                            "buyKey": i["m_buyKey"],
                                            "increment": {"key": i["m_incrementKey"], "amount": i.get("m_incrementAmount", 1)}
                                            if i.get("m_incrementKey") else None}
                                           for i in f["m_items"] if not i.get("m_prefab") and i.get("m_buyKey")],
                              "takes": [{"item": ref(u["m_prefab"]), "setsKey": u["m_setsGlobalKey"]}
                                        for u in f.get("m_useItems") or [] if u.get("m_setsGlobalKey")],
                              "locations": []})
            e["locations"].append({"location": name, "biomes": bs})
    return [{"id": k, **v} for k, v in sorted(by.items())]


def offspring_spawns() -> list[dict]:
    """Creatures born from another creature (Procreation; the offspring can be an egg item), hatched from an egg
    item (EggGrow) or grown up from another creature (Growup)."""
    out = []
    for name, p in PREFABS.items():
        if (c := comp(p, "Procreation")) and is_creature(name) and keep(ref(c["m_offspring"]), is_creature, is_item):
            out.append({"creature": ref(c["m_offspring"]), "source": "offspring", "parent": name})
        if (c := comp(p, "EggGrow")) and keep(ref(c["m_grownPrefab"]), is_creature):
            out.append({"creature": ref(c["m_grownPrefab"]), "source": "egg", "item": name})
        if (c := comp(p, "Growup")) and is_creature(name) and keep(ref(c["m_grownPrefab"]), is_creature):
            out.append({"creature": ref(c["m_grownPrefab"]), "source": "growup", "parent": name})
    return out


def summoned_creatures(target: str, seen: frozenset = frozenset()) -> list[str]:
    """Creatures made by an attack's prefab: a SpawnAbility's `m_spawnPrefab`, or a projectile's `m_spawnOnHit` /
    `m_randomSpawnOnHit` (followed, they are abilities or projectiles in turn), or a creature itself. Abilities
    are mostly non-networked, so they come from SUBPREFABS."""
    if not target or target in seen:
        return []
    p = PREFABS.get(target) or SUBPREFABS.get(target)
    if p and (ability := comp(p, "SpawnAbility")):
        return [r for x in ability["m_spawnPrefab"] if is_creature(r := ref(x))]
    if p and (pr := comp(p, "Projectile")):
        return [c for t in [ref(pr.get("m_spawnOnHit"))] + [ref(x) for x in pr.get("m_randomSpawnOnHit") or []]
                for c in summoned_creatures(t, seen | {target})]
    return [target] if is_creature(target) else []


def summon_ability(target: str | None, seen: frozenset = frozenset()) -> dict | None:
    """A player staff's summons (SpawnAbility.Spawn), from its attack projectile (or what that spawns on hit):
    `creatures`; `max` = m_maxSpawned, the limit on loaded copies of the picked creature (SpawnSystem.GetNrOfInstances,
    range 0: anyone's); `perQuality` when each player's following copies are capped at the staff's quality
    (m_setMaxInstancesFromWeaponLevel sets ZDO maxInstances, which only Tameable.Command reads, unsummoning the
    oldest); `skill` and `skillDamage` (m_copySkillToRandomFactor): the summon's hits × (1 + skillDamage × skill
    level), copied to its ZDO (Character.GetRandomSkillFactor). m_levelUpSettings' m_maxSpawns only reaches that
    same ZDO value, so it does nothing for summons without a Tameable (Staff of the Wild), and every staff sets level 1."""
    if not target or target in seen or not (p := PREFABS.get(target) or SUBPREFABS.get(target)):
        return None
    if pr := comp(p, "Projectile"):
        return next((x for t in [ref(pr.get("m_spawnOnHit"))] + [ref(r) for r in pr.get("m_randomSpawnOnHit") or []]
                     if (x := summon_ability(t, seen | {target}))), None)
    if not (sa := comp(p, "SpawnAbility")) or not (cs := [r for x in sa["m_spawnPrefab"] if is_creature(r := ref(x))]):
        return None
    tame = all(has(PREFABS[c], "Tameable") for c in cs)
    return {"creatures": cs, "max": sa.get("m_maxSpawned", 0),
            "perQuality": bool(sa.get("m_setMaxInstancesFromWeaponLevel") and sa.get("m_levelUpSettings") and tame),
            "skill": sa.get("m_copySkill") if sa.get("m_copySkillToRandomFactor") else None,
            "skillDamage": sa.get("m_copySkillToRandomFactor", 0)}


def summoned_by(item_name: str) -> list[str]:
    """Creatures an attack item makes (staff summons, boss abilities): see `summoned_creatures`; the attack's
    `m_attackProjectile` is a projectile or, for boss abilities and some staffs, the SpawnAbility directly."""
    if not (drop := comp(PREFABS[item_name], "ItemDrop")):
        return []
    shared = drop["m_itemData"]["m_shared"]
    return sorted({c for a in (shared["m_attack"], shared["m_secondaryAttack"])
                   for c in summoned_creatures(ref(a.get("m_attackProjectile")))})


def spawned_hits(target: str, inherited: dict | None, seen: frozenset = frozenset(), count: int = 1) -> list[dict]:
    """Damage dealt by an attack's spawned object and what it spawns in turn. `inherited` is the attack's damage when
    the game passes its HitData on (Attack.FireProjectileBurst -> Projectile.Setup / Aoe.Setup), else None and the
    object deals its own m_damage (SpawnAbility, Attack.m_spawnOnTrigger, ItemData m_spawnOnHit). A hit carrying the
    attack's damage is marked `inherits` (it scales with the weapon's quality); `count` (when above 1) is how many
    copies one attack makes: Projectile.SpawnOnHit spawns m_spawnCount, each with the whole HitData unless the
    parent has m_divideDamageBetweenProjectiles."""
    if not target or target in seen:
        return []
    p, seen = PREFABS.get(target) or SUBPREFABS.get(target), seen | {target}
    if not p or is_creature(target):  # a summon: its own attacks (and footstep Aoe children) aren't this attack's
        return []

    def hit(kind: str, d: dict, inherits: bool) -> dict:
        return {"kind": kind, "damages": d, **({"inherits": True} if inherits else {}), **({"count": count} if count > 1 else {})}

    if pr := comp(p, "Projectile"):
        spawn = ref(pr.get("m_spawnOnHit"))
        own = inherited if inherited is not None else damages(pr.get("m_damage"))
        out = [] if spawn and pr.get("m_onlySpawnedProjectilesDealDamage") else [hit("projectile", own, inherited is not None)]
        passed = inherited if pr.get("m_projectilesInheritHitData") else None
        n = pr.get("m_spawnCount", 1) or 1
        if passed is not None and pr.get("m_divideDamageBetweenProjectiles") and n > 1:
            passed = {k: v / n for k, v in passed.items()}
        out += spawned_hits(spawn, passed, seen, count * n)
        return out + [h for r in pr.get("m_randomSpawnOnHit") or [] for h in spawned_hits(ref(r), None, seen, count)]
    if aoes := comps(p, "Aoe"):
        # Projectile.SpawnOnHit sets up the first IProjectile only (GetComponentInChildren), and Aoe.Setup takes the
        # attack's damage only with m_useAttackSettings; other Aoe children (Lightning Strike's) deal their own.
        # m_chainObj: Aoe.CustomFixedUpdate may spread a copy to nearby targets (random, m_chainChancePerTarget)
        out = []
        for k, a in enumerate(aoes):
            takes = k == 0 and inherited is not None and a.get("m_useAttackSettings", True)
            out.append(hit("area", inherited if takes else damages(a["m_damage"]), takes))
            out += [dict(h, kind="chain") for h in spawned_hits(ref(a.get("m_chainObj")), None, seen, count)]
        return out
    if sa := comp(p, "SpawnAbility"):  # SpawnAbility.SetupProjectile / spawned Aoe: no HitData
        return [h for x in sa["m_spawnPrefab"] for h in spawned_hits(ref(x), None, seen, count)]
    return []


def attack_hits(name: str) -> list[dict] | None:
    """What an attack item hits with when the damage goes through spawned objects (#9), None when the item's own
    damage is all there is. Only the primary attack: MonsterAI uses m_attack, and no player weapon that spawns
    anything has a secondary one."""
    s = comp(PREFABS[name], "ItemDrop")["m_itemData"]["m_shared"]
    a, own = s["m_attack"], damages(s["m_damages"])
    hits, spawned = [], False
    if a["m_attackType"] == "Projectile" and ref(a.get("m_attackProjectile")):  # none: a bow's ammo brings its own
        hits, spawned = spawned_hits(ref(a.get("m_attackProjectile")), own), True
    else:
        hits = [{"kind": "hit", "damages": own}]
    for extra in (ref(a.get("m_spawnOnTrigger")), ref(s.get("m_spawnOnHit")), ref(s.get("m_spawnOnHitTerrain"))):
        if extra:
            hits, spawned = hits + spawned_hits(extra, None), True
    merged = {}  # the same hit from two stages (Echo Spike's blast where the spike lands and where it returns): one, counted
    for h in hits:
        if h["damages"]:
            key = json.dumps({k: v for k, v in h.items() if k != "count"}, sort_keys=True)
            n = merged[key].get("count", 1) + h.get("count", 1) if key in merged else h.get("count", 1)
            merged[key] = {**h, **({"count": n} if n > 1 else {})}
    hits = list(merged.values())
    return hits if spawned and hits != [{"kind": "projectile", "damages": own, "inherits": True}] else None


def resolve_hits(items: list[dict], creatures: list[dict]) -> None:
    """`hits` of creature attack items and player weapons (staffs: Echo Spike's own projectile damage, the Staff of
    Fracturing's splinters, Lightning Strike's strike)."""
    attacks = {a for c in creatures for a in c.get("attacks", [])}
    for i in items:
        player = (i["type"] in WEAPON_TYPES and not i.get("internal") and not i.get("ammoType")  # ammo: its own projectile
                  and (i.get("attack") or {}).get("type") == "Projectile")
        if (i["id"] in attacks or player) and (h := attack_hits(i["id"])) is not None:
            i["hits"] = h or [{"kind": "none"}]  # spawns only creatures or effects: no damage


def has_no_icon(name: str) -> bool:
    """An internal attack item: never in an inventory, so nobody summons with it unless a creature carries it."""
    return not any(icon(i) for i in comp(PREFABS[name], "ItemDrop")["m_itemData"]["m_shared"]["m_icons"] or [])


def summon_spawns() -> list[dict]:
    """Creatures made by another's attack or a player's item: `summon` with the summoning `parent` creature (it
    carries the attack `item`) or just the `item` when no creature carries it (a staff)."""
    carried = defaultdict(list)
    for name, p in PREFABS.items():
        if is_creature(name):
            for i in carried_items(comp(p, "Humanoid") or comp(p, "Character")):
                carried[i].append(name)
    out = []
    for name in PREFABS:
        if is_item(name):
            for target in summoned_by(name):
                out += [{"creature": target, "source": "summon", "parent": parent, "item": name}
                        for parent in sorted(carried[name])] or [{"creature": target, "source": "summon", "item": name}
                                                                 for _ in [0] if not has_no_icon(name)]
    return out


def phase_spawns() -> list[dict]:
    """Boss phases: a creature whose death effects create another creature (FrozenKing -> FrozenKing_p2), or
    projectiles that spawn creatures where they land (FrozenKing's Aspects)."""
    out = []
    for name, p in PREFABS.items():
        if is_creature(name):
            c = comp(p, "Humanoid") or comp(p, "Character")
            for e in (c.get("m_deathEffects") or {}).get("m_effectPrefabs", []):
                if (nxt := ref(e["m_prefab"])) and nxt != name:
                    out += [{"creature": made, "source": "phase", "parent": name} for made in summoned_creatures(nxt)
                            if made != name]
    return out


def spawns() -> list[dict]:
    return world_spawns() + raid_spawns() + location_spawns() + offspring_spawns() + summon_spawns() + phase_spawns()


def piece_tools() -> dict[str, list[str]]:
    """piece id -> tools (item ids) whose build menu contains it."""
    table_tool = defaultdict(list)
    for name, p in PREFABS.items():
        if (d := comp(p, "ItemDrop")) and (t := ref(d["m_itemData"]["m_shared"]["m_buildPieces"])):
            table_tool[t].append(name)
    tools = defaultdict(list)
    for t in load("piece_tables.json"):
        for pc in t["fields"].get("m_pieces") or []:
            if ref(pc):
                tools[ref(pc)].extend(table_tool[t["name"]])
    return tools


# ---------------------------------------------------------------------------------------------


def player() -> dict:
    """Player prefab constants for the mechanics pages. Curves are [time, value] keys (the dump has no tangents)."""
    p = comp(PREFABS["Player"], "Player") or {}
    g = lambda k, d=0: p.get(k, d)  # noqa: E731
    return {"adrenaline": {
        "max": g("m_maxAdrenaline"),  # Player.GetMaxAdrenaline: this + equipped items' m_maxAdrenaline
        "degen": g("m_adrenalineDegen", []), "degenDelay": g("m_adrenalineDegenDelay", []),
        "gainMultiplier": g("m_adrenalineGainMultiplier", []),
        "perfectDodge": g("m_perfectDodgeAdrenaline"), "staggerEnemy": g("m_staggerEnemyAdrenaline"),
        "attackMiss": g("m_attackMissAdrenaline"), "nonBlockDamage": g("m_nonBlockDamageAdrenaline"),
    },
        # Player.GetTotalFoodValue: these + the eaten foods' values
        "food": {"baseHealth": g("m_baseHP"), "baseStamina": g("m_baseStamina")},
        "rested": rested_constants(),
        "skills": skill_constants(g("m_hardDeathCooldown")),
        "dayLength": day_length(),
        "multiplayer": multiplayer_constants(),
    }


def multiplayer_constants() -> dict:
    """Game's player-count difficulty (Game.GetPlayerDifficulty, GetDifficultyDamageScaleEnemy/Player): players within
    `range` m (XZ) of the hit character, at most `maxPlayers`."""
    f = RAW / "world/Game.json"
    g = load("world/Game.json")[0]["fields"] if f.is_file() else {}
    return {"range": g.get("m_difficultyScaleRange", 0), "maxPlayers": g.get("m_difficultyScaleMaxPlayers", 0),
            "healthScalePerPlayer": g.get("m_healthScalePerPlayer", 0),
            "damageScalePerPlayer": g.get("m_damageScalePerPlayer", 0)}


def day_length() -> float:
    """EnvMan.m_dayLengthSec: seconds of world time per day (sleeping skips part of one, EnvMan.SkipToMorning)."""
    f = RAW / "world/EnvMan.json"
    return load("world/EnvMan.json")[0]["fields"].get("m_dayLengthSec", 0) if f.is_file() else 0


def rested_constants() -> dict:
    """SE_Cozy (Resting) gives SE_Rested after m_delay s; Rested lasts m_baseTTL + (comfort - 1) × m_TTLPerComfortLevel.
    Read from the raw status effects: normalize drops fields equal to the type's defaults."""
    effects = load("status_effects.json")
    rested = next((e["fields"] for e in effects if e["type"] == "SE_Rested"), {})
    cozy = next((e["fields"] for e in effects if e["type"] == "SE_Cozy"), {})
    return {"baseTTL": rested.get("m_baseTTL", 0), "ttlPerComfort": rested.get("m_TTLPerComfortLevel", 0),
            "restingDelay": cozy.get("m_delay", 0), "restingEffect": cozy.get("m_statusEffect")}


def skill_constants(hard_death_cooldown: float) -> dict:
    """Skills component on the Player: gain step per skill (Skills.SkillDef.m_increseStep), death penalty factor."""
    s = comp(PREFABS["Player"], "Skills") or {}
    return {"deathLowerFactor": s.get("m_DeathLowerFactor", 0), "hardDeathCooldown": hard_death_cooldown,
            "list": [{"id": d["m_skill"], "name": TRANSLATIONS.get(f"skill_{d['m_skill'].lower()}", d["m_skill"]),
                      "step": d["m_increseStep"]} for d in s.get("m_skills", [])]}


def write(name: str, data) -> None:
    data = prune(data)
    (OUT / name).write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"  {name}: {len(data) if isinstance(data, list) else 'ok'}")


def steam_build_id() -> str:
    """Steam build id of the dumped server: $MIMIR_STEAM_BUILDID (set by CI from scripts/steam-buildid.sh).
    Without it (local runs), keep the id already in meta.json; CI's next poll corrects a stale one."""
    if build := os.environ.get("MIMIR_STEAM_BUILDID", "").strip():
        return build
    old = OUT / "meta.json"
    return json.loads(old.read_text()).get("steamBuildId", "") if old.exists() else ""


def main(argv: list[str]) -> int:
    setup(argv[0] if argv else RAW, argv[1] if len(argv) > 1 else OUT)
    print(f"normalizing {RAW} -> {OUT}")
    OUT.mkdir(parents=True, exist_ok=True)
    m = load("manifest.json")
    tools = piece_tools()
    defaults = {d["type"]: d["fields"] for d in load("status_effect_defaults.json")}

    items, creatures, pieces, procs, sources = [], [], [], [], []
    served = {}  # feast item -> the item set out with the Serving Tray to make it
    for name, p in PREFABS.items():
        if c := creature(name, p):
            creatures.append(c)
        if (pc := piece(name, p, tools)) and not tray_food(pc):
            pieces.append(pc)
        elif pc and pc["resources"][0]["item"] != name:
            served[name] = pc["resources"][0]["item"]
        if p["isItem"] and (i := item(name, p)):
            items.append({**i, "servedFrom": served.get(name)})
        procs.extend(processing(name, p))
        if not p["isItem"] and not has(p, "Piece") and (s := source(name, p)):
            sources.append(s)
    place_sources(sources)
    place_pieces(pieces)
    sources += location_containers()
    spawn_list = spawns()
    sources += fishing(spawn_list)
    sources += traders()

    prune_item_fields(items)
    resolve_hits(items, creatures)
    recipes = [recipe(r) for r in load("recipes.json")]
    seasons(pieces, recipes)
    mark_enemy_only(items, creatures, recipes, procs, sources, pieces)
    upgrader_items(items, recipes)
    guardian_powers(items)
    location_list = locations()
    room_list = dungeons(location_list, {x["id"] for x in sources + pieces + creatures})
    revealed_by(location_list)
    mark_stages(items, creatures, pieces, recipes, procs, sources, spawn_list, location_list)
    effects = [status_effect(e, defaults) for e in load("status_effects.json")]
    effect_stages(effects, items, creatures)
    data = {
        "items.json": items,
        "recipes.json": recipes,
        "creatures.json": creatures,
        "spawns.json": spawn_list,
        "pieces.json": pieces,
        "processing.json": sorted(procs, key=lambda x: (x["station"], x["from"], x["to"])),
        "sources.json": sources,
        "locations.json": location_list,
        "rooms.json": room_list,
        "alt_biomes.json": alt_biomes(),
        "status_effects.json": effects,
    }
    for name, v in data.items():
        write(name, v)
    write("player.json", player())
    write("raids.json", raids())
    write("meta.json", {
        "gameVersion": m["gameVersion"], "networkVersion": m["networkVersion"], "dumperVersion": m["dumperVersion"],
        "steamBuildId": steam_build_id(),
        "pieceTags": [text(tok) for _, tok in sorted(USAGE_TAGS.values())],  # the build menu's tag list, in order
        "counts": {k.removesuffix(".json"): len(v) for k, v in data.items()},
        "unresolvedTokens": sorted(unresolved),
        "skippedRefs": sorted(skipped_refs),
    })
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
