# minimd spec

`render(text: str) -> str` in `md.py` turns Markdown into HTML.

## Blocks
Input is split into blocks at blank lines (except inside fenced code). Each block becomes one
HTML element; the output is the elements joined with "\n" (no trailing newline).

- Heading: `# text` .. `###### text` -> `<h1>text</h1>` .. `<h6>text</h6>`
- Paragraph: consecutive lines joined with one space -> `<p>text</p>`
- Unordered list: every line starts with `- ` or `* ` -> `<ul>\n<li>a</li>\n<li>b</li>\n</ul>`
- Ordered list: every line starts with digits then `. ` -> `<ol>\n<li>a</li>\n</ol>`
- Blockquote: every line starts with `> ` -> `<blockquote>\n<p>lines joined with one space</p>\n</blockquote>`
- Fenced code: a line ```` ``` ```` (optionally followed by a language, e.g. ```` ```py ````) up to the
  next ```` ``` ```` line. Content keeps its lines (joined with "\n"), including blank lines, and gets
  no inline formatting: `<pre><code>content</code></pre>`, or `<pre><code class="language-py">...`
  with a language. A fence may start right after other lines of a block; it ends that block.

## Inline (headings, paragraphs, list items, blockquotes)
- `` `code` `` -> `<code>code</code>`; nothing inside is formatted
- `**bold**` -> `<strong>bold</strong>`, `*italic*` -> `<em>italic</em>`
- `[text](url)` -> `<a href="url">text</a>` (text may contain bold/italic)

## Escaping
Everywhere (text, code, link text): `&` -> `&amp;`, `<` -> `&lt;`, `>` -> `&gt;`.
In a link's href, `"` -> `&quot;` as well. Markdown syntax is never escaped.
