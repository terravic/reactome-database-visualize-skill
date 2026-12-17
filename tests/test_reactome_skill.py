"""Offline automated test suite for reactome-database-visualize-skill.

Covers CLI/API parity, boundary validation, XSS/SVG sanitization, scientific
dashboard correctness (via Node.js VM), UTF-8/cp1252 stdio safety, EULA
read-only CWD handling, and ambient environment isolation.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import types
import urllib.parse

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "reactome_database" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import dashboard_template  # noqa: E402
import reactome_analysis  # noqa: E402

NODE_BIN = shutil.which("node")
requires_node = pytest.mark.skipif(NODE_BIN is None, reason="Node.js not installed")
_REACTOME_DATA_RE = re.compile(
    r'<script id="reactome-data" type="application/json">\s*(.*?)\s*</script>',
    re.S,
)

_DASHBOARD_VM_HARNESS = r"""
const vm = require("vm");
const fs = require("fs");

const payload = JSON.parse(fs.readFileSync(0, "utf8"));

function makeEl(id, initial = {}) {
  const attrs = Object.assign({}, initial.attrs || {});
  const listeners = {};
  const classes = new Set();
  return {
    id,
    textContent: initial.textContent ?? "",
    innerHTML: "",
    value: initial.value ?? "",
    title: "",
    style: {},
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force !== undefined ? Boolean(force) : !classes.has(c);
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    },
    setAttribute: (k, v) => { attrs[k] = String(v); },
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
    dispatch: (ev, eventObj) => { (listeners[ev] || []).forEach((fn) => fn(eventObj)); },
    scrollIntoView: () => {},
  };
}

const elements = {
  "reactome-data": makeEl("reactome-data", { textContent: payload.rawData }),
  "themeBtnLight": makeEl("themeBtnLight", { attrs: { "data-theme": "light", "aria-pressed": "false" } }),
  "themeBtnDark": makeEl("themeBtnDark", { attrs: { "data-theme": "dark", "aria-pressed": "false" } }),
  "themeBtnSystem": makeEl("themeBtnSystem", { attrs: { "data-theme": "system", "aria-pressed": "false" } }),
  "stat-total-pathways": makeEl("stat-total-pathways"),
  "stat-top-pathway": makeEl("stat-top-pathway"),
  "stat-top-fdr": makeEl("stat-top-fdr"),
  "stat-token": makeEl("stat-token"),
  "stat-entities": makeEl("stat-entities"),
  "bar-chart-container": makeEl("bar-chart-container"),
  "distribution-chart-container": makeEl("distribution-chart-container"),
  "table-body": makeEl("table-body"),
  "search-input": makeEl("search-input", { value: "" }),
  "fdr-filter": makeEl("fdr-filter", { value: "0.05" }),
  "highlight-chips-container": makeEl("highlight-chips-container"),
  "active-gene-banner": makeEl("active-gene-banner"),
  "active-gene-name": makeEl("active-gene-name"),
  "active-gene-count": makeEl("active-gene-count"),
  "pathways-table-card": makeEl("pathways-table-card"),
  "diagram-viewport": makeEl("diagram-viewport"),
  "diagram-stage": makeEl("diagram-stage"),
  "zoom-level-badge": makeEl("zoom-level-badge"),
  "fullscreen-exit-btn": makeEl("fullscreen-exit-btn"),
  "fullscreen-btn": makeEl("fullscreen-btn"),
};

const docAttrs = { "data-theme": "light" };
const storageMap = {};
if (payload.savedTheme !== null && payload.savedTheme !== undefined) {
  storageMap["reactome_theme"] = String(payload.savedTheme);
}
const localStorage = payload.throwStorage
  ? {
      getItem: () => { throw new Error("SecurityError: storage blocked"); },
      setItem: () => { throw new Error("SecurityError: storage blocked"); },
    }
  : {
      getItem: (k) => (k in storageMap ? storageMap[k] : null),
      setItem: (k, v) => { storageMap[k] = String(v); },
    };

let mediaMatches = Boolean(payload.prefersDark);
const mediaListeners = [];
const mql = {
  get matches() { return mediaMatches; },
  addEventListener: (ev, fn) => { if (ev === "change") mediaListeners.push(fn); },
};

const winListeners = {};
const sandbox = {
  console: { error: () => {}, log: () => {} },
  localStorage,
  window: {
    matchMedia: () => mql,
    addEventListener: (ev, fn) => { (winListeners[ev] ||= []).push(fn); },
  },
  document: {
    documentElement: {
      getAttribute: (k) => docAttrs[k] ?? null,
      setAttribute: (k, v) => { docAttrs[k] = String(v); },
    },
    getElementById: (id) => elements[id] || null,
  },
  __elements: elements,
  __docAttrs: docAttrs,
  __storageMap: storageMap,
  __triggerMediaChange: (nextMatches) => {
    mediaMatches = Boolean(nextMatches);
    mediaListeners.forEach((fn) => fn({ matches: mediaMatches }));
  },
};
sandbox.globalThis = sandbox;

