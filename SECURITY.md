# Security policy

## Deployment scope

Savytskyi Research is designed for one trusted operator. The terminal can read local research data, accept uploads, and queue collector jobs. Keep it on loopback or behind an authenticated private proxy. The [architecture guide](docs/architecture.md#deployment-and-trust-boundary) describes the trust boundary.

## Known dependency limitation

The locked Pillow 13.0.0 is affected by CVE-2026-137940. Integer division or modulo via
`PIL.ImageMath` can crash the process when a signed 32-bit pixel at the minimum integer value
is evaluated with a divisor of −1. This is relevant to workflows that perform those operations
on untrusted signed 32-bit images, including TIFF input. The core Copernicus preview path
validates PNG format and dimensions and checks the RGBA alpha channel without using ImageMath.
A plugin or new workflow that introduces the affected operations needs its own assessment.
See the advisory for affected versions and patch status.
[GitHub security advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)

## Report a vulnerability

If **Report a vulnerability** appears in this repository's GitHub **Security** tab, use it to submit a private report. Otherwise, contact the repository owner privately to arrange a reporting channel before sharing technical details. Keep vulnerability details out of public issues and pull requests. [GitHub private reporting guide](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately)

Include the affected revision, installation method, required access, observed impact, and the smallest reproduction you can provide using a test installation. Redact credentials, account identifiers, private paths and provider data.

The maintainer will review reports against the current default branch, confirm scope and impact, and coordinate a fix and any disclosure with the reporter through the private channel.
