#!/usr/bin/env python3
"""weave: find unlinked notes that belong together, and write the links a model justified.

Deterministic half of the weave skill. The model reads the candidates, judges them, and writes
JSON; this script validates every claim against the files and is the only thing that edits them.

  weave.py candidates [-n N]   unlinked, related-looking note pairs (prints them, saves state)
  weave.py concepts [-n N]     notes whose concepts need (re)naming, plus the concept names in use
  weave.py entities           list people and deadline nodes
  weave.py apply              apply links.json, entities.json, suggestions.json, concepts-new.json
  weave.py report             write the morning report (and refresh the graph export)
  weave.py undo ID            reverse one ledger entry
  weave.py stats              accept, undo, and hand-removal rates per relation
  weave.py graph              export graph.json and graph.html, print hubs and communities
  weave.py query node NAME    every edge of one note, typed, with inverse names
  weave.py query path A B     shortest chain of links between two notes
  weave.py query search TEXT  notes closest to TEXT, each with its typed neighbors
  weave.py mcp [--vault DIR]  read-only MCP server on stdio: search, get_note, node, path
"""
import argparse
import contextlib
import datetime as dt
import difflib
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import tomllib
from collections import Counter, defaultdict, deque
from itertools import combinations
from pathlib import Path

ROOT = Path.cwd()
TODAY = dt.date.today().isoformat()
RELATIONS = ("uses", "extends", "contradicts", "applies-to", "drawn-from", "people", "deadlines")
# Every edge type in the graph and the name it reads as from the other end (Breadcrumbs-style implied edges).
INVERSE = {"related": "related", "uses": "used-by", "extends": "extended-by", "contradicts": "contradicted-by",
           "applies-to": "applied-in", "drawn-from": "basis-for", "people": "involved-in", "deadlines": "deadline-of",
           "superseded-by": "supersedes", "links": "linked-from", "covers": "covered-by"}
TYPED = tuple(k for k in INVERSE if k not in ("links", "covers"))  # frontmatter keys; `covers` comes from concepts.json
PERSON_ROLES = ("faculty", "instructor", "ta", "staff", "advisor", "collaborator", "recruiter", "admissions")
LINK = re.compile(r"\[\[([^\]|#]+)")
WORD = re.compile(r"[a-z][a-z0-9]{2,}")
PII = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}")
STOP = set("the and for are but not you all any can had her was one our out has have this that with from they will would there their what about which when make like time just know take into year your some could them than then look only come over think also back after use two how work first well way even want because these give most".split())


def config():
    p = ROOT / ".claude" / "weave.toml"
    c = tomllib.loads(p.read_text()) if p.exists() else {}
    c.setdefault("include", ["."])
    c.setdefault("exclude", [])
    c.setdefault("entities", "entities")
    c.setdefault("state", "logs/weave")
    c.setdefault("max_links", 10)
    c.setdefault("hub_degree", 25)
    c.setdefault("evidence", ["memory.md"])
    c.setdefault("embed_model", "BAAI/bge-small-en-v1.5")  # "" = TF-IDF only
    c.setdefault("pdfs", [])  # folders whose PDFs join the graph as read-only nodes (text via pdftotext)
    c.setdefault("concept_min", 2)  # a concept becomes a graph node once this many notes cover it
    c["state"] = ROOT / c["state"]
    c["cache"] = c["state"] / "cache"  # derived files: embeddings, graph.json, graph.html
    c["cache"].mkdir(parents=True, exist_ok=True)
    return c


# ---------- notes and frontmatter ----------

def split_fm(text):
    """Return (frontmatter_lines, body). Frontmatter excludes the --- fences."""
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            return text[4:end].split("\n"), text[end + 4:]
    return None, text


def fm_lists(fm):
    """Map each block-list key in frontmatter to its wikilink targets."""
    out, key = defaultdict(list), None
    for line in fm or []:
        m = re.match(r"([A-Za-z][\w-]*):\s*(.*)$", line)
        if m:
            key = m.group(1)
            out[key].extend(t.strip() for t in LINK.findall(m.group(2)))
        elif key and line.lstrip().startswith("- "):
            out[key].extend(t.strip() for t in LINK.findall(line))
    return out


def fm_scalar(fm, key):
    for line in fm or []:
        m = re.match(rf"{key}:\s*(.+)$", line)
        if m:
            return m.group(1).strip().strip('"')
    return None


def add_to_list(text, key, target):
    """Add "[[target]]" to frontmatter list `key`, creating the key if needed."""
    fm, body = split_fm(text)
    if fm is None:  # note without frontmatter: start one
        fm, body = [], "\n" + text
    item = f'  - "[[{target}]]"'
    i = next((n for n, l in enumerate(fm) if re.match(rf"{re.escape(key)}:", l)), None)
    if i is None:
        fm += [f"{key}:", item]
    else:
        if re.match(rf"{re.escape(key)}:\s*\[\]\s*$", fm[i]):
            fm[i] = f"{key}:"
        j = i + 1
        while j < len(fm) and fm[j].startswith("  "):
            j += 1
        fm.insert(j, item)
    return "---\n" + "\n".join(fm) + "\n---" + body


def remove_from_list(text, key, target):
    fm, body = split_fm(text)
    if fm is None:
        return text
    out, cur = [], None
    for l in fm:
        m = re.match(r"([A-Za-z][\w-]*):", l)
        cur = m.group(1) if m else cur
        if not (cur == key and l.strip() == f'- "[[{target}]]"'):
            out.append(l)
    i = next((n for n, l in enumerate(out) if l == f"{key}:"), None)
    if i is not None and (i + 1 == len(out) or not out[i + 1].startswith("  ")):
        del out[i]
    if not out:  # frontmatter was created by add_to_list: drop it again
        return body[1:]
    return "---\n" + "\n".join(out) + "\n---" + body


def load_notes(c):
    notes = {}
    for inc in c["include"]:
        for p in (ROOT / inc).rglob("*.md"):
            rel = p.relative_to(ROOT).as_posix()
            if hidden(c, p):
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            fm, body = split_fm(text)
            notes[p.stem] = {"path": p, "rel": rel, "fm": fm, "body": body, "text": text}
    for folder in c["pdfs"] if shutil.which("pdftotext") else []:
        for p in sorted((ROOT / folder).rglob("*.pdf")):
            rel = p.relative_to(ROOT).as_posix()
            if hidden(c, p) or p.name in notes:
                continue
            text = pdf_text(c, p).read_text(errors="replace")
            if text.strip():  # Obsidian links a PDF by its file name, extension included
                notes[p.name] = {"path": p, "rel": rel, "fm": ["kind: pdf"], "body": text, "text": text, "pdf": True}
    return notes