vm.createContext(sandbox);
vm.runInContext(payload.headJsCode, sandbox);
sandbox.__afterHeadDocAttrs = Object.assign({}, docAttrs);
vm.runInContext(payload.jsCode, sandbox);
vm.runInContext("init();", sandbox);
const out = vm.runInContext("(function() {\n" + payload.tail + "\n})();", sandbox);
process.stdout.write(JSON.stringify(out));
"""


class FakeResponse:
    """Minimal mock response matching polite_http.Response surface."""

    def __init__(
        self,
        *,
        text: str = "",
        data: bytes | None = None,
        json_data: object | None = None,
        json_exc: Exception | None = None,
    ) -> None:
        self._json_data = json_data
        self._json_exc = json_exc
        if json_data is not None and not text:
            text = json.dumps(json_data)
        self.text = text
        self.data = data if data is not None else text.encode("utf-8")

    def json(self) -> object:
        if self._json_exc is not None:
            raise self._json_exc
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.text)


class FakeHttpClient:
    """Recorder mock for polite_http.HttpClient."""

    calls: list[dict[str, object]] = []
    init_kwargs: list[dict[str, object]] = []
    next_response: FakeResponse = FakeResponse(json_data={"ok": True})

    def __init__(self, base_url: str, qps: float, **kwargs: object) -> None:
        self.base_url = base_url
        self.qps = qps
        FakeHttpClient.init_kwargs.append({"base_url": base_url, "qps": qps, **kwargs})

    def fetch(
        self,
        path: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        json_body: object | None = None,
    ) -> FakeResponse:
        FakeHttpClient.calls.append(
            {
                "base_url": self.base_url,
                "path": path,
                "method": method,
                "headers": headers or {},
                "data": data,
                "json_body": json_body,
            }
        )
        return FakeHttpClient.next_response


@pytest.fixture(autouse=True)
def isolate_env_and_http(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """Isolate ambient proxy/cache/license env vars and mock polite_http."""
    for var in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "POLITE_HTTP_LOCK_DIR",
        "POLITE_HTTP_USER_AGENT",
    ):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)

    FakeHttpClient.calls = []
    FakeHttpClient.init_kwargs = []
    FakeHttpClient.next_response = FakeResponse(json_data={"ok": True})
    fake_mod = types.SimpleNamespace(HttpClient=FakeHttpClient)
    monkeypatch.setattr(reactome_analysis, "polite_http", fake_mod)


@pytest.fixture(scope="module")
def dashboard_sample_html() -> str:
    return (REPO_ROOT / "dashboard_sample.html").read_text(encoding="utf-8")


def _single_pathway_data(token: str) -> dict[str, object]:
    return {
        "summary": {"token": token},
        "pathways": [
            {
                "stId": "R-HSA-1",
                "name": "Cell Cycle",
                "entities": {"found": 4, "total": 20, "ratio": 0.2, "pValue": 1e-5, "fdr": 1e-4, "exp": []},
            }
        ],
    }


def _run_cli(argv: list[str]) -> None:
    fast_cmd = argv[0] if argv and argv[0] in reactome_analysis._COMMAND_MAP else None
    parser = reactome_analysis._build_parser(fast_cmd)
    args = parser.parse_args(argv)
    reactome_analysis._dispatch(reactome_analysis._COMMAND_MAP[args.subcommand], args)


def _run_dashboard_js(
    html_content: str,
    script_tail: str,
    *,
    throw_storage: bool = False,
    prefers_dark: bool = False,
    saved_theme: str | None = None,
) -> dict[str, object]:
    """Execute the dashboard's embedded scripts (anti-FOUC head + main) in a Node.js VM harness."""
    assert NODE_BIN is not None, "node is required for dashboard JS tests"
    head_match = re.search(r"<head>.*?<script>\s*(.*?)\s*</script>.*?</head>", html_content, re.S)
    assert head_match is not None, "anti-FOUC head script block missing"
    data_match = _REACTOME_DATA_RE.search(html_content)
    assert data_match is not None, "reactome-data script block missing"
    js_match = re.search(r"<script>\s*(.*?)\s*</script>", html_content[data_match.end() :], re.S)
    assert js_match is not None, "dashboard inline JS block missing"

    proc = subprocess.run(
        [NODE_BIN, "-e", _DASHBOARD_VM_HARNESS],
        input=json.dumps(
            {
                "rawData": data_match.group(1),
                "headJsCode": head_match.group(1),
                "jsCode": js_match.group(1),
                "tail": script_tail,
                "throwStorage": throw_storage,
                "prefersDark": prefers_dark,
                "savedTheme": saved_theme,
            }
        ),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


# ==============================================================================
# 1. HTML / Script / SVG / DOM XSS Escaping Tests
# ==============================================================================


def test_dashboard_escapes_script_breakout_and_title() -> None:
    malicious_data = {
        "summary": {"token": "</script><script>alert(1)</script>", "type": "<b>XSS</b>"},
        "pathways": [
            {
                "stId": 'R-HSA-1" onclick="alert(1)',
                "name": "</script><script>alert(2)</script> & A > B",
                "entities": {"found": 1, "total": 10, "ratio": 0.1, "pValue": 1e-4, "fdr": 1e-3, "exp": []},
            }
        ],
    }
    html_out = dashboard_template.generate_dashboard_html(
        malicious_data,
        title='</title><script>alert("title")</script> & "quoted"',
    )

    assert "</title><script>" not in html_out
    assert "&lt;/title&gt;&lt;script&gt;alert(&quot;title&quot;)&lt;/script&gt;" in html_out
    assert "</script><script>alert(1)</script>" not in html_out
    assert "</script><script>alert(2)</script>" not in html_out
    assert "\\u003c/script\\u003e\\u003cscript\\u003ealert(2)\\u003c/script\\u003e" in html_out

    # Ensure embedded JSON still parses back to the exact original object.
    match = _REACTOME_DATA_RE.search(html_out)
    assert match is not None
    assert json.loads(match.group(1)) == malicious_data


def test_dashboard_sanitizes_svg_comments_uppercase_and_xss(tmp_path: pathlib.Path) -> None:
    svg_file = tmp_path / "diagram.svg"
    svg_file.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!-- <svg>comment trap</svg> -->\n"
        '<SVG width="200" height="100" onload="alert(1)">'
        "<script>alert(2)</script>"
        "<foreignObject><body>evil</body></foreignObject>"
        '<a href="javascript:alert(3)" onclick="alert(4)"><rect width="50" height="50" style="fill:red"/></a>'
        "</SVG>",
        encoding="utf-8",
    )

    html_out = dashboard_template.generate_dashboard_html({"pathways": []}, diagram_path=str(svg_file))
    assert "No diagram image was attached" not in html_out
    assert "<script>alert(2)</script>" not in html_out
    assert "onload=" not in html_out

    img_match = re.search(r'<img id="diagram-view"[^>]+src="data:image/svg\+xml;base64,([^"]+)"', html_out)
    assert img_match is not None, "SVG should be embedded as a sandboxed data:image/svg+xml <img>"

    decoded_svg = base64.b64decode(img_match.group(1)).decode("utf-8")
    assert decoded_svg.startswith("<svg")
    assert "comment trap" not in decoded_svg
    assert "<script" not in decoded_svg.lower()
    assert "foreignobject" not in decoded_svg.lower()
    assert "onload" not in decoded_svg.lower()
    assert "onclick" not in decoded_svg.lower()
    assert "javascript:" not in decoded_svg.lower()
    assert "<rect" in decoded_svg


