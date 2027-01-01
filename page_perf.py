"""Browser-side performance helpers: self-hosted fonts, critical CSS, LCP images."""
from __future__ import annotations

import hashlib
import html
import os
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(ROOT_DIR, "static", "fonts")

FRAUNCES_LATIN = "fraunces-latin.460720442a.woff2"
FRAUNCES_LATIN_EXT = "fraunces-latin-ext.bf67426d58.woff2"
FRAUNCES_ITALIC_LATIN = "fraunces-italic-latin.2d75f2caa9.woff2"
FRAUNCES_ITALIC_LATIN_EXT = "fraunces-italic-latin-ext.8538ffdca7.woff2"
INTER_LATIN = "inter-latin.7607354f1c.woff2"
INTER_LATIN_EXT = "inter-latin-ext.8bfb02595f.woff2"

LATIN_RANGE = (
    "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, "
    "U+0304, U+0308, U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, "
    "U+2212, U+2215, U+FEFF, U+FFFD"
)
LATIN_EXT_RANGE = (
    "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, "
    "U+0308, U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, "
    "U+20AD-20C4, U+2113, U+2C60-2C7F, U+A720-A7FF"
)

FONT_FILES = (
    FRAUNCES_LATIN,
    FRAUNCES_LATIN_EXT,
    FRAUNCES_ITALIC_LATIN,
    FRAUNCES_ITALIC_LATIN_EXT,
    INTER_LATIN,
    INTER_LATIN_EXT,
)

_GOOGLE_FONT_RE = re.compile(
    r"[ \t]*<link[^>]+(?:fonts\.googleapis\.com|fonts\.gstatic\.com)[^>]*>\s*",
    re.I,
)
_STYLESHEET_RE = re.compile(
    r'<link\s+rel="stylesheet"\s+href="(/(?:styles|site|trip)\.css\?v=[^"]+)"\s*/?>',
    re.I,
)
_ASYNC_CSS_RE = re.compile(
    r'<link\s+rel="stylesheet"\s+href="(/(?:styles|site|trip)\.css\?v=[^"]+)"\s+'
    r'media="print"\s+onload="this\.media=\'all\'"\s*/?>',
    re.I,
)
_PUBLISHER_RE = re.compile(
    r'<script\s+async\s+src="https://news\.google\.com/swg/js/v1/publisher\.js"\s*>\s*</script>',
    re.I,
)
_IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
_ATTR_RE = re.compile(r'([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+)))?')
_PRELOAD_IMAGE_RE = re.compile(r'<link\s+rel="preload"\s+as="image"', re.I)
_MAPS_PRECONNECT_RE = re.compile(
    r'[ \t]*<link rel="preconnect" href="https://(?:www\.google\.com|maps\.gstatic\.com)"[^>]*>\s*',
    re.I,
)


def font_path(name):
    return os.path.join(FONT_DIR, name)


def font_url(name):
    return f"/fonts/{name}"


def _face(family, style, weight, filename, unicode_range):
    return (
        "@font-face{"
        f"font-family:{family};font-style:{style};font-weight:{weight};"
        "font-display:swap;"
        f"src:url({font_url(filename)}) format('woff2');"
        f"unicode-range:{unicode_range};"
        "}"
    )


FONT_FACE_CSS = "".join((
    _face("Fraunces", "normal", "400 600", FRAUNCES_LATIN, LATIN_RANGE),
    _face("Fraunces", "normal", "400 600", FRAUNCES_LATIN_EXT, LATIN_EXT_RANGE),
    _face("Fraunces", "italic", "400 500", FRAUNCES_ITALIC_LATIN, LATIN_RANGE),
    _face("Fraunces", "italic", "400 500", FRAUNCES_ITALIC_LATIN_EXT, LATIN_EXT_RANGE),
    _face("Inter", "normal", "400 700", INTER_LATIN, LATIN_RANGE),
    _face("Inter", "normal", "400 700", INTER_LATIN_EXT, LATIN_EXT_RANGE),
    # Metric-matched fallbacks so swap does not shift layout.
    '@font-face{font-family:"Inter Fallback";src:local("Arial"),local("Liberation Sans");'
    "size-adjust:105.31%;ascent-override:91.99%;descent-override:22.91%;line-gap-override:0%;}",
    '@font-face{font-family:"Fraunces Fallback";src:local("Georgia"),local("Times New Roman"),local("Liberation Serif");'
    "size-adjust:110.33%;ascent-override:88.65%;descent-override:23.11%;line-gap-override:0%;}",
))

