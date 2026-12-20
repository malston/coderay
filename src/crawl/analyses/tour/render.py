"""Rendering and session-summary formatting for the tour analysis."""
import html
import os
import re
from datetime import date
from typing import NamedTuple

from crawl.core.files import write_text_atomic
from crawl.core.render import markdown_parser
from crawl.core.theme import DARK_TOKENS, HEAD_ASSETS, TOKENS

from crawl.core import safe_read
from crawl.analyses.tour.nodes import (
    BLOCK_JOIN,
    INSTRUCTIONS_DIR,
    block_for,
    target_count,
)

# CommonMark parser. Unlike python-markdown's fenced_code extension, this
# correctly handles fenced code blocks indented inside list items.
_MD = markdown_parser("strikethrough", image=True)


def md_to_html(md_text):
    """Markdown to HTML, plus rewire ```mermaid blocks so the mermaid JS finds them."""
    rendered = _MD.render(md_text)
    # markdown-it produces <pre><code class="language-mermaid">...</code></pre>.
    # mermaid.js looks for <pre class="mermaid">...</pre>. Rewrite.
    return re.sub(
        r'<pre><code class="language-mermaid">(.*?)</code></pre>',
        lambda m: f'<pre class="mermaid">{m.group(1)}</pre>',
        rendered,
        flags=re.DOTALL,
    )


def mermaid_label(s):
    """Mermaid labels have no escape syntax; restrict to characters that can't break out."""
    return re.sub(r'[^\w .,:/()\[\]-]', '', s)[:60]


MERMAID_LEGEND = (
    "Solid arrows are backed by a real import between the files each abstraction claims; "
    "dashed arrows are the model's judgment."
)


def build_mermaid(abstractions, relationships):
    ids = {a["name"]: f"A{i}" for i, a in enumerate(abstractions)}
    lines = ["flowchart TD"]
    for i, a in enumerate(abstractions):
        lines.append(f'    A{i}["{mermaid_label(a["name"])}"]')
    for r in relationships:
        if r["from"] in ids and r["to"] in ids:
            label = mermaid_label(r["label"][:30])
            arrow = "--" if r.get("source") == "EXTRACTED" else "-."
            head = "-->" if r.get("source") == "EXTRACTED" else ".->"
            lines.append(f'    {ids[r["from"]]} {arrow} "{label}" {head} {ids[r["to"]]}')
    return "\n".join(lines)


SHARED_STYLE = """\
  :root { --accent: #0d9488; --accent-soft: #ccfbf1; --accent-ink: #0e6262; }
  body { font-family: var(--font); font-size: 16px; line-height: 1.65;
    color: var(--text); background: var(--bg); margin: 0; -webkit-font-smoothing: antialiased; }
  main { max-width: 820px; margin: 0 auto; padding: 0 24px 64px; }
  h1 { font-size: 1.9rem; font-weight: 800; letter-spacing: -.025em; margin: 1.1em 0 .2em; }
  h2 { font-size: 1.25rem; font-weight: 700; letter-spacing: -.015em; margin: 2em 0 .5em;
    padding-bottom: .3em; border-bottom: 1px solid var(--rule); }
  h3 { font-size: 1.02rem; font-weight: 700; margin: 1.6em 0 .35em; }
  p { margin: .85em 0; color: var(--body-text); }
  ul, ol { padding-left: 1.4em; }
  li { margin: .35em 0; color: var(--body-text); }
  strong { color: var(--text); }
  em { color: var(--body-soft); }
  .muted { color: var(--muted); }
  a { color: var(--accent-ink); text-decoration: none; }
  a:hover { text-decoration: underline; }

  .hero { background: radial-gradient(120% 140% at 50% 0%, #0f766e 0%, #042f2e 70%);
    color: #fff; padding: 46px 20px 42px; text-align: center; }
  .hero-inner { max-width: 1120px; margin: 0 auto; }
  .hero h1 { margin: 12px 0 10px; color: #fff; }
  .hero .sub { font-size: .94rem; color: #99f6e4; margin: 0; line-height: 1.6; }
  .eyebrow { display: inline-flex; align-items: center; gap: 7px; color: #5eead4;
    font-size: .68rem; font-weight: 700; letter-spacing: .18em; text-transform: uppercase; }
  .eyebrow::before { content: ''; width: 16px; height: 2px; background: #2dd4bf; border-radius: 2px; }
  .hero .lens { background: rgba(255,255,255,.16); color: #ccfbf1; }

  pre { padding: 14px 16px; margin: 1.1em 0; }
  pre code { padding: 0; font-size: .84rem; line-height: 1.55; }
  code { font-size: .88em; padding: 1px 5px; }
  pre.mermaid { background: var(--surface); color: var(--text); border: 1px solid var(--rule);
    border-radius: var(--radius); box-shadow: var(--shadow); padding: 18px; text-align: center; }
  pre.mermaid svg { max-width: 100%; height: auto; }
  blockquote { border-left: 3px solid var(--accent); margin: 1.2em 0; padding: .2em 1.1em; color: var(--body-soft); }
  table { margin: 1.2em 0; font-size: .9rem; }
  th, td { padding: 8px 10px; }
  th { font-size: .72rem; text-transform: uppercase; letter-spacing: .04em; }
  .lens { display: inline-block; padding: 2px 9px; background: var(--accent-soft); color: var(--accent-ink);
    border-radius: 999px; font-size: .78rem; font-weight: 600; }
  nav.chapter-nav { margin: 3em 0 0; padding: 1.2em 0 0; border-top: 1px solid var(--rule);
    display: flex; justify-content: space-between; font-size: .92rem; }
  .staleness { font-size: .82rem; }"""


