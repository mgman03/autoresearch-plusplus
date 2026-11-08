#!/bin/sh
# The first tasks, filed by the lead after `arpp init`. Run from this directory:  sh backlog.sh
A="python3 ../../arpp.py --as lead task"
$A "unordered lists: lines starting with '- ' or '* '" --area lists --details "SPEC.md: Unordered list"
$A "ordered lists: lines starting with digits and '. '" --area lists --details "SPEC.md: Ordered list"
$A "links: [text](url), with emphasis allowed in the text" --area inline --details "SPEC.md: Inline"
$A "inline code spans with backticks; nothing inside is formatted" --area inline --details "SPEC.md: Inline"
$A "fenced code blocks, keeping blank lines, with an optional language" --area blocks --details "SPEC.md: Fenced code"
$A "escape & < > everywhere, and quotes in link hrefs" --area escaping --details "SPEC.md: Escaping"
$A "blockquotes: lines starting with '> '" --area blocks --details "SPEC.md: Blockquote"
