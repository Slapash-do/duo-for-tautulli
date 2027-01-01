"""Duo for Tautulli : vue commune de deux Tautulli (NAS + seedbox)."""
__version__ = "1.0.0"
import asyncio
import base64
import datetime
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .library import Inventory
from .notifier import Notifier
from .tautulli import Tautulli, display_title, img_url, poster_of

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("duo")


DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = str(DATA_DIR / "hub.db")
STATIC = Path(__file__).parent / "static"

# Réglages modifiables depuis l'onglet « Réglages » (enregistrés dans /data/config.json)
DEFAULTS = {
    "nas_name": "NAS", "nas_url": "", "nas_apikey": "", "nas_verify": True,
    "seedbox_name": "Seedbox", "seedbox_url": "", "seedbox_apikey": "", "seedbox_verify": True,
    "ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "ntfy_token": "",
    "pushover_app_token": "", "pushover_user_key": "",
    "notify_interval": 120, "click_url": "",
    "hub_user": "admin", "hub_password": "", "public_posters": False,
    "notify_nas": False, "notify_seedbox": True,  # serveurs dont les ajouts sont notifiés
    "notify_lang": "fr",  # langue des notifications envoyées sur le téléphone
}
SECRETS = {"nas_apikey", "seedbox_apikey", "ntfy_token", "pushover_app_token",
           "pushover_user_key", "hub_password"}
BOOLS = ("nas_verify", "seedbox_verify", "public_posters", "notify_nas", "notify_seedbox")
# Un secret n'est envoyé qu'à l'adresse pour laquelle il a été saisi.
BOUND = {"nas_url": "nas_apikey", "seedbox_url": "seedbox_apikey", "ntfy_url": "ntfy_token"}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    for k in DEFAULTS:  # variables d'environnement facultatives (NAS_URL, HUB_PASSWORD...)
        if os.getenv(k.upper()):
            cfg[k] = os.getenv(k.upper())
    if CONFIG_PATH.exists():
        try:
            cfg.update({k: v for k, v in json.loads(CONFIG_PATH.read_text()).items() if k in DEFAULTS})
        except Exception as e:  # noqa: BLE001
            log.error("config.json illisible : %s", e)
    for k in BOOLS:
        cfg[k] = str(cfg[k]).lower() in ("1", "true", "yes", "oui")
    return cfg


def save_config(cfg: dict):
    tmp = CONFIG_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)


def is_configured(cfg: dict) -> bool:
    return all(cfg.get(k) for k in ("nas_url", "nas_apikey", "seedbox_url", "seedbox_apikey"))


STATE: dict = {"cfg": load_config(), "servers": {}, "notifier": None, "task": None}


def servers_map() -> dict:
    return STATE["servers"]


async def apply_config():
    """(Re)construit les clients Tautulli et relance la surveillance des ajouts."""
    if STATE["task"]:
        STATE["task"].cancel()
    for s in STATE["servers"].values():
        await s.close()
    if STATE["notifier"]:
        await STATE["notifier"].close()
    cfg = STATE["cfg"]
    STATE["info"] = {}  # noms et identifiants Plex : à relire si un serveur a changé
    servers = {}
    # Ordre important : le NAS est en dernier pour que ses noms d'utilisateurs priment.
    for key in ("seedbox", "nas"):
        if cfg[f"{key}_url"] and cfg[f"{key}_apikey"]:
            servers[key] = Tautulli(key, cfg[f"{key}_name"] or key, cfg[f"{key}_url"],
                                    cfg[f"{key}_apikey"], cfg[f"{key}_verify"])
    STATE["servers"] = servers
    watched = [servers[k] for k in ("nas", "seedbox") if cfg.get(f"notify_{k}") and k in servers]
    STATE["notifier"] = Notifier(watched, DB_PATH, cfg)
    STATE["task"] = asyncio.create_task(STATE["notifier"].run())
    if INVENTORY.built_at and servers:  # réglages modifiés : inventaire à refaire
        asyncio.create_task(INVENTORY.build(servers))


INVENTORY = Inventory()


@asynccontextmanager
async def lifespan(_app):
    await apply_config()
    inv_task = asyncio.create_task(INVENTORY.loop(servers_map))
    yield
    inv_task.cancel()
    if STATE["task"]:
        STATE["task"].cancel()
    for s in STATE["servers"].values():
        await s.close()


app = FastAPI(title="Duo for Tautulli", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)


# Lisibles sans mot de passe : santé et icônes (le navigateur et l'iPhone les demandent à part).
PUBLIC_PATHS = ("/health", "/favicon.svg", "/favicon.ico", "/apple-touch-icon.png",
                "/apple-touch-icon-precomposed.png")


# Option « public_posters » : affiches seules lisibles sans mot de passe (cartes Home Assistant).
POSTER_RE = re.compile(r"/library/metadata/[0-9]+/thumb/[0-9]+")
POSTER_MAX = 600