def test_dashboard_sanitizes_svg_data_html_and_svg_uri_bypasses(tmp_path: pathlib.Path) -> None:
    svg_file = tmp_path / "data_uri_xss.svg"
    svg_file.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
        '<a href="data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=="><rect width="10" height="10"/></a>'
        '<a xlink:href="d&#9;a&#10;ta:text/html,&lt;script&gt;alert(2)&lt;/script&gt;"><rect width="10" height="10"/></a>'
        '<image href="data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMyk+PC9zdmc+"/>'
        '<image href="data:image/png;base64,iVBORw0KGgo="/>'
        '<a href="https://reactome.org"><text>Safe</text></a>'
        "</svg>",
        encoding="utf-8",
    )

    html_out = dashboard_template.generate_dashboard_html({"pathways": []}, diagram_path=str(svg_file))
    img_match = re.search(r'<img id="diagram-view"[^>]+src="data:image/svg\+xml;base64,([^"]+)"', html_out)
    assert img_match is not None

    decoded_svg = base64.b64decode(img_match.group(1)).decode("utf-8")
    assert "data:text/html" not in decoded_svg.lower()
    assert "data:image/svg+xml" not in decoded_svg.lower()
    assert "data:image/png;base64,iVBORw0KGgo=" in decoded_svg
    assert 'href="https://reactome.org"' in decoded_svg


@pytest.mark.parametrize(
    "bad_svg",
    [
        "",
        "not xml at all",
        '<!DOCTYPE svg [<!ENTITY xxe "boom">]><svg>&xxe;</svg>',
        "<html><body>not an svg</body></html>",
    ],
)
def test_dashboard_rejects_malformed_or_entity_svg(tmp_path: pathlib.Path, bad_svg: str) -> None:
    svg_file = tmp_path / "bad.svg"
    svg_file.write_text(bad_svg, encoding="utf-8")
    with pytest.raises(ValueError):
        dashboard_template.generate_dashboard_html({"pathways": []}, diagram_path=str(svg_file))


def test_dashboard_rejects_invalid_utf8_svg(tmp_path: pathlib.Path) -> None:
    svg_file = tmp_path / "bad_utf8.svg"
    svg_file.write_bytes(b"\xff\xfe<svg></svg>")
    with pytest.raises(ValueError, match="UTF-8"):
        dashboard_template.generate_dashboard_html({"pathways": []}, diagram_path=str(svg_file))


@requires_node
def test_dashboard_dom_xss_escaping_and_delegated_clicks() -> None:
    data = {
        "summary": {"token": "TOK1", "type": '<img src=x onerror="alert(1)">'},
        "identifiers": ["TP53'\"><svg/onload=alert(1)>"],
        "pathways": [
            {
                "stId": 'R-HSA-1" onclick="alert(1)',
                "name": 'Pathway A & B <img src=x onerror=alert(2)> "quoted" \'single\'',
                "entities": {
                    "found": 1,
                    "total": 5,
                    "ratio": 0.2,
                    "pValue": 1e-4,
                    "fdr": 1e-3,
                    "exp": ["TP53'\"><svg/onload=alert(1)>"],
                },
            }
        ],
    }
    html_out = dashboard_template.generate_dashboard_html(data)
    res = _run_dashboard_js(
        html_out,
        """
        const barHtml = __elements["bar-chart-container"].innerHTML;
        const distHtml = __elements["distribution-chart-container"].innerHTML;
        const tableHtml = __elements["table-body"].innerHTML;
        const chipsHtml = __elements["highlight-chips-container"].innerHTML;

        // Exercise delegated click handlers on bar-chart and candidate gene chips.
        const fakeBarGroup = {
          getAttribute: (k) => (k === "data-pathway-name" ? 'Pathway A & B <img src=x onerror=alert(2)> "quoted" \\'single\\'' : null),
        };
        __elements["bar-chart-container"].dispatch("click", {
          target: { closest: (sel) => (sel === ".bar-group" ? fakeBarGroup : null) },
        });
        const searchAfterBarClick = __elements["search-input"].value;

        const fakeChip = {
          getAttribute: (k) => (k === "data-gene" ? "TP53'\\"><svg/onload=alert(1)>" : null),
        };
        __elements["highlight-chips-container"].dispatch("click", {
          target: { closest: (sel) => (sel === ".gene-chip" ? fakeChip : null) },
        });
        const activeGeneAfterChipClick = __elements["active-gene-name"].textContent;

        return {
          barHtml,
          distHtml,
          tableHtml,
          chipsHtml,
          searchAfterBarClick,
          activeGeneAfterChipClick,
        };
        """,
    )
    for key in ("barHtml", "distHtml", "tableHtml", "chipsHtml"):
        rendered = str(res[key])
        assert 'onclick="' not in rendered and "onclick='" not in rendered, f"Unescaped inline onclick in {key}"
        assert "<img " not in rendered, f"Unescaped <img> injected in {key}"
        assert "<svg/onload" not in rendered, f"Unescaped <svg> injected in {key}"

    assert "&amp;" in str(res["tableHtml"])
    assert "R-HSA-1&quot; onclick=&quot;alert(1)" in str(res["tableHtml"])
    assert "R-HSA-1%22%20onclick%3D%22alert(1)" in str(res["tableHtml"])
    assert res["searchAfterBarClick"] == 'Pathway A & B <img src=x onerror=alert(2)> "quoted" \'single\''
    assert res["activeGeneAfterChipClick"] == "TP53'\"><svg/onload=alert(1)>"


