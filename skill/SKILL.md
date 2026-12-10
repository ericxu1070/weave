---
name: weave
description: Nightly knowledge-graph pass over an Obsidian vault - find notes that belong together but are not linked, judge each pair, write typed frontmatter links (uses, extends, contradicts, applies-to, people, deadlines), keep people and deadline nodes current from memory and the daily brief, and write a short report for the morning brief. Also answers graph questions from the command line - what a note connects to, how two notes are related, which notes are about a topic. Use when the user says "weave", "run weave", "connect my notes", "find links", "what links to X", "how is X related to Y", "show the graph", or when started by the nightly runner. Distinct from dream, which corrects memory, not notes.
---

# Weave

The vault is a graph: notes are nodes, wikilinks are edges. Weave adds the edges nobody wrote and the nodes the notes keep mentioning (people, deadlines), so later sessions and the morning brief can follow them.

You judge; `scripts/weave.py` checks and writes. Every link you propose carries one verbatim quote from each note, and the script drops any whose quotes it cannot find. Never edit notes yourself in this skill: write JSON to the state dir and let `apply` do it.

Run every command from the vault root. The state dir is `state` in `.claude/weave.toml` (default `logs/weave`). When run headless, never ask; state assumptions and proceed.

## Relations

Written into the frontmatter of note A as a list key, pointing at B. Pick the most specific one that is true.

| Key | A ... B | Example |
|---|---|---|
| `uses` | A relies on a method, tool, theorem, or result from B | a 4D-Var note uses adjoint methods |
| `extends` | A builds on, generalizes, or is a later version of B | a paper note extends the method it improves |
| `contradicts` | A states something that conflicts with B | two notes give different numbers for one quantity |
| `applies-to` | A is a concept applied in B, a course, section, or project | a research concept that a section plan could teach |
| `drawn-from` | A is written from source document B (a PDF in the graph) | a paper note drawn from the paper's PDF |
| `people` | A involves person B (a node in `<entities>/People`) | a project note that names its PI |
| `deadlines` | A has deadline B (a node in `<entities>/Deadlines`) | an application note and its due date |

For `contradicts`, also decide which note holds the older, now-wrong claim and name it in `"stale"` (it must be `a` or `b`). Go by evidence: a later `created` date with a newer source, a dated correction, or one note citing the other as outdated. The script marks that note `superseded-by` the other, so the old claim is flagged rather than deleted. If you cannot tell which is newer, leave `stale` out.

Plain `related` lists and body wikilinks are hand-written and stay untyped; weave only adds the keys above.

The bar is the vault's own link rule: a shared method, theorem, dataset, failure mode, or research question. Sharing a general domain ("both are ML", "both mention gradients") is `none`. Most candidate pairs should be `none`; a night with zero links is normal.

## Steps

1. **Candidates.** `python3 .claude/skills/weave/scripts/weave.py candidates -n 12`. It prints note pairs that look related (local embeddings plus TF-IDF; TF-IDF alone when the embedding model is off) but have no link and no shared neighbor, plus notes that name a person or deadline node without linking it (`mention of ...`). When `pdfs` is set in the config, `b` can be a PDF (its name ends in `.pdf`): judge it from the extracted text the line names (`PDF text: ...`), not the PDF itself, and take `quote_b` from that text. A PDF is never `a` and never `stale`; weave does not edit PDFs.

2. **Judge links.** Judge every candidate, not a sample: the cross-folder pairs near the bottom are often the best ones. For each pair, Read both notes in full. A keyword grep is not a judgment: a `none` written without reading both notes is wrong, because it stops the pair from ever coming back. Decide the relation or `none`. Pairs are independent, so with more than 6 candidates and a subagent tool available, split them into batches of about 6 and judge the batches in parallel subagents on your own model (never a smaller one: this is judgment). Give each subagent this step and the relation table verbatim, its pairs, and the note paths, and have it return the JSON objects below without writing files. Merge the results yourself and check every pair came back exactly once before writing. Write `<state>/links.json`, a list with one object per pair, including the `none`s (they stop the pair from coming back):

   ```json
   [{"a": "Note A", "b": "Note B", "relation": "uses",
     "quote_a": "exact sentence from A, at least 20 characters",
     "quote_b": "exact sentence from B, at least 20 characters",
     "reason": "one line: the specific shared thing"},
    {"a": "Note E", "b": "Note F", "relation": "contradicts", "stale": "Note F",
     "quote_a": "...", "quote_b": "...", "reason": "E reports the corrected 0.42 skill score; F still says 0.51"},
    {"a": "Note C", "b": "Note D", "relation": "none"}]
   ```

   Names are file names without `.md`. Copy quotes character for character from the file (markdown emphasis is ignored when matching). `a` is the note that gets the link.

