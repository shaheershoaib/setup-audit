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

## What it checks

| Area | Check | Why it matters |
|---|---|---|
| **Skills** | `SKILL.md` frontmatter parses, has `name:` + `description:`, `name` matches the directory | Malformed headers can break discovery on stricter hosts |
| **Agents** | every `~/.claude/agents/*.md` has valid frontmatter | Same silent-load failure |
| **Hooks** | every `command` in `settings.json` resolves to a file that exists and (for `.sh`) is executable | A hook pointing at a moved script fails silently |
| **MCP servers** | every user-scope server in `~/.claude.json` has its entry file on disk | Deleted entry file = server that never handshakes |
| **Plugins + core** | inventories plugins, resolves `~/.claude/CLAUDE.md` and native `@file` imports; reports combined footprint | Catches missing imports, cycles, excessive depth and a missing global instruction file |
| **Drift** | current inventory vs a saved snapshot, listing ADDED / REMOVED | Catches the deletion you didn't mean to make |

## Drift detection

Baseline a setup you know is good:

```bash
python3 audit.py --snapshot
```

Every later run diffs against it:

```
Drift vs snapshot:
  - REMOVED skills: parity-receipt
  + ADDED   agents: bug-auditor
```

Expected after you add or remove something deliberately. Suspicious otherwise — this
is the check that catches a skill directory you nuked by accident three weeks ago.

Re-snapshot after intentional changes; between snapshots, the drift lines are your diff.

## FAIL vs WARN

- **FAIL** — it will not work as intended. The YAML is invalid, the hook script is
  gone, the MCP entry is missing. Fix before relying on it.
- **WARN** — worth a look. Name/directory mismatch, non-executable hook, an inline
  hook command with no script file to verify, a missing optional core file.

## One thing it can't prove

The MCP check is static — it proves the entry file exists, not that the server
actually handshakes. For that:

```bash
claude mcp list
```

Confirm each server reads `✔ Connected`. A server that passes the static check but
fails here has a runtime error: run `node <entry>` directly or check
`claude mcp get <name>`.

## Install as a skill

Drop it into your skills directory and the agent can run it on request ("audit my
setup", "is my Claude config healthy"):

```bash
git clone https://github.com/shaheershoaib/setup-audit ~/.claude/skills/setup-audit
```

`SKILL.md` in this repo is the skill definition. The snapshot is written to
`~/.claude/skills/setup-audit/snapshot.json`, so installing at that path keeps drift
detection working across runs.

## When to run it

- After editing skills, agents, hooks, or MCPs — did anything silently break?
- Before sharing your environment with a teammate — ship a setup that works.
- Periodically, as a config-health pass.

## License

Apache 2.0 — use it freely, including commercially. Keep the `NOTICE` file if you
redistribute it (§4(d)).

## Ordered observations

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

## Can a cold reader derive the pipeline? (`--graph`)

This static pass derives the declared always-loaded control graph from CLAUDE.md
and its native imports: routes, ordered phases and hook bindings in the supported
notation. It excludes conditionally consulted references such as the tool catalog
and does not test model behavior or establish behavioral equivalence. The adherence
pass uses the same import closure when inventorying routes; its transcript counts
show recorded invocations, not complete workflow compliance.

```bash
python3 audit.py --graph           # human summary
python3 graph.py                   # full JSON: nodes, edges, gates, aliases, unresolved
python3 graph.py --router path/to/CLAUDE.md
```

The static, graph and adherence passes share `instructions.py`: paths resolve relative
to the importing file (or home/absolute), up to four import levels. Code examples are
ignored, including multiline code spans; ordinary reference links do not add
always-loaded content. Repeated section headings across imported files are combined. A broken import
fails the check instead of quietly reporting an empty router. Graph JSON includes
`instruction_files` and `scope` to identify the audited files and limits; spine tables
with or without a Core column are accepted.
Run `python3 -m unittest discover -s tests -v` from this checkout to exercise
router imports, configuration failures and ordered sessions in temporary homes.

Three things it catches that the static pass cannot:

- **No spine.** A router that says *which skill for which condition* but never *what
  follows what* is a dispatch table, not a pipeline. Any diagram of it has to invent the
  sequence. On the setup this was built against, that invention produced four fabricated
  nodes before the check existed.
- **Aliases.** The same skill spelled two ways (`brainstorming` and
  `superpowers:brainstorming`) reads as two skills to a cold agent. Found on first run.
- **Named but unreachable.** Skills the router mentions with no edge into them. Reachable
  only by asking for them by name, which is fine for a tool and a defect for a phase.

The router contract it reads is documented at the top of `graph.py`: a small set of
section headings, backticks for skill names, `.py` for hooks. Anything else is prose.

## A diagram checked against the extracted graph (`render.py`)

`graph.py` derives the graph. `render.py` draws it as a swim-lane pipeline - phases as
lanes, nodes coloured by role, the gate layer as a capsule, unrouted nodes on a detached
shelf - and can only draw what `graph.py` found, with exact node names.

```bash
python3 graph.py > graph.json
python3 render.py graph.json --html > pipeline.html
python3 render.py graph.json --prove      # exit 1 on any failure
```

`--prove` checks consistency with the extracted graph, not runtime behavior or
conditional reference coverage. Its five checks are: every router node is
drawn with its exact name; nothing skill-shaped is drawn that the router lacks; the
capsule's gate count equals the router's; every spine phase has a lane; a hook that runs
at a phase is drawn as a hook. On the setup this was built against, the hand-drawn
predecessor carried four nodes the router never declared and went stale twice in one
afternoon. Re-run both scripts after any router change and the diagram follows.

Two extractor fixes landed with this: run-record stage names in backticks (`pr-landed`)
are no longer read as skills, and a bullet that wraps onto an indented continuation line
is parsed as one bullet - the codemod entry route had been invisible for that reason.
