# Autopilot: local rules for this repository

This file belongs to this repository. `bin/vendor-claude-setup` in bonham-ops created it
once and never changes it, so rules here survive every refresh of the vendored policy.
It loads in every session, like `.claude/rules/autopilot.md`.

Where this file conflicts with the autopilot policy (`.claude/rules/autopilot.md` and the
role files in `.claude/autopilot/`), this file wins, except for the hard rules
(**Always**) and the `ap-owner-merge` criteria, which it can only make stricter.

Put each rule under a heading that names the policy section it changes, such as
`## Ticket classes`, `## Steward` or `## Builder, step 2`, and say whether it adds to
that section or replaces part of it. A rule that applies only to one role is still read
by every role, so name the role.

## Shipped files (adds, every role)

Adds to the policy's **Ticket classes** and the builder's **Formerly owner-merge** (**Shipped
files**), which let a change to files we ship for a customer to run merge once the reviewer and QC
pass, but only on a path this file names.

**Shipped to customers** (`deploy/bundle.sh`, and what it packs or builds the shipped images
from):

- `deploy/compose.yaml`, `deploy/compose.gpu.yaml`, `deploy/compose.demo.yaml`;
- `deploy/install.sh`, `deploy/backup.sh`, `deploy/restore.sh`, and `deploy/engine.sh`, which the
  three source;
- `deploy/config/` (the example and demo configuration);
- `deploy/bundle.sh`, `deploy/docker/app.Dockerfile`, `deploy/docker/scorer.Dockerfile` and
  `.dockerignore`.

**Our own hosting or release**, still the owner's:

- `deploy/hosted/`, `site/vercel.json` and `.github/workflows/hosted.yml`;
- `.github/workflows/release.yml` and `deploy/check_release_version.py`.

A path named in neither list counts as hosting.

`deploy/hosted/` reads none of the shipped paths, but keeps two things in step with them by hand:
`deploy/hosted/modal/app.py` repeats the steps of `deploy/docker/scorer.Dockerfile`, and
`deploy/hosted/modal/uv-requirements.txt` follows the uv version in both Dockerfiles. A change to
either Dockerfile that also needs the hosted copy changed is a hosting change too, and waits for the
owner.

The policy's other lines still apply to a shipped path: licence wording, a secret (code that
generates a customer's own secrets at install time is product code, not one), anything a user relies
on being removed, a runtime line in a Dependabot PR (dependabot step 6), or a merge that itself
publishes the bundle or an image.
