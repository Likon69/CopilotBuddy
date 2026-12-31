#!/usr/bin/env python3
"""Builds "Quest Index.xml" and the "Missing Quests_*.xml" profiles used by the QuestScheduler behavior.

usage: build_quest_index.py <azerothcore db_world sql dir> <"Questbot leveling" dir> [report.csv]

SQL source: https://github.com/azerothcore/azerothcore-wotlk/tree/master/data/sql/base/db_world
"""
import collections
import csv
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

WORLD = (0, 1, 530, 571)
ALLIANCE, HORDE = 1101, 690
FACTIONS = (("A", "Alliance", ALLIANCE), ("H", "Horde", HORDE))
REGION_NAMES = {"0": "Eastern Kingdoms", "1": "Kalimdor", "1T": "Teldrassil", "1R": "Teldrassil", "530": "Outland", "530A": "Azuremyst",
                "530Q": "Quel'Thalas", "530S": "Isle of Quel'Danas", "571": "Northrend"}
SEASONAL_SORTS = {-22, -364, -366, -369, -370, -374, -375, -376, -284, -1001, -1002, -1003, -1005}
KIND_BY_INFO = {41: "pvp", 62: "raid", 81: "dungeon", 85: "dungeon", 88: "raid", 89: "raid"}
TOKEN = re.compile(r"'((?:[^'\\]|\\.|'')*)'|([^,()'\s]+)|(\()|(\))")
CONDITION_ID = re.compile(r"(?:HasQuest|IsQuestCompleted|IsObjectiveComplete)\s*\(\s*(?:\d+\s*,\s*)?(\d+)")
ESCAPE = re.compile(r"\\(.)")
TABLES = ("quest_template quest_template_addon creature_queststarter creature_questender gameobject_queststarter "
          "gameobject_questender creature gameobject game_event_creature_quest game_event_gameobject_quest "
          "game_event_creature game_event_gameobject areatrigger_involvedrelation disables gameobject_template "
          "creature_template item_template creature_loot_template gameobject_loot_template reference_loot_template "
          "npc_vendor areatrigger").split()


def number(v):
    if v == "NULL":
        return None
    for t in (int, float):
        try:
            return t(v)
        except ValueError:
            pass
    return v


def load(directory, table):
    text = open(os.path.join(directory, table + ".sql"), encoding="utf8", errors="replace").read()
    head = text[text.index("CREATE TABLE"):]
    cols = re.findall(r"^\s+`(\w+)`", head[:head.index("ENGINE=")], re.M)
    out = []
    for part in re.split(r"INSERT INTO `\w+`[^;]*? VALUES", text)[1:]:
        row = None
        for m in TOKEN.finditer(part):
            if m.group(3):
                row = []
            elif m.group(4):
                if row is not None and len(row) == len(cols):
                    out.append(dict(zip(cols, row)))
                row = None
            elif row is not None:
                if m.group(2) is not None:
                    row.append(number(m.group(2)))
                else:
                    row.append(ESCAPE.sub(lambda k: {"n": "\n", "r": ""}.get(k.group(1), k.group(1)),
                                          m.group(1)).replace("''", "'"))
    return out


def region(m, x, y):
    if m == 1 and y > 300 and x > 8300:
        return "1T" if x > 9000 else "1R"
    if m != 530:
        return str(m)
    if y < -10000:
        return "530A"
    if y < -4500 and x > 11000:
        return "530S"
    if y < -4500 and x > 5500:
        return "530Q"
    return "530"


def dist(a, b):
    return math.hypot(a[1] - b[1], a[2] - b[2]) if a[0] == b[0] else 1e9


def fmt(v):
    return "%g" % round(v, 3)


