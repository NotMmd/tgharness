"""Run explicitly with an installed browser extra and sandboxed Chromium, network disabled."""
from unittest.mock import patch
from tgharness.core import webview


html = """<label>Filter<input type=search></label>
<button onclick="document.querySelector('output').textContent='Found '+document.querySelector('input').value">Find</button>
<output></output><img src="https://other.example.org/untrusted"><script>document.body.dataset.started='yes';</script>"""
origin = 'https://shop.example.org'
seen = []


def serve(req, host, ip):
    assert req.url == origin + '/app' and host == "shop.example.org" and ip == "192.0.2.1"
    seen.append(1)
    return dict(status=200, content_type='text/html', body=html)


with patch.object(webview, 'fetch', serve):
    webview.render(origin + '/app#tgWebAppData=PRIVATE', origin,
                   [{'fill': 'Filter', 'value': 'apple'}, {'click': 'Find'}, {'expect': 'Found apple'}],
                   '192.0.2.1')
assert len(seen) == 1
print('Sandboxed Chromium: fill, JavaScript button click, visible text assertion OK')
