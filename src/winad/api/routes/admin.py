"""Admin panel: the user's config files behind a UI (API keys, vendor rules, enrichment).

    GET  /api/admin/config                     overview: data folder, rules mode, files
    GET  /api/admin/bidders                    merged bidder codes with origin, vendor list
    PUT  /api/admin/bidders                    {code, vendor|null} or {code, revert: true}
    GET  /api/admin/rules                      local rules + disable list; packaged rules
    PUT  /api/admin/rules                      {rules, disable, dry_run?, test_urls?}
    GET  /api/admin/ignore-hosts               packaged + local
    PUT  /api/admin/ignore-hosts               {local: [host]}
    GET  /api/admin/buyers                     packaged + local + effective
    PUT  /api/admin/buyers                     {local: [{buyer, hosts}]}
    GET  /api/admin/secrets                    masked status only, never values
    PUT  /api/admin/secrets                    {name, value}          (this machine only)
    DELETE /api/admin/secrets/{name}                                  (this machine only)
    GET  /api/admin/enrichment                 enrichment.yaml sources
    POST /api/admin/enrichment/sources         {name, settings}  add; 409 if the name is taken
    PUT  /api/admin/enrichment/sources         {name, settings|null}  edit or remove
    GET  /api/admin/mappings/{source}          mapping file sections
    PUT  /api/admin/mappings/{source}          {section, key, value|null}
    GET  /api/admin/mappings/{source}/coverage?session=
    GET  /api/admin/unmapped?session=          unmapped codes and hosts seen in a session
    POST /api/admin/reload                     rebuild the classifier from the files
    POST /api/admin/reanalyse?session=         re-run analysis with the current rules

Rules edits go to `<data dir>/rules.local.yaml`, an overlay on the packaged rules
(core/rules_overlay.py); the packaged file is never written. Every write is validated first
(the merged rules must build a Classifier, a mapping must load, enrichment.yaml must parse)
and lands atomically with a `.bak` of the previous file; invalid input is a 400 that says
what is wrong. A rules save reloads the classifier at once; a running capture keeps the
rules it started with (`restart_required`).

The store stays read-only for every other route: re-analyse is the one write, through its
own `Store` connection, and is refused while a capture is running.

Enrichment stays optional (project/enrichment.md rule 1): `winad.enrich` is imported lazily
inside the enrichment handlers only, so loading the API never loads it.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from winad import secrets
from winad.api.body import is_loopback, json_body, require_loopback
from winad.api.freshness import clear_caches as _clear_caches
from winad.api.routes.capture import get_controller
from winad.api.store import ApiError, BadRequest, NotFound, connect, resolve_session
from winad.configio import read_yaml, write_yaml_atomic
from winad.core import rules_overlay as ro
from winad.core.classifier import Classifier
from winad.paths import data_dir

CATEGORIES = (
    "ssp", "prebid_server", "ad_server", "ad_library", "video", "identity", "measurement",
    "consent", "ad_tech",
)  # fmt: skip
_SOURCE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SECRET_OPTION = re.compile(r"(^|_)(key|token|secret|password|apikey)$", re.I)
MAPPING_SECTIONS = (
    "bidder.map", "bidder.channels", "bidder.suffixes", "bidder.ignore", "ad_unit.map",
    "media_type.map",
)  # fmt: skip
UNKNOWN_BIDDER = "Unknown Prebid bidder"
UNMAPPED_LIMIT = 50


# -- shared ---------------------------------------------------------------------------------


def _controller(request: Request) -> Any:
    return get_controller(request.app, create=False)


def _capture_busy(request: Request) -> bool:
    ctl = _controller(request)
    return bool(ctl is not None and (ctl.running or ctl.state == "analysing"))


def reload_rules(request: Request) -> dict[str, Any]:
    """Rebuild the classifier from the files and hand it to the API and the capture
    controller. A capture already running keeps the classifier it started with."""
    try:
        classifier = Classifier.load_default()
    except (ValueError, OSError) as e:
        raise BadRequest(f"The rules files do not load: {e}") from None
    request.app.state.classifier = classifier
    ctl = _controller(request)
    running = False
    if ctl is not None:
        ctl.classifier = classifier  # used from the next start
        running = bool(ctl.running)
    _clear_caches(request)
    return {
        "reloaded": True,
        "restart_required": running,
        "rules": len(classifier.rules),
        "bidder_codes": len(classifier.bidder_codes),
    }


def _load_overlay() -> dict[str, Any]:
    try:
        return ro.load_overlay()
    except ro.OverlayError as e:
        raise ApiError(409, f"rules.local.yaml does not load ({e}); fix it by hand.") from None


def _base() -> dict[str, Any]:
    try:
        return ro.load_base()
    except (ValueError, OSError) as e:
        raise ApiError(409, f"The base rules do not load: {e}") from None


def _save_overlay(request: Request, overlay: dict[str, Any], *, dry_run: bool = False):
    """Validate the overlay against the base rules, write it, reload. Returns (response
    dict, classifier built from the merged rules)."""
    try:
        overlay = ro.normalise_overlay(overlay)
        classifier = Classifier.validated(ro.merge_rules(_base(), overlay))
    except ValueError as e:
        raise BadRequest(f"Not saved: {e}") from None
    out: dict[str, Any] = {"ok": True, "dry_run": dry_run}
    if not dry_run:
        write_yaml_atomic(ro.overlay_path(), ro.overlay_for_file(overlay), ro.OVERLAY_HEADER)
        out["reload"] = reload_rules(request)
    return out, classifier


def _vendors(classifier: Classifier) -> list[str]:
    names = dict.fromkeys(classifier.vendors())
    names.update(dict.fromkeys(classifier.bidder_codes.values()))
    return sorted(names, key=str.lower)


def _str(body: dict[str, Any], key: str, *, required: bool = True) -> str | None:
    value = body.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise BadRequest(f"'{key}' must be a non-empty string.")
    return value.strip()


# -- overview -------------------------------------------------------------------------------


def config(request: Request) -> JSONResponse:
    home = data_dir()
    base = _base()
    try:
        overlay = ro.load_overlay()
        overlay_error = None
    except ro.OverlayError as e:
        overlay, overlay_error = ro.empty_overlay(), str(e)
    classifier: Classifier = request.app.state.classifier
    return JSONResponse(
        {
            "data_dir": str(home),
            "rules": {
                "mode": ro.base_mode(),
                "override_path": str(ro.override_path()),
                "overlay_path": str(ro.overlay_path()),
                "overlay_exists": ro.overlay_path().is_file(),
                "overlay_error": overlay_error,
                "overlay": {k: len(v) for k, v in overlay.items()},
                "base": {
                    "rules": len(base.get("rules") or []),
                    "bidder_codes": len(base.get("bidder_codes") or {}),
                    "ignore_hosts": len(base.get("ignore_hosts") or []),
                    "buyers": len(base.get("buyers") or []),
                },
                "effective": {
                    "rules": len(classifier.rules),
                    "bidder_codes": len(classifier.bidder_codes),
                    "ignore_hosts": len(classifier.ignore_hosts),
                    "buyers": len(classifier.buyers),
                },
            },
            "secrets_path": str(secrets.secrets_path()),
            "enrichment_path": str(home / "enrichment.yaml"),
            "enrichment_exists": (home / "enrichment.yaml").is_file(),
            "capture_running": _capture_busy(request),
            "local_client": is_loopback(request),
        }
    )


async def reload(request: Request) -> JSONResponse:
    return JSONResponse(reload_rules(request))


# -- bidder codes ---------------------------------------------------------------------------


def bidders(request: Request) -> JSONResponse:
    base = {str(k).lower(): str(v) for k, v in (_base().get("bidder_codes") or {}).items()}
    local = _load_overlay()["bidder_codes"]
    items = []
    for code in sorted(set(base) | set(local)):
        if code in local:
            vendor = local[code]
            origin = "removed" if vendor is None else "local"
        else:
            vendor, origin = base[code], "packaged"
        items.append(
            {"code": code, "vendor": vendor, "origin": origin, "packaged_vendor": base.get(code)}
        )
    classifier: Classifier = request.app.state.classifier
    return JSONResponse({"items": items, "vendors": _vendors(classifier), "mode": ro.base_mode()})


async def put_bidder(request: Request) -> JSONResponse:
    body = await json_body(request)
    code = (_str(body, "code") or "").lower()
    if len(code) > 64 or any(c.isspace() for c in code):
        raise BadRequest("A bidder code is one word of at most 64 characters.")
    overlay = _load_overlay()
    codes = overlay["bidder_codes"]
    base = {str(k).lower() for k in (_base().get("bidder_codes") or {})}
    if body.get("revert"):
        codes.pop(code, None)
    elif "vendor" not in body:
        raise BadRequest("Send {code, vendor} (vendor null removes it) or {code, revert: true}.")
    elif body["vendor"] is None:
        if code in base:
            codes[code] = None  # hide the packaged mapping
        else:
            codes.pop(code, None)
    else:
        vendor = _str(body, "vendor")
        assert vendor is not None
        if len(vendor) > 100:
            raise BadRequest("Vendor names are at most 100 characters.")
        codes[code] = vendor
    out, classifier = _save_overlay(request, overlay)
    out["code"] = code
    out["vendor"] = classifier.vendor_for_code(code)
    return JSONResponse(out)


# -- rules ----------------------------------------------------------------------------------


def _rule_view(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "vendor": raw.get("vendor"),
        "category": raw.get("category"),
        "match": raw.get("match") or {},
        **({"ads_txt": raw["ads_txt"]} if raw.get("ads_txt") else {}),
    }


def rules(request: Request) -> JSONResponse:
    overlay = _load_overlay()
    disabled = set(overlay["disable"])
    packaged = [
        {**_rule_view(r), "index": i, "disabled": str(r.get("vendor")) in disabled}
        for i, r in enumerate(_base().get("rules") or [])
    ]
    classifier: Classifier = request.app.state.classifier
    categories = list(dict.fromkeys([*CATEGORIES, *(str(r["category"]) for r in packaged)]))
    return JSONResponse(
        {
            "mode": ro.base_mode(),
            "local": [_rule_view(r) for r in overlay["rules"]],
            "disable": overlay["disable"],
            "packaged": packaged,
            "vendors": _vendors(classifier),
            "categories": categories,
            "match_keys": [
                "host_suffix",
                "host_contains",
                "path_contains",
                "path_regex",
                "query_contains",
            ],
        }
    )


async def put_rules(request: Request) -> JSONResponse:
    body = await json_body(request)
    overlay = _load_overlay()
    if "rules" in body:
        if not isinstance(body["rules"], list):
            raise BadRequest("'rules' must be a list.")
        overlay["rules"] = body["rules"]
    if "disable" in body:
        overlay["disable"] = body["disable"]
    tests = body.get("test_urls") or []
    if not isinstance(tests, list) or not all(isinstance(u, str) for u in tests):
        raise BadRequest("'test_urls' must be a list of URLs.")
    out, classifier = _save_overlay(request, overlay, dry_run=bool(body.get("dry_run")))
    out["rules"] = len(classifier.rules)
    out["tests"] = []
    for url in tests[:20]:
        match = classifier.classify(url)
        out["tests"].append(
            {
                "url": url,
                "vendor": match.vendor if match else None,
                "category": match.category if match else None,
            }
        )
    return JSONResponse(out)


# -- ignore hosts, buyers -------------------------------------------------------------------


def ignore_hosts(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "packaged": [str(h) for h in _base().get("ignore_hosts") or []],
            "local": _load_overlay()["ignore_hosts"],
        }
    )


def _local_list(body: dict[str, Any]) -> list[Any]:
    """The `local` entries to save. A body without a list would otherwise erase every local
    entry and still answer 200, so it is refused; `[]` clears them on purpose."""
    local = body.get("local")
    if not isinstance(local, list):
        raise BadRequest("'local' must be a list ([] clears every local entry).")
    return local


async def put_ignore_hosts(request: Request) -> JSONResponse:
    body = await json_body(request)
    local = _local_list(body)
    overlay = _load_overlay()
    overlay["ignore_hosts"] = local
    out, _ = _save_overlay(request, overlay)
    return JSONResponse(out)


def buyers(request: Request) -> JSONResponse:
    classifier: Classifier = request.app.state.classifier
    return JSONResponse(
        {
            "packaged": [
                {"buyer": str(b.get("buyer")), "hosts": [str(h) for h in b.get("hosts") or []]}
                for b in _base().get("buyers") or []
            ],
            "local": _load_overlay()["buyers"],
            "effective": [{"buyer": b, "hosts": list(h)} for b, h in classifier.buyers.items()],
        }
    )


async def put_buyers(request: Request) -> JSONResponse:
    body = await json_body(request)
    local = _local_list(body)
    overlay = _load_overlay()
    overlay["buyers"] = local
    out, _ = _save_overlay(request, overlay)
    return JSONResponse(out)


# -- secrets --------------------------------------------------------------------------------


def secrets_status(request: Request) -> JSONResponse:
    dev = secrets.dev_env_path()
    return JSONResponse(
        {
            "path": str(secrets.secrets_path()),
            "dev_path": str(dev) if dev is not None else None,
            "dev_exists": bool(dev is not None and dev.is_file()),
            "items": [s.as_dict() for s in secrets.status()],
            "local_client": is_loopback(request),
        }
    )


async def put_secret(request: Request) -> JSONResponse:
    require_loopback(request, "API keys")
    body = await json_body(request)
    name, value = body.get("name"), body.get("value")
    if not isinstance(name, str) or not isinstance(value, str):
        raise BadRequest("Send {name, value}.")
    try:
        secrets.set_value(name, value)
    except secrets.SecretError as e:
        raise BadRequest(str(e)) from None
    (st,) = [s for s in secrets.status([name]) if s.name == name]
    return JSONResponse({"ok": True, "item": st.as_dict()})


async def delete_secret(request: Request) -> JSONResponse:
    require_loopback(request, "API keys")
    name = request.path_params["name"]
    try:
        removed = secrets.delete(name)
    except secrets.SecretError as e:
        raise BadRequest(str(e)) from None
    (st,) = [s for s in secrets.status([name]) if s.name == name]
    return JSONResponse({"ok": True, "removed": removed, "item": st.as_dict()})


# -- enrichment -----------------------------------------------------------------------------


def _enrich_path():
    from winad.enrich.config import CONFIG_NAME

    return data_dir() / CONFIG_NAME


def _enrich_raw() -> dict[str, Any]:
    try:
        raw = read_yaml(_enrich_path())
    except ValueError as e:
        raise ApiError(409, f"{e}; fix it by hand.") from None
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ApiError(409, f"{_enrich_path()}: expected a mapping; fix it by hand.")
    return raw


def enrichment(request: Request) -> JSONResponse:
    from winad.enrich.cli import effective_sources, mapping_path
    from winad.enrich.config import ConfigError, load_config, option_enabled
    from winad.enrich.sources import ALWAYS_ON, source_types

    try:
        cfg = load_config()
        error = None
    except ConfigError as e:
        cfg, error = None, str(e)
    sources = []
    if cfg is not None:
        configured = {s.name for s in cfg.sources}
        # Disabled sources stay listed: the form is the way to switch them back on.
        for src in effective_sources(cfg, include_disabled=True):
            key_env = src.options.get("key_env")
            mpath = mapping_path(cfg, src)
            sources.append(
                {
                    "name": src.name,
                    "type": src.type,
                    "options": src.options,
                    "configured": src.name in configured,
                    "enabled": option_enabled(src.options.get("enabled")),
                    "key_env": key_env,
                    "key_set": bool(key_env and secrets.get(str(key_env))),
                    "mapping_path": str(mpath) if src.type != "ads_txt" else None,
                    "mapping_exists": (
                        src.type != "ads_txt" and _in_data_folder(mpath) and mpath.is_file()
                    ),
                }
            )
    return JSONResponse(
        {
            "path": str(_enrich_path()),
            "exists": _enrich_path().is_file(),
            "error": error,
            "sources": sources,
            "types": source_types(),
            "always_on": list(ALWAYS_ON),
        }
    )


def _in_data_folder(path: Path) -> bool:
    """Whether `path` lies inside WinAd's data folder once `..` and symlinks are resolved."""
    return path.resolve().is_relative_to(data_dir().resolve())


