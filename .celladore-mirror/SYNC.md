# Synchronize Baton preview source

This repository is a derived public distribution repository, not the source of
truth. The canonical source and version are pinned in [provenance.json](provenance.json).
The immutable approved release tag, exact commit and provider tree identify
the currently mirrored source. The root installation manifest, all provider
source files and proprietary LICENSE are copied without modification.
The four files in this reserved directory are repository-local management metadata.

## Verify or prepare an update

Use Python 3.10+ and Git in a clean checkout. The script only reads published
canonical Baton release tags; it never follows mutable main, pushes, creates
a branch, tags a release, publishes assets, or merges a PR. It fetches into a
disposable directory with no Git credential helper. A published release is
required (including an explicitly approved prerelease). No credentials are
requested or written.

    python .celladore-mirror/sync.py

This verifies the pinned public release, exact commit and tree, license,
manifest identity and version, and exact tracked source inventory. Any
untracked or uncommitted change, missing/repointed tag, changed license or
committed source drift stops the check. Do not overwrite drift blindly.

For a separately approved new canonical release, take its exact tag, full
commit SHA, this repository's provider subtree SHA and manifest version.
Confirm the release is intended for this host; obtain the tree SHA and
manifest from that exact canonical commit (read-only). Do not use the
repository HEAD/main or unrelated releases. For this repository the subtree
is plugins/baton/providers/obsidian.

Use the explicit values below, not the placeholders literally:

    python .celladore-mirror/sync.py --tag <approved-baton-release-tag> --commit <40-hex-commit> --tree <40-hex-provider-tree> --version <manifest-version> --output ../baton-mirror-update.patch

The helper verifies the public release, exact tag-to-commit resolution,
subtree SHA, regular tracked file inventory, expected host manifest/version
and unchanged license. It generates a deterministic binary Git patch outside
the repository. The patch updates only provider sources and the provenance
pointer. A same-tree release (e.g. unrelated repository documentation) creates
no patch; changed provider content requires a newer manifest version.
License changes require separate owner approval.

## Review, validate and submit a draft PR

Inspect the patch, then use a new local branch in this derived repository:

    git switch -c review/approved-baton-mirror-update
    git apply --check --index ../baton-mirror-update.patch
    git apply --index ../baton-mirror-update.patch
    git diff --cached --stat
    git diff --cached -- .celladore-mirror/provenance.json

Review the actual changed source and binary assets. Run the deterministic tests:

    python -B .celladore-mirror/test_sync.py

Use pinned Node 24 and `npm ci --ignore-scripts`, then `npm test` (compiled
entrypoint and offline workflow tests). Review `dist/package` and its hashes.
A subsequent separately approved GitHub prerelease must attach matching
`main.js`, `manifest.json` and `styles.css` individually. The current build is an
offline desktop preview, not connected or community-directory approved.

Commit only after review, then rerun the pinned-source check on the clean
branch and push a draft PR to this derived repository using existing scoped
repository permissions. If the operator cannot create a PR, retain the
review patch for an authorized maintainer. Do not expand CI permissions or
introduce a broad PAT. No periodic workflow or automated release is configured.

A reviewed PR does not authorize a release, publisher submission, marketplace
approval, connection/identity changes, or a customer-facing connected claim.
After a separate owner-approved release, verify the exact source, build and
installation artifacts appropriate to this host. Never change the canonical
repository through this synchronization path.
