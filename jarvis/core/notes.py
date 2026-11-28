"""Note frontmatter: read flags safely, render the Jarvis format."""
import json
import re

import yaml

TRUE_WORDS = {"true", "yes", "on", "1", "y"}
FLAGS = ("core", "rule")  # the two guarded flags


def split(text):
    """-> (frontmatter, body, has_frontmatter). Accepts a leading BOM and a closing
    fence at end of file, as Obsidian does."""
    t = text[1:] if text.startswith("\ufeff") else text
    if t.startswith("---\n"):
        end = t.find("\n---\n", 3)
        if end != -1:
            return t[4:end + 1], t[end + 5:], True
        if t.endswith("\n---"):
            return t[4:-3], "", True
    return "", text, False


def join(fm, body, has=True):
    return f"---\n{fm}---\n{body}" if has else body


def meta(text):
    """Parsed frontmatter dict, or None if absent/invalid."""
    fm, _, has = split(text or "")
    if not has:
        return None
    try:
        d = yaml.safe_load(fm)
    except yaml.YAMLError:
        return None
    return d if isinstance(d, dict) else None


def _truthy(v):
    return v is True or str(v).strip().strip("'\"").lower() in TRUE_WORDS


def _any_depth(d, key):
    if isinstance(d, dict):
        return any((k == key and _truthy(v)) or _any_depth(v, key) for k, v in d.items())
    if isinstance(d, list):
        return any(_any_depth(x, key) for x in d)
    return False


def _flag_line(key):
    return re.compile(rf"^[ \t]*[\"']?{key}[\"']?[ \t]*:(.*)$", re.M)


def flag(text, key):
    """True if `key` is truthy at ANY depth of the frontmatter. A reader could take a
    nested `metadata: {core: true}` as core, so the guard must too. Unparseable
    frontmatter is judged line by line and fails closed."""
    fm, _, has = split(text or "")
    if not has:
        return False
    d = meta(text)
    if d is not None:
        return _any_depth(d, key)
    return any(_truthy(m.group(1).split("#", 1)[0]) for m in _flag_line(key).finditer(fm))


def _drop(d, keys):
    if isinstance(d, dict):
        return {k: _drop(v, keys) for k, v in d.items() if k not in keys}
    if isinstance(d, list):
        return [_drop(x, keys) for x in d]
    return d


def strip_flags(text, keys=FLAGS):
    """Remove `keys` at any depth. Parseable frontmatter is rebuilt from the parsed
    YAML (so no syntax trick survives); unparseable frontmatter is moved into the
    body as a code block, so nothing can read it as flags and nothing is lost."""
    fm, body, has = split(text)
    if not has:
        return text
    d = meta(text)
    if d is not None:
        out = join(yaml.safe_dump(_drop(d, set(keys)), sort_keys=False, allow_unicode=True, width=10**6), body)
    else:
        out = "> [!jarvis-guard] Unreadable frontmatter moved here; it can't set flags.\n" + \
              "```yaml\n" + fm + "```\n" + body
    assert not any(flag(out, k) for k in keys), "strip_flags failed"
    return out


def _scalar(s):
    """Plain YAML if it reads back unchanged, else a JSON string (valid YAML)."""
    s = str(s)
    try:
        if "\n" not in s and yaml.safe_load(f"k: {s}") == {"k": s}:
            return s
    except yaml.YAMLError:
        pass
    return json.dumps(s, ensure_ascii=False)


def render(name, description, body, rule=False, core=False, scope=None, sources=(), superseded_by=None):
    """The Jarvis frontmatter (design §3), fields in a fixed order."""
    lines = [f"name: {name}", f"description: {_scalar(description)}"]
    if rule:
        lines.append("rule: true")
    if scope:
        lines.append(f"scope: {scope}")
    if core:
        lines.append("core: true")
    if sources:
        lines.append("sources:")
        lines += [f"  - {s}" for s in sources]
    if superseded_by:
        lines.append(f"superseded_by: {superseded_by}")
    return join("\n".join(lines) + "\n", body if body.startswith("\n") else "\n" + body)
