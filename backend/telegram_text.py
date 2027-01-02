"""Convert model Markdown to independent, bounded Telegram HTML messages."""
from html import escape

from markdown_it import MarkdownIt


PARSER = MarkdownIt("commonmark", {"html": False}).enable("strikethrough")
STYLES = {"strong": "b", "em": "i", "s": "s"}


def inline(tokens, heading):
    styles = ["b"] if heading else []
    href = ""
    for token in tokens:
        name, _, action = token.type.partition("_")
        if name in STYLES:
            if action == "open":
                styles.append(STYLES[name])
            else:
                styles.pop()
        elif token.type == "code_inline":
            yield token.content, ("code",)
        elif token.type in ("hardbreak", "softbreak"):
            yield "\n", ()
        elif token.type == "link_open":
            href = token.attrGet("href") or ""
        elif token.type == "link_close":
            # Show the destination instead of letting model output hide a link.
            if href.startswith(("https://", "http://")):
                yield f" ({href})", ()
            href = ""
        elif token.content:
            if token.content == href:
                href = ""
            yield token.content, tuple(dict.fromkeys(styles))


def spans(text):
    lists = []
    heading = False
    prefix = ""
    previous_end = None
    for token in PARSER.parse(text):
        kind = token.type
        if kind == "bullet_list_open":
            lists.append(None)
        elif kind == "ordered_list_open":
            lists.append(token.attrGet("start") or 1)
        elif kind in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif kind == "list_item_open":
            number = lists[-1]
            prefix = "  " * (len(lists) - 1) + ("• " if number is None else f"{number}. ")
            if number is not None:
                lists[-1] += 1
        elif kind == "heading_open":
            heading = True
        elif kind == "heading_close":
            heading = False
        elif kind in ("inline", "code_block", "fence", "hr"):
            start, end = token.map
            if previous_end is not None:
                yield ("\n\n" if start > previous_end else "\n"), ()
            previous_end = end
            if prefix:
                yield prefix, ()
                prefix = ""
            if kind == "inline":
                yield from inline(token.children, heading)
            elif kind == "hr":
                yield "────", ()
            else:
                yield token.content.removesuffix("\n"), ("pre",)


def chunks(text, *, markdown):
    """Return (visible text, optional HTML), closing all tags before a split."""
    if not markdown:
        return [(text[i:i+4000], None) for i in range(0, len(text), 4000)]
    parts = []
    plain, html = [], []
    units = entities = 0

    def flush():
        nonlocal units, entities
        value = "".join(plain)
        if value.strip():
            parts.append((value, "".join(html) if entities else None))
        plain.clear()
        html.clear()
        units = entities = 0

    for content, tags in spans(text):
        while content:
            if units >= 3999 or entities + len(tags) > 90:
                flush()
            room = 4000 - units
            encoded = content[:room].encode("utf-16-le")
            # Ignore a trailing half-surrogate here. The full character stays in content.
            size = len(encoded[:2 * room].decode("utf-16-le", errors="ignore"))
            if size < len(content):
                boundary = content.rfind("\n", size // 2, size)
                if boundary >= 0:
                    size = boundary + 1
            piece, content = content[:size], content[size:]
            units += len(piece.encode("utf-16-le")) // 2
            entities += len(tags)
            plain.append(piece)
            markup = escape(piece, quote=False)
            for tag in reversed(tags):
                markup = f"<{tag}>{markup}</{tag}>"
            html.append(markup)
            if content:
                flush()
    flush()
    return parts or [(text[:4000], None)]