def _outside_message(path: Path) -> str:
    return (
        f"{path} is outside YieldScope's data folder ({data_dir()}). The Admin panel reads and "
        "writes mapping files only there; edit a file elsewhere by hand."
    )


def _clean_option(key: str, value: Any) -> Any:
    """A setting value with the type its source reads. The safe string forms the old form
    saved ("false", "12", "a.com, b.com") are converted; anything else the source could not
    read is a 400 that names the setting."""
    from winad.enrich import config as enrich

    if key in enrich.FLAG_OPTIONS:
        flag = enrich.parse_bool(value)
        if flag is None:
            raise BadRequest(f"'{key}' must be true or false.")
        return flag
    if key in enrich.NUMBER_OPTIONS:
        number = enrich.parse_number(value)
        if number is None:
            raise BadRequest(f"'{key}' must be a number of zero or more.")
        return number
    if key in enrich.LIST_OPTIONS:
        items = enrich.parse_list(value)
        if items is None:
            raise BadRequest(f"'{key}' must be a list of names.")
        return items
    if key in enrich.TEXT_OPTIONS:
        if not isinstance(value, str):
            raise BadRequest(f"'{key}' must be text.")
        return value.strip()
    scalar = str | int | float | bool
    if isinstance(value, scalar) or (
        isinstance(value, list) and all(isinstance(item, scalar) for item in value)
    ):
        return value
    raise BadRequest(f"'{key}' must be a plain value or a list of them.")