# ==============================================================================
# 2. Single-line JSON Import & Input Handling Tests
# ==============================================================================


def test_import_json_preserves_single_line_json(tmp_path: pathlib.Path) -> None:
    out_file = tmp_path / "imported.json"
    payload = '{"summary": {"token": "abc"}, "pathways": []}'
    _run_cli(["import-json", "--data", payload, "--output", str(out_file)])

    assert len(FakeHttpClient.calls) == 1
    call = FakeHttpClient.calls[0]
    assert call["path"] == "import/"
    assert call["method"] == "POST"
    assert call["json_body"] == {"summary": {"token": "abc"}, "pathways": []}
    assert call["data"] is None


def test_import_json_fails_closed_on_invalid_json(tmp_path: pathlib.Path) -> None:
    out_file = tmp_path / "imported.json"
    with pytest.raises(ValueError, match="Invalid JSON"):
        _run_cli(["import-json", "--data", '{"broken": ', "--output", str(out_file)])
    assert FakeHttpClient.calls == []


def test_import_form_preserves_json_and_sets_json_content_type(tmp_path: pathlib.Path) -> None:
    out_file = tmp_path / "imported.json"
    payload = '{"summary": {"token": "abc"}, "pathways": []}'
    _run_cli(["import-form", "--data", payload, "--output", str(out_file)])

    assert len(FakeHttpClient.calls) == 1
    call = FakeHttpClient.calls[0]
    body = call["data"]
    assert isinstance(body, bytes)
    decoded = body.decode("utf-8")
    assert payload in decoded
    assert "Content-Type: application/json" in decoded
    assert 'filename="analysis.json"' in decoded
    assert "boundary=----ReactomeBoundary" in call["headers"]["Content-Type"]
    assert call["headers"]["Content-Type"] != "multipart/form-data; boundary=----ReactomeBoundary"


def test_input_truthiness_mutual_exclusion_and_empty_fail_closed(tmp_path: pathlib.Path) -> None:
    genes = tmp_path / "genes.txt"
    genes.write_text("TP53\nBRCA1\n", encoding="utf-8-sig")
    out_file = tmp_path / "out.json"

    # Explicit --data "" must NOT fall back to --file via truthiness.
    with pytest.raises(ValueError):
        _run_cli(["analyze", "--data", "", "--file", str(genes), "--output", str(out_file)])

    # Passing both --data and --file fails closed.
    with pytest.raises(ValueError, match="only one"):
        _run_cli(["analyze", "--data", "TP53", "--file", str(genes), "--output", str(out_file)])

    # Neither --data nor --file fails closed.
    with pytest.raises(ValueError, match="Input required"):
        _run_cli(["analyze", "--output", str(out_file)])

    # Empty --data fails closed.
    with pytest.raises(ValueError, match="empty"):
        _run_cli(["analyze", "--data", "   ", "--output", str(out_file)])

    # Empty/invalid --url fails closed.
    with pytest.raises(ValueError, match="Invalid URL"):
        _run_cli(["analyze-url", "--url", "", "--output", str(out_file)])
    with pytest.raises(ValueError, match="Invalid URL"):
        _run_cli(["analyze-url", "--url", "ftp://example.com/list.txt", "--output", str(out_file)])

    assert FakeHttpClient.calls == []

    # Valid --file with UTF-8 BOM works cleanly.
    _run_cli(["analyze", "--file", str(genes), "--output", str(out_file)])
    assert FakeHttpClient.calls[0]["data"] == b"TP53\nBRCA1"


# ==============================================================================
# 3. CLI / API Parity & Flag Wiring Tests
# ==============================================================================


def test_all_53_commands_registered_and_parity_fixed(tmp_path: pathlib.Path) -> None:
    assert len(reactome_analysis.COMMANDS) == 53
    full_parser = reactome_analysis._build_parser()
    assert len(full_parser._subparsers._group_actions[0].choices) == 53
    out_file = tmp_path / "out.json"

    # token-binned wires --bin-size to binSize query param.
    _run_cli(["token-binned", "--token", "TOK123", "--bin-size", "50", "--output", str(out_file)])
    req_path = str(FakeHttpClient.calls[-1]["path"])
    parsed = urllib.parse.urlsplit(req_path)
    assert parsed.path == "token/TOK123/pathways/binned"
    assert urllib.parse.parse_qs(parsed.query) == {"binSize": ["50"]}

    # token-page accepts documented Common flags.
    FakeHttpClient.next_response = FakeResponse(text="3")
    _run_cli(
        [
            "token-page",
            "--token",
            "TOK123",
            "--pathway",
            "R-HSA-69278",
            "--page-size",
            "25",
            "--sort-by",
            "ENTITIES_FDR",
            "--order",
            "ASC",
            "--species",
            "9606",
            "--interactors",
            "--output",
            str(out_file),
        ]
    )
    parsed = urllib.parse.urlsplit(str(FakeHttpClient.calls[-1]["path"]))
    assert parsed.path == "token/TOK123/page/R-HSA-69278"
    qs = urllib.parse.parse_qs(parsed.query)
    assert qs["pageSize"] == ["25"]
    assert qs["sortBy"] == ["ENTITIES_FDR"]
    assert qs["order"] == ["ASC"]
    assert qs["species"] == ["9606"]
    assert qs["interactors"] == ["true"]

    # report / download-found / download-pathways do NOT duplicate path params into query string.
    FakeHttpClient.next_response = FakeResponse(data=b"%PDF-1.4")
    _run_cli(["report", "--token", "TOK123", "--species", "Homo sapiens", "--output", str(tmp_path / "r.pdf")])
    assert FakeHttpClient.calls[-1]["path"] == "report/TOK123/Homo%20sapiens/report.pdf"

    FakeHttpClient.next_response = FakeResponse(text="id,name\n1,TP53\n")
    _run_cli(["download-found", "--token", "TOK123", "--resource", "TOTAL", "--output", str(tmp_path / "f.csv")])
    assert FakeHttpClient.calls[-1]["path"] == "download/TOK123/entities/found/TOTAL/found.csv"

    _run_cli(["download-pathways", "--token", "TOK123", "--resource", "TOTAL", "--output", str(tmp_path / "p.csv")])
    assert FakeHttpClient.calls[-1]["path"] == "download/TOK123/pathways/TOTAL/pathways.csv"

    # download-result-gz requests application/gzip, not application/json.
    FakeHttpClient.next_response = FakeResponse(data=b"\x1f\x8b\x08")
    _run_cli(["download-result-gz", "--token", "TOK123", "--output", str(tmp_path / "res.json.gz")])
    assert FakeHttpClient.calls[-1]["headers"]["Accept"] == "application/gzip"

    # HttpClient initialized with non-empty default user_agent and bounded timeout/retries.
    init_cfg = FakeHttpClient.init_kwargs[-1]
    assert init_cfg["user_agent"] == "reactome-database-visualize-skill/1.0"
    assert init_cfg["timeout"] == 30.0
    assert init_cfg["max_retries"] == 3


