#!/usr/bin/env python3
"""weave: find unlinked notes that belong together, and write the links a model justified.

Deterministic half of the weave skill. The model reads the candidates, judges them, and writes
JSON; this script validates every claim against the files and is the only thing that edits them.

  weave.py candidates [-n N]   unlinked, related-looking note pairs (prints them, saves state)
  weave.py entities           list people and deadline nodes
  weave.py apply              apply links.json, entities.json, suggestions.json from the state dir
  weave.py report             write the morning report
  weave.py undo ID            reverse one ledger entry
"""
import argparse
import datetime as dt
import json
import math
import re
import sys
import tomllib
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

ROOT = Path.cwd()
TODAY = dt.date.today().isoformat()
RELATIONS = ("uses", "extends", "contradicts", "applies-to", "people", "deadlines")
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
    c["state"] = ROOT / c["state"]
    c["state"].mkdir(parents=True, exist_ok=True)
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
    out, cur = [], None
    for l in fm:
        m = re.match(r"([A-Za-z][\w-]*):", l)
        cur = m.group(1) if m else cur
        if not (cur == key and l.strip() == f'- "[[{target}]]"'):
            out.append(l)
    i = next((n for n, l in enumerate(out) if l == f"{key}:"), None)
    if i is not None and (i + 1 == len(out) or not out[i + 1].startswith("  ")):
        del out[i]
    return "---\n" + "\n".join(out) + "\n---" + body


def load_notes(c):
    notes = {}
    for inc in c["include"]:
        for p in (ROOT / inc).rglob("*.md"):
            rel = p.relative_to(ROOT).as_posix()
            if any(rel.startswith(x) for x in c["exclude"]) or "/." in "/" + rel:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            fm, body = split_fm(text)
            notes[p.stem] = {"path": p, "rel": rel, "fm": fm, "body": body, "text": text}
    return notes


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


def tfidf(notes):
    lines = Counter(l.strip() for d in notes.values() for l in set(d["body"].split("\n")) if len(l.strip()) > 8)
    bodies = {n: "\n".join(l for l in d["body"].split("\n") if lines[l.strip()] < 3) for n, d in notes.items()}
    toks = {n: [w for w in WORD.findall(b.lower()) if w not in STOP] for n, b in bodies.items()}
    df = Counter(w for ws in toks.values() for w in set(ws))
    N = len(notes)
    vecs = {}
    for n, ws in toks.items():
        tf = Counter(w for w in ws if 2 <= df[w] <= 0.3 * N)
        v = {w: (1 + math.log(k)) * math.log(N / df[w]) for w, k in tf.items()}
        s = math.sqrt(sum(x * x for x in v.values())) or 1
        vecs[n] = {w: x / s for w, x in v.items()}
    return vecs


def candidates(c, n):
    notes = load_notes(c)
    adj = graph(notes)
    hubs = {k for k, v in adj.items() if len(v) > c["hub_degree"]}
    vecs = tfidf(notes)
    tried = {tuple(e["pair"]) for e in ledger(c) if e.get("kind") == "judged"}
    scored = []
    for a, b in combinations(sorted(notes), 2):
        if b in adj[a] or (a, b) in tried or (adj[a] - hubs) & (adj[b] - hubs) or shape(a) == shape(b):
            continue
        va, vb = vecs[a], vecs[b]
        if len(va) > len(vb):
            va, vb = vb, va
        s = sum(x * vb.get(w, 0) for w, x in va.items())
        if notes[a]["rel"].split("/")[0] != notes[b]["rel"].split("/")[0]:
            s *= 1.2  # cross-folder links are the surprising ones
        scored.append((s, a, b))
    scored.sort(reverse=True)
    out, per = [], Counter()
    ent = lambda n: notes[n]["rel"].startswith(c["entities"] + "/")
    for s, a, b in scored:
        if s < 0.05:
            break
        if ent(a) or ent(b):
            continue
        if per[a] >= 2 or per[b] >= 2:
            continue
        per[a] += 1
        per[b] += 1
        out.append({"a": a, "b": b, "a_path": notes[a]["rel"], "b_path": notes[b]["rel"], "score": round(s, 3)})
        if len(out) >= n:
            break
    out += mention_candidates(c, notes, adj)
    (c["state"] / "candidates.json").write_text(json.dumps(out, indent=1))
    for i, p in enumerate(out):
        tag = f"mention of {p['b']}" if p.get("mention") else f"{p['score']:.3f}"
        print(f"{i:2d}  [{tag}]  {p['a_path']}  <->  {p['b_path']}")
    print(f"\n{len(out)} candidates -> {c['state'].relative_to(ROOT)}/candidates.json")
    print(f"Write decisions to {c['state'].relative_to(ROOT)}/links.json")


