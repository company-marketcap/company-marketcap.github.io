#!/usr/bin/env python3
"""
Render the site from the JSON sources into public/ (the deploy artifact, gitignored).

Runs build_data.build() first, so one command validates and renders:
    python3 src/generate.py                    # production build
    python3 src/generate.py --include-planned  # also render planned tools (noindex) for template work
    cd public && python3 -m http.server 8811   # preview at http://localhost:8811/

Pages and URLs (flat, every internal link ends in .html):
    /                               home (index.html): the market cap growth calculator (ROOT_TOOL)
    /calculator.html                scientific calculator + topic directory
    /financial-calculators.html     the one category page: a section per subcategory
    /<tool-slug>.html               one page per live tool
    /about.html etc.                info pages, /sitemap.html, /404.html

Templates live in src/templates/. {{INCLUDE:_partial.html}} pulls in a shared partial, then
{{TOKENS}} are filled. Rendering fails on an unknown token (TEMPLATE_TOKENS lists what each
page type gets), so a typo can't ship as literal "{{...}}" text.
"""
import argparse
import hashlib
import html
import json
import re
import shutil
from datetime import date
from pathlib import Path

import build_css
import build_data
import schema

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
TEMPLATES = SRC / "templates"
STATIC = SRC / "static"
OUT = ROOT / "public"

COMMON_TOKENS = {"PAGE_ID", "PAGE_TYPE", "SITE_NAME", "META_TITLE", "META_DESCRIPTION", "CANONICAL_URL",
                 "ROBOTS", "HEAD_EXTRA", "JSON_LD", "SIDEBAR_CATEGORIES", "FOOTER_CATEGORIES",
                 "FOOTER_DESCRIPTION", "YEAR", "AD_TOP", "AD_BOTTOM", "AD_RIGHT_RAIL_TOP", "AD_RIGHT_RAIL", "H1", "SUBTITLE",
                 "SIDEBAR_DESKTOP_CLASSES", "HEADER_NAV_CLASSES"}
AUTHOR_CONFIG = SRC / "config" / "author.json"
DEMOS_CONFIG = SRC / "config" / "demos.json"   # written by utilities/tool_demo/record_demo.py
DEMO_DIR = "/assets/images/demos"
TEMPLATE_TOKENS = {
    "home.html": COMMON_TOKENS | {"AD_IN_FEED", "SIDE_CATEGORIES", "DIRECTORY", "DIRECTORY_COUNT",
                                  "DIRECTORY_HEADING", "DIRECTORY_INTRO", "CONTENT_SECTIONS", "FAQ"},
    "category.html": COMMON_TOKENS | {"BREADCRUMB", "HERO_TILE", "JUMP_LINKS", "DIRECTORY_COUNT", "DIRECTORY",
                                      "CONTENT_SECTIONS", "FAQ", "AUTHOR_BOX"},
    "tool.html": COMMON_TOKENS | {"BREADCRUMB", "SUBCATEGORY_SLUG", "TOOL_CARD", "DISCLAIMER", "AD_IN_FEED",
                                  "CONTENT_SECTIONS", "FAQ", "RELATED_TOOLS", "TOOL_EXTRA_SCRIPTS", "TOOL_SCRIPT",
                                  "AUTHOR_BOX", "TOOL_DEMO"},
    "page.html": COMMON_TOKENS | {"BREADCRUMB", "CONTENT_HTML", "AUTHOR_BOX"},
    "404.html": COMMON_TOKENS | {"POPULAR_TOOLS", "CATEGORY_URL", "SITEMAP_URL"},
}
TOKEN_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
INCLUDE_RE = re.compile(r"\{\{INCLUDE:([\w.-]+)\}\}")
RELATED_COUNT = 6
# Bullet dot before each calculator in the category page cards.
LIST_BULLET = '<span class="mt-[0.6em] size-1.5 shrink-0 rounded-full bg-current opacity-60" aria-hidden="true"></span>'
# Desktop (lg+) sidebar: a sticky column on every page except home, which uses the full width.
# Below lg the sidebar is always the hamburger drawer. Home shows the header links from lg instead.
SIDEBAR_DESKTOP = ("lg:sticky lg:top-16 lg:bottom-auto lg:z-auto lg:h-[calc(100dvh-4rem)] lg:w-60 lg:max-w-none "
                   "lg:shrink-0 lg:translate-x-0 lg:border-r-0 lg:bg-transparent")
SIDEBAR_DESKTOP_HOME = "lg:hidden"
HOME_ID = "home"            # DOM id prefix of the scientific-calculator page
ROOT_TOOL = "market-cap-growth-calculator"   # this tool is the home page: written to index.html, served at /
CALC_SLUG = "calculator"    # the scientific-calculator + topic-directory page, served at /calculator.html
SEARCH_INDEX = "assets/data/calculator-search-index.json"
_OUTBOUND = json.loads((SRC / "config" / "outbound_links.json").read_text(encoding="utf-8"))
OUTBOUND_LINKS = {k: v for k, v in _OUTBOUND.items() if not k.startswith("_")}  # sister-site links
INTRO_OUTBOUND = set(_OUTBOUND.get("_intro", []))  # slugs whose link sits in the intro, not the article

esc = html.escape

# Ad slot geometry, copied from the template's ad-slot markup.
LEADERBOARD = ("728 × 90 or 320 × 100", "h-[100px] w-full max-w-[320px] md:h-[90px] md:max-w-[728px]")
AD_SLOTS = {
    "top": ("ad-top-leaderboard", "Advertisement, top of page", *LEADERBOARD),
    "bottom": ("ad-bottom-leaderboard", "Advertisement, bottom of page", *LEADERBOARD),
    "in_feed": ("ad-in-feed", "Advertisement", *LEADERBOARD),
    "right_rail_top": ("ad-right-rail-rectangle", "Advertisement, right column", "300 × 250", "h-[250px] w-[300px]"),
    "right_rail": ("ad-right-rail-skyscraper", "Advertisement, right column", "300 × 600", "h-[600px] w-[300px]"),
}
# Ad unit pixel sizes: (desktop, mobile) width and height. Leaderboards shrink on phones.
AD_SIZES = {
    "top": ((728, 300), (90, 100)), "bottom": ((728, 300), (90, 100)), "in_feed": ((728, 300), (90, 100)),
    "right_rail_top": ((300, 300), (250, 250)), "right_rail": ((300, 300), (600, 600)),
}
AD_CONFIG = {"client": "", "units": {}}   # filled from site.json in main()
GA_CONFIG = {"id": ""}                    # filled from site.json in main()
GA_LOADER = ('<script async src="https://www.googletagmanager.com/gtag/js?id={id}"></script>\n'
             '  <script>window.dataLayer=window.dataLayer||[];function gtag(){{dataLayer.push(arguments);}}'
             "gtag('js',new Date());gtag('config','{id}');</script>")