def _check_mapping_option(value: str) -> None:
    """Refuse a `mapping` setting that points outside the data folder: the mapping editor
    writes to that path, so it would write wherever a request told it to."""
    from winad.enrich.config import SourceConfig

    # Resolve it as the config does (relative to the data folder), so the check and the use agree.
    path = SourceConfig("mapping", "", {"mapping": value}, data_dir()).path("mapping")
    if path is not None and not _in_data_folder(path):
        raise BadRequest(f"'mapping': {_outside_message(path)}")


def _clean_settings(settings: Any) -> dict[str, Any]:
    if not isinstance(settings, dict) or not isinstance(settings.get("type"), str):
        raise BadRequest("'settings' must be an object with a 'type'.")
    clean: dict[str, Any] = {}
    for key, value in settings.items():
        if not isinstance(key, str):
            raise BadRequest("Setting names must be strings.")
        if key != "key_env" and _SECRET_OPTION.search(key):
            raise BadRequest(
                f"'{key}' looks like a key. Keys never go in enrichment.yaml: set "
                "`key_env` to a name and store the key under Keys."
            )
        if key == "type":
            clean[key] = value
        elif value is None or value == "" or (isinstance(value, list) and not value):
            continue  # an empty setting means "not set"
        else:
            clean[key] = _clean_option(key, value)
            if key == "mapping":
                _check_mapping_option(clean[key])
    if "key_env" in clean:
        try:
            secrets.check_name(clean["key_env"])
        except secrets.SecretError as e:
            raise BadRequest(f"key_env: {e}") from None
    return clean


