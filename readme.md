# GazaBridge — Free Skills and Education Platform

GazaBridge connects Palestinian learners with volunteers around the world who offer mentorship, courses, live sessions and curated resources. Everything is free: no hidden costs, no premium tier. This repository contains the Django REST API (with real-time chat) and the React frontend.

**Stack:** Django 6 · Django REST Framework · PostgreSQL (Supabase) · Redis · Celery · Django Channels (Daphne) · JWT + Google OAuth · React 19 (Vite) · Tailwind CSS 4

---

## Features

| Area | What it does |
|---|---|
| **Offers and requests** | Volunteers post offers and learners post requests, by category and availability |
| **Courses and live sessions** | Courses and live sections with content, skill levels, languages and offer links |
| **Resources** | A library of curated learning resources by category |
| **Real-time chat** | One-to-one and group chat over WebSockets, with read receipts, group admin roles and user blocking |
| **Notifications** | In-app notifications with email delivery in the background |
| **Accounts** | Registration with email verification, password reset, Google sign-in, user roles |
| **Admin API** | A role-gated API for managing users, posts, courses, live sections and resources |

## Architecture

```
React (Vite) ──REST + JWT──▶ Django REST API ──▶ PostgreSQL (Supabase)
      │                          │
      └──WebSocket──▶ Daphne / Channels ──▶ Redis channel layer
                                 │
                                 ├──▶ Redis  auth tokens (refresh store + blacklist)
                                 ├──▶ Redis  Django cache (paginated list responses)
                                 ├──▶ Redis  rate-limit counters (custom middleware)
                                 └──▶ Redis  Celery broker + results ──▶ Celery worker ──▶ Gmail SMTP
```

Backend apps: `users`, `auth_app`, `forget_password`, `posts`, `courses`, `live_sections`, `resources`, `notifications`, `chat`, `admin_app`.

Design points:

- **Redis-backed auth.** Access tokens last 15 minutes and refresh tokens 7 days. Refresh tokens are one-time use and tracked in Redis by their `jti`. On logout the access token is blacklisted, and every request checks that blacklist. If Redis is unreachable the check fails closed, so the request is rejected rather than allowed.
- **Custom rate limiting.** `GlobalRateLimitMiddleware` (`backend/middleware.py`) validates the Bearer JWT itself (DRF only authenticates inside views) and applies a sliding-window limit in Redis: 100 requests per minute per authenticated user and 20 per minute per anonymous IP. It returns `429` when exceeded and only trusts `X-Forwarded-For` from proxies listed in `RATE_LIMIT_TRUSTED_PROXIES`, so clients cannot spoof their IP. Set `RATE_LIMIT_ENABLED=false` to turn it off; it is also off during `manage.py test`, and its own tests live in `backend/test_rate_limit.py`.
- **Background email.** Verification, password-reset and notification emails run as Celery tasks (`users.tasks.send_verification_email`, the reset-email task in `forget_password`, and `notifications.tasks.send_notification_email`), so API responses do not wait on SMTP.
- **Real-time layer.** `ChatConsumer` (direct messages) and `GroupChatConsumer` (groups) run on Channels with a Redis channel layer. WebSockets are authenticated with the same JWT.
- **Layered code.** Each app separates selectors (reads) from services (writes), with thin views. Responses are cached and paginated.
- **API docs.** OpenAPI schema and Swagger UI come from `drf-spectacular`.

## API

Interactive docs are at `/api/docs/` (schema at `/api/schema/`).

| Prefix | Purpose |
|---|---|
| `auth/` | Login, token refresh, logout, Google sign-in |
| `users/`, `forget-password/` | Registration, email verification, profile, password reset |
| `posts/` | Offers and requests |
| `courses/`, `live-sections/`, `resources/` | Learning content |
| `chat/` | Conversations, groups, blocking, read receipts |
| `notifications/` | In-app notifications |
| `admin/` | Admin APIs (the Django admin itself is at `thisis/admin/`) |

WebSocket endpoints: `ws/chat/<user_id>/` and `ws/chat/group/<group_id>/`.

## Getting started

