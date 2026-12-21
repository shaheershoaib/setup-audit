#!/usr/bin/env python3
"""Measure observed ordered skill calls and command outcomes in host ledgers."""
import argparse
import json
import os
import shlex
from pathlib import Path
import re
import sys
from collections import Counter, defaultdict
from instructions import InstructionError, load_instructions

HOME = Path.home()
CLAUDE_MD = str(HOME / ".claude" / "CLAUDE.md")

# Backtick-quoted skill names in the routing table are how CLAUDE.md names a route.
ROUTE_IN_MD = re.compile(r"`([a-z][a-z0-9-]{3,}(?::[a-z0-9-]+)?)`")

# An ENTRY skill opens a session; everything else is downstream of one, and the chain
# rate is the share of entered sessions that reached any downstream skill. The default
# is deliberately small and generic: a project's own entry points (its board adapters,
# its loop skills) are PASSED IN with --entry rather than baked in here, the same way
# the risk taxonomy is passed to a planner. A tool that hardcodes one setup's skill
# names is not a tool, it is that setup.
DEFAULT_ENTRY = {"proto-port", "data-migration", "fanout", "receipts:gates", "brainstorming",
                 "superpowers:brainstorming"}
# Historical calls remain visible as usage, but a retired wrapper is neither a
# current entry point nor evidence that a current entry reached a downstream skill.
RETIRED_ENTRY = {"ship"}

# Skills driven by a CLI or a slash command rather than the Skill tool: a zero
# Skill-call count says nothing about them, so counting them as dead is a false alarm.
DEFAULT_CLI_DRIVEN = {"code-review"}

def installed_skills():
    """The ground truth for "is this a skill". Backtick-matching CLAUDE.md alone also
    catches `whoami`, `login` and repo names, and reporting those as dead routes is how a
    report loses its reader."""
    names = set()
    for base in (os.path.join(HOME, ".claude", "skills"),
                 os.path.join(HOME, ".agents", "skills")):
        try:
            names.update(os.listdir(base))
        except OSError:
            pass
    for root, _d, files in os.walk(os.path.join(HOME, ".claude", "plugins")):
        if "SKILL.md" in files:
            names.add(os.path.basename(root))
    return names


def child_ids():
    """Use rollout session metadata solely to exclude Codex worker ledgers."""
    ids = set()
    for path in (HOME / ".codex" / "sessions").rglob("*.jsonl"):
        try:
            with path.open("rb") as fh:
                header = json.loads(fh.readline())
            data = header.get("payload", {})
            if header.get("type") == "session_meta" and "subagent" in (data.get("source") or {}):
                ids.add(data.get("id"))
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return ids


def classify(block, cli_driven):
    args = block.get("input") or {}
    if not isinstance(args, dict):
        return None
    if block.get("name") == "Skill":
        alias = args.get("host_alias") or args.get("skill")
        if isinstance(alias, str) and re.fullmatch(r"[\w:-]+", alias):
            return "skill", "receipts:gates" if alias == "gates" else alias, False
    if block.get("name") != "Bash" or not isinstance(args.get("command"), str):
        return None
    command = args["command"]
    if any(token in command for token in (";", "|", "&", "\n", "$(", chr(96))):
        return None  # no reliable attribution for compound commands
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    while words and (words[0] == "env" or re.match(r"^\w+=", words[0])):
        words.pop(0)
    if words and re.fullmatch(r"python[\d.]*", Path(words[0]).name):
        words.pop(0)
        while words and words[0] in ("-B", "-u"):
            words.pop(0)
    if words and Path(words[0]).name == "runtime.py":
        words.pop(0)
    if not words:
        return None
    tool = Path(words[0]).name
    if tool == "receipts" and len(words) > 1 and words[1] in ("observe", "check"):
        return "cli", "receipts " + words[1], False
    if tool == "fanout.py" or tool in cli_driven:
        return "cli", tool, False
    if tool in ("runlog.py", "runlog") and "stage" in words:
        n = words.index("stage") + 1
        if n < len(words) and re.fullmatch(r"[\w:-]+", words[n]):
            return "stage", words[n], any(w.split("=")[0] == "--skipped" for w in words)
    return None