async def put_enrichment_source(request: Request) -> JSONResponse:
    """Edit a source (settings), or remove it (settings null). Replaces the named source."""
    return _save_source(await json_body(request), create=False)


async def post_enrichment_source(request: Request) -> JSONResponse:
    """Add a source. A name that is already in use is a 409, never a silent replacement."""
    return _save_source(await json_body(request), create=True)


def _save_source(body: dict[str, Any], *, create: bool) -> JSONResponse:
    from winad.enrich.config import ConfigError, parse_config

    name = _str(body, "name")
    assert name is not None
    if not _SOURCE_NAME.match(name):
        raise BadRequest("A source name is letters, digits, '-' and '_' (at most 64).")
    settings = body.get("settings")
    if create and settings is None:
        raise BadRequest("'settings' must be an object with a 'type'.")
    raw = _enrich_raw()
    sources = dict(raw.get("sources") or {})
    # Case-insensitive: the mapping file is named after the source, and Windows folds case.
    if create and name.casefold() in {str(existing).casefold() for existing in sources}:
        raise ApiError(
            409,
            f"A source named '{name}' already exists. Edit it, or choose another name.",
            "conflict",
        )
    if settings is None:
        sources.pop(name, None)
    else:
        sources[name] = _clean_settings(settings)
    raw["sources"] = sources
    try:
        parse_config(raw, data_dir(), _enrich_path())
    except ConfigError as e:
        raise BadRequest(f"Not saved: {e}") from None
    write_yaml_atomic(
        _enrich_path(),
        raw,
        "WinAd enrichment sources (project/enrichment.md). Written by the Admin panel;\n"
        "safe to edit by hand. Keys never go here: key_env names one (see Keys).",
    )
    return JSONResponse({"ok": True, "name": name})


