"""Lossless markdown merge, used by `git revert` and (Phase 2) sync.

Frontmatter merges key by key. Body edits that don't overlap all apply, even on
adjacent lines (git would conflict). Real clashes keep BOTH versions inside
visible callouts, so nothing is lost and no one has to resolve markers by hand.
git's built-in `merge=union` corrupts frontmatter on revert, so this is needed.
"""
import difflib
import os
import re
import sys

from .notes import join, split

CONFLICT_HDR = "> [!jarvis-conflict] Both versions kept by Jarvis ({why}). Delete the one you don't want."
CONFLICT_ALT = "> [!jarvis-conflict-alt] Other version ({label}):"
CONFLICT_END = "> [!jarvis-conflict-end]"


def _nl(xs):
    return [x if x.endswith("\n") else x + "\n" for x in xs]


def fm_blocks(fm):
    """Top-level YAML keys -> raw text block (key line + indented continuation)."""
    blocks, order, cur = {}, [], None
    for line in fm.splitlines(keepends=True):
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:", line)
        if m and not line.startswith((" ", "\t")):
            cur = m.group(1)
            if cur in blocks:  # duplicate key: keep the text, under a distinct slot
                cur = cur + "\x00dup" + str(len(order))
            blocks[cur] = line
            order.append(cur)
        elif cur is None:
            cur = "\x00pre"
            blocks[cur] = line
            order.append(cur)
        else:
            blocks[cur] += line
    return order, blocks


def _edits(base, new):
    sm = difflib.SequenceMatcher(None, base, new, autojunk=False)
    return [(i1, i2, new[j1:j2]) for t, i1, i2, j1, j2 in sm.get_opcodes() if t != "equal"]


def merge_lines(o, a, b, label_b, why):
    """3-way line merge -> (lines, conflict_count)."""
    allx = sorted([(i1, i2, r, "a") for i1, i2, r in _edits(o, a)] +
                  [(i1, i2, r, "b") for i1, i2, r in _edits(o, b)])
    clusters = []  # groups of overlapping edits
    for e in allx:
        i1, i2 = e[0], e[1]
        if clusters:
            c = clusters[-1]
            same_insert = i1 == i2 and (i1 == c["end"] == c["start"] or i1 == c["start"] == c["end"])
            if i1 < c["end"] or same_insert:
                c["end"] = max(c["end"], i2)
                c["items"].append(e)
                continue
        clusters.append({"start": i1, "end": i2, "items": [e]})

    out, pos, conflicts = [], 0, 0
    for c in clusters:
        out += o[pos:c["start"]]
        s, t = c["start"], c["end"]

        def render(side):
            res, p = [], s
            for i1, i2, r, sd in c["items"]:
                if sd == side:
                    res += o[p:i1] + r
                    p = i2
            return res + o[p:t]

        sides = {x[3] for x in c["items"]}
        if len(sides) == 1:
            out += render(sides.pop())
        else:
            ra, rb = render("a"), render("b")
            if ra == rb:
                out += ra
            elif not ra or not rb:
                # one side deleted the passage, the other edited inside it: honour the
                # deletion for untouched lines, keep only the edited lines (marked).
                kept = [x for x in (ra or rb) if x not in o[s:t]]
                if kept:
                    conflicts += 1
                    who = "the current version" if ra else label_b
                    out += [CONFLICT_HDR.format(why=why) + "\n",
                            f"> The surrounding passage was removed; these lines were edited in {who} and are kept:\n"]
                    out += _nl(kept) + [CONFLICT_END + "\n"]
            else:
                conflicts += 1
                out += [CONFLICT_HDR.format(why=why) + "\n"] + _nl(ra)
                out += [CONFLICT_ALT.format(label=label_b) + "\n"]
                out += _nl(rb) if rb else ["(this passage was deleted in that version)\n"]
                out += [CONFLICT_END + "\n"]
        pos = t
    return out + o[pos:], conflicts


def merge_text(o, a, b, label_b="theirs", why="merge"):
    """-> (merged_text, conflict_count). `a` is the current version."""
    fo, bo, ho = split(o)
    fa, ba, ha = split(a)
    fb, bb, hb = split(b)
    _, ob = fm_blocks(fo)
    ao, ab = fm_blocks(fa)
    bo_, bb_ = fm_blocks(fb)
    fm_out, fm_conf = [], []
    for k in ao + [k for k in bo_ if k not in ab]:
        vo, va, vb = ob.get(k), ab.get(k), bb_.get(k)
        if va == vb or vb == vo:
            v = va
        elif va == vo:
            v = vb
        else:
            v = va if va is not None else vb
            fm_conf.append((k, vb))
        if v is not None:
            fm_out.append(v if v.endswith("\n") else v + "\n")
    body, n = merge_lines(bo.splitlines(True), ba.splitlines(True), bb.splitlines(True), label_b, why)
    if fm_conf:
        n += len(fm_conf)
        if body and not body[-1].endswith("\n"):
            body.append("\n")
        body.append("\n" + CONFLICT_HDR.format(why=why + ", frontmatter") + "\n")
        for k, vb in fm_conf:
            body.append(f"Kept `{k}` as in the current version; other version ({label_b}) had:\n")
            body.append("```yaml\n" + (vb or f"{k}: (absent)\n") + "```\n")
        body.append(CONFLICT_END + "\n")
    return join("".join(fm_out), "".join(body), ha or hb or ho), n


def driver(o_path, a_path, b_path, path, label_a="ours", label_b="theirs"):
    """git merge driver: %O %A %B %P %X %Y. Writes the result into %A."""
    def rd(p):
        return open(p, encoding="utf-8", errors="surrogateescape", newline="").read() if os.path.exists(p) else ""
    why = os.environ.get("JARVIS_MERGE_WHY", "concurrent edits")
    res, n = merge_text(rd(o_path), rd(a_path), rd(b_path), label_b=label_b, why=why)
    with open(a_path, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write(res)
    if n:
        sys.stderr.write(f"jarvis-merge: {path}: {n} conflict(s), both versions kept\n")
    return 0
