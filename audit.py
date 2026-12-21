#!/usr/bin/env python3
"""setup-audit: validate Claude files and Codex bindings with PyYAML or Ruby Psych.

Catches the SILENT breakages: a skill whose frontmatter won't parse (so it never
loads), a hook pointing at a moved/renamed script (so it no-ops), an MCP whose
entry file is gone, a skill dir with no SKILL.md, an accidental deletion (drift
vs a saved snapshot).

Usage:
  python3 audit.py              # audit + (if a snapshot exists) drift report
  python3 audit.py --snapshot   # save the current inventory as the baseline
Exit code 1 if any FAIL.
"""
import argparse, glob, hashlib, json, os, re, shlex, subprocess, sys
from pathlib import Path
from instructions import InstructionError, load_instructions

HOME = Path.home()
CLAUDE = HOME / ".claude"
SNAP = CLAUDE / "skills" / "setup-audit" / "snapshot.json"

findings = []  # (severity, area, msg)


def add(sev, area, msg):
    findings.append((sev, area, msg))


def yaml_headers(documents):
    """Use a safe parser. Batch the Ruby fallback to avoid per-skill starts."""
    try:
        import yaml
    except ImportError:
        script = """
          puts JSON.generate(JSON.parse(STDIN.read).map do |doc|
            begin
              YAML.safe_load(doc)
            rescue Psych::Exception
              nil
            end
          end)
        """
        try:
            output = subprocess.run(["ruby", "-ryaml", "-rjson", "-e", script],
                                    input=json.dumps(documents), text=True,
                                    capture_output=True, check=True)
            return json.loads(output.stdout)
        except (OSError, ValueError, subprocess.CalledProcessError):
            raise SystemExit("YAML parser unavailable. Install PyYAML or Ruby with Psych.")
    result = []
    for doc in documents:
        try:
            result.append(yaml.safe_load(doc))
        except yaml.YAMLError:
            result.append(None)
    return result


ap = argparse.ArgumentParser(description=__doc__)
for switch in ("graph", "adherence", "full", "snapshot"):
    ap.add_argument("--" + switch, action="store_true")
ap.add_argument("--router")
ap.add_argument("--entry", default="")
ap.add_argument("--cli-driven", default="")
args = ap.parse_args()
inv = {"skills": [], "agents": [], "hooks": [], "mcps": [], "plugins": [], "codex": []}
headers = {}


def queue(path, area, label):
    try:
        body = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        add("FAIL", area, f"unreadable file {path}")
        return
    match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", body, re.S)
    if not match:
        add("FAIL", area, f"{label}: missing YAML frontmatter")
        return
    headers[(area, label, path)] = match.group(1)


for folder in sorted((CLAUDE / "skills").glob("*")):
    if folder.name.startswith("."):
        continue
    if folder.is_symlink() and not folder.exists():
        add("FAIL", "skill", f"broken link {folder}")
    elif folder.is_dir():
        skills = list(folder.rglob("SKILL.md")) if folder.name == "synced" else [folder / "SKILL.md"]
        if not skills or not skills[0].exists():
            add("WARN", "skill", f"{folder.name}: directory has no SKILL.md")
        for path in skills:
            if path.is_file() or path.is_symlink():
                label = str(path.parent.relative_to(CLAUDE / "skills"))
                inv["skills"].append(label)
                queue(path, "skill", label)

for path in sorted((CLAUDE / "agents").glob("*.md")):
    inv["agents"].append(path.stem)
    queue(path, "agent", path.stem)

