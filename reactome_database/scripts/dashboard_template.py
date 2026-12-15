"""Interactive HTML/CSS/JS Dashboard Generator for Reactome Analysis Results.

Produces self-contained single-file dashboards with light/dark theme toggles,
statistical charts, sortable data tables, and an interactive pan/zoom pathway diagram viewer.
"""

from __future__ import annotations

import base64
import html
import json
import os
import pathlib
import re
import stat
import typing
import xml.etree.ElementTree as ET

DEFAULT_DASHBOARD_TITLE = "Reactome Pathway Analysis Dashboard"

_DANGEROUS_SVG_TAGS = frozenset({"script", "foreignobject", "iframe", "object", "embed"})
_URI_ATTRS = frozenset({"href", "src", "action", "formaction"})
_UNSAFE_URI_RE = re.compile(r"^\s*(?:javascript|vbscript|data\s*:\s*text/html)\s*:", re.IGNORECASE)
_UNSAFE_STYLE_RE = re.compile(r"(?:javascript\s*:|expression\s*\()", re.IGNORECASE)
_CONTROL_OR_SPACE_RE = re.compile(r"[\x00-\x20]+")
# Strip only an anchored XML declaration so expat processes UTF-8 input without regex backtracking.
_XML_DECL_RE = re.compile(r"\A<\?xml[^?>]*\?>\s*", re.IGNORECASE)
_ENTITY_DECL_RE = re.compile(r"<!ENTITY\b", re.IGNORECASE)
_RASTER_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".png": "image/png",
}
# Escape HTML/script-breaking characters and JS line terminators in a single pass.
_SCRIPT_JSON_ESCAPES = str.maketrans(
    {
        "&": "\\u0026",
        "<": "\\u003c",
        ">": "\\u003e",
        "\u2028": "\\u2028",
        "\u2029": "\\u2029",
    }
)
_NO_DIAGRAM_HTML = (
    '<div style="color: var(--text-muted); font-size: 0.95rem; padding: 3rem;">'
    "No diagram image was attached during export. Use "
    "<code>diagram --id &lt;ST_ID&gt; --highlight &lt;GENE&gt;</code> "
    "to render diagram assets.</div>"
)


def _local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1].lower()


def _is_unsafe_svg_attr(attr_local: str, attr_val: str) -> bool:
    if attr_local.startswith("on"):
        return True
    if attr_local in _URI_ATTRS:
        # Strip ASCII whitespace/control chars to defeat obfuscated schemes (e.g. "java\tscript:").
        return _UNSAFE_URI_RE.match(_CONTROL_OR_SPACE_RE.sub("", attr_val)) is not None
    return attr_local == "style" and _UNSAFE_STYLE_RE.search(attr_val) is not None


def _sanitize_svg(svg_text: str) -> bytes:
    """Validate and sanitize SVG XML so it is safe to embed."""
    stripped = svg_text.lstrip()
    if not stripped:
        raise ValueError("--diagram SVG file is empty.")
    if _ENTITY_DECL_RE.search(stripped):
        raise ValueError("--diagram SVG must not contain XML entity declarations.")

    cleaned = _XML_DECL_RE.sub("", stripped)
    if not cleaned:
        raise ValueError("--diagram SVG file contains no root SVG element.")

    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as err:
        raise ValueError(f"--diagram SVG is not well-formed XML: {err}") from err

    if _local_name(root.tag) != "svg":
        raise ValueError(f"--diagram SVG root element must be <svg>, got <{root.tag}>.")

    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

    # Normalize uppercase <SVG> root tags for consistent serialized output.
    if "}" in root.tag:
        ns_prefix = root.tag.rsplit("}", 1)[0]
        root.tag = f"{ns_prefix}}}svg"
    else:
        root.tag = "svg"
        root.attrib.setdefault("xmlns", "http://www.w3.org/2000/svg")

    # Iterative DFS avoids recursion-depth crashes on deeply nested untrusted SVGs.
    stack = [root]
    while stack:
        elem = stack.pop()
        to_delete: list[str] | None = None
        for attr, attr_val in elem.attrib.items():
            if _is_unsafe_svg_attr(_local_name(attr), attr_val):
                if to_delete is None:
                    to_delete = []
                to_delete.append(attr)
        if to_delete is not None:
            for attr in to_delete:
                del elem.attrib[attr]

        kept: list[ET.Element] | None = None
        for idx, child in enumerate(elem):
            if _local_name(child.tag) in _DANGEROUS_SVG_TAGS:
                if kept is None:
                    kept = list(elem[:idx])
            else:
                stack.append(child)
                if kept is not None:
                    kept.append(child)
        if kept is not None:
            elem[:] = kept

    return ET.tostring(root, encoding="utf-8", xml_declaration=False)