CLARITY_CONFIG = {"id": ""}               # filled from site.json in main()
CLARITY_LOADER = ('<script>(function(c,l,a,r,i,t,y){{c[a]=c[a]||function(){{(c[a].q=c[a].q||[]).push(arguments)}};'
                  't=l.createElement(r);t.async=1;t.src="https://www.clarity.ms/tag/"+i;'
                  'y=l.getElementsByTagName(r)[0];y.parentNode.insertBefore(t,y);'
                  '}})(window,document,"clarity","script","{id}");</script>')
ADSENSE_LOADER = '<script async src="https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client={client}" crossorigin="anonymous"></script>'
SEPARATOR_SVG = ('<svg class="breadcrumb-separator" viewBox="0 0 16 16" fill="none" stroke="currentColor" '
                 'stroke-width="2" stroke-linecap="round" aria-hidden="true" focusable="false"><path d="m6 3 5 5-5 5"/></svg>')


# --- URLs --------------------------------------------------------------------------------
def href(slug, anchor=""):
    """Site-relative link. Every page is a flat .html file; the home page is /."""
    path = "/" if slug in ("", ROOT_TOOL) else f"/{slug}.html"
    return path + (f"#{anchor}" if anchor else "")


def url(site, slug):
    return site["base_url"] + href(slug)


def fill(text, site):
    """Placeholders allowed in copy fields."""
    return text.replace("{site}", site["site_name"])


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# --- template engine ---------------------------------------------------------------------
def load_template(name):
    tpl = (TEMPLATES / name).read_text(encoding="utf-8")
    return INCLUDE_RE.sub(lambda m: (TEMPLATES / m.group(1)).read_text(encoding="utf-8").rstrip("\n"), tpl)


def render(template_name, values):
    tpl = load_template(template_name)
    allowed = TEMPLATE_TOKENS[template_name]
    used = set(TOKEN_RE.findall(tpl))
    unknown = used - allowed
    if unknown:
        raise SystemExit(f"{template_name}: unknown token(s) {sorted(unknown)}; allowed: {sorted(allowed)}")
    missing = used - values.keys()
    if missing:
        raise SystemExit(f"{template_name}: no value for {sorted(missing)}")
    page = TOKEN_RE.sub(lambda m: values[m.group(1)], tpl)
    if GA_CONFIG["id"]:
        page = page.replace("</head>", "  " + GA_LOADER.format(id=GA_CONFIG["id"]) + "\n</head>", 1)
    if CLARITY_CONFIG["id"]:
        page = page.replace("</head>", "  " + CLARITY_LOADER.format(id=CLARITY_CONFIG["id"]) + "\n</head>", 1)
    if 'class="adsbygoogle"' in page:
        page = page.replace("</head>", "  " + ADSENSE_LOADER.format(client=AD_CONFIG["client"]) + "\n</head>", 1)
    return page


def json_ld(*objects):
    return "\n  ".join(f'<script type="application/ld+json">{json.dumps(o, ensure_ascii=False)}</script>'
                       for o in objects if o)


S_SCHEMA = [None]  # the build's Schema, set by Site.__init__


def json_ld_graph(nodes, url=None, content_html=""):
    """One <script> holding a linked @graph (see schema.py). With url + content_html, the page's article
    images are added as ImageObject nodes."""
    if url:
        nodes = S_SCHEMA[0].add_images(nodes, url, content_html)
    return f'<script type="application/ld+json">{json.dumps({"@context": "https://schema.org", "@graph": nodes}, ensure_ascii=False)}</script>'


# --- shared components -------------------------------------------------------------------
def render_ad(page_id, slot, suffix=""):
    """An ad slot. With an AdSense unit id in site.json "ad_units" it renders the live unit; without one it
    renders the dashed placeholder showing the slot size."""
    key, label, size, frame = AD_SLOTS[slot]
    name = f"{page_id}-{key}{suffix}"
    unit = AD_CONFIG["units"].get(slot, "")
    if unit:
        width, height = AD_SIZES[slot]
        body = (f'<ins id="{name}-unit" class="adsbygoogle" style="display:inline-block;width:{width[0]}px;height:{height[0]}px" '
                f'data-ad-client="{AD_CONFIG["client"]}" data-ad-slot="{unit}"></ins>\n'
                f'            <script>(function(){{var u=document.getElementById("{name}-unit");'
                f'if(window.innerWidth<768){{u.style.width="{width[1]}px";u.style.height="{height[1]}px";}}'
                f'if(u.offsetParent!==null&&!/^(localhost|127\\.|\\[::1\\])/.test(location.hostname))(adsbygoogle=window.adsbygoogle||[]).push({{}});}})();</script>')
        inner = f'<div id="{name}-frame" class="ad-slot-live" data-ad-container="{name}">\n            {body}\n          </div>'
    else:
        inner = (f'<div id="{name}-frame" class="ad-slot-frame {frame}" data-ad-container="{name}">\n'
                 f'            <!-- Paste the ad unit code for "{key}" here -->\n'
                 f'            <span aria-hidden="true">{size}</span>\n'
                 f'          </div>')
    return (f'<aside id="{name}" class="ad-slot" aria-label="{label}" data-ad-slot-name="{name}" data-ad-size="{size}">\n'
            f'          {inner}\n        </aside>')


