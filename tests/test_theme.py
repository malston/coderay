"""The visual layer every renderer shares.

The analyses own different page shapes on purpose -- one page of card rails,
a multi-file reading tour, two hand-built data pages -- but they present the
same product, so the fonts, color tokens, code typography and third-party
head tags are defined once in crawl.core.theme and included by all of them.
"""
import json
import pathlib
import re
import urllib.parse

import pytest

from crawl.analyses import ANALYSES

from crawl.analyses.git_history import render as git_history_render
from crawl.analyses.product_intent import render as product_intent_render
from crawl.analyses.tour import render as tour_render
from crawl.core import render, theme


#: A host, with or without a scheme. `//host/x.js` fetches exactly as
#: `https://host/x.js` does, so both count.
_OFF_PAGE = r"(?:https?:)?//"

#: An attribute value, quoted either way or not at all.
_ATTR_VALUE = rf"""(?:"{_OFF_PAGE}[^"]*"|'{_OFF_PAGE}[^']*'|{_OFF_PAGE}[^\s>]*)"""


def _external_refs(html):
    """Script and link tags pointing off this page, whatever the host.

    Broader than _tags, which sees one CDN. Returns the whole tag, because the
    integrity check reads its attributes.
    """
    return re.findall(rf"<(?:script|link)\b[^>]*(?:src|href)={_ATTR_VALUE}[^>]*>",
                      html, re.S)


def network_refs(markup):
    """Every way this markup reaches a host, tag or stylesheet.

    A page fetches from more than script and link. An `<img>` fires on open,
    which is the beacon coderay-q2r.53 is about. And CSS reaches the network
    without a tag at all: every template here ships a <style> block, so an
    @import is the most natural place for a font stylesheet to reappear, and
    it is not a tag so no tag pattern will ever see it (coderay-5cp).

    Page-local references are left alone: a relative path, a data URI and a
    fragment all resolve without a host.
    """
    tags = re.findall(
        rf"<(?:script|link|img|iframe|source|embed|video|audio)\b[^>]*"
        rf"(?:src|href|srcset|poster)={_ATTR_VALUE}[^>]*>",
        markup, re.S)
    # @import takes a bare string as well as url(), and both appear in CSS
    # that no tag pattern reaches.
    css = re.findall(rf"""@import\s+(?:url\(\s*)?["']?{_OFF_PAGE}[^"')\s;]*""", markup, re.S)
    css += re.findall(rf"""url\(\s*["']?{_OFF_PAGE}[^"')\s]*""", markup, re.S)
    return tags + css


def _uncommented(css):
    """css with its /* */ comments removed.

    Every scan below reads either a selector or a declaration, and a comment
    is neither. Left in, the comment above a rule becomes part of that rule's
    selector -- "lands at 1.23:1" contributes a class named `.23`, and a note
    mentioning `.hero` would exempt the rule underneath it from the literal
    scan. A comment inside a block hides the declaration that follows it.
    """
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


# The font stylesheet and the two preconnect hints it needs. Exempt from the
# integrity check below, and only from that one: the css2 endpoint serves
# different @font-face sources per user-agent -- a woff2 URL to a modern
# browser and a /l/font?kit= fallback to an old one -- so a single hash would
# block the stylesheet for some visitors rather than protect them. A preconnect
# opens a connection and fetches nothing, so there is nothing to hash.
FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")


# Every page template that carries a <style> block of its own.
TEMPLATES = {
    "card": render.PAGE,
    "tour/index": tour_render.INDEX_HTML_TEMPLATE,
    "tour/chapter": tour_render.CHAPTER_HTML_TEMPLATE,
    "git-history": git_history_render.HTML_TEMPLATE,
    "product-intent": product_intent_render.HTML_TEMPLATE,
}

# CSS a template reaches through a slot rather than writing inline. Without
# these the color scan below reads nothing at all for the tour, whose whole
# stylesheet arrives through {shared_style}.
SLOT_CSS = {
    "tour/index": tour_render.SHARED_STYLE,
    "tour/chapter": tour_render.SHARED_STYLE,
}