3. **Nodes.** Run `python3 .claude/skills/weave/scripts/weave.py entities` to see the existing people and deadline nodes. Read the evidence files listed under `evidence` in the config (by default the memory file and the newest daily brief). Write `<state>/entities.json` for:
   - a **deadline** that has an explicit date in the evidence and no node yet, or an existing node whose date moved or that the evidence shows was done or missed. A node whose item the evidence shows was replaced (a switched program, a renamed task) or abandoned gets `"state": "dropped"`, and the replacement gets its own node. Check every open or done node against the evidence for this, not only the ones the evidence names;
   - a **person** who is faculty, an instructor, a TA, staff, an advisor, a collaborator, a recruiter, or admissions, who matters to an open item, and whose name already appears in a vault note.

   ```json
   [{"kind": "deadline", "name": "Stanford Geophysics PhD Application", "due": "2026-12-01",
     "state": "open", "applies_to": ["PhD Applications Fall 2027"],
     "summary": "one line", "quote": "exact text from an evidence file", "source": "memory.md"},
    {"kind": "person", "name": "Full Name", "role": "faculty", "org": "Institution",
     "aliases": ["Short Name"], "applies_to": ["Note"], "summary": "who they are to the user, one line",
     "quote": "exact text from an evidence file", "source": "2026-11-22 Brief"}]
   ```

   Never a student, never anyone's email or phone number, never a guessed date. `name` for a deadline is what is due, without the date (the date goes in `due`).

4. **Concepts.** `python3 .claude/skills/weave/scripts/weave.py concepts -n 40`. It prints the concept names already in use and the notes that are new or changed since their concepts were named. For each listed note, Read it and name the 3 to 8 specific things it is about: methods, theorems, models, datasets, tools, failure modes, named results ("Itô correction", "4D-Var", "FuXi-S2S", "spectral bias"). Never a domain ("machine learning", "math"), the course or project itself, or the note's own title. Reuse a spelling from the list when it names the same thing, so notes meet at one node. Each concept carries one verbatim quote (at least 20 characters) from the note that shows it. Notes are independent, so with more than 8 listed notes and a subagent tool available, split them into batches of about 8 for parallel subagents on your own model, the same way as step 2: give each this step, the printed concept list, and its note paths, and have it return the JSON objects below without writing files. When merging, give one concept a single spelling across batches (two batches may coin different names for the same new thing), and check every listed note came back exactly once. Write `<state>/concepts-new.json`:

   ```json
   [{"note": "Note A", "concepts": [{"name": "Itô correction", "quote": "exact text from Note A, at least 20 characters"}]},
    {"note": "Note B", "concepts": []}]
   ```

   An empty list is a valid answer for a note with nothing specific in it (a stub, a to-do list); it stops the note from coming back until it changes. Concepts live only in the graph (`<state>/concepts.json`); no note is edited.

5. **Suggest.** At most 3 things the user should do or write, each grounded in two or more notes. Two types:
   - `synthesis`: two notes that together say something neither says alone. Name the insight in one sentence.
   - `action`: a concrete next step that a connection makes possible, tied to an open deadline or item (use this note in this week's section, mention this result in that email).

   Write `<state>/suggestions.json`: `[{"type": "action", "text": "one or two sentences", "evidence": [{"note": "Note A", "quote": "exact text"}, {"note": "Note B", "quote": "exact text"}]}]`. An evidence `note` may also be an evidence file, named as `memory.md` or by the brief's file name without `.md`. Skip the file when nothing clears the bar.

6. **Apply and report.** `python3 .claude/skills/weave/scripts/weave.py apply`, then `python3 .claude/skills/weave/scripts/weave.py report` (it also refreshes `<state>/cache/graph.json` and `graph.html`). `apply` prints what it rejected and why, and lists any candidates still unjudged: judge those and run `apply` again until none are left. fix a rejected quote only if you copied it wrong, then rerun `apply` with a new `links.json` holding just those pairs. Do not retry a pair to get it past the checks.

## Querying the graph

When the user asks how notes connect, ask the graph before grepping. All three read the current files, so they are never stale. Nodes are notes, people, deadlines, PDFs (when `pdfs` is set), and concepts named in step 4 (shared by at least `concept_min` notes). Every edge is EXTRACTED (written in the files by hand) or INFERRED (judged by the model: links weave wrote, and every concept edge); queries mark the inferred ones `[inferred]`.

- `weave.py query node "Name"`: every edge of one note by type, both directions (`uses` and its reverse `used-by`, `people` and `involved-in`, and so on), plus due date or role for entity nodes. Partial names and aliases work.
- `weave.py query path "A" "B"`: the shortest chain of links from A to B, skipping index notes (more than `hub_degree` links), which would connect everything. It prefers hand-written hops and ends with the path's confidence: INFERRED when any hop is.
- `weave.py query search "topic" [-k 8]`: the notes closest in meaning to the text, each with its typed edges. Use it to find the notes to read, then Read them.
- `weave.py graph`: counts by edge type, hub notes, communities, and orphans; writes the interactive `<state>/cache/graph.html`.
- `weave.py stats`: links added, kept, undone, and removed by hand, per relation. A relation whose undo-plus-removed share passes about 20% needs a stricter bar here.

## Rules

- Evidence or no link. Every link, node, and suggestion is backed by quotes the script verified.
- Follow the vault's privacy rules in `CLAUDE.md`. Nothing about students, no contact details.
- `apply` caps content links per night (`max_links`); `people` and `deadlines` links from name mentions are not capped, so judge every mention. Prefer the cross-folder ones: a research note that applies to a course or project is worth more than two near-duplicate research notes.
- Do not git-commit.
- Undo: `python3 .claude/skills/weave/scripts/weave.py undo <id>` reverses one ledger entry (a link or a new node).
