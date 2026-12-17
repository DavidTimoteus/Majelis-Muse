# Security Policy

Majelis Muse Studio is a local-first application that stores encrypted
muse.ai session cookies for multiple accounts on the owner's machine.
Treat the `data/` directory as credential material.

## Reporting a vulnerability

Open a private security advisory on GitHub
(Security tab -> Report a vulnerability) or contact the repository owner.
Do not open a public issue with exploit details or real cookies.

## Supported versions

Only the latest release on `main` receives security fixes.

## Hardening defaults

- Studio password lock is required by default (opt-out only via
  `MAJELIS_ALLOW_NO_LOCK=1`).
- Account secrets are AES-256-GCM encrypted with per-account AAD; the key
  can be separated via `MAJELIS_SECRET_KEY` / `MAJELIS_KEY_PATH` and rotated
  via `POST /api/security/rotate-key`.
- Loopback-only Host/Origin guards, CSP, scrypt password hashing with
  login rate limiting.
- See `docs/THREAT-MODEL.md` for scope and residual risks.
