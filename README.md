# weave

A Claude Code skill that grows an Obsidian vault's link graph overnight.

Your notes are already a graph, but its edges are only the links you remembered to write, and they are untyped. Weave runs after you go to bed and:

1. **finds candidates**: pairs of notes that read alike (TF-IDF over note bodies, template boilerplate stripped) but have no link and no shared neighbor, plus notes that name a person or deadline node without linking it;
2. **has a model judge them** (Sonnet by default): each pair gets a typed relation (`uses`, `extends`, `contradicts`, `applies-to`, `people`, `deadlines`) or `none`, backed by one verbatim quote from each note;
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

Then `/weave` in Claude Code, or install `examples/weave-run` and `examples/weave.service` to run it nightly. Python 3.11+ standard library only.

## Commands

```
weave.py candidates [-n N]   unlinked pairs that look related
weave.py entities            list people and deadline nodes
weave.py apply               validate and apply links.json, entities.json, suggestions.json
weave.py report              write <state>/Weave Report.md
weave.py undo <id>           reverse one link or new node from the ledger
```

## Guards

- Every link, node, and suggestion must quote its sources verbatim (at least 20 characters).
- People nodes only for allowed roles (faculty, instructor, TA, staff, advisor, collaborator, recruiter, admissions), only for names already in the vault, and never with contact details.
- Deadline nodes need an explicit ISO date from an evidence file.
- Pairs judged `none` don't come back; content links are capped per night.

## License

MIT