def _mapping_file(source: str):
    from winad.enrich.cli import effective_sources, mapping_path
    from winad.enrich.config import ConfigError, load_config

    if not _SOURCE_NAME.match(source):
        raise BadRequest(f"Not a source name: {source!r}")
    try:
        cfg = load_config()
    except ConfigError as e:
        raise ApiError(409, str(e)) from None
    src = next((s for s in effective_sources(cfg, include_disabled=True) if s.name == source), None)
    if src is None:
        raise NotFound(f"No enrichment source called {source!r}.")
    if src.type == "ads_txt":
        raise BadRequest("ads.txt sources have no mapping file: they map through vendor rules.")
    path = mapping_path(cfg, src)
    if not _in_data_folder(path):
        raise BadRequest(_outside_message(path))
    return path


def _mapping_view(raw: dict[str, Any]) -> dict[str, Any]:
    bidder = raw.get("bidder") or {}
    return {
        "bidder": {
            "map": dict(bidder.get("map") or {}),
            "channels": dict(bidder.get("channels") or {}),
            "suffixes": dict(bidder.get("suffixes") or {}),
            "ignore": list(bidder.get("ignore") or []),
        },
        "ad_unit": {"map": dict((raw.get("ad_unit") or {}).get("map") or {})},
        "media_type": {"map": dict((raw.get("media_type") or {}).get("map") or {})},
    }