codex = HOME / ".codex"
manifest = codex / "pipeline" / "sources.json"
if manifest.exists() or manifest.is_symlink():
    try:
        bindings = json.loads(manifest.read_text())
        entries = bindings["skills"]
        if not isinstance(entries, dict) or not entries:
            raise ValueError("empty skill manifest")
        pins = dict(bindings.get("files", {}))
        for alias, info in entries.items():
            inv["codex"].append(alias)
            source = Path(info["path"]).expanduser()
            target = codex / "skills" / info["link_name"] / "SKILL.md"
            expected = (Path(info.get("root", source.parent)).expanduser() / "SKILL.md").resolve()
            if target.resolve() != expected or source.resolve() != expected:
                add("FAIL", "codex", f"{alias}: native binding points elsewhere")
            if str(source) in pins and pins[str(source)] != info["sha256"]:
                add("FAIL", "codex", f"{alias}: conflicting pins")
            pins[str(source)] = info["sha256"]
            queue(target, "codex", alias)
        for raw, digest in pins.items():
            path = Path(raw).expanduser()
            try:
                if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                    add("FAIL", "codex", f"missing or changed pin {path}")
            except OSError:
                add("FAIL", "codex", f"unreadable pin {path}")
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, AttributeError):
        add("FAIL", "codex", f"invalid binding manifest {manifest}")
elif (codex / "pipeline").exists():
    add("FAIL", "codex", "missing pipeline/sources.json")

for (area, label, path), fm in zip(headers, yaml_headers(list(headers.values()))):
    if not isinstance(fm, dict) or not all(isinstance(fm.get(k), str) and fm[k].strip()
                                           for k in ("name", "description")):
        add("FAIL", area, f"{label}: invalid YAML or missing name/description")
    elif area == "skill" and fm["name"].strip() != path.parent.name:
        add("WARN", area, f"{label}: name differs from directory")
    else:
        add("OK", area, label)


# ---- Hooks (settings.json) -------------------------------------------------
def find_commands(obj):
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "command" and isinstance(v, str):
                out.append(v)
            else:
                out += find_commands(v)
    elif isinstance(obj, list):
        for v in obj:
            out += find_commands(v)
    return out


settings = CLAUDE / "settings.json"
if settings.exists():
    try:
        sj = json.loads(settings.read_text())
    except Exception as e:
        add("FAIL", "hooks", f"settings.json invalid JSON: {e}")
        sj = {}
    for cmd in find_commands(sj.get("hooks", {})):
        inv["hooks"].append(cmd[:60])
        try:
            # Mark literal home prefixes as relative before shlex removes quotes.
            cmd = re.sub(r"""(?<!\S)('(?=\$(?:HOME|\{HOME\})/)|['"](?=~/))""", r"\1./", cmd)
            tokens = shlex.split(cmd)
        except ValueError:
            add("FAIL", "hooks", "malformed shell quoting")
            continue
        executable = Path(tokens[0]).name if tokens else ""
        interpreter = re.fullmatch(r"python[\d.]*|node|bash|sh|zsh|ruby|perl", executable)
        if interpreter:
            while len(tokens) > 1 and re.fullmatch(r"-[IBu]+", tokens[1]) and executable.startswith("python"):
                tokens.pop(1)
            if len(tokens) < 2 or tokens[1].startswith("-"):
                add("WARN", "hooks", "inline command or no resolvable script")
                continue
            tokens = tokens[:2]  # later arguments are not hook scripts
        paths = []
        for i, tok in enumerate(tokens):
            if tok.startswith(("$HOME/", "${HOME}/")):
                tok = str(HOME) + tok[tok.index("/"):]
            if tok != "/dev/null" and (tok.startswith(("/", "./", "../", "~/")) or
                                       (i == 1 and interpreter) or (i == 0 and "/" in tok)):
                paths.append(Path(tok).expanduser())
        missing = [str(p) for p in paths if not p.exists()]
        if missing:
            add("FAIL", "hooks", f"missing local file {missing}")
        elif not paths:
            add("WARN", "hooks", "inline command or no resolvable script")
        elif paths[-1].suffix == ".sh" and not os.access(paths[-1], os.X_OK):
            add("WARN", "hooks", f"script not executable: {paths[-1]}")
        else:
            add("OK", "hooks", paths[-1].name)
else:
    add("WARN", "hooks", "no ~/.claude/settings.json")

