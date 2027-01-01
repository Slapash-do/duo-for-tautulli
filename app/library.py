"""Inventaire des bibliothèques des deux serveurs : comptes, tailles, déjà vus, jamais regardés."""
import asyncio
import logging
import time

from .tautulli import Tautulli

log = logging.getLogger("duo.library")

REFRESH_EVERY = 6 * 3600   # actualisation automatique
MEDIA_TYPES = ("movie", "show")


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


class Inventory:
    def __init__(self):
        self.servers: dict = {}       # key -> données de l'inventaire
        self.built_at: float | None = None
        self.running = False
        self.progress = ""
        self.error: str | None = None
        self.sizes_running = False
        self._lock = asyncio.Lock()

    def status(self) -> dict:
        return {"built_at": self.built_at, "running": self.running, "progress": self.progress,
                "error": self.error, "sizes_running": self.sizes_running}

    # ------------------------------------------------------------ collecte
    async def _libraries(self, s: Tautulli) -> list[dict]:
        try:
            data = await s.call("get_libraries_table", length=200)
            rows = (data or {}).get("data", [])
        except Exception:  # noqa: BLE001 - versions anciennes
            rows = await s.call("get_libraries") or []
        libs = []
        for r in rows:
            if r.get("section_type") not in MEDIA_TYPES:
                continue
            if str(r.get("is_active", 1)) == "0":
                continue
            libs.append({"section_id": r.get("section_id"), "name": r.get("section_name"),
                         "type": r.get("section_type"), "count": _int(r.get("count")),
                         "parent_count": _int(r.get("parent_count")), "child_count": _int(r.get("child_count")),
                         "plays": _int(r.get("plays")), "duration": _int(r.get("duration")),
                         "last_played": r.get("last_played"),
                         "last_accessed": _int(r.get("last_accessed")) or None})
        return libs

    async def _media(self, s: Tautulli, section_id, rating_key=None, refresh=False) -> dict:
        return await s.call("get_library_media_info", section_id=section_id, rating_key=rating_key,
                            length=20000, order_column="added_at", order_dir="desc",
                            refresh="true" if refresh else None,
                            _timeout=900 if refresh else 120) or {}

    @staticmethod
    def _item(r: dict, lib: dict) -> dict:
        return {"rating_key": r.get("rating_key"), "title": r.get("title"), "year": r.get("year"),
                "media_type": r.get("media_type"), "media_index": r.get("media_index"),
                "parent_media_index": r.get("parent_media_index"),
                "added_at": _int(r.get("added_at")) or None, "last_played": _int(r.get("last_played")) or None,
                "play_count": _int(r.get("play_count")), "size": _int(r.get("file_size")),
                "thumb": r.get("thumb") or r.get("parent_thumb") or r.get("grandparent_thumb"),
                "resolution": r.get("video_resolution"), "library": lib["name"],
                "section_id": lib["section_id"]}

    async def _history(self, s: Tautulli) -> dict:
        """rating_key -> liste des lectures (utilisateur, date, vu jusqu'au bout)."""
        idx: dict = {}
        data = await s.call("get_history", length=20000, order_column="date", order_dir="desc",
                            _timeout=120) or {}
        for h in data.get("data", []):
            rk = str(h.get("rating_key") or "")
            if not rk:
                continue
            idx.setdefault(rk, []).append({"user_id": _int(h.get("user_id")), "user": h.get("friendly_name"),
                                           "date": _int(h.get("date") or h.get("started")),
                                           "watched": h.get("watched_status") == 1})
        return idx

    async def _expand_shows(self, s: Tautulli, lib: dict, shows: list[dict]):
        """Détail saisons > épisodes de chaque série."""
        sem = asyncio.Semaphore(4)

        async def one(show):
            async with sem:
                try:
                    seasons = (await self._media(s, lib["section_id"], show["rating_key"])).get("data", [])
                except Exception as e:  # noqa: BLE001
                    log.warning("Saisons de %s : %s", show["title"], e)
                    seasons = []
                show["seasons"] = []
                for se in seasons:
                    season = self._item(se, lib)
                    try:
                        eps = (await self._media(s, lib["section_id"], se.get("rating_key"))).get("data", [])
                    except Exception as e:  # noqa: BLE001
                        log.warning("Épisodes de %s : %s", show["title"], e)
                        eps = []
                    season["episodes"] = [self._item(ep, lib) for ep in eps]
                    show["seasons"].append(season)

        await asyncio.gather(*(one(sh) for sh in shows))

    async def _build_server(self, s: Tautulli, refresh_sizes=False) -> dict:
        libs = await self._libraries(s)
        movies, shows = [], []
        for lib in libs:
            self.progress = f"{s.name} : {lib['name']}"
            try:
                mi = await self._media(s, lib["section_id"], refresh=refresh_sizes)
            except Exception as e:  # noqa: BLE001
                log.warning("Bibliothèque %s / %s : %s", s.name, lib["name"], e)
                lib["size"] = None
                continue
            rows = mi.get("data", [])
            lib["size"] = _int(mi.get("total_file_size")) or sum(_int(r.get("file_size")) for r in rows) or None
            target = movies if lib["type"] == "movie" else shows
            target += [self._item(r, lib) for r in rows]
            if lib["type"] == "show":
                self.progress = f"{s.name} : détail des séries de {lib['name']}"
                lib_shows = [x for x in shows if x["section_id"] == lib["section_id"]]
                await self._expand_shows(s, lib, lib_shows)
                if not lib["size"]:  # taille reconstituée à partir des épisodes
                    lib["size"] = sum(ep["size"] for sh in lib_shows for se in sh.get("seasons", [])
                                      for ep in se.get("episodes", [])) or None
        self.progress = f"{s.name} : historique"
        try:
            history = await self._history(s)
        except Exception as e:  # noqa: BLE001
            log.warning("Historique %s : %s", s.name, e)
            history = {}
        return {"libraries": libs, "movies": movies, "shows": shows, "history": history}

    async def build(self, servers: dict, refresh_sizes=False):
        if self._lock.locked():
            return
        async with self._lock:
            self.running, self.error = True, None
            if refresh_sizes:
                self.sizes_running = True
            started = time.time()
            try:
                result = {}
                for key, s in servers.items():
                    try:
                        result[key] = await self._build_server(s, refresh_sizes)
                    except Exception as e:  # noqa: BLE001
                        log.warning("Inventaire %s : %s", s.name, e)
                        self.error = f"{s.name} : {e}"
                        if key in self.servers:
                            result[key] = self.servers[key]  # on garde l'ancien
                self.servers = result
                self.built_at = time.time()
                log.info("Inventaire terminé en %.0f s", time.time() - started)
            finally:
                self.running = self.sizes_running = False
                self.progress = ""

    async def loop(self, get_servers):
        await asyncio.sleep(5)
        while True:
            servers = get_servers()
            if servers:
                await self.build(servers)
            await asyncio.sleep(REFRESH_EVERY)

    # ------------------------------------------------------------ vues
    def watchers(self, key: str, rating_key) -> list[dict]:
        return self.servers.get(key, {}).get("history", {}).get(str(rating_key), [])

    def watched(self, key: str | None = None, since_days: int = 0) -> dict:
        """Films vus jusqu'au bout et saisons entamées, sur un serveur ou les deux.
        since_days : ne garder que ce qui a été vu pour la dernière fois il y a plus de N jours."""
        limit = time.time() - since_days * 86400 if since_days else None
        movies, seasons = [], []
        for skey, inv in self.servers.items():
            if key and skey != key:
                continue
            for m in inv["movies"]:
                h = self.watchers(skey, m["rating_key"])
                full = [x for x in h if x["watched"]]
                if not full:
                    continue
                last = max(x["date"] for x in full)
                if limit and last > limit:
                    continue
                movies.append({**m, "server": skey, "watchers": _people(full), "last_watched": last,
                               "started_by": _people([x for x in h if not x["watched"]])})
            for sh in inv["shows"]:
                for se in sh.get("seasons", []):
                    eps = se.get("episodes", [])
                    if not eps:
                        continue
                    watched_eps, people, last, size_watched = 0, [], 0, 0
                    for ep in eps:
                        full = [x for x in self.watchers(skey, ep["rating_key"]) if x["watched"]]
                        if full or ep["play_count"]:
                            watched_eps += 1
                            people += full
                            size_watched += ep["size"]
                            last = max([last] + [x["date"] for x in full] + [ep["last_played"] or 0])
                    if not watched_eps or (limit and (not last or last > limit)):
                        continue
                    seasons.append({"server": skey, "rating_key": se["rating_key"],
                                    "show_rating_key": sh["rating_key"], "show": sh["title"],
                                    "title": se["title"], "season": se["media_index"],
                                    "thumb": se["thumb"] or sh["thumb"], "library": sh["library"],
                                    "episode_count": len(eps), "watched": watched_eps,
                                    "complete": watched_eps == len(eps),
                                    "size": sum(e["size"] for e in eps) or se["size"], "size_watched": size_watched,
                                    "watchers": _people(people), "last_watched": last or None,
                                    "added_at": se["added_at"] or sh["added_at"]})
        movies.sort(key=lambda m: m["last_watched"], reverse=True)
        seasons.sort(key=lambda x: x["last_watched"] or 0, reverse=True)
        return {"movies": movies, "seasons": seasons}

    def unwatched(self, key: str | None, kind: str | None, min_days: int) -> list[dict]:
        limit = time.time() - min_days * 86400 if min_days else None
        out = []
        for skey, inv in self.servers.items():
            if key and skey != key:
                continue
            pools = []
            if kind in (None, "", "movie"):
                pools.append(inv["movies"])
            if kind in (None, "", "show"):
                pools.append(inv["shows"])
            for pool in pools:
                for it in pool:
                    if it["play_count"] or self.watchers(skey, it["rating_key"]):
                        continue
                    if it["media_type"] == "show" and any(
                            ep["play_count"] or self.watchers(skey, ep["rating_key"])
                            for se in it.get("seasons", []) for ep in se.get("episodes", [])):
                        continue
                    if limit and it["added_at"] and it["added_at"] > limit:
                        continue
                    out.append({**it, "server": skey})
        return out


def _people(records: list[dict]) -> list[dict]:
    """Une entrée par personne, avec sa dernière date."""
    seen: dict = {}
    for r in records:
        p = seen.setdefault(r["user_id"], {"user_id": r["user_id"], "user": r["user"], "date": 0})
        p["date"] = max(p["date"], r["date"])
    return sorted(seen.values(), key=lambda p: p["date"], reverse=True)