def hidden(c, p):
    """True for a file outside the graph: excluded, in a dot folder, guarded (MCP), or a symlink to such a file or
    out of the vault. A symlinked include or pdfs folder is fine: the config named it."""
    root, real = ROOT.resolve(), p.resolve()
    rels = {p.relative_to(ROOT).as_posix()}
    if real.is_relative_to(root):
        rels.add(real.relative_to(root).as_posix())
    elif not any(real.is_relative_to((ROOT / x).resolve()) for x in c["include"] + c["pdfs"]):
        return True
    return any(any(rel.startswith(x) for x in c["exclude"]) or "/." in "/" + rel
               or any(rel.startswith(g) and not any(rel.startswith(a) for a in ok) for g, ok in c.get("guard", ()))
               for rel in rels)


def pdf_text(c, p):
    """Text of a PDF's first 30 pages, extracted once into the cache and redone when the PDF changes."""
    out = c["cache"] / "pdf" / (p.relative_to(ROOT).as_posix().replace("/", "__") + ".txt")
    if not out.exists() or out.stat().st_mtime < p.stat().st_mtime:
        out.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["pdftotext", "-l", "30", "-enc", "UTF-8", str(p), str(out)], capture_output=True)
        if r.returncode or not out.exists():
            out.write_text("")  # unreadable (scanned or encrypted): empty, so it is not retried every run
    return out


def graph(notes):
    adj = defaultdict(set)
    for n, d in notes.items():
        for t in LINK.findall(d["text"]):
            t = t.strip()
            if t in notes and t != n:
                adj[n].add(t)
                adj[t].add(n)
    return adj


def norm(s):
    return " ".join(s.lower().replace("*", "").replace("`", "").split())


def quoted(quote, text):
    return len(quote) >= 20 and norm(quote) in norm(text)


# ---------- candidates ----------

def shape(name):
    """Name with course codes and numbers removed: same shape = same template (Week 3 vs Week 4 plan)."""
    return re.sub(r"\b(?:[A-Z]{2,4} ?\d+[A-Z]?|\d+)\b", "", name).split()


def clean_bodies(notes):
    """Note bodies without template boilerplate (lines found in 3+ notes)."""
    lines = Counter(l.strip() for d in notes.values() for l in set(d["body"].split("\n")) if len(l.strip()) > 8)
    return {n: "\n".join(l for l in d["body"].split("\n") if lines[l.strip()] < 3) for n, d in notes.items()}


def tfidf(notes, bodies=None):
    bodies = bodies or clean_bodies(notes)
    toks = {n: [w for w in WORD.findall(b.lower()) if w not in STOP] for n, b in bodies.items()}
    df = Counter(w for ws in toks.values() for w in set(ws))
    N = len(notes)
    vecs = {}
    for n, ws in toks.items():
        tf = Counter(w for w in ws if 2 <= df[w] <= max(2, 0.3 * N))
        v = {w: (1 + math.log(k)) * math.log(N / df[w]) for w, k in tf.items()}
        s = math.sqrt(sum(x * x for x in v.values())) or 1
        vecs[n] = {w: x / s for w, x in v.items()}
    return vecs


def need_fastembed(c):
    """Re-run this command under `uv run --with fastembed` when the model is on but the package is missing."""
    if not c["embed_model"]:
        return
    try:
        import fastembed  # noqa: F401
    except ImportError:
        if shutil.which("uv") and not os.environ.get("WEAVE_IN_UV"):
            os.environ["WEAVE_IN_UV"] = "1"
            os.execvp("uv", ["uv", "run", "-q", "--with", "fastembed", "python3", __file__, *sys.argv[1:]])


def embed_model(c):
    from fastembed import TextEmbedding
    return TextEmbedding(c["embed_model"], cache_dir=str(Path("~/.cache/weave").expanduser()))


def embeddings(c, notes, bodies):
    """Unit vectors per note from a local embedding model, cached by content hash; None if unavailable."""
    try:
        import fastembed  # noqa: F401
    except ImportError:
        return None
    if not c["embed_model"]:
        return None
    path = c["cache"] / "embeddings.json"
    cache = json.loads(path.read_text()) if path.exists() else {}
    if cache.get("model") != c["embed_model"]:
        cache = {"model": c["embed_model"], "notes": {}}
    texts = {n: f"{n}\n{bodies[n]}"[:4000] for n in notes}
    h = {n: hashlib.sha1(t.encode()).hexdigest()[:12] for n, t in texts.items()}
    todo = [n for n in notes if cache["notes"].get(n, {}).get("h") != h[n]]
    if todo:
        for n, v in zip(todo, embed_model(c).embed([texts[n] for n in todo])):
            cache["notes"][n] = {"h": h[n], "v": [round(float(x), 5) for x in v]}
    cache["notes"] = {n: cache["notes"][n] for n in notes}
    path.write_text(json.dumps(cache))
    return {n: e["v"] for n, e in cache["notes"].items()}


def dot(u, v):
    return sum(x * y for x, y in zip(u, v))


def similarity(c, notes):
    """Pair scorer: TF-IDF cosine (shared specific words), plus embedding cosine (shared meaning) when available."""
    bodies = clean_bodies(notes)
    vecs = tfidf(notes, bodies)
    emb = embeddings(c, notes, bodies)

    def tf(a, b):
        va, vb = vecs[a], vecs[b]
        if len(va) > len(vb):
            va, vb = vb, va
        return sum(x * vb.get(w, 0) for w, x in va.items())
    if emb:
        return "embeddings + tf-idf", lambda a, b: dot(emb[a], emb[b]) + tf(a, b)
    return "tf-idf", tf


