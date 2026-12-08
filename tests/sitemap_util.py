"""Read the whole sitemap: /sitemap.xml is an index of per-type child sitemaps."""
import re
from types import SimpleNamespace

BASE = "https://www.tripassembler.com"


def full_sitemap(client):
    """Every child sitemap joined into one urlset-like text, with the index's status code."""
    index = client.get("/sitemap.xml")
    parts = []
    for loc in re.findall(r"<sitemap><loc>([^<]+)</loc>", index.text):
        path = loc.split(BASE, 1)[-1] if loc.startswith(BASE) else "/" + loc.split("/", 3)[-1]
        child = client.get(path)
        if child.status_code != 200:
            return SimpleNamespace(text="", status_code=child.status_code, headers=child.headers)
        parts.append(child.text)
    return SimpleNamespace(text="\n".join(parts), status_code=index.status_code, headers=index.headers)
