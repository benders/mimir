"""A tiny synthetic raw dump, in the plugin's output layout, for the normalize tests.

Every name and number here is invented: no game data is checked in. Builders fill in the fields
normalize.py reads with neutral defaults; keyword arguments override them (m_ prefix added).

    write_dump(Path("/tmp/raw"))   # manifest.json, prefabs/, recipes.json, localization/, ...
"""
import json
from pathlib import Path


def R(name):
    return {"$ref": name}


def S(name):
    return {"$sprite": name}


def m(**kw):
    return {f"m_{k}": v for k, v in kw.items()}


def comp(type_, fields, path=None, **shape):
    """shape: the plugin's physical extent keys (colliders, scale, inactive, forceField)."""
    c = {"type": type_, "fields": fields}
    if path:
        c["path"] = path
    c.update(shape)
    return c


def sphere(radius, **kw):
    return {"type": "SphereCollider", "radius": radius, "center": [0, 0, 0], "trigger": True, "enabled": True, **kw}


def capsule(radius, height):
    return {"type": "CapsuleCollider", "radius": radius, "height": height, "direction": 1, "center": [0, 0, 0],
            "trigger": True, "enabled": True}


def plant(**kw):
    return {**m(growTime=100, growTimeMax=150, biome="Meadows", needCultivatedGround=True, tolerateCold=False,
                tolerateHeat=True, growRadius=0.5, growRadiusVines=0, attachDistance=0, destroyIfCantGrow=False),
            **m(**kw)}


def prefab(name, *components, is_item=False):
    return {"name": name, "isItem": is_item, "components": [comp("ZNetView", {}), *components]}


def with_components(p, *components):
    return {**p, "components": p["components"] + list(components)}


DAMAGES = {f"m_{k}": 0 for k in
           ("damage", "blunt", "slash", "pierce", "chop", "pickaxe", "fire", "frost", "lightning", "poison", "spirit")}


def damages(**kw):
    return {**DAMAGES, **m(**kw)}


def attack(**kw):
    return {**m(attackAnimation="swing", attackType="Horizontal", attackStamina=10, attackEitr=0, attackHealth=0,
                attackHealthPercentage=0, damageMultiplier=1, attackProjectile=None, projectiles=1), **m(**kw)}


def shared(**kw):
    return {**m(
        name="", description="", itemType="Material", icons=[], weight=1.0, value=0, maxStackSize=1, maxQuality=1,
        teleportable=True, dlc="", skillType="None", toolTier=0, damages=damages(), damagesPerLevel=damages(),
        attackForce=0, backstabBonus=1, armor=0, armorPerLevel=0, blockPower=0, blockPowerPerLevel=0,
        deflectionForce=0, deflectionForcePerLevel=0, timedBlockBonus=1, useDurability=False, maxDurability=100,
        durabilityPerLevel=50, useDurabilityDrain=1, canBeReparied=True, attack=attack(attackAnimation=""),
        secondaryAttack=attack(attackAnimation=""), ammoType="", food=0, foodStamina=0, foodEitr=0, foodBurnTime=0,
        foodRegen=0, isDrink=False, movementModifier=0, damageModifiers=[], equipStatusEffect=None,
        consumeStatusEffect=None, setName="", setSize=0, setStatusEffect=None, buildPieces=None), **m(**kw)}


def item(name, /, **kw):
    return prefab(name, comp("ItemDrop", {"m_itemData": {"m_shared": shared(**kw)}}), is_item=True)


def character(type_="Humanoid", **kw):
    return comp(type_, {**m(
        name="", faction="ForestMonsters", group="", boss=False, defeatSetGlobalKey="", health=100, regenAllHPTime=3600,
        damageModifiers={**{f"m_{k}": "Normal" for k in ("blunt", "slash", "pierce", "fire", "frost", "poison")},
                         "m_spirit": "Immune"},  # most creatures, as in the game
        walkSpeed=2, runSpeed=5, swimSpeed=2, canSwim=True, flyFastSpeed=0, flying=False, defaultItems=[],
        randomWeapon=[], randomShield=[], randomArmor=[], randomSets=[], randomItems=[]), **m(**kw)})


def char_drop(item, **kw):
    return {**m(prefab=R(item), amountMin=1, amountMax=1, chance=1, onePerPlayer=False, levelMultiplier=True,
                levelMultiplierNotAmount=False), **m(**kw)}


def req(item, amount=1, per_level=0, recover=True, upgrader=None):
    r = m(resItem=R(item), amount=amount, amountPerLevel=per_level, recover=recover)
    if upgrader is not None:
        r["m_upgraderResource"] = upgrader
    return r


def piece(name, /, *extra, **kw):
    return prefab(name, comp("Piece", {**m(
        name="", description="", icon=None, enabled=True, category="Misc", craftingStation=None, resources=[],
        comfort=0, comfortGroup="None", onlyInBiome="None", dlc=""), **m(**kw)}),
        comp("WearNTear", m(health=400, materialType="Wood", damages={"m_fire": "Weak", "m_chop": "Normal"})),
        *extra)


def drop_table(*drops, **kw):
    return {**m(dropMin=1, dropMax=1, dropChance=1, oneOfEach=False,
                drops=[m(item=R(i), stackMin=lo, stackMax=hi, weight=w) for i, lo, hi, w in drops]), **m(**kw)}


def recipe(name, item, station=None, level=1, resources=(), /, **kw):
    return {"name": name, "type": "Recipe", "fields": {**m(
        item=R(item), amount=1, enabled=True, craftingStation=R(station) if station else None,
        minStationLevel=level, repairStation=None, noCraftOnlyUpgrade=False, requireOnlyOneIngredient=False,
        resources=list(resources)), **m(**kw)}}


def spawner(creature, **kw):
    return {**m(prefab=R(creature), enabled=True, devDisabled=False, biome="Meadows", biomeArea="Everything",
                maxSpawned=2, spawnInterval=90, spawnChance=50, groupSizeMin=1, groupSizeMax=1, minLevel=1, maxLevel=3,
                spawnAtDay=True, spawnAtNight=True, minAltitude=0, maxAltitude=1000, requiredGlobalKey="",
                requiredEnvironments=[], huntPlayer=False, overrideLevelupChance=-1, levelUpMinCenterDistance=0), **m(**kw)}


def creature_spawner(creature, **kw):
    return {**m(creaturePrefab=R(creature), minLevel=1, maxLevel=1, respawnTimeMinuts=0), **m(**kw)}


def spawners(*components):
    """A location or room: game components, as children of the root object."""
    return [comp(t, f, path=f"child{i}") for i, (t, f) in enumerate(components)]


def container(*drops, name="$piece_chest"):
    return ("Container", {"m_name": name, **m(defaultItems=drop_table(*drops))})


def zone_location(name, biome, enable=True, **kw):
    return {**m(name=name, prefabName=name, enable=enable, biome=biome, biomeArea="Everything", quantity=20,
                unique=False, prioritized=False, minDistance=0, maxDistance=0, minDistanceFromSimilar=0,
                iconPlaced=False, iconAlways=False, centerFirst=False, minAltitude=-1000, maxAltitude=1000,
                inForest=False, forestTresholdMin=0, forestTresholdMax=1, exteriorRadius=10, minTerrainDelta=0,
                maxTerrainDelta=2, group="", maxDistanceFromSimilar=0, groupMax="", minimumVegetation=0,
                maximumVegetation=1, surroundCheckVegetation=False, surroundCheckDistance=20, surroundCheckLayers=2,
                surroundBetterThanAverage=0, clearArea=False), **m(**kw)}


