<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-fond-sombre.svg">
    <img src="docs/logo-fond-clair.svg" alt="Duo for Tautulli" width="420">
  </picture>
</p>

<p align="center">
  <b>English</b> · <a href="README.fr.md">Français</a>
</p>

# Duo for Tautulli

One dashboard for two Plex servers, each monitored by its own Tautulli. Duo only reads their APIs: both Tautulli keep running exactly as before.

> Duo for Tautulli is an **independent project, not affiliated with the Tautulli team**.

<p align="center">
  <img src="docs/demo.gif" alt="Duo for Tautulli demo" width="800">
</p>

## Why

If you run Plex in two places (say a NAS at home and a seedbox), you end up with two Tautulli and two of everything: two "now playing" pages, two histories, two sets of stats. Duo puts them side by side in one page, with a badge showing which server each item comes from.

**Keeps Tautulli in place.** Duo works on top of the two Tautulli you already have: nothing to replace or migrate, and years of watch history from both servers show up together right away. Your two Tautulli keep working exactly as before (notifications, newsletters, integrations such as Home Assistant), and Duo adds one small container, with no database to run.

Want to replace Tautulli altogether, or run Jellyfin, Emby or more than two servers? [Tracearr](https://github.com/connorgallopo/tracearr) and similar tools are great all-in-one alternatives, and they can import your Tautulli history.

## Features

- **Now playing**: streams from both servers, with transcode details (video, audio, container), progress, end time, local and remote bandwidth, and a warning when a 4K file is being transcoded.
- **Recently added**: both servers in one grid, filterable by server and type, episodes grouped by show.
- **Libraries**: item counts and size per library, what has been watched (by whom, when) and what has never been watched. The inventory refreshes by itself every 6 hours.
- **History**: merged and grouped by day, with search, filters, paging and the technical details of each play.
- **Statistics**: watch time per day and per user, top movies, shows, users and platforms by duration or play count, peak concurrent streams, split between the two servers.
- **Notifications**: one push for each movie or episode added, on the server of your choice or on both, through [ntfy](https://ntfy.sh) (free) or Pushover, in English or French.
- **English / French**: 🌐 button at the top. The browser language is used by default, then your choice is remembered.
- **Light / dark theme**, and a layout that works on a phone.

| Now playing | Recently added |
|---|---|
| ![Now playing](docs/screenshots/now-playing-en.png) | ![Recently added](docs/screenshots/recently-added-en.png) |
| **History** | **Statistics** |
| ![History](docs/screenshots/history-en.png) | ![Statistics](docs/screenshots/statistics-en.png) |

<p align="center">
  <img src="docs/screenshots/iphone-en.png" alt="Duo for Tautulli on an iPhone" width="600">
</p>

<sub>Screenshots use demo data: made-up users and public-domain films.</sub>

## Requirements

- Two Tautulli instances (any recent version), reachable from the machine that runs Duo.
- The API key of each one: Tautulli > Settings > Web Interface > API.
- Docker (for example Container Manager on a Synology NAS).

## Install (Docker)

1. Download [`duo-for-tautulli.zip`](https://github.com/Slapash-do/duo-for-tautulli/releases/latest/download/duo-for-tautulli.zip) (latest release) and unzip it on the machine that will run Duo, for example in the `docker` folder of a Synology NAS.
2. Start it with the included `docker-compose.yml`:

   ```
   docker compose up -d --build
   ```

   On a Synology: Container Manager > Project > Create, pick the folder, and keep the existing `docker-compose.yml`.
3. Open `http://YOUR-MACHINE-IP:8585`. The **Settings** tab opens on first launch.

Everything is set up in the web page: address and API key of each Tautulli, display names, notifications and password. Settings are saved in `data/config.json`, readable only by the container.

### Update

Download the latest [`duo-for-tautulli.zip`](https://github.com/Slapash-do/duo-for-tautulli/releases/latest/download/duo-for-tautulli.zip), replace the `app` folder, `Dockerfile` and `requirements.txt` with the new ones, keep `data` (your settings), then rebuild:

```
docker compose up -d --build
```

The version number is shown at the bottom of the Settings tab. See [CHANGELOG.md](CHANGELOG.md).

## Notifications

1. Install the free **ntfy** app on your phone, tap "+" and subscribe to a topic with a long, unique name (the Settings page can generate one).
2. In Duo's Settings, enter the same topic and tick the server(s) to watch: seedbox, NAS, or both.
3. Save, then click **Test** next to "Notifications" at the top of the page. An empty topic means Duo sends no notifications.

Pushover works too: fill in the app token and user key instead.

## Home Assistant

Duo can serve posters to a Home Assistant card. Tick **Posters readable without password** in Settings: only poster images become public, everything else stays behind the password. This option is off by default.

## Security

- Set a password in Settings. Without one, anyone on your network can open Duo.
- Do not expose port 8585 to the internet. For remote access, use a VPN.
- Only the health check and the icons are public. API keys are never sent back to the page, and a key is only ever sent to the address it was entered for.
- A foreign web page cannot change your settings.
- Never share the `data` folder or old container logs: they may contain your API keys.

## License

[MIT](LICENSE)

Tautulli and Plex are trademarks of their respective owners. Duo for Tautulli uses their public APIs and is not endorsed by them.