# ==============================================================================
# 4. Fail-Closed --diagram and --input for Dashboard
# ==============================================================================


def test_dashboard_cli_input_and_diagram_fail_closed_and_bom(tmp_path: pathlib.Path) -> None:
    bom_json = tmp_path / "bom.json"
    bom_json.write_text(json.dumps({"summary": {"token": "T1"}, "pathways": []}), encoding="utf-8-sig")
    out_html = tmp_path / "dash.html"

    # UTF-8 BOM JSON succeeds cleanly.
    _run_cli(["dashboard", "--input", str(bom_json), "--output", str(out_html)])
    assert out_html.is_file()

    # Nonexistent --diagram fails closed.
    with pytest.raises(ValueError, match="--diagram"):
        _run_cli(["dashboard", "--input", str(bom_json), "--diagram", str(tmp_path / "missing.svg"), "--output", str(out_html)])

    # Empty string --diagram fails closed.
    with pytest.raises(ValueError, match="--diagram"):
        _run_cli(["dashboard", "--input", str(bom_json), "--diagram", "", "--output", str(out_html)])

    # Zero-byte --diagram fails closed.
    empty_png = tmp_path / "empty.png"
    empty_png.write_bytes(b"")
    with pytest.raises(ValueError, match="--diagram"):
        _run_cli(["dashboard", "--input", str(bom_json), "--diagram", str(empty_png), "--output", str(out_html)])

    # Directory as --input fails closed.
    with pytest.raises(ValueError, match="not found"):
        _run_cli(["dashboard", "--input", str(tmp_path), "--output", str(out_html)])

    # Non-object JSON (null) fails closed.
    null_json = tmp_path / "null.json"
    null_json.write_text("null", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object or array"):
        _run_cli(["dashboard", "--input", str(null_json), "--output", str(out_html)])


# ==============================================================================
# 5 & 6. localStorage Guard & Scientific Data Rendering (Node.js VM)
# ==============================================================================


@requires_node
def test_localstorage_security_error_does_not_abort_dashboard_init() -> None:
    html_out = dashboard_template.generate_dashboard_html(_single_pathway_data("TOK_STORAGE"))
    res = _run_dashboard_js(
        html_out,
        """
        __elements["themeBtnDark"].dispatch("click");
        return {
          total: __elements["stat-total-pathways"].textContent,
          theme: __docAttrs["data-theme"],
          preference: __docAttrs["data-theme-preference"],
          hasTableRow: __elements["table-body"].innerHTML.includes("R-HSA-1"),
          hasBarChart: __elements["bar-chart-container"].innerHTML.includes("<svg"),
        };
        """,
        throw_storage=True,
    )
    assert res == {
        "total": 1,
        "theme": "dark",
        "preference": "dark",
        "hasTableRow": True,
        "hasBarChart": True,
    }


def _assert_icon_only_theme_selector_markup(html_content: str) -> None:
    """Assert icon-only Light/Dark/System selector markup and scoped theme CSS."""
    assert 'id="theme-btn"' not in html_content
    assert 'id="theme-text"' not in html_content
    assert "onclick=\"toggleTheme()\"" not in html_content

    style_match = re.search(r"<style>(.*?)</style>", html_content, re.S)
    assert style_match is not None
    # Bare [data-theme="dark"] would inadvertently match #themeBtnDark[data-theme="dark"].
    assert ':root[data-theme="dark"]' in style_match.group(1)
    assert re.search(r'(?<!:root)\[data-theme="(?:dark|light)"\]', style_match.group(1)) is None

    group_match = re.search(
        r'<div id="themeSelector"[^>]*role="group"[^>]*aria-label="Color theme"[^>]*>(.*?)</div>',
        html_content,
        re.S,
    )
    assert group_match is not None, "themeSelector group missing"
    group_inner = group_match.group(1)

    buttons = re.findall(r"<button\b([^>]*)>(.*?)</button>", group_inner, re.S)
    assert len(buttons) == 3

    expected = [
        ("themeBtnLight", "light", "Light theme"),
        ("themeBtnDark", "dark", "Dark theme"),
        ("themeBtnSystem", "system", "System theme"),
    ]
    for (attrs, body), (btn_id, mode, label) in zip(buttons, expected, strict=True):
        assert f'id="{btn_id}"' in attrs
        assert f'data-theme="{mode}"' in attrs
        assert f'title="{label}"' in attrs
        assert f'aria-label="{label}"' in attrs
        assert 'aria-pressed="false"' in attrs
        assert "onclick=" not in attrs
        assert "<svg " in body and "</svg>" in body
        visible_text = re.sub(r"<[^>]+>", "", body).strip()
        assert visible_text == "", f"Theme button {btn_id} must have zero visible text, got {visible_text!r}"

    # Ensure no stray visible text exists between the buttons inside #themeSelector.
    group_without_buttons = re.sub(r"<button\b.*?</button>", "", group_inner, flags=re.S)
    assert re.sub(r"<[^>]+>", "", group_without_buttons).strip() == ""


def test_theme_selector_icon_only_markup_in_template_and_sample(dashboard_sample_html: str) -> None:
    generated = dashboard_template.generate_dashboard_html({"pathways": []})
    _assert_icon_only_theme_selector_markup(generated)
    _assert_icon_only_theme_selector_markup(dashboard_sample_html)


@requires_node
def test_theme_selector_light_dark_system_and_live_media_updates() -> None:
    html_out = dashboard_template.generate_dashboard_html(_single_pathway_data("TOK_THEME"))

    # Default preference is "system": follows OS dark preference (anti-FOUC + init + live updates).
    res = _run_dashboard_js(
        html_out,
        """
        const btnState = () => ({
          light: [__elements["themeBtnLight"].getAttribute("aria-pressed"), __elements["themeBtnLight"].classList.contains("active")],
          dark: [__elements["themeBtnDark"].getAttribute("aria-pressed"), __elements["themeBtnDark"].classList.contains("active")],
          system: [__elements["themeBtnSystem"].getAttribute("aria-pressed"), __elements["themeBtnSystem"].classList.contains("active")],
        });
        const initial = {
          afterHead: __afterHeadDocAttrs,
          theme: __docAttrs["data-theme"],
          pref: __docAttrs["data-theme-preference"],
          btns: btnState(),
          barIsDark: __elements["bar-chart-container"].innerHTML.includes("#38bdf8"),
          distIsDark: __elements["distribution-chart-container"].innerHTML.includes("#38bdf8"),
        };

        // Live system switch dark -> light updates effective theme and refreshes SVG charts.
        __triggerMediaChange(false);
        const afterMediaLight = {
          theme: __docAttrs["data-theme"],
          pref: __docAttrs["data-theme-preference"],
          barIsLight: __elements["bar-chart-container"].innerHTML.includes("#2563eb"),
          distIsLight: __elements["distribution-chart-container"].innerHTML.includes("#2563eb"),
        };

        // Clicking Dark persists "dark" and locks against OS media changes.
        __elements["themeBtnDark"].dispatch("click");
        __triggerMediaChange(false);
        const afterDarkClick = {
          theme: __docAttrs["data-theme"],
          pref: __docAttrs["data-theme-preference"],
          stored: __storageMap["reactome_theme"],
          btns: btnState(),
          barIsDark: __elements["bar-chart-container"].innerHTML.includes("#38bdf8"),
        };

        // Clicking Light persists "light" and locks against OS dark change.
        __elements["themeBtnLight"].dispatch("click");
        __triggerMediaChange(true);
        const afterLightClick = {
          theme: __docAttrs["data-theme"],
          pref: __docAttrs["data-theme-preference"],
          stored: __storageMap["reactome_theme"],
          btns: btnState(),
          barIsLight: __elements["bar-chart-container"].innerHTML.includes("#2563eb"),
        };

        // Clicking System returns to live OS dark preference (currently true).
        __elements["themeBtnSystem"].dispatch("click");
        const afterSystemClick = {
          theme: __docAttrs["data-theme"],
          pref: __docAttrs["data-theme-preference"],
          stored: __storageMap["reactome_theme"],
          btns: btnState(),
          barIsDark: __elements["bar-chart-container"].innerHTML.includes("#38bdf8"),
        };

        return { initial, afterMediaLight, afterDarkClick, afterLightClick, afterSystemClick };
        """,
        prefers_dark=True,
    )

    assert res["initial"]["afterHead"] == {"data-theme": "dark", "data-theme-preference": "system"}
    assert res["initial"]["theme"] == "dark"
    assert res["initial"]["pref"] == "system"
    assert res["initial"]["btns"] == {"light": ["false", False], "dark": ["false", False], "system": ["true", True]}
    assert res["initial"]["barIsDark"] is True
    assert res["initial"]["distIsDark"] is True

    assert res["afterMediaLight"] == {"theme": "light", "pref": "system", "barIsLight": True, "distIsLight": True}
    assert res["afterDarkClick"] == {
        "theme": "dark",
        "pref": "dark",
        "stored": "dark",
        "btns": {"light": ["false", False], "dark": ["true", True], "system": ["false", False]},
        "barIsDark": True,
    }
    assert res["afterLightClick"] == {
        "theme": "light",
        "pref": "light",
        "stored": "light",
        "btns": {"light": ["true", True], "dark": ["false", False], "system": ["false", False]},
        "barIsLight": True,
    }
    assert res["afterSystemClick"] == {
        "theme": "dark",
        "pref": "system",
        "stored": "system",
        "btns": {"light": ["false", False], "dark": ["false", False], "system": ["true", True]},
        "barIsDark": True,
    }

    # Saved explicit "light" overrides prefers_dark=True from the anti-FOUC script onward.
    saved_res = _run_dashboard_js(
        html_out,
        """
        return {
          afterHead: __afterHeadDocAttrs,
          theme: __docAttrs["data-theme"],
          pref: __docAttrs["data-theme-preference"],
          lightPressed: __elements["themeBtnLight"].getAttribute("aria-pressed"),
        };
        """,
        prefers_dark=True,
        saved_theme="light",
    )
    assert saved_res == {
        "afterHead": {"data-theme": "light", "data-theme-preference": "light"},
        "theme": "light",
        "pref": "light",
        "lightPressed": "true",
    }


@requires_node
def test_committed_dashboard_sample_in_parity_with_template(dashboard_sample_html: str) -> None:
    res = _run_dashboard_js(
        dashboard_sample_html,
        """
        return {
          total: __elements["stat-total-pathways"].textContent,
          entities: __elements["stat-entities"].textContent,
          chipsDisplay: __elements["highlight-chips-container"].style.display,
          chipsHtml: __elements["highlight-chips-container"].innerHTML,
        };
        """,
        throw_storage=True,
    )
    assert res["total"] == 51
    assert res["entities"] == "N/A"
    assert res["chipsDisplay"] == "none"
    assert "TP53" not in str(res["chipsHtml"])


@requires_node
def test_scientific_data_rendering_fdr_zero_null_no_fake_genes_and_bar_chart_stability() -> None:
    yeast_data = {
        "summary": {"token": "YEAST123", "type": "OVERREPRESENTATION"},
        "identifiersNotFound": 0,
        "pathways": [
            {
                "stId": "R-SCE-2",
                "name": "Zeta Pathway",
                "entities": {"found": 2, "total": 10, "ratio": 0.2, "pValue": 0.02, "fdr": 0.04, "exp": []},
            },
            {
                "stId": "R-SCE-1",
                "name": "Alpha Pathway",
                "entities": {"found": 5, "total": 10, "ratio": 0.5, "pValue": 0, "fdr": 0, "exp": []},
            },
            {
                "stId": "R-SCE-3",
                "name": "Missing Stats Pathway",
                "entities": {"found": 1, "total": 10, "ratio": 0.1, "pValue": None, "fdr": None, "exp": []},
            },
        ],
    }
    html_out = dashboard_template.generate_dashboard_html(yeast_data)
    res = _run_dashboard_js(
        html_out,
        """
        // Initial distribution: 2 significant (fdr=0 and fdr=0.04), NOT 3 (fdr=null must not count).
        const distHtml = __elements["distribution-chart-container"].innerHTML;
        const entitiesStat = __elements["stat-entities"].textContent;
        const chipsHtml = __elements["highlight-chips-container"].innerHTML;
        const chipsDisplay = __elements["highlight-chips-container"].style.display;

        // Show all pathways and sort ascending by FDR (col 5).
        __elements["fdr-filter"].value = "1.0";
        sortTable(0);
        sortTable(5);
        const orderAfterFdrSort = pathwaysList.map(p => p.stId);
        const tableHtmlAll = __elements["table-body"].innerHTML;

        // Capture initial bar chart order, then sort table by Name DESC and switch theme.
        const barBefore = __elements["bar-chart-container"].innerHTML;
        sortTable(1);
        sortTable(1); // flips to DESC by name (Zeta first)
        setTheme("dark");
        const barAfter = __elements["bar-chart-container"].innerHTML;

        return {
          distHtml,
          entitiesStat,
          chipsHtml,
          chipsDisplay,
          orderAfterFdrSort,
          tableHtmlAll,
          barBeforeFirstIdx: barBefore.indexOf("Alpha Pathway"),
          barBeforeSecondIdx: barBefore.indexOf("Zeta Pathway"),
          barAfterFirstIdx: barAfter.indexOf("Alpha Pathway"),
          barAfterSecondIdx: barAfter.indexOf("Zeta Pathway"),
        };
        """,
    )

    # No hardcoded cancer genes on yeast dataset; coverage is N/A instead of pathway count.
    assert res["chipsDisplay"] == "none"
    assert "TP53" not in str(res["chipsHtml"])
    assert res["entitiesStat"] == "N/A"

    # fdr: null is NOT counted as significant (2/3 = 67%, not 3/3 = 100%).
    assert ">67%<" in str(res["distHtml"])
    assert ">2</span> <span style=\"color: #475569;\">Significant Pathways" in str(res["distHtml"])

    # fdr === 0 sorts FIRST, fdr === 0.04 second, fdr === null LAST.
    assert res["orderAfterFdrSort"] == ["R-SCE-1", "R-SCE-2", "R-SCE-3"]

    # Missing Stats Pathway renders "-" rather than "0.000e+0" for null FDR/pValue.
    table_html = str(res["tableHtmlAll"])
    missing_row = table_html.split("R-SCE-3")[1].split("</tr>")[0]
    assert "0.000e+0" not in missing_row

    # Bar chart keeps Alpha (fdr=0) ahead of Zeta (fdr=0.04) even after sortTable + setTheme.
    assert 0 <= int(res["barBeforeFirstIdx"]) < int(res["barBeforeSecondIdx"])
    assert 0 <= int(res["barAfterFirstIdx"]) < int(res["barAfterSecondIdx"])


@requires_node
def test_active_gene_banner_count_respects_fdr_filter() -> None:
    data = {
        "identifiers": ["GENE1"],
        "pathways": [
            {"stId": "R-1", "name": "GENE1 High", "entities": {"fdr": 0.001, "exp": ["GENE1"]}},
            {"stId": "R-2", "name": "GENE1 Low", "entities": {"fdr": 0.5, "exp": ["GENE1"]}},
        ],
    }
    html_out = dashboard_template.generate_dashboard_html(data)
    res = _run_dashboard_js(
        html_out,
        """
        filterByCandidateEntity("GENE1");
        const countAt005 = __elements["active-gene-count"].textContent;
        __elements["fdr-filter"].value = "1.0";
        filterTable();
        const countAtAll = __elements["active-gene-count"].textContent;
        return { countAt005, countAtAll };
        """,
    )
    assert res == {"countAt005": 1, "countAtAll": 2}


# ==============================================================================
# 7. NaN/Bounds Validation, Non-JSON 200, URL Traversal, --output & LF Newlines
# ==============================================================================


@pytest.mark.parametrize(
    "bad_argv",
    [
        ["analyze", "--data", "TP53", "--fdr", "nan", "--output", "out.json"],
        ["analyze", "--data", "TP53", "--fdr", "inf", "--output", "out.json"],
        ["analyze", "--data", "TP53", "--fdr", "-0.1", "--output", "out.json"],
        ["analyze", "--data", "TP53", "--fdr", "1.5", "--output", "out.json"],
        ["analyze", "--data", "TP53", "--p-value", "nan", "--output", "out.json"],
        ["analyze", "--data", "TP53", "--page-size", "0", "--output", "out.json"],
        ["analyze", "--data", "TP53", "--page", "0", "--output", "out.json"],
        ["token-binned", "--token", "T1", "--bin-size", "0", "--output", "out.json"],
        ["search", "--query", "TP53", "--rows", "0", "--output", "out.json"],
        ["search", "--query", "TP53", "--start", "-1", "--output", "out.json"],
    ],
)
def test_cli_rejects_nan_and_out_of_bounds_numeric_flags(bad_argv: list[str]) -> None:
    parser = reactome_analysis._build_parser(bad_argv[0])
    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(bad_argv)
    assert exc_info.value.code == 2


def test_filter_pathways_excludes_none_and_rejects_nan() -> None:
    sample = {
        "pathways": [
            {"stId": "R-1", "entities": {"fdr": 0.01, "pValue": 0.001}},
            {"stId": "R-2", "entities": {"fdr": None, "pValue": 0.001}},
            {"stId": "R-3", "entities": {"fdr": 0.2, "pValue": 0.1}},
        ]
    }
    filtered = reactome_analysis._filter_pathways(sample, fdr=0.05)
    assert [p["stId"] for p in filtered["pathways"]] == ["R-1"]

    with pytest.raises(ValueError, match="--fdr"):
        reactome_analysis._filter_pathways(sample, fdr=float("nan"))


def test_non_json_http_200_fails_closed(tmp_path: pathlib.Path) -> None:
    FakeHttpClient.next_response = FakeResponse(text="<html><body>Captive Portal</body></html>")
    out_file = tmp_path / "out.json"
    with pytest.raises(ValueError, match="Expected JSON response"):
        _run_cli(["identifier", "--id", "TP53", "--output", str(out_file)])
    assert not out_file.exists()


@pytest.mark.parametrize("bad_id", ["..", ".", "a/../b", ""])
def test_url_path_rejects_dot_segments_and_empty_params(tmp_path: pathlib.Path, bad_id: str) -> None:
    out_file = tmp_path / "out.json"
    with pytest.raises(ValueError):
        _run_cli(["identifier", "--id", bad_id, "--output", str(out_file)])
    assert FakeHttpClient.calls == []


def test_output_path_validation_and_lf_newlines(tmp_path: pathlib.Path) -> None:
    for bad_out in ("", "   ", str(tmp_path)):
        with pytest.raises(ValueError, match="--output"):
            _run_cli(["db-name", "--output", bad_out])
    assert FakeHttpClient.calls == []

    # CSV text output writes without doubling CRLF.
    FakeHttpClient.next_response = FakeResponse(text="col1,col2\r\na,b\r\n")
    csv_out = tmp_path / "found.csv"
    _run_cli(["download-found", "--token", "TOK1", "--output", str(csv_out)])
    assert csv_out.read_bytes() == b"col1,col2\r\na,b\r\n"


# ==============================================================================
# 8. UTF-8 / cp1252 Stdio Safety
# ==============================================================================


def test_cp1252_stdio_handles_unicode_errors_without_encode_crash(tmp_path: pathlib.Path) -> None:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "cp1252"
    env["XDG_CACHE_HOME"] = str(tmp_path / "xdg")

    bad_path = str(tmp_path / "NF-κB_α_→_\ufffd.json")
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "reactome_analysis.py"),
            "dashboard",
            "--input",
            bad_path,
            "--output",
            str(tmp_path / "out.html"),
        ],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
    )
    assert proc.returncode == 1
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    assert "UnicodeEncodeError" not in stderr_text
    assert "Error executing command 'dashboard'" in stderr_text