def event(name, biome, *spawns, **kw):
    return {**m(name=name, enabled=True, devDisabled=False, random=True, duration=90, nearBaseOnly=True, eventRange=96,
                pauseIfNoPlayerInArea=True, biome=biome, startMessage="$event_test", endMessage="",
                requiredGlobalKeys=[], notRequiredGlobalKeys=["defeated_chief"], altRequiredKnownItems=[],
                altRequiredNotKnownItems=[], altRequiredPlayerKeysAny=[], altRequiredPlayerKeysAll=[],
                altNotRequiredPlayerKeys=[], forceEnvironment="", spawn=list(spawns)), **m(**kw)}


SE_DEFAULTS = m(name="", tooltip="", icon=None, category="", ttl=0, cooldown=0, startMessage="", mods=[],
                healthRegenMultiplier=1, staminaRegenMultiplier=1, percentigeDamageModifiers=damages(),
                runStaminaDrainModifier=0)

TRANSLATIONS = {
    "piece_chest": "Strongbox",
    "item_wood": "Twig", "item_wood_desc": "A stick.",
    "skill_swords": "Blades",
    "location_lair": "Chief's Lair", "location_stash": "Hidden Stash", "piece_vegvisir": "Vegvisir", "piece_maptable": "Map Table",
    "item_ore": "Rustore", "item_ingot": "Ingot",
    "item_buckler": "Test Buckler",
    "item_sword": "Test Sword", "item_sword_desc": "Sharp <b>enough</b>.",
    "item_helmet": "Pot Helm", "item_fish": "Glimfish", "item_pearl": "Moon Pearl", "item_javelin": "Test Javelin", "item_mace": "Mace", "item_frostrod": "Frost Rod", "item_thunderrod": "Thunder Rod", "item_clusterrod": "Cluster Rod", "item_longbow": "Longbow", "item_arbal": "Arbal", "item_dart": "Dart", "item_mead": "Fizz Mead", "item_coins": "Coins", "item_charm": "Lucky Charm", "npc_vendor": "Old Vendor", "hud_satchel": "Big Satchel", "hud_satchel_tooltip": "A roomy bag.",
    "item_hammer": "Mallet", "item_tray": "Tray", "item_feast": "Feast", "item_feast_material": "Feast to set out", "piece_platter": "Platter", "item_shard": "Shard", "item_bite": "Bite",
    "enemy_raider": "Raider", "piece_bench": "Bench", "piece_dome": "Dome", "piece_torch": "Torch", "piece_candle": "Candle", "piece_pyre": "Pyre", **{f"tag_{k}": v for k, v in (  # build menu tags (Piece.UsageTagFlags)
        ("misc", "Misc."), ("crafting", "Crafting"), ("building", "Building"), ("floor", "Flooring"), ("wall", "Walls"),
        ("roof", "Roofing"), ("architecture", "Architecture"), ("furniture", "Furniture"), ("lighting", "Lighting"),
        ("decor", "Decor"), ("storage", "Storage"), ("transport", "Transportation"), ("food", "Food"), ("mead", "Mead"),
        ("feasts", "Feasts"), ("defense", "Defence"), ("stacks", "Piles and Stacks"), ("stairs", "Stairs"),
        ("doors", "Doors and Windows"), ("seasonal", "Seasonal Items"))}, "piece_lootchest": "Loot chest", "item_marble": "Marble", "piece_anvil": "Anvil", "piece_kiln": "Kiln",
    "piece_bush": "Twig Bush", "piece_creeper": "Creeper", "piece_orerock": "Ore Rock", "piece_husk": "Husk", "se_fizz": "Fizzy",
    "enemy_pup": "Pup", "enemy_chief_p2": "Chief Risen", "enemy_imp": "Imp", "enemy_shade": "Shade", "enemy_sprite": "Sprite", "enemy_moth": "Moth", "enemy_singer": "Singer", "item_wand": "Wand", "item_rod": "Summoning Rod", "enemy_chief": "<color=orange>Chief</color>", "item_egg": "Egg", "item_saddle": "Saddle", "item_nectar": "Nectar", "item_ichor": "Ichor", "item_dust": "Dust",
    "item_hat": "Party Hat", "piece_tree": "Winter Tree", "piece_hive": "Hive", "piece_lure": "Lure", "piece_glow": "Glow", "piece_tap": "Tap", "piece_wildhive": "Wild Hive", "event_test": "Something stirs",
}


def raider(name, **kw):
    return prefab(name,
                  character(**{**dict(name="$enemy_raider", health=150, defaultItems=[R("Bite"), R("FW_Helmet")],
                                      damageModifiers={"m_blunt": "Weak", "m_slash": "Normal", "m_fire": "Immune", "m_frost": "Weak",
                                                       "m_spirit": "Ignore", "m_chop": "Ignore", "m_pickaxe": "Ignore"}),
                               **kw}),
                  comp("CharacterDrop", {"m_drops": [char_drop("Ore", amountMax=3, chance=0.5),
                                                      char_drop("vfx_Poof")]}),  # effect prefab: skipped ref
                  comp("Tameable", m(fedDuration=600, tamingTime=1800, commandable=True, saddleItem=R("Saddle"))),
                  comp("MonsterAI", m(consumeItems=[R("Fish")], afraidOfFire=True, avoidWater=False, consumeRange=1.5,
                                      consumeSearchRange=8, alertRange=7, fleeIfNotAlerted=True)),
                  comp("Procreation", m(offspring=R("Pup"), updateInterval=20, totalCheckRange=12, maxCreatures=6,
                                        partnerCheckRange=2, pregnancyChance=0.25, pregnancyDuration=40,
                                        requiredLovePoints=2)),
                  comp("Sadle", m(maxStamina=150, runStaminaDrain=2, swimStaminaDrain=6, staminaRegen=0.3,
                                  staminaRegenHungry=0.15), path="Visual/Saddle"),  # on a child object
                  comp("MovementDamage", m(runDamageObject={"$ref": name, "path": "Visual/Run"}, speedTreshold=4)),
                  comp("Aoe", m(damage=damages(blunt=15, chop=25), hitInterval=3, hitEnemy=True, hitCharacters=True,
                                hitProps=True), path="Visual/Run"))