def render_breadcrumb(site, page_id, trail):
    """trail: [(name, href_or_None)], last item is the current page."""
    items = []
    for i, (name, link) in enumerate(trail, 1):
        sep = SEPARATOR_SVG if i > 1 else ""
        attrs = (f'id="{page_id}-breadcrumb-item-{i}" class="flex shrink-0 items-center gap-1.5"')
        if i < len(trail):
            body = (f'<a class="breadcrumb-link" href="{link}"><span>{esc(name)}</span></a>')
        else:
            body = (f'<span aria-current="page" class="font-semibold text-ink">{esc(name)}</span>')
        items.append(f'<li {attrs}>{sep}{body}</li>')
    return (f'<nav id="{page_id}-breadcrumb" aria-label="Breadcrumb" data-section="breadcrumb">\n'
            f'          <ol id="{page_id}-breadcrumb-list" class="breadcrumb-list flex items-center gap-1.5 overflow-x-auto whitespace-nowrap text-sm sm:flex-wrap sm:overflow-visible" '
            f'>\n            '
            + "\n            ".join(items) + "\n          </ol>\n        </nav>")


def breadcrumb_ld(site, trail):
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": name, "item": site["base_url"] + link}
        for i, (name, link) in enumerate(trail, 1)]}


def faq_ld(faq):
    if not faq:
        return None
    return {"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": qa["question"],
         "acceptedAnswer": {"@type": "Answer", "text": qa["answer"]}} for qa in faq]}


def render_article_cards(page_id, content):
    """Wrap each H2 section of an article in its own card, like the calculator card above it."""
    if not content:
        return ""
    parts = re.split(r"(?=<h2[\s>])", content)
    cards = []
    for i, part in enumerate(p for p in parts if p.strip()):
        label = ""
        if part.lstrip().startswith("<h2"):
            heading_id = f"{page_id}-guide-heading-{i + 1}"
            part = re.sub(r"<h2(?![^>]*\bid=)", f'<h2 id="{heading_id}"', part, count=1)
            label = f' aria-labelledby="{heading_id}"'
        cards.append(f'<section id="{page_id}-guide-section-{i + 1}" class="panel article-content p-4 sm:p-6"{label}>\n'
                     f'{part.strip()}\n        </section>')
    return (f'<div id="{page_id}-guide" class="space-y-6" data-section="guide">\n        '
            + "\n        ".join(cards) + "\n      </div>")


def render_faq(page_id, heading, faq):
    if not faq:
        return ""
    items = []
    for i, qa in enumerate(faq, 1):
        fid = f"{page_id}-faq-{i}"
        items.append(
            f'<details id="{fid}" class="faq-item" open>'
            f'<summary id="{fid}-summary" class="faq-summary"><h3 id="{fid}-question" class="faq-question">'
            f'{esc(qa["question"])}</h3><span class="faq-marker" aria-hidden="true"></span></summary>'
            f'<div id="{fid}-answer" class="faq-answer"><p>{esc(qa["answer"])}</p></div></details>')
    return (f'<section id="{page_id}-faq-section" class="panel p-4 sm:p-6" aria-labelledby="{page_id}-faq-heading" data-section="faq">\n'
            f'        <h2 id="{page_id}-faq-heading" class="font-display text-[1.625rem] font-bold leading-tight tracking-tight">{esc(heading)}</h2>\n'
            f'        <div id="{page_id}-faq-list" class="mt-5 space-y-3">\n          '
            + "\n          ".join(items) + "\n        </div>\n      </section>")


def render_updated_line(page_id, modified):
    """A visible 'Last updated' line for pages that carry a dateModified in their markup but no author box."""
    return (f'<p id="{page_id}-last-updated" class="text-sm text-ink-muted" data-section="last-updated">'
            f'Last updated <time datetime="{modified}">{schema.long_date(modified)}</time></p>')


def render_author_box(S, page_id, published, modified):
    """Full author box: the same person is content author and fact checker."""
    a = S.author
    link = f'<a class="font-semibold text-ink underline-offset-2 hover:underline" href="{href(a["slug"])}">{esc(a["name"])}</a>'
    return (f'<aside id="{page_id}-author-box" class="panel p-4 sm:p-6" aria-labelledby="{page_id}-author-box-heading" data-section="author-box">\n'
            f'        <h2 id="{page_id}-author-box-heading" class="font-display text-[1.625rem] font-bold leading-tight tracking-tight">About the author</h2>\n'
            f'        <div class="mt-4 flex items-start gap-4">\n'
            f'          <span id="{page_id}-author-avatar" class="flex size-14 shrink-0 items-center justify-center rounded-full bg-ink font-display text-lg font-bold text-surface" aria-hidden="true">{esc(a["initials"])}</span>\n'
            f'          <div class="min-w-0 space-y-2">\n'
            f'            <p id="{page_id}-author-name" class="font-display text-lg font-bold leading-tight">{link}</p>\n'
            f'            <p id="{page_id}-author-title" class="text-sm text-ink-muted">{esc(a["job_title"])}</p>\n'
            f'            <p id="{page_id}-author-bio" class="text-ink-muted">{esc(a["bio"])}</p>\n'
            f'            <ul id="{page_id}-author-roles" class="space-y-1 text-sm" role="list">\n'
            f'              <li><span class="text-ink-muted">{esc(a["content_role"])}:</span> {link}</li>\n'
            f'              <li><span class="text-ink-muted">{esc(a["review_role"])}:</span> {link}. {esc(a["review_note"])}</li>\n'
            f'              <li><span class="text-ink-muted">Published</span> <time datetime="{published}">{schema.long_date(published)}</time>'
            f' <span class="text-ink-muted" aria-hidden="true">&middot;</span> <span class="text-ink-muted">Updated</span> <time datetime="{modified}">{schema.long_date(modified)}</time></li>\n'
            f'            </ul>\n'
            f'            <p class="text-sm"><a id="{page_id}-author-linkedin" class="font-semibold underline underline-offset-2" href="{esc(a["linkedin"])}" rel="me noopener" target="_blank">Unnikrishnan P on LinkedIn</a>'
            f' &middot; <a id="{page_id}-author-profile-link" class="font-semibold underline underline-offset-2" href="{href(a["slug"])}">Full profile</a></p>\n'
            f'          </div>\n        </div>\n      </aside>')