INDEX_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{repo_name} tour</title>
{head_assets}
<style>
{tokens}
{shared_style}
{dark_tokens}
</style>
</head>
<body>
  <header class="hero">
    <div class="hero-inner">
      <span class="eyebrow">Guided tour</span>
      <h1>{repo_name}</h1>
      <p class="sub">Lens: <span class="lens">{lens}</span> &middot; {n_chapters} chapters &middot; {n_files} files analyzed</p>
    </div>
  </header>
  <main>
  <p class="muted staleness">{staleness}</p>
  <p>{summary}</p>

  <h2>Architecture map</h2>
  <pre class="mermaid">
{mermaid}
  </pre>
  <p class="muted">{mermaid_legend}</p>

  <h2>Read in order</h2>
  <ol>
{chapter_list_html}
  </ol>

  <h2>Files the LLM picked</h2>
{reasoning_html}
  <ul class="files">
{files_list_html}
  </ul>
  </main>
</body>
</html>
"""


CHAPTER_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
{head_assets}
<style>
{tokens}
{shared_style}
{dark_tokens}
</style>
</head>
<body>
  <main>
  <p class="muted"><a href="index.html">&larr; {repo_name} tour</a></p>
  <p class="muted staleness">{staleness}</p>
{body_html}
  <nav class="chapter-nav">
    <span>{prev_link}</span>
    <span>{next_link}</span>
  </nav>
  </main>
</body>
</html>
"""


def staleness_disclaimer(generated_at):
    return (
        f"Generated {generated_at} from a snapshot of the code. "
        "May not reflect later changes."
    )


def chapter_html_name(md_name):
    return md_name[:-3] + ".html" if md_name.endswith(".md") else md_name + ".html"


def available_lenses():
    return sorted(p.name[:-3] for p in INSTRUCTIONS_DIR.iterdir() if p.name.endswith(".md"))


def write_text(path, content):
    write_text_atomic(path, content)


def build_related_links(chapter_name, relationships, filenames):
    """Related-chapter links for one chapter, both directions of the Relationship graph.

    Relate validates every edge has a from/to/label string before it reaches shared
    state (crawl/analyses/tour/nodes.py), but an edge naming an abstraction dropped from
    `filenames` by a codebase-budget cut is still possible, so that case is skipped
    rather than raised.
    """
    links = []
    for r in relationships:
        from_name, to_name, label = r["from"], r["to"], html.escape(r["label"][:60])
        if from_name == chapter_name and to_name in filenames:
            href = chapter_html_name(filenames[to_name])
            links.append(f'<li>&rarr; {label} &rarr; <a href="{href}">{html.escape(to_name)}</a></li>')
        elif to_name == chapter_name and from_name in filenames:
            href = chapter_html_name(filenames[from_name])
            links.append(f'<li>&larr; {label} &larr; <a href="{href}">{html.escape(from_name)}</a></li>')
    return links


