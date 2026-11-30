# Polyglot C1 Daily — Environment Variables Reference

This document catalogs all environment variables used by the backend learning engine, GitHub Actions scheduled runner, and React frontend.

---

## 1. Secrets Hierarchy & Security Rules

> [!CAUTION]
> **Privileged Credentials Rule**: `SUPABASE_SERVICE_ROLE_KEY`, `RESEND_API_KEY`, and `SMTP_PASSWORD` must NEVER be placed in client-side code, committed to Git, or exposed in public repositories. They are restricted exclusively to GitHub Actions Secrets and secure server environments.

> [!NOTE]
> Variables prefixed with `VITE_` are bundled into the public frontend single-page application and are readable by browser users. Only safe, public keys (such as `VITE_SUPABASE_ANON_KEY`) should carry this prefix.

---

## 2. Backend & Automation Variables (GitHub Actions / Server)

| Variable Name | Required | Default Value | Description | Sensitivity |
| :--- | :--- | :--- | :--- | :--- |
| `SUPABASE_URL` | Optional for offline tests; Required for Supabase persistence | `""` | Base URL of your Supabase project (e.g. `https://xyz.supabase.co`). | Low |
| `SUPABASE_SERVICE_ROLE_KEY` | Required for server DB writes & `user_roles` admin checks | `""` | Privileged service role secret key. Bypasses RLS for server scripts and authoritative `user_roles` lookups. | **CRITICAL** |
| `SUPABASE_JWT_SECRET` | Required for local HS256 Supabase JWT verification | `""` | Legacy HMAC-SHA256 JWT secret from Supabase Project Settings → API. | **CRITICAL** |
| `SUPABASE_JWT_ISSUER` | Optional (derived from `SUPABASE_URL`) | `<SUPABASE_URL>/auth/v1` | Expected Supabase Auth `iss` claim for admin JWT verification. | Low |
| `SUPABASE_JWT_AUDIENCE` | Optional | `"authenticated"` | Expected JWT `aud` claim for authenticated users. | Low |
| `ADMIN_API_TOKEN` | Optional (automation only) | `""` | Optional static bearer secret for headless automation; never expose to frontend clients. | **HIGH** |
| `CONTENT_API_ALLOWED_ORIGINS` | Required for browser Admin UI across origins | `""` | Comma-separated explicit origin allowlist for `engine/api/http_server.py` (wildcards rejected). | Low |
| `GEMINI_API_KEY` | Optional (falls back cleanly) | `""` | Google Gemini API key (`ai.google.dev`). | **HIGH** |
| `GEMINI_MODEL` | Optional | `"gemini-1.5-flash"` | Target Gemini model ID (also strips optional `models/` prefix). | Low |
| `GROQ_API_KEY` | Optional (falls back cleanly) | `""` | Groq Cloud API key for fast inference fallback. | **HIGH** |
| `GROQ_MODEL` | Optional | `"llama-3.3-70b-versatile"` | Target Groq chat-completions model ID. | Low |
| `DEEPSEEK_API_KEY` | Optional (falls back cleanly) | `""` | DeepSeek API key for tertiary LLM fallback. | **HIGH** |
| `DEEPSEEK_MODEL` | Optional | `"deepseek-chat"` | Target DeepSeek model ID. | Low |
| `GEMINI_DAILY_TOKEN_BUDGET` | Optional | `250000` | Daily UTC token budget for Gemini (`0` blocks all calls; `"unlimited"` requires `AI_ALLOW_UNLIMITED_BUDGET=true`). | Low |
| `GROQ_DAILY_TOKEN_BUDGET` | Optional | `250000` | Daily UTC token budget for Groq (`0` blocks all calls). | Low |
| `DEEPSEEK_DAILY_TOKEN_BUDGET` | Optional | `250000` | Daily UTC token budget for DeepSeek (`0` blocks all calls). | Low |
| `AI_GLOBAL_DAILY_TOKEN_BUDGET` | Optional | `500000` | Combined daily UTC token ceiling across all AI providers. | Low |
| `AI_MAX_REQUESTS_PER_DAY` | Optional | `500` | Default per-provider UTC daily request limit (overridable via `<PROVIDER>_MAX_REQUESTS_PER_DAY`). | Low |
| `AI_MAX_TOKENS_PER_REQUEST` | Optional | `1024` | Max tokens reserved/requested per single generation call. | Low |
| `AI_ALLOW_UNLIMITED_BUDGET` | Optional | `"false"` | Explicit opt-in required if any budget variable is set to `"unlimited"`. | Low |
| `AI_ALLOW_FALLBACK_ON_BUDGET_EXHAUSTED` | Optional | `"false"` | Set `"true"` only to allow deterministic fallback when global quota is exhausted. | Low |
| `AI_QUALITY_EVALUATOR_ENABLED` | Optional | `"false"` | Enables the separate optional Phase 4 subjective AI quality evaluator (never overrides hard failures). | Low |
| `AI_EVALUATOR_PROVIDER` | Optional | `""` | Separate provider (`gemini`, `groq`, or `deepseek`) for optional AI evaluation; defaults to first configured provider. | Low |
| `AI_EVALUATOR_MODEL` | Optional | `""` | Optional separate model identifier for AI quality evaluation. | Low |
| `AI_EVALUATOR_TIMEOUT_SECONDS` | Optional | `8.0` | Timeout in seconds (`0.1`–`60.0`) for each AI evaluation call. | Low |
| `AI_EVALUATOR_MAX_RETRIES` | Optional | `1` | Bounded retry count (`0`–`3`) for optional AI evaluation. | Low |
| `AI_EVALUATOR_MAX_TOKENS` | Optional | `512` | Max output tokens (`64`–`2048`) for optional AI evaluation. | Low |
| `RESEND_API_KEY` | Optional (if using Resend) | `""` | API key from Resend dashboard (`re_...`). | **HIGH** |
| `EMAIL_PROVIDER` | No | `"resend"` | Selected email delivery adapter: `"resend"`, `"smtp"`, or `"mock"`. | Low |
| `EMAIL_FROM_ADDRESS` | No | `"Polyglot C1 Daily <onboarding@resend.dev>"` | Verified sender email address header. | Low |
| `RECIPIENT_EMAIL` | No | `"learner@polyglot.dev"` | Default learner destination email address for daily digest emails. | Medium |
| `POLYGLOT_USER_ID` | No | `"default_learner"` | Learner ID identifier for batch operations. | Low |
| `POLYGLOT_SCHEDULE_TIMEZONE` | No | `"Asia/Kolkata"` | Learner's local timezone for date calculations. | Low |
| `SMTP_HOST` | If `EMAIL_PROVIDER=smtp` | `"smtp.gmail.com"` | Transactional SMTP server hostname. | Low |
| `SMTP_PORT` | If `EMAIL_PROVIDER=smtp` | `587` | Transactional SMTP port (usually 587 for STARTTLS). | Low |
| `SMTP_USERNAME` | If `EMAIL_PROVIDER=smtp` | `""` | SMTP authentication username / sender email. | Medium |
| `SMTP_PASSWORD` | If `EMAIL_PROVIDER=smtp` | `""` | SMTP app password or credential. | **HIGH** |