**Prerequisites:** Python 3.12+, Redis, a PostgreSQL database (a free [Supabase](https://supabase.com) project works), Node.js 18+.

### 1. Backend

```bash
git clone https://github.com/Uzair-Waseem-390/GazaBridge.git
cd GazaBridge/backend

python -m venv venv
# Windows:  venv\Scripts\activate      macOS/Linux:  source venv/bin/activate
pip install -r requirements.txt
```

Create `backend/.env`:

```env
SECRET_KEY=change-me
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
REDIS_URL=redis://localhost:6379

# Database (Supabase connection pooler shown; any PostgreSQL works)
ENGINE=django.db.backends.postgresql
DB_NAME=postgres
DB_USER=postgres.your-project-ref
PASSWORD=your-database-password
HOST=aws-1-ap-northeast-1.pooler.supabase.com
PORT=6543

# URLs and CORS
BACKEND_BASE_URL=http://localhost:8000
FRONTEND_BASE_URL=http://localhost:5173
CORS_ALLOWED_ORIGINS=http://localhost:5173
CSRF_TRUSTED_ORIGINS=http://localhost:5173

# Initial superuser, created by a migration
ADMIN_EMAIL=admin@example.com
ADMIN_PASSWORD=change-me-too

# Email (Gmail SMTP, use an app password)
EMAIL_HOST_USER=your-gmail@gmail.com
EMAIL_HOST_PASSWORD=your-gmail-app-password

# Google OAuth
GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-client-secret
GOOGLE_REDIRECT_URI=http://localhost:5173/auth/google/callback
```

Generate a secret key with `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`. For Gmail, create an app password at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords). For Google sign-in, add the redirect URI above in the Google Cloud console.

**Redis layout.** Workloads are separated by key prefix: `django_cache:*` (API cache), `auth:*` (refresh-token store and access-token blacklist) and `rl:*` (rate-limit counters). Celery and the Channels layer share the broker database. Each group has its own optional DB index, `REDIS_BROKER_DB`, `REDIS_CACHE_DB` and `REDIS_RATE_LIMIT_DB`. They all default to `0` so managed Redis plans limited to one database keep working. On a local Redis you can split them, for example `0`, `1` and `2`.

**Redis.** Start it before the server and the worker, and check it with `redis-cli ping` (expect `PONG`):

```bash
docker run -d --name redis -p 6379:6379 redis:7-alpine     # any OS
# or: sudo apt install redis-server   |   brew install redis   |   WSL 2 on Windows
```

**Run:**

```bash
python manage.py migrate
daphne backend.asgi:application          # HTTP + WebSocket on http://localhost:8000
```

In a second terminal, start the Celery worker (the `solo` pool is already set for Windows):

```bash
cd backend
celery -A backend worker -l info
```

Open `http://localhost:8000/api/docs/` to confirm the API is live.

### 2. Frontend

```bash
cd frontend
npm install
npm run dev                               # http://localhost:5173
```

Create `frontend/.env`:

```env
VITE_API_URL=http://localhost:8000
VITE_WS_URL=ws://localhost:8000
VITE_GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
```

## Tests

The backend has 140+ test cases covering authentication and token handling, chat, users and password reset.

```bash
cd backend
python manage.py test
```

## Project structure

```
GazaBridge/
├── backend/
│   ├── backend/        # settings, asgi, celery, rate-limit middleware
│   ├── auth_app/       # login, refresh rotation, logout blacklist, Google OAuth
│   ├── users/          # users, roles, email verification
│   ├── forget_password/
│   ├── posts/          # offers and requests
│   ├── courses/  live_sections/  resources/
│   ├── chat/           # consumers, routing, conversations, groups, blocks
│   ├── notifications/  admin_app/
│   ├── manage.py
│   └── requirements.txt
└── frontend/           # React + Vite app
```

## Notes

- `.env` files and local Redis dumps (`dump.rdb`) are git-ignored.
- Redis is used for Celery (broker and results), the Django cache, rate-limit counters, auth tokens and the WebSocket channel layer. Keep it running, because auth fails closed without it.