def prefabs():
    return [
        item("Wood", name="$item_wood", description="$item_wood_desc", icons=[S("Wood")], maxStackSize=50),
        item("Ore", name="$item_ore", icons=[S("Ore")], maxStackSize=30, teleportable=False),
        item("Ingot", name="$item_ingot", icons=[S("Ingot")], maxStackSize=30),
        item("Sword", name="$item_sword", description="$item_sword_desc", itemType="OneHandedWeapon",
             icons=[S("Sword"), S("Sword (gold)")], maxQuality=4, skillType="Swords",
             damages=damages(slash=30, fire=5), damagesPerLevel=damages(slash=6), blockPower=10,
             blockPowerPerLevel=0.5, useDurability=True, attack=attack(attackAdrenaline=2, attackChainLevels=2), movementModifier=-0.05,
             damageModifiers=[{"m_type": "Fire", "m_modifier": "Resistant"},
                              {"m_type": "Pierce", "m_modifier": "Normal"}],
             setName="tester", setSize=2, setStatusEffect=R("SE_Fizz")),
        item("Buckler", name="$item_buckler", itemType="Shield", icons=[S("Helmet")], maxQuality=3,
             skillType="Blocking", blockPower=20, blockPowerPerLevel=5, timedBlockBonus=2,
             blockAdrenaline=3, perfectBlockAdrenaline=0),
        item("Helmet", name="$item_helmet", itemType="Helmet", icons=[S("Helmet")], armor=4, armorPerLevel=2),
        item("Hat", name="$item_hat", itemType="Helmet", icons=[S("Helmet")]),  # only craftable in season
        item("HelmetFem", name="$item_helmet", itemType="Helmet", icons=[S("Helmet")], armor=5),  # "Pot Helm (female)"
        item("WoodOld", name="$item_wood", description="$item_wood_desc", icons=[S("Wood")], maxStackSize=50),  # copy
        item("FW_Helmet", name="$item_helmet", itemType="Helmet", icons=[S("Helmet")], armor=8),  # carried copy
        item("SP_Helmet", name="$item_helmet", itemType="Helmet", icons=[S("Helmet")]),  # unused copy
        item("SP_Sword", name="Other Sword", itemType="OneHandedWeapon", icons=[S("Sword")],
             attack=attack(attackAnimation="beam", attackType="Projectile")),  # renamed: not a copy
        with_components(item("Fish", name="$item_fish", icons=[S("Fish")], upgradeChance=0.5, breakChance=1,
                             breakReturnIngreientsAmount=0.25),  # also the Sword's upgrader resource  # caught with Wood in the Ocean
                        comp("Fish", m(name="$item_fish", baits=[m(bait=R("Wood"), chance=1)],
                                       extraDrops=drop_table(("Pearl", 1, 2, 1))))),
        item("Pearl", name="$item_pearl", icons=[S("Pearl")]),  # only from fishing
        item("Javelin", name="$item_javelin", itemType="OneHandedWeapon", icons=[S("Sword")], damages=damages(pierce=10),
             attack=attack(attackAnimation="throw", attackType="Projectile", attackProjectile=R("JavelinBolt"))),
        prefab("JavelinBolt", comp("Projectile", m(damage=damages(), respawnItemOnHit=True))),  # lands as the item
        item("Longbow", name="$item_longbow", itemType="Bow", icons=[S("Sword")], damages=damages(pierce=20, frost=4),
             damagesPerLevel=damages(pierce=5), maxQuality=2, ammoType="$ammo_dart",
             attack=attack(attackAnimation="throw", attackType="Projectile", bowDraw=True, drawDurationMin=2.5)),
        item("Arbal", name="$item_arbal", itemType="Bow", icons=[S("Sword")], damages=damages(pierce=50), ammoType="$ammo_dart",
             attack=attack(attackAnimation="throw", attackType="Projectile", requiresReload=True, reloadTime=4,
                           reloadAnimation="reload_test", blockReloadTime=0)),
        item("FrostRod", name="$item_frostrod", itemType="TwoHandedWeapon", icons=[S("Sword")], skillType="ElementalMagic",
             damages=damages(frost=30), attack=attack(attackAnimation="rapid", attackType="Projectile", attackStamina=0,
                                                      attackEitr=5, loopingAttack=True, projectileBursts=999,
                                                      burstInterval=0.2, perBurstResourceUsage=True)),  # held: a shard per 0.2 s
        item("ThunderRod", name="$item_thunderrod", itemType="TwoHandedWeapon", icons=[S("Sword")], skillType="ElementalMagic",
             damages=damages(lightning=20), attack=attack(attackAnimation="throw", attackType="Projectile", projectiles=12,
                                                          requiresReload=True, reloadTime=2, reloadEitrDrain=25,
                                                          reloadAnimation="recharge_test", blockReloadTime=0,
                                                          attackProjectile=R("StrikeBolt"))),  # recharges with eitr, no ammo
        prefab("StrikeBolt", comp("Projectile", m(damage=damages(), spawnOnHit=R("StrikeAoe"), randomSpawnOnHit=[],
                                                  spawnCount=1, projectilesInheritHitData=False))),
        prefab("StrikeAoe", comp("Aoe", m(damage=damages(lightning=400), useAttackSettings=False), path="ROD"),
               comp("Aoe", m(damage=damages(lightning=80), useAttackSettings=False, chainObj=R("ChainBolt")), path="AREA")),
        prefab("ChainBolt", comp("Aoe", m(damage=damages(lightning=75), useAttackSettings=False, chainObj=R("ChainBolt")))),
        item("ClusterRod", name="$item_clusterrod", itemType="TwoHandedWeapon", icons=[S("Sword")], skillType="ElementalMagic",
             damages=damages(fire=12), attack=attack(attackAnimation="throw", attackType="Projectile",
                                                     attackProjectile=R("ClusterBolt"))),
        prefab("ClusterBolt", comp("Projectile", m(damage=damages(fire=60), spawnOnHit=R("Splinter"), randomSpawnOnHit=[],
                                                   spawnCount=4, projectilesInheritHitData=True,
                                                   onlySpawnedProjectilesDealDamage=True))),  # 4 splinters, each the whole hit
        prefab("Splinter", comp("Projectile", m(damage=damages(), randomSpawnOnHit=[]))),
        item("Mace", name="$item_mace", itemType="OneHandedWeapon", icons=[S("Sword")], skillType="Clubs",
             damages=damages(blunt=10, spirit=5), damagesPerLevel=damages(blunt=2), maxQuality=2, attack=attack(attackChainLevels=2),
             secondaryAttack=attack(attackStamina=20, damageMultiplier=3)),  # spirit: left out of DPS
        item("Dart", name="$item_dart", itemType="Ammo", icons=[S("Sword")], damages=damages(pierce=10), ammoType="$ammo_dart"),
        item("DartBlunt", name="$item_dart", itemType="Ammo", icons=[S("Sword")], damages=damages(blunt=4), ammoType="$ammo_dart"),
        with_components(item("Mead", name="$item_mead", itemType="Consumable", icons=[S("Mead")], consumeStatusEffect=R("SE_Fizz")),
                        *piece("Mead", name="$item_mead", resources=[req("Mead")])["components"][1:]),  # set out with the Tray
        item("Hammer", name="$item_hammer", itemType="Tool", icons=[S("Hammer")], buildPieces=R("_HammerTable")),
        item("Feaster", name="$item_tray", itemType="Tool", icons=[S("Hammer")], buildPieces=R("_FeasterTable")),
        piece("Platter", name="$piece_platter", resources=[req("Mead"), req("Wood", 2)]),  # two materials: still a piece
        item("Feast_Material", name="$item_feast_material", icons=[S("Mead")]),  # crafted, set out as the Feast
        with_components(item("Feast", name="$item_feast", itemType="Consumable", icons=[S("Mead")], food=30),
                        *piece("Feast", name="$item_feast", resources=[req("Feast_Material")])["components"][1:]),
        item("Bite", name="$item_bite", itemType="OneHandedWeapon", attack=attack(attackStamina=0), attackStatusEffect=R("SE_Stun"),
             damages=damages(pierce=12, chop=20)),  # no icon: internal attack item; players are immune to chop
        item("Spit", name="$item_bite", itemType="OneHandedWeapon", damages=damages(poison=5),
             attack=attack(attackType="Projectile", attackProjectile=R("SpitBolt"))),  # placeholder name; the pool it leaves does the damage
        prefab("SpitBolt", comp("Projectile", m(damage=damages(), spawnOnHit=R("SpitPool"), randomSpawnOnHit=[],
                                                onlySpawnedProjectilesDealDamage=True, projectilesInheritHitData=False))),
        prefab("SpitPool", comp("Aoe", m(damage=damages(poison=9), useAttackSettings=True))),
        prefab("BombBolt", comp("Projectile", m(damage=damages(pickaxe=1), spawnOnHit=R("BombBlast"), randomSpawnOnHit=[],
                                                projectilesInheritHitData=False))),  # a thrown bomb's explosion mines
        prefab("BombBlast", comp("Aoe", m(damage=damages(blunt=50, pickaxe=40), useAttackSettings=False, toolTier=6))),
        item("Marble", name="$item_marble", icons=[S("Marble")]),  # only from breaking the LootChest
        item("Gem", name="$item_gem", icons=[S("Gem")]),  # unresolved name, only in a chest: reachable, so shown
        item("Dowser", name="Dowser", itemType="Utility", icons=[S("Dowser")],
             equipStatusEffect={"$asset": "Dowser", "type": "SE_Finder"}),  # finds buried beacons
        item("Shard", name="$item_shard", icons=[S("Shard")]),  # only from breaking the Altar
        item("Coins", name="$item_coins", icons=[S("Coins")]),
        item("Charm", name="$item_charm", itemType="Trinket", icons=[S("Charm")], maxAdrenaline=40,
             fullAdrenalineSE={"$asset": "SE_Fizz", "type": "SE_Stats"}),  # only sold by the vendor, for Coins
        item("Mystery", name="$item_missing"),  # unresolved token, no source: hidden
        item("OddBar", name="$item_oddbar", description="$item_oddbar_desc", icons=[S("Ingot")]),  # unresolved, craftable: shown as "Odd Bar"
        raider("Raider"),
        raider("Raider_sleeping"),  # identical copy: merged into Raider's page
        raider("Raider_Ranged", health=120, defaultItems=[R("Bite"), R("Spit"), R("FW_Helmet")]),  # differs: "Raider (archer)"
        prefab("Pup", character(name="$enemy_pup", health=20), comp("Growup", m(grownPrefab=R("Raider"), growTime=900))),
        prefab("Chief", character(name="$enemy_chief", health=900, boss=True, deathEffects={"m_effectPrefabs": [
            {"m_prefab": R("vfx_Poof")}, {"m_prefab": R("Chief_p2")},
            {"m_prefab": R("ChiefBurst")}]})),  # second phase: made when it dies; a burst that spawns a Shade
        prefab("Chief_p2", character(name="$enemy_chief_p2", health=1200, boss=True, regenAllHPTime=1800,
                                        damageModifiers={"m_frost": "Resistant", "m_spirit": "Immune"},
                                        weakSpots=[{"$ref": "Chief_p2", "path": f"Body/{n}", "component": "WeakSpot"}
                                                   for n in ("WEAKSPOT_HORN", "Gem", "Gem (1)")]),
               *(comp("WeakSpot", {"m_damageModifiers": {"m_pierce": "VeryWeak", "m_spirit": "Immune"}}, path=f"Body/{n}")
                 for n in ("Gem", "Gem (1)")),
               comp("WeakSpot", {"m_damageModifiers": {"m_blunt": "Weak", "m_spirit": "Normal"}}, path="Body/WEAKSPOT_HORN"),
               comp("WeakSpot", {"m_damageModifiers": {"m_fire": "VeryWeak"}}, path="Body/WeakSpot_tail")),  # not listed: unused
        prefab("Imp", character(name="$enemy_imp", health=30, faction="Dverger"),  # only summoned, by the Rod
               comp("MonsterAI", m(aggravatable=True, privateAreaTriggerTreshold=5))),  # neutral until provoked
        item("Rod", name="$item_rod", itemType="OneHandedWeapon", icons=[S("Rod")],
             attack=attack(attackProjectile=R("RodBolt"))),
        prefab("RodBolt", comp("Projectile", m(spawnOnHit=R("RodSpawn"), randomSpawnOnHit=[]))),
        prefab("Shade", character(name="$enemy_shade", health=10, damageModifiers={"m_spirit": "Normal"})),  # made by the Chief's death burst
        prefab("ChiefBurst", comp("Projectile", m(spawnOnHit=R("BurstSpawn"), randomSpawnOnHit=[]))),
        prefab("Sprite", character(name="$enemy_sprite", health=10),  # only summoned, by the Wand's ability
               comp("Tameable", m(fedDuration=0, tamingTime=0, commandable=True, saddleItem=None, startsTamed=True))),
        item("Wand", name="$item_wand", itemType="OneHandedWeapon", icons=[S("Rod")],
             attack=attack(attackProjectile=R("WandSpawn"))),  # the attack's prefab is the ability itself
        prefab("Moth", character(name="$enemy_moth", health=5)),  # only in an alt biome
        prefab("Singer", character(name="$enemy_singer", health=50)),  # one of the offering's three
        prefab("Wisp", character(name="$enemy_missing", health=10)),  # unresolved name, never spawns: hidden
        with_components(item("Egg", name="$item_egg", icons=[S("Egg")]), comp("EggGrow", m(grownPrefab=R("Pup"), growTime=500, tamed=True, requireNearbyFire=True,
                                                                      requireUnderRoof=False))),
        item("Saddle", name="$item_saddle", icons=[S("Saddle")]),  # rides the Raider (its Sadle)
        prefab("Spawner_Raider", comp("CreatureSpawner", creature_spawner("Raider"))),
        prefab("Player", character(name="Player"), comp("Player", m(
            maxAdrenaline=0, adrenalineDegen=[[0, 2], [1, 3]], adrenalineDegenDelay=[[0, 8], [1, 4]],
            adrenalineGainMultiplier=[[0, 1], [1, 1]], perfectDodgeAdrenaline=4, staggerEnemyAdrenaline=6,
            attackMissAdrenaline=0, nonBlockDamageAdrenaline=-1, baseHP=20, baseStamina=40, hardDeathCooldown=300)),
               comp("Skills", m(DeathLowerFactor=0.1, skills=[{"m_skill": "Swords", "m_increseStep": 1},
                                                             {"m_skill": "Run", "m_increseStep": 0.2}]))),  # Run: no name
        piece("Bench", comp("CraftingStation", m(name="$piece_bench", rangeBuild=20, craftRequireRoof=True,
                                                 craftRequireFire=False)),
              comp("EffectArea", {"m_type": "Heat, PlayerBase"}, path="PlayerBase",  # counts as a base for raids
                   colliders=[capsule(20, 200)]),
              name="$piece_bench", icon=S("Bench"), category="Crafting", resources=[req("Wood", 10)],
              usage="Crafting, Furniture"),  # listed under both tags
        piece("Dome", comp("ShieldGenerator", m(minShieldRadius=10, maxShieldRadius=25, shieldDome=R("Dome") | {"path": "Field"})),
              comp("EffectArea", {"m_type": "PlayerBase"}, path="PlayerBase", inactive=True, colliders=[capsule(30, 200)]),  # spare: off
              comp("EffectArea", {"m_type": "PlayerBase"}, path="PlayerBase", scale=[0.5, 0.5, 0.5], colliders=[sphere(20)]),
              comp("EffectArea", {"m_type": "NoMonsters"}, path="Field/Inner/NoMonsters", inactive=True,
                   scale=[2, 2, 2], colliders=[sphere(0.5)]),  # under the dome: scales with its radius
              comp("Demister", m(disableForcefieldDelay=0), path="Mist",
                   forceField={"shape": "Sphere", "startRange": 0, "endRange": 12}),
              name="$piece_dome", blockRadius=15, blockingPieces=[R("Dome") | {"component": "Piece"}]),
        piece("Torch", comp("Fireplace", m(playerBaseObject=R("Torch") | {"path": "PlayerBase"},
                                           enabledObject=R("Torch") | {"path": "_enabled"})),
              comp("EffectArea", {"m_type": "PlayerBase"}, path="PlayerBase", colliders=[sphere(20)]),
              name="$piece_torch"),  # on only when a player built it, lit or not
        piece("CampFire", comp("Fireplace", m(playerBaseObject=R("CampFire") | {"path": "PlayerBase"})),
              comp("EffectArea", {"m_type": "PlayerBase"}, path="PlayerBase", colliders=[sphere(20)]),
              name="$piece_torch"),  # a trader's: nobody builds it, so no base
        piece("Candle", comp("Fireplace", m(fullObject=R("Candle") | {"path": "full"}, halfObject=R("Candle") | {"path": "half"},
                                            enabledObjectHigh=R("Candle") | {"path": "high"})),
              comp("EffectArea", {"m_type": "PlayerBase"}, path="high/PlayerBase", colliders=[sphere(10)]),
              comp("EffectArea", {"m_type": "PlayerBase"}, path="half/PlayerBase", inactive=True, colliders=[sphere(10)]),
              name="$piece_candle"),  # on while it has fuel
        piece("Pyre", comp("EffectArea", {"m_type": "PlayerBase"}, path="PlayerBase", scale=[0, 0, 0], colliders=[sphere(20)]),
              name="$piece_pyre"),  # scaled to nothing: no base
        piece("piece_bench", name="$piece_bench", icon=S("Bench"), comfort=2),  # not buildable: "Bench (world)"
        piece("LootChest", comp(*container(("Gem", 1, 2, 3), ("Coins", 5, 10, 1), name="$piece_lootchest")),
              name="$piece_lootchest", resources=[req("Marble", 7), req("Wood", 2, recover=False)]),  # breaks: 2 Marble
        piece("Anvil", comp("StationExtension", m(craftingStation=R("Bench"))),
              name="$piece_anvil", icon=S("Anvil"), category="Crafting", craftingStation=R("Bench"),
              resources=[req("Ingot", 4, recover=False)]),
        piece("Kiln", comp("Smelter", m(conversion=[m(**{"from": R("Ore"), "to": R("Ingot")}),
                                                    m(**{"from": R("Ore"), "to": R("Ingot")}),  # listed twice
                                                    m(**{"from": R("Ore"), "to": None})],
                                        secPerProduct=30, fuelItem=R("Wood"), fuelPerProduct=2, maxOre=10)),
              name="$piece_kiln", icon=S("Kiln"), craftingStation=R("Bench"), resources=[req("Wood", 5)],
              comfort=1, comfortGroup="Fire"),
        item("Nectar", name="$item_nectar", icons=[S("Nectar")]),  # only from the Hive piece
        item("Ichor", name="$item_ichor", icons=[S("Ichor")]),  # only from the Tap piece, which needs a Root
        item("Dust", name="$item_dust", icons=[S("Dust")]),  # from Tap2, whose Root2 isn't in the world
        piece("Tree", name="$piece_tree", icon=S("Tree"), enabled=False, resources=[req("Wood", 1)]),  # seasonal
        piece("Hive", comp("Beehive", m(honeyItem=R("Nectar"), secPerUnit=600, maxHoney=4, biome="Meadows, BlackForest")),
              name="$piece_hive", icon=S("Hive"), resources=[req("Wood", 10)]),
        piece("Tap", comp("SapCollector", m(spawnItem=R("Ichor"), secPerUnit=60, maxLevel=10, mustConnectTo=R("Root"))),
              name="$piece_tap", icon=S("Tap"), resources=[req("Wood", 4)]),
        piece("Tap2", comp("SapCollector", m(spawnItem=R("Dust"), secPerUnit=60, maxLevel=10, mustConnectTo=R("Root2"))),
              name="$piece_tap", icon=S("Tap"), resources=[req("Wood", 4)]),
        prefab("Altar", comp("Destructible", m(health=100, minToolTier=0, damages={}, spawnWhenDestroyed=R("Shard")))),
        prefab("GuardStone", comp("ItemStand", m(name="$guard", supportedItems=[R("Shard")], guardianPower=R("SE_Ward")))),
        prefab("CupHolder", comp("ItemStand", m(name="$cup", supportedItems=[R("Wood")], guardianPower=None))),  # an altar's stand
        prefab("Orb", comp("Destructible", m(health=100, minToolTier=0, damages={}, spawnWhenDestroyed=None)),
               comp("TriggerPersistentEventOnDestroy", {"_eventInternalName": "siege", "_stopEvent": False})),  # no drops
        prefab("SiegeCore", comp("Destructible", m(health=100, minToolTier=0, damages={}, spawnWhenDestroyed=R("Shard"))),
               comp("TriggerPersistentEventOnDestroy", {"_eventInternalName": "siege", "_stopEvent": True})),  # the
        # siege places it: never in the world otherwise
        prefab("WildHive", comp("WearNTear", m(health=20, materialType="Wood", damages={"m_fire": "Weak"})),
               comp("DropOnDestroyed", m(dropWhenDestroyed=drop_table(("Wood", 1, 3, 1), ("Ore", 1, 1, 1))))),
        prefab("Bush", comp("Pickable", m(overrideName="$piece_bush", itemPrefab=R("Wood"), amount=2,
                                          respawnTimeMinutes=240, extraDrops=drop_table())),
               comp("HoverText", m(text="ignored, Pickable has a name"))),
        prefab("OreRock", comp("MineRock", m(name="$piece_orerock", health=50, minToolTier=2,
                                             damageModifiers={"m_chop": "Immune", "m_pickaxe": "Normal"},
                                             dropItems=drop_table(("Ore", 1, 2, 1), ("Wood", 2, 1, 0.25),  # Wood: min above max
                                                                  ("vfx_Poof", 1, 1, 1), dropMax=3)))),
        prefab("Lode", comp("MineRock", m(name="Lode", health=50, minToolTier=0, damageModifiers={},
                                          dropItems=drop_table(("Ore", 1, 1, 1)))),
               comp("Beacon", m(range=50), path="Beacon")),  # buried in the Mountain: the Dowser finds it
        prefab("Boulder", comp("MineRock", m(name="Boulder", health=50, minToolTier=0, damageModifiers={},
                                             dropItems=drop_table()))),  # yields nothing: not a source
        prefab("Husk", comp("Destructible", m(health=1, minToolTier=0, damages={}, spawnWhenDestroyed=R("HuskShell")))),
        prefab("HuskShell", comp("MineRock", m(name="$piece_husk", health=5, minToolTier=0, damageModifiers={},
                                               dropItems=drop_table(("Shard", 1, 1, 1))))),  # placed only as the Husk
        prefab("Stub", comp("Pickable", m(overrideName="$piece_bush", itemPrefab=R("Ore"), amount=1,
                                          respawnTimeMinutes=0, extraDrops=drop_table()))),
        piece("Lure", comp("WispSpawner", m(spawnInterval=20, spawnChance=0.25, maxSpawned=2, maxSpawnedArea=8,
                                            onlySpawnAtNight=True, dontSpawnInCover=True, maxCover=0.5,
                                            wispPrefab=R("Glow"))),
              name="$piece_lure", icon=S("Hive"), resources=[req("Shard")]),
        prefab("Glow", comp("Pickable", m(overrideName="$piece_glow", itemPrefab=R("Ore"), amount=1,
                                          respawnTimeMinutes=0, extraDrops=drop_table()))),  # only from the Lure
        piece("Sapling", comp("Plant", plant(grownPrefabs=[R("Stub")])), name="$piece_bush",
              icon=S("Sapling"), resources=[req("Wood")]),
        piece("CreeperSapling", comp("Plant", plant(grownPrefabs=[R("Creeper")], biome="Meadows, Mountain",
                                                    growRadiusVines=2, attachDistance=2)),
              name="$piece_creeper", icon=S("Sapling"), resources=[req("Wood")]),
        prefab("Creeper", comp("Vine", m(  # a vine that never bears: no source
            size=1.5, growCheckTime=30, growTime=60, growTimePerBranch=40, growCheckChance=0.8,
            growCheckChancePerBranch=-0.5, growChance=1, closeEndChance=0, closeEndChancePerBranch=0.9,
            closeEndChancePerHeight=0.25, maxCloseEndChance=0.95, maxGrowUp=1000, maxGrowWidth=1,
            extraGrowWidthPerHeight=0.5, maxGrowEdgeIgnoreChance=0.25, growSides=True, growUp=True, growDown=False,
            growCollidersMinimum=0.75, maxBerriesWithinBlocker=0)),
               comp("WearNTear", m(health=20, materialType="Wood", damages={})),
               comp("Pickable", m(overrideName="", itemPrefab=R("Ore"), amount=3, respawnTimeMinutes=100,
                                  extraDrops=drop_table()))),
        prefab("Treasure", comp("PickableItem", m(itemPrefab=None, stack=0, randomItemPrefabs=[  # one of these
            m(itemPrefab=R("Wood"), stackMin=2, stackMax=4), m(itemPrefab=R("Ore"), stackMin=0, stackMax=0)]))),
        prefab("Gift", comp("PickableItem", m(itemPrefab=R("Ore"), stack=3, randomItemPrefabs=[]))),
        prefab("Spawner_Raider", comp("CreatureSpawner", creature_spawner("Raider", minLevel=2, maxLevel=2))),
        prefab("Crate", comp(*container(("Ore", 1, 1, 1), name="Crate"))),
        prefab("vfx_Poof"),
    ]


