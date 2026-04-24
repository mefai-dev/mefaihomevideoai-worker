# Security policy

## Reporting a vulnerability

Please do **not** open a public GitHub issue for suspected vulnerabilities.

Instead, report privately through GitHub's built-in advisory flow:

1. Go to https://github.com/mefai-dev/mefaihomevideoai-worker/security/advisories/new
2. Describe the issue, the affected file / module, and a minimal reproduction.
3. We will acknowledge receipt within 5 business days and aim to ship a
   fix or mitigation within 30 days, depending on severity.

Please include:

- The version / commit SHA you tested against.
- Steps to reproduce, including any required inputs and configuration.
- Impact assessment (what an attacker gains).
- Any suggested mitigation, if you have one.

## Scope

In scope:

- Anything in this repository (`src/`, `infra/`, `setup/`, `workflows/`).
- The daemon's behaviour on a default `.env.example`-derived configuration.
- Any path where a malicious VPS payload, a hostile input image URL, or
  a compromised ComfyUI response could lead to unintended code execution,
  credential disclosure, or escape of the intended trust boundary.

Out of scope:

- Issues that require physical access to the home GPU / worker machine.
- Issues that require an attacker to already hold the operator's
  `MEFAI_WORKER_WORKER_TOKEN` or a shell on the host.
- DoS caused by feeding the worker an intentionally enormous legitimate
  queue of jobs — that is a capacity-planning question for the cloud
  side, not an authentication bypass.
- Prompt injection inside the image model itself — a separate moderator
  runs upstream in production and is out of scope for this showcase.
- Issues in third-party model weights, ComfyUI itself, or upstream
  Docker base images (report those to their respective maintainers).

## Coordinated disclosure

We prefer coordinated disclosure. If you plan to publish a write-up or CVE,
please give us the opportunity to ship a fix first. We are happy to credit
researchers in the release notes of the patched version.

## Hall of fame

Names of researchers who responsibly disclosed accepted reports will be
listed in the release notes of the fix commit.
