"""Client minimal pour l'API v2 de Tautulli + helpers d'affichage."""
import logging
from urllib.parse import quote

import httpx

log = logging.getLogger("hub.tautulli")


# httpx écrit chaque adresse appelée dans le journal, clé API comprise : on le fait taire.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class TautulliError(RuntimeError):
    """Erreur affichable : ne contient jamais l'adresse appelée ni la clé API."""


class Tautulli:
    def __init__(self, key: str, name: str, url: str, apikey: str, verify: bool = True):
        self.key = key            # identifiant interne : "nas" ou "seedbox"
        self.name = name          # nom affiché
        self.apikey = apikey
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/"), timeout=25, verify=verify, follow_redirects=True
        )

    def _safe(self, text) -> str:
        return str(text).replace(self.apikey, "•••") if self.apikey else str(text)

    async def _get(self, params: dict, **kw) -> httpx.Response:
        """Appelle l'API. « from None » : l'erreur d'origine contient l'adresse complète, clé comprise."""
        try:
            r = await self.client.get("/api/v2", params={"apikey": self.apikey, **params}, **kw)
        except httpx.TimeoutException:
            raise TautulliError("pas de réponse (délai dépassé)") from None
        except httpx.HTTPError as e:
            raise TautulliError(f"connexion impossible ({type(e).__name__})") from None
        except Exception as e:  # noqa: BLE001 - adresse mal écrite, par exemple
            raise TautulliError(f"adresse incorrecte ({type(e).__name__})") from None
        if r.status_code >= 400:
            raise TautulliError(f"Tautulli a répondu par une erreur {r.status_code}")
        return r

    async def call(self, cmd: str, _timeout: float | None = None, **params):
        params = {k: v for k, v in params.items() if v is not None}
        kw = {"timeout": _timeout} if _timeout else {}
        r = await self._get({"cmd": cmd, **params}, **kw)
        try:
            resp = r.json().get("response") or {}
        except (ValueError, AttributeError):
            raise TautulliError("réponse illisible : est-ce bien l'adresse de Tautulli ?") from None
        if resp.get("result") != "success":
            raise TautulliError(self._safe(resp.get("message") or f"échec de {cmd}"))
        return resp.get("data")

    async def image(self, img: str, width: int = 150, height: int = 225):
        r = await self._get({"cmd": "pms_image_proxy", "img": img,
                             "width": width, "height": height, "fallback": "poster"})
        return r.content, r.headers.get("content-type", "image/jpeg")

    async def close(self):
        await self.client.aclose()


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def display_title(it: dict) -> str:
    mt = it.get("media_type")
    if mt == "episode":
        s, e = _int(it.get("parent_media_index")), _int(it.get("media_index"))
        code = f"S{s:02d}E{e:02d}" if s is not None and e is not None else ""
        parts = [it.get("grandparent_title"), code, it.get("title")]
        return " — ".join(p for p in parts if p)
    if mt == "season":
        return " — ".join(p for p in [it.get("parent_title"), it.get("title")] if p)
    if mt == "movie" and it.get("year"):
        return f"{it.get('title')} ({it.get('year')})"
    return it.get("full_title") or it.get("title") or "?"


def poster_of(it: dict) -> str | None:
    if it.get("media_type") == "episode":
        return it.get("grandparent_thumb") or it.get("parent_thumb") or it.get("thumb")
    return it.get("thumb") or it.get("parent_thumb") or it.get("grandparent_thumb")


def img_url(server_key: str, thumb: str | None) -> str | None:
    return f"img/{server_key}?img={quote(thumb, safe='')}" if thumb else None