def subprefabs():
    """Non-networked prefabs (no ZNetView) referenced from the others: summon abilities, alt biomes, offerings."""
    return [
        {"name": "RodSpawn", "components": [comp("SpawnAbility", m(spawnPrefab=[R("Imp"), R("Wood")], maxSpawned=2,
            setMaxInstancesFromWeaponLevel=True, levelUpSettings=[m(skill="BloodMagic", skillLevel=0, setLevel=1, maxSpawns=1)]))]},  # creatures only; no Tameable: no per-player cap
        {"name": "BurstSpawn", "components": [comp("SpawnAbility", m(spawnPrefab=[R("Shade")]))]},
        {"name": "WandSpawn", "components": [comp("SpawnAbility", m(  # follows its summoner: capped at the Wand's quality
            spawnPrefab=[R("Sprite")], maxSpawned=10, setMaxInstancesFromWeaponLevel=True, copySkill="BloodMagic",
            copySkillToRandomFactor=0.02, levelUpSettings=[m(skill="BloodMagic", skillLevel=0, setLevel=1, maxSpawns=1)]))]},
        {"name": "AltBiomes_Test", "components": [comp("AltBiomeList", m(alts=[
            m(name="Moths", enabled=True, biome="Meadows, Swamp", spawn=[
                spawner("Moth", biome="Meadows, BlackForest"),  # the patch is only in Meadows and Swamp: Meadows
                spawner("Pup", biome="Plains")],  # no overlap: never spawns
              chance=0.25, minAmountSpawned=1, maxAmountSpawned=4, minDistanceFromCenter=800, minEdgeSize=40,
              maxEdgeSize=150, minAvgHeight=30, maxAvgHeight=10000, incompatibleAltBiomes=["Off"],
              levelUpChanceMultiplier=2, blockSpawnNames=["night_raider"],
              addVegetation=[m(name="bush_moths", prefab=R("Bush"), enable=True)],
              blockVegetationNames=["root_swamp", "bush_meadows"],  # Bush is added back: not listed as removed
              addLocations=[m(name="Stash", prefabName="Stash", enable=True)], blockLocationNames=["Camp"],
              forceEnvironment="", addEnvironments=[m(environment="Mist")], blockEnvironments=["Clear"]),
            m(name="Off", enabled=False, biome="Meadows", spawn=[spawner("Raider")])]))]},
        {"name": "ChoirOffering", "components": [comp("Humanoid", m(name="$enemy_singer"), path=f"Singer{n}")
                                                 for n in ("", " (1)", " (2)")]},
    ]


