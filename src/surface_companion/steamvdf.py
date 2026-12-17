"""Reading and writing Steam's text (VDF) files, just enough to set a game's launch options.

Strings are kept exactly as written (escapes untouched), and a file is only ever rewritten when reading it and writing
it back gives the identical text, so nothing else in it can change.
"""
from __future__ import annotations

Node = list    # [(key, value)] where value is a str or another Node (duplicate keys are kept, in order)


class VdfError(ValueError):
    pass


def _tokens(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "/" and text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif c in "{}":
            yield c
            i += 1
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                raise VdfError("unterminated string")
            yield ("s", text[i + 1:j])
            i = j + 1
        else:
            raise VdfError(f"unexpected {c!r}")


def parse(text: str) -> Node:
    toks = list(_tokens(text))
    pos = 0

    def block() -> Node:
        nonlocal pos
        out: Node = []
        while pos < len(toks):
            t = toks[pos]
            if t == "}":
                pos += 1
                return out
            if not isinstance(t, tuple):
                raise VdfError("expected a key")
            pos += 1
            if pos >= len(toks):
                raise VdfError("key without a value")
            v = toks[pos]
            pos += 1
            if v == "{":
                out.append((t[1], block()))
            elif isinstance(v, tuple):
                out.append((t[1], v[1]))
            else:
                raise VdfError("bad value")
        return out

    root = block()
    return root


def dump(node: Node, depth: int = 0) -> str:
    out = []
    pad = "\t" * depth
    for k, v in node:
        if isinstance(v, list):
            out.append(f'{pad}"{k}"\n{pad}{{\n{dump(v, depth + 1)}{pad}}}\n')
        else:
            out.append(f'{pad}"{k}"\t\t"{v}"\n')
    return "".join(out)


def roundtrips(text: str) -> bool:
    try:
        return dump(parse(text)) == text.replace("\r\n", "\n")
    except VdfError:
        return False


def child(node: Node, key: str, create: bool = False) -> Node | None:
    """The block called `key` (any capitalisation) inside `node`."""
    for k, v in node:
        if k.lower() == key.lower() and isinstance(v, list):
            return v
    if not create:
        return None
    new: Node = []
    node.append((key, new))
    return new


def get(node: Node, key: str) -> str | None:
    for k, v in node:
        if k.lower() == key.lower() and isinstance(v, str):
            return v
    return None


def put(node: Node, key: str, value: str) -> None:
    for i, (k, v) in enumerate(node):
        if k.lower() == key.lower() and isinstance(v, str):
            node[i] = (k, value)
            return
    node.append((key, value))


def remove(node: Node, key: str) -> None:
    node[:] = [(k, v) for k, v in node if not (k.lower() == key.lower() and isinstance(v, str))]
