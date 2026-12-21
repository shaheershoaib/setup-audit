---
name: setup-audit
description: >-
  Inspect Claude and Codex pipeline setup, skill frontmatter, bindings,
  pinned files, hooks and observed routing when auditing or maintaining
  the agent environment.
---

# setup-audit

Use Python 3 and either PyYAML or Ruby with Psych. Claude-only installations work
without Codex. The optional Codex checks use a pipeline manifest and
session ledgers when present. A missing global CLAUDE.md prompts a warning
in the static check. The graph and adherence passes require a readable
router and accept `--router PATH` for custom locations.

The static check reads Claude skills (including nested synced skills), agents,
hook commands, MCP paths, and the router import closure. It checks every
skill binding, native skill target and file digest in `~/.codex/pipeline/sources.json` when available. Hook commands
are tokenized with shell quoting preserved. Inline commands may need manual
review. This checks files and configuration only. It cannot prove a hook ran
or an external service accepted a request.

Run `python3 audit.py` for a read-only check. Add `--graph` for the declared
routing graph, `--adherence` for observed events or `--full` for both.
Static failures or a failed child pass return nonzero. Only a deliberate
Claude baseline update may use `--snapshot`. Keep Codex audits read-only.

```bash
python3 ~/.claude/skills/setup-audit/audit.py --full
```

The adherence pass reads structured calls and their matching results from
`~/.claude/projects` and `~/.codex/pipeline/state/sessions` separately.
It excludes marked sidechains, subagent directories and Codex workers
identified by native session metadata. Unmarked worker ledgers may remain.
Use `--entry my-loop,my-board` to add entry skills and `--cli-driven my-cli`
for additional executable names. An observed command counts only when it
appears as a simple invocation. Compound commands, textual mentions and
unrecorded work are outside scope.

Relevant sessions contain a recognized skill, CLI or stage call. The first
rate measures successful skill use in that set. The ordered rate measures
successful entry sessions with a later successful downstream skill call.
Failures, missing results and acknowledged stage skips are shown separately.
The historical warning thresholds of 50% and 25% return nonzero for a host
with relevant observations below the corresponding threshold. Empty cohorts
are shown as counts and do not trigger these thresholds. Treat these as
routing diagnostics. An activation cannot establish workflow compliance.