def recipes():
    return [
        recipe("Recipe_Sword", "Sword", "Bench", 2, [req("Ingot", 4, 2), req("Wood", 2, 1),
                                                     req("Fish", 1, 1, upgrader=True)]),
        recipe("Recipe_Helmet", "Helmet", "Bench", resources=[req("Ingot", 2, 1)]),
        recipe("Recipe_Mead", "Mead", amount=3, resources=[req("Fish", 1)]),
        recipe("Recipe_Hat", "Hat", resources=[req("Wood", 1)], enabled=False),
        recipe("Recipe_OddBar", "OddBar", resources=[req("Wood", 1)]),
        recipe("Recipe_Rod", "Rod", resources=[req("Wood", 1)]),
        recipe("Recipe_Wand", "Wand", resources=[req("Wood", 1)]),
        recipe("Recipe_Feaster", "Feaster", resources=[req("Wood", 1)]),
        recipe("Recipe_Feast", "Feast_Material", resources=[req("Wood", 3)]),
    ]


def status_effects():
    return [{"name": "SE_Fizz", "type": "SE_Stats", "fields": {**SE_DEFAULTS, **m(
        name="$se_fizz", tooltip="Bubbly.", icon=S("Mead"), category="mead", ttl=300, startMessage="ignored",
        mods=[{"m_type": "Poison", "m_modifier": "Resistant"}], healthRegenMultiplier=1.5,
        percentigeDamageModifiers=damages(fire=0.1), runStaminaDrainModifier=0)}},
            {"name": "SE_Ward", "type": "SE_Stats", "fields": {**SE_DEFAULTS, **m(name="$se_ward", ttl=300)}},  # a guardian power
            {"name": "SE_Stun", "type": "SE_Stats", "fields": {**SE_DEFAULTS, **m(name="$se_stun", ttl=2)}},  # Raider's bite
            {"name": "SE_Wet", "type": "SE_Stats", "fields": {**SE_DEFAULTS, **m(name="$se_wet", ttl=60)}},  # nothing gives it
            {"name": "Wet", "type": "SE_Stats", "fields": {**SE_DEFAULTS, **m(name="$se_fizz", ttl=60)}},  # mechanics pages link it
            {"name": "Frost", "type": "SE_Frost", "fields": {**SE_DEFAULTS, **m(  # the frost mechanics page reads it
                name="$se_fizz", freezeTimeEnemy=40, freezeTimePlayer=12, minSpeedFactor=0.2,
                frostSlowMultipliers=[{"m_modifier": "Resistant", "m_multiplier": 0.5},
                                      {"m_modifier": "Weak", "m_multiplier": 2}])}},
            {"name": "Rested", "type": "SE_Rested", "fields": {**SE_DEFAULTS, **m(name="$se_fizz", baseTTL=200,
                                                                                TTLPerComfortLevel=30)}},
            {"name": "Resting", "type": "SE_Cozy", "fields": {**SE_DEFAULTS, **m(name="$se_fizz", delay=5,
                                                                              statusEffect="Rested")}}]


