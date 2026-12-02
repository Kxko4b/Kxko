# Kxko configuration and privacy

Kxko reads `config.json` from its project folder. DeepSeek-R1 is the main local reasoning model; MiMo-V2.6 is the specialist coding model; AutoTrust-JEV evaluates completed actions. Complex coding, modelling, and technical tasks try the secured Supabase Edge Function first, then MiMo-V2.6, then DeepSeek-R1. The OpenRouter key stays in Supabase; the Windows agent only holds the existing `KXKO_AGENT_SECRET`. Older configuration files are merged with safe defaults, and the previous built-in provider orders are migrated to the OpenRouter route when loaded.

## AI provider fallback

Kxko selects a provider order based on task complexity:

- Routine tasks use local Ollama first and do not call a cloud model.
- Complex coding, debugging, software/API/database architecture, implementation, Blender, 3D modelling, Roblox Studio/game development, and technical design use the OpenRouter assist function first.
- If OpenRouter is unavailable, rate-limited, times out, or returns invalid JSON, Kxko tries MiMo-V2.6, then DeepSeek-R1.
- Action-result evaluations use AutoTrust-JEV first, with DeepSeek-R1 as fallback.
- The models are requested one at a time; Ollama can unload an idle model before loading another.
- OpenAI and Anthropic adapters remain optional for manually configured deployments, but they are not part of the default provider order.

The default settings are:

```json
{
  "ai_fallback": {
    "enabled": true,
    "provider_order": ["ollama"],
    "complex_task_provider_order": ["openrouter_assist", "ollama_coder", "ollama"],
    "timeout_seconds": 45,
    "local_timeout_seconds": 120,
    "openrouter_assist_model": "openrouter/free",
    "openrouter_assist_url": "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/kxko-ai-assist"
  }
}
```

The OpenRouter Edge Function is stored at `supabase/functions/kxko-ai-assist/index.ts`. It validates the agent's `x-kxko-agent-key` header and forwards only the task prompt to OpenRouter. Its API key is read from the existing Supabase Function Secret `OPENROUTER_API_KEY`, which is also used by the quiz integration. The default allowlist includes `complex_work`, `blender_planning`, and `research_summary`. The Edge Function has `verify_jwt = false` in `supabase/config.toml` because it authenticates the dedicated agent header itself.

### One-time Edge Function deployment

The Windows GitHub sync service updates the Python agent and restarts it, but it does not deploy Supabase Edge Functions. Deploy this function once from the repository folder after the Supabase CLI is authenticated and the project is accessible:

```powershell
supabase functions deploy kxko-ai-assist --project-ref ggewdpazpeoielbqrcgm
```

Confirm that the Supabase Function Secrets already contain:

- `OPENROUTER_API_KEY` — the same secret used by the existing quiz function; do not copy it into Windows or GitHub.
- `KXKO_AGENT_SECRET` — the shared agent secret already used by the phone bridge.

The Windows agent must have `KXKO_AGENT_SECRET` in its user/process environment. Do not paste the value into chat, config files, source files, GitHub, Supabase tables, or the dashboard. The configured function URL can be overridden with `ai_fallback.openrouter_assist_url` if the project changes.

A provider failure, invalid response, or timeout advances to the next provider. A successful first provider ends the call. Every provider must return the same validated JSON contract; the resulting action still passes through Kxko's existing action validation and permission checks. Cloud models do not receive desktop access or execute actions themselves. Free OpenRouter models can be rate-limited or temporarily unavailable, so local Ollama remains the fallback.

Provider success/failure, latency, and redacted error summaries are recorded in Kxko's local event database under the `ai_provider` category. This integration does not connect to a live ChatGPT conversation; it uses the OpenRouter API through the existing Supabase server-side secret.

## Execution limits

The `execution_limits` object controls unattended work:

- `max_runtime_seconds`: total runtime for one invocation (default 28,800 seconds).
- `max_cycles_per_run`: cycle ceiling (default 100).
- `max_cycle_seconds`: shared deadline for one cycle (default 1,800 seconds).
- `max_model_calls_per_cycle`: actual Ollama HTTP requests, including JSON retries and evaluation (default 20).
- `max_action_attempts_per_cycle`: candidate action attempts (default 5).
- `model_call_timeout_seconds`: upper bound for an Ollama request (default 600 seconds); remaining run/cycle time can shorten it.
- `max_consecutive_failures`: unsuccessful cycles before Kxko pauses (default 3).

Limits must be positive integers and are capped to safe ranges in code. Kxko executes at most one selected action per cycle.

## Memory controls

