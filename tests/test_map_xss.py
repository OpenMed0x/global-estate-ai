"""地图页 XSS 回归：外部数据必须转义，JSON 块不能被 </script> 提前闭合。"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import app
from app.config import settings

MAP_HTML = Path(__file__).resolve().parent.parent / "app" / "static" / "map.html"


def test_all_dynamic_innerHTML_uses_esc():
    src = MAP_HTML.read_text(encoding="utf-8")
    assert "function esc(v)" in src
    # 逐个检查外部数据拼接点：这些都必须是 esc(...) 形式
    for needle in [
        "esc(loc.name)", "esc(loc.grade)", "esc(loc.country || '')",
        "esc(loc.city)", "esc(loc.neighborhood)", "esc(loc.summary || '')",
        "esc(keyword)", "esc(res.count)", "esc(res.data.length)",
        "esc(poi.title)", "esc(poi.address || '')", "esc(dist)",
        "esc(e && e.message ? e.message : e)", "esc(msg)",
    ]:
        assert needle in src, f"缺少转义：{needle}"
    assert "' + poi.title + '" not in src
    assert "' + keyword + '" not in src


def test_esc_function_escapes_dangerous_chars():
    """直接执行页面里的 esc 函数，验证五种危险字符。"""
    import re
    import subprocess
    import tempfile

    src = MAP_HTML.read_text(encoding="utf-8")
    body = re.search(r"<script>(.*?)</script>", src, re.S).group(1)
    esc_fn = re.search(r"function esc\(v\) \{.*?\n  \}", body, re.S).group(0)
    script = esc_fn + r"""
const raw = '<img src=x onerror=alert(1)> & " \' </scr' + 'ipt>';
const out = esc(raw);
if (!out.includes('&lt;img') || !out.includes('&gt;') || !out.includes('&amp;')
    || !out.includes('&quot;') || !out.includes('&#39;')) {
  throw new Error('esc failed: ' + out);
}
console.log(out);
"""
    path = Path(tempfile.gettempdir()) / "wb_esc_check.js"
    path.write_text(script, encoding="utf-8")
    r = subprocess.run(["node", str(path)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_map_page_escapes_script_closing_tag():
    """模拟服务端注入含 </script> 的数据，页面不应出现裸闭合标签。"""
    from app import tools

    client = TestClient(app)
    original = tools.list_locations

    def evil_locations():
        return {"items": [{"id": "evil", "name": "</script><script>alert(1)</script>",
                           "score": 50, "grade": "A", "country": "中国"}]}

    tools.list_locations = evil_locations
    try:
        resp = client.get("/map")
        assert resp.status_code == 200
        assert "<script>alert(1)</script>" not in resp.text
        assert "\\u003c/script>" in resp.text
    finally:
        tools.list_locations = original