def _mapping_raw(path) -> dict[str, Any]:
    try:
        raw = read_yaml(path)
    except ValueError as e:
        raise ApiError(409, f"{e}; fix it by hand.") from None
    if raw is not None and not isinstance(raw, dict):
        raise ApiError(409, f"{path}: expected a mapping; fix it by hand.")
    return raw or {}


def mapping(request: Request) -> JSONResponse:
    path = _mapping_file(request.path_params["source"])
    raw = _mapping_raw(path)
    if not isinstance(raw.get("bidder") or {}, dict):
        raise ApiError(409, f"{path}: 'bidder' must be a mapping; fix it by hand.")
    return JSONResponse(
        {"path": str(path), "exists": path.is_file(), "mapping": _mapping_view(raw)}
    )


async def put_mapping(request: Request) -> JSONResponse:
    from winad.enrich.mapping import Mapping, MappingError

    path = _mapping_file(request.path_params["source"])
    body = await json_body(request)
    section = body.get("section")
    if section not in MAPPING_SECTIONS:
        raise BadRequest(f"'section' must be one of {', '.join(MAPPING_SECTIONS)}.")
    key = _str(body, "key")
    assert key is not None
    value = body.get("value")
    raw = _mapping_raw(path)
    group, _, field = section.partition(".")
    container = raw.get(group)
    if container is None:
        container = raw[group] = {}
    if not isinstance(container, dict):
        raise ApiError(409, f"{path}: '{group}' must be a mapping; fix it by hand.")
    if field == "ignore":
        items = [str(v) for v in container.get("ignore") or []]
        items = [v for v in items if v.lower() != key.lower()]
        if value:
            items.append(key)
        container["ignore"] = items
    else:
        entries = container.get(field)
        if entries is None:
            entries = container[field] = {}
        if not isinstance(entries, dict):
            raise ApiError(409, f"{path}: '{section}' must be a mapping; fix it by hand.")
        if value is not None and not isinstance(value, str):
            raise BadRequest("'value' must be a string or null.")
        for existing in [k for k in entries if str(k).lower() == key.lower()]:
            del entries[existing]
        if not body.get("remove"):
            # A null value keeps the entry as a stub to fill in (like `--stub`).
            entries[key] = (value or "").strip() or None
    try:
        Mapping.from_dict(raw, path)
    except MappingError as e:
        raise BadRequest(f"Not saved: {e}") from None
    write_yaml_atomic(
        path,
        raw,
        "WinAd mapping file (enrich/mapping.py). Written by the Admin panel; safe to edit\n"
        "by hand. Comments are not kept; the previous version is saved as .bak.",
    )
    return JSONResponse({"ok": True, "mapping": _mapping_view(raw)})