class Builder:
    def __init__(self, sql, pack):
        self.pack = pack
        self.t = {n: load(sql, n) for n in TABLES}
        self.quests = {r["ID"]: r for r in self.t["quest_template"]}
        for r in self.t["quest_template_addon"]:
            if r["ID"] in self.quests:
                self.quests[r["ID"]].update(r)
        self.npc = {r["entry"]: r for r in self.t["creature_template"]}
        self.go = {r["entry"]: r for r in self.t["gameobject_template"]}
        self.item = {r["entry"]: r for r in self.t["item_template"]}
        self.spawn = {"n": self.spawns("creature"), "o": self.spawns("gameobject")}
        self.instanced = {k: {r["id"] for r in self.t[n] if r["map"] not in WORLD}
                          for k, n in (("n", "creature"), ("o", "gameobject"))}
        self.starters, self.enders = collections.defaultdict(list), collections.defaultdict(list)
        for n, k in (("creature", "n"), ("gameobject", "o")):
            for r in self.t[n + "_queststarter"]:
                self.starters[r["quest"]].append((k, r["id"]))
            for r in self.t[n + "_questender"]:
                self.enders[r["quest"]].append((k, r["id"]))
        for r in self.item.values():
            if r["startquest"]:
                self.starters[r["startquest"]].append(("i", r["entry"]))
        self.event_quests = {r["quest"] for n in ("creature", "gameobject")
                             for r in self.t["game_event_%s_quest" % n]}
        self.disabled = {r["entry"] for r in self.t["disables"] if r["sourceType"] == 1}
        self.credit = collections.defaultdict(list)
        for r in self.npc.values():
            for c in ("KillCredit1", "KillCredit2"):
                if r[c]:
                    self.credit[r[c]].append(r["entry"])
        self.triggers = {r["entry"]: r for r in self.t["areatrigger"]}
        self.quest_triggers = collections.defaultdict(list)
        for r in self.t["areatrigger_involvedrelation"]:
            if r["id"] in self.triggers:
                self.quest_triggers[r["quest"]].append(self.triggers[r["id"]])
        self.load_loot()
        self.npc_side()

    def spawns(self, table):
        events = {r["guid"] for r in self.t["game_event_" + table] if r["eventEntry"] > 0}
        out = collections.defaultdict(list)
        for r in self.t[table]:
            if r["map"] in WORLD and r["guid"] not in events and (r["phaseMask"] or 0) & 1:
                out[r["id"]].append((r["map"], r["position_x"], r["position_y"], r["position_z"]))
        return out

    def load_loot(self):
        refs = collections.defaultdict(list)
        for r in self.t["reference_loot_template"]:
            if not r["Reference"]:
                refs[r["Entry"]].append((r["Item"], r["Chance"], r["QuestRequired"]))
        owner_npc = collections.defaultdict(list)
        for r in self.npc.values():
            if r["lootid"]:
                owner_npc[r["lootid"]].append(r["entry"])
        owner_go = collections.defaultdict(list)
        for r in self.go.values():
            if r["type"] == 3 and r["Data1"]:
                owner_go[r["Data1"]].append(r["entry"])
        self.sources = collections.defaultdict(dict)
        for table, owner, kind in (("creature_loot_template", owner_npc, "n"),
                                   ("gameobject_loot_template", owner_go, "o")):
            for r in self.t[table]:
                rows = refs.get(r["Reference"], ()) if r["Reference"] else [(r["Item"], r["Chance"], r["QuestRequired"])]
                for item, chance, quest in rows:
                    pct = (chance or 5) * ((r["Chance"] or 100) / 100.0 if r["Reference"] else 1)
                    for o in owner.get(r["Entry"], ()):
                        old = self.sources[item].get((kind, o), (0, 0))
                        self.sources[item][(kind, o)] = (max(pct, old[0]), quest or old[1])
        self.vendors = collections.defaultdict(list)
        for r in self.t["npc_vendor"]:
            if not r["ExtendedCost"]:
                self.vendors[r["item"]].append(r["entry"])

    def npc_side(self):
        votes = collections.defaultdict(lambda: [0, 0])
        for rel in (self.starters, self.enders):
            for q, owners in rel.items():
                races = (self.quests.get(q) or {}).get("AllowableRaces") or 0
                a, h = bool(races & ALLIANCE), bool(races & HORDE)
                if a != h:
                    for o in owners:
                        votes[o][0 if a else 1] += 1
        self.side = {k: ("A" if a > h else "H") for k, (a, h) in votes.items() if a != h}
        templates = collections.defaultdict(lambda: [0, 0])
        for (k, i), side in self.side.items():
            if k == "n" and i in self.npc:
                templates[self.npc[i]["faction"]]["AH".index(side)] += 1
        for i, r in self.npc.items():
            a, h = templates.get(r["faction"], (0, 0))
            if ("n", i) not in self.side and max(a, h) >= 3 and max(a, h) >= 9 * min(a, h):
                self.side[("n", i)] = "A" if a > h else "H"

    def pick_owner(self, owners, faction, near=None):
        best = None
        for k, i in owners:
            if self.side.get((k, i), faction) != faction:
                continue
            for p in self.spawn[k].get(i, ()) if k != "i" else ():
                score = (0 if (k, i) in self.side else 1, dist(near, p) if near else 0)
                if best is None or score < best[0]:
                    best = (score, k, i, p)
        return best[1:] if best else None

    def name(self, k, i):
        return ({"n": self.npc, "o": self.go, "i": self.item}[k].get(i) or {}).get("name") or str(i)

    def hotspots(self, kind, entries, anchor):
        points = [p for e in entries for p in self.spawn[kind].get(e, ())]
        if not points:
            return []
        maps = collections.Counter(region(*p[:3]) for p in points)
        here = region(*anchor[:3])
        want = here if here in maps else maps.most_common(1)[0][0]
        points = sorted((p for p in points if region(*p[:3]) == want), key=lambda p: dist(anchor, p))
        near = [p for p in points if dist(anchor, p) <= dist(anchor, points[0]) + 700]
        out = []
        for p in near:
            if all(dist(p, o) > 45 for o in out):
                out.append(p)
        return out[:14]

    def collect_sources(self, item, level, anchor):
        found = {}
        for (kind, entry), (chance, quest) in self.sources.get(item, {}).items():
            if not self.spawn[kind].get(entry):
                continue
            if kind == "n" and (not quest and chance < 5 or self.unattackable(entry)):
                continue
            if kind == "n" and level > 0 and self.npc[entry]["minlevel"] > level + 6:
                continue
            found[(kind, entry)] = (chance, quest)
        if any(q for _, q in found.values()):
            found = {k: v for k, v in found.items() if v[1]}
        ranked = sorted(found, key=lambda k: min(dist(anchor, p) for p in self.spawn[k[0]][k[1]]))
        return ranked[:10]

    def unattackable(self, entry):
        r = self.npc[entry]
        return bool(r["npcflag"]) or bool((r["unit_flags"] or 0) & 0x2000102)

    def objectives(self, q, anchor):
        """Returns (override elements, order nodes, region, elite) or raises Skip."""
        r, over, nodes, regions, elite = self.quests[q], [], [], [], False
        special, name = r.get("SpecialFlags") or 0, r["LogTitle"]
        level = max(r["QuestLevel"], r["MinLevel"])
        if r["RequiredPlayerKills"]:
            raise Skip("player kills")

        def spots(points):
            e = ET.Element("Hotspots")
            for p in points:
                ET.SubElement(e, "Hotspot", X=fmt(p[1]), Y=fmt(p[2]), Z=fmt(p[3]))
            regions.append(region(*points[0][:3]))
            return e

        def objective(kind, attr, ident, count_attr, count, points, sources=()):
            o = ET.Element("Objective", {"Type": kind, attr: str(ident), count_attr: str(count)})
            if sources:
                f = ET.SubElement(o, "CollectFrom")
                for k, i in sources:
                    tag = {"n": "Mob", "o": "GameObject", "v": "Vendor"}[k]
                    ET.SubElement(f, tag, Name=self.name("n" if k == "v" else k, i), Id=str(i))
            mobs = [self.npc[i] for k, i in sources if k == "n"] if sources else \
                ([self.npc[e] for e in targets] if kind == "KillMob" else [])
            if mobs:
                ET.SubElement(o, "TargetMinLevel").text = str(min(m["minlevel"] for m in mobs))
                ET.SubElement(o, "TargetMaxLevel").text = str(max(m["maxlevel"] for m in mobs))
            o.append(spots(points))
            over.append(o)
            nodes.append(ET.Element("Objective", {"QuestName": name, "QuestId": str(q), "Type": kind,
                                                  attr: str(ident), count_attr: str(count)}))
            return any((m["rank"] or 0) in (1, 2, 3) for m in mobs)

        for i in range(1, 7):
            item, count = r["RequiredItemId%d" % i], r["RequiredItemCount%d" % i]
            if not item or not count:
                continue
            if item == r["StartItem"] and count <= max(1, r.get("ProvidedItemCount") or 1):
                continue
            sources = self.collect_sources(item, level, anchor)
            if sources:
                pts = []
                for kind in "no":
                    entries = [e for k, e in sources if k == kind]
                    if entries:
                        pts += self.hotspots(kind, entries, anchor)
                first = region(*pts[0][:3])
                pts = [p for p in pts if region(*p[:3]) == first]
                elite |= objective("CollectItem", "ItemId", item, "CollectCount", count, pts, sources)
                continue
            vendors = [v for v in self.vendors.get(item, ()) if self.spawn["n"].get(v)]
            if vendors:
                vendors.sort(key=lambda v: min(dist(anchor, p) for p in self.spawn["n"][v]))
                v = vendors[0]
                p = min(self.spawn["n"][v], key=lambda p: dist(anchor, p))
                objective("CollectItem", "ItemId", item, "CollectCount", count, [p], [("v", v)])
                continue
            if any(e in self.instanced[k] for k, e in self.sources.get(item, {})):
                raise Skip("item only drops inside an instance")
            raise Skip("item has no open-world source (crafted, scripted or container)")

        use_item = next((x for x in [r["StartItem"]] if x and (self.item.get(x) or {}).get("spellid_1", 0) > 0), None)
        for i in range(1, 5):
            target, count = r["RequiredNpcOrGo%d" % i], r["RequiredNpcOrGoCount%d" % i]
            if not target or not count:
                continue
            kind, entry = ("n", target) if target > 0 else ("o", -target)
            targets = [e for e in ([entry] + (self.credit.get(entry, []) if kind == "n" else []))
                       if self.spawn[kind].get(e)]
            if not targets:
                if entry in self.instanced[kind]:
                    raise Skip("target only exists inside an instance")
                raise Skip("target is scripted or summoned")
            points = self.hotspots(kind, targets, anchor)
            if use_item and (special & 32 or kind == "o" and self.go[entry]["type"] != 10):
                attrs = {"File": "UseItemOn", "QuestId": str(q), "ItemId": str(use_item), "NumOfTimes": "1",
                         "Range": "15", "CollectionDistance": "300", "WaitTime": "3000",
                         "ObjectType": "Npc" if kind == "n" else "GameObject"}
                for n, e in enumerate(targets[:5]):
                    attrs["MobId" + (str(n + 1) if n else "")] = str(e)
                p = points[0]
                attrs.update(X=fmt(p[1]), Y=fmt(p[2]), Z=fmt(p[3]))
                loop = ET.Element("While", Condition="HasQuest(%d) && !IsObjectiveComplete(%d, %d)" % (q, i, q))
                for k, p in enumerate(points[:6]):
                    step = ET.SubElement(loop, "If", Condition="!IsObjectiveComplete(%d, %d)" % (i, q))
                    ET.SubElement(step, "CustomBehavior", dict(attrs, X=fmt(p[1]), Y=fmt(p[2]), Z=fmt(p[3])))
                nodes.append(loop)
                regions.append(region(*points[0][:3]))
            elif special & 32:
                raise Skip("needs a spell, gossip or script on the target")
            elif kind == "n":
                if all(self.unattackable(e) for e in targets):
                    raise Skip("needs a spell, gossip or script on the target")
                targets = [e for e in targets if not self.unattackable(e)]
                points = self.hotspots("n", targets, anchor)
                elite |= objective("KillMob", "MobId", entry, "KillCount", count, points)
            else:
                objective("UseObject", "ObjectId", entry, "UseCount", count, points)

        if special & 2:
            trig = [t for t in self.quest_triggers.get(q, ()) if t["map"] in WORLD]
            if not trig:
                raise Skip("escort or scripted event")
            for t in trig:
                nodes.append(ET.Element("RunTo", QuestId=str(q), X=fmt(t["x"]), Y=fmt(t["y"]), Z=fmt(t["z"])))
                regions.append(region(t["map"], t["x"], t["y"]))
        if len(set(regions)) > 1:
            raise Skip("objectives spread over several continents")
        return over, nodes, regions[0] if regions else None, elite

    def classify(self, q):
        r = self.quests[q]
        if q in self.disabled:
            return "disabled on 3.3.5a"
        if not self.starters[q]:
            return "no quest giver in 3.3.5a"
        if not self.enders[q]:
            return "no quest ender in 3.3.5a"
        if q in self.event_quests or (r["QuestSortID"] or 0) in SEASONAL_SORTS:
            return "seasonal event"
        if (r.get("SpecialFlags") or 0) & 17 or r["Flags"] & 0x9000:
            return "repeatable, daily or weekly"
        for rel in (self.starters, self.enders):
            if not any(k == "i" or self.spawn[k].get(i) for k, i in rel[q]):
                if any(k != "i" and i in self.instanced[k] for k, i in rel[q]):
                    return "npc inside an instance"
                return "npc not spawned (or only in another phase)"
        return KIND_BY_INFO.get(r["QuestInfoID"])

    def generate(self, q, faction):
        """Returns (quest override, order nodes, start, end region, objective region, elite)."""
        r = self.quests[q]
        name, ident = r["LogTitle"], str(q)
        giver = self.pick_owner(self.starters[q], faction)
        ender = self.pick_owner(self.enders[q], faction, giver[2] if giver else None)
        if not ender:
            raise Skip("quest ender belongs to the other faction or is not spawned")
        if giver and dist(giver[2], ender[2]) > 1:
            giver = self.pick_owner(self.starters[q], faction, ender[2])
        nodes = []
        if giver:
            k, i, start = giver
            attrs = {"QuestName": name, "QuestId": ident, "GiverName": self.name(k, i), "GiverId": str(i)}
            if k == "o":
                attrs["GiverType"] = "Object"
            attrs.update(X=fmt(start[1]), Y=fmt(start[2]), Z=fmt(start[3]))
            nodes.append(ET.Element("PickUp", attrs))
        else:
            item = next((i for k, i in self.starters[q] if k == "i"), None)
            if item is None:
                raise Skip("quest giver belongs to the other faction or is not spawned")
            level = max(r["QuestLevel"], r["MinLevel"])
            sources = self.collect_sources(item, level, ender[2])
            if not sources:
                raise Skip("starting item has no open-world source")
            kind = sources[0][0]
            entries = [e for k, e in sources if k == kind]
            points = self.hotspots(kind, entries, ender[2])
            start = points[0]
            attrs = {"File": "CollectThings", "CollectItemId": str(item), "CollectItemCount": "1",
                     "HuntingGroundRadius": "120"}
            for n, e in enumerate(entries[:8]):
                attrs[("MobId" if kind == "n" else "ObjectId") + (str(n + 1) if n else "")] = str(e)
            attrs.update(X=fmt(start[1]), Y=fmt(start[2]), Z=fmt(start[3]))
            guard = ET.Element("If", Condition="!HasQuest(%d) && !HasItem(%d)" % (q, item))
            collect = ET.SubElement(guard, "CustomBehavior", attrs)
            for p in points:
                ET.SubElement(collect, "Hotspot", X=fmt(p[1]), Y=fmt(p[2]), Z=fmt(p[3]))
            nodes.append(guard)
            have = ET.Element("If", Condition="!HasQuest(%d) && HasItem(%d)" % (q, item))
            ET.SubElement(have, "PickUp", QuestName=name, QuestId=ident, GiverName=self.name("i", item),
                          GiverId=str(item), GiverType="Item")
            nodes.append(have)
        over, steps, oregion, elite = self.objectives(q, start)
        nodes += steps
        k, i, end = ender
        attrs = {"QuestName": name, "QuestId": ident, "TurnInName": self.name(k, i), "TurnInId": str(i)}
        if k == "o":
            attrs["TurnInType"] = "Object"
        attrs.update(X=fmt(end[1]), Y=fmt(end[2]), Z=fmt(end[3]))
        nodes.append(ET.Element("TurnIn", attrs))
        quest = None
        if over:
            quest = ET.Element("Quest", Id=ident, Name=name)
            quest.extend(over)
        return quest, nodes, start, region(*end[:3]), oregion, elite

    def covered(self, folder):
        pick, turn, steps = {}, {}, set()
        self.files_of = collections.defaultdict(set)
        path = os.path.join(self.pack, "Profile v3", folder)
        for f in sorted(os.listdir(path)):
            if not f.endswith(".xml") or f.startswith("Missing Quests_"):
                continue
            root = ET.parse(os.path.join(path, f)).getroot()
            for e in root.find("QuestOrder").iter():
                if e.tag not in ("PickUp", "TurnIn", "If") and (e.get("QuestId") or "").isdigit():
                    steps.add(int(e.get("QuestId")))
                steps.update(int(x) for x in CONDITION_ID.findall(e.get("Condition") or ""))
            for e in root.iter("PickUp"):
                q = int(e.get("QuestId"))
                p = tuple(float(e.get(c)) for c in "XYZ") if e.get("X") else None
                self.files_of[q].add(f)
                if q not in pick or pick[q] is None:
                    pick[q] = p
            for e in root.iter("TurnIn"):
                turn.setdefault(int(e.get("QuestId")), (int(e.get("TurnInId") or 0),
                                tuple(float(e.get(c)) for c in "XYZ") if e.get("X") else None))
        return pick, turn, steps

    def file_maps(self, pick):
        votes = collections.defaultdict(collections.Counter)
        for q, files in self.files_of.items():
            p = self.map_of(self.starters[q], pick[q]) if q in self.quests else None
            for f in files:
                votes[f][p[0] if p else 0] += 1 if p else 0
        return {f: v.most_common(1)[0][0] for f, v in votes.items()}

    @staticmethod
    def has_objectives(r):
        items = [r["RequiredItemId%d" % i] for i in range(1, 7)]
        return any(i and i != r["StartItem"] for i in items) or any(r["RequiredNpcOrGo%d" % i] for i in range(1, 5))

    def map_of(self, owners, point):
        best = None
        for k, i in owners:
            for p in self.spawn[k].get(i, ()) if k != "i" else ():
                d = math.hypot(p[1] - point[0], p[2] - point[1]) if point else 0
                if best is None or d < best[0]:
                    best = (d, p)
        return best[1] if best else None

    def dependents(self):
        out = collections.defaultdict(list)
        for q, r in self.quests.items():
            n = r.get("NextQuestID") or 0
            if n > 0 and n in self.quests and q not in self.disabled:
                out[n].append(q)
        return out

    def run(self):
        index, report = ET.Element("QuestIndex", Source="azerothcore-wotlk db_world, 3.3.5a (12340)"), []
        dependents = self.dependents()
        for faction, folder, mask in FACTIONS:
            pick, turn, steps = self.covered(folder)
            file_maps = self.file_maps(pick)
            files = collections.defaultdict(list)
            for q, r in sorted(self.quests.items()):
                races = r["AllowableRaces"] or 1791
                if not races & mask:
                    continue
                known = q in pick and q in turn
                if known and q not in steps and self.has_objectives(r):
                    known = False
                why = self.classify(q)
                if why in KIND_BY_INFO.values() and known:
                    why = None
                elif why in ("npc not spawned (or only in another phase)", "npc inside an instance") and known:
                    why = None
                level = r["QuestLevel"] if r["QuestLevel"] > 0 else max(1, r["MinLevel"])
                group = r["QuestInfoID"] == 1 or (r["SuggestedGroupNum"] or 0) > 1
                info = KIND_BY_INFO.get(r["QuestInfoID"])
                obj = None
                if known and all("Death Knight Starter" in f for f in self.files_of[q]):
                    why = "death knight starting zone, run as one chain"
                if why is None and known:
                    s = self.map_of(self.starters[q], pick[q])
                    e = self.map_of(self.enders[q], turn[q][1])
                    if pick[q]:
                        start = ((s or e or (0,))[0],) + pick[q]
                    else:
                        start = s or e
                    point = pick[q] or turn[q][1]
                    if start is None and point:
                        start = (file_maps[min(self.files_of[q])],) + point
                    if start is None:
                        why = "location unknown"
                    else:
                        end = region(*(e or start)[:3])
                        try:
                            obj = self.objectives(q, start)[2]
                        except Skip as s:
                            obj = None
                            if info or "inside an instance" in str(s):
                                why = info or str(s)
                    source = "pack"
                elif why is None:
                    try:
                        quest, nodes, start, end, obj, elite = self.generate(q, faction)
                        group = group or elite
                        files[REGION_NAMES[region(*start[:3])]].append((level, q, quest, nodes))
                        source = "generated"
                    except Skip as s:
                        why = str(s)
                if why is None and region(*start[:3]) in {"A": ("530Q",), "H": ("530A", "1T", "1R")}[faction]:
                    why = "starts in the other faction's starting zone"
                    if source == "generated":
                        files[REGION_NAMES[region(*start[:3])]].pop()
                if why is not None:
                    report.append((faction, q, level, r["LogTitle"], "not automated", why))
                    continue
                report.append((faction, q, level, r["LogTitle"], source, ""))
                a = {"Id": q, "F": faction, "Name": r["LogTitle"], "Level": level, "Min": max(1, r["MinLevel"]),
                     "Start": region(*start[:3]), "X": fmt(start[1]), "Y": fmt(start[2]), "End": end}
                if obj and obj != a["Start"]:
                    a["Obj"] = obj
                if races & mask != mask:
                    a["Races"] = races & mask
                optional = {"Classes": r.get("AllowableClasses"), "Prev": r.get("PrevQuestID"),
                            "Exclusive": r.get("ExclusiveGroup"), "Breadcrumb": r.get("BreadcrumbForQuestId"),
                            "MaxLevel": r.get("MaxLevel"), "Skill": r.get("RequiredSkillID"),
                            "SkillValue": r.get("RequiredSkillPoints"), "MinRep": r.get("RequiredMinRepFaction"),
                            "MinRepValue": r.get("RequiredMinRepValue"), "MaxRep": r.get("RequiredMaxRepFaction"),
                            "MaxRepValue": r.get("RequiredMaxRepValue")}
                a.update({k: v for k, v in optional.items() if v})
                if source == "generated":
                    a["Generated"] = 1
                if dependents.get(q):
                    a["After"] = ",".join(map(str, dependents[q]))
                if group or info:
                    a["Group"] = info or "group"
                ET.SubElement(index, "Quest", {k: str(v) for k, v in a.items()})
            for region_name in sorted(set(REGION_NAMES.values())):
                self.write_profile(folder, region_name, sorted(files.get(region_name, []), key=lambda x: x[:2]))
        ET.indent(index, "\t")
        ET.ElementTree(index).write(os.path.join(self.pack, "Quest Index.xml"), encoding="utf-8")
        return report

    def write_profile(self, folder, region_name, quests):
        path = os.path.join(self.pack, "Profile v3", folder, "Missing Quests_%s.xml" % region_name)
        if not quests:
            if os.path.exists(path):
                os.remove(path)
            return
        root = ET.Element("HBProfile")
        for k, v in (("Name", "Missing Quests\\" + region_name), ("MinLevel", "1"), ("MaxLevel", "81"),
                     ("MinDurability", "0.2"), ("MinFreeBagSlots", "2"), ("SellGrey", "True"),
                     ("SellWhite", "True"), ("SellGreen", "True"), ("SellBlue", "False"),
                     ("SellPurple", "False"), ("MailGrey", "False"), ("MailWhite", "False"),
                     ("MailGreen", "True"), ("MailBlue", "True"), ("MailPurple", "True"),
                     ("TargetElites", "True")):
            ET.SubElement(root, k).text = v
        for k in ("Vendors", "AvoidMobs", "Blackspots", "Mailboxes"):
            ET.SubElement(root, k)
        for _, _, quest, _ in quests:
            if quest is not None:
                root.append(quest)
        order = ET.SubElement(root, "QuestOrder")
        ET.SubElement(order, "CustomBehavior", File="UserSettings", LootMobs="True", TrainNewSkills="True",
                      LearnFlightPaths="True", UseFlightPaths="True", PullDistance="25")
        for _, _, _, nodes in quests:
            order.extend(nodes)
        ET.indent(root, "\t")
        ET.ElementTree(root).write(path, encoding="utf-8")


class Skip(Exception):
    pass


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    report = Builder(sys.argv[1], sys.argv[2]).run()
    if len(sys.argv) > 3:
        with open(sys.argv[3], "w", newline="", encoding="utf8") as f:
            w = csv.writer(f)
            w.writerow(("faction", "quest", "level", "name", "status", "reason"))
            w.writerows(report)
    for faction, folder, _ in FACTIONS:
        rows = [r for r in report if r[0] == faction]
        print(folder)
        for k, n in collections.Counter((r[4], r[5]) for r in rows).most_common():
            print("  %5d  %s%s" % (n, k[0], ": " + k[1] if k[1] else ""))


if __name__ == "__main__":
    main()