def candidates(c, n):
    notes = load_notes(c)
    adj = graph(notes)
    hubs = {k for k, v in adj.items() if len(v) > c["hub_degree"]}
    method, sim = similarity(c, notes)
    floor, bonus = (0.05, 1.2) if method == "tf-idf" else (0.80, 1.05)
    tried = {tuple(e["pair"]) for e in ledger(c) if e.get("kind") == "judged"}
    scored = []
    for a, b in combinations(sorted(notes), 2):
        if b in adj[a] or (a, b) in tried or (adj[a] - hubs) & (adj[b] - hubs) or shape(a) == shape(b):
            continue
        if notes[a].get("pdf"):  # a gets the link, so it must be a note; two PDFs are never paired
            if notes[b].get("pdf"):
                continue
            a, b = b, a
        s = sim(a, b)
        if notes[a]["rel"].split("/")[0] != notes[b]["rel"].split("/")[0]:
            s *= bonus  # cross-folder links are the surprising ones
        scored.append((s, a, b))
    scored.sort(reverse=True)
    out, per = [], Counter()
    ent = lambda n: notes[n]["rel"].startswith(c["entities"] + "/")
    for s, a, b in scored:
        if s < floor:
            break
        if ent(a) or ent(b):
            continue
        if per[a] >= 2 or per[b] >= 2:
            continue
        per[a] += 1
        per[b] += 1
        out.append({"a": a, "b": b, "a_path": notes[a]["rel"], "b_path": notes[b]["rel"], "score": round(s, 3)})
        if notes[b].get("pdf"):
            out[-1]["b_text"] = pdf_text(c, notes[b]["path"]).relative_to(ROOT).as_posix()
        if len(out) >= n:
            break
    out += mention_candidates(c, notes, adj)
    (c["state"] / "candidates.json").write_text(json.dumps(out, indent=1))
    for i, p in enumerate(out):
        tag = f"mention of {p['b']}" if p.get("mention") else f"{p['score']:.3f}"
        print(f"{i:2d}  [{tag}]  {p['a_path']}  <->  {p['b_path']}" + (f"  (PDF text: {p['b_text']})" if p.get("b_text") else ""))
    print(f"\n{len(out)} candidates ({method}) -> {c['state'].relative_to(ROOT)}/candidates.json")
    print(f"Write decisions to {c['state'].relative_to(ROOT)}/links.json")


def mention_candidates(c, notes, adj):
    """Notes that name a person or deadline node without linking it."""
    out = []
    for e, d in notes.items():
        if not d["rel"].startswith(c["entities"] + "/"):
            continue
        names = [e] + [a for a in fm_list_plain(d["fm"], "aliases") if len(a) >= 5]
        for n, nd in notes.items():
            if n == e or e in adj[n] or nd["rel"].startswith(c["entities"] + "/") or nd.get("pdf"):
                continue
            if any(re.search(rf"\b{re.escape(x)}\b", nd["body"]) for x in names):
                out.append({"a": n, "b": e, "a_path": nd["rel"], "b_path": d["rel"], "mention": True})
    return out[:15]


def fm_list_plain(fm, key):
    out, on = [], False
    for line in fm or []:
        if re.match(rf"{key}:", line):
            on = True
            out += [x.strip(' "\'') for x in re.findall(r"\[(.*)\]", line)[0].split(",")] if "[" in line else []
        elif on and line.startswith("  - "):
            out.append(line[4:].strip(' "\''))
        elif on:
            on = False
    return [x for x in out if x]


# ---------- concepts ----------

def body_hash(d):
    return hashlib.sha1(d["body"].encode()).hexdigest()[:12]


def concept_store(c):
    p = c["state"] / "concepts.json"
    return json.loads(p.read_text()) if p.exists() else {}


def concept_notes(c, notes):
    """Notes the model names concepts for: markdown notes outside the entity folders, index notes excluded."""
    return {n: d for n, d in notes.items() if not d.get("pdf") and not is_index(n) and not d["rel"].startswith(c["entities"] + "/")}


def concepts(c, n):
    notes = concept_notes(c, load_notes(c))
    store = concept_store(c)
    todo = [k for k in sorted(notes) if store.get(k, {}).get("h") != body_hash(notes[k])][:n]
    names, count = concept_names(store, notes)
    print("Concept names in use (reuse these spellings):")
    print("  " + ("; ".join(f"{names[k]} ({count[k]})" for k in sorted(count, key=lambda k: (-count[k], k))[:120]) or "none yet"))
    print(f"\n{len(todo)} note{'s' * (len(todo) != 1)} to name concepts for ({sum(1 for k in notes if store.get(k, {}).get('h') == body_hash(notes[k]))} of {len(notes)} current):")
    for k in todo:
        print(f"  {notes[k]['rel']}")
    print(f"\nWrite {c['state'].relative_to(ROOT)}/concepts-new.json")


def concept_names(store, notes):
    """Concept key -> display spelling (the most used one), and key -> number of notes covering it."""
    spell, count = defaultdict(Counter), Counter()
    for n, e in store.items():
        if n in notes:
            for x in {norm(x) for x in e["concepts"]}:
                count[x] += 1
            for x in e["concepts"]:
                spell[norm(x)][x] += 1
    return {k: v.most_common(1)[0][0] for k, v in spell.items()}, count


def apply_concepts(c, items, results):
    notes = concept_notes(c, load_notes(c))
    store = concept_store(c)
    for e in items:
        n, cs = e.get("note"), e.get("concepts", [])
        why = None if n in notes else "unknown note"
        why = why or (None if isinstance(cs, list) and len(cs) <= 8 else "concepts must be a list of at most 8")
        good = []
        for x in cs if not why else []:
            name, quote = (x.get("name") or "").strip(), x.get("quote", "")
            if re.fullmatch(r"[^\[\]|#\n]{3,60}", name) and quoted(quote, notes[n]["text"]):
                good.append(name)
            else:
                results["rejected"].append({"name": f"{n}: {name}", "why": "concept name malformed or quote not in note"})
        if why:
            results["rejected"].append({"name": n, "why": why})
            continue
        store[n] = {"h": body_hash(notes[n]), "concepts": good}  # [] is a valid answer: nothing specific here
        results["concepts"].append(n)
    (c["state"] / "concepts.json").write_text(json.dumps(store, indent=0, ensure_ascii=False, sort_keys=True))


# ---------- ledger ----------