CRITICAL_CSS = (
    "body{margin:0;background:#FBF8F3;color:#1C1A17;"
    'font-family:Inter,"Inter Fallback",system-ui,-apple-system,sans-serif}'
    "header.site-header{position:sticky;top:0;z-index:60;display:block;padding:0;"
    "background:#FBF8F3;border-bottom:1px solid rgba(231,223,210,.8);color:#1C1A17}"
    "header.site-header.is-overlay{position:absolute;left:0;right:0;background:transparent;"
    "border-bottom:0;color:#fff}"
    ".site-header-inner{max-width:1320px;margin:0 auto;padding:0 32px;height:64px;"
    "display:flex;align-items:center;justify-content:space-between;gap:16px}"
    ".site-brand,.brand{display:flex;align-items:center;gap:10px;color:inherit;text-decoration:none}"
    ".site-brand-mark{display:grid;place-items:center;width:32px;height:32px;border-radius:8px;"
    "background:#1C1A17;color:#fff;flex:none}"
    ".is-overlay .site-brand-mark{background:rgba(255,255,255,.15)}"
    "header.site-header .brand-name{margin:0;font-family:Fraunces,\"Fraunces Fallback\",Georgia,serif;"
    "font-size:19px;font-weight:600;letter-spacing:-.01em;line-height:1;white-space:nowrap}"
    ".site-nav{display:flex;align-items:center;gap:28px;font-size:14px}"
    ".site-menu{display:none}"
    ".home-page .hp-hero,.guide-hero,.trip-hero.has-photo{position:relative;overflow:hidden;color:#fff}"
    ".home-page .hp-hero{min-height:clamp(580px,84vh,780px);display:flex;align-items:flex-end;background:#17212B}"
    ".hp-slides,.hp-slide,.hp-slide img,.guide-hero>img,.trip-hero.has-photo img{"
    "position:absolute;inset:0;width:100%;height:100%;object-fit:cover}"
    ".hp-slide{margin:0;opacity:0;visibility:hidden}"
    ".hp-slide.is-on{opacity:1;visibility:visible}"
    ".hp-hero-copy{position:relative;z-index:2;width:100%;max-width:1320px;margin:0 auto;"
    "padding:128px 32px 178px;box-sizing:border-box}"
    ".home-page .hp-title{margin:0;max-width:820px;font-family:Fraunces,\"Fraunces Fallback\",Georgia,serif;"
    "font-weight:500;font-size:76px;line-height:1.02;letter-spacing:-.028em;color:#fff}"
    ".home-page .hp-title em{font-style:italic;font-weight:400;color:#F7C6B2}"
    ".hp-lede{margin:18px 0 0;max-width:560px;font-size:18px;line-height:1.6;color:rgba(255,255,255,.92)}"
    ".hp-plan-wrap{position:relative;z-index:5;max-width:1120px;margin:-108px auto 0;padding:0 24px}"
    ".hp-plan{background:#fff;border-radius:24px;padding:22px 24px 18px}"
    ".hp-credit{position:absolute;right:24px;bottom:132px;z-index:3;border-radius:999px;padding:4px 10px;"
    "background:rgba(0,0,0,.36);font-size:11px;line-height:1.3;color:rgba(255,255,255,.92)}"
    ".hp-slide .hp-credit{opacity:0}"
    ".hp-slide.is-on .hp-credit{opacity:1}"
    ".hp-pause{position:absolute;left:max(32px,calc((100vw - 1320px)/2 + 32px));bottom:132px;z-index:3;"
    "border:0;border-radius:999px;padding:4px 10px;background:rgba(0,0,0,.36);color:rgba(255,255,255,.92);"
    "font:500 16px/1.3 Inter,\"Inter Fallback\",system-ui,sans-serif;min-height:48px;display:inline-flex;"
    "align-items:center;box-sizing:border-box;white-space:nowrap;cursor:pointer}"
    ".hp-pause[hidden]{display:none}"
    ".hp-front{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px;align-items:start}"
    ".hp-field{position:relative;min-width:0}"
    ".home-page .hp-field label{display:flex;align-items:center;gap:7px;margin:0 0 7px;"
    "font:600 13.5px/1.3 Inter,\"Inter Fallback\",system-ui,sans-serif;color:#1C1A17}"
    ".hp-field label svg{width:16px;height:16px;flex:none}"
    ".home-page .hp-field input[type=text]{width:100%;box-sizing:border-box;border:1px solid #E7DFD2;"
    "border-radius:12px;padding:12px 14px;background:#FBF8F3;color:#1C1A17;font:16px/1.3 Inter,\"Inter Fallback\",sans-serif}"
    ".home-page .tf-q{margin:0;font:600 13.5px/1.3 Inter,\"Inter Fallback\",sans-serif;color:#1C1A17}"
    ".home-page .chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}"
    ".home-page .chip{appearance:none;min-height:48px;border:1px solid #E7DFD2;border-radius:999px;"
    "padding:5px 11px;background:#fff;color:#57524A;font:500 16px/1.2 Inter,\"Inter Fallback\",sans-serif;"
    "display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box}"
    ".tf-own-toggle{display:inline-flex;align-items:center;min-height:48px;font-size:16px}"
    ".site-menu{display:none;position:relative}"
    ".site-menu>summary{list-style:none;width:36px;height:36px;border-radius:999px;display:grid;"
    "place-items:center;background:#fff;box-shadow:inset 0 0 0 1px #E7DFD2;color:#1C1A17}"
    ".is-overlay .site-menu>summary{background:rgba(255,255,255,.15);color:#fff;"
    "box-shadow:inset 0 0 0 1px rgba(255,255,255,.3)}"
    ".trip-hero.has-photo{min-height:560px;height:620px;background:#17212B}"
    ".trip-hero .hero-copy{position:relative;z-index:1}"
    ".trip-hero.has-photo .hero-copy{position:absolute;inset:0;display:flex;flex-direction:column;"
    "justify-content:flex-end;padding:28px 32px 36px;box-sizing:border-box}"
    ".trip-hero .crumbs{margin:0 0 12px;font-size:13px}"
    ".trip-hero.has-photo .crumbs,.trip-hero.has-photo .crumbs a{color:rgba(255,255,255,.78)}"
    ".hero-kicker{margin:0 0 10px;font-size:12px;font-weight:600;letter-spacing:.18em;"
    "text-transform:uppercase;color:rgba(255,255,255,.8)}"
    ".trip-page h1,.trip-title{margin:0;max-width:18ch;font-family:Fraunces,\"Fraunces Fallback\",Georgia,serif;"
    "font-weight:500;font-size:64px;line-height:1.02;color:inherit}"
    ".hero-updated{margin:10px 0 0;font-size:13px;letter-spacing:.02em;color:rgba(255,255,255,.78)}"
    ".hero-summary{max-width:62ch;margin:14px 0 0;font-size:17px;line-height:1.5;color:rgba(255,255,255,.88)}"
    ".hero-chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:18px}"
    ".hero-chip{display:inline-flex;align-items:center;border-radius:999px;padding:6px 12px;font-size:13px;"
    "background:rgba(255,255,255,.16);box-shadow:inset 0 0 0 1px rgba(255,255,255,.28)}"
    ".trip-hero .photo-credit{position:absolute;right:24px;bottom:12px;z-index:1;margin:0;font-size:11px;"
    "color:rgba(255,255,255,.78)}"
    ".trip-hero .trip-location{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;"
    "clip:rect(0,0,0,0);white-space:nowrap;border:0}"
    ".guide-hero{background:#17212B;min-height:600px}"
    ".guide-hero>img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}"
    ".guide-hero-copy{position:relative;z-index:2;max-width:1320px;margin:0 auto;min-height:600px;"
    "padding:96px 32px 48px;box-sizing:border-box;display:flex;flex-direction:column;justify-content:flex-end}"
    ".guide-hero h1{margin:6px 0 0;font-family:Fraunces,\"Fraunces Fallback\",Georgia,serif;"
    "font-weight:500;font-size:96px;line-height:.95;letter-spacing:-.03em;color:#fff}"
    ".guide-hero h1 .h1-sub{display:block;margin-top:10px;font-size:30px;font-style:italic;font-weight:400;"
    "letter-spacing:-.01em;color:rgba(255,255,255,.9)}"
    ".guide-lede{margin:16px 0 0;max-width:620px;font-size:18px;line-height:1.55;color:rgba(255,255,255,.88)}"
    ".text-hero{position:relative;border-bottom:1px solid #E7DFD2;background:#FBF8F3}"
    ".text-hero .wrap{max-width:1080px;padding-top:56px;padding-bottom:48px}"
    ".wrap{max-width:1320px;margin:0 auto;padding:0 32px}"
    ".site-page .crumbs{font-size:13px;color:#8A8378;margin:0}"
    ".eyebrow{margin:0;font:600 12px/1.3 Inter,\"Inter Fallback\",system-ui,sans-serif;"
    "text-transform:uppercase;letter-spacing:.18em;color:#D2512B}"
    ".guide-tabs{background:rgba(251,248,243,.92);border-bottom:1px solid #E7DFD2}"
    ".guide-tabs .wrap{display:flex;align-items:center;gap:4px;padding-top:10px;padding-bottom:10px;overflow-x:auto}"
    ".guide-tabs a{flex:none;padding:7px 13px;border-radius:999px;font-size:14px;color:#57524A;"
    "text-decoration:none;white-space:nowrap}"
    ".guide-main{padding:48px 0 32px}"
    ".text-hero .eyebrow{margin-top:20px}"
    ".site-page h1{font-family:Fraunces,\"Fraunces Fallback\",Georgia,serif;font-weight:500;"
    "letter-spacing:-.02em}"
    ".text-hero h1{margin:8px 0 0;font-size:56px;line-height:1.05}"
    ".lede{margin:16px 0 0;max-width:600px;font-size:18px;line-height:1.6;color:#57524A}"
    ".text-hero .lede{max-width:560px}"
    ".text-layout{max-width:1080px;margin:0 auto;padding:40px 32px 56px;display:grid;"
    "grid-template-columns:180px minmax(0,1fr) 240px;gap:48px;align-items:start}"
    ".toc{font-size:13.5px}"
    ".toc ol{margin:0;padding:0;list-style:none;display:grid;gap:2px}"
    "@media (max-width:767px){"
    ".site-header-inner{padding:0 20px}"
    ".site-nav{display:none}"
    ".site-menu{display:block}"
    ".home-page .hp-hero{min-height:560px}"
    ".home-page .hp-title{font-size:44px}"
    ".hp-hero-copy{padding:96px 20px 150px}"
    ".hp-lede{font-size:16px}"
    ".hp-plan-wrap{margin-top:-64px;padding:0 14px}"
    ".hp-plan{padding:18px 16px 16px;border-radius:20px}"
    ".hp-credit{right:12px;bottom:82px;max-width:calc(100% - 120px);font-size:10px}"
    ".hp-pause{left:12px;bottom:82px;font-size:16px}"
    ".hp-front{grid-template-columns:1fr;gap:16px}"
    ".trip-hero.has-photo{height:auto;min-height:460px}"
    ".trip-hero .trip-title{font-size:36px}"
    ".trip-hero.has-photo .hero-copy{position:relative;inset:auto;height:auto;justify-content:flex-start;padding:20px 20px 28px}"
    ".guide-hero,.guide-hero-copy{min-height:560px}"
    ".guide-hero-copy{padding:88px 20px 40px}"
    ".guide-hero h1{font-size:60px}"
    ".guide-hero h1 .h1-sub{font-size:22px}"
    ".guide-lede{font-size:16px}"
    ".guide-main{padding-top:16px}"
    ".pg-layout{grid-template-columns:minmax(0,1fr)}"
    ".text-hero .wrap{padding-top:32px;padding-bottom:32px}"
    ".text-hero h1{font-size:40px}"
    ".lede{font-size:16.5px}"
    ".text-layout{grid-template-columns:1fr;padding:0 20px 40px;gap:24px}"
    ".toc{position:sticky;top:64px;z-index:10;margin:0 -20px;padding:10px 20px;"
    "background:rgba(251,248,243,.94);border-bottom:1px solid #E7DFD2}"
    ".toc-title{display:none}"
    ".toc ol{display:flex;flex-wrap:wrap;gap:6px}"
    ".toc a{white-space:nowrap;background:#fff;box-shadow:inset 0 0 0 1px #E7DFD2;"
    "border-radius:999px;padding:6px 12px;color:#57524A;text-decoration:none}"
    ".wrap{padding:0 20px}"
    "}"
)


