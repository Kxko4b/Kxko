# Kxko configuration and privacy

Kxko reads `config.json` from its project folder. It uses local Ollama for routine work and prioritizes OpenAI and Anthropic for complex engineering and 3D tasks. Older configuration files are merged with safe defaults when loaded; Kxko does not rewrite them automatically.

## AI provider fallback

Kxko selects a provider order based on task complexity:

- Routine tasks use the configured local-first order: Ollama (qwen2.5:3b), OpenAI, then Anthropic.
- Complex engineering and 3D tasks use the cloud-first order: OpenAI, then Anthropic, then local Ollama.
- Complex-task detection covers coding, debugging, software and API/database architecture, implementation, Blender, 3D modelling, Roblox Studio/game development, and technical design.

A provider failure, invalid response, or timeout advances to the next provider in the selected order. A successful first provider ends the call; Kxko does not pay to run both cloud models on every task. If OpenAI fails, Claude is tried next for complex work; if Claude also fails, local Ollama is the final fallback. Every provider must return the same validated JSON contract; the resulting action still passes through Kxko's existing action validation and permission checks. API providers do not receive desktop access or execute actions themselves.

The fallback defaults are:

```json
{
  "ai_fallback": {
    "enabled": true,
    "provider_order": ["ollama", "openai", "anthropic"],
    "complex_task_provider_order": ["openai", "anthropic", "ollama"],
    "timeout_seconds": 45,
    "local_timeout_seconds": 120,
    "openai_model": "gpt-6.2-sol",
    "anthropic_model": "claude-sonnet-4-6"
  }
}
```

Set API keys only in the Windows user environment, never in config.json, source files, GitHub, Supabase tables, or the dashboard. For example, from PowerShell (replace the placeholder locally; do not paste a real key into chat):

```powershell
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY", "YOUR_KEY", "User")
[Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", "YOUR_KEY", "User")
```

Restart the PowerShell window running sync_service.py after changing environment variables, because the managed agent inherits that process environment. These providers have separate API billing; a ChatGPT subscription does not include OpenAI API usage. Keep API usage disabled by leaving the keys unset, and involve a parent/guardian before setting up any paid API billing.

Provider success/failure, latency, and redacted error summaries are recorded in Kxko's local event database under the ai_provider category. If all providers fail, Kxko raises a clear error and retains its normal safe failure behavior. This integration does not connect to this particular ChatGPT conversation: there is no supported endpoint for an external program to invoke a live ChatGPT chat session. The OpenAI API is the supported independent GPT connection.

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

Kxko still uses its configured local Ollama model. No Codex runtime integration or additional package is required.

## Kxko phone communication

The agent can exchange messages with the Admin → Kxko card hosted by V2 and shown inside Kxko-brief. Set `communication.enabled` and `communication.poll_messages` in `config.json` to booleans; both default to `true`. When not configured for the phone bridge, Kxko continues its normal local work and does not send desktop notifications.

The Windows agent needs `KXKO_AGENT_SECRET` in its process environment. This is a dedicated random secret shared only with the `kxko-phone-bridge` Edge Function; never use a Supabase service-role key here. Configure the Edge Function with `KXKO_AGENT_SECRET`, `KXKO_OWNER_ID`, Supabase's server-side URL/service-role key, and Firebase server credentials. Deploy the `register-kxko-device` function with normal JWT verification enabled. The service-role key and Firebase private key must remain server-side.

If you send `not today` from the Kxko card or type/use the mouse while Kxko is running, Kxko records a persistent pause and asks its last opened app to close with a normal `WM_CLOSE` request if that app is still foreground. It never force-kills the app. Resume deliberately with `py kxko.py --resume`.

Apply the additive `supabase/migrations/20261130120000_kxko_phone_communication.sql` migration, then deploy both Edge Functions. The Android app registers its FCM token only after a signed-in Supabase session is available. Push delivery is at-most-once per notification; if phone push delivery fails, the saved notification remains available in the Admin card when the phone reconnects. No email, Discord, Windows or desktop notification path is used by this feature.

Build and install the updated Kxko-brief Android app to enable authenticated device registration and notification tap routing. The V2 web card and Android WebView use the same Supabase rows, so the authenticated owner sees the same messages, questions, thoughts, activity and permission history in both.
