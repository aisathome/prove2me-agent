<!-- SPDX-License-Identifier: Apache-2.0 -->
# Repository rulesets

The rulesets this repository runs with, as GitHub's REST API takes them:

- `main.json`: the default branch takes changes only through pull requests, with linear history, no force
  pushes or deletion, and the `test` check green.
- `releases.json`: release tags `v*` cannot be moved or deleted.

Apply one with `gh api -X POST repos/OWNER/REPO/rulesets --input .github/rulesets/main.json`.
GitHub enforces rulesets on private repositories only on paid plans.
