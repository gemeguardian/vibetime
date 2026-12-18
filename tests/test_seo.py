import json
import re
from xml.etree import ElementTree

from fastapi.testclient import TestClient

from vibetime.api import create_app
from vibetime.config import Config


def test_public_pages(tmp_path):
    base = "https://example.org"
    cfg = Config(database=tmp_path / "vt.db", api_key="k", dist_dir=tmp_path, public_url=base)
    with TestClient(create_app(cfg)) as client:
        assert f"Sitemap: {base}/sitemap.xml" in client.get("/robots.txt").text
        root = ElementTree.fromstring(client.get("/sitemap.xml").content)
        assert [x.text for x in root.findall(".//{*}loc")] == [base + "/", base + "/docs"]
        for path in ("/", "/docs"):
            html = client.get(path).text
            assert f'rel="canonical" href="{base}{path}"' in html
            assert "<h1" in html
            data = json.loads(re.search(r'application/ld\+json">(.*?)</script>', html)[1])
            if path == "/":
                assert data["@graph"][0]["sameAs"]
            else:
                assert "SwaggerUIBundle" in html and "openapi.json" in html
        for path in ("/account", "/dashboard"):
            assert "noindex" in client.get(path).text