def test_head_assets_loads_the_web_fonts():
    assert "fonts.googleapis.com/css2" in theme.HEAD_ASSETS
    assert "family=Inter" in theme.HEAD_ASSETS
    assert "JetBrains+Mono" in theme.HEAD_ASSETS


def test_head_assets_loads_highlighting_and_diagrams():
    assert "highlight.min.js" in theme.HEAD_ASSETS
    assert "github-dark.min.css" in theme.HEAD_ASSETS
    assert "mermaid.min.js" in theme.HEAD_ASSETS


def test_every_head_asset_is_pinned_and_hash_checked():
    """Every third-party script and stylesheet, whatever the host.

    These pages render diagram labels and code the LLM wrote out of the target
    repository's own files, and one is exactly the artifact someone opens
    without reading it first. A host that swapped a script would run it with
    the page. Checking only the CDN we happen to use today would let a tag
    added from anywhere else ship with no hash at all.
    """
    refs = _external_refs(theme.HEAD_ASSETS)
    assert refs, "HEAD_ASSETS loads nothing; this test no longer guards it"
    checked = 0
    for tag in refs:
        if any(host in tag for host in FONT_HOSTS):
            continue
        checked += 1
        assert "integrity=" in tag, f"no integrity hash on {tag[:120]}"
        assert re.search(r'integrity="sha(?:384|512)-', tag), (
            f"weaker than sha384: {tag[:120]}")
        assert 'crossorigin="anonymous"' in tag, f"integrity without crossorigin: {tag[:120]}"
        assert re.search(r'[@/]\d+\.\d+\.\d+/', tag), f"floating version: {tag[:120]}"
    assert checked, "every head asset was exempted; the allowlist has swallowed the check"


def test_head_assets_initializes_mermaid_at_strict():
    """coderay-q2r.11 was a P1: 'loose' does not sanitize, and every diagram
    label on these pages is LLM-authored from the target repo's own files."""
    assert "securityLevel: 'strict'" in theme.HEAD_ASSETS
    assert "securityLevel: 'loose'" not in theme.HEAD_ASSETS


def test_tokens_define_the_palette_and_code_typography():
    assert ":root" in theme.TOKENS
    assert "--accent" in theme.TOKENS
    assert "'JetBrains Mono'" in theme.TOKENS
    assert "'Inter'" in theme.TOKENS


def test_every_renderer_takes_the_head_and_the_tokens_from_one_place():
    """One definition, five templates. A copy drifts, and only one gets audited.

    The network check is separate, in
    test_no_renderer_reaches_the_network_on_its_own_terms, because it reaches
    past tags into the stylesheet each template ships.
    """
    for label, template in TEMPLATES.items():
        assert "{head_assets}" in template, f"{label} writes its own head"
        assert "{tokens}" in template, f"{label} writes its own palette"


def test_the_shared_tokens_open_every_style_sheet():
    """TOKENS carries defaults every renderer is entitled to override, so a
    renderer rule written above it would lose to the default: an --accent
    override above {tokens} makes every analysis render the same blue.

    Asserting that {tokens} opens the block says that for every override at
    once, whether it is written inline or arrives through a slot. Looking for
    the override itself instead misses the tour, whose stylesheet is entirely
    behind {shared_style}.
    """
    for label, template in TEMPLATES.items():
        assert re.search(r"<style>\s*\{tokens\}", template), (
            f"{label} writes rules before {{tokens}}, where the shared defaults would win")


def test_dark_tokens_redefine_the_surface_palette():
    assert "@media (prefers-color-scheme: dark)" in theme.DARK_TOKENS
    for token in ("--bg", "--surface", "--text", "--rule", "--body-text"):
        assert token in theme.DARK_TOKENS, f"{token} keeps its light value in dark mode"


def test_dark_tokens_leave_the_accent_to_each_renderer():
    """Each renderer sets its own --accent; the dark block must not take it
    back, or every page goes the same color."""
    assert "--accent:" not in theme.DARK_TOKENS