def render_demo(S, tool, inline=False):
    """The tool's animated demo (AVIF from utilities/tool_demo): a card under the calculator, or, with
    inline=True, a bare figure placed inside an article section (see place_demo)."""
    demo = S.demos.get(tool["slug"])
    if not demo:
        return ""
    page_id = tool["slug"]
    figure_class = "my-6" if inline else "panel p-4 sm:p-6"
    return (f'<figure id="{page_id}-demo" class="{figure_class}" data-section="demo">\n'
            f'        <img id="{page_id}-demo-image" class="h-auto w-full rounded-lg border border-line" '
            f'src="{DEMO_DIR}/{page_id}-demo.avif" alt="{esc(demo["alt"])}" width="{demo["width"]}" height="{demo["height"]}" '
            f'loading="lazy" decoding="async">\n'
            f'        <figcaption id="{page_id}-demo-caption" class="mt-3 text-sm text-ink-muted">See how the '
            f'{esc(tool["name"])} works: change the inputs and the {esc(schema.demo_result_phrase(demo["alt"]))} updates instantly. '
            f'Enter your own numbers in the calculator above.</figcaption>\n      </figure>')


_BLOCK_TAG_RE = re.compile(r"<(/?)(p|ul|ol|table|blockquote|details|div|figure|aside|section|dl|pre)\b[^>]*>", re.I)


def place_demo(slug, content, figure):
    """Insert the demo figure at a stable pseudo-random spot inside one of the article's H2 sections.

    The spot is seeded from the slug (hashlib, not hash(), so it is identical on every build) and is always
    a top-level block boundary after the first block of an H2 section, so it never splits a list or table."""
    parts = [p for p in re.split(r"(?=<h2[\s>])", content) if p.strip()]
    seed = int(hashlib.sha256(slug.encode()).hexdigest(), 16)
    spots = []  # (part index, offset) of every top-level block end that is not the section's last
    for i, part in enumerate(parts):
        depth, ends = 0, []
        for m in _BLOCK_TAG_RE.finditer(part):
            depth += -1 if m.group(1) else 1
            if depth == 0 and m.group(1):
                ends.append(m.end())
        spots += [(i, off) for off in ends[:-1]] or ([(i, ends[0])] if ends else [])
    if not spots:
        return content + "\n" + figure
    i, off = spots[seed % len(spots)]
    parts[i] = parts[i][:off] + "\n" + figure + "\n" + parts[i][off:]
    return "".join(parts)


class Site:
    """Shared, per-build view of the data that every page renderer needs."""

    def __init__(self, site, tools, pages):
        self.site, self.tools, self.pages = site, tools, pages
        self.category = pages["category"]
        self.by_slug = {t["slug"]: t for t in tools}
        self.subcats = {s["slug"]: dict(s, group=g) for g in site["nav"] for s in g["subcategories"]}
        self.live_count = sum(1 for t in tools if t["live"])
        self.author = json.loads(AUTHOR_CONFIG.read_text(encoding="utf-8"))
        self.demos = json.loads(DEMOS_CONFIG.read_text(encoding="utf-8")) if DEMOS_CONFIG.exists() else {}
        self.schema = schema.Schema(site, self.author, schema.load_git_dates(ROOT))
        S_SCHEMA[0] = self.schema

    def live_in(self, slugs):
        return [s for s in slugs if self.by_slug[s]["live"]]

    def group_tools(self, group):
        return [t for s in group["subcategories"] for t in s["tools"]]

    def count_line(self, slugs, topics=None):
        live = len(self.live_in(slugs))
        planned = len(slugs) - live
        text = plural(live, "calculator") + (f" in {plural(topics, 'topic')}" if topics else "")
        return text + (f" · {planned} coming soon" if planned else "")

    # --- chrome shared by every page ---
    def sidebar(self, page_id, current_sub=None, on_category=False):
        cat = self.category
        groups = []
        for g in self.site["nav"]:
            links = "".join(
                f'<li><a id="{page_id}-sidebar-sub-link-{s["slug"]}" class="sidebar-sub-link" '
                f'href="{href(cat["slug"], s["slug"])}" data-sub-category-slug="{s["slug"]}"'
                + (' aria-current="true"' if s["slug"] == current_sub else "") + f'>{esc(s["nav_name"])}</a></li>'
                for s in g["subcategories"])
            groups.append(f'<li><p class="sidebar-group-heading">{esc(g["name"])}</p>'
                          f'<ul class="space-y-0.5" role="list">{links}</ul></li>')
        current = ' aria-current="page"' if on_category else (' aria-current="true"' if current_sub else "")
        return (f'                <li><a id="{page_id}-sidebar-link-{cat["slug"]}" href="{href(cat["slug"])}" class="sidebar-link" '
                f'data-main-category-slug="{cat["slug"]}"{current}>'
                f'<span class="sidebar-link-swatch bg-{cat["color"]} dark:bg-{cat["color"]}-ink" aria-hidden="true"></span>'
                f'<span>{esc(cat["name"])}</span><span class="sidebar-link-count"><span class="sr-only">, </span>'
                f'{self.live_count}<span class="sr-only"> calculators</span></span></a>\n'
                f'                  <ul id="{page_id}-sidebar-sub-links-{cat["slug"]}" class="mb-2 mt-0.5 space-y-0.5" role="list" '
                f'aria-label="{esc(cat["name"])} topics">{"".join(groups)}</ul></li>')

    def footer_categories(self, page_id):
        cat = self.category
        items = [f'<li><a id="{page_id}-footer-link-{cat["slug"]}" class="footer-link" href="{href(cat["slug"])}">{esc(cat["name"])}</a></li>']
        items += [f'<li><a id="{page_id}-footer-link-{g["id"]}" class="footer-link" href="{href(cat["slug"], g["id"])}">'
                  f'{esc(g["name"])} calculators</a></li>' for g in self.site["nav"]]
        return "          " + "\n          ".join(items)

    def base(self, page_id, page_type, slug, meta_title, meta_description, h1, subtitle, preview=False, head_extra=""):
        return {
            "PAGE_ID": page_id, "PAGE_TYPE": page_type,
            "SITE_NAME": esc(self.site["site_name"]),
            "META_TITLE": esc(fill(meta_title or h1, self.site)),
            "META_DESCRIPTION": esc(fill(meta_description, self.site)),
            "CANONICAL_URL": url(self.site, slug),
            "ROBOTS": "noindex, follow" if preview else "index, follow, max-image-preview:large",
            "HEAD_EXTRA": head_extra,
            "SIDEBAR_CATEGORIES": self.sidebar(page_id),
            "FOOTER_CATEGORIES": self.footer_categories(page_id),
            "FOOTER_DESCRIPTION": esc(self.site["footer_description"]),
            "YEAR": str(date.today().year),
            "AD_TOP": render_ad(page_id, "top"), "AD_BOTTOM": render_ad(page_id, "bottom"),
            "AD_RIGHT_RAIL_TOP": render_ad(page_id, "right_rail_top"),
            "AD_RIGHT_RAIL": render_ad(page_id, "right_rail"),
            "H1": esc(fill(h1, self.site)), "SUBTITLE": esc(fill(subtitle, self.site)),
            "SIDEBAR_DESKTOP_CLASSES": SIDEBAR_DESKTOP_HOME if page_type == "home" else SIDEBAR_DESKTOP,
            "HEADER_NAV_CLASSES": "hidden lg:block" if page_type == "home" else "hidden xl:block",
        }

    # --- listing components ---
    def tool_list_item(self, page_id, sub, slug):
        t = self.by_slug[slug]
        if t["live"]:
            return (f'<li><a id="{page_id}-sub-category-{sub["slug"]}-link-{slug}" class="category-calculator-link flex items-start gap-2.5" '
                    f'href="{href(slug)}" data-calculator-name="{esc(t["name"])}" data-calculator-slug="{slug}" '
                    f'data-sub-category-slug="{sub["slug"]}" data-category-name="{esc(sub["name"])}">{LIST_BULLET}'
                    f'<span>{esc(t["name"])}</span></a></li>')
        return (f'<li><span class="category-calculator-link flex items-start gap-2.5 cursor-default opacity-70" aria-disabled="true">'
                f'{LIST_BULLET}<span>{esc(t["name"])} <span class="badge badge-outline">Coming soon</span></span></span></li>')

    def subcategory_card(self, page_id, position, group, sub):
        c, sid = group["color"], sub["slug"]
        ordered = self.live_in(sub["tools"]) + [s for s in sub["tools"] if not self.by_slug[s]["live"]]
        items = "\n              ".join(self.tool_list_item(page_id, sub, s) for s in ordered)
        p = f"{page_id}-sub-category-{sid}"
        return (f'<section id="{sid}" class="category-card scroll-mt-24" aria-labelledby="{p}-heading" '
                f'data-sub-category-slug="{sid}">\n'
                f'            <div id="{p}-header" class="category-card-header bg-{c} text-{c}-ink">\n'
                f'              <span id="{p}-tile" class="category-element-tile" aria-hidden="true"><span class="category-element-count">'
                f'{len(self.live_in(sub["tools"]))}</span><span class="category-element-symbol">{esc(sub["symbol"])}</span></span>\n'
                f'              <div class="min-w-0">\n'
                f'                <h2 id="{p}-heading" class="font-display text-lg font-bold leading-tight"><span>{esc(sub["name"])} Calculators</span></h2>\n'
                f'                <p id="{p}-count" class="text-sm opacity-80">{esc(self.count_line(sub["tools"]))}</p>\n'
                f'              </div>\n            </div>\n'
                f'            <p id="{p}-description" class="px-4 pt-3 text-sm text-ink-muted">{esc(sub["description"])}</p>\n'
                f'            <ul id="{p}-list" class="category-calculator-list" role="list">\n              {items}\n            </ul>\n'
                f'          </section>')


