# weave

A Claude Code skill that grows an Obsidian vault's link graph overnight.

Your notes are already a graph, but its edges are only the links you remembered to write, and they are untyped. Weave runs after you go to bed and:

1. **finds candidates**: pairs of notes that read alike (local embeddings plus TF-IDF over note bodies, template boilerplate stripped) but have no link and no shared neighbor, plus notes that name a person or deadline node without linking it;
2. **has a model judge them** (Sonnet by default): each pair gets a typed relation (`uses`, `extends`, `contradicts`, `applies-to`, `people`, `deadlines`) or `none`, backed by one verbatim quote from each note. For a contradiction it also names the older claim, which gets `superseded-by` the newer note (marked, never deleted);
3. **keeps people and deadline nodes** in `entities/` current from your memory file and daily brief;
4. **proposes up to 3 actions or syntheses** grounded in two or more notes;
5. **writes a morning report** with contradictions, upcoming and overdue deadlines, suggestions, and undo ids.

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

Then `/weave` in Claude Code, or install `examples/weave-run` and `examples/weave.service` to run it nightly. Python 3.11+ standard library only. Embeddings are optional: with [uv](https://docs.astral.sh/uv/) on `PATH`, `candidates` and `query search` re-run themselves under `uv run --with fastembed` and use a small local model (BAAI/bge-small-en-v1.5, about 70 MB, CPU, cached by note hash). Without uv, or with `embed_model = ""`, they fall back to TF-IDF.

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

Every typed edge reads in both directions (`uses` / `used-by`, `people` / `involved-in`, `superseded-by` / `supersedes`), so nothing needs a back-link written by hand. `weave.py graph` prints hubs, communities, and orphans, and writes `<state>/cache/graph.json` plus a self-contained `graph.html`: a force-directed view in your Omarchy theme's colors (if you use Omarchy), with search, a typed-only filter, and a side panel that lists each note's edges by type and opens the note in Obsidian.

## Commands

```
weave.py candidates [-n N]   unlinked pairs that look related
weave.py entities            list people and deadline nodes
weave.py apply               validate and apply links.json, entities.json, suggestions.json
weave.py report              write <state>/Weave Report.md
weave.py undo <id>           reverse one link or new node from the ledger
weave.py stats               links added, kept, undone, removed by hand, per relation
weave.py graph               export graph.json and graph.html; print hubs and communities
weave.py query node|path|search   ask the graph
```

## Tests

`python3 -m unittest discover tests` builds a throwaway vault and runs candidates, apply (good and bad quotes), contradiction superseding and its undo, queries, stats, and the graph export.

## Guards

- Every link, node, and suggestion must quote its sources verbatim (at least 20 characters).
- People nodes only for allowed roles (faculty, instructor, TA, staff, advisor, collaborator, recruiter, admissions), only for names already in the vault, and never with contact details.
- Deadline nodes need an explicit ISO date from an evidence file.
- Pairs judged `none` don't come back; content links are capped per night.
- `stats` tracks how often you undo or delete what weave wrote, per relation, so a loose relation shows up as a number.

## Related projects

Weave borrows ideas from [Graphify](https://github.com/Graphify-Labs/graphify) (a queryable graph export with an HTML view), [Graphiti](https://github.com/getzep/graphiti) (invalidate old facts instead of deleting them), [Smart Connections](https://github.com/brianpetro/obsidian-smart-connections) (local embeddings for related notes), and [Breadcrumbs](https://github.com/SkepticMystic/breadcrumbs) (typed frontmatter links with implied reverses). Breadcrumbs can read weave's keys directly if you want its tree views inside Obsidian.

## License

MIT