def test_the_dark_block_closes_every_style_sheet():
    """It redefines :root at equal specificity, so order is what decides.

    The invariant is that nothing at all follows it inside <style>: a rule
    written after it, or a slot carrying one, would win instead. Asserting the
    tail is empty checks that directly, rather than naming the slot the block
    has to follow and trusting the name to stay accurate.
    """
    for label, template in TEMPLATES.items():
        assert "{dark_tokens}" in template, f"{label} has no dark mode"
        assert template.index("{tokens}") < template.index("{dark_tokens}"), label
        tail = template.split("{dark_tokens}", 1)[1].split("</style>", 1)[0]
        assert not tail.strip(), (
            f"{label} writes {tail.strip()[:60]!r} after the dark block, which would outrank it")


def test_diagrams_follow_the_color_scheme():
    """A 'neutral' diagram is light artwork; on a dark page it reads as broken."""
    assert "prefers-color-scheme: dark" in theme.HEAD_ASSETS
    assert "'dark' : 'neutral'" in theme.HEAD_ASSETS


# `grey` below is a CSS keyword, not prose: CSS defines both spellings and a
# stylesheet may use either, so the pattern has to match both.
# A color written out rather than taken from a token. The value side covers
# more than hex on purpose: rgba() and the bare keywords are just as fixed, and
# a light one leaves a bright band on a dark page exactly the same way. The
# property side includes border, because a light rule on a dark surface is the
# same defect drawn thinner.
LITERAL_COLOR = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|(?:rgba?|hsla?|oklch|oklab|lab|lch)\([^)]*\)"
    r"|\b(?:white|black|red|silver|gray|grey|whitesmoke|gainsboro|ivory)\b(?!-)")

# Properties whose value may name a color word without painting one.
NOT_A_COLOR_PROPERTY = ("content", "font")


def _literal_in(body):
    """The first literal color in a declaration block, or None.

    Scans values rather than an enumerated property list. Enumerating was
    wrong twice over: it missed background-image, box-shadow, outline and
    every border-*-color longhand, and its lookbehind for custom properties
    happened to blind the same longhands. Skipping --* declarations by name
    and reading whatever is left covers both.

    A url() is dropped from the value rather than skipping the declaration:
    an asset path can spell a color word or carry a # fragment, and the rest
    of `background: url(x) #fff` still has to be read.
    """
    for declaration in body.split(";"):
        if ":" not in declaration:
            continue
        prop, _, value = declaration.partition(":")
        prop = prop.strip()
        if prop.startswith("--") or any(s in prop for s in NOT_A_COLOR_PROPERTY):
            continue
        found = LITERAL_COLOR.search(re.sub(r"url\([^)]*\)", "", value))
        if found:
            return prop, found.group(0)
    return None

# Elements whose color is fixed by design rather than by the scheme.
SCHEME_INDEPENDENT = (".hero", ".eyebrow", ".gc-bar", ".bar-fill", ".tl-era", ".num")
# .gc-bar, .tl-era and .num carry white text; .bar-fill is a saturated bar
# with no text of its own; .hero and .eyebrow sit on a band that is dark in
# both schemes.


def _scheme_independent(selector):
    """Whether a rule is exempt, matching whole class names.

    A substring test reads naturally and exempts far more than it names:
    `.hero` alone would cover `.hero-diagram`, a container for artwork that
    does follow the scheme.
    """
    classes = set(re.findall(r"\.[\w-]+", selector))
    return bool(classes & set(SCHEME_INDEPENDENT))


def test_the_exemptions_all_match_something_that_ships():
    """An entry matching nothing is an exemption nobody can see is stale."""
    live = set()
    for label, template in TEMPLATES.items():
        for sel, _ in _rules(label, template):
            live |= set(re.findall(r"\.[\w-]+", sel))
    unused = sorted(set(SCHEME_INDEPENDENT) - live)
    assert not unused, f"exemptions matching no live selector: {unused}"