# --- page renderers ------------------------------------------------------------------------
def render_home(S):
    site, home, cat = S.site, S.pages["home"], S.category
    page_id = HOME_ID
    values = S.base(page_id, "home", CALC_SLUG, home["meta_title"], home["meta_description"], home["h1"], home["subtitle"],
                    head_extra='<script src="/assets/js/home-scientific-calculator-widget.js" defer></script>')
    side = [f'              <li><a id="{page_id}-side-category-list-link-{g["id"]}" class="side-category-link" '
            f'href="{href(cat["slug"], g["id"])}" data-main-category-slug="{g["id"]}"><span class="sidebar-link-swatch '
            f'bg-{g["color"]} dark:bg-{g["color"]}-ink" aria-hidden="true"></span><span>{esc(g["name"])}</span></a></li>'
            for g in site["nav"]]
    cards = []
    for i, g in enumerate(site["nav"], 1):
        p, c = f'{page_id}-main-category-{g["id"]}', g["color"]
        slugs = S.group_tools(g)
        covers = ", ".join(s["nav_name"].lower() for s in g["subcategories"])
        cards.append(
            f'<section id="{p}" class="main-category-card" aria-labelledby="{p}-heading">\n'
            f'            <div id="{p}-header" class="category-card-header bg-{c} text-{c}-ink">\n'
            f'              <span id="{p}-tile" class="category-element-tile" aria-hidden="true"><span class="category-element-count">{len(S.live_in(slugs))}</span>'
            f'<span class="category-element-symbol">{esc(g["symbol"])}</span></span>\n'
            f'              <div class="min-w-0">\n'
            f'                <h3 id="{p}-heading" class="font-display text-lg font-bold leading-tight"><a href="{href(cat["slug"], g["id"])}" '
            f'class="category-heading-link"><span>{esc(g["name"])} calculators</span></a></h3>\n'
            f'                <p id="{p}-count" class="text-sm opacity-80">{esc(S.count_line(slugs, len(g["subcategories"])))}</p>\n'
            f'              </div>\n            </div>\n'
            f'            <div id="{p}-body" class="main-category-body">\n'
            f'              <p id="{p}-intro" class="text-ink">{esc(g["description"])}</p>\n'
            f'              <p id="{p}-covers" class="text-sm text-ink-muted">Covers {esc(covers)}.</p>\n'
            f'              <a id="{p}-cta" class="main-category-cta" href="{href(cat["slug"], g["id"])}" aria-describedby="{p}-heading">'
            f'Browse {esc(g["name"].lower())} calculators</a>\n'
            f'            </div>\n          </section>')
    values.update({
        "JSON_LD": json_ld_graph(S.schema.home(
            home, url(site, CALC_SLUG), [(g["name"] + " calculators", url(site, cat["slug"]) + "#" + g["id"]) for g in site["nav"]]),
            url(site, CALC_SLUG), home.get("content_html", "")),
        "AD_IN_FEED": render_ad(page_id, "in_feed"),
        "SIDE_CATEGORIES": "\n".join(side),
        "DIRECTORY": "          " + "\n          ".join(cards),
        "DIRECTORY_COUNT": str(len(site["nav"])),
        "DIRECTORY_HEADING": esc(home["directory_heading"]),
        "DIRECTORY_INTRO": esc(home["directory_intro"]),
        "CONTENT_SECTIONS": render_article_cards(page_id, home.get("content_html", "").strip()),
        "FAQ": render_faq(page_id, home["faq_heading"], home["faq"]),
    })
    return render("home.html", values)


