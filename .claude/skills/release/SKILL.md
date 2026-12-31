---
name: release
description: Release a new version of the ONF Light integration so that HACS shows a version number. Sets the version in CHANGELOG.md and manifest.json, runs the tests, commits, pushes, and publishes a GitHub release with that version's changelog as its notes. Use this whenever the user asks to release, publish, ship or tag a version, bump the version, turn "Unreleased" into a version, or write release notes, and when they ask why HACS shows a commit hash instead of a version number, even if they mention only one of these steps.
---

# Release a new version of ONF Light

HACS takes version numbers from GitHub releases. If the newest code has no
release, HACS labels it with a commit hash, and a tag alone does not count. So a
version is only out when three things carry the same number:

- the `## X.Y.Z` heading in `CHANGELOG.md`
- `"version"` in `custom_components/onf_light/manifest.json`
- a published GitHub release named `X.Y.Z`

Work through the steps in order. Each one depends on the one before it.

## How far to go

Committing, pushing and publishing are public, and a published release reaches
everyone who installed the integration through HACS. Do the steps the user's
request covers and stop there:

- "Release 1.3.1" or "ship it" covers everything, up to and including the
  GitHub release.
- "Update the changelog" or "bump the version" covers the file edits only. Make
  them, say that they are not committed, and ask before going further.

When you stop early, say which steps are left.

## 1. Check the starting point

```bash
git status -sb                 # on main, and only changes meant for this release
git fetch origin && git status -sb   # not behind origin/main
gh release list --limit 3      # the last version that was released
```

Run the tests. They need only pytest, not Home Assistant:

```bash
python -m pytest tests -q
```

If pytest is not installed, install it in a virtual environment (`.venv/` is
git-ignored) instead of skipping the tests. Do not release with a failing test:
say what fails and stop.

Two more checks that are cheap now and awkward after a release:

- `strings.json` and `translations/en.json` are kept identical
  (`cmp custom_components/onf_light/strings.json custom_components/onf_light/translations/en.json`).
  A new setting also needs its label in `translations/zh-Hant.json` and a line
  in both `README.md` and `README_zh.md`.
- If the changes were never reviewed, suggest that the user runs `/code-review`
  first. The 1.3.0 review found four bugs before they were released.

## 2. Pick the version

Use the number the user gave. If they gave none, propose one and say why in one
line:

- only fixes: raise the last number (1.3.0 becomes 1.3.1)
- a new setting or feature, or a change users have to act on: raise the middle
  number (1.3.0 becomes 1.4.0)

Write the number without a `v`. The manifest, the changelog and the existing
releases all use the bare form, and HACS shows the release name as it is.

## 3. Update the changelog

If the changes are already listed under `## Unreleased`, rename that heading to
`## X.Y.Z`. Otherwise add a new `## X.Y.Z` section directly under `# Changelog`,
above the previous version, and fill it from what changed since the last release
(`git fetch --tags`, then `git log <last version>..HEAD`).

The changelog is read by people who use the lights, not by developers, and the
same text becomes the release notes in HACS. Follow the existing entries:

```markdown
## 1.3.0

### Bluetooth connection fixes

- **Lights reconnect by themselves after a lost connection.** Home Assistant now tries again every 30 seconds, and you can change this with the new **Reconnect Interval** setting in the device configuration. Before, the wait was up to six times the poll interval.
```

- Start each item with a bold sentence that says what changed for the user, then
  add what it was like before or what they need to do.
- Use plain words. Leave out function names, file names and internal terms.
- Group items under `###` headings.
- Anything users must check or change after updating goes first, in a section
  like `### ⚠️ Please read before updating` (see 1.2.0).
- If the minimum Home Assistant version changed, update `hacs.json` as well and
  say so in the changelog.

## 4. Set the manifest version

Change `"version"` in `custom_components/onf_light/manifest.json` to the same
number.

Files in this repo have Windows line endings, and some are stored that way in
git. Edit the lines you mean to change and leave the rest of the file as it is.
`git diff --stat` should then show 1 or 2 changed lines for the manifest, not
the whole file.

## 5. Commit

Commit on `main`. The maintainer works on `main` and there is no pull request
step. Stage only the files of this release, and use this message:

```
Update changelog for version X.Y.Z and set manifest version to X.Y.Z
```

Do not add a `Co-Authored-By` line. The maintainer has asked for commits
without one.

If the release also contains code changes that are not committed yet, commit
those first with their own message that says what changed, then make the version
commit.

## 6. Push

```bash
git push origin main
```

The release in the next step is cut from a commit on GitHub, so it has to be
there first. Check that GitHub has the commit you are about to release:

```bash
git rev-parse HEAD
git ls-remote origin refs/heads/main    # must show the same hash
```

## 7. Publish the GitHub release

Write the release notes to a file outside the repo, so that it cannot be
committed by accident. The script copies the `## X.Y.Z` section of the changelog
without its heading:

```bash
python .claude/skills/release/scripts/release_notes.py X.Y.Z <temp folder>/release_notes.md
```

Read the file once before publishing. Then create the release from the exact
commit you checked:

```bash
gh release create X.Y.Z --target <full commit hash> --title "X.Y.Z" --notes-file <temp folder>/release_notes.md
```

Publish a release, not only a tag, and not a draft or a pre-release. HACS
ignores tags without a release and does not offer pre-releases by default.

## 8. Check and report

```bash
gh release view X.Y.Z --json tagName,url,isDraft,isPrerelease
git ls-remote --tags origin X.Y.Z      # the tag points at the released commit
```

Then tell the user:

- the release link
- that HACS can take a while to notice it, and that "Update information" in the
  ⋮ menu of ONF Light makes it check sooner
- that their own installation shows the old version, or a commit hash if it was
  installed before the first release, until they update once in HACS

## If something went wrong

- **Wrong or incomplete notes:** fix `CHANGELOG.md`, commit, push, and update the
  release text with `gh release edit X.Y.Z --notes-file <file>`.
- **A bug in a published release:** fix it and release the next number. Do not
  delete a release or move its tag unless the user asks: HACS users may already
  have installed it, and their copy would no longer match the version.
- **`gh` is not signed in or the push is rejected:** stop and tell the user. Do
  not work around it.