# ==============================================================================
# 9. EULA Read-Only CWD Safety & Offline Dashboard Cleanliness
# ==============================================================================


def test_offline_dashboard_and_api_license_in_readonly_cwd(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ro_dir = tmp_path / "readonly_cwd"
    ro_dir.mkdir()
    out_dir = tmp_path / "writable_out"
    out_dir.mkdir()

    sample_json = out_dir / "analysis.json"
    sample_json.write_text(json.dumps({"pathways": []}), encoding="utf-8")

    ro_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        monkeypatch.chdir(ro_dir)

        # Offline dashboard must NOT touch .licenses/ or emit EULA/warnings.
        _run_cli(["dashboard", "--input", str(sample_json), "--output", str(out_dir / "dash.html")])
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == ""
        assert not (ro_dir / ".licenses").exists()

        # API command in read-only CWD prints EULA to stderr (not stdout) and falls back cleanly to XDG cache.
        FakeHttpClient.next_response = FakeResponse(text="reactome")
        _run_cli(["db-name", "--output", str(out_dir / "db.json")])
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Reactome Knowledgebase Terms & Licensing Notice" in captured.err
        assert "Warning: Could not write license" not in captured.err

        fallback_file = pathlib.Path(os.environ["XDG_CACHE_HOME"]) / "reactome-database-visualize-skill" / "reactome_database_LICENSE.txt"
        assert fallback_file.is_file()

        # Second invocation sees cached acknowledgement and emits nothing.
        _run_cli(["db-name", "--output", str(out_dir / "db2.json")])
        captured2 = capsys.readouterr()
        assert captured2.out == ""
        assert captured2.err == ""
    finally:
        ro_dir.chmod(stat.S_IRWXU)