def fonts_html():
    """Self-hosted Fraunces and Inter, with the two above-the-fold files preloaded."""
    return (
        f'<link rel="preload" href="{font_url(FRAUNCES_LATIN)}" as="font" type="font/woff2" crossorigin>\n'
        f'<link rel="preload" href="{font_url(FRAUNCES_ITALIC_LATIN)}" as="font" type="font/woff2" crossorigin>\n'
        f'<link rel="preload" href="{font_url(INTER_LATIN)}" as="font" type="font/woff2" crossorigin>\n'
        f"<style>{FONT_FACE_CSS}{CRITICAL_CSS}</style>\n"
    )


def stylesheet_tag(href):
    safe = html.escape(href, quote=True)
    return (
        f'<link rel="stylesheet" href="{safe}" media="print" onload="this.media=\'all\'">\n'
        f'<noscript><link rel="stylesheet" href="{safe}"></noscript>\n'
    )


def deferred_publisher_script():
    """Keep the preferred-source button, but load Google's script after first paint."""
    return (
        "<script>\n"
        "(function(){\n"
        "  function load(){\n"
        "    if (window.__taSwg) return;\n"
        "    window.__taSwg = 1;\n"
        "    var s = document.createElement('script');\n"
        "    s.src = 'https://news.google.com/swg/js/v1/publisher.js';\n"
        "    s.async = true;\n"
        "    document.head.appendChild(s);\n"
        "  }\n"
        "  function arm(){\n"
        "    var img = document.querySelector('img[fetchpriority=\"high\"]');\n"
        "    function go(){\n"
        "      if ('requestIdleCallback' in window) requestIdleCallback(load, {timeout: 4000});\n"
        "      else setTimeout(load, 1);\n"
        "    }\n"
        "    if (img && !img.complete) img.addEventListener('load', go, {once:true});\n"
        "    else go();\n"
        "  }\n"
        "  if (document.readyState === 'complete') arm();\n"
        "  else window.addEventListener('load', arm);\n"
        "})();\n"
        "</script>"
    )