# ---- MCP servers (~/.claude.json user scope) -------------------------------
cj = HOME / ".claude.json"
if cj.exists():
    try:
        mcps = (json.loads(cj.read_text()).get("mcpServers") or {})
    except Exception as e:
        mcps = {}
        add("FAIL", "mcp", f".claude.json invalid: {e}")
    def looks_local(a):
        # A local filesystem path - NOT a URL/connection string or an npm package spec.
        if not isinstance(a, str) or "://" in a or a.startswith("@"):
            return False
        return os.path.isabs(os.path.expanduser(a)) or a.startswith((".", "~"))

    for name, conf in mcps.items():
        inv["mcps"].append(name)
        if conf.get("type", "stdio") == "stdio" or "command" in conf:
            cands = [conf.get("command", "")] + list(conf.get("args", []))
            missing = [a for a in cands if looks_local(a) and not Path(os.path.expanduser(a)).exists()]
            if missing:
                add("FAIL", "mcp", f"{name}: entry file missing -> {missing}")
            else:
                add("OK", "mcp", name)  # npx/remote servers (no local entry file) pass here too
        else:
            add("OK", "mcp", f"{name} ({conf.get('type')})")
else:
    add("WARN", "mcp", "no ~/.claude.json")

# ---- Plugins + core --------------------------------------------------------
for pd in sorted(glob.glob(str(CLAUDE / "plugins" / "*"))):
    if Path(pd).is_dir():
        inv["plugins"].append(Path(pd).name)
router = CLAUDE / "CLAUDE.md"
if not router.exists() and not router.is_symlink():
    add("WARN", "core", "missing ~/.claude/CLAUDE.md")
else:
    try:
        instructions = load_instructions(router)
    except InstructionError as exc:
        add("FAIL", "core", str(exc))
    else:
        add("OK", "core", f"CLAUDE.md + imports: {len(instructions.files)} files, "
            f"{len(instructions.text.split())} words, "
            f"{sum(len(body.splitlines()) for body in instructions.files.values())} lines")

# ---- Snapshot / drift ------------------------------------------------------
diff_lines = []
if args.snapshot and not any(f[0] == "FAIL" for f in findings):
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(json.dumps(inv, indent=2, sort_keys=True))
    print(f"Snapshot saved to {SNAP}")
elif SNAP.exists():
    try:
        prev = json.loads(SNAP.read_text())
    except Exception:
        prev = None
    if prev:
        for area in inv:
            now, was = set(inv[area]), set(prev.get(area, []))
            for x in sorted(was - now):
                diff_lines.append(f"  - REMOVED {area}: {x}")
            for x in sorted(now - was):
                diff_lines.append(f"  + ADDED   {area}: {x}")

# ---- Report ----------------------------------------------------------------
fails = [f for f in findings if f[0] == "FAIL"]
warns = [f for f in findings if f[0] == "WARN"]
total = len(findings)
passing = total - len(fails) - len(warns)
score = round(100 * passing / total) if total else 100

print("=" * 62)
print(f"  Claude and Codex audit - static readiness {score}%  ({passing}/{total} OK)")
print("=" * 62)
print(
    f"  skills:{len(inv['skills'])}  codex:{len(inv['codex'])}  agents:{len(inv['agents'])}  "
    f"hooks:{len(inv['hooks'])}  mcps:{len(inv['mcps'])}  plugins:{len(inv['plugins'])}"
)
if fails:
    print("\nFAIL (broken - fix):")
    for _, a, m in fails:
        print(f"  x [{a}] {m}")
if warns:
    print("\nWARN (check):")
    for _, a, m in warns:
        print(f"  ! [{a}] {m}")
if diff_lines:
    print("\nDrift vs snapshot:")
    print("\n".join(diff_lines))
elif SNAP.exists() and "--snapshot" not in sys.argv:
    print("\nNo drift vs snapshot.")
print()

children = []
if args.graph or args.full:
    children.append(("graph.py", ["--human"] + ([args.router] if args.router else [])))
if args.adherence or args.full:
    options = ["--entry", args.entry, "--cli-driven", args.cli_driven]
    if args.router:
        options.extend(["--router", args.router])
    children.append(("adherence.py", options))

status = 1 if fails else 0
for child, options in children:
    sys.stdout.flush()
    proc = subprocess.run([sys.executable, str(Path(__file__).parent / child), *options])
    if proc.returncode:
        print(f"{child} exited {proc.returncode}", file=sys.stderr)
        status = status or proc.returncode
sys.exit(status)
