# ADR-0002: Provider adapters with encrypted credentials

## Status
Accepted

## Context

The reference project describes a Muse-compatible `/v1/chat/completions` gateway and separately names Gemini as a second opinion. Their APIs and keys are not interchangeable. Secrets must not be exposed in browser storage or API responses.

## Decision

Use a backend OpenAI-compatible adapter for a user-managed Muse gateway and a backend native Gemini REST adapter. Store both credentials as AES-GCM ciphertext; use a separate random local master key; return only enabled/configured state and a masked hint. Do not import cookies, auto-install a gateway, claim it is connected without a live owner-triggered test, or silently fall back between providers.

## Alternatives considered

- **One provider API shape for every seat:** rejected because Gemini's documented API is not OpenAI wire-compatible and model discovery/auth differ.
- **Plaintext JSON/.env or browser localStorage:** rejected because keys are exposed at rest or to page JavaScript.
- **Automatic Muse cookie extraction:** rejected because it expands credential exposure and is out of scope.

## Consequences

- User configures real provider credentials/models after first launch.
- HTTP localhost Muse endpoints are supported; remote provider endpoints require HTTPS.
- AES-GCM key file and database must be backed up/protected together; this is local encryption, not protection from same-user malware.

## Amendment v1.1 (2026-11-30)

- `muse.ai` is Meta's consumer agent and publishes no public chat API (`/api` and `/llms.txt` return 401). The real integration path is an owner-run third-party bridge such as `DaBinBinah/muse-bridge`, which exposes `http://127.0.0.1:18610/v1` and keeps the muse.ai session cookies inside the bridge. See `docs/MUSE-BRIDGE.md`.
- This application stores only the bridge endpoint and its API key. It never imports `hatch_sess`, never automates Muse login, and never claims a live connection before an owner-triggered `Test Connection`.
- Credential blob format is `version-independent: nonce(12 random bytes) || ciphertext||tag`, AES-256-GCM, AAD = `provider_type`, so a Gemini ciphertext cannot be moved into the Muse row. `run.py --rotate-key` re-encrypts all rows under a fresh master key.
- Error redaction first removes the exact credential value, then applies regex rules, then truncates to 400 characters.