def observe(path, cli_driven):
    """Match tool results by ID. A later restored result replaces an unknown one."""
    requests, results = {}, {}
    with path.open(encoding="utf-8", errors="replace") as fh:
        for pos, line in enumerate(fh):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("isSidechain") or event.get("agentId"):
                continue
            message = event.get("message")
            blocks = message.get("content") if isinstance(message, dict) else None
            if not isinstance(blocks, list):
                continue
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if event.get("type") == "assistant" and block.get("type") == "tool_use":
                    key = block.get("id")
                    call = classify(block, cli_driven)
                    if call and isinstance(key, str) and key:
                        requests.setdefault(key, (pos, call))
                if event.get("type") == "user" and block.get("type") == "tool_result":
                    key = block.get("tool_use_id")
                    if not isinstance(key, str) or key not in requests:
                        continue
                    meta = block.get("codex_status") or {}
                    if not isinstance(meta, dict) or meta.get("completion_unknown"):
                        continue
                    failed = block.get("is_error") or meta.get("exit_code", 0) != 0
                    results[key] = (pos, "failed" if failed else "ok")
    for key, (start, (kind, name, skipped)) in requests.items():
        stop, status = results.get(key, (start, "missing"))
        if skipped and status == "ok":
            status = "skipped"
        yield start, stop, kind, name, status


def report(host, root, entry, cli_driven, routes, exclude):
    total = relevant = used = entered = ordered = unreadable = 0
    counts = defaultdict(Counter)
    for path in root.rglob("*.jsonl"):
        if path.stem in exclude or "subagents" in path.parts or path.name.startswith("agent-"):
            continue
        total += 1
        try:
            calls = list(observe(path, cli_driven))
        except OSError:
            unreadable += 1
            continue
        if not calls:
            continue
        relevant += 1
        for _, _, kind, name, status in calls:
            counts[kind, name][status] += 1
        skills = [(start, stop, name) for start, stop, kind, name, status in calls
                  if kind == "skill" and status == "ok"]
        used += bool(skills)
        starts = [stop for _, stop, name in skills if name in entry]
        if starts:
            entered += 1
            ordered += any(start > min(starts) and name not in entry | RETIRED_ENTRY
                           for start, _, name in skills)
    print(f"{host}: sessions={total} relevant={relevant} unreadable={unreadable}")
    print(f"  successful skill {used}/{relevant}, ordered {ordered}/{entered}")
    for (kind, name), c in sorted(counts.items()):
        print(f"  {kind} {name} ok={c['ok']} failed={c['failed']} missing={c['missing']} skipped={c['skipped']}")
    unseen = sorted(r for r in routes if not counts["skill", r]["ok"])
    if unseen and relevant:
        print("  no successful invocation observed: " + ", ".join(unseen))
    return bool(unreadable or (relevant and used * 2 < relevant)
                or (entered and ordered * 4 < entered))


def routed_skills(router, cli_driven):
    try:
        md = load_instructions(router).text
    except InstructionError as exc:
        raise SystemExit(f"invalid router instructions: {exc}") from exc
    installed = installed_skills()
    names = {n for n in ROUTE_IN_MD.findall(md)
             if "." not in n
             and n not in cli_driven
             and (n in installed or n.split(":")[-1] in installed)}
    return sorted(names)


def parse_args(argv):
    ap = argparse.ArgumentParser(description="does the routing actually fire?")
    ap.add_argument("--entry", default="",
                    help="comma-separated entry-point skills for THIS setup, added to "
                         "the generic defaults (e.g. your project's loop/board skills)")
    ap.add_argument("--cli-driven", default="",
                    help="comma-separated skills invoked by CLI or slash command, which "
                         "a Skill-call count cannot see")
    ap.add_argument("--router", default=CLAUDE_MD,
                    help="the file that routes work to skills (default: ~/.claude/CLAUDE.md)")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    entry = DEFAULT_ENTRY | {s.strip() for s in args.entry.split(",") if s.strip()}
    cli = DEFAULT_CLI_DRIVEN | {s.strip() for s in args.cli_driven.split(",") if s.strip()}
    routes = routed_skills(args.router, cli)
    claude = report("Claude", HOME / ".claude/projects", entry, cli, routes, set())
    ledgers = HOME / ".codex/pipeline/state/sessions"
    codex = ledgers.is_dir() and report("Codex", ledgers, entry, cli, routes, child_ids())
    print("Observed calls alone cannot establish workflow compliance. Missing evidence may reflect incomplete logs.")
    return int(claude or codex)


if __name__ == "__main__":
    sys.exit(main() or 0)