def _render_diagram_element(diagram_path: str | None) -> str:
    """Read, validate (and sanitize if SVG), and return the embedded diagram HTML element."""
    if diagram_path is None:
        return _NO_DIAGRAM_HTML
    if not isinstance(diagram_path, str) or not diagram_path.strip():
        raise ValueError("--diagram path must not be empty.")

    diag_file = pathlib.Path(diagram_path).expanduser()
    try:
        with open(diag_file, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise ValueError(f"--diagram file not found: {diagram_path}")
            raw_bytes = fh.read()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as err:
        raise ValueError(f"--diagram file not found: {diagram_path}") from err

    if not raw_bytes:
        raise ValueError(f"--diagram file is empty: {diagram_path}")

    suffix = diag_file.suffix.lower()
    if suffix == ".svg":
        try:
            svg_text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as err:
            raise ValueError(f"--diagram SVG file is not valid UTF-8: {err}") from err
        payload = _sanitize_svg(svg_text)
        mime = "image/svg+xml"
    else:
        payload = raw_bytes
        mime = _RASTER_MIME_TYPES.get(suffix, "image/png")

    diagram_b64 = base64.b64encode(payload).decode("ascii")
    return f'<img id="diagram-view" class="diagram-img" src="data:{mime};base64,{diagram_b64}" alt="Pathway Diagram" />'


def generate_dashboard_html(
    data: dict[str, typing.Any] | list[typing.Any],
    diagram_path: str | None = None,
    title: str = DEFAULT_DASHBOARD_TITLE,
) -> str:
    """Generate self-contained HTML dashboard string from analysis data."""
    if not isinstance(data, (dict, list)):
        raise ValueError(f"Expected analysis data to be a JSON object or array, got {type(data).__name__}.")

    diagram_element = _render_diagram_element(diagram_path)
    safe_title = html.escape(title, quote=True)
    json_str = json.dumps(data, separators=(",", ":")).translate(_SCRIPT_JSON_ESCAPES)

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <style>
    :root {{
      --bg-primary: #f8fafc;
      --bg-surface: #ffffff;
      --bg-surface-elevated: #f1f5f9;
      --border-color: #e2e8f0;
      --border-color-subtle: #edf2f7;
      --text-primary: #0f172a;
      --text-secondary: #475569;
      --text-muted: #94a3b8;
      --accent: #2563eb;
      --accent-subtle: #eff6ff;
      --accent-text: #1d4ed8;
      --success-bg: #ecfdf5;
      --success-text: #059669;
      --card-shadow: 0 1px 3px rgba(0, 0, 0, 0.05), 0 1px 2px rgba(0, 0, 0, 0.03);
      --font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }}

    [data-theme="dark"] {{
      --bg-primary: #0b0f19;
      --bg-surface: #111827;
      --bg-surface-elevated: #1e293b;
      --border-color: #1f2937;
      --border-color-subtle: #182234;
      --text-primary: #f8fafc;
      --text-secondary: #94a3b8;
      --text-muted: #64748b;
      --accent: #38bdf8;
      --accent-subtle: #0c2646;
      --accent-text: #7dd3fc;
      --success-bg: #064e3b;
      --success-text: #34d399;
      --card-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.3), 0 2px 4px -2px rgba(0, 0, 0, 0.3);
    }}

    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}

    body, header, .card, .stat-card, .btn, .theme-toggle, .search-input, .filter-select, .diagram-viewport {{
      transition: background-color 0.2s ease, border-color 0.2s ease, color 0.2s ease;
    }}

    body {{
      font-family: var(--font-sans);
      background-color: var(--bg-primary);
      color: var(--text-primary);
      line-height: 1.5;
      padding: 1.5rem;
      min-height: 100vh;
    }}

    .container {{
      max-width: 1400px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 1.5rem;
    }}

    header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 1.25rem 1.5rem;
      background: var(--bg-surface);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      box-shadow: var(--card-shadow);
      flex-wrap: wrap;
      gap: 1rem;
    }}

    .header-left {{
      display: flex;
      align-items: center;
      gap: 1rem;
    }}

    .logo-badge {{
      background: var(--accent);
      color: white;
      font-weight: 700;
      font-size: 0.85rem;
      padding: 0.35rem 0.75rem;
      border-radius: 6px;
      letter-spacing: 0.5px;
    }}

    h1 {{
      font-size: 1.35rem;
      font-weight: 700;
      color: var(--text-primary);
      letter-spacing: -0.02em;
    }}

    .header-right {{
      display: flex;
      align-items: center;
      gap: 0.75rem;
    }}

    .theme-toggle {{
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      color: var(--text-primary);
      padding: 0.5rem 0.9rem;
      border-radius: 8px;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 0.4rem;
      font-size: 0.875rem;
      font-weight: 500;
    }}

    .theme-toggle:hover {{
      border-color: var(--accent);
    }}

    .stats-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 1rem;
    }}

    .stat-card {{
      background: var(--bg-surface);
      border: 1px solid var(--border-color);
      border-radius: 10px;
      padding: 1.25rem;
      box-shadow: var(--card-shadow);
      display: flex;
      flex-direction: column;
      gap: 0.35rem;
    }}

    .stat-label {{
      font-size: 0.8rem;
      font-weight: 600;
      color: var(--text-secondary);
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }}

    .stat-value {{
      font-size: 1.75rem;
      font-weight: 700;
      color: var(--text-primary);
      line-height: 1.2;
    }}

    .stat-desc {{
      font-size: 0.825rem;
      color: var(--text-muted);
    }}

    .content-grid {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 1.5rem;
    }}

    @media (max-width: 1024px) {{
      .content-grid {{
        grid-template-columns: 1fr;
      }}
    }}

    .card {{
      background: var(--bg-surface);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 1.5rem;
      box-shadow: var(--card-shadow);
      display: flex;
      flex-direction: column;
      gap: 1rem;
    }}

    .card-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid var(--border-color-subtle);
      padding-bottom: 0.75rem;
      flex-wrap: wrap;
      gap: 0.75rem;
    }}

    .card-title {{
      font-size: 1.05rem;
      font-weight: 600;
      color: var(--text-primary);
    }}

    .chart-container {{
      width: 100%;
      min-height: 320px;
      display: flex;
      align-items: center;
      justify-content: center;
    }}

    .table-controls {{
      display: flex;
      justify-content: space-between;
      gap: 1rem;
      flex-wrap: wrap;
    }}

    .search-box {{
      flex: 1;
      min-width: 200px;
    }}

    .search-input {{
      width: 100%;
      padding: 0.5rem 0.85rem;
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      color: var(--text-primary);
      font-size: 0.875rem;
    }}

    .search-input:focus {{
      outline: none;
      border-color: var(--accent);
    }}

    .filter-select {{
      padding: 0.5rem 0.85rem;
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      color: var(--text-primary);
      font-size: 0.875rem;
      cursor: pointer;
    }}

    .table-wrapper {{
      overflow-x: auto;
      max-height: 480px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
    }}

    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 0.875rem;
      text-align: left;
    }}

    th {{
      background: var(--bg-surface-elevated);
      color: var(--text-secondary);
      font-weight: 600;
      padding: 0.75rem 1rem;
      border-bottom: 1px solid var(--border-color);
      position: sticky;
      top: 0;
      cursor: pointer;
      user-select: none;
    }}

    th:hover {{
      color: var(--accent);
    }}

    td {{
      padding: 0.75rem 1rem;
      border-bottom: 1px solid var(--border-color-subtle);
      color: var(--text-primary);
    }}

    tr:hover td {{
      background: var(--accent-subtle);
    }}

    .badge {{
      display: inline-block;
      padding: 0.2rem 0.5rem;
      border-radius: 4px;
      font-size: 0.75rem;
      font-weight: 600;
      font-family: var(--font-mono);
    }}

    .badge-fdr {{
      background: var(--success-bg);
      color: var(--success-text);
    }}

    .badge-id {{
      background: var(--accent-subtle);
      color: var(--accent-text);
    }}

    /* Interactive Diagram Viewer Section */
    .diagram-panel {{
      grid-column: 1 / -1;
    }}

    .diagram-toolbar {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
    }}

    .zoom-badge {{
      font-family: var(--font-mono);
      font-size: 0.8rem;
      font-weight: 600;
      padding: 0.3rem 0.6rem;
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 6px;
      color: var(--text-secondary);
    }}

    .diagram-viewport {{
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      position: relative;
      overflow: hidden;
      min-height: 480px;
      height: 580px;
      display: flex;
      align-items: center;
      justify-content: center;
      cursor: grab;
      user-select: none;
    }}

    .diagram-viewport.dragging {{
      cursor: grabbing;
    }}

    .diagram-viewport.fullscreen {{
      position: fixed;
      top: 0;
      left: 0;
      width: 100vw;
      height: 100vh;
      z-index: 99999;
      border-radius: 0;
      border: none;
      background: var(--bg-primary);
    }}

    .diagram-stage {{
      transform-origin: center center;
      transition: transform 0.05s ease-out;
      will-change: transform;
      display: flex;
      align-items: center;
      justify-content: center;
      max-width: 100%;
      max-height: 100%;
    }}

    .diagram-viewport.dragging .diagram-stage {{
      transition: none;
    }}

    .diagram-img {{
      max-width: 100%;
      max-height: 520px;
      height: auto;
      display: block;
      border-radius: 4px;
      pointer-events: none;
    }}

    .highlight-chips-bar {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
      padding: 0.6rem 0.25rem 0.6rem 0.25rem;
      margin-bottom: 0.5rem;
      border-bottom: 1px solid var(--border-color-subtle);
    }}

    .gene-chip {{
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.25rem 0.6rem;
      background: var(--accent-subtle);
      color: var(--accent-text);
      border: 1px solid var(--border-color);
      border-radius: 6px;
      font-size: 0.8rem;
      font-weight: 600;
      cursor: pointer;
      user-select: none;
      transition: all 0.15s ease;
    }}

    .gene-chip:hover {{
      border-color: var(--accent);
      transform: translateY(-1px);
    }}

    .gene-chip.active {{
      background: var(--accent);
      color: #ffffff;
      border-color: var(--accent);
      box-shadow: 0 0 0 2px var(--accent-subtle);
    }}

    .active-filter-banner {{
      display: none;
      padding: 0.6rem 1rem;
      background: var(--accent-subtle);
      color: var(--accent-text);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      font-size: 0.85rem;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 0.5rem;
    }}

    .btn {{
      padding: 0.4rem 0.8rem;
      border-radius: 6px;
      font-size: 0.8rem;
      font-weight: 600;
      cursor: pointer;
      border: 1px solid var(--border-color);
      background: var(--bg-surface);
      color: var(--text-primary);
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
    }}

    .btn:hover {{
      border-color: var(--accent);
      color: var(--accent);
    }}

    .fullscreen-exit-btn {{
      display: none;
      position: absolute;
      top: 1.25rem;
      right: 1.25rem;
      z-index: 100000;
      background: var(--bg-surface);
      box-shadow: var(--card-shadow);
      padding: 0.5rem 1rem;
      font-weight: 700;
    }}
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div class="header-left">
        <span class="logo-badge">REACTOME</span>
        <h1>{safe_title}</h1>
      </div>
      <div class="header-right">
        <button id="theme-btn" class="theme-toggle" onclick="toggleTheme()">
          <svg id="theme-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
          <span id="theme-text">Dark</span>
        </button>
      </div>
    </header>

    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-label">Enriched Pathways</div>
        <div class="stat-value" id="stat-total-pathways">0</div>
        <div class="stat-desc">Total matched biological pathways</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Top Enriched Pathway</div>
        <div class="stat-value" style="font-size: 1.15rem; font-weight: 600;" id="stat-top-pathway">-</div>
        <div class="stat-desc" id="stat-top-fdr">Lowest FDR score</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Analysis Token</div>
        <div class="stat-value" style="font-size: 1.05rem; font-family: var(--font-mono);" id="stat-token">-</div>
        <div class="stat-desc">Cached for 7 days</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Identifier Coverage</div>
        <div class="stat-value" id="stat-entities">0</div>
        <div class="stat-desc">Submitted entity hits mapped</div>
      </div>
    </div>

    <div class="content-grid">
      <div class="card">
        <div class="card-header">
          <div class="card-title">Top Enriched Pathways (-log10 FDR)</div>
        </div>
        <div class="chart-container" id="bar-chart-container"></div>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Analysis Configuration & Parameters</div>
        </div>
        <div class="chart-container" id="distribution-chart-container" style="flex-direction: column; gap: 1rem;"></div>
      </div>
    </div>

    <div class="card" id="pathways-table-card">
      <div class="card-header">
        <div class="card-title">Enriched Biological Pathways Table</div>
        <div class="table-controls">
          <div class="search-box">
            <input type="text" id="search-input" class="search-input" placeholder="Search pathways, IDs..." oninput="filterTable()" />
          </div>
          <select id="fdr-filter" class="filter-select" onchange="filterTable()">
            <option value="1.0">All Pathways</option>
            <option value="0.05" selected>FDR &le; 0.05</option>
            <option value="0.01">FDR &le; 0.01</option>
            <option value="0.001">FDR &le; 0.001</option>
          </select>
        </div>
      </div>

      <div class="highlight-chips-bar" id="highlight-chips-container"></div>

      <div id="active-gene-banner" class="active-filter-banner">
        <span>Filtering by Candidate Entity: <strong id="active-gene-name">-</strong> (<span id="active-gene-count">0</span> pathways)</span>
        <button class="btn" style="padding: 0.2rem 0.5rem; font-size: 0.75rem;" onclick="clearActiveGeneFilter()">Clear Filter</button>
      </div>

      <div class="table-wrapper">
        <table id="pathways-table">
          <thead>
            <tr>
              <th onclick="sortTable(0)">Stable ID ⇕</th>
              <th onclick="sortTable(1)">Pathway Name ⇕</th>
              <th onclick="sortTable(2)">Entities Found / Total ⇕</th>
              <th onclick="sortTable(3)">Entities Ratio ⇕</th>
              <th onclick="sortTable(4)">p-Value ⇕</th>
              <th onclick="sortTable(5)">FDR ⇕</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody id="table-body"></tbody>
        </table>
      </div>
    </div>

    <div class="card diagram-panel">
      <div class="card-header">
        <div class="card-title" id="diagram-title-text">Pathway Diagram Visualization</div>
        <div class="diagram-toolbar">
          <button class="btn" onclick="zoomIn()" title="Zoom In">Zoom +</button>
          <button class="btn" onclick="zoomOut()" title="Zoom Out">Zoom -</button>
          <button class="btn" onclick="resetZoom()" title="Reset Zoom">Reset</button>
          <span class="zoom-badge" id="zoom-level-badge">100%</span>
          <button class="btn" id="fullscreen-btn" onclick="toggleFullscreen()" title="Toggle Fullscreen View">Fullscreen</button>
        </div>
      </div>

      <div class="diagram-viewport" id="diagram-viewport">
        <button id="fullscreen-exit-btn" class="btn fullscreen-exit-btn" onclick="toggleFullscreen()" title="Exit Fullscreen (or press Escape)">
          Exit Fullscreen (ESC)
        </button>
        <div class="diagram-stage" id="diagram-stage">
          {diagram_element}
        </div>
      </div>
    </div>
  </div>

  <script id="reactome-data" type="application/json">
{json_str}
  </script>

  <script>
    const DEFAULT_SORT_COLUMN = 5; // FDR
    const collator = new Intl.Collator();
    const THEME_BUTTON_STATE = {{
      dark: {{
        label: "Light",
        iconSvg: '<circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/>',
      }},
      light: {{
        label: "Dark",
        iconSvg: '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>',
      }},
    }};
    const SORT_COLUMNS = [
      {{ isString: true, get: (p) => String(p.stId || "") }},
      {{ isString: true, get: (p) => String(p.name || "") }},
      {{ isString: false, get: (p) => entityNum(p, "found", Number.NEGATIVE_INFINITY) }},
      {{ isString: false, get: (p) => entityNum(p, "ratio", Number.NEGATIVE_INFINITY) }},
      {{ isString: false, get: (p) => entityNum(p, "pValue", Number.POSITIVE_INFINITY) }},
      {{ isString: false, get: (p) => entityNum(p, "fdr", Number.POSITIVE_INFINITY) }},
    ];

    let analysisData = {{}};
    let pathwaysList = [];
    let pathwayMeta = new WeakMap();
    let top10Pathways = [];
    let significantCount = 0;
    let candidateIdentifiers = [];
    let sortColumn = DEFAULT_SORT_COLUMN;
    let sortAsc = true;
    let activeSelectedGene = null;

    let zoomLevel = 1.0;
    let panX = 0;
    let panY = 0;
    let isDragging = false;
    let startX = 0;
    let startY = 0;
    let diagramStage = null;
    let zoomLevelBadge = null;

    function escapeHtml(val) {{
      return String(val)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }}

    function finiteNum(val, fallback) {{
      return (typeof val === "number" && Number.isFinite(val)) ? val : fallback;
    }}

    function entityNum(pathway, field, fallback = null) {{
      return finiteNum(pathway.entities && pathway.entities[field], fallback);
    }}

    function getSummary() {{
      const summary = analysisData.summary;
      return (summary && typeof summary === "object") ? summary : {{}};
    }}

    function getThemePalette() {{
      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      return isDark
        ? {{ accent: "#38bdf8", textPrimary: "#f8fafc", textSecondary: "#94a3b8", track: "#1e293b" }}
        : {{ accent: "#2563eb", textPrimary: "#0f172a", textSecondary: "#475569", track: "#e2e8f0" }};
    }}

    function parseEmbeddedPayload(raw) {{
      try {{
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {{
          return {{ data: {{}}, pathways: parsed.filter(p => p && typeof p === "object") }};
        }}
        if (parsed && typeof parsed === "object") {{
          const rawList = Array.isArray(parsed.pathways)
            ? parsed.pathways
            : (Array.isArray(parsed.results) ? parsed.results : []);
          return {{ data: parsed, pathways: rawList.filter(p => p && typeof p === "object") }};
        }}
      }} catch (e) {{
        console.error("Could not parse analysis data", e);
      }}
      return {{ data: {{}}, pathways: [] }};
    }}

    function indexPathways(list) {{
      pathwayMeta = new WeakMap();
      top10Pathways = [];
      const top10Fdrs = [];
      significantCount = 0;

      for (const p of list) {{
        const fdr = entityNum(p, "fdr", null);
        if (fdr !== null && fdr <= 0.05) {{
          significantCount += 1;
        }}
        let expLowerSet = null;
        if (p.entities && Array.isArray(p.entities.exp) && p.entities.exp.length > 0) {{
          expLowerSet = new Set();
          for (const entry of p.entities.exp) {{
            if (typeof entry === "string") expLowerSet.add(entry.toLowerCase());
          }}
        }}
        pathwayMeta.set(p, {{
          nameLower: String(p.name || "").toLowerCase(),
          stIdLower: String(p.stId || "").toLowerCase(),
          fdr,
          expLowerSet,
          rowHtml: null,
        }});

        // Maintain top-10 by ascending FDR with stable tie order so table sorting cannot alter charts.
        const sortFdr = fdr !== null ? fdr : Number.POSITIVE_INFINITY;
        if (top10Pathways.length === 10 && sortFdr >= top10Fdrs[9]) {{
          continue;
        }}
        let pos = top10Pathways.length;
        while (pos > 0 && top10Fdrs[pos - 1] > sortFdr) {{
          pos -= 1;
        }}
        top10Pathways.splice(pos, 0, p);
        top10Fdrs.splice(pos, 0, sortFdr);
        if (top10Pathways.length > 10) {{
          top10Pathways.pop();
          top10Fdrs.pop();
        }}
      }}
    }}

    function collectCandidateIdentifiers() {{
      const seen = new Set();
      const identifiers = [];
      const addId = (val) => {{
        if (typeof val !== "string") return;
        const trimmed = val.trim();
        if (trimmed && !seen.has(trimmed)) {{
          seen.add(trimmed);
          identifiers.push(trimmed);
        }}
      }};

      if (Array.isArray(analysisData.identifiers)) {{
        analysisData.identifiers.forEach(addId);
        return identifiers;
      }}
      for (const p of pathwaysList) {{
        if (p.entities && Array.isArray(p.entities.exp)) {{
          p.entities.exp.forEach(addId);
        }}
      }}
      return identifiers;
    }}

    function bindDelegatedClick(containerId, selector, attrName, onMatch) {{
      const container = document.getElementById(containerId);
      container.addEventListener("click", (e) => {{
        const target = e.target && typeof e.target.closest === "function" ? e.target.closest(selector) : null;
        if (!target) return;
        const value = target.getAttribute(attrName);
        if (value !== null) onMatch(value);
      }});
    }}

    function init() {{
      const raw = document.getElementById("reactome-data").textContent;
      const loaded = parseEmbeddedPayload(raw);
      analysisData = loaded.data;
      pathwaysList = loaded.pathways;
      indexPathways(pathwaysList);
      candidateIdentifiers = collectCandidateIdentifiers();

      let savedTheme = null;
      try {{
        savedTheme = localStorage.getItem("reactome_theme");
      }} catch (_e) {{
        // Storage unavailable (e.g., restricted file:// or sandboxed iframe)
      }}
      if (savedTheme === "dark" || savedTheme === "light") {{
        applyTheme(savedTheme);
      }} else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {{
        applyTheme("dark");
      }}

      bindDelegatedClick("bar-chart-container", ".bar-group", "data-pathway-name", filterByPathwayName);
      bindDelegatedClick("highlight-chips-container", ".gene-chip", "data-gene", filterByCandidateEntity);

      populateSummary();
      renderBarChart();
      renderDistributionPanel();
      renderTable();
      initDiagramInteractions();
      renderGeneChips();

      window.addEventListener("keydown", (e) => {{
        const viewport = document.getElementById("diagram-viewport");
        if (e.key === "Escape" && viewport.classList.contains("fullscreen")) {{
          toggleFullscreen();
        }}
      }});
    }}

    function toggleTheme() {{
      const current = document.documentElement.getAttribute("data-theme") || "light";
      setTheme(current === "light" ? "dark" : "light");
    }}

    function applyTheme(theme) {{
      document.documentElement.setAttribute("data-theme", theme);
      try {{
        localStorage.setItem("reactome_theme", theme);
      }} catch (_e) {{
        // Storage unavailable (e.g., restricted file:// or sandboxed iframe)
      }}
      const state = theme === "dark" ? THEME_BUTTON_STATE.dark : THEME_BUTTON_STATE.light;
      document.getElementById("theme-text").textContent = state.label;
      document.getElementById("theme-icon").innerHTML = state.iconSvg;
    }}

    function setTheme(theme) {{
      applyTheme(theme);
      renderBarChart();
      renderDistributionPanel();
    }}

    function populateSummary() {{
      document.getElementById("stat-total-pathways").textContent = pathwaysList.length;

      if (top10Pathways.length > 0) {{
        const top = top10Pathways[0];
        document.getElementById("stat-top-pathway").textContent = top.name || top.stId || "-";
        const topFdr = entityNum(top, "fdr");
        document.getElementById("stat-top-fdr").textContent = "FDR: " + (topFdr !== null ? topFdr.toExponential(3) : "N/A");
      }}

      const summary = getSummary();
      const token = summary.token ? String(summary.token) : "N/A";
      const tokenElem = document.getElementById("stat-token");
      tokenElem.textContent = token.length > 16 ? token.substring(0, 16) + "..." : token;
      tokenElem.title = token;

      const identifiersCount = Array.isArray(analysisData.identifiers) ? analysisData.identifiers.length : "N/A";
      document.getElementById("stat-entities").textContent = identifiersCount;
    }}

    function renderBarChart() {{
      const container = document.getElementById("bar-chart-container");
      if (top10Pathways.length === 0) {{
        container.innerHTML = '<div style="color: var(--text-muted); padding: 2rem;">No enriched pathway data available to chart.</div>';
        return;
      }}

      const scores = top10Pathways.map(p => {{
        const fdrVal = entityNum(p, "fdr");
        // Clamp FDR at 1e-15 so fdr === 0 plots cleanly instead of yielding Infinity.
        return fdrVal !== null ? -Math.log10(Math.max(fdrVal, 1e-15)) : 0.0;
      }});

      const maxScore = Math.max(...scores, 1.0);
      const width = 580;
      const height = Math.max(top10Pathways.length * 30 + 40, 260);
      const barHeight = 18;
      const gap = 12;
      const leftMargin = 220;
      const rightMargin = 50;
      const plotWidth = width - leftMargin - rightMargin;
      const palette = getThemePalette();

      const bars = top10Pathways.map((p, idx) => {{
        const y = 20 + idx * (barHeight + gap);
        const score = scores[idx];
        const barW = Math.max((score / maxScore) * plotWidth, 6);
        const rawName = String(p.name || p.stId || ("Pathway " + (idx + 1)));
        const displayName = rawName.length > 28 ? rawName.substring(0, 26) + "..." : rawName;

        return `
          <g class="bar-group" style="cursor: pointer;" data-pathway-name="${{escapeHtml(rawName)}}">
            <text x="${{leftMargin - 10}}" y="${{y + 13}}" text-anchor="end" fill="${{palette.textSecondary}}" font-size="11px">${{escapeHtml(displayName)}}</text>
            <rect x="${{leftMargin}}" y="${{y}}" width="${{barW}}" height="${{barHeight}}" rx="4" fill="${{palette.accent}}" opacity="0.9"></rect>
            <text x="${{leftMargin + barW + 8}}" y="${{y + 13}}" fill="${{palette.textPrimary}}" font-size="11px" font-weight="600">${{score.toFixed(1)}}</text>
          </g>
        `;
      }}).join("");

      container.innerHTML = `<svg viewBox="0 0 ${{width}} ${{height}}" style="width: 100%; height: 100%; font-family: var(--font-sans);" xmlns="http://www.w3.org/2000/svg">${{bars}}</svg>`;
    }}

    function renderDistributionPanel() {{
      const container = document.getElementById("distribution-chart-container");
      const summary = getSummary();
      const total = pathwaysList.length;
      const sigPercent = total > 0 ? Math.round((significantCount / total) * 100) : 0;
      const palette = getThemePalette();

      const radius = 45;
      const circ = 2 * Math.PI * radius;
      const offset = circ - (sigPercent / 100) * circ;

      container.innerHTML = `
        <div style="display: flex; align-items: center; justify-content: space-around; width: 100%; padding: 0.5rem 0;">
          <svg width="120" height="120" viewBox="0 0 120 120">
            <circle cx="60" cy="60" r="${{radius}}" stroke="${{palette.track}}" stroke-width="12" fill="none" />
            <circle cx="60" cy="60" r="${{radius}}" stroke="${{palette.accent}}" stroke-width="12" fill="none"
                    stroke-dasharray="${{circ}}" stroke-dashoffset="${{offset}}" stroke-linecap="round"
                    transform="rotate(-90 60 60)" />
            <text x="60" y="58" text-anchor="middle" dominant-baseline="middle" font-size="20px" font-weight="700" fill="${{palette.textPrimary}}">${{sigPercent}}%</text>
            <text x="60" y="76" text-anchor="middle" font-size="10px" fill="${{palette.textSecondary}}">FDR &le; 0.05</text>
          </svg>
          <div style="display: flex; flex-direction: column; gap: 0.4rem; font-size: 0.85rem;">
            <div><span style="font-weight: 600; color: ${{palette.textPrimary}};">${{significantCount}}</span> <span style="color: ${{palette.textSecondary}};">Significant Pathways</span></div>
            <div><span style="font-weight: 600; color: ${{palette.textPrimary}};">${{total - significantCount}}</span> <span style="color: ${{palette.textSecondary}};">Sub-threshold Pathways</span></div>
            <div><span style="font-weight: 600; color: ${{palette.textPrimary}};">${{escapeHtml(summary.type || "OVERREPRESENTATION")}}</span></div>
          </div>
        </div>
        <div style="display: flex; flex-direction: column; gap: 0.4rem; width: 100%; font-size: 0.85rem; border-top: 1px solid var(--border-color-subtle); padding-top: 0.75rem;">
          <div style="display: flex; justify-content: space-between;">
            <span style="color: var(--text-secondary);">Species Projection:</span>
            <span style="font-weight: 600; color: var(--text-primary);">${{summary.projection ? "Enabled" : "Standard"}}</span>
          </div>
          <div style="display: flex; justify-content: space-between;">
            <span style="color: var(--text-secondary);">Interactors Included:</span>
            <span style="font-weight: 600; color: var(--text-primary);">${{summary.interactors ? "Yes" : "No"}}</span>
          </div>
          <div style="display: flex; justify-content: space-between;">
            <span style="color: var(--text-secondary);">Disease Pathways:</span>
            <span style="font-weight: 600; color: var(--text-primary);">${{summary.includeDisease ? "Included" : "Excluded"}}</span>
          </div>
        </div>
      `;
    }}

    function renderPathwayRow(p, meta) {{
      if (meta.rowHtml !== null) return meta.rowHtml;
      const rawStId = p.stId ? String(p.stId) : "";
      const stId = escapeHtml(rawStId || "-");
      const name = escapeHtml(p.name || "-");
      const foundNum = entityNum(p, "found");
      const totalNum = entityNum(p, "total");
      const ratioNum = entityNum(p, "ratio");
      const pvalNum = entityNum(p, "pValue");
      const fdrNum = meta.fdr;

      const found = foundNum !== null ? foundNum : "-";
      const total = totalNum !== null ? totalNum : "-";
      const ratio = ratioNum !== null ? ratioNum.toFixed(4) : "-";
      const pval = pvalNum !== null ? pvalNum.toExponential(3) : "-";
      const fdr = fdrNum !== null ? fdrNum.toExponential(3) : "-";
      const detailLink = rawStId
        ? `<a href="https://reactome.org/content/detail/${{escapeHtml(encodeURIComponent(rawStId))}}" target="_blank" rel="noopener noreferrer" class="btn" style="text-decoration: none; padding: 0.25rem 0.5rem;">Open</a>`
        : '<span style="color: var(--text-muted);">-</span>';

      meta.rowHtml = `
        <tr>
          <td><span class="badge badge-id">${{stId}}</span></td>
          <td style="font-weight: 500;">${{name}}</td>
          <td>${{found}} / ${{total}}</td>
          <td>${{ratio}}</td>
          <td>${{pval}}</td>
          <td><span class="badge badge-fdr">${{fdr}}</span></td>
          <td>${{detailLink}}</td>
        </tr>
      `;
      return meta.rowHtml;
    }}

    function renderTable() {{
      const tbody = document.getElementById("table-body");
      const searchVal = (document.getElementById("search-input").value || "").toLowerCase();
      const fdrMax = parseFloat(document.getElementById("fdr-filter").value || "1.0");
      const activeGeneLower = activeSelectedGene ? activeSelectedGene.toLowerCase() : null;

      const rows = [];
      for (const p of pathwaysList) {{
        const meta = pathwayMeta.get(p);
        if (fdrMax < 1.0 && (meta.fdr === null || meta.fdr > fdrMax)) continue;
        if (activeGeneLower !== null) {{
          const inName = meta.nameLower.includes(activeGeneLower);
          const inExp = meta.expLowerSet !== null && meta.expLowerSet.has(activeGeneLower);
          if (!inName && !inExp) continue;
        }}
        if (searchVal && !meta.nameLower.includes(searchVal) && !meta.stIdLower.includes(searchVal)) continue;
        rows.push(renderPathwayRow(p, meta));
      }}

      if (activeGeneLower !== null) {{
        document.getElementById("active-gene-count").textContent = rows.length;
      }}

      tbody.innerHTML = rows.length > 0
        ? rows.join("")
        : '<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 2rem;">No matching pathways found for current filters.</td></tr>';
    }}

    function filterTable() {{
      renderTable();
    }}

    function filterByPathwayName(pathwayName) {{
      document.getElementById("search-input").value = pathwayName;
      renderTable();
      document.getElementById("pathways-table-card").scrollIntoView({{ behavior: "smooth" }});
    }}

    function sortTable(colIdx) {{
      const column = SORT_COLUMNS[colIdx];
      if (!column) return;
      if (sortColumn === colIdx) {{
        sortAsc = !sortAsc;
      }} else {{
        sortColumn = colIdx;
        sortAsc = true;
      }}

      const getValue = column.get;
      const dir = sortAsc ? 1 : -1;
      pathwaysList.sort((a, b) => {{
        const vA = getValue(a);
        const vB = getValue(b);
        if (column.isString) {{
          return dir * collator.compare(vA, vB);
        }}
        if (vA === vB) return 0;
        return dir * (vA - vB);
      }});

      renderTable();
    }}

    function initDiagramInteractions() {{
      const viewport = document.getElementById("diagram-viewport");
      diagramStage = document.getElementById("diagram-stage");
      zoomLevelBadge = document.getElementById("zoom-level-badge");

      viewport.addEventListener("mousedown", (e) => {{
        if (e.target && (e.target.id === "fullscreen-exit-btn" || e.target.classList.contains("btn"))) return;
        isDragging = true;
        startX = e.clientX - panX;
        startY = e.clientY - panY;
        viewport.classList.add("dragging");
      }});

      window.addEventListener("mousemove", (e) => {{
        if (!isDragging) return;
        panX = e.clientX - startX;
        panY = e.clientY - startY;
        applyTransform(false);
      }});

      window.addEventListener("mouseup", () => {{
        if (!isDragging) return;
        isDragging = false;
        viewport.classList.remove("dragging");
      }});

      viewport.addEventListener("wheel", (e) => {{
        e.preventDefault();
        const delta = e.deltaY < 0 ? 0.15 : -0.15;
        setZoom(zoomLevel + delta);
      }}, {{ passive: false }});
    }}

    function applyTransform(updateZoomBadge = true) {{
      const stage = diagramStage || document.getElementById("diagram-stage");
      stage.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{zoomLevel}})`;
      if (updateZoomBadge) {{
        const badge = zoomLevelBadge || document.getElementById("zoom-level-badge");
        badge.textContent = Math.round(zoomLevel * 100) + "%";
      }}
    }}

    function setZoom(val) {{
      zoomLevel = Math.max(0.2, Math.min(val, 5.0));
      applyTransform();
    }}

    function zoomIn() {{
      setZoom(zoomLevel + 0.25);
    }}

    function zoomOut() {{
      setZoom(zoomLevel - 0.25);
    }}

    function resetZoom() {{
      zoomLevel = 1.0;
      panX = 0;
      panY = 0;
      applyTransform();
    }}

    function toggleFullscreen() {{
      const viewport = document.getElementById("diagram-viewport");
      const exitBtn = document.getElementById("fullscreen-exit-btn");
      const fsBtn = document.getElementById("fullscreen-btn");
      const entering = !viewport.classList.contains("fullscreen");
      if (entering) {{
        viewport.classList.add("fullscreen");
        exitBtn.style.display = "inline-flex";
        fsBtn.textContent = "Exit Fullscreen";
      }} else {{
        viewport.classList.remove("fullscreen");
        exitBtn.style.display = "none";
        fsBtn.textContent = "Fullscreen";
      }}
      resetZoom();
    }}

    function renderGeneChips() {{
      const container = document.getElementById("highlight-chips-container");
      if (candidateIdentifiers.length === 0) {{
        container.style.display = "none";
        container.innerHTML = "";
        return;
      }}

      container.style.display = "flex";
      const chipsHtml = candidateIdentifiers.map(id => `
        <span class="gene-chip ${{activeSelectedGene === id ? 'active' : ''}}" data-gene="${{escapeHtml(id)}}">
          <span>${{escapeHtml(id)}}</span>
        </span>
      `).join("");

      container.innerHTML = '<span style="font-size: 0.8rem; font-weight: 600; color: var(--text-secondary);">Candidate Entities (Click to filter):</span>' + chipsHtml;
    }}

    function setActiveGeneFilter(geneName) {{
      activeSelectedGene = geneName;
      renderGeneChips();
      const banner = document.getElementById("active-gene-banner");
      if (geneName !== null) {{
        document.getElementById("active-gene-name").textContent = geneName;
        banner.style.display = "flex";
      }} else {{
        banner.style.display = "none";
      }}
      renderTable();
    }}

    function filterByCandidateEntity(geneName) {{
      if (activeSelectedGene === geneName) {{
        setActiveGeneFilter(null);
        return;
      }}
      setActiveGeneFilter(geneName);
      document.getElementById("pathways-table-card").scrollIntoView({{ behavior: "smooth" }});
    }}

    function clearActiveGeneFilter() {{
      setActiveGeneFilter(null);
    }}

    window.addEventListener("DOMContentLoaded", init);
  </script>
</body>
</html>
"""
