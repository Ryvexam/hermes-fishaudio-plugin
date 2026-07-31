# Security Policy

## Scope

This plugin only ever talks to `https://api.fish.audio` (or an
explicit `api_base` override that you — not an agent — set in
`config.yaml`/env). It does not patch, monkeypatch, or otherwise
modify any Hermes core file.

## Threat model

The primary risk surface for a TTS plugin is a `text_to_speech` tool
call whose arguments are influenced by agent/LLM output (which may
itself be influenced by untrusted content the agent read, e.g. a web
page or an incoming message — classic prompt-injection surface).
Concretely, this plugin defends against:

- **Credential exfiltration/override.** The API key is read only from
  `FISH_AUDIO_API_KEY` / `FISHAUDIO_API_KEY` / `FISH_API_KEY` (env). No
  code path accepts a key from a tool call.
- **Endpoint redirection.** The request target (`api_base`) is read
  only from env/config, never from `**extra`. A tool call cannot point
  requests at an attacker-controlled host.
- **Arbitrary parameter injection.** `**extra` from a tool call is
  matched against an explicit allow-list (see README's Security model
  table) before being merged into the outgoing request body — unknown
  keys are dropped, not forwarded. This is deliberately deny-by-default
  rather than a blocklist of specifically-known-bad keys, so a newly
  invented dangerous parameter doesn't need a code change to stay
  blocked.
- **Secret leakage via error messages.** Any exception raised out of
  this plugin has the API key and the configured voice/reference id
  stripped first (`_redact()`), so a tool-call error surfaced back to
  the agent/user can't leak them.

## What this plugin does NOT protect against

- A malicious/compromised Hermes core or a malicious co-installed
  plugin with equal or greater privilege — this plugin's isolation is
  only as strong as the process it runs in.
- Fish Audio's own account security (rotate your key at
  https://fish.audio/app/api-keys if you suspect it leaked elsewhere).
- Sending genuinely sensitive text through a third-party TTS API —
  that's a data-handling decision for the operator, not something a
  plugin can enforce.

## Reporting a vulnerability

Open an issue at
https://github.com/Ryvexam/hermes-fishaudio-plugin/issues, or for
anything you'd rather not post publicly, contact the maintainer
directly (see the GitHub profile).