def test_the_dark_block_only_redefines_tokens():
    """Four renderers share it, so naming any one renderer's selector there
    puts that renderer's own rule in everyone's stylesheet. Flipping a token
    does the same work and keeps the module's boundary honest."""
    body = _uncommented(theme.DARK_TOKENS).split("{", 1)[1]
    selectors = [" ".join(s.split()) for s, _ in re.findall(r"([^{}]+)\{([^{}]*)\}", body)]
    assert selectors, "the dark block declares nothing"
    for sel in selectors:
        assert sel.endswith(":root"), f"the dark block styles {sel!r} rather than a token"


def test_no_page_hardcodes_a_color_that_dark_mode_cannot_reach():
    """Ink and surfaces both have to come from tokens.

    A literal light value leaves a bright band on a dark page; a literal dark
    one leaves unreadable text on it. Both have happened here, so the check
    runs on every literal rather than on light ones alone.
    """
    for label, template in TEMPLATES.items():
        for sel, body in _rules(label, template):
            # :root declares the tokens; the dark block redefines them there.
            if sel.endswith(":root"):
                continue
            if _scheme_independent(sel):
                continue
            literal = _literal_in(body)
            assert not literal, (
                f"{label}: {sel} hardcodes {literal[1]} for "
                f"{literal[0]}: {' '.join(body.split())}")


def _rules(label, template):
    """Every CSS rule a template ships, inline or through a slot.

    A template writes its literal braces doubled, because it is formatted; CSS
    reached through a slot is substituted as a value and writes them single.
    """
    block = re.search(r"<style>(.*?)</style>", template, re.S)
    inline = _uncommented(block.group(1) if block else "")
    # Drop the template's own slot names so a rule carrying one still parses.
    inline = re.sub(r"\{([a-z_]+)\}", r"\1", inline)
    found = [(s.strip(), b) for s, b in re.findall(r"([^{}]+)\{\{([^{}]*)\}\}", inline)]
    slotted = _uncommented(SLOT_CSS.get(label, ""))
    found += [(s.strip(), b) for s, b in re.findall(r"([^{}]+)\{([^{}]*)\}", slotted)]
    assert len(found) > 10, (
        f"{label}: only {len(found)} rules found, so this check is not reading "
        "the stylesheet -- CSS has probably moved behind a slot")
    return found


def test_flat_ink_matches_the_mix_the_stylesheet_does():
    """The flat value only renders where color-mix is unavailable, so it has to
    land on the same color the @supports rule would have produced."""
    # 60% of #2563eb toward the light #101828, channel by channel.
    assert theme.flat_ink("#2563eb") == "#1d459d"
    assert theme.INK_MIX == 0.60


def test_flat_ink_accepts_the_three_digit_shorthand():
    """CSS allows #abc, and a Theme is free to use it."""
    assert theme.flat_ink("#000") == theme.flat_ink("#000000")
    assert theme.flat_ink("#fff") == theme.flat_ink("#ffffff")


