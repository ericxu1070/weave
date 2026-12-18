# weave

A Claude Code skill that grows an Obsidian vault's link graph overnight.

Your notes are already a graph, but its edges are only the links you remembered to write, and they are untyped. Weave runs after you go to bed and:

1. **finds candidates**: pairs of notes that read alike (local embeddings plus TF-IDF over note bodies, template boilerplate stripped) but have no link and no shared neighbor, plus notes that name a person or deadline node without linking it;
2. **has a model judge them** (Sonnet by default): each pair gets a typed relation (`uses`, `extends`, `contradicts`, `applies-to`, `drawn-from`, `people`, `deadlines`) or `none`, backed by one verbatim quote from each note. For a contradiction it also names the older claim, which gets `superseded-by` the newer note (marked, never deleted);
3. **keeps people and deadline nodes** in `entities/` current from your memory file and daily brief;
4. **names each note's concepts** (methods, theorems, models, datasets), each backed by a quote, so notes that share an idea meet at a concept node even when nobody linked them; only new or changed notes are read;
5. **proposes up to 3 actions or syntheses** grounded in two or more notes;
6. **writes a morning report** with contradictions, upcoming and overdue deadlines, suggestions, and undo ids.

The model never edits notes. It writes JSON; `weave.py apply` checks every quote against the files, rejects anything it cannot find, and is the only thing that writes. Typed links land as frontmatter lists, so they show in Obsidian's Properties panel, graph view, backlinks, and Bases:

```yaml
related:
  - "[[Spectral Bias]]"
uses:
  - "[[Eigenvalues and Eigenvectors]]"
people:
  - "[[Jane Doe]]"
```

## Install

```bash
git clone https://github.com/ericxu1070/weave ~/Projects/weave
cd <your vault>
ln -s ~/Projects/weave/skill .claude/skills/weave
cp ~/Projects/weave/config.example.toml .claude/weave.toml
```

Then `/weave` in Claude Code, or run it nightly. First copy `examples/weave-run` to `~/.local/bin/` (executable) and `examples/weave.service` to `~/.config/systemd/user/`. Then pick one schedule, not both, or weave runs twice:

- (a) Timer: copy `examples/weave.timer` to `~/.config/systemd/user/` and run `systemctl --user daemon-reload && systemctl --user enable --now weave.timer`. It fires at 03:30 every night. `After=dream.service` in the unit only orders the two when both are queued; it never waits for or starts dream.
- (b) After dream: add `OnSuccess=weave.service` to `dream.service` and install no timer.