def is_public_poster(request: Request) -> bool:
    if not STATE["cfg"].get("public_posters"):
        return False
    if request.method != "GET" or request.url.path not in ("/img/nas", "/img/seedbox"):
        return False
    q = request.query_params
    if set(q) - {"img", "w", "h"} or any(len(q.getlist(k)) != 1 for k in q):
        return False
    if not POSTER_RE.fullmatch(q.get("img", "")):
        return False
    return all(re.fullmatch(r"[0-9]{1,3}", q[k]) and 1 <= int(q[k]) <= POSTER_MAX for k in ("w", "h") if k in q)


def _same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())  # en octets : accepte les accents


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    # Une page web étrangère ne peut pas ajouter cet en-tête : elle ne peut donc pas changer les réglages.
    # Les appels hors navigateur (scripts, Home Assistant) n'envoient pas « Origin » et restent possibles.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("origin") \
            and request.headers.get("x-requested-with") != "tautulli-duo":
        return JSONResponse({"detail": "Requête refusée"}, status_code=403)
    pwd_cfg, user_cfg = STATE["cfg"].get("hub_password"), STATE["cfg"].get("hub_user") or ""
    if pwd_cfg and request.url.path not in PUBLIC_PATHS and not is_public_poster(request):
        auth = request.headers.get("authorization", "")
        ok = False
        if auth.lower().startswith("basic "):
            try:
                user, _, pwd = base64.b64decode(auth[6:]).decode().partition(":")
                ok = _same(user, user_cfg) and _same(pwd, pwd_cfg)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Duo for Tautulli", charset="UTF-8"'})
    return await call_next(request)


# ---------------------------------------------------------------- helpers
async def from_all(cmd, **params):
    async def one(s: Tautulli):
        try:
            return s, await s.call(cmd, **params), None
        except Exception as e:  # noqa: BLE001
            log.warning("%s / %s : %s", s.key, cmd, e)
            return s, None, str(e)
    return await asyncio.gather(*(one(s) for s in servers_map().values()))


def errors_of(results):
    return {s.key: err for s, _, err in results if err}


INFO_TTL = 3600


async def server_infos() -> dict:
    """Nom Plex et identifiant machine de chaque serveur (mis en cache 1 h)."""
    cache = STATE.setdefault("info", {})
    now = time.time()

    async def one(s: Tautulli):
        c = cache.get(s.key)
        if c and now - c["ts"] < INFO_TTL and c.get("mid"):
            return
        plex_name, mid = (c or {}).get("plex_name"), (c or {}).get("mid")
        try:
            plex_name = await s.call("get_server_friendly_name")
        except Exception:  # noqa: BLE001
            pass
        try:
            for srv in await s.call("get_servers_info") or []:
                mid = srv.get("machine_identifier") or mid
                plex_name = plex_name or srv.get("name")
        except Exception:  # noqa: BLE001
            pass
        cache[s.key] = {"plex_name": plex_name, "mid": mid, "ts": now}

    await asyncio.gather(*(one(s) for s in servers_map().values()))
    return cache


def plex_link(mid, rating_key):
    if not mid or not rating_key:
        return None
    key = quote(f"/library/metadata/{rating_key}", safe="")
    return f"https://app.plex.tv/desktop/#!/server/{mid}/details?key={key}"


def base(s: Tautulli, it: dict, info: dict | None = None) -> dict:
    mid = ((info or {}).get(s.key) or {}).get("mid")
    return {"server": s.key, "server_name": s.name,
            "plex_name": ((info or {}).get(s.key) or {}).get("plex_name"),
            "title": display_title(it), "media_type": it.get("media_type"),
            "poster": img_url(s.key, poster_of(it)), "rating_key": it.get("rating_key"),
            "plex_url": plex_link(mid, it.get("rating_key"))}


def avatar(url):
    return url if isinstance(url, str) and url.startswith("http") else None


async def merged_users():
    results = await from_all("get_users")
    users = {}
    for s, data, _ in results:
        for u in data or []:
            uid = u.get("user_id")
            if uid in (None, 0, "0"):
                continue
            name = u.get("friendly_name") or u.get("username") or str(uid)
            entry = users.setdefault(int(uid), {"user_id": int(uid), "name": name, "servers": [],
                                                "thumb": None})
            entry["name"] = name  # le NAS passe en dernier et l'emporte
            entry["thumb"] = avatar(u.get("user_thumb")) or entry["thumb"]
            entry["servers"].append(s.key)
    return sorted(users.values(), key=lambda u: u["name"].lower()), errors_of(results)


# ---------------------------------------------------------------- routes
@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.svg")
async def favicon():
    return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/favicon.ico")