# What WriteChapters.prep names a chapter: "NN_" and a slug, which slug() lowers
# to [a-z0-9_] and may empty entirely.
_CHAPTER_FILE = re.compile(r"\d+_[a-z0-9_]*\.(?:md|html)")


def clear_chapter_files(out):
    """Delete every chapter file in `out`, for a caller about to write its own.

    A shorter tour, or one narrowed by --include/--exclude, otherwise leaves
    the earlier run's chapters in place: the new index does not link them, and
    a reader opening the directory cannot tell them from this run's
    (coderay-46b.9). All of them, not only the ones the caller will not write,
    since it writes its whole set immediately after.

    Returns the names removed, so the caller can say so.

    A failure between this and the caller's writes leaves the directory holding
    the previous index, linking chapters that are gone. That is an incomplete
    report either way: the caller's own index write is what would have replaced
    it.

    Call this only on a directory crawl named itself. "NN_slug.md" is a shared
    namespace -- numbered notes, ADRs and tutorial steps are written that way
    too -- so in a directory the user chose, a file of that shape is as likely
    to be theirs, and nothing here could tell (PR #143 review). A --out the
    user chose goes through clear_listed_chapter_files instead.
    """
    removed = []
    for name in sorted(os.listdir(out)):
        path = os.path.join(out, name)
        if _CHAPTER_FILE.fullmatch(name) and os.path.isfile(path):
            os.remove(path)
            removed.append(name)
    return removed


# The first line of every index.md write_index_md writes. Nothing the model
# returns can reach line 1, since the repo's own name heads the file after it,
# so an index that does not open with it is not a record of a crawl run: a
# hand-written one, or one from a crawl version that wrote the model's chapter
# names raw, where a newline in one could forge a list entry naming a user's
# file, title and path both (PR review).
INDEX_MARKER = "<!-- crawl tour index: lists the chapter files this run wrote -->"
# One entry of the chapter list write_index_md ends with.
_CHAPTER_ENTRY = re.compile(r"^- \[.*\]\(([^()]+)\)$", re.M)


def clear_listed_chapter_files(out):
    """Delete the chapters an earlier run's index.md in `out` lists, for a
    caller about to write its own into a directory the user chose.

    That index is the only record of what the last run wrote: write_index_md
    runs after write_chapter_files, and run_state_writer has already removed
    manifest.json. A file goes only if the index opens with INDEX_MARKER,
    lists it under its last "## Chapters" heading (the model-written summary
    above can hold links too), and it, or its .html twin, is a chapter-shaped
    regular file directly in `out`. So no file a crawl run did not write is
    touched, which is what clear_chapter_files cannot promise (coderay-2o3.7).

    Returns the names removed, so the caller can say so.
    """
    try:
        with open(os.path.join(out, "index.md"), encoding="utf-8") as f:
            index = f.read()
    except (OSError, UnicodeDecodeError):
        return []
    if not index.startswith(INDEX_MARKER + "\n") or "\n## Chapters\n" not in index:
        return []
    listed = _CHAPTER_ENTRY.findall(index.rsplit("\n## Chapters\n", 1)[1])
    removed = []
    for name in sorted({n for md in listed for n in (md, chapter_html_name(md))}):
        path = os.path.join(out, name)
        if (_CHAPTER_FILE.fullmatch(name) and os.path.isfile(path)
                and not os.path.islink(path)):
            os.remove(path)
            removed.append(name)
    return removed


