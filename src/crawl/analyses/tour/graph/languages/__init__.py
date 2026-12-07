"""One import extractor per language, keyed by file extension.

Every extractor exposes EXTENSIONS and `imports(path, text, selected_files,
root=None)`; `capture_texts` is the tree-sitter scaffold they share, so a
grammar API change is patched in one place."""
from tree_sitter import Parser, Query, QueryCursor


class UnparsableSource(Exception):
    """An extractor's way of saying this file defeated it, rather than that it
    is broken. The line coderay-b9w asks for.

    ExtractGraph counts one of these and says nothing per file, because a file
    the parser cannot read is nobody's fault and nothing to act on. Anything
    else an extractor raises is a BUG in the extractor and is named as one.
    Both used to print the same "Skipping ..." line, which made a regression
    that broke one language entirely look like a slightly lower coverage
    number and nothing else.

    No extractor raises it today, and the reason is worth recording so the next
    reader does not go looking for the call site. tree-sitter does not raise on
    a file it cannot parse: it builds an error-tolerant tree with ERROR nodes,
    the import query matches nothing in them, and the file is covered with no
    edges. `safe_read` decodes strictly as UTF-8 and drops a file that fails,
    so the text an extractor receives always re-encodes. An earlier version of
    this guarded `capture_texts` against decode and recursion failures that the
    PR #189 review showed could not occur, and testing it meant faking the
    tree-sitter API, which tests the fakes rather than the parser.

    It stays because the quiet half needs a way to be quiet: an extractor that
    grows a parse step of its own has somewhere to say "not my bug" without
    ExtractGraph having to guess from the exception class.
    """


def capture_texts(language, query_src, text, capture):
    """The decoded text of every `capture` node the query finds in `text`, in
    source order, so an extractor's edge list is stable run to run."""
    tree = Parser(language).parse(text.encode("utf-8"))
    captures = QueryCursor(Query(language, query_src)).captures(tree.root_node)
    return [node.text.decode("utf-8")
            for node in sorted(captures.get(capture, []), key=lambda n: n.start_byte)]


from . import go, javascript, python, typescript  # noqa: E402  (they import capture_texts from here)

REGISTRY = {}
for _module in (python, javascript, typescript, go):
    for _ext in _module.EXTENSIONS:
        REGISTRY[_ext] = _module
