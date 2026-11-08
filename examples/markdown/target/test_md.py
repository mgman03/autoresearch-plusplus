"""Tests for md.py. Run: python3 -m unittest discover -q"""
import unittest

from md import render


class Basics(unittest.TestCase):
    def test_headings(self):
        self.assertEqual(render("# Title"), "<h1>Title</h1>")
        self.assertEqual(render("### Three"), "<h3>Three</h3>")

    def test_paragraphs(self):
        self.assertEqual(render("one\ntwo"), "<p>one two</p>")
        self.assertEqual(render("a\n\nb"), "<p>a</p>\n<p>b</p>")

    def test_emphasis(self):
        self.assertEqual(render("**b** and *i*"), "<p><strong>b</strong> and <em>i</em></p>")


if __name__ == "__main__":
    unittest.main()