Python 3.11+ standard library only. Embeddings are optional: with [uv](https://docs.astral.sh/uv/) on `PATH`, `candidates` and `query search` re-run themselves under `uv run --with fastembed` and use a small local model (BAAI/bge-small-en-v1.5, about 70 MB, CPU, cached by note hash). Without uv, or with `embed_model = ""`, they fall back to TF-IDF.

## Query the graph

The vault becomes a graph you (or an agent) can ask questions of from the terminal:

```
$ weave.py query node "Neural Tangent Kernel"
# Neural Tangent Kernel  (research/Deep Learning Foundations/Neural Tangent Kernel.md)
  uses: Eigenvalues and Eigenvectors
  related: Gradient Descent and Optimizers; Spectral Bias in Deep Neural Networks; ...
  linked-from: Research index

$ weave.py query path "Neural Tangent Kernel" "LUCIE Climate Emulator"
2 steps (index notes with more than 25 links skipped):
  Neural Tangent Kernel  --related-->  Spectral Bias in Deep Neural Networks
  Spectral Bias in Deep Neural Networks  --related-->  LUCIE Climate Emulator

$ weave.py query search "spectral bias in climate emulators" -k 3
```

With `pdfs` set in the config, PDFs (papers, course notes) join the graph as read-only nodes: their text is extracted locally with `pdftotext` (poppler) and cached, so `query search` finds them, `candidates` pairs a note with its source PDF, and the model can link the two with `drawn-from`. Weave never edits a PDF.

Every edge carries its provenance, as in Graphify: EXTRACTED when it is written in a file by hand, INFERRED when the model judged it (links weave wrote, found in its ledger, and every concept edge). Queries mark inferred edges `[inferred]`, and `query path` prefers hand-written hops and ends with the path's confidence, which is that of its weakest hop.

Every typed edge reads in both directions (`uses` / `used-by`, `people` / `involved-in`, `superseded-by` / `supersedes`), so nothing needs a back-link written by hand. `weave.py graph` prints hubs, communities, and orphans, and writes `<state>/cache/graph.json` plus a self-contained `graph.html`: a force-directed view in your Omarchy theme's colors (if you use Omarchy), with search, a typed-only filter, and a side panel that lists each note's edges by type and opens the note in Obsidian.

## Commands

```
weave.py candidates [-n N]   unlinked pairs that look related
weave.py concepts [-n N]     notes whose concepts need naming, and the concept names in use
weave.py entities            list people and deadline nodes
weave.py apply               validate and apply links.json, entities.json, suggestions.json, concepts-new.json
weave.py report              write <state>/Weave Report.md
weave.py undo <id>           reverse one link or new node from the ledger
weave.py stats               links added, kept, undone, removed by hand, per relation
weave.py graph               export graph.json and graph.html; print hubs and communities
weave.py query node|path|search   ask the graph
weave.py mcp [--vault DIR]   serve the queries to any MCP client over stdio (read-only)
```

## MCP server

`weave.py mcp` puts the same queries behind the [Model Context Protocol](https://modelcontextprotocol.io), so any agent that speaks MCP can use the vault, not just Claude Code. It runs on stdio and offers four read-only tools:

| Tool | What it returns |
|---|---|
| `search(query, k=8, keyword=false)` | notes and PDFs closest in meaning to the text (TF-IDF word match with `keyword=true`, or when embeddings are off), each with its typed links |
| `get_note(name, start=1, end=null)` | one note's text by name or alias, or a range of its lines; a PDF node gives its extracted text |
| `node(name)` | every typed link into and out of one note, as `query node` prints it |
| `path(a, b)` | the shortest chain of links between two notes, as `query path` prints it |

It serves only what `.claude/weave.toml` puts in the graph: the `include` and `pdfs` folders minus `exclude`. Notes are looked up by name, never by path, so a name like `../../etc/passwd` finds nothing. `archive/` and `raw/` stay hidden unless `include` or `pdfs` names them (naming `raw/papers` opens only that subfolder); dot folders such as `.obsidian/` are always hidden. A symlink is judged by where it leads, for every weave command: one into a hidden folder is skipped, and so is one out of the vault unless it leads into an `include` or `pdfs` folder that is itself a symlink out of the vault. The server never writes a note; like `query search`, it may refresh weave's derived cache in `<state>/cache` (embeddings, PDF text).

Launch command (needs [uv](https://docs.astral.sh/uv/); `--no-project` keeps uv out of the client's working directory; `fastembed` is optional and turns on semantic search):

```bash
uv run -q --no-project --with "mcp>=2,<3" --with fastembed python3 <repo>/skill/scripts/weave.py mcp --vault <vault>
```

The first search after many notes changed embeds them (a few minutes for a fresh vault, then cached). Register it with each client, using absolute paths:

```bash
# Claude Code (user scope: every project)
claude mcp add --scope user weave -- uv run -q --no-project --with "mcp>=2,<3" --with fastembed python3 <repo>/skill/scripts/weave.py mcp --vault <vault>

# Codex
codex mcp add weave -- uv run -q --no-project --with "mcp>=2,<3" --with fastembed python3 <repo>/skill/scripts/weave.py mcp --vault <vault>
```

Cursor reads `~/.cursor/mcp.json`:

```json
{"mcpServers": {"weave": {"command": "uv", "args": ["run", "-q", "--no-project", "--with", "mcp>=2,<3", "--with", "fastembed", "python3",
  "<repo>/skill/scripts/weave.py", "mcp", "--vault", "<vault>"]}}}
```

Web clients (claude.ai, ChatGPT) cannot start a local stdio process; they need a remote server. That is a later option: serve over HTTP on a private network such as Tailscale (the SDK's `streamable-http` transport behind `tailscale serve`, which stays inside your tailnet) and add the URL as a custom connector. It is not built in yet; until then the vault stays on the machines that hold it.

## Graph-first hook

Agents grep by habit. `skill/scripts/nudge.sh` is a PreToolUse hook that gives the first vault search of a session (Grep, Glob, or a `grep`/`rg`/`find` in Bash) a one-time reminder of the three `query` commands. It never blocks, stays quiet once the session has run `weave.py query`, and skips searches of `.claude/`, `logs/`, and `.git/`. Needs `jq`. Add it to `<vault>/.claude/settings.json`:

```json
{"hooks": {"PreToolUse": [{"matcher": "Grep|Glob|Bash", "hooks": [{"type": "command",
  "command": "f=\"$CLAUDE_PROJECT_DIR/.claude/skills/weave/scripts/nudge.sh\"; [ -f \"$f\" ] && bash \"$f\" || true"}]}]}}
```

## Tests

`python3 -m unittest discover tests` builds a throwaway vault and runs candidates, apply (good and bad quotes), contradiction superseding and its undo, concepts, edge provenance, PDF nodes (when `pdftotext` is installed), the nudge hook, queries, stats, and the graph export. `tests/test_mcp.py` checks the MCP tools, including that path traversal, guarded folders, and outside symlinks serve nothing; run it under `uv run --with "mcp>=2,<3"` to add a real stdio round trip.

## Guards

- Every link, node, and suggestion must quote its sources verbatim (at least 20 characters).
- People nodes only for allowed roles (faculty, instructor, TA, staff, advisor, collaborator, recruiter, admissions), only for names already in the vault, and never with contact details.
- Deadline nodes need an explicit ISO date from an evidence file.
- Pairs judged `none` don't come back; content links are capped per night.
- `stats` tracks how often you undo or delete what weave wrote, per relation, so a loose relation shows up as a number.

## Related projects

Weave borrows ideas from [Graphify](https://github.com/Graphify-Labs/graphify) (a queryable graph export with an HTML view, concept nodes, EXTRACTED/INFERRED edge provenance, documents in the graph, and a hook that points agents at the graph), [Graphiti](https://github.com/getzep/graphiti) (invalidate old facts instead of deleting them), [Smart Connections](https://github.com/brianpetro/obsidian-smart-connections) (local embeddings for related notes), and [Breadcrumbs](https://github.com/SkepticMystic/breadcrumbs) (typed frontmatter links with implied reverses). Breadcrumbs can read weave's keys directly if you want its tree views inside Obsidian.

## License

MIT
