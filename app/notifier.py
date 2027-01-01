"""Surveille les ajouts sur les serveurs choisis (NAS, seedbox ou les deux) : une notification par fichier."""
import asyncio
import logging
import sqlite3
import time

import httpx

from .tautulli import Tautulli, display_title, poster_of

log = logging.getLogger("hub.notifier")

TYPE_EMOJI = {"movie": "🎬", "episode": "📺", "track": "🎵"}


class Notifier:
    def __init__(self, servers: list[Tautulli], db_path: str, cfg: dict):
        self.servers = list(servers)
        self.server: Tautulli | None = self.servers[0] if self.servers else None
        self.interval = max(30, int(cfg.get("notify_interval") or 120))
        self.ntfy_url = (cfg.get("ntfy_url") or "https://ntfy.sh").strip().rstrip("/")
        self.ntfy_topic = (cfg.get("ntfy_topic") or "").strip()
        self.ntfy_token = (cfg.get("ntfy_token") or "").strip()
        self.po_token = (cfg.get("pushover_app_token") or "").strip()
        self.po_user = (cfg.get("pushover_user_key") or "").strip()
        self.click_url = (cfg.get("click_url") or "").strip() or None
        self.lang = "en" if cfg.get("notify_lang") == "en" else "fr"
        self.http = httpx.AsyncClient(timeout=20)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS notified (rating_key TEXT PRIMARY KEY, ts INTEGER)")
        self.db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
        self.db.commit()
        self.last_run: float | None = None
        self.last_error: str | None = None

    @property
    def can_push(self) -> bool:
        return bool(self.ntfy_topic or (self.po_token and self.po_user))

    @property
    def enabled(self) -> bool:
        return self.can_push and bool(self.servers)

    async def close(self):
        await self.http.aclose()
        self.db.close()

    # ---------- état ----------
    def _meta(self, k, default=None):
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def _set_meta(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, str(v)))
        self.db.commit()

    def _key(self, rk) -> str:
        # identifiants Plex propres à chaque serveur : on les préfixe pour éviter les collisions
        return f"{self.server.key}:{rk}"

    def _seen(self, rk) -> bool:
        keys = [self._key(rk)] + ([str(rk)] if self.server.key == "seedbox" else [])  # anciennes versions : seedbox sans préfixe
        return any(self.db.execute("SELECT 1 FROM notified WHERE rating_key=?", (k,)).fetchone() for k in keys)

    def _mark(self, rk):
        self.db.execute("INSERT OR IGNORE INTO notified VALUES (?,?)", (self._key(rk), int(time.time())))
        self.db.commit()

    # ---------- collecte ----------
    async def _expand(self, item: dict, depth: int = 0) -> list[dict]:
        """Transforme une saison/série regroupée en liste d'épisodes."""
        mt = item.get("media_type")
        if mt not in ("season", "show") or depth > 1:
            return [item]
        try:
            data = await self.server.call("get_children_metadata",
                                          rating_key=item.get("rating_key"), media_type=mt)
        except Exception as e:  # noqa: BLE001
            log.warning("Impossible de détailler %s : %s", display_title(item), e)
            return []
        out = []
        for child in (data or {}).get("children_list", []):
            if mt == "show":
                child.setdefault("parent_title", item.get("title"))
                child["media_type"] = child.get("media_type") or "season"
                out += await self._expand(child, depth + 1)
            else:
                child.setdefault("media_type", "episode")
                child.setdefault("grandparent_title", item.get("parent_title"))
                child.setdefault("parent_media_index", item.get("media_index"))
                child.setdefault("grandparent_thumb", item.get("parent_thumb") or item.get("thumb"))
                out.append(child)
        return out

    async def _fetch(self) -> list[dict]:
        data = await self.server.call("get_recently_added", count=50)
        items = []
        for it in (data or {}).get("recently_added", []):
            items += await self._expand(it)
        return items

    # ---------- envoi ----------
    async def push(self, title: str, message: str, poster: bytes | None = None):
        sent = False
        if self.ntfy_topic:
            headers = {"Authorization": f"Bearer {self.ntfy_token}"} if self.ntfy_token else {}
            payload = {"topic": self.ntfy_topic, "title": title, "message": message, "tags": ["tv"]}
            if self.click_url:
                payload["click"] = self.click_url
            r = await self.http.post(self.ntfy_url, json=payload, headers=headers)
            r.raise_for_status()
            sent = True
        if self.po_token and self.po_user:
            data = {"token": self.po_token, "user": self.po_user, "title": title, "message": message}
            if self.click_url:
                data["url"] = self.click_url
            files = {"attachment": ("poster.jpg", poster, "image/jpeg")} if poster else None
            r = await self.http.post("https://api.pushover.net/1/messages.json", data=data, files=files)
            r.raise_for_status()
            sent = True
        return sent

    async def _notify(self, item: dict):
        mt = item.get("media_type")
        title = f"{TYPE_EMOJI.get(mt, '➕')} {'New on' if self.lang == 'en' else 'Nouveau sur'} {self.server.name}"
        message = display_title(item)
        if item.get("library_name"):
            message += f"\n{item['library_name']}"
        poster = None
        if self.po_token and poster_of(item):
            try:
                poster, _ = await self.server.image(poster_of(item), 300, 450)
            except Exception:  # noqa: BLE001
                poster = None
        await self.push(title, message, poster)
        log.info("Notification envoyée : %s", display_title(item))

    # ---------- boucle ----------
    async def check_once(self, server: Tautulli | None = None):
        if server is not None:
            self.server = server
        items = await self._fetch()
        meta_key = f"started_at:{self.server.key}"
        started = int(self._meta(meta_key, 0) or (self._meta("started_at", 0) if self.server.key == "seedbox" else 0))
        first_run = started == 0
        if first_run:
            started = int(time.time())
        self._set_meta(meta_key, started)
        new = 0
        for it in sorted(items, key=lambda i: int(i.get("added_at") or 0)):
            key = it.get("rating_key")
            if not key or self._seen(key):
                continue
            added = int(it.get("added_at") or 0)
            # 1er démarrage ou fichier antérieur au démarrage : on mémorise sans notifier
            if first_run or (added and added < started):
                self._mark(key)
                continue
            await self._notify(it)
            self._mark(key)
            new += 1
        if first_run:
            log.info("Premier passage sur %s : %d éléments existants mémorisés sans notification", self.server.name, len(items))
        return new

    async def run(self):
        if not self.enabled:
            log.info("Notifications inactives : à configurer dans l'onglet Réglages")
            return
        log.info("Surveillance des ajouts sur %s toutes les %ss", ", ".join(s.name for s in self.servers), self.interval)
        while True:
            errors = []
            for srv in self.servers:
                try:
                    await self.check_once(srv)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{srv.name} : {e}")
                    log.warning("Vérification des ajouts échouée sur %s : %s", srv.name, e)
            self.last_error = " · ".join(errors) or None
            self.last_run = time.time()
            await asyncio.sleep(self.interval)