def write_chapter_files(chapters, repo_name, out, relationships, generated_at):
    """Write each chapter's .md and .html, with prev/next links and a Related section."""
    filenames = {ch["name"]: ch["filename"] for ch in chapters}
    for i, ch in enumerate(chapters):
        write_text(os.path.join(out, ch["filename"]), ch["content"])

        prev_link = (
            f'<a href="{chapter_html_name(chapters[i-1]["filename"])}">&larr; {html.escape(chapters[i-1]["name"])}</a>'
            if i > 0 else "&nbsp;"
        )
        next_link = (
            f'<a href="{chapter_html_name(chapters[i+1]["filename"])}">{html.escape(chapters[i+1]["name"])} &rarr;</a>'
            if i < len(chapters) - 1 else "&nbsp;"
        )
        # Rewrite relative chapter links (as generated by crawl.analyses.tour.nodes.slug())
        # to point at .html files. Scoped to relative links, not e.g. an external
        # https://example.com/README.md the LLM happened to cite.
        body_md = re.sub(
            r'\]\((?!\w+://)([^)]+)\.md\)',
            lambda m: f']({m.group(1)}.html)',
            ch["content"],
        )
        related_links = build_related_links(ch["name"], relationships, filenames)
        related_html = (
            f'<h2>Related</h2>\n<ul>\n{"".join(related_links)}\n</ul>\n' if related_links else ""
        )
        chapter_html = CHAPTER_HTML_TEMPLATE.format(
            title=f'{html.escape(ch["name"])} — {html.escape(repo_name)}',
            head_assets=HEAD_ASSETS, tokens=TOKENS, dark_tokens=DARK_TOKENS,
            shared_style=SHARED_STYLE,
            repo_name=html.escape(repo_name),
            body_html=md_to_html(body_md) + related_html,
            prev_link=prev_link,
            next_link=next_link,
            staleness=html.escape(staleness_disclaimer(generated_at)),
        )
        write_text(os.path.join(out, chapter_html_name(ch["filename"])), chapter_html)


def write_index_md(chapters, repo_name, lens, summary, mermaid, out, generated_at):
    index_md_parts = [
        INDEX_MARKER,
        f"# {repo_name}\n",
        f"_Lens: {lens}_\n",
        f"_{staleness_disclaimer(generated_at)}_\n",
        f"{summary}\n",
        "## Architecture\n",
        f"```mermaid\n{mermaid}\n```\n",
        f"_{MERMAID_LEGEND}_\n",
        "## Chapters\n",
    ]
    for ch in chapters:
        # One line per chapter whatever the model put in the name: the list is
        # what clear_listed_chapter_files reads back (coderay-2o3.7).
        index_md_parts.append(f"- [{' '.join(ch['name'].split())}]({ch['filename']})")
    write_text(os.path.join(out, "index.md"), "\n".join(index_md_parts))


def write_index_html(chapters, repo_name, lens, summary, mermaid, selected_files, selection_reasoning, out, generated_at):
    chapter_list_html = "\n".join(
        f'    <li><a href="{chapter_html_name(ch["filename"])}">{html.escape(ch["name"])}</a></li>'
        for ch in chapters
    )
    files_list_html = "\n".join(
        f'    <li><code>{html.escape(f)}</code></li>' for f in selected_files
    )
    rendered = INDEX_HTML_TEMPLATE.format(
        repo_name=html.escape(repo_name),
        lens=lens,
        n_chapters=len(chapters),
        n_files=len(selected_files),
        summary=html.escape(summary.strip().replace("\n", " ")),
        mermaid=mermaid,
        mermaid_legend=html.escape(MERMAID_LEGEND),
        chapter_list_html=chapter_list_html,
        files_list_html=files_list_html,
        reasoning_html=md_to_html(selection_reasoning),
        head_assets=HEAD_ASSETS, tokens=TOKENS, dark_tokens=DARK_TOKENS,
        shared_style=SHARED_STYLE,
        staleness=html.escape(staleness_disclaimer(generated_at)),
    )
    write_text(os.path.join(out, "index.html"), rendered)


#: What SmartCrawl.post adds around a file, measured rather than restated,
#: plus the separator the bundle puts between two of them. Charged to every
#: block rather than to each gap, so the figure rounds up rather than down.
_BLOCK_CHROME = len(block_for("", "")) + len(BLOCK_JOIN)