def mention_candidates(c, notes, adj):
    """Notes that name a person or deadline node without linking it."""
    out = []
    for e, d in notes.items():
        if not d["rel"].startswith(c["entities"] + "/"):
            continue
        names = [e] + [a for a in fm_list_plain(d["fm"], "aliases") if len(a) >= 5]
        for n, nd in notes.items():
            if n == e or e in adj[n] or nd["rel"].startswith(c["entities"] + "/"):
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
    p.rename(p.with_suffix(f".{TODAY}.done.json"))
    return data


def apply(c):
    results = {"links": [], "rejected": [], "entities": [], "suggestions": []}
    apply_entities(c, read_json(c, "entities.json"), results)
    notes = load_notes(c)  # reload: new entity nodes can be link targets
    adj = graph(notes)
    added = 0
    for d in read_json(c, "links.json"):
        a, b, rel = d.get("a"), d.get("b"), d.get("relation")
        if rel == "none":
            record(c, {"kind": "judged", "pair": sorted([a, b])})
            continue
        why = (None if a in notes and b in notes else "unknown note")
        why = why or (None if rel in RELATIONS else f"bad relation {rel}")
        why = why or (None if b not in adj[a] else "already linked")
        why = why or (None if quoted(d.get("quote_a", ""), notes[a]["text"]) else "quote_a not in note")
        why = why or (None if quoted(d.get("quote_b", ""), notes[b]["text"]) else "quote_b not in note")
        mention = rel in ("people", "deadlines")  # name-match links: verified by quote, not capped
        why = why or (None if mention or added < c["max_links"] else "nightly cap")
        if why:
            results["rejected"].append({**d, "why": why})
            continue
        p = notes[a]["path"]
        p.write_text(add_to_list(p.read_text(), rel, b))
        adj[a].add(b)
        added += not mention
        record(c, {"kind": "judged", "pair": sorted([a, b])})
        results["links"].append(record(c, {"kind": "link", "note": a, "key": rel, "target": b,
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
    if prev.get("date") == TODAY:
        results = {k: prev.get(k, []) + v for k, v in results.items()}
    last.write_text(json.dumps({"date": TODAY, **results}, indent=1))
    judged = {tuple(e["pair"]) for e in ledger(c) if e.get("kind") == "judged"}
    cands = json.loads((c["state"] / "candidates.json").read_text()) if (c["state"] / "candidates.json").exists() else []
    left = [p for p in cands if tuple(sorted([p["a"], p["b"]])) not in judged]
    if left:
        print(f"UNJUDGED: {len(left)} of {len(cands)} candidates have no decision yet. Judge them and run apply again:")
        for p in left:
            print(f"  {p['a']}  <->  {p['b']}")
    print(f"links {len(results['links'])}, entities {len(results['entities'])}, "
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
                if e.get("state") in ("open", "done", "missed"):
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
        lines += ["## Contradictions found", ""] + [f"- [[{l['note']}]] contradicts [[{l['target']}]]: {l['reason']} (undo `{l['id']}`)" for l in contra] + [""]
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
    lines.append(f"Undo any line: `python3 .claude/skills/weave/scripts/weave.py undo <id>`. Rejected by the checks: {len(r.get('rejected', []))}.")
    (c["state"] / "Weave Report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


# ---------- undo ----------

def undo(c, wid):
    e = next((x for x in ledger(c) if x["id"] == wid), None)
    if not e:
        sys.exit(f"no ledger entry {wid}")
    if e["kind"] == "link":
        p = load_notes(c)[e["note"]]["path"]
        p.write_text(remove_from_list(p.read_text(), e["key"], e["target"]))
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("candidates").add_argument("-n", type=int, default=25)
    sub.add_parser("entities")
    sub.add_parser("apply")
    sub.add_parser("report")
    sub.add_parser("undo").add_argument("id")
    a = ap.parse_args()
    c = config()
    {"candidates": lambda: candidates(c, a.n), "entities": lambda: entities(c), "apply": lambda: apply(c),
     "report": lambda: report(c), "undo": lambda: undo(c, a.id)}[a.cmd]()


if __name__ == "__main__":
    main()