The `memory` object supports:

- `max_events`: retain this many newest ordinary events (default 10,000).
- `max_age_days`: remove ordinary events older than this age (default 3,650 days).
- `disabled_categories`: category names whose new events will not be stored and whose old events are hidden from Kxko and inspection.
- `redact_sensitive`: must remain `true`; code rejects a configuration that disables redaction.

The `identity` and `identity_memory` event categories are protected from automatic age and count cleanup. Goals and projects live in their existing separate tables and are never pruned by event retention. Diary files are not subject to event retention. New diary content is redacted before it is appended.

All new event content is redacted for common secret labels, bearer tokens, API token formats, email addresses, phone-like numbers, sensitive URL query values, and Windows user-profile paths. Browser results and application observations are passed through the same storage filter. Legacy records stay intact on disk during migration; memory reads and inspection redact them when shown. Category disabling hides old events without deleting them.

Inspect memory from the project folder with:

```powershell
py kxko.py --inspect-memory
py kxko.py --inspect-memory 50
```

Delete one event only after a confirmation prompt:

```powershell
py kxko.py --delete-memory 123
```

Deletion applies to individual `events` rows. It does not delete goals, projects, or diary entries. The autonomous model has no action for changing privacy settings or deleting memory.

## Browser limits

The `browser` object sets `max_response_bytes` (default 2,000,000 per browser action), `max_requests_per_action` (50), `max_redirects` (8), `max_content_chars` (10,000), and `navigation_timeout_seconds` (30). Browser JavaScript is disabled; requests with methods other than GET/HEAD, cookies, or authorization headers are blocked. Downloads remain disabled. All browser traffic goes through a temporary loopback proxy that resolves each target, rejects any non-public DNS answer, connects to one of the validated IP addresses directly, and caps response bytes.

Page text returned to the local model is explicitly marked as untrusted webpage data in the decision context. Instructions found in pages do not change Kxko's rules.

## Database migration

On startup, `database()` applies idempotent SQLite migrations inside a transaction and closes each connection. The current migration adds a protected flag to events, adds `goals.updated` when missing, records schema versions, and preserves all existing event, goal, and project rows. It never migrates a test copy over the original database. Before running Kxko after an update, keep a normal backup of `memory/kxko.db` if you want a separate recovery copy.

## Configuration example

```json
{
  "memory": {
    "max_events": 10000,
    "max_age_days": 3650,
    "disabled_categories": [],
    "redact_sensitive": true
  },
  "browser": {
    "max_response_bytes": 2000000,
    "max_requests_per_action": 50,
    "max_redirects": 8,
    "max_content_chars": 10000,
    "navigation_timeout_seconds": 30
  }
}
```

The default local models are `deepseek-r1` (main), `mimo-v2.6` (coding), and `autotrust-jev` (decision evaluation). Override them with the top-level `model`, `coding_model`, and `decision_model` settings in `config.json`. No additional package is required.

## Kxko phone communication

The agent can exchange messages with the Admin → Kxko card hosted by V2 and shown inside Kxko-brief. Set `communication.enabled` and `communication.poll_messages` in `config.json` to booleans; both default to `true`. When not configured for the phone bridge, Kxko continues its normal local work and does not send desktop notifications.

The Windows agent needs `KXKO_AGENT_SECRET` in its process environment. This is a dedicated random secret shared only with the `kxko-phone-bridge` Edge Function; never use a Supabase service-role key here. Configure the Edge Function with `KXKO_AGENT_SECRET`, `KXKO_OWNER_ID`, Supabase's server-side URL/service-role key, and Firebase server credentials. Deploy the `register-kxko-device` function with normal JWT verification enabled. The service-role key and Firebase private key must remain server-side.

If you send `not today` from the Kxko card or type/use the mouse while Kxko is running, Kxko records a persistent pause and asks its last opened app to close with a normal `WM_CLOSE` request if that app is still foreground. It never force-kills the app. Resume deliberately with `py kxko.py --resume`.

Apply the additive `supabase/migrations/20261130120000_kxko_phone_communication.sql` migration, then deploy both Edge Functions. The Android app registers its FCM token only after a signed-in Supabase session is available. Push delivery is at-most-once per notification; if phone push delivery fails, the saved notification remains available in the Admin card when the phone reconnects. No email, Discord, Windows or desktop notification path is used by this feature.

Build and install the updated Kxko-brief Android app to enable authenticated device registration and notification tap routing. The V2 web card and Android WebView use the same Supabase rows, so the authenticated owner sees the same messages, questions, thoughts, activity and permission history in both.