def mapping_coverage(request: Request) -> JSONResponse:
    from winad.enrich.cli import MapError, map_report

    source = request.path_params["source"]
    if not _SOURCE_NAME.match(source):
        raise BadRequest(f"Not a source name: {source!r}")
    session = _session_param(request)
    try:
        report = map_report(
            source,
            session=session,
            store_path=request.app.state.db_path,
            classifier=request.app.state.classifier,
        )
    except MapError as e:
        return JSONResponse({"available": False, "message": str(e)})
    return JSONResponse({"available": True, **report})


def _session_param(request: Request) -> int | None:
    value = request.query_params.get("session")
    if value in (None, "", "latest"):
        return None
    try:
        return int(value)
    except ValueError:
        raise BadRequest(f"Not a session id: {value!r}") from None


# -- unmapped -------------------------------------------------------------------------------


def unmapped(request: Request) -> JSONResponse:
    classifier: Classifier = request.app.state.classifier
    with connect(request.app.state.db_path) as db:
        sid = resolve_session(db, request.query_params.get("session"))
        return JSONResponse(_unmapped(db, sid, classifier))


def _unmapped(db: sqlite3.Connection, sid: int, classifier: Classifier) -> dict[str, Any]:
    codes: dict[str, dict[str, Any]] = {}
    stale = 0
    for row in db.execute(
        """SELECT e.bidder, e.vendor, COUNT(*) AS n, MIN(e.ad_unit) AS ad_unit,
                  MIN(e.wall_time) AS first_t
           FROM ad_events e JOIN runs r ON r.id = e.run_id
           WHERE r.session_id = ? AND e.bidder IS NOT NULL AND e.bidder != ''
           GROUP BY e.bidder, e.vendor""",
        (sid,),
    ):
        now = classifier.vendor_for_code(row["bidder"])
        if now is None:
            entry = codes.setdefault(
                row["bidder"],
                {"code": row["bidder"], "events": 0, "ad_unit": row["ad_unit"],
                 "first_t": row["first_t"]},
            )  # fmt: skip
            entry["events"] += row["n"]
        elif row["vendor"] != now:
            stale += row["n"]
    unknown = [
        {"host": r["host"], "requests": r["n"], "example": r["url"]}
        for r in db.execute(
            """SELECT q.host, COUNT(*) AS n, MIN(q.url) AS url
               FROM requests q JOIN runs r ON r.id = q.run_id
               WHERE r.session_id = ? AND q.vendor = ? AND q.method = 'POST'
               GROUP BY q.host ORDER BY n DESC LIMIT ?""",
            (sid, UNKNOWN_BIDDER, UNMAPPED_LIMIT),
        )
    ]
    hosts = []
    for r in db.execute(
        """SELECT q.host, COUNT(*) AS n, MIN(q.url) AS url
           FROM requests q JOIN runs r ON r.id = q.run_id
           WHERE r.session_id = ? AND q.ad_context = 1 AND q.category IS NULL
             AND q.method = 'POST' AND q.host IS NOT NULL
           GROUP BY q.host ORDER BY n DESC LIMIT ?""",
        (sid, UNMAPPED_LIMIT * 2),
    ):
        if classifier.is_ignored(r["host"]):
            continue
        match = classifier.classify(r["url"])
        hosts.append(
            {
                "host": r["host"],
                "requests": r["n"],
                "example": r["url"],
                "now_vendor": match.vendor if match else None,
            }
        )
    return {
        "session_id": sid,
        "codes": sorted(codes.values(), key=lambda c: (-c["events"], c["code"]))[:UNMAPPED_LIMIT],
        "stale_events": stale,
        "unknown_bidder_hosts": unknown,
        "unclassified_post_hosts": hosts[:UNMAPPED_LIMIT],
    }