def deferred_gtag_html(measurement_id):
    safe = html.escape(measurement_id, quote=True)
    return (
        "<!-- Google tag (gtag.js) -->\n"
        "<script>\n"
        "  window.dataLayer = window.dataLayer || [];\n"
        "  function gtag(){dataLayer.push(arguments);}\n"
        "  gtag('js', new Date());\n"
        f"  gtag('config', '{safe}');\n"
        "  (function(){\n"
        "    function load(){\n"
        "      if (window.__taGa) return;\n"
        "      window.__taGa = 1;\n"
        "      var s = document.createElement('script');\n"
        f"      s.src = 'https://www.googletagmanager.com/gtag/js?id={safe}';\n"
        "      s.async = true;\n"
        "      document.head.appendChild(s);\n"
        "    }\n"
        "    function arm(){\n"
        "      var img = document.querySelector('img[fetchpriority=\"high\"]');\n"
        "      function go(){\n"
        "        if ('requestIdleCallback' in window) requestIdleCallback(load, {timeout: 2500});\n"
        "        else setTimeout(load, 1);\n"
        "      }\n"
        "      if (img && !img.complete) img.addEventListener('load', go, {once:true});\n"
        "      else go();\n"
        "    }\n"
        "    if (document.readyState === 'complete') arm();\n"
        "    else window.addEventListener('load', arm);\n"
        "  })();\n"
        "</script>\n"
    )


