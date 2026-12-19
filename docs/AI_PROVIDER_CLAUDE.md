# Anthropic Claude as an AI provider

Claude is an optional, **paid** provider. Everything in the platform works without it.

## Set up

1. Create an API key in the Anthropic Console (console.anthropic.com → API keys). Billing must be set up there; every request is billed
   by Anthropic.
2. In the app: **Settings → AI Providers → Anthropic Claude**. Paste the key and choose **Save** (later **Update**).
3. Choose **Test connection**. The card then shows the status, the masked key state and the model in use.
4. Optional: route tasks to Claude (per-task provider routing on the same page), or leave it as one of several providers.

To remove the key, choose **Remove**. The key is stored encrypted (Fernet, the same mechanism as the other provider keys), is never
returned by the API, never shown again in the browser, and is redacted from logs and error messages.

## Models

- Default: `claude-opus-5-5`. Suggested: `claude-opus-5-5`, `claude-sonnet-5-5` (cheaper), `claude-haiku-5-5` (cheapest).
- The model list on the card comes live from Anthropic's `/v1/models` endpoint, so new models appear without an update.
- A retired or misspelled model returns a clear "model not found: retired or misspelled" error. Choose another model; the platform
  does not switch models for you.
- For models that support it, requests opt in to Anthropic's server-side refusal fallback. If a different model produced the answer,
  the answer says so.

## Behaviour

- Uses the official `anthropic` Python SDK through the existing provider interface (`ai_providers/anthropic_provider.py`).
- **No silent provider switching.** If Claude is selected and fails, the error is shown; the request is not sent to another provider.
- Errors are reported in plain words: invalid key (401), permission (403), no credit / billing problem, rate limit (429, with the
  retry-after time), request too large, unknown model, timeout, network failure and Anthropic overload or outage (529/5xx).
- **Privacy:** an administrator can turn off hosted providers under **Settings → AI provider → "Allow hosted AI providers"**. Requests
  to Claude (and other hosted providers) are then refused, so page content is never sent outside the instance.

## Verification status

Tested only with mocked HTTP responses (`backend/tests/test_claude.py`). **No live call to Anthropic was made during development**
(no API key was available). Use **Test connection** after adding your key.
