---
name: defuddle-investigation
description: This skill should be used when the user asks to "investigate defuddle", "test defuddle on a site", "file a defuddle issue", "check defuddle output", "run a page through defuddle", or mentions extraction problems with a specific website URL that should work with the yapit TTS pipeline.
---

# Defuddle Investigation

Find why defuddle extracts a page badly, trace the root cause in its source, and draft issues (and, rarely, PRs) for `kepano/defuddle`.

## Investigate

1. `curl -s https://defuddle.md/{url}` is defuddle's latest output; compare it with the live page and with `curl -sL {url}`. WebFetch summarizes, so it cannot show the output.
2. If yapit's output is worse than defuddle.md's, the cause is the extraction path yapit took, not defuddle: the defuddle container logs each extraction as `static:`, `static-bot:`, `playwright:` or `playwright-styled:`, and `docs/document-processing.md` describes the cascade.
3. Read the source in `~/repos/github/kepano/defuddle/src/` after a `git pull`; `{ debug: true }` lists each removal in `result.debug.removals`.
4. Run code that confirms every root-cause claim before it goes in an issue.

**Computed styles:** under linkedom (defuddle.md, yapit's static path) there is no `defaultView`, so only inline styles and class-name patterns mark an element hidden, and an element hidden by a stylesheet survives.
In a real browser the hidden-element and small-image checks read computed styles from the live window.
`scripts/check_hidden.js PAGE.html "<selector>"` reports which of these would catch a given element.

Check whether the behaviour is intentional before calling it a bug: behaviour consistent across all sites, or recorded in a fixture's expected output, is probably by design (#240).

## Draft issues

One issue per problem, each a file `defuddle-issue-{short-name}.md` in the session page's `show/` directory (`session-page` prints it), since the hub serves that directory and not the repo root.
Match our past issues (`gh issue list -R kepano/defuddle --author MaxWolf-01 --state all`):

```markdown
# {Concise title, naming the general pattern rather than the site}

> **Disclaimer:** AI-drafted, verified by me before filing. I answer follow-ups.

{1-2 sentences: the problem, and the version it reproduces on.}

## Example

{URL}

{Minimal HTML snippet}

**Expected:** {output}

**Actual:** {output}

## Root cause

{Brief and verified; the maintainer knows the codebase. Name functions, not line numbers.}

## Fix direction

{Concrete, referencing an existing pattern in the codebase where one fits.}
```

The example carries the weight: leave out counts of occurrences and adjectives about how bad it reads.

## PRs

File the issue first. Add a PR only when the fix follows mechanically from the root cause, works for the next site with the same pattern rather than one domain (#246), conflicts with no other code in `src/` (read all of it that touches the pattern), and kepano, given the issue, would write the same code.

1. Search for PRs already referencing the issue, before building and again right before opening: `gh pr list -R kepano/defuddle --state all --search "<issue number> in:body"`. Contributors pick up new issues within days. Where one exists, bring max a comparison instead of a duplicate.
2. Work in a fresh clone of `https://github.com/kepano/defuddle.git` under `/var/tmp`, its HEAD checked against `gh api repos/kepano/defuddle/commits/main --jq .sha`.
3. defuddle's `AGENTS.md` is the contribution contract: fixtures, failing-before and passing-after, anonymization, security rules.
4. Apply the fix at every call site of the pattern it changes.
5. Have a subagent review the change before it goes up.
6. Push to the fork (`https://github.com/MaxWolf-01/defuddle.git`) and open the PR with the body `Fixes #N`, its commit in upstream's `Area: Imperative summary` form with no trailers. A hook here appends a `Session:` trailer to every `git commit`, amend and `core.hooksPath=/dev/null` included: check `git log -1 --format=%B`, and rewrite the message with `git commit-tree "HEAD^{tree}" -p HEAD~1 -m "<subject>"` and `git update-ref refs/heads/<branch> <sha>`.