def unsplash_url(url, width, height=None):
    raw = html.unescape(url or "")
    parts = urlsplit(raw)
    if "images.unsplash.com" not in (parts.netloc or ""):
        return raw
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.pop("auto", None)
    query["fm"] = "avif"
    query.setdefault("fit", "crop")
    query["q"] = "65"
    query["w"] = str(int(width))
    # Keep the original crop. Adding h= changes which part of the photo is shown.
    if height and "h" in query:
        query["h"] = str(int(height))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def unsplash_srcset(url, widths, height=None, base_width=None):
    raw = html.unescape(url or "")
    if "images.unsplash.com" not in raw:
        return ""
    parts = urlsplit(raw)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    try:
        current_w = int(query.get("w") or base_width or 0)
    except ValueError:
        current_w = int(base_width or 0)
    try:
        current_h = int(query.get("h") or height or 0)
    except ValueError:
        current_h = int(height or 0)
    chosen = []
    for width in widths:
        width = int(width)
        if current_w and width > current_w:
            continue
        chosen.append(width)
    if current_w and current_w not in chosen:
        chosen.append(current_w)
    if not chosen:
        chosen = [current_w or 800]
    bits = []
    for width in chosen:
        crop_h = None
        if current_h and current_w:
            crop_h = max(1, round(current_h * width / current_w))
        elif height and base_width:
            crop_h = max(1, round(int(height) * width / int(base_width)))
        bits.append(f"{unsplash_url(raw, width, crop_h)} {width}w")
    return ", ".join(bits)