def write_dump(raw: Path) -> Path:
    def dump(rel, data):
        f = raw / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, indent=1), encoding="utf-8")

    dump("manifest.json", {"gameVersion": "0.0.1", "networkVersion": 1, "dumperVersion": "test",
                           "generatedAt": "2000-01-01T00:00:00Z", "counts": {}, "warnings": []})
    dump("localization/English.json", TRANSLATIONS)
    for p in prefabs():
        dump(f"prefabs/{p['name']}.json", p)
    for p in subprefabs():
        dump(f"subprefabs/{p['name']}.json", p)
    dump("recipes.json", recipes())
    dump("status_effects.json", status_effects())
    dump("status_effect_defaults.json", [{"name": "SE_Stats", "type": "SE_Stats", "fields": SE_DEFAULTS}])
    dump("piece_tables.json", [{"name": "_HammerTable", "type": "PieceTable",
                                "fields": {"m_pieces": [R("Bench"), R("Anvil"), R("Kiln"), R("Hive"), R("Lure"), R("Tap"), R("Tap2"), R("Tree"),
                                                       R("Sapling"), R("CreeperSapling"), R("Torch"), R("Candle")]}},
                               {"name": "_FeasterTable", "type": "PieceTable", "fields": {"m_pieces": [R("Mead"), R("Platter"),
                                                                                                      R("Feast")]}}])
    dump("world/seasons.json", [{"name": "Winter", "type": "SeasonalItemGroup", "fields": {
        "_startDate": [1, 12], "_endDate": [6, 1], "Pieces": [R("Tree")],
        "Recipes": [{"$asset": "Recipe_Hat", "type": "Recipe"}]}}])
    dump("world/SpawnSystemList.json", [{"name": "Spawns", "type": "SpawnSystemList", "fields": {"m_spawners": [
        spawner("Raider", biome="Meadows, BlackForest", minLevel=1, maxLevel=2, spawnAtDay=False, name="night_raider",
                overrideLevelupChance=25, levelUpMinCenterDistance=500),
        spawner("Raider", enabled=False),
        spawner("Raider", devDisabled=True),
        spawner("vfx_Poof"),
        spawner("Spawner_Raider", biome="-1"),  # places a spawner, everywhere
        spawner("Raider_sleeping", biome="Meadows"),  # shown on Raider's page
        spawner("Fish", biome="Ocean"),  # a fish: its biomes go into the fishing source
        spawner("Pup", biome="-1", requiredPersistentEvent="siege"),  # only while the Orb's event runs
    ]}}])
    dump("world/RandEventSystem.json", [{"name": "_GameMain", "type": "RandEventSystem", "fields": {
        "m_eventIntervalMin": 30, "m_eventChance": 10, "m_events": [
        event("army_test", "Meadows, Swamp", spawner("Raider", biome="1023", minLevel=2, maxLevel=1, overrideLevelupChance=0), spawner("vfx_Poof"),
              altRequiredNotKnownItems=[R("Ore")], altNotRequiredPlayerKeys=["GP_Chief"]),
        event("army_off", "Meadows", spawner("Pup"), enabled=False),
        event("boss_chief", "Meadows", random=False),  # a boss fight's music, not a raid
    ]}}])
    dump("world/EnvMan.json", [{"name": "_GameMain", "type": "EnvMan", "fields": {"m_dayLengthSec": 600}}])
    dump("world/Game.json", [{"name": "_GameMain", "type": "Game", "fields": {
        "m_difficultyScaleRange": 50, "m_difficultyScaleMaxPlayers": 3, "m_healthScalePerPlayer": 0.5,
        "m_damageScalePerPlayer": 0.1}}])
    dump("world/ZoneSystem.json", [{"name": "_GameMain", "type": "ZoneSystem", "fields": {"m_altBiomeLists": [{"$ref": "AltBiomes_Test", "component": "AltBiomeList"}], "m_vegetation": [
        m(prefab=R("Root"), enable=True, biome="Mountain"), m(prefab=R("Root"), enable=True, biome="Swamp", name="root_swamp"),
        m(prefab=R("Root"), enable=False, biome="Plains"), m(prefab=R("Root2"), enable=False, biome="Plains"),
        m(prefab=R("Bush"), enable=True, biome="Meadows, Swamp"), m(prefab=R("Bush"), enable=True, biome="Meadows", name="bush_meadows"),
        m(prefab=R("Lode"), enable=True, biome="Mountain", groundOffset=-3)],
        "m_locations": [
        zone_location("Camp", "Swamp"),
        zone_location("Camp", "Plains"),  # same prefab placed in a second biome
        zone_location("Lair", "Mountain", minDistance=200, minDistanceFromCenter=600,
                      maxDistanceFromCenter=3000,  # both centre-distance pairs: the tighter wins
                      minAltitude=4, maxAltitude=100, maxTerrainDelta=4, exteriorRadius=20, clearArea=True,
                      group="Lairs", minDistanceFromSimilar=128, inForest=True, forestTresholdMin=0.5,
                      forestTresholdMax=1.2, maximumVegetation=0.8),
        zone_location("Ruin", "Meadows", enable=False),
        zone_location("Market", "Meadows", biomeArea="Median", quantity=5, unique=True, prioritized=True,
                      minDistance=1000, maxDistance=4000, minDistanceFromSimilar=500, iconPlaced=True),  # a trader's camp
        zone_location("Stash", "Meadows"),
        zone_location("Village", "Mountain", centerFirst=True, surroundCheckVegetation=True,
                      surroundBetterThanAverage=0.5, maxDistanceFromSimilar=300, groupMax="Lairs"),
    ]}}])
    dump("locations/Camp.json", {"name": "Camp", "components": [comp("Location", {}), *spawners(
        ("CreatureSpawner", creature_spawner("Raider", minLevel=3, maxLevel=1)),  # swapped levels
        ("CreatureSpawner", creature_spawner("Raider", minLevel=1, maxLevel=2, respawnTimeMinuts=30)),
        ("SpawnArea", m(maxNear=3, prefabs=[m(prefab=R("Pup"), weight=1, minLevel=1, maxLevel=1)])),
        ("CreatureSpawner", creature_spawner("vfx_Poof")),
        container(("Gem", 1, 1, 1), ("Wood", 2, 5, 3)),
        container(("Wood", 1, 1, 1), name="$piece_other"),  # unresolved name: its own source
        container(),  # empty default items: not a source
    )]})
    dump("locations/Lair.json", {"name": "Lair", "components": [comp("Location", m(hasInterior=True)), *spawners(
        ("OfferingBowl", m(bossPrefab=R("Chief"), bossItem=R("Ore"), bossItems=3)),
        ("OfferingBowl", m(bossPrefab=R("ChoirOffering"), bossItem=None, bossItems=1, useItemStands=True,
                           itemStandPrefix="CupHolder")),  # a group of creatures; takes one Wood per CupHolder stand
        ("DungeonGenerator", m(themes="Cave", algorithm="Dungeon", minRooms=3, maxRooms=9, requiredRooms=["cave_a"],
                               minRequiredRooms=1, alternativeFunctionality=True)),  # rooms picked by weight
        ("Door", m(name="$piece_irongate", keyItem=R("Gem"))),  # its dungeon is behind a locked gate
        ("Teleport", m(hoverText="$location_enter", enterText="$location_lair")),  # its name, shown on entering
    )], "instances": [
        {"prefab": "OreRock", "path": "cave/OreRock (2)"},  # an instance of a source inside the location
        {"prefab": "Orb", "path": "cave/Orb"},
        {"prefab": "piece_bench", "path": "cave/piece_bench (1)"},  # a non-buildable piece standing there
        {"prefab": "LootChest", "path": "cave/LootChest"},
        {"prefab": "Spawner_Raider", "path": "cave/Spawner_Raider"},
        {"prefab": "Spawner_Raider", "path": "cave/Spawner_Raider (1)", "randomSpawn": {"chance": 50}},  # count 1-2
        {"prefab": "Pup", "path": "cave/Pup"},  # a creature placed directly
        {"prefab": "Chief", "path": "boss/Chief"},  # the altar's boss, already standing there
        {"prefab": "CupHolder", "path": "altar/CupHolder"}, {"prefab": "CupHolder", "path": "altar/CupHolder (1)"},
        {"prefab": "CupHolder", "path": "altar/CupHolder (2)", "inactive": True},  # never placed: not a stand to fill
        {"prefab": "Crate", "path": "cave/Crate", "randomSpawn": {"chance": 40}},  # may or may not be there
        {"prefab": "Crate", "path": "cave/Crate (1)", "randomSpawn": {"chance": 50}},  # either of two: 70%
        {"prefab": "WildHive", "path": "cave/hive", "inactive": True},  # disabled in the asset: never placed
        {"prefab": "Treasure", "path": "cave/Treasure", "inactive": True, "randomSpawn": {"chance": 90, "path": "cave"}},
        {"prefab": "Gift", "path": "cave/Gift", "inactive": True, "randomSpawn": {"chance": 90}}]})  # never placed
    dump("locations/Ruin.json", {"name": "Ruin", "components": spawners(("CreatureSpawner", creature_spawner("Pup")),
                                                                    container(("Ore", 1, 1, 1)))})  # disabled location
    dump("locations/Stash.json", {"name": "Stash", "components": [comp("Location", m(discoverLabel="$location_stash")), *spawners(
        container(("Coins", 1, 1, 1), ("Hammer", 1, 1, 1), ("Buckler", 1, 1, 1), ("HelmetFem", 1, 1, 1), ("SP_Sword", 1, 1, 1),
                  ("WoodOld", 1, 1, 1), ("Egg", 1, 1, 1), ("Longbow", 1, 1, 1), ("Arbal", 1, 1, 1),
                  ("Dart", 1, 1, 1), ("DartBlunt", 1, 1, 1), ("Mace", 1, 1, 1), ("FrostRod", 1, 1, 1),
                  ("ThunderRod", 1, 1, 1), ("ClusterRod", 1, 1, 1), name="$piece_stash"))],  # so the site tests' items are obtainable
        "instances": [{"prefab": "Raider_Ranged", "path": "Raider_Ranged"}]})
    dump("locations/Market.json", {"name": "Market", "components": [comp("Location", {}), comp("Trader", {
        **m(name="$npc_vendor"), "m_items": [m(prefab=R("Charm"), stack=2, price=50, requiredGlobalKey="defeated_chief"),
                                             m(prefab=R("vfx_Poof"), stack=1, price=1, requiredGlobalKey=""),
                                             m(prefab=None, stack=1, price=500, requiredGlobalKey="defeated_chief",  # an upgrade
                                               name="$hud_satchel", tooltip="$hud_satchel_tooltip", buyKey="satchel1",
                                               incrementKey="invrows", incrementAmount=1)],
        "m_useItems": [m(prefab=R("Gem"), setsGlobalKey="Quest1", removesItem=True, dialog="")]},  # a quest hand-in
        path="Stall/Vendor")]})
    dump("anims/Player_animator.json", {"controller": "Player_animator", "triggers": {  # extract-anims.py
        "swing0": {"state": "Base Layer.swing 0", "layer": 0, "speed": 1.0, "clip": "Swing1", "length": 1.0, "exit": 0.9,
                   "offset": 0.0, "events": [[0.2, "Speed", 2.0], [0.4, "Hit"], [0.6, "Chain"]]},
        "swing1": {"state": "Base Layer.swing 1", "layer": 0, "speed": 2.0, "clip": "Swing2", "length": 0.8, "exit": 1.0,
                   "offset": 0.0, "events": [[0.1, "Speed", 0.5], [0.3, "OnAttackTrigger"], [0.5, "Hit"]]},
        "throw": {"state": "Base Layer.throw", "layer": 0, "speed": 1.0, "clip": "Throw", "length": 1.0, "exit": 1.0,
                  "offset": 0.0, "events": [[0.5, "OnAttackTrigger"]]},
        "reload_test_done": {"state": "upperbody.reload done", "layer": 1, "tag": "minoraction_fast", "speed": 2.0,
                             "clip": "Done", "length": 1.6, "exit": 1.0, "exitDuration": 0.2, "exitFixed": True,
                             "offset": 0.0, "events": []},  # blocks attacks for 1.6 / 2 + 0.2 s
        "rapid": {"state": "upperbody.rapid", "layer": 1, "speed": 1.0, "clip": "Rapid", "length": 0.5, "exit": 0.8,
                  "offset": 0.0, "events": [[0.35, "Hit"]]},
        "recharge_test": {"state": "upperbody.recharge", "layer": 1, "tag": "minoraction_fast", "speed": 1.0,
                          "clip": "Recharge", "length": 1.5, "exit": None, "offset": 0.0, "events": []},  # no _done state
        "beam": {"state": "upperbody.beam", "layer": 1, "speed": 1.0, "clip": "Beam", "length": 0.5, "exit": None,
                 "offset": 0.0, "events": [[0.1, "Hit"]]},  # loops until released: no timing
    }})
    dump("room_themes.json", {"None": 0, "Crypt": 1, "Cave": 4, "Hamlet": 8})
    # an outdoor camp: rooms laid out in the open (CampRadial), so the room that holds an object is recorded
    dump("locations/Village.json", {"name": "Village", "components": [
        comp("Location", {}), *spawners(("DungeonGenerator", m(themes="Hamlet", algorithm="CampRadial"))),
        # a Vegvisir pinning the nearest Lair, under two RandomSpawns (50% x 50%); a sibling's RandomSpawn doesn't count
        comp("RandomSpawn", m(chanceToSpawn=50), path="ruin"), comp("RandomSpawn", m(chanceToSpawn=10), path="ruin2"),
        comp("RandomSpawn", m(chanceToSpawn=50), path="ruin/Vegvisir"),
        comp("Vegvisir", m(name="$piece_vegvisir", locations=[m(locationName="Lair", discoverAll=False)]), path="ruin/Vegvisir"),
        comp("Vegvisir", m(name="$piece_maptable", locations=[m(locationName="Village", discoverAll=True),  # itself: left out
                                                               m(locationName="Market", discoverAll=True)]), path="table")]})
    dump("rooms/village_hut.json", {"name": "village_hut", "theme": 8, "enabled": True, "components": [],
                              "instances": [{"prefab": "OreRock", "path": "OreRock", "randomSpawn": {"chance": 50}}]})
    dump("rooms/village_well.json", {"name": "village_well", "theme": 8, "enabled": True, "components": [],
                              "instances": [{"prefab": "OreRock", "path": "OreRock"}]})
    dump("rooms/cave_a.json", {"name": "cave_a", "theme": 5, "enabled": True,  # Crypt|Cave: used by Lair
                               "components": [comp("Room", m(weight=3)),
                                              comp("RandomSpawn", m(chanceToSpawn=20), path="Vegvisir"),  # a stone in the Lair's dungeon
                                              comp("Vegvisir", m(name="$piece_vegvisir", locations=[m(locationName="Market")]), path="Vegvisir"),
                                              *spawners(("CreatureSpawner", creature_spawner("Pup", maxLevel=2)),
                                                        container(("Gem", 1, 1, 1), ("Wood", 2, 5, 3))),
                                              ], "instances": [{"prefab": "WildHive", "path": "hall/WildHive"},
                                                               {"prefab": "Altar", "path": "hall/Altar"},
                                                               {"prefab": "Husk", "path": "hall/Husk"}]})
    dump("rooms/cave_door.json", {"name": "cave_door", "theme": 4, "enabled": True,  # the Lair's start room
                                  "components": [comp("Room", m(entrance=True, weight=1))]})
    dump("rooms/cave_off.json", {"name": "cave_off", "theme": 4, "enabled": False,
                                 "components": spawners(("CreatureSpawner", creature_spawner("Raider")))})
    dump("rooms/crypt_a.json", {"name": "crypt_a", "theme": 1, "enabled": True,
                                "components": spawners(("CreatureSpawner", creature_spawner("Raider")),
                                                     container(("Ore", 1, 1, 1)))})  # theme doesn't match Lair
    return raw
