# Backend deployment

This directory is the Python service deployed by the repository's `render.yaml` Blueprint. It runs the Telegram polling bot, the `aiohttp` JSON API, and serves the Mini App at `/miniapp/` from the same HTTPS origin.

## Deploy on Render

1. In Render, create a new **Blueprint** and select `videpavelcoder/videpavelcoder.github.io` on branch `main`.
2. Review the paid web-service plan and the 1 GB persistent disk. SQLite data must be on the disk at `/var/data/salon.db`; Render's normal filesystem is ephemeral.
3. Enter `BOT_TOKEN` and `ADMIN_IDS` (your Telegram admin ID) in Render's private environment setup. Never put either value in this repository. The bot derives its Mini App launch URL from Render's `RENDER_EXTERNAL_URL` automatically.
4. Wait for `/api/health` to pass. The service URL plus `/miniapp/` is the same-origin Mini App URL for BotFather; it serves both the interface and API.

The GitHub Pages copy at `https://videpavelcoder.github.io/miniapp/` is static. To use that copy instead, set `miniapp/assets/config.js`'s `MINIAPP_API_BASE_URL` to the deployed service origin. The Blueprint allows that GitHub Pages origin through CORS. The older `salon.db` is deliberately not included; the first deploy seeds a clean database. Existing booking data requires a separate private migration.

Render persistent disks are available on paid services and billed separately from compute. Review current Render pricing before confirming service creation.