def _attrs(tag):
    found = {}
    for match in _ATTR_RE.finditer(tag[4:-1] if tag.endswith(">") else tag[4:]):
        key = match.group(1).lower()
        value = match.group(2)
        if value is None:
            value = match.group(3)
        if value is None:
            value = match.group(4) or ""
        found[key] = value
    return found


def _set_attr(tag, name, value):
    pattern = re.compile(rf'\s{name}\s*=\s*("[^"]*"|\'[^\']*\')', re.I)
    attr = f' {name}="{html.escape(value, quote=True)}"'
    if pattern.search(tag):
        return pattern.sub(attr, tag, count=1)
    if tag.endswith("/>"):
        return tag[:-2] + attr + "/>"
    if tag.endswith(">"):
        return tag[:-1] + attr + ">"
    return tag + attr


def enhance_images(document):
    """Give Unsplash images a srcset, and keep the LCP image eager."""
    if not document or "<img" not in document:
        return document

    def replacer(match):
        tag = match.group(0)
        attrs = _attrs(tag)
        src = html.unescape(attrs.get("src") or "")
        if attrs.get("loading") == "lazy" and "fetchpriority" not in attrs:
            tag = _set_attr(tag, "fetchpriority", "low")
            attrs["fetchpriority"] = "low"
        if "images.unsplash.com" not in src:
            return tag
        if attrs.get("loading") == "lazy" and "fetchpriority" not in attrs:
            tag = _set_attr(tag, "fetchpriority", "low")
        if attrs.get("srcset") or attrs.get("data-srcset"):
            return tag
        try:
            width = int(attrs.get("width") or 0)
        except ValueError:
            width = 0
        try:
            height = int(attrs.get("height") or 0)
        except ValueError:
            height = 0
        if width and width <= 200:
            widths = (width,)
            sizes = f"{width}px"
        elif width and width <= 900:
            widths = (400, 640, 800)
            sizes = "(max-width: 767px) 92vw, 400px"
        else:
            widths = (480, 640, 824, 1280, 1650, 2000)
            sizes = "100vw"
        srcset = unsplash_srcset(src, widths, height=height or None, base_width=width or None)
        if not srcset:
            return tag
        # Prefer a smaller default src on large heroes; srcset still offers the crop.
        if width >= 1400:
            mobile = unsplash_url(src, 824)
            tag = _set_attr(tag, "src", mobile)
        tag = _set_attr(tag, "srcset", srcset)
        tag = _set_attr(tag, "sizes", sizes)
        if 'loading="lazy"' in tag and "fetchpriority" not in tag:
            tag = _set_attr(tag, "fetchpriority", "low")
        return tag

    return _IMG_RE.sub(replacer, document)


def _lcp_image(document):
    for match in _IMG_RE.finditer(document or ""):
        tag = match.group(0)
        attrs = _attrs(tag)
        if attrs.get("fetchpriority") == "high" and attrs.get("src"):
            return attrs
    return None


def _preload_href(attrs):
    src = html.unescape(attrs.get("src") or "")
    srcset = html.unescape(attrs.get("srcset") or "")
    if srcset:
        candidates = []
        for part in srcset.split(","):
            bit = part.strip().split()
            if not bit:
                continue
            url = bit[0]
            width = 0
            if len(bit) > 1 and bit[1].endswith("w"):
                try:
                    width = int(bit[1][:-1])
                except ValueError:
                    width = 0
            candidates.append((width, url))
        # Prefer the same URL as the img src when it is already in the srcset.
        for width, url in candidates:
            if url == src:
                return src
        # Mobile viewport is about 412 CSS px. Cap DPR at 2, so ~824px is enough.
        ranked = [item for item in candidates if item[0] >= 824] or candidates
        ranked.sort(key=lambda item: item[0] or 10**9)
        if ranked:
            return ranked[0][1]
    return src


