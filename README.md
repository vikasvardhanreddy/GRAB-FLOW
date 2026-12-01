# GrabFlow

GrabFlow analyzes video links, presents available source qualities, and downloads video or audio with a small FastAPI service and React interface. It uses yt-dlp extractors for YouTube, Instagram Reels, TikTok, X, Facebook, Vimeo, Reddit, and many other supported sites. Site support can change as those services change.

## Requirements

- Python 3.11
- Node.js 20 or later and npm
- `ffmpeg` and `ffprobe` on `PATH`

On macOS use `brew install ffmpeg`; on Windows use `winget install Gyan.FFmpeg`; on Debian/Ubuntu use `sudo apt update && sudo apt install ffmpeg`. The API exits at startup with these instructions if either binary is missing.

## Local setup

```sh
cp backend/.env.example backend/.env
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
npm install
npm --prefix frontend install
npm run dev
```

Open `http://localhost:5173`. The API listens at `http://localhost:8000`; its health endpoint is `/api/health`.

## Configuration

All settings are optional. Copy `backend/.env.example` to `backend/.env`.

| Variable | Purpose | Default |
| --- | --- | --- |
| `MAX_DURATION_SECONDS` | Maximum accepted media duration; must be positive | `21600` (6 hours) |
| `MAX_FILE_SIZE_BYTES` | Maximum download size; must be positive | `1073741824` (1 GiB) |
| `RATE_LIMIT_PER_MINUTE` | Analyze/download requests allowed per client per minute | `30` |
| `COOKIES_FILE` | yt-dlp Netscape-format cookies file | unset |
| `PROXY_URL` | Proxy URL passed to yt-dlp | unset |
| `DOWNLOAD_DIR` | Temporary download location | `/tmp/grabflow` |
| `FRONTEND_ORIGIN` | Allowed browser origin | `http://localhost:5173` |

Update the pinned extractor with `sh scripts/update-ytdlp.sh`, then update the `yt-dlp` pin in `backend/requirements.txt` to the version you verified. Automatic runtime updates are off; update and redeploy through a reviewed dependency change.

## Docker

`docker compose up --build` starts the API and Vite development interface. For production, build the root `Dockerfile`; it serves the built frontend and API on the `PORT` environment variable (Render defaults to 10000), runs as an unprivileged user, and includes a health check. `.dockerignore` keeps local environments, dependency folders, and secret files out of the build context. Downloaded files are removed after a successful browser response; `python -m app.cleanup` can remove stale files left by interrupted processes.

## Deploy to Render

1. Generate a password hash locally with `python3 scripts/hash_password.py` and keep the output private.
2. In Render, create a Blueprint from this GitHub repo. Render will prompt for `GRABFLOW_PASSWORD_HASH`; paste the generated hash there. The login username is `admin`.
3. Deploy the Blueprint. It uses a free Singapore web service and `/api/health` for readiness checks.

The free Render plan is for preview/testing, not production: it can sleep after 15 minutes without requests and its filesystem is temporary. A sleeping service takes about a minute to wake. Downloads are temporary and can be interrupted by restarts. For reliable production use, choose an always-on paid plan and set a spend limit in Render before upgrading.

## Security notes

Local development binds to loopback. Production requires HTTP Basic authentication using `GRABFLOW_USERNAME` and a PBKDF2-SHA256 hash in `GRABFLOW_PASSWORD_HASH`; `/api/health` remains public for service checks. No password is committed to the repo. Download job IDs are random capability tokens for progress, cancellation, and file delivery. The app validates submitted URLs and rejects non-public resolved IP addresses, but a DNS check alone cannot stop DNS rebinding or every redirect performed by third-party extractors. Keep `COOKIES_FILE` outside the project, restrict its file permissions, and never commit it. Real `.env` files, key files, and database files are ignored by Git.

Production responses add CSP and browser security headers; set `APP_ENV=production` behind HTTPS to enable HSTS. Do not add a client-side API key: browser code is public.

## Checks

```sh
npm run build
npm run lint
npm run typecheck
npm --prefix frontend test
cd backend && python -m ruff check app tests && python -m pytest
```

## Troubleshooting

- **ffmpeg missing:** install the platform package above and verify `ffmpeg -version` and `ffprobe -version` work in the same shell that starts the API.
- **Extractor out of date:** run `sh scripts/update-ytdlp.sh`; some sites change frequently.
- **Port in use:** change the API port in `package.json` and Vite proxy in `frontend/vite.config.ts`, or stop the process holding ports 8000/5173.
- **Blocked request or login required:** some sources restrict automated access or require a session. A 403 triggers one retry with a combined source format; if the clip still needs a login, configure `COOKIES_FILE` or `PROXY_URL`. YouTube may require a provider token for some formats; yt-dlp documents this in its [extractor guidance](https://github.com/yt-dlp/yt-dlp/wiki/Extractors). Network timeouts are bounded and can be retried.
- **Quality/container:** the listed formats reflect streams advertised by the source at analysis time. Every video download is delivered as one MP4 with video and audio tracks. GrabFlow copies compatible streams where possible; for sources up to 4K, it converts video to H.264 and audio to AAC for broad playback support. Larger source video keeps its codec to preserve the selected resolution.

## API

- `POST /api/analyze` with `{ "url": "https://…", "wholePlaylist": false }`
- `POST /api/download` with `{ "url": "https://…", "mode": "video", "height": 1080 }` or an audio format (`original`, `mp3`, `wav`, `flac`)
- `GET /api/progress/{jobId}` streams Server-Sent Event status
- `GET /api/file/{jobId}` serves the completed file and removes its temporary copy after the response
- `DELETE /api/download/{jobId}` cancels a job

The service does not write submitted URLs to application logs. Treat a cookies file as sensitive and keep it outside source control.

## License

MIT
