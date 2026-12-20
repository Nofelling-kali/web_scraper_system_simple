# Security Policy

## Supported versions

This repository is a showcase MVP (`0.1.x`). It has no production deployment
and no supported production release line.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting (Security → Advisories →
Report a vulnerability) instead of opening a public issue. Include the
affected file, a minimal reproduction, and the impact.

Never include real cookies, tokens, proxy credentials, private keys, or
personal data in a report.

## Scope and hardening notes

- The demo server binds `127.0.0.1` only and serves synthetic data.
- `UrllibTransport` builds its opener with `ProxyHandler({})`, so the demo
  deliberately ignores environment proxies and cannot accidentally send
  traffic through a developer's local proxy.
- `MockSigner` and the demo HMAC secret exist to exercise the request pipeline;
  they are **not** security controls. Do not reuse the demo secret anywhere.
- No production signing SDK, TLS fingerprint template, anti-detect patch,
  CAPTCHA solver, real proxy, account, session, browser profile, or real-site
  data is included in this repository.
- The optional `PlaywrightChromiumBackend` launches plain headless Chromium
  against the local mock site only. It contains no stealth patches,
  fingerprint spoofing, or CAPTCHA handling; Playwright and its browser
  binaries are installed by the user outside the repository.
- If you extend this MVP with real adapters, keep credentials in a secret
  manager, pin egress deliberately, and do not commit runtime profiles or
  session artifacts.