def render_category(S):
    site, cat = S.site, S.category
    page_id = cat["slug"]
    trail = [("Home", "/"), (cat["name"], href(cat["slug"]))]
    values = S.base(page_id, "main-category", cat["slug"], cat["meta_title"], cat["meta_description"],
                    cat["h1"], cat["subtitle"])
    values["SIDEBAR_CATEGORIES"] = S.sidebar(page_id, on_category=True)
    groups, position = [], 0
    for gi, g in enumerate(site["nav"], 1):
        cards = []
        for sub in g["subcategories"]:
            position += 1
            cards.append(S.subcategory_card(page_id, position, g, sub))
        groups.append(
            f'<div id="{g["id"]}" class="scroll-mt-24 space-y-4" data-group="{g["id"]}">\n'
            f'          <h2 id="{page_id}-group-{g["id"]}-heading" class="font-display text-xl font-bold tracking-tight sm:text-2xl">{esc(g["name"])} Calculators</h2>\n'
            f'          <p id="{page_id}-group-{g["id"]}-intro" class="max-w-2xl text-ink-muted">{esc(g["description"])}</p>\n'
            f'          <div id="{page_id}-sub-category-grid-{gi}" class="grid gap-5 @2xl:grid-cols-2 @6xl:grid-cols-3">\n          '
            + "\n          ".join(cards) + "\n          </div>\n        </div>")
        if gi % 2 == 0 and gi < len(site["nav"]):  # an in-feed ad after every second group
            groups.append(render_ad(page_id, "in_feed", f"-after-group-{gi}"))
    jump = [f'                  <li><a id="{page_id}-jump-link-{s["slug"]}" class="jump-link" href="#{s["slug"]}" '
            f'data-sub-category-slug="{s["slug"]}">{esc(s["nav_name"])}<span class="text-xs text-ink-muted">'
            f'{len(S.live_in(s["tools"]))}</span></a></li>' for g in site["nav"] for s in g["subcategories"]]
    live = [t for t in S.tools if t["live"]]
    values.update({
        "JSON_LD": json_ld_graph(S.schema.category(
            dict(cat, meta_description=fill(cat["meta_description"], site)), url(site, cat["slug"]), trail,
            [(s["name"] + " calculators", url(site, cat["slug"]) + "#" + s["slug"]) for g in site["nav"] for s in g["subcategories"]],
            *S.schema.dates("src/config/categories.json", cat)), url(site, cat["slug"]), cat.get("content_html", "")),
        "AUTHOR_BOX": render_author_box(S, page_id, *S.schema.dates("src/config/categories.json", cat)),
        "BREADCRUMB": render_breadcrumb(site, page_id, trail),
        "HERO_TILE": (f'<span id="{page_id}-hero-tile" class="category-element-tile hidden size-16 sm:flex bg-{cat["color"]} '
                      f'text-{cat["color"]}-ink" aria-hidden="true"><span class="category-element-count">{S.live_count}</span>'
                      f'<span class="category-element-symbol text-2xl">{esc(cat["symbol"])}</span></span>'),
        "JUMP_LINKS": "\n".join(jump),
        "DIRECTORY_COUNT": str(len(S.subcats)),
        "DIRECTORY": "        " + "\n        ".join(groups),
        "CONTENT_SECTIONS": render_article_cards(page_id, cat.get("content_html", "").strip()),
        "FAQ": render_faq(page_id, cat["faq_heading"], cat["faq"]),
    })
    return render("category.html", values)


def render_related(S, tool):
    live = {t["slug"]: t for t in S.tools if t["live"] and t["slug"] != tool["slug"]}
    picked = [s for s in tool.get("related", []) if s in live]
    for t in S.tools:  # fill from the same subcategory, in nav order
        if len(picked) >= RELATED_COUNT:
            break
        if t["subcategory"] == tool["subcategory"] and t["slug"] in live and t["slug"] not in picked:
            picked.append(t["slug"])
    if not picked:
        return ""
    page_id = tool["slug"]
    items = "\n          ".join(
        f'<li><a id="{page_id}-related-link-{s}" class="related-link" href="{href(s)}" data-calculator-name="{esc(live[s]["name"])}" '
        f'data-category-name="{esc(S.subcats[live[s]["subcategory"]]["name"])}">{esc(live[s]["name"])}'
        f'<span aria-hidden="true" class="text-ink-muted">›</span></a></li>' for s in picked[:RELATED_COUNT])
    return (f'<nav id="{page_id}-related-section" class="border-t border-line pt-8" aria-labelledby="{page_id}-related-heading" data-section="related-calculators">\n'
            f'        <h2 id="{page_id}-related-heading" class="guide-heading">Related calculators</h2>\n'
            f'        <ul id="{page_id}-related-list" class="mt-5 grid gap-3 @2xl:grid-cols-2 @5xl:grid-cols-3" role="list">\n          {items}\n        </ul>\n      </nav>')


TABLE_RE = re.compile(r"<table\b.*?</table>", re.S)


def wrap_tables(content):
    """Wrap each article table in a horizontal scroller so a wide table never overflows the card on phones."""
    return TABLE_RE.sub(lambda m: f'<div class="table-overflow">{m.group(0)}</div>', content)


