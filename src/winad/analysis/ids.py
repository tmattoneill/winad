"""User ID providers, as they appear in bid requests (OpenRTB eids, Prebid userId keys)."""

from __future__ import annotations

from typing import Any

# eids `source` -> provider name shown in reports
EID_SOURCES = {
    "id5-sync.com": "ID5",
    "liveramp.com": "RampID",
    "uidapi.com": "UID2",
    "euid.eu": "EUID",
    "pubcid.org": "SharedID",
    "sharedid.org": "SharedID",
    "criteo.com": "Criteo",
    "adserver.org": "TDID (Trade Desk)",
    "crwdcntrl.net": "Lotame",
    "yahoo.com": "Yahoo ConnectID",
    "intentiq.com": "IntentIQ",
    "33across.com": "33Across",
    "google.com": "Google PAIR",
    "openx.net": "OpenX",
    "pubmatic.com": "PubMatic",
    "quantcast.com": "Quantcast",
    "audigent.com": "Audigent",
    "hadron.ad.gt": "Audigent Hadron",
    "uid.ly": "Unified ID",
    "zeotap.com": "Zeotap",
    "permutive.com": "Permutive",
}

# ID provider vendor (as the rules name it) -> the eids source its ID shows up as in bid
# requests, so a failing provider can be checked against what actually reached bidders.
VENDOR_SOURCES = {
    "LiveRamp": "liveramp.com",
    "Amazon (LiveRamp RTIS)": "liveramp.com",
    "ID5": "id5-sync.com",
    "UID2": "uidapi.com",
    "EUID": "euid.eu",
    "SharedID": "pubcid.org",
    "Lotame": "crwdcntrl.net",
    "Yahoo ConnectID": "yahoo.com",
}

# Prebid userId object keys (and adapter-specific variants) -> eids source
USER_ID_KEYS = {
    "id5id": "id5-sync.com",
    "idl_env": "liveramp.com",
    "uid2": "uidapi.com",
    "euid": "euid.eu",
    "pubcid": "pubcid.org",
    "sharedid": "pubcid.org",
    "criteoid": "criteo.com",
    "tdid": "adserver.org",
    "lotamepanoramaid": "crwdcntrl.net",
    "connectid": "yahoo.com",
    "intentiqid": "intentiq.com",
    "33acrossid": "33across.com",
    "pairid": "google.com",
    "quantcastid": "quantcast.com",
}


def provider(source: str) -> str:
    return EID_SOURCES.get(source.lower(), source)


def find_id_sources(body: Any) -> list[str]:
    """Every user ID source a bid request carries: OpenRTB eids anywhere (user.eids,
    user.ext.eids, userIdAsEids, ...) and Prebid userId-style objects. Sorted, unique."""
    found: set[str] = set()

    def walk(node: Any, key: str = "") -> None:
        k = key.lower()
        if isinstance(node, list):
            if "eids" in k:
                for eid in node:
                    if isinstance(eid, dict) and isinstance(eid.get("source"), str):
                        found.add(eid["source"].lower())
            for item in node:
                walk(item, key)
        elif isinstance(node, dict):
            if k in ("userid", "userids", "user_id"):
                for idk, value in node.items():
                    source = USER_ID_KEYS.get(idk.lower())
                    if source and value:
                        found.add(source)
            for child_key, child in node.items():
                walk(child, child_key)

    walk(body)
    return sorted(found)
