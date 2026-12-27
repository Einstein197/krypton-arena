"""
Shared shop catalog for the Krypton boss battle.

Keep an IDENTICAL copy of this file in both places:
  * the Twitch bot folder (next to main.py / twitchdatabase.py)
  * the krypton-arena repo (next to island.py)

Change prices / stats here, then copy the file to both places.
"""

# Weapons: "damage" is added to every !attack. !heavy gets it x HEAVY_MULTIPLIER.
WEAPONS = {
    "wooden_sword":    {"name": "Wooden Sword",    "icon": "🗡️", "tier": 1, "price": 50,   "damage": 3},
    "iron_sword":      {"name": "Iron Sword",      "icon": "⚔️", "tier": 2, "price": 150,  "damage": 6},
    "enchanted_blade": {"name": "Enchanted Blade", "icon": "🔮", "tier": 3, "price": 400,  "damage": 10},
    "dragon_slayer":   {"name": "Dragon Slayer",   "icon": "🐲", "tier": 4, "price": 1000, "damage": 16},
}

# Armor: "hp" is extra max HP, "reduction" is the share of boss damage blocked (0.10 = 10%).
ARMORS = {
    "leather_armor": {"name": "Leather Armor", "icon": "🥋", "tier": 1, "price": 50,   "hp": 20,  "reduction": 0.05},
    "chainmail":     {"name": "Chainmail",     "icon": "⛓️", "tier": 2, "price": 150,  "hp": 40,  "reduction": 0.10},
    "plate_armor":   {"name": "Plate Armor",   "icon": "🛡️", "tier": 3, "price": 400,  "hp": 70,  "reduction": 0.15},
    "dragon_scale":  {"name": "Dragon Scale",  "icon": "🐉", "tier": 4, "price": 1000, "hp": 100, "reduction": 0.25},
}

SLOTS = {"weapon": WEAPONS, "armor": ARMORS}

HEAVY_MULTIPLIER = 3   # weapon bonus counts this many times on !heavy


def get_item(slot, key):
    """Return the item dict for (slot, key), or None."""
    if not isinstance(slot, str) or not isinstance(key, str):
        return None
    return SLOTS.get(slot, {}).get(key)


def find_item(text):
    """
    Match chat text such as 'iron sword' or 'plate' to (slot, key, item).
    Returns None if nothing matches or the text is ambiguous (e.g. 'dragon').
    """
    q = " ".join((text or "").lower().replace("-", " ").replace("_", " ").split())
    if not q:
        return None
    partial = []
    for slot, items in SLOTS.items():
        for key, item in items.items():
            if q == item["name"].lower() or q == key.replace("_", " "):
                return slot, key, item
            if q in item["name"].lower():
                partial.append((slot, key, item))
    return partial[0] if len(partial) == 1 else None