def ledger(c):
    p = c["state"] / "ledger.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def record(c, entry):
    prior = ledger(c)
    entry = {"id": f"w{len(prior) + 1}", "date": TODAY, **entry}
    with open(c["state"] / "ledger.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


# ---------- apply ----------

def read_json(c, name):
    p = c["state"] / name
    if not p.exists():
        return []
    data = json.loads(p.read_text())
    done, i = p.with_suffix(f".{TODAY}.done.json"), 2
    while done.exists():  # a second apply the same day keeps the first day's input
        done, i = p.with_suffix(f".{TODAY}-{i}.done.json"), i + 1
    p.rename(done)
    return data


def apply(c):
    results = {"links": [], "rejected": [], "entities": [], "suggestions": [], "concepts": []}
    apply_entities(c, read_json(c, "entities.json"), results)
    apply_concepts(c, read_json(c, "concepts-new.json"), results)
    notes = load_notes(c)  # reload: new entity nodes can be link targets
    adj = graph(notes)
    added = 0
    for d in read_json(c, "links.json"):
        a, b, rel = d.get("a"), d.get("b"), d.get("relation")
        if rel == "none":
            record(c, {"kind": "judged", "pair": sorted([a, b])})
            continue
        why = (None if a in notes and b in notes else "unknown note")
        why = why or (None if not notes[a].get("pdf") else "a is a PDF; links are written into notes only")
        why = why or (None if rel in RELATIONS else f"bad relation {rel}")
        why = why or (None if b not in adj[a] else "already linked")
        why = why or (None if quoted(d.get("quote_a", ""), notes[a]["text"]) else "quote_a not in note")
        why = why or (None if not any(re.match(rf"{re.escape(rel)}:\s*[^\s\[]", l) for l in notes[a]["fm"] or [])
                      else f"{a} already has a plain {rel}: value")
        why = why or (None if quoted(d.get("quote_b", ""), notes[b]["text"]) else "quote_b not in note")
        stale = d.get("stale")
        why = why or (None if not stale or (rel == "contradicts" and stale in (a, b)) else "stale must be a or b of a contradicts")
        why = why or (None if not stale or not notes[stale].get("pdf") else "stale is a PDF, which weave never edits")
        mention = rel in ("people", "deadlines")  # name-match links: verified by quote, not capped
        why = why or (None if mention or added < c["max_links"] else "nightly cap")
        if why:
            results["rejected"].append({**d, "why": why})
            continue
        p = notes[a]["path"]
        p.write_text(add_to_list(p.read_text(), rel, b))
        adj[a].add(b)
        added += not mention
        extra = {}
        if stale:  # Graphiti-style: the older claim is marked, not deleted
            newer = b if stale == a else a
            sp = notes[stale]["path"]
            sp.write_text(add_to_list(sp.read_text(), "superseded-by", newer))
            extra = {"stale": stale, "newer": newer}
        record(c, {"kind": "judged", "pair": sorted([a, b])})
        results["links"].append(record(c, {"kind": "link", "note": a, "key": rel, "target": b, **extra,
                                           "quote_a": d["quote_a"], "quote_b": d["quote_b"], "reason": d.get("reason", "")}))
    for s in read_json(c, "suggestions.json")[:3]:
        texts = {**{n: d["text"] for n, d in notes.items()}, **evidence_files(c)}
        bad = [x for x in s.get("evidence", []) if not (x.get("note") in texts and quoted(x.get("quote", ""), texts[x["note"]]))]
        if not bad and s.get("evidence"):
            results["suggestions"].append(s)
        else:
            results["rejected"].append({**s, "why": "suggestion evidence not found"})
    last = c["state"] / "last-apply.json"
    prev = json.loads(last.read_text()) if last.exists() else {}
    new = results
    if prev.get("date") == TODAY:
        results = {k: prev.get(k, []) + v for k, v in results.items()}
    last.write_text(json.dumps({"date": TODAY, **results}, indent=1))
    with open(c["state"] / "runs.jsonl", "a") as f:
        f.write(json.dumps({"date": TODAY, "links": len(new["links"]), "rejected": len(new["rejected"]),
                            "suggestions": len(new["suggestions"])}) + "\n")
    judged = {tuple(e["pair"]) for e in ledger(c) if e.get("kind") == "judged"}
    cands = json.loads((c["state"] / "candidates.json").read_text()) if (c["state"] / "candidates.json").exists() else []
    left = [p for p in cands if tuple(sorted([p["a"], p["b"]])) not in judged]
    if left:
        print(f"UNJUDGED: {len(left)} of {len(cands)} candidates have no decision yet. Judge them and run apply again:")
        for p in left:
            print(f"  {p['a']}  <->  {p['b']}")
    print(f"links {len(results['links'])}, entities {len(results['entities'])}, concepts for {len(results['concepts'])} notes, "
          f"suggestions {len(results['suggestions'])}, rejected {len(results['rejected'])}")
    for r in results["rejected"]:
        print("  rejected:", r.get("a") or r.get("name") or r.get("title"), "->", r.get("b", ""), ":", r["why"])


def evidence_files(c):
    out = {}
    for g in c["evidence"]:
        for p in sorted(ROOT.glob(g))[-3:] if "*" in g else [ROOT / g]:
            if p.exists():
                t = p.read_text(errors="replace")
                out[p.name] = out[p.stem] = t
    return out


def evidence_text(c):
    return "\n".join(set(evidence_files(c).values()))


def apply_entities(c, items, results):
    edir = ROOT / c["entities"]
    notes = load_notes(c)
    outside = "\n".join(d["text"] for d in notes.values())  # vault notes, not briefs
    evid = evidence_text(c)
    for e in items:
        kind, name = e.get("kind"), (e.get("name") or "").strip()
        quote, src = e.get("quote", ""), e.get("source", "")
        why = None if kind in ("person", "deadline") and re.fullmatch(r"[\w .,'&()+-]{3,80}", name) else "bad kind or name"
        why = why or (None if quoted(quote, evid) else "quote not in evidence files")
        why = why or (None if not PII.search(quote) else "quote holds contact info")
        if kind == "person":
            why = why or (None if e.get("role", "").lower() in PERSON_ROLES else "role not allowed")
            why = why or (None if name in outside or name.split()[-1] in outside else "name not already in vault")
        if kind == "deadline":
            why = why or (None if re.fullmatch(r"\d{4}-\d{2}-\d{2}", e.get("due", "")) else "no ISO due date")
        links = [t for t in e.get("applies_to", []) if t in notes]
        if why:
            results["rejected"].append({**e, "why": why})
            continue
        folder = edir / ("People" if kind == "person" else "Deadlines")
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / f"{name}.md"
        mention = f'- {TODAY}: "{quote.strip()}" ({src})'
        if p.exists():
            text = p.read_text()
            if kind == "deadline":
                text = set_scalar(text, "due", e["due"])
                if e.get("state") in ("open", "done", "missed", "dropped"):
                    text = set_scalar(text, "state", e["state"])
            for t in links:
                if t not in fm_lists(split_fm(text)[0]).get("applies-to", []):
                    text = add_to_list(text, "applies-to", t)
            if norm(quote) not in norm(text):
                text = text.rstrip("\n") + "\n" + mention + "\n"
            p.write_text(text)
            results["entities"].append(record(c, {"kind": "entity-update", "path": p.relative_to(ROOT).as_posix(), "name": name}))
        else:
            p.write_text(entity_note(kind, name, e, links, mention))
            results["entities"].append(record(c, {"kind": "entity-new", "path": p.relative_to(ROOT).as_posix(), "name": name}))


def set_scalar(text, key, value):
    fm, body = split_fm(text)
    if fm is None:
        return text
    fm = [f"{key}: {value}" if re.match(rf"{key}:", l) else l for l in fm]
    return "---\n" + "\n".join(fm) + "\n---" + body


def entity_note(kind, name, e, links, mention):
    q = lambda s: '"' + s.replace('"', "'") + '"'
    fm = [f"created: {TODAY}", "tags:", f"  - {kind}", "status: active", f"kind: {kind}"]
    if kind == "person":
        fm += [f"role: {e['role'].lower()}", f"org: {q(e.get('org', ''))}"]
        if e.get("aliases"):
            fm += ["aliases:"] + [f"  - {q(a)}" for a in e["aliases"]]
        lead = f"{e['role'].capitalize()}, {e.get('org', '')}. {e.get('summary', '')}".strip()
    else:
        fm += [f"due: {e['due']}", f"state: {e.get('state', 'open')}"]
        lead = e.get("summary", "")
    fm += ["applies-to:"] + [f'  - "[[{t}]]"' for t in links] if links else []
    return "---\n" + "\n".join(fm) + f"\n---\n\n# {name}\n\n{lead}\n\n---\n\n## Mentions\n\n{mention}\n"


# ---------- report ----------

def report(c):
    last = c["state"] / "last-apply.json"
    r = json.loads(last.read_text()) if last.exists() else {}
    if r.get("date") != TODAY:
        r = {}
    notes = load_notes(c)
    lines = [f"# Weave report {TODAY}", ""]
    contra = [l for l in r.get("links", []) if l["key"] == "contradicts"]
    if contra:
        lines += ["## Contradictions found", ""] + [f"- [[{l['note']}]] contradicts [[{l['target']}]]: {l['reason']}"
                                               + (f" [[{l['stale']}]] is the older claim, marked superseded by [[{l['newer']}]]: update or retire it?" if l.get("stale") else "")
                                               + f" (undo `{l['id']}`)" for l in contra] + [""]
    due, overdue = [], []
    for n, d in notes.items():
        if fm_scalar(d["fm"], "kind") == "deadline" and fm_scalar(d["fm"], "state") == "open":
            day = fm_scalar(d["fm"], "due")
            gap = (dt.date.fromisoformat(day) - dt.date.today()).days
            item = (day, n, fm_lists(d["fm"]).get("applies-to", []))
            (overdue if gap < 0 else due if gap <= 14 else []).append(item)
    if overdue or due:
        lines += ["## Deadlines", ""]
        lines += [f"- OVERDUE {d}: [[{n}]], done or missed?" for d, n, _ in sorted(overdue)]
        lines += [f"- {d}: [[{n}]]" + (f" (for {', '.join(f'[[{t}]]' for t in a)})" if a else "") for d, n, a in sorted(due)]
        lines.append("")
    if r.get("suggestions"):
        lines += ["## Suggestions (say yes to act)", ""]
        for s in r["suggestions"]:
            ev = "; ".join(f'[[{x["note"]}]]: "{x["quote"][:120]}"' for x in s["evidence"])
            lines.append(f"- **{s.get('type', 'idea')}**: {s.get('text', '')} Evidence: {ev}")
        lines.append("")
    content = [l for l in r.get("links", []) if l["key"] not in ("contradicts", "people", "deadlines")]
    if content:
        lines += ["## Links added", ""] + [f"- `{l['id']}` [[{l['note']}]] {l['key']} [[{l['target']}]]: {l['reason']}" for l in content] + [""]
    by_node = defaultdict(list)
    for l in r.get("links", []):
        if l["key"] in ("people", "deadlines"):
            by_node[l["target"]].append(f"[[{l['note']}]] `{l['id']}`")
    if by_node:
        lines += ["## Linked to people and deadlines", ""] + [f"- [[{t}]] from {', '.join(v)}" for t, v in by_node.items()] + [""]
    if r.get("entities"):
        lines += ["## Nodes", ""] + [f"- `{e['id']}` {'new' if e['kind'] == 'entity-new' else 'updated'}: [[{e['name']}]]" for e in r["entities"]] + [""]
    st = link_stats(c, notes)
    lines.append(f"Undo any line: `python3 .claude/skills/weave/scripts/weave.py undo <id>`. Rejected by the checks: {len(r.get('rejected', []))}. "
                 f"All time: {st['kept']} of {st['added']} links kept ({st['undone']} undone, {st['by_hand']} removed by hand).")
    (c["state"] / "Weave Report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    export_graph(c)


# ---------- graph: export, query, stats ----------

def edges(notes):
    """Every (source, type, target) edge: typed frontmatter keys, then any other wikilink as `links`.

    All typed edges go in before any plain one, and notes are walked in name order, so a plain link is
    dropped whenever a typed edge or the reverse plain link already joins the pair, whatever the file order."""
    out = {}
    for n in sorted(notes):
        lists = fm_lists(notes[n]["fm"])
        for key in TYPED:
            for t in lists.get(key, []):
                if t in notes and t != n:
                    out.setdefault((n, t), key)
    for n in sorted(notes):
        for t in LINK.findall(notes[n]["text"]):
            t = t.strip()
            if t in notes and t != n and (t, n) not in out:
                out.setdefault((n, t), "links")
    return [(a, k, b) for (a, b), k in out.items()]


def inferred(c):
    """Edges weave wrote and nobody undid (the model judged them): (source, type, target)."""
    led = ledger(c)
    undone = {e["of"] for e in led if e.get("kind") == "undo"}
    out = set()
    for e in led:
        if e.get("kind") == "link" and e["id"] not in undone:
            out.add((e["note"], e["key"], e["target"]))
            if e.get("stale"):
                out.add((e["stale"], "superseded-by", e["newer"]))
    return out


def full_graph(c):
    """Notes and PDFs, plus concept nodes from concepts.json; every edge with its provenance.

    EXTRACTED: written in a file by hand (body wikilinks, `related`, typed keys you added yourself).
    INFERRED: judged by the model (links weave wrote, and every concept edge)."""
    notes = load_notes(c)
    es = edges(notes)
    store = concept_store(c)
    names, count = concept_names(store, notes)
    lower = {n.lower(): n for n in notes}
    for k, name in names.items():
        if count[k] < c["concept_min"] and k not in lower:
            continue
        node = lower.get(k)
        if not node:  # a concept that is not already a note becomes a node of its own
            node = name
            notes[node] = {"path": None, "rel": "", "fm": ["kind: concept"], "body": "", "text": "", "concept": True}
        for n, e in store.items():
            if n in notes and n != node and k in {norm(x) for x in e["concepts"]}:
                es.append((n, "covers", node))
    inf = inferred(c) | {e for e in es if e[1] == "covers"}
    return notes, [(a, k, b, "inferred" if (a, k, b) in inf else "extracted") for a, k, b in es]


def neighbors(notes, es=None):
    """note -> [(type as read from this note, other note, provenance)], inverse names on incoming edges."""
    nb = defaultdict(list)
    for a, k, b, *conf in es or edges(notes):
        conf = conf[0] if conf else "extracted"
        nb[a].append((k, b, conf))
        nb[b].append((INVERSE[k], a, conf))
    return nb


def is_index(name):
    """Index notes ("Research index", "index") list everything, so they are hidden from the graph view and paths."""
    return re.search(r"\bindex\b", name, re.I) is not None


def resolve(notes, name):
    if name in notes:
        return name
    low = {n.lower(): n for n in notes}
    for n, d in notes.items():
        for a in fm_list_plain(d["fm"], "aliases"):
            low.setdefault(a.lower(), n)
    if name.lower() in low:
        return low[name.lower()]
    hits = [n for n in notes if name.lower() in n.lower()]
    if len(hits) == 1:
        return hits[0]
    hits = hits or difflib.get_close_matches(name, notes, n=5, cutoff=0.5)
    sys.exit(f"no note named {name!r}" + (". Did you mean: " + "; ".join(hits[:8]) if hits else ""))


def describe(notes, n, nb, typed_only=False):
    d = notes[n]
    info = [x for x in [d["rel"]] if x] + [f"{k} {v}" for k in ("kind", "role", "org", "due", "state") if (v := fm_scalar(d["fm"], k))]
    lines = [f"# {n}  ({', '.join(info)})"]
    groups = defaultdict(list)
    for k, o, conf in nb[n]:
        groups[k].append(o + (" [inferred]" if conf == "inferred" else ""))
    order = list(INVERSE) + list(INVERSE.values())
    for k in sorted(groups, key=lambda k: (k in ("links", "linked-from"), order.index(k))):
        if typed_only and k in ("links", "linked-from"):
            continue
        lines.append(f"  {k}: " + "; ".join(sorted(set(groups[k]))))
    return "\n".join(lines)


def query_node(c, name):
    notes, es = full_graph(c)
    n = resolve(notes, name)
    print(describe(notes, n, neighbors(notes, es)))
    print("  ([inferred] = judged by the model; unmarked = written in the files by hand)")


def query_path(c, a, b):
    notes, es = full_graph(c)
    a, b = resolve(notes, a), resolve(notes, b)
    nb = neighbors(notes, es)
    hubs = {n for n, v in nb.items() if len({o for _, o, _ in v}) > c["hub_degree"] or is_index(n)} - {a, b}
    prev, q = {a: None}, deque([a])
    while q and b not in prev:
        x = q.popleft()
        # hand-written edges first, so the path found is the best-attested one among the shortest
        for k, y, conf in sorted(nb[x], key=lambda e: e[2] == "inferred"):
            if y not in prev and y not in hubs:
                prev[y] = (x, k, conf)
                q.append(y)
    if b not in prev:
        sys.exit(f"no path from {a} to {b} that avoids hub notes ({len(hubs)} hubs skipped)")
    steps, confs, x = [], [], b
    while prev[x]:
        p, k, conf = prev[x]
        steps.append(f"{p}  --{k}-->  {x}" + ("  [inferred]" if conf == "inferred" else ""))
        confs.append(conf)
        x = p
    print(f"{len(steps)} steps (hubs with more than {c['hub_degree']} links and index notes skipped):")
    print("\n".join("  " + s for s in reversed(steps)))
    print(f"path confidence: {'INFERRED' if 'inferred' in confs else 'EXTRACTED'} (its weakest hop)")


def query_search(c, text, k, semantic=True):
    notes = load_notes(c)
    bodies = clean_bodies(notes)
    emb = embeddings(c, notes, bodies) if semantic else None
    if emb:
        qv = [float(x) for x in next(iter(embed_model(c).query_embed([text])))]
        score = {n: dot(qv, v) for n, v in emb.items()}
    else:
        words = [w for w in WORD.findall(text.lower()) if w not in STOP]
        has = {n: set(WORD.findall(f"{n}\n{b}".lower())) for n, b in bodies.items()}
        df = Counter(w for ws in has.values() for w in ws)
        score = {n: sum(math.log(1 + len(notes) / df[w]) for w in words if w in ws) for n, ws in has.items()}
    full, es = full_graph(c)
    nb = neighbors(full, es)
    print(f"Top {k} for {text!r} ({'embeddings' if emb else 'tf-idf'}):\n")
    for n in sorted(score, key=score.get, reverse=True)[:k]:
        print(describe(full, n, nb, typed_only=True).replace("# ", f"# {score[n]:.2f}  ", 1))
        plain = sorted({o for t, o, _ in nb[n] if t in ("links", "linked-from")})
        if plain:
            print(f"  links: {len(plain)} note{'s' * (len(plain) > 1)}, e.g. " + "; ".join(plain[:4]))
        print()


def communities(nodes, nb, hubs):
    """Label propagation over non-hub edges; deterministic. Returns node -> community label."""
    label = {n: n for n in nodes}
    for _ in range(20):
        moved = False
        for n in sorted(nodes):
            if n in hubs:
                continue
            cnt = Counter(label[o] for _, o, _ in nb[n] if o not in hubs)
            if cnt:
                best = min(cnt, key=lambda l: (-cnt[l], l))
                if cnt[best] > cnt.get(label[n], 0) and best != label[n]:
                    label[n], moved = best, True
        if not moved:
            break
    return label


def export_graph(c, quiet=True):
    notes, es = full_graph(c)
    nb = neighbors(notes, es)
    deg = {n: len({o for _, o, _ in nb[n]}) for n in notes}
    hubs = {n for n in notes if deg[n] > c["hub_degree"] or is_index(n)}
    label = communities(notes, nb, hubs)
    members = defaultdict(list)
    for n, l in label.items():
        members[l].append(n)
    name = {l: max(m, key=lambda n: (deg[n], n)) for l, m in members.items()}
    kind = lambda n: fm_scalar(notes[n]["fm"], "kind") or "note"
    data = {"built": TODAY, "vault": ROOT.name,
            "nodes": [{"id": n, "path": notes[n]["rel"], "kind": kind(n), "degree": deg[n],
                       "community": name[label[n]], "index": is_index(n), "superseded": bool(fm_lists(notes[n]["fm"]).get("superseded-by")),
                       **({"due": fm_scalar(notes[n]["fm"], "due"), "state": fm_scalar(notes[n]["fm"], "state")} if kind(n) == "deadline" else {})}
                      for n in sorted(notes)],
            "edges": [{"source": a, "target": b, "type": k, "confidence": conf} for a, k, b, conf in es],
            "inverse": INVERSE}
    (c["cache"] / "graph.json").write_text(json.dumps(data, indent=0))
    html = (Path(__file__).parent / "graph.html").read_text()
    (c["cache"] / "graph.html").write_text(html.replace("/*THEME*/", theme_css()).replace("/*DATA*/null", json.dumps(data)))
    if quiet:
        return
    typed = Counter(k for _, k, _, _ in es)
    kinds = Counter(kind(n) for n in notes)
    print(", ".join(f"{k} {v}" for k, v in kinds.most_common()) + f"; {len(es)} edges: " + ", ".join(f"{k} {v}" for k, v in typed.most_common()))
    print(f"edge provenance: {sum(e[3] == 'extracted' for e in es)} extracted, {sum(e[3] == 'inferred' for e in es)} inferred")
    print("hubs (skipped by `query path`; index notes also hidden in graph.html): " + "; ".join(f"{n} ({deg[n]})" for n in sorted(hubs, key=deg.get, reverse=True)))
    big = sorted((m for m in members.values() if len(m) >= 3), key=len, reverse=True)
    print(f"{len(big)} communities of 3+ notes:")
    for m in big[:10]:
        top = sorted(m, key=lambda n: -deg[n])
        print(f"  {len(m):3d}  {top[0]}: " + "; ".join(top[1:5]))
    orphans = sorted(n for n in notes if deg[n] == 0)
    print(f"{len(orphans)} orphans" + (": " + "; ".join(orphans[:10]) if orphans else ""))
    print(f"wrote {(c['cache'] / 'graph.json').relative_to(ROOT)} and graph.html")


def theme_css():
    """Dark block from the current Omarchy theme when present; light block derived from its accent."""
    t = {"background": "#1c1c1e", "dark_background": "#161618", "lighter_background": "#2c2c2e", "foreground": "#f5f5f7",
         "dark_foreground": "#a1a1a6", "muted": "#6e6e73", "accent": "#0a84ff", "magenta": "#bf5af2", "orange": "#ff9f0a", "red": "#ff453a"}
    p = Path("~/.local/state/omarchy/current/theme/colors.toml").expanduser()
    if p.exists():
        t.update({k: v for k, v in tomllib.loads(p.read_text()).items() if isinstance(v, str)})
    rgb = lambda h: [int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lum = lambda h: sum(w * (x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4) for w, x in zip((0.2126, 0.7152, 0.0722), rgb(h)))
    on = lambda h: "#000" if lum(h) > 0.18 else "#fff"

    def darken(h):
        while (1.05) / (lum(h) + 0.05) < 4.5:
            h = "#" + "".join(f"{int(x * 255 * 0.92):02x}" for x in rgb(h))
        return h
    light = darken(t["accent"])
    dark = (f"--bg:{t['background']};--bg-recessed:{t['dark_background']};--bg-elevated:{t['lighter_background']};"
            f"--label:{t['foreground']};--label-2:{t['dark_foreground']};--label-3:{t['muted']};--tint:{t['accent']};"
            f"--on-tint:{on(t['accent'])};--separator:rgb(255 255 255/.1);--fill:rgb(255 255 255/.06);"
            f"--fill-pressed:rgb(255 255 255/.12);--thumb:color-mix(in srgb,{t['foreground']} 32%,{t['background']});--cat-1:{t['magenta']};--cat-2:{t['orange']};--danger:{t['red']};color-scheme:dark;")
    return (f":root{{--bg:#fff;--bg-recessed:#f5f5f7;--bg-elevated:#fff;--label:#1d1d1f;--label-2:#6e6e73;--label-3:#86868b;"
            f"--tint:{light};--on-tint:{on(light)};--separator:rgb(0 0 0/.1);--fill:rgb(0 0 0/.04);--fill-pressed:rgb(0 0 0/.08);--thumb:#fff;"
            f"--cat-1:{darken(t['magenta'])};--cat-2:{darken(t['orange'])};--danger:{darken(t['red'])};color-scheme:light}}\n"
            f"@media (prefers-color-scheme: dark){{:root:not([data-theme=light]){{{dark}}}}}\n:root[data-theme=dark]{{{dark}}}")


def link_stats(c, notes):
    led = ledger(c)
    undone = {e["of"] for e in led if e.get("kind") == "undo"}
    per = defaultdict(Counter)
    for e in led:
        if e.get("kind") != "link":
            continue
        s = per[e["key"]]
        s["added"] += 1
        if e["id"] in undone:
            s["undone"] += 1
        elif e["note"] not in notes or e["target"] not in fm_lists(notes[e["note"]]["fm"]).get(e["key"], []):
            s["by_hand"] += 1
        else:
            s["kept"] += 1
    tot = sum(per.values(), Counter())
    return {"added": tot["added"], "kept": tot["kept"], "undone": tot["undone"], "by_hand": tot["by_hand"], "per": per,
            "judged": len({tuple(e["pair"]) for e in led if e.get("kind") == "judged"})}


def stats(c):
    st = link_stats(c, load_notes(c))
    print(f"{st['judged']} pairs judged, {st['added']} linked ({st['added'] / max(st['judged'], 1):.0%}).")
    print(f"{'relation':12} {'added':>5} {'kept':>5} {'undone':>6} {'by hand':>7}")
    for k, s in sorted(st["per"].items(), key=lambda x: -x[1]["added"]):
        print(f"{k:12} {s['added']:5d} {s['kept']:5d} {s['undone']:6d} {s['by_hand']:7d}")
    p = c["state"] / "runs.jsonl"
    runs = [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []
    if runs:
        lk, rj = sum(r["links"] for r in runs), sum(r["rejected"] for r in runs)
        print(f"{len(runs)} apply runs: {rj} of {lk + rj} proposals rejected by the checks ({rj / max(lk + rj, 1):.0%}).")
    print("Undone or removed by hand = the model was wrong. A relation above ~20% needs a stricter rule in SKILL.md.")


# ---------- undo ----------

def undo(c, wid):
    e = next((x for x in ledger(c) if x["id"] == wid), None)
    if not e:
        sys.exit(f"no ledger entry {wid}")
    if e["kind"] == "link":
        p = load_notes(c)[e["note"]]["path"]
        p.write_text(remove_from_list(p.read_text(), e["key"], e["target"]))
        if e.get("stale"):
            sp = load_notes(c)[e["stale"]]["path"]
            sp.write_text(remove_from_list(sp.read_text(), "superseded-by", e["newer"]))
    elif e["kind"] == "entity-new":
        (ROOT / e["path"]).unlink(missing_ok=True)
    else:
        sys.exit(f"{wid} is a {e['kind']}; undo it by hand")
    record(c, {"kind": "undo", "of": wid})
    print(f"undid {wid}")


def entities(c):
    for n, d in sorted(load_notes(c).items()):
        if d["rel"].startswith(c["entities"] + "/"):
            k = fm_scalar(d["fm"], "kind")
            extra = fm_scalar(d["fm"], "due") if k == "deadline" else fm_scalar(d["fm"], "role")
            print(f"{k:8} {n}  ({extra}, {fm_scalar(d['fm'], 'state') or ''})")


# ---------- MCP server ----------

GUARDED = ("archive", "raw", ".obsidian")  # never served unless include or pdfs names the folder (or a subfolder)
CAPTURE = threading.Lock()


def mcp_config(vault):
    """Config for serving `vault`: weave.toml as usual, plus the guarded folders excluded unless the config names them."""
    global ROOT
    ROOT = Path(vault).expanduser().resolve()
    if not ROOT.is_dir():
        sys.exit(f"no vault at {ROOT}")
    c = config()
    named = [Path(x).as_posix().strip("/") + "/" for x in c["include"] + c["pdfs"]]
    c["guard"] = [(g + "/", [a for a in named if a.startswith(g + "/")]) for g in GUARDED]
    return c


def captured(fn, *args):
    """What a printing query prints; its sys.exit message (no such note, no path) comes back as text."""
    buf = io.StringIO()
    with CAPTURE, contextlib.redirect_stdout(buf):
        try:
            fn(*args)
        except SystemExit as e:
            if e.code not in (None, 0):
                return str(e.code)
    return buf.getvalue()


def get_note(c, name, start=1, end=None):
    notes = load_notes(c)
    n = resolve(notes, name)
    lines = notes[n]["text"].splitlines()
    a, b = start, len(lines) if end is None else min(end, len(lines))
    if lines and not 1 <= a <= b:
        sys.exit(f"{n} has lines 1-{len(lines)}; ask for 1 <= start <= end")
    print(f"# {n}  ({notes[n]['rel']}, lines {a}-{b} of {len(lines)})")
    print("\n".join(lines[a - 1:b]))


def mcp_tools(c):
    """The server's tools as plain functions returning text; none of them writes a note."""
    def search(query: str, k: int = 8, keyword: bool = False) -> str:
        """Notes and PDFs closest in meaning to `query` (keyword=True: TF-IDF word match instead), each with its typed links."""
        return captured(query_search, c, query, max(1, min(k, 50)), not keyword)

    def get_note_(name: str, start: int = 1, end: int | None = None) -> str:
        """Full text of one note (or a PDF's extracted text) by name or alias, optionally lines start..end (1-based)."""
        return captured(get_note, c, name, start, end)

    def node(name: str) -> str:
        """Every typed link into and out of one note, with inverse names and [inferred] marks on model-judged edges."""
        return captured(query_node, c, name)

    def path(a: str, b: str) -> str:
        """Shortest chain of links from note a to note b, skipping hub and index notes."""
        return captured(query_path, c, a, b)
    return {"search": search, "get_note": get_note_, "node": node, "path": path}


def serve(c):
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations
    server = MCPServer("weave", instructions="Read-only access to an Obsidian vault and its typed link graph. "
                       "Start with search, then get_note for text, node for links, path for how two notes connect.")
    ro = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
    for name, fn in mcp_tools(c).items():
        server.tool(name=name, annotations=ro)(fn)
    server.run("stdio")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("candidates").add_argument("-n", type=int, default=25)
    sub.add_parser("concepts").add_argument("-n", type=int, default=40)
    for cmd in ("entities", "apply", "report", "stats", "graph"):
        sub.add_parser(cmd)
    sub.add_parser("undo").add_argument("id")
    q = sub.add_parser("query").add_subparsers(dest="mode", required=True)
    q.add_parser("node").add_argument("name")
    qp = q.add_parser("path")
    qp.add_argument("a")
    qp.add_argument("b")
    qs = q.add_parser("search")
    qs.add_argument("text", nargs="+")
    qs.add_argument("-k", type=int, default=8)
    sub.add_parser("mcp").add_argument("--vault", default=".")
    a = ap.parse_args()
    if a.cmd == "mcp":  # launch under `uv run --with "mcp>=2,<3" --with fastembed`; never re-execs
        serve(mcp_config(a.vault))
        return
    c = config()
    if a.cmd == "candidates" or getattr(a, "mode", None) == "search":
        need_fastembed(c)
    if a.cmd == "query":
        {"node": lambda: query_node(c, a.name), "path": lambda: query_path(c, a.a, a.b),
         "search": lambda: query_search(c, " ".join(a.text), a.k)}[a.mode]()
        return
    {"candidates": lambda: candidates(c, a.n), "concepts": lambda: concepts(c, a.n), "entities": lambda: entities(c), "apply": lambda: apply(c),
     "report": lambda: report(c), "undo": lambda: undo(c, a.id), "stats": lambda: stats(c),
     "graph": lambda: export_graph(c, quiet=False)}[a.cmd]()


if __name__ == "__main__":
    main()