def _relative_luminance(color):
    def channel(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    h = color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = (channel(int(h[i:i + 2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(fg, bg):
    a, b = _relative_luminance(fg), _relative_luminance(bg)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def _mix(a, b, pct):
    def rgb(c):
        h = c.lstrip("#")
        if len(h) == 3:
            h = "".join(x * 2 for x in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "#%02x%02x%02x" % tuple(
        round(x * pct + y * (1 - pct)) for x, y in zip(rgb(a), rgb(b)))


# Every accent that ships, and the surfaces each has to read on.
ACCENTS = {"architecture": "#d97706", "backend": "#4f46e5", "interfaces": "#0d9488",
           "schema": "#6941c6", "history": "#3b82f6", "product": "#3b82f6",
           "tour": "#0d9488", "default": "#2563eb"}
SCHEMES = {"light": {"bg": "#f7f8fa", "surface": "#ffffff", "text": "#101828", "tint": 0.14},
           "dark": {"bg": "#0b0f19", "surface": "#141a27", "text": "#e6e9ef", "tint": 0.22}}
WCAG_AA = 4.5


@pytest.mark.parametrize("name", sorted(ACCENTS))
def test_every_accent_reads_as_text_in_both_schemes(name):
    """--accent is picked to look right as a bar or a fill, and several land
    under AA as small text: schema is 2.63:1 on the dark surface, architecture
    3.00:1 on the light one. --accent-ink is what the renderers set on text,
    so it is the value that has to clear AA."""
    for scheme, s in SCHEMES.items():
        ink = _mix(ACCENTS[name], s["text"], theme.INK_MIX)
        soft = _mix(ACCENTS[name], s["surface"], s["tint"])
        for surface_name, surface in (("bg", s["bg"]), ("surface", s["surface"]),
                                      ("soft tint", soft)):
            got = _contrast(ink, surface)
            assert got >= WCAG_AA, (
                f"{name} ink {ink} on the {scheme} {surface_name} is {got:.2f}:1")


def test_faint_reads_on_the_dark_surfaces():
    """It carries section notes and footers, which are small."""
    faint = re.search(r"--faint:\s*(#[0-9a-fA-F]{3,6})", theme.DARK_TOKENS).group(1)
    for surface in ("#0b0f19", "#141a27"):
        got = _contrast(faint, surface)
        assert got >= WCAG_AA, f"--faint {faint} on {surface} is {got:.2f}:1"


# coderay-2l9. A diagram the model got wrong used to be removed outright. The
# heading and the legend around it stayed, so the tour index showed a caption
# for artwork that was not there and the card family showed an empty framed
# box. Worse, a reader could not tell a dropped diagram from one the page
# never had, so an incomplete report read as a complete one.
FAILED_CLASS = "diagram-failed"


def test_a_diagram_that_cannot_be_rendered_leaves_a_placeholder():
    """Keeping the element is what closes both holes: the tour's heading and
    legend still bracket something, and the card family's box is not empty."""
    assert "el.remove()" not in theme.HEAD_ASSETS, (
        "a removed element orphans the heading and legend around it")
    assert FAILED_CLASS in theme.HEAD_ASSETS


def test_the_placeholder_text_is_fixed_rather_than_taken_from_the_diagram():
    """The diagram source is LLM output over the target repo. textContent does
    not parse markup, but building the notice out of that source would put it
    one refactor away from a sink that does."""
    marker = re.search(r"textContent\s*=\s*(.+)", theme.HEAD_ASSETS)
    assert marker, "nothing sets the placeholder text"
    assert re.match(r"""['"][^'"]+['"];""", marker.group(1).strip()), (
        f"placeholder text is not a literal: {marker.group(1).strip()[:60]}")


def test_the_failed_block_stops_being_a_diagram():
    """It must not keep the mermaid class, or a later pass would try to render
    the placeholder text as a diagram."""
    swap = re.search(r"className\s*=\s*['\"]([\w-]+)['\"]", theme.HEAD_ASSETS)
    assert swap, "the failed block keeps whatever classes it had"
    assert "mermaid" not in swap.group(1)


def test_the_placeholder_is_styled_by_the_shared_layer():
    """One policy for every renderer, so the notice cannot look like four
    different things."""
    assert f".{FAILED_CLASS}" in theme.TOKENS


def test_every_renderer_reaches_the_same_placeholder():
    """coderay-2l9 settled that the tour does not get its own policy. Each
    renderer takes the bootstrap from the shared layer, so none of them can
    quietly choose differently."""
    for label, template in TEMPLATES.items():
        assert "{head_assets}" in template, f"{label} does not take the shared bootstrap"
        assert "el.remove()" not in template, f"{label} drops diagrams on its own terms"


# Everything above reads templates and constants. These read what a browser
# would actually receive, because a template can carry every slot and still
# ship a page with the slot filled empty -- the golden fixtures would catch
# that, but a golden is a change-detector, so a regeneration blesses it.
RENDERED = pathlib.Path(__file__).parent / "fixtures" / "golden"


def _after_the_block(css):
    """Whatever follows the first balanced brace group in css."""
    depth = 0
    for i, ch in enumerate(css):
        depth += (ch == "{") - (ch == "}")
        if depth == 0 and ch == "}":
            return css[i + 1:]
    raise AssertionError("the block never closes")


@pytest.mark.parametrize("name", sorted(p.name for p in RENDERED.iterdir() if p.is_dir()))
def test_every_rendered_page_ships_the_shared_layer(name):
    """Rendered live rather than read off disk, so it holds the renderer itself
    rather than the bytes someone last regenerated."""
    shared = json.loads((RENDERED / name / "shared.json").read_text(encoding="utf-8"))
    page = render.render_html(ANALYSES[name], "toy_repo", shared)
    assert "@media (prefers-color-scheme: dark)" in page, f"{name} ships no dark mode"
    assert "family=Inter" in page, f"{name} ships no web fonts"
    assert "--accent-ink" in page, f"{name} ships no readable accent"
    assert ".diagram-failed" in page, f"{name} ships no placeholder for a failed diagram"


@pytest.mark.parametrize("name", sorted(p.name for p in RENDERED.iterdir() if p.is_dir()))
def test_the_dark_block_is_last_in_every_rendered_page(name):
    """The template order is checked above; this checks it survived rendering,
    since a slot fills with whatever the renderer passes."""
    shared = json.loads((RENDERED / name / "shared.json").read_text(encoding="utf-8"))
    css = re.search(r"<style>(.*?)</style>",
                    render.render_html(ANALYSES[name], "toy_repo", shared), re.S).group(1)
    dark = css.index("@media (prefers-color-scheme: dark)")
    trailing = _after_the_block(css[dark:]).strip()
    assert not trailing, f"{name} writes {trailing[:60]!r} after the dark block"


# Tokens whose light value is deliberately kept in the dark scheme. --accent
# and its derivations belong to each renderer and are handled separately;
# --code-fg is the ink on a block that is dark in both; --good and --stone are
# saturated and read on either surface.
LIGHT_VALUE_HOLDS_IN_DARK = {
    "--accent", "--accent-soft", "--accent-ink", "--code-fg", "--good", "--stone",
}


def _tokens_with_a_color(css):
    """Every custom property in a :root block whose value names a color.

    A declaration ends at a semicolon or at the closing brace: CSS allows the
    last one in a block to drop its semicolon, and requiring it here made the
    last token in every block invisible to the check.
    """
    found = {}
    for name, value in re.findall(r"(--[\w-]+):\s*([^;}]+)", _uncommented(css)):
        if re.search(r"#[0-9a-fA-F]{3,8}|rgba?\(|color-mix\(|var\(--", value):
            found[name] = " ".join(value.split())
    return found


def test_every_color_token_is_answered_by_the_dark_scheme():
    """A token declared light and never redefined ships its light value onto a
    dark page. Naming the ones that matter in a list goes stale the moment a
    token is added; deriving the set from TOKENS does not."""
    light = _tokens_with_a_color(theme.TOKENS)
    dark = _tokens_with_a_color(theme.DARK_TOKENS)
    assert light, "no color tokens found in TOKENS; this check is not reading it"
    missing = sorted(set(light) - set(dark) - LIGHT_VALUE_HOLDS_IN_DARK)
    assert not missing, (
        "these carry a light value into dark mode: "
        + ", ".join(f"{n} ({light[n]})" for n in missing))


def test_the_light_value_allowlist_has_no_stale_entries():
    """An entry naming a token that no longer exists hides the next one."""
    declared = set(_tokens_with_a_color(theme.TOKENS))
    stale = sorted(LIGHT_VALUE_HOLDS_IN_DARK - declared)
    assert not stale, f"allowlist names tokens TOKENS does not declare: {stale}"


def test_a_diagram_block_does_not_inherit_the_code_block_ink():
    """Until mermaid replaces it, a diagram block holds its own source. The
    shared `pre` rule paints ink meant for the dark code background, so on a
    light surface that source is invisible -- and if mermaid never loaded, no
    placeholder is written either, so the reader gets an empty box.

    Both halves of that rule have to move together. Setting the ink alone
    leaves the block on --code-bg, which turns the same defect around: page
    text on the code surface is 1.05:1, no more readable than the inverse.
    """
    shared = re.search(r"pre\.mermaid\s*\{([^}]*)\}", theme.TOKENS)
    assert shared, "pre.mermaid takes its color from the pre rule, which is code-block ink"
    assert "color:" in shared.group(1), (
        "pre.mermaid takes its color from the pre rule, which is code-block ink")
    assert "background" in shared.group(1), (
        "pre.mermaid keeps --code-bg from the pre rule, so page ink lands on the code surface")
    for label, template in TEMPLATES.items():
        for sel, body in _rules(label, template):
            if not sel.endswith("pre.mermaid"):
                continue
            assert not re.search(r"\bcolor:\s*inherit", body), (
                f"{label}: inherit is wrong here -- a diagram inside a hero band "
                "would inherit white")


#: Where a head asset may come from: the hosts we chose, narrowed to the paths
#: the claude.ai artifact viewer's content security policy lets a page load.
#: It allows jsDelivr's /npm/ path but not its /gh/ one, so a report viewed
#: there lost its syntax highlighting (agent-projects-c1f8).
#: Host, then path prefix. The host is compared whole, so a look-alike such
#: as fonts.gstatic.com.evil.example is not taken for Google Fonts.
HEAD_ASSET_PREFIXES = {
    "fonts.googleapis.com": "",
    "fonts.gstatic.com": "",
    "cdn.jsdelivr.net": "/npm/",
    "cdnjs.cloudflare.com": "/ajax/libs/",
}


def _allowed_source(url):
    parts = urllib.parse.urlsplit(url)
    prefix = HEAD_ASSET_PREFIXES.get(parts.hostname)
    return parts.scheme == "https" and prefix is not None and parts.path.startswith(prefix)


def test_every_head_asset_comes_from_a_host_we_chose():
    """A tag from anywhere else would have to be hashed, and the integrity
    check above only knows the hosts it is told about."""
    urls = [re.search(r"""(?:https?:)?//[^"'\s>]+""", tag).group(0)
            for tag in _external_refs(theme.HEAD_ASSETS)]
    assert urls, "HEAD_ASSETS loads nothing; this test no longer guards it"
    for url in urls:
        assert _allowed_source(url), f"unexpected source in the shared head: {url}"


@pytest.mark.parametrize("url", [
    "https://fonts.gstatic.com.evil.example/h.js",
    "https://fonts.googleapis.com.evil.example/css2",
    "https://evil.example/fonts.gstatic.com/h.js",
    "https://cdn.jsdelivr.net/gh/highlightjs/cdn-release@11.9.0/build/highlight.min.js",
    "https://cdnjs.cloudflare.com.evil.example/ajax/libs/x.js",
    "http://cdnjs.cloudflare.com/ajax/libs/x.js",
])
def test_a_source_outside_the_allowed_hosts_and_paths_is_refused(url):
    assert not _allowed_source(url)


@pytest.mark.parametrize("label", sorted(TEMPLATES))
def test_each_template_carries_exactly_one_style_block(label):
    """Every CSS check here reads the first block. A second one is the natural
    way round a rule that says nothing may follow the dark block."""
    assert TEMPLATES[label].count("<style>") == 1, (
        f"{label} has more than one style block, so the checks below read only part of it")


# The tour writes multi-file output from its own functions rather than through
# crawl.core.runner, so its pages are not under fixtures/golden and the
# parametrized checks above do not reach them. It is also the renderer whose
# whole stylesheet arrives through a slot, which makes it the likeliest place
# for one to be filled empty -- the failure those checks exist to catch.
def test_the_rendered_tour_ships_the_shared_layer(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(pathlib.Path(__file__).parent.parent / "scripts")
    from regen_tour_golden import render_into

    render_into(tmp_path)
    pages = sorted(tmp_path.glob("*.html"))
    assert len(pages) >= 3, f"the tour rendered {len(pages)} pages; expected an index and chapters"
    for page in pages:
        html = page.read_text(encoding="utf-8")
        assert "@media (prefers-color-scheme: dark)" in html, f"{page.name} ships no dark mode"
        assert "family=Inter" in html, f"{page.name} ships no web fonts"
        assert ".diagram-failed" in html, f"{page.name} ships no placeholder rule"
        assert "--accent-ink" in html, f"{page.name} ships no readable accent"
        css = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
        assert css.count("@media (prefers-color-scheme: dark)") == 1
        dark = css.index("@media (prefers-color-scheme: dark)")
        assert not _after_the_block(css[dark:]).strip(), (
            f"{page.name} writes rules after the dark block")


def test_a_code_block_is_neutral_before_highlighting_runs():
    """highlight.js adds .hljs to what it processes, so pre code.hljs only
    applies once it has run. A blocked CDN, a failed hash, or simply the
    interval before the load handler fires leaves the block without it, and
    the inline-code rule then paints a light chip inside the dark pre."""
    neutral = re.search(r"\bpre code \{([^}]*)\}", theme.TOKENS)
    assert neutral, "nothing neutralises pre code independently of .hljs"
    assert "background" in neutral.group(1), (
        "pre code does not clear the inline-code chip background")


def test_the_dark_block_declares_only_custom_properties():
    """Selectors are checked above. A plain declaration inside :root is the
    other way a renderer's own rule reaches everyone's stylesheet.

    Comments come out first. Skipping a chunk that opens with one skips the
    declaration behind it too, which is how --faint and --code-bg went
    unchecked and how `/* note */ background: red;` would have passed.
    """
    checked = 0
    for body in re.findall(r":root\s*\{([^{}]*)\}", _uncommented(theme.DARK_TOKENS)):
        for declaration in body.split(";"):
            prop = declaration.partition(":")[0].strip()
            if not prop:
                continue
            checked += 1
            assert prop.startswith("--"), (
                f"the dark block sets {prop!r}, which is a rule rather than a token")
    assert checked > 10, (
        f"only {checked} declarations read; this check is not seeing the dark block")


# coderay-5cp. The check that no renderer declares its own network reference
# matched one shape of one kind of tag. A page reaches the network several
# ways, and CSS is the one that matters most: every template ships a <style>
# block, so @import is the natural place to put a font stylesheet back.
NETWORK_SPELLINGS = [
    ('<script src="https://host/x.js"></script>', "a double-quoted script"),
    ("<script src='https://host/x.js'></script>", "a single-quoted script"),
    ("<script src=https://host/x.js></script>", "an unquoted script"),
    ('<link rel="stylesheet" href="//host/x.css">', "a protocol-relative link"),
    ('<img src="https://host/beacon.png">', "an image, which fires on page open"),
    ('<iframe src="https://host/f"></iframe>', "a frame"),
    ('<style>@import url("https://host/f.css");</style>', "an @import inside CSS"),
    ("<style>.x { background: url(https://host/b.png); }</style>", "a url() inside CSS"),
]


@pytest.mark.parametrize("markup,description", NETWORK_SPELLINGS,
                         ids=[d for _, d in NETWORK_SPELLINGS])
def test_every_way_a_page_reaches_the_network_is_recognized(markup, description):
    """Each of these fetches from a host. A checker that sees only some of them
    reports a page as self-contained when it is not."""
    assert network_refs(markup), f"{description} is not recognized as reaching the network"


def test_a_self_contained_page_is_not_flagged():
    """Relative paths, data URIs and the page's own anchors stay put."""
    for markup in ('<link rel="stylesheet" href="style.css">',
                   '<img src="data:image/png;base64,AAAA">',
                   '<a href="index.html">home</a>',
                   "<style>.x { background: url(#gradient); }</style>",
                   '<script>var u = "https://example.com";</script>'):
        assert not network_refs(markup), f"flagged a page-local reference: {markup}"


def test_no_renderer_reaches_the_network_on_its_own_terms():
    """The shared head is the one place a third-party reference is declared,
    audited and hash-checked. A renderer adding its own puts unhashed code on
    a page that renders the target repository's own text."""
    for label, template in TEMPLATES.items():
        found = network_refs(template)
        assert not found, f"{label} reaches the network itself: {found[0][:90]}"