---

## 3. Frontend Variables (Cloudflare Pages / Vite)

| Variable Name | Required | Default Value | Description |
| :--- | :--- | :--- | :--- |
| `VITE_SUPABASE_URL` | No (runs offline if unset) | `""` | Public Supabase project URL for browser client connections. |
| `VITE_SUPABASE_ANON_KEY` | No (runs offline if unset) | `""` | Public anonymous key for querying public content and learner data under RLS. |

---

## 4. Local Development Template (`.env.example`)

To configure local testing, copy the following into a `.env` file (do NOT commit `.env` to version control):

```bash
# Supabase Configuration
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_ROLE_KEY=eyJhbGciOi...
SUPABASE_JWT_SECRET=your-supabase-jwt-secret

# AI Providers & Centralized Model Overrides (Optional; deterministic fallback runs if keys omitted)
GEMINI_API_KEY=
GEMINI_MODEL=gemini-1.5-flash
GROQ_API_KEY=
GROQ_MODEL=llama-3.3-70b-versatile
DEEPSEEK_API_KEY=
DEEPSEEK_MODEL=deepseek-chat

# HTTP API CORS Allowlist
CONTENT_API_ALLOWED_ORIGINS=http://localhost:5173

# Transactional Email (Resend)
EMAIL_PROVIDER=resend
RESEND_API_KEY=re_1234567890abcdef
EMAIL_FROM_ADDRESS=Polyglot C1 Daily <onboarding@resend.dev>
RECIPIENT_EMAIL=your-email@example.com

# Schedule & Timezone
POLYGLOT_USER_ID=default_learner
POLYGLOT_SCHEDULE_TIMEZONE=Asia/Kolkata

# Frontend (Public)
VITE_SUPABASE_URL=https://your-project.supabase.co
VITE_SUPABASE_ANON_KEY=eyJhbGciOi...
```