def render_tool(S, tool):
    site, cat = S.site, S.category
    sub = S.subcats[tool["subcategory"]]
    page_id = tool["slug"]
    trail = [("Home", "/"), (cat["name"], href(cat["slug"])), (tool["name"], href(tool["slug"]))]
    if tool["slug"] == ROOT_TOOL:
        trail = [("Home", "/")]
    values = S.base(page_id, "calculator", tool["slug"], tool["meta_title"], tool["meta_description"],
                    tool["h1"], tool["subtitle"], preview=tool["preview"])
    values["SIDEBAR_CATEGORIES"] = S.sidebar(page_id, current_sub=sub["slug"])
    card = tool["card"]
    fields = card.get("fields_html") or ('<section class="panel p-4 sm:p-6"><p class="text-ink-muted">This calculator '
                                         'is planned and not built yet.</p></section>')
    content = wrap_tables(tool["content_html"].strip())
    outbound = OUTBOUND_LINKS.get(tool["slug"])
    if outbound and tool["slug"] in INTRO_OUTBOUND:  # end of the intro under the H1
        values["SUBTITLE"] += f" {outbound}"
    elif outbound and "</p>" in content:  # end of the article's last paragraph
        cut = content.rindex("</p>")
        content = f"{content[:cut]} {outbound}{content[cut:]}"
    tool_dates = S.schema.dates(f"src/content/tools/{tool['slug']}.json", tool)
    extra = "\n".join(f'<script src="{esc(s)}" defer></script>' for s in card.get("extra_scripts", []))
    if MATH_RE.search(content):
        extra = (extra + "\n" + KATEX_ASSETS).strip()
    values.update({
        "JSON_LD": json_ld_graph(S.schema.tool(tool, url(site, tool["slug"]), trail, *tool_dates, demo=S.demos.get(tool["slug"])), url(site, tool["slug"]), tool["content_html"]),
        "TOOL_DEMO": "" if content else render_demo(S, tool),
        "AUTHOR_BOX": render_author_box(S, page_id, *tool_dates),
        "BREADCRUMB": render_breadcrumb(site, page_id, trail),
        "SUBCATEGORY_SLUG": sub["slug"],
        "TOOL_CARD": fields,
        "DISCLAIMER": esc(site["disclaimer"]),
        "AD_IN_FEED": render_ad(page_id, "in_feed"),
        "CONTENT_SECTIONS": render_article_cards(page_id, place_demo(tool["slug"], content, render_demo(S, tool, inline=True)) if content and S.demos.get(tool["slug"]) else content),
        "FAQ": render_faq(page_id, tool.get("faq_heading") or f'{tool["name"]} questions', tool["faq"]),
        # Related calculators are the stop-gap navigation for pages without an article; once the article is
        # imported, the silo links (utilities/silo_linking) take over.
        "RELATED_TOOLS": "" if content else render_related(S, tool),
        "TOOL_EXTRA_SCRIPTS": extra,
        "TOOL_SCRIPT": f"<script>{tool['script']}</script>" if tool["script"].strip() else "",
    })
    return render("tool.html", values)


# KaTeX renders the \\(...\\) and $$...$$ formulas in article content; loaded only on pages that contain them.
MATH_RE = re.compile(r"\\\(|\$\$")
KATEX_CDN = "https://cdn.jsdelivr.net/npm/katex@0.16.22/dist"
KATEX_ASSETS = (
    f'<link rel="stylesheet" href="{KATEX_CDN}/katex.min.css" media="print" onload="this.media=\'all\'">\n'
    f'<noscript><link rel="stylesheet" href="{KATEX_CDN}/katex.min.css"></noscript>\n'
    f'<script src="{KATEX_CDN}/katex.min.js" defer></script>\n'
    f'<script src="{KATEX_CDN}/contrib/auto-render.min.js" defer></script>\n'
    '<script>document.addEventListener("DOMContentLoaded",function(){var a=document.querySelector("[data-section=guide]");'
    'if(a&&window.renderMathInElement)renderMathInElement(a,{delimiters:[{left:"$$",right:"$$",display:true},'
    '{left:"\\\\(",right:"\\\\)",display:false}],throwOnError:false});});</script>')


# AdSense policy: no ads on pages without publisher content (legal, contact, navigation-only pages).
NO_AD_PAGES = {"contact", "privacy-policy", "terms", "sitemap"}


def render_page(S, slug, meta_title, meta_description, h1, subtitle, content_html, preview=False, page=None):
    trail = [("Home", "/"), (h1, href(slug))]
    values = S.base(slug, "page", slug, meta_title, meta_description, h1, subtitle, preview=preview)
    values.update({
        "JSON_LD": json_ld_graph(
            S.schema.info(page, url(S.site, slug), trail, *S.schema.dates(f"src/content/pages/{slug}.json", page)) if page
            else S.schema.plain(url(S.site, slug), trail, fill(meta_title, S.site), fill(meta_description, S.site))),
        "BREADCRUMB": render_breadcrumb(S.site, slug, trail),
        "CONTENT_HTML": content_html,
        "AUTHOR_BOX": (render_author_box(S, slug, *S.schema.dates(f"src/content/pages/{slug}.json", page)) if slug == "about"
                       else render_updated_line(slug, S.schema.dates(f"src/content/pages/{slug}.json", page)[1])
                       if page and slug != "sitemap" else ""),
    })
    if slug in NO_AD_PAGES:
        values.update({"AD_TOP": "", "AD_BOTTOM": "", "AD_RIGHT_RAIL_TOP": "", "AD_RIGHT_RAIL": ""})
    return render("page.html", values)


POPULAR_404 = ["mortgage-calculator", "compound-interest-calculator", "401k-calculator", "retirement-calculator",
               "income-tax-calculator", "auto-loan-calculator", "loan-calculator", "savings-calculator",
               "house-affordability-calculator"]


def render_404(S):
    """Custom 404: cartoon + caption + calculator search, pre-filled from the mistyped URL (see templates/404.html)."""
    site, page_id = S.site, "404"
    values = S.base(page_id, "page", "404", f"Page not found (404) | {site['site_name']}", "", "This page doesn\u2019t add up",
                    "The page you asked for doesn\u2019t exist or has moved. The calculators are all still here, so "
                    "search for the one you wanted below.", preview=True)
    items = "\n".join(
        f'          <li><a id="{page_id}-popular-link-{t}" class="category-calculator-link flex items-start gap-2.5" '
        f'href="{href(t)}">{LIST_BULLET}<span>{esc(S.by_slug[t]["name"])}</span></a></li>'
        for t in POPULAR_404 if t in S.by_slug and S.by_slug[t]["live"])
    values.update({
        "JSON_LD": json_ld(breadcrumb_ld(site, [("Home", "/"), ("Page not found", href("404"))])),
        "POPULAR_TOOLS": items,
        "CATEGORY_URL": href(S.category["slug"]), "SITEMAP_URL": href("sitemap"),
        # AdSense policy: no ads on error / non-content pages, so every ad slot is blanked here.
        "AD_TOP": "", "AD_BOTTOM": "", "AD_RIGHT_RAIL_TOP": "", "AD_RIGHT_RAIL": "",
    })
    return render("404.html", values)


