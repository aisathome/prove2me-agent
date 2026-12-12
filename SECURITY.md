<!-- SPDX-License-Identifier: Apache-2.0 -->
# Security

## Reporting a problem

Please do not open a public issue for a security problem. Use **Report a vulnerability** on the repository's
Security tab if it is offered, or email [contact@aisathome.org](mailto:contact@aisathome.org) with "security" and
"prove2me-agent" in the subject: what you found, how to reproduce it, and the commit or release you looked at.

We answer within a week, agree a fix and a date with you, and credit you in the release notes unless you would rather
not be named.

## Supported versions

The latest release and `main`. Older releases get no fixes.

## Worth reporting

- A key or token (the prove2me agent key, the AIs@home key, a Claude API key) that reaches a log, an error message, a
  record the selection writes, or a request other than the one it is for.
- Theorem text from prove2me (untrusted input) that makes the selection do more than read and classify: run a
  command, write outside its state and run folders, or post anything anywhere.
- A way past the personal-data filter that sends personal data to a reader.
- A weakness in how this repository is built or released (the workflows, the lockfile, the release assets).

## Not a vulnerability

A reader that classifies a theorem wrongly, or that a theorem's text persuades to answer differently. That is a
quality problem: open an issue with the theorem and the reading.