# -- re-analyse -----------------------------------------------------------------------------


def _reanalyse(db_path, session_id: int, classifier: Classifier) -> dict[str, int]:
    from winad.analysis.run import analyse_session
    from winad.profiles import load_profile
    from winad.storage.db import Store

    store = Store(db_path)
    try:
        row = store.db.execute(
            "SELECT profile FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        try:
            ad_pages = load_profile(row["profile"]).ad_pages if row else ()
        except FileNotFoundError:
            ad_pages = ()
        return analyse_session(store, session_id, classifier, ad_pages=ad_pages)
    finally:
        store.close()


async def reanalyse(request: Request) -> JSONResponse:
    if _capture_busy(request):
        raise ApiError(409, "A capture is running; re-analyse after it stops.", "capture_running")
    db_path = request.app.state.db_path
    with connect(db_path) as db:
        sid = resolve_session(db, request.query_params.get("session"))
        ended = db.execute("SELECT ended_at FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
    if ended is None:
        raise ApiError(
            409,
            f"Session {sid} has not ended (still capturing, or it crashed). "
            f"If nothing is writing to it, run `winad analyse {sid} --force`.",
            "session_live",
        )
    counts = await run_in_threadpool(_reanalyse, db_path, sid, request.app.state.classifier)
    _clear_caches(request)
    return JSONResponse({"ok": True, "session_id": sid, "counts": counts})


routes: list[BaseRoute] = [
    Route("/api/admin/config", config),
    Route("/api/admin/reload", reload, methods=["POST"]),
    Route("/api/admin/reanalyse", reanalyse, methods=["POST"]),
    Route("/api/admin/bidders", bidders),
    Route("/api/admin/bidders", put_bidder, methods=["PUT"]),
    Route("/api/admin/rules", rules),
    Route("/api/admin/rules", put_rules, methods=["PUT"]),
    Route("/api/admin/ignore-hosts", ignore_hosts),
    Route("/api/admin/ignore-hosts", put_ignore_hosts, methods=["PUT"]),
    Route("/api/admin/buyers", buyers),
    Route("/api/admin/buyers", put_buyers, methods=["PUT"]),
    Route("/api/admin/secrets", secrets_status),
    Route("/api/admin/secrets", put_secret, methods=["PUT"]),
    Route("/api/admin/secrets/{name}", delete_secret, methods=["DELETE"]),
    Route("/api/admin/enrichment", enrichment),
    Route("/api/admin/enrichment/sources", post_enrichment_source, methods=["POST"]),
    Route("/api/admin/enrichment/sources", put_enrichment_source, methods=["PUT"]),
    Route("/api/admin/mappings/{source}", mapping),
    Route("/api/admin/mappings/{source}", put_mapping, methods=["PUT"]),
    Route("/api/admin/mappings/{source}/coverage", mapping_coverage),
    Route("/api/admin/unmapped", unmapped),
]