async def favicon_ico():
    return FileResponse(STATIC / "favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
async def apple_touch_icon():
    return FileResponse(STATIC / "apple-touch-icon.png", media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/api/servers")
async def servers():
    results = await from_all("get_server_friendly_name")
    info = await server_infos() if servers_map() else {}
    n = STATE["notifier"]
    return {"version": __version__, "configured": is_configured(STATE["cfg"]),
            "servers": [{"key": s.key, "name": s.name,
                         "plex_name": data or (info.get(s.key) or {}).get("plex_name"),
                         "ok": err is None, "error": err} for s, data, err in results],
            "notifications": {"enabled": bool(n and n.enabled), "last_run": n and n.last_run,
                              "last_error": n and n.last_error}}


# ---------------------------------------------------------------- réglages
@app.get("/api/settings")
async def get_settings():
    cfg = STATE["cfg"]
    out = {k: ("" if k in SECRETS else v) for k, v in cfg.items()}
    out["has"] = {k: bool(cfg.get(k)) for k in SECRETS}
    return out


def _clean_url(u: str) -> str:
    u = (u or "").strip().rstrip("/")
    if u and not u.startswith(("http://", "https://")):
        u = "http://" + u
    return u.removesuffix("/api/v2").removesuffix("/home")


@app.post("/api/settings")
async def post_settings(request: Request):
    body = await request.json()
    cfg = dict(STATE["cfg"])
    for k in DEFAULTS:
        if k not in body:
            continue
        v = body[k]
        if k in SECRETS and (v is None or str(v).strip() == ""):
            continue  # champ laissé vide : on garde la valeur existante
        if k in BOOLS:
            v = bool(v)
        elif k == "notify_interval":
            try:
                v = max(30, int(v))
            except (TypeError, ValueError):
                v = 120
        elif k == "notify_lang":
            v = "en" if str(v).strip() == "en" else "fr"
        else:
            v = str(v).strip()
        if k in ("nas_url", "seedbox_url"):
            v = _clean_url(v)
        cfg[k] = v
    for url_key, secret in BOUND.items():
        old = STATE["cfg"]
        if old[secret] and _clean_url(cfg[url_key]) != _clean_url(old[url_key]) and not str(body.get(secret) or "").strip():
            what = "le jeton ntfy" if secret == "ntfy_token" else f"la clé API ({old[secret.split('_')[0] + '_name']})"
            raise HTTPException(400, f"L'adresse a changé : saisissez de nouveau {what}")
    for k in body.get("clear", []):  # ex. retirer le mot de passe
        if k in SECRETS:
            cfg[k] = ""
    save_config(cfg)
    STATE["cfg"] = cfg
    await apply_config()
    log.info("Réglages enregistrés")
    return {"ok": True, "configured": is_configured(cfg)}


@app.post("/api/settings/test")
async def test_server(request: Request):
    body = await request.json()
    key = body.get("server")
    if key not in ("nas", "seedbox"):
        raise HTTPException(400, "serveur inconnu")
    url = _clean_url(body.get("url") or STATE["cfg"][f"{key}_url"])
    apikey = (body.get("apikey") or "").strip()
    if not apikey and STATE["cfg"][f"{key}_apikey"]:
        if url != _clean_url(STATE["cfg"][f"{key}_url"]):
            return {"ok": False, "error": "L'adresse a changé : saisissez de nouveau la clé API"}
        apikey = STATE["cfg"][f"{key}_apikey"]
    if not url or not apikey:
        return {"ok": False, "error": "Adresse et clé API nécessaires"}
    t = Tautulli(key, key, url, apikey, bool(body.get("verify", True)))
    try:
        name = await t.call("get_server_friendly_name")
        return {"ok": True, "plex_name": name}
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "Invalid apikey" in msg or "apikey" in msg.lower():
            msg = "Clé API refusée (vérifiez la clé et que « Enable API » est coché)"
        return {"ok": False, "error": msg}
    finally:
        await t.close()


CODECS = {"hevc": "HEVC", "h265": "HEVC", "h264": "H.264", "avc": "H.264", "av1": "AV1",
          "vp9": "VP9", "mpeg2video": "MPEG-2", "eac3": "EAC3", "ac3": "AC3", "aac": "AAC",
          "truehd": "TrueHD", "dca": "DTS", "dts": "DTS", "flac": "FLAC", "mp3": "MP3", "opus": "Opus"}
DECISIONS = {"direct play": "direct", "copy": "direct_stream", "transcode": "transcode"}


def _codec(v):
    return CODECS.get(str(v or "").lower(), str(v or "").upper()) if v else ""


def _res(v):
    v = str(v or "").lower().strip()
    if not v:
        return ""
    if v in ("4k", "2160", "2160p"):
        return "4K"
    if v == "sd":
        return "SD"
    return v if v.endswith("p") else v + "p"


def _layout(v):
    return str(v or "").split("(")[0].replace("stereo", "Stéréo").replace("mono", "Mono")


def _ms(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def _session(s: Tautulli, it: dict, info: dict) -> dict:
    offset, duration = _ms(it.get("view_offset")), _ms(it.get("duration"))
    progress = round(offset / duration * 100) if duration else _ms(it.get("progress_percent"))
    playing = it.get("state") == "playing"
    src_res, dst_res = _res(it.get("video_full_resolution")), _res(it.get("stream_video_full_resolution"))
    vdec = it.get("video_decision") or ""
    video = {"src": " ".join(x for x in [_codec(it.get("video_codec")), src_res,
                                          it.get("video_dynamic_range") or ""] if x),
             "dst": " ".join(x for x in [_codec(it.get("stream_video_codec")), dst_res,
                                          it.get("stream_video_dynamic_range") or ""] if x),
             "decision": vdec}
    audio = {"src": " ".join(x for x in [it.get("audio_language") or "", _codec(it.get("audio_codec")),
                                          _layout(it.get("audio_channel_layout"))] if x),
             "dst": " ".join(x for x in [_codec(it.get("stream_audio_codec")),
                                          _layout(it.get("stream_audio_channel_layout"))] if x),
             "decision": it.get("audio_decision") or ""}
    sub = None
    if it.get("subtitle_decision") or it.get("stream_subtitle_codec"):
        sub = {"lang": it.get("subtitle_language") or "", "decision": it.get("subtitle_decision") or ""}
    return {**base(s, it, info),
            "user": it.get("friendly_name"), "user_thumb": avatar(it.get("user_thumb")),
            "state": it.get("state"), "progress": max(0, min(100, progress)),
            "offset": offset // 1000, "duration": duration // 1000,
            "eta": int(time.time() + (duration - offset) / 1000) if playing and duration else None,
            "player": it.get("player"), "product": it.get("product"), "platform": it.get("platform"),
            "decision": DECISIONS.get(it.get("transcode_decision"), it.get("transcode_decision")),
            "video": video, "audio": audio, "subtitle": sub,
            "container": {"src": str(it.get("container") or "").upper(),
                          "dst": str(it.get("stream_container") or "").upper()},
            "speed": it.get("transcode_speed") or None,
            "hw": str(it.get("transcode_hw_encoding")) == "1" or str(it.get("transcode_hw_decoding")) == "1",
            "quality": it.get("quality_profile"),
            "bandwidth": _ms(it.get("bandwidth")), "location": it.get("location"),
            "year": it.get("year"),
            "alert_4k": src_res == "4K" and vdec == "transcode"}


@app.get("/api/activity")
async def activity():
    results = await from_all("get_activity")
    info = await server_infos()
    sessions = []
    totals = {"streams": 0, "direct": 0, "direct_stream": 0, "transcode": 0,
              "bandwidth": 0, "lan": 0, "wan": 0, "by_server": {}}
    for s, data, _ in results:
        data = data or {}
        for it in data.get("sessions", []):
            sessions.append(_session(s, it, info))
        n = _ms(data.get("stream_count"))
        totals["by_server"][s.key] = {"name": s.name,
                                      "plex_name": (info.get(s.key) or {}).get("plex_name"),
                                      "streams": n}
        totals["streams"] += n
        totals["direct"] += _ms(data.get("stream_count_direct_play"))
        totals["direct_stream"] += _ms(data.get("stream_count_direct_stream"))
        totals["transcode"] += _ms(data.get("stream_count_transcode"))
        totals["bandwidth"] += _ms(data.get("total_bandwidth"))
        totals["lan"] += _ms(data.get("lan_bandwidth"))
        totals["wan"] += _ms(data.get("wan_bandwidth"))
    return {"sessions": sessions, "totals": totals, "errors": errors_of(results)}


@app.get("/api/recent")
async def recent(count: int = Query(60, ge=1, le=300)):
    results = await from_all("get_recently_added", count=count)
    info = await server_infos()
    items = []
    for s, data, _ in results:
        mid = (info.get(s.key) or {}).get("mid")
        for it in (data or {}).get("recently_added", []):
            mt = it.get("media_type")
            # pour un épisode ou une saison : la série sert au regroupement et au lien
            show_rk = it.get("grandparent_rating_key") if mt == "episode" else (
                it.get("parent_rating_key") if mt == "season" else None)
            show = it.get("grandparent_title") if mt == "episode" else (
                it.get("parent_title") if mt == "season" else (it.get("title") if mt == "show" else None))
            items.append({**base(s, it, info), "added_at": int(it.get("added_at") or 0),
                          "library": it.get("library_name"), "show": show,
                          "show_url": plex_link(mid, show_rk) if show_rk else None,
                          "show_poster": img_url(s.key, it.get("grandparent_thumb") or it.get("parent_thumb")
                                                 or it.get("thumb")) if show else None,
                          "kind": "movie" if mt == "movie" else ("show" if show else "other")})
    items.sort(key=lambda i: i["added_at"], reverse=True)
    return {"items": items[:count], "errors": errors_of(results)}


@app.get("/api/users")
async def users():
    lst, errs = await merged_users()
    return {"users": lst, "errors": errs}


MAX_HISTORY_DEPTH = 3000


@app.get("/api/history")
async def history(user_id: int | None = None, server: str | None = None, search: str | None = None,
                  page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=500),
                  length: int | None = Query(None, ge=1, le=1000)):
    """Historique fusionné et paginé. Chaque serveur renvoie ses N premières lignes, puis on fusionne par date."""
    if length:  # compatibilité avec l'ancien appel
        page, per_page = 1, length
    depth = min(page * per_page, MAX_HISTORY_DEPTH)
    targets = [s for s in servers_map().values() if not server or s.key == server]

    async def one(s: Tautulli):
        try:
            return s, await s.call("get_history", length=depth, order_column="date", order_dir="desc",
                                   user_id=user_id, search=(search or "").strip() or None), None
        except Exception as e:  # noqa: BLE001
            log.warning("%s / get_history : %s", s.key, e)
            return s, None, str(e)

    results = await asyncio.gather(*(one(s) for s in targets))
    info = await server_infos()
    thumbs = {u["user_id"]: u["thumb"] for u in (await merged_users())[0]}
    rows, total = [], 0
    for s, data, _ in results:
        data = data or {}
        total += _ms(data.get("recordsFiltered") or data.get("recordsTotal") or len(data.get("data", [])))
        for it in data.get("data", []):
            started = _ms(it.get("started") or it.get("date"))
            rows.append({**base(s, it, info), "row_id": it.get("row_id") or it.get("id") or it.get("reference_id"),
                         "date": _ms(it.get("date") or started), "started": started,
                         "stopped": _ms(it.get("stopped")) or None,
                         "paused": _ms(it.get("paused_counter")),
                         "user_id": it.get("user_id"), "user": it.get("friendly_name"),
                         "user_thumb": thumbs.get(_ms(it.get("user_id"))),
                         "percent": _ms(it.get("percent_complete")),
                         "watched": it.get("watched_status") == 1,
                         "duration": _ms(it.get("play_duration") or it.get("duration")),
                         "player": it.get("player"), "platform": it.get("platform"),
                         "product": it.get("product"), "decision": DECISIONS.get(it.get("transcode_decision"),
                                                                                it.get("transcode_decision")),
                         "location": it.get("location"), "year": it.get("year"),
                         "active": not it.get("stopped") and str(it.get("state") or "") in ("playing", "paused", "buffering")})
    rows.sort(key=lambda r: r["started"] or r["date"], reverse=True)
    first = (page - 1) * per_page
    pages = max(1, -(-min(total, MAX_HISTORY_DEPTH) // per_page))
    return {"rows": rows[first:first + per_page], "page": page, "per_page": per_page, "pages": pages,
            "total": total, "capped": total > MAX_HISTORY_DEPTH, "errors": errors_of(results)}


@app.get("/api/history/detail")
async def history_detail(server: str, row_id: str):
    s = servers_map().get(server)
    if not s:
        raise HTTPException(404, "serveur inconnu")
    try:
        it = await s.call("get_stream_data", row_id=row_id) or {}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Détail indisponible : {e}") from e
    src_res = _res(it.get("video_full_resolution") or it.get("video_resolution"))
    dst_res = _res(it.get("stream_video_full_resolution") or it.get("stream_video_resolution"))
    vdec = it.get("video_decision") or ""
    def layout(key, ch_key):
        return _layout(it.get(key)) or (f"{it.get(ch_key)} canaux" if it.get(ch_key) else "")
    return {
        "decision": DECISIONS.get(it.get("transcode_decision"), it.get("transcode_decision")),
        "quality": it.get("quality_profile"),
        "video": {"src": " ".join(x for x in [_codec(it.get("video_codec")), src_res, it.get("video_dynamic_range") or ""] if x),
                  "dst": " ".join(x for x in [_codec(it.get("stream_video_codec")), dst_res,
                                              it.get("stream_video_dynamic_range") or ""] if x),
                  "decision": vdec},
        "audio": {"src": " ".join(x for x in [it.get("audio_language") or "", _codec(it.get("audio_codec")),
                                              layout("audio_channel_layout", "audio_channels")] if x),
                  "dst": " ".join(x for x in [_codec(it.get("stream_audio_codec")),
                                              layout("stream_audio_channel_layout", "stream_audio_channels")] if x),
                  "decision": it.get("audio_decision") or ""},
        "container": {"src": str(it.get("container") or "").upper(), "dst": str(it.get("stream_container") or "").upper()},
        "subtitle": ({"lang": it.get("subtitle_language") or it.get("stream_subtitle_language") or "",
                      "decision": it.get("stream_subtitle_decision") or it.get("subtitle_decision") or ""}
                     if (it.get("subtitle_codec") or it.get("stream_subtitle_codec")) else None),
        "bitrate": _ms(it.get("stream_bitrate") or it.get("bitrate")),
        "hw": str(it.get("transcode_hw_encoding")) == "1" or str(it.get("transcode_hw_decoding")) == "1",
        "alert_4k": src_res == "4K" and vdec == "transcode",
    }


PERIODS = ["1", "7", "30", "0"]


@app.get("/api/stats")
async def stats(days: int = Query(30, ge=0, le=36500), stats_type: str = "duration"):
    stats_type = "plays" if stats_type == "plays" else "duration"
    users_list, errs = await merged_users()
    info = await server_infos()
    sel = str(days)  # période choisie ("0" = depuis toujours)
    periods = PERIODS + ([sel] if sel not in PERIODS else [])
    sem = asyncio.Semaphore(8)

    async def watch(s: Tautulli, uid: int):
        async with sem:
            try:
                return s.key, uid, await s.call("get_user_watch_time_stats", user_id=uid,
                                                query_days=",".join(periods))
            except Exception as e:  # noqa: BLE001
                errs[s.key] = str(e)
                return s.key, uid, None

    jobs = [watch(s, u["user_id"]) for u in users_list for s in servers_map().values()
            if s.key in u["servers"]]
    per_user = {u["user_id"]: {**u, "periods": {p: {"time": 0, "plays": 0} for p in periods},
                               "by_server": {k: {"time": 0, "plays": 0} for k in ("nas", "seedbox")}}
                for u in users_list}
    for skey, uid, data in await asyncio.gather(*jobs):
        for row in data or []:
            p = str(row.get("query_days"))
            t, n = int(row.get("total_time") or 0), int(row.get("total_plays") or 0)
            if p in per_user[uid]["periods"]:
                per_user[uid]["periods"][p]["time"] += t
                per_user[uid]["periods"][p]["plays"] += n
            if p == sel:  # lectures par serveur : sur la période choisie
                per_user[uid]["by_server"][skey] = {"time": t, "plays": n}
    watch_rows = sorted((u for u in per_user.values() if u["periods"]["0"]["plays"]),
                        key=lambda u: (u["periods"][sel]["time"], u["periods"]["0"]["time"]), reverse=True)

    # Répartition entre serveurs : tous les utilisateurs, période choisie
    split = {k: {"key": k, "name": s.name, "plex_name": (info.get(k) or {}).get("plex_name"),
                 "time": 0, "plays": 0} for k, s in servers_map().items()}
    for u in per_user.values():
        for k, v in u["by_server"].items():
            if k in split:
                split[k]["time"] += v["time"]
                split[k]["plays"] += v["plays"]

    # Classements fusionnés sur la période choisie
    home = await from_all("get_home_stats", time_range=days or 36500, stats_count=25,
                          stats_type=stats_type)
    for s, _, err in home:
        if err:
            errs[s.key] = err
    movie_key = lambda r: ((r.get("title") or "").lower(), r.get("year"))  # noqa: E731
    tv_key = lambda r: (r.get("grandparent_title") or r.get("title") or "").lower()  # noqa: E731
    keys = {"top_movies": movie_key, "top_tv": tv_key,
            "popular_movies": movie_key, "popular_tv": tv_key,
            "top_platforms": lambda r: r.get("platform"),
            "top_users": lambda r: r.get("user_id")}
    thumbs = {u["user_id"]: u["thumb"] for u in users_list}
    tops = {k: {} for k in keys}
    for s, data, _ in home:
        mid = (info.get(s.key) or {}).get("mid")
        for group in data or []:
            sid = group.get("stat_id")
            if sid not in keys:
                continue
            for r in group.get("rows", []):
                k = keys[sid](r)
                if sid == "top_users":
                    label, year = r.get("friendly_name") or r.get("user"), None
                elif sid == "top_platforms":
                    label, year = r.get("platform"), None
                else:
                    label, year = r.get("grandparent_title") or r.get("title"), r.get("year")
                e = tops[sid].setdefault(k, {"title": label, "year": year, "plays": 0, "time": 0, "users": 0,
                                             "servers": {}, "poster": None, "plex_url": None,
                                             "thumb": thumbs.get(_ms(r.get("user_id"))) if sid == "top_users" else None})
                plays, dur = int(r.get("total_plays") or 0), int(r.get("total_duration") or 0)
                e["plays"] += plays
                e["time"] += dur
                e["servers"][s.key] = e["servers"].get(s.key, 0) + plays
                # même personne possible sur les deux serveurs : on garde le maximum plutôt que la somme
                e["users"] = max(e["users"], int(r.get("users_watched") or 0))
                if sid in ("top_movies", "top_tv", "popular_movies", "popular_tv"):
                    if not e["poster"] and (r.get("thumb") or r.get("grandparent_thumb")):
                        e["poster"] = img_url(s.key, r.get("grandparent_thumb") or r.get("thumb"))
                    if not e["plex_url"]:
                        e["plex_url"] = plex_link(mid, r.get("grandparent_rating_key") or r.get("rating_key"))
    metric = "plays" if stats_type == "plays" else "time"
    top_out = {}
    for k, v in tops.items():
        order = (lambda e: (e["users"], e["plays"])) if k.startswith("popular") else (lambda e: (e[metric], e["plays"]))
        top_out[k] = sorted(v.values(), key=order, reverse=True)[:10]

    # Bibliothèques les plus actives et pic de lectures simultanées (par serveur)
    libs, concurrent = [], []
    for s, data, _ in home:
        for group in data or []:
            if group.get("stat_id") == "top_libraries":
                for r in group.get("rows", []):
                    libs.append({"title": r.get("section_name") or r.get("title"), "server": s.key,
                                 "plays": int(r.get("total_plays") or 0), "time": int(r.get("total_duration") or 0),
                                 "type": r.get("section_type")})
            elif group.get("stat_id") == "most_concurrent":
                rows = {str(r.get("title") or ""): r for r in group.get("rows", [])}
                main_row = rows.get("Concurrent Streams") or next(iter(rows.values()), None)
                if main_row:
                    concurrent.append({"server": s.key, "name": s.name, "count": int(main_row.get("count") or 0),
                                       "date": _ms(main_row.get("started")) or None,
                                       "transcodes": int((rows.get("Concurrent Transcodes") or {}).get("count") or 0)})
    libs.sort(key=lambda e: (e[metric], e["plays"]), reverse=True)
    return {"days": days, "stats_type": stats_type, "watch_time": watch_rows, "tops": top_out,
            "libraries": libs[:10], "concurrent": concurrent,
            "split": list(split.values()), "errors": errs}


@app.get("/api/stats/daily")
async def stats_daily(days: int = Query(30, ge=0, le=36500)):
    """Temps de visionnage par jour et par utilisateur, les deux serveurs cumulés."""
    span = min(days or 365, 365)
    users_list, errs = await merged_users()
    sem = asyncio.Semaphore(6)

    async def one(s: Tautulli, uid: int):
        async with sem:
            try:
                return uid, await s.call("get_plays_by_date", time_range=span, y_axis="duration",
                                         user_id=uid, _timeout=60)
            except Exception as e:  # noqa: BLE001
                errs[s.key] = str(e)
                return uid, None

    jobs = [one(s, u["user_id"]) for u in users_list for s in servers_map().values() if s.key in u["servers"]]
    per_user: dict = {u["user_id"]: {} for u in users_list}
    for uid, data in await asyncio.gather(*jobs):
        if not data:
            continue
        dates = data.get("categories", [])
        for serie in data.get("series", []):
            for d, v in zip(dates, serie.get("data", [])):
                per_user[uid][d] = per_user[uid].get(d, 0) + _ms(v)
    today = datetime.date.today()  # calcul en jours calendaires : insensible aux changements d'heure
    dates = [(today - datetime.timedelta(days=i)).isoformat() for i in range(span - 1, -1, -1)]
    # la couleur suit la personne : son rang parmi tous les comptes (par identifiant), pas son classement
    out_users = [{"user_id": u["user_id"], "name": u["name"], "thumb": u["thumb"], "slot": i,
                  "values": [per_user[u["user_id"]].get(d, 0) for d in dates]}
                 for i, u in enumerate(sorted(users_list, key=lambda u: u["user_id"]))]
    out_users = [u for u in out_users if any(u["values"])]
    return {"days": span, "dates": dates, "users": out_users, "errors": errs}


# ---------------------------------------------------------------- bibliothèques
def _lib_item(skey: str, it: dict, info: dict, thumbs: dict | None = None) -> dict:
    s = servers_map().get(skey)
    mid = (info.get(skey) or {}).get("mid")
    out = {k: v for k, v in it.items() if k not in ("seasons", "episodes", "thumb")}
    out.update({"server": skey, "server_name": s.name if s else skey,
                "poster": img_url(skey, it.get("thumb")), "plex_url": plex_link(mid, it.get("rating_key"))})
    if it.get("show_rating_key"):
        out["show_url"] = plex_link(mid, it["show_rating_key"])
    if thumbs is not None:
        for key in ("watchers", "started_by"):
            if key in out:
                out[key] = [{**p, "thumb": thumbs.get(p["user_id"])} for p in out[key]]
    return out


@app.get("/api/libraries")
async def libraries():
    info = await server_infos()
    results = await from_all("get_libraries_table", length=200)
    out = []
    for s, data, err in results:
        cached = {str(l["section_id"]): l for l in INVENTORY.servers.get(s.key, {}).get("libraries", [])}
        libs = []
        rows = (data or {}).get("data", []) if not err else list(cached.values())
        for r in rows:
            stype = r.get("section_type") or r.get("type")
            if stype not in ("movie", "show") or str(r.get("is_active", 1)) == "0":
                continue
            sid = str(r.get("section_id"))
            c = cached.get(sid, {})
            libs.append({"section_id": sid, "name": r.get("section_name") or r.get("name"), "type": stype,
                         "count": _ms(r.get("count")), "seasons": _ms(r.get("parent_count")),
                         "episodes": _ms(r.get("child_count")), "plays": _ms(r.get("plays")),
                         "last_played": r.get("last_played"), "last_accessed": _ms(r.get("last_accessed")) or None,
                         "size": c.get("size")})
        libs.sort(key=lambda l: (l["type"] != "movie", l["name"] or ""))
        out.append({"key": s.key, "name": s.name, "plex_name": (info.get(s.key) or {}).get("plex_name"),
                    "error": err, "libraries": libs,
                    "totals": {"movies": sum(l["count"] for l in libs if l["type"] == "movie"),
                               "shows": sum(l["count"] for l in libs if l["type"] == "show"),
                               "episodes": sum(l["episodes"] for l in libs if l["type"] == "show"),
                               "size": sum(l["size"] or 0 for l in libs) or None,
                               "size_known": all(l["size"] is not None for l in libs)}})
    return {"servers": out, "status": INVENTORY.status()}


@app.post("/api/libraries/refresh")
async def libraries_refresh(sizes: bool = False):
    if not servers_map():
        raise HTTPException(400, "Aucun Tautulli configuré")
    if not INVENTORY.running:
        asyncio.create_task(INVENTORY.build(servers_map(), refresh_sizes=sizes))
    return {"ok": True, "status": INVENTORY.status()}


@app.get("/api/libraries/watched")
async def libraries_watched(server: str | None = None, since_days: int = Query(0, ge=0, le=36500)):
    info = await server_infos()
    thumbs = {u["user_id"]: u["thumb"] for u in (await merged_users())[0]}
    data = INVENTORY.watched(server or None, since_days)
    movies = [_lib_item(m["server"], m, info, thumbs) for m in data["movies"]]
    seasons = [_lib_item(x["server"], x, info, thumbs) for x in data["seasons"]]
    ready = (server in INVENTORY.servers) if server else bool(INVENTORY.servers)
    return {"ready": ready, "status": INVENTORY.status(), "movies": movies, "seasons": seasons,
            "totals": {"movies": len(movies), "movies_size": sum(m["size"] for m in movies),
                       "seasons": len(seasons), "complete": sum(1 for x in seasons if x["complete"]),
                       "complete_size": sum(x["size"] for x in seasons if x["complete"])}}


@app.get("/api/libraries/unwatched")
async def libraries_unwatched(server: str | None = None, kind: str | None = None,
                              min_days: int = Query(0, ge=0, le=36500), sort: str = "added",
                              limit: int = Query(300, ge=1, le=2000)):
    info = await server_infos()
    items = INVENTORY.unwatched(server or None, kind or None, min_days)
    if sort == "size":
        items.sort(key=lambda i: i["size"], reverse=True)
    elif sort == "title":
        items.sort(key=lambda i: (i["title"] or "").lower())
    else:  # les plus anciens d'abord
        items.sort(key=lambda i: i["added_at"] or 0)
    total, size = len(items), sum(i["size"] for i in items)
    return {"ready": bool(INVENTORY.servers), "status": INVENTORY.status(),
            "items": [_lib_item(i["server"], i, info) for i in items[:limit]],
            "totals": {"count": total, "size": size, "shown": min(total, limit)}}


@app.post("/api/test-notification")
async def test_notification():
    n = STATE["notifier"]
    if not n or not n.can_push:
        raise HTTPException(400, "Aucun service de notification configuré dans les Réglages")
    try:
        msg = "Test notification: everything works." if STATE["cfg"].get("notify_lang") == "en" \
            else "Notification de test : tout fonctionne."
        await n.push("✅ Duo for Tautulli", msg)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Échec de l'envoi : {e}") from e
    return {"ok": True}


@app.get("/img/{server}")
async def image(server: str, img: str, w: int = Query(150, ge=1, le=1000), h: int = Query(225, ge=1, le=1500)):
    s = servers_map().get(server)
    if not s or not img.startswith("/"):
        raise HTTPException(404)
    try:
        content, ctype = await s.image(img, w, h)
    except Exception:  # noqa: BLE001
        raise HTTPException(404) from None
    return Response(content, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})


@app.exception_handler(Exception)
async def unhandled(_req, exc):
    log.exception("Erreur inattendue")
    return JSONResponse({"detail": "Erreur interne : voir le journal du conteneur"}, status_code=500)