def sitemap_page_html(S):
    cat, parts = S.category, []
    parts.append(f'<p><a href="{href(cat["slug"])}">{esc(cat["name"])}</a></p>')
    site_pages = [("Scientific calculator", CALC_SLUG), ("About", "about"), ("Contact", "contact"), ("Privacy policy", "privacy-policy"), ("Terms of use", "terms")]
    parts.insert(0, "<h2>Sitemap and site pages</h2>\n<p>Use the XML sitemap to see every page search engines can crawl, "
                    "or open one of the site pages below.</p>\n<ul><li><a href=\"/sitemap.xml\">XML sitemap</a></li>"
                    + "".join(f'<li><a href="{href(slug)}">{label}</a></li>' for label, slug in site_pages) + "</ul>")
    for g in S.site["nav"]:
        parts.append(f"<h2>{esc(g['name'])}</h2>")
        for s in g["subcategories"]:
            items = "".join(
                f'<li><a href="{href(t)}">{esc(S.by_slug[t]["name"])}</a></li>' if S.by_slug[t]["live"]
                else f'<li>{esc(S.by_slug[t]["name"])} <small>(coming soon)</small></li>' for t in s["tools"])
            columns = ' class="sitemap-columns"' if len(s["tools"]) >= 6 else ""
            parts.append(f'<h3><a href="{href(cat["slug"], s["slug"])}">{esc(s["name"])}</a></h3><ul{columns}>{items}</ul>')
    return "\n".join(parts)


def search_index(S):
    cat = S.category
    entries = [{"name": cat["name"], "category": "Category", "url": href(cat["slug"]), "type": "main-category"}]
    entries += [{"name": "Scientific calculator", "category": "Calculator", "url": href(CALC_SLUG), "type": "calculator"}]
    entries += [{"name": s["name"], "category": cat["name"], "url": href(cat["slug"], s["slug"]), "type": "sub-category"}
                for s in S.subcats.values()]
    entries += [{"name": t["name"], "category": S.subcats[t["subcategory"]]["name"], "url": href(t["slug"]), "type": "calculator"}
                for t in S.tools if t["live"]]
    return entries


def unlink_unpublished(content, dead_hrefs):
    """While an info page isn't published, drop menu items that point at it and turn any other
    link to it into plain text, so production never links to a missing page."""
    for h in dead_hrefs:
        content = re.sub(rf'\s*<li><a [^>]*href="{re.escape(h)}"[^>]*>[^<]*</a></li>', "", content)
        content = re.sub(rf'<a [^>]*href="{re.escape(h)}"[^>]*>(.*?)</a>', r"\1", content, flags=re.S)
    return content


IMG_SRC_RE = re.compile(r'<img\b[^>]*\bsrc="(/assets/images/[^"]+)"')


def page_images(html):
    """Local images in a rendered page, in order, without repeats (the infographics)."""
    return list(dict.fromkeys(IMG_SRC_RE.findall(html)))


def sitemap_xml(site, slugs, images=None):
    """images: {slug: [site-relative image paths]} -> Google image sitemap entries under each page."""
    images = images or {}
    today = date.today().isoformat()
    urls = "".join(
        f"<url><loc>{esc(url(site, s))}</loc><lastmod>{today}</lastmod>"
        + "".join(f"<image:image><image:loc>{esc(site['base_url'] + src)}</image:loc></image:image>" for src in images.get(s, []))
        + "</url>" for s in slugs)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            f'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">{urls}</urlset>\n')


# --- main ----------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--include-planned", action="store_true",
                    help="also render planned tools/pages as noindex previews (for template work)")
    ap.add_argument("--no-css", action="store_true", help="skip the Tailwind stylesheet build (needs Node/npx)")
    args = ap.parse_args()

    site, tools, pages = build_data.build(include_planned=args.include_planned)
    S = Site(site, tools, pages)
    AD_CONFIG["client"] = site.get("adsense_client", "")
    GA_CONFIG["id"] = site.get("ga_id", "")
    CLARITY_CONFIG["id"] = site.get("clarity_id", "")
    AD_CONFIG["units"] = site.get("ad_units", {}) if AD_CONFIG["client"] else {}

    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(STATIC, OUT)

    dead = [href(p["slug"]) for p in pages["info_pages"] if not p["live"]]

    images = {}  # slug -> infographic paths, for the image sitemap (home is slug "")

    def write(name, content):
        content = unlink_unpublished(content, dead)
        images[ROOT_TOOL if name == "index" else name] = page_images(content)
        (OUT / f"{name}.html").write_text(content, encoding="utf-8")

    indexable = [ROOT_TOOL, CALC_SLUG]
    write(CALC_SLUG, render_home(S))
    write(S.category["slug"], render_category(S))
    indexable.append(S.category["slug"])
    for tool in tools:
        if tool["live"]:
            write("index" if tool["slug"] == ROOT_TOOL else tool["slug"], render_tool(S, tool))
            if not tool["preview"] and tool["slug"] != ROOT_TOOL:
                indexable.append(tool["slug"])
    for page in pages["info_pages"]:
        if page["live"]:
            write(page["slug"], render_page(S, page["slug"], page["meta_title"], page["meta_description"], page["h1"],
                                            page.get("subtitle", ""), page["content_html"] or
                                            "<p>This page is being written.</p>", preview=page["preview"], page=page))
            if not page["preview"]:
                indexable.append(page["slug"])
    write("sitemap", render_page(S, "sitemap", f"Sitemap | {site['site_name']}",
                                 f"Every calculator on {site['site_name']}, grouped by topic.", "Sitemap",
                                 "Every financial calculator on the site, grouped by topic.", sitemap_page_html(S)))
    indexable.append("sitemap")
    write("404", render_404(S))

    (OUT / SEARCH_INDEX).parent.mkdir(parents=True, exist_ok=True)
    (OUT / SEARCH_INDEX).write_text(json.dumps(search_index(S), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (OUT / "sitemap.xml").write_text(sitemap_xml(site, indexable, images), encoding="utf-8")
    (OUT / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {site['base_url']}/sitemap.xml\n", encoding="utf-8")
    (OUT / ".nojekyll").write_text("", encoding="utf-8")  # serve files as-is on GitHub Pages
    print(f"Wrote {OUT.relative_to(ROOT)}/ — {len(indexable)} indexable URLs in sitemap.xml")
    if not args.no_css:
        build_css.build()


if __name__ == "__main__":
    main()