#: How much heavier the model's pick is than a size-blind one of the same
#: count. Measured on the four recorded runs whose bundle fit under the
#: budget: 0.8x, 1.8x, 2.1x and 2.4x. Those four rounded up, so it is a
#: central correction and not a bound: one of them runs below 1.0, and the
#: estimate reads low on the largest repository measured. Nothing that has to
#: be safe rests on it -- the refusal prediction takes the ceiling instead.
#: Re-measure the 0.7x-2.3x band quoted in tour's prompt_plan note if this moves.
SELECTION_SKEW = 2.0


class CodebaseEstimate(NamedTuple):
    """What a run would send, and what the figure rests on.

    likely and most differ because two callers want different things: a
    cost figure should be the expectation, and the refusal prediction has
    to be the ceiling. readable and previewed travel with them because a
    number drawn from two files out of two hundred reads exactly as
    confident as one drawn from all of them.
    """
    likely: int
    most: int
    readable: int
    previewed: int


def estimated_codebase_chars(previewed, root, budget, target=None):
    """How many characters of codebase a real run would send.

    A run does not send the repository. SmartCrawl asks the model for
    target_files of them, and SmartCrawl.post bundles those whole, each inside
    a header block, until the budget is spent. Sizing every readable file
    instead put the figure at 1.2x to 5.8x the real bundle across five
    recorded runs, worst on the mid-size ones and closest on a repository big
    enough that both figures were clamped at the budget (coderay-3le).

    Returns what a run is likely to send, and the most it could. Two numbers
    because two callers want different things: a cost figure should be the
    likely one, and the refusal prediction has to be the ceiling. An average
    sits under the real bundle whenever the model picks heavier-than-mean
    files, and a guard whose whole job is to speak before a run is refused
    must not be the thing that stays quiet (coderay-8vk).

    The ceiling is exact: SmartCrawl.exec only accepts indices into the
    files previewed here, so no run can send more than all of them. The
    likely figure is modeled, because which of them the model picks is not
    knowable without asking it.
    """
    sizes = [(len(text), len(os.path.relpath(p, root)))
             for p, text in ((p, safe_read(p)) for p in previewed) if text is not None]
    if not sizes:
        return CodebaseEstimate(0, 0, 0, len(previewed))

    # target_count has a floor of 20, which on a small repository asks for
    # more files than exist. post skips a file it cannot read, so what reads
    # successfully is the ceiling on how many blocks a bundle can hold.
    target = min(target if target is not None else target_count(len(previewed)),
                 len(sizes))
    mean_block = sum(n + path for n, path in sizes) / len(sizes) + _BLOCK_CHROME
    # Skew is what a selection costs. Where the target covers every file there
    # is no selection to be made, so applying it would inflate the one case
    # the estimate can otherwise get exactly right.
    skew = SELECTION_SKEW if target < len(sizes) else 1.0
    whole = sum(n + path for n, path in sizes) + len(sizes) * _BLOCK_CHROME
    # post() tests each block against the budget before adding it, so a bundle
    # never passes it, except that one file over the budget is sent alone when
    # nothing fits: the ceiling is the larger of the two (coderay-op6).
    most = min(whole, max(budget, max(n + path for n, path in sizes) + _BLOCK_CHROME))
    likely = min(budget, whole, target * mean_block * skew)
    return CodebaseEstimate(max(0, int(likely)), max(0, int(most)),
                            len(sizes), len(previewed))

def default_output_dir(repo_path, instructions):
    """Keyed on both repo name and lens, so re-running with a different
    --instructions writes to a separate directory instead of colliding with
    (and leaving orphaned chapter files from) a prior run's output. Anchored
    on the current working directory, not this file's location, so it lands
    in the same place whether crawl is run from an editable checkout or
    installed as a tool."""
    name = os.path.basename(os.path.abspath(repo_path))
    return os.path.join(os.getcwd(), "output", f"{name}-{instructions}-tour")