def inject_lcp_preload(document):
    if not document or "</head>" not in document or _PRELOAD_IMAGE_RE.search(document):
        return document
    attrs = _lcp_image(document)
    if not attrs:
        return document
    href = html.escape(_preload_href(attrs), quote=True)
    extra = ""
    if attrs.get("srcset"):
        extra += f' imagesrcset="{html.escape(html.unescape(attrs["srcset"]), quote=True)}"'
    if attrs.get("sizes"):
        extra += f' imagesizes="{html.escape(attrs["sizes"], quote=True)}"'
    link = f'<link rel="preload" as="image" href="{href}"{extra} fetchpriority="high">\n'
    # Start the LCP image before font preloads so it is not queued behind them.
    marker = '<meta name="viewport" content="width=device-width, initial-scale=1.0">'
    if marker in document:
        return document.replace(marker, marker + "\n" + link, 1)
    return document.replace("</head>", link + "</head>", 1)


def _replace_google_fonts(document):
    if "fonts.googleapis.com" not in document and "fonts.gstatic.com" not in document:
        if "/fonts/fraunces-latin." in document:
            return document
        if "</head>" in document:
            return document.replace("</head>", fonts_html() + "</head>", 1)
        return document
    document = _GOOGLE_FONT_RE.sub("", document)
    if "/fonts/fraunces-latin." not in document and "</head>" in document:
        document = document.replace("</head>", fonts_html() + "</head>", 1)
    return document


def _async_stylesheets(document):
    def replacer(match):
        return stylesheet_tag(html.unescape(match.group(1))).rstrip()

    # Leave tags that are already non-blocking.
    pieces = []
    last = 0
    for match in _STYLESHEET_RE.finditer(document):
        start = match.start()
        before = document[max(0, start - 24):start].lower()
        if "<noscript>" in before or 'media="print"' in match.group(0):
            continue
        pieces.append(document[last:start])
        pieces.append(stylesheet_tag(html.unescape(match.group(1))).rstrip())
        last = match.end()
    if not pieces:
        return document
    pieces.append(document[last:])
    return "".join(pieces)


def _defer_publisher(document):
    if "news.google.com/swg/js/v1/publisher.js" not in document:
        return document
    if "requestIdleCallback" in document and "publisher.js" in document:
        return document
    return _PUBLISHER_RE.sub(deferred_publisher_script(), document)


_LAZY_SCRIPT = """<script id="ta-lazy-images">
(function () {
  var imgs = document.querySelectorAll("img[data-defer-src]");
  if (!imgs.length) return;
  function show(img) {
    if (img.getAttribute("data-defer-srcset")) img.srcset = img.getAttribute("data-defer-srcset");
    img.src = img.getAttribute("data-defer-src");
    img.removeAttribute("data-defer-src");
    img.removeAttribute("data-defer-srcset");
  }
  if (!("IntersectionObserver" in window)) {
    for (var i = 0; i < imgs.length; i++) show(imgs[i]);
    return;
  }
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (!entry.isIntersecting) return;
      io.unobserve(entry.target);
      show(entry.target);
    });
  }, { rootMargin: "0px" });
  for (var j = 0; j < imgs.length; j++) io.observe(imgs[j]);
})();
</script>"""


def defer_lazy_images(document):
    """Keep below-fold photos out of the first load. Layout size stays on the tag."""
    if not document or "loading=\"lazy\"" not in document:
        return document

    def replacer(match):
        tag = match.group(0)
        attrs = _attrs(tag)
        if attrs.get("loading") != "lazy" or attrs.get("fetchpriority") == "high":
            return tag
        src = attrs.get("src") or ""
        if not src or src.startswith("data:"):
            return tag
        tag = re.sub(r'\ssrc="', ' data-defer-src="', tag, count=1)
        if attrs.get("srcset"):
            tag = re.sub(r'\ssrcset="', ' data-defer-srcset="', tag, count=1)
        return tag

    updated = _IMG_RE.sub(replacer, document)
    if updated != document and 'id="ta-lazy-images"' not in updated and "</body>" in updated:
        updated = updated.replace("</body>", _LAZY_SCRIPT + "\n</body>", 1)
    return updated


def optimize_html(document):
    """Apply font, CSS, image, and third-party loading fixes to one HTML document."""
    if not document or "</head>" not in document:
        return document
    document = _replace_google_fonts(document)
    document = _MAPS_PRECONNECT_RE.sub("", document)
    document = _async_stylesheets(document)
    document = enhance_images(document)
    document = inject_lcp_preload(document)
    document = defer_lazy_images(document)
    document = _defer_publisher(document)
    return document


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
