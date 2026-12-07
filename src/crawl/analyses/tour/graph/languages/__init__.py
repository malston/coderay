"""One import extractor per language, keyed by file extension.

Every extractor exposes EXTENSIONS and `imports(path, text, selected_files,
root=None)`; `capture_texts` is the tree-sitter scaffold they share, so a
grammar API change is patched in one place."""
from tree_sitter import Parser, Query, QueryCursor


class UnparsableSource(Exception):
    """This file defeated the parser, and no user action would change that.

    The line between the two things an extractor can raise, and the whole of
    coderay-b9w. A failure that is a property of the SOURCE -- bytes that are
    not valid UTF-8 inside a matched node, a tree too deep to walk -- is
    nobody's fault and nothing to act on, so ExtractGraph counts it and says
    nothing per file.

    Anything else an extractor raises is a BUG in the extractor, and
    ExtractGraph says so by name. Both used to print the same "Skipping ..."
    line, which made a regression that broke one language entirely look like a
    slightly lower coverage number and nothing else.
    """


def capture_texts(language, query_src, text, capture):
    """The decoded text of every `capture` node the query finds in `text`, in
    source order, so an extractor's edge list is stable run to run.

    Raises UnparsableSource when the failure belongs to the source. The query
    is compiled OUTSIDE that guard on purpose: a query that will not compile is
    our own broken pattern, not a hard file, and dressing it up as unparsable
    source would hide the one bug this distinction exists to surface.
    """
    query = Query(language, query_src)
    try:
        tree = Parser(language).parse(text.encode("utf-8"))
        captures = QueryCursor(query).captures(tree.root_node)
        nodes = sorted(captures.get(capture, []), key=lambda n: n.start_byte)
        return [node.text.decode("utf-8") for node in nodes]
    except (UnicodeDecodeError, UnicodeEncodeError, RecursionError) as e:
        raise UnparsableSource(f"{type(e).__name__}: {e}") from e


from . import go, javascript, python, typescript  # noqa: E402  (they import capture_texts from here)

REGISTRY = {}
for _module in (python, javascript, typescript, go):
    for _ext in _module.EXTENSIONS:
        REGISTRY[_ext] = _module
