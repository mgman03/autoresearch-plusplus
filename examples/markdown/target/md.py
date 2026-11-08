"""minimd: a small Markdown to HTML renderer. See SPEC.md."""
import re


def inline(text):
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*(.+?)\*", r"<em>\1</em>", text)
    return text


def block(lines):
    m = re.match(r"(#{1,6}) (.*)", lines[0])
    if m and len(lines) == 1:
        n = len(m.group(1))
        return f"<h{n}>{inline(m.group(2))}</h{n}>"
    return f"<p>{inline(' '.join(lines))}</p>"


def render(text):
    blocks, cur = [], []
    for line in text.split("\n"):
        if line.strip():
            cur.append(line)
        elif cur:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return "\n".join(block(b) for b in blocks)
