"""Interactive HTML/CSS/JS Dashboard Generator for Reactome Analysis Results.

Produces self-contained single-file dashboards with light/dark theme toggles,
statistical charts, sortable data tables, and an interactive pan/zoom pathway diagram viewer.
"""

from __future__ import annotations

import base64
import html
import json
import pathlib
import re
import typing
import xml.etree.ElementTree as ET

_DANGEROUS_SVG_TAGS = frozenset({"script", "foreignobject", "iframe", "object", "embed"})
_URI_ATTRS = frozenset({"href", "src", "action", "formaction"})
_UNSAFE_URI_RE = re.compile(r"^\s*(?:javascript|vbscript|data\s*:\s*text/html)\s*:", re.IGNORECASE)
_UNSAFE_STYLE_RE = re.compile(r"(?:javascript\s*:|expression\s*\()", re.IGNORECASE)
_XML_PROLOG_RE = re.compile(r"(?:<\?xml[^>]*\?>|<!DOCTYPE[^>]*>|<!--.*?-->)", re.IGNORECASE | re.DOTALL)
_ENTITY_DECL_RE = re.compile(r"<!ENTITY\b", re.IGNORECASE)


def _local_name(name: str) -> str:
    return name.rsplit("}", 1)[-1].lower()


def _sanitize_svg(svg_text: str) -> bytes:
    """Validate and sanitize SVG XML so it is safe to embed."""
    if not svg_text.strip():
        raise ValueError("--diagram SVG file is empty.")
    if _ENTITY_DECL_RE.search(svg_text):
        raise ValueError("--diagram SVG must not contain XML entity declarations.")

    cleaned = _XML_PROLOG_RE.sub("", svg_text).strip()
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

    if "}" in root.tag:
        ns_prefix = root.tag.rsplit("}", 1)[0]
        root.tag = f"{ns_prefix}}}svg"
    else:
        root.tag = "svg"
        root.attrib.setdefault("xmlns", "http://www.w3.org/2000/svg")

    stack = [root]
    while stack:
        elem = stack.pop()
        for attr in list(elem.attrib):
            attr_local = _local_name(attr)
            attr_val = elem.attrib[attr]
            if attr_local.startswith("on"):
                del elem.attrib[attr]
            elif attr_local in _URI_ATTRS and _UNSAFE_URI_RE.match(re.sub(r"[\x00-\x20]+", "", attr_val)):
                del elem.attrib[attr]
            elif attr_local == "style" and _UNSAFE_STYLE_RE.search(attr_val):
                del elem.attrib[attr]

        for child in list(elem):
            if _local_name(child.tag) in _DANGEROUS_SVG_TAGS:
                elem.remove(child)
            else:
                stack.append(child)

    return ET.tostring(root, encoding="utf-8", xml_declaration=False)


def generate_dashboard_html(
    data: dict[str, typing.Any] | list[typing.Any],
    diagram_path: str | None = None,
    title: str = "Reactome Pathway Analysis Dashboard",
) -> str:
    """Generate self-contained HTML dashboard string from analysis data."""
    if not isinstance(data, (dict, list)):
        raise ValueError(f"Expected analysis data to be a JSON object or array, got {type(data).__name__}.")

    diagram_b64 = ""
    diagram_mime = "image/png"

    if diagram_path is not None:
        if not isinstance(diagram_path, str) or not diagram_path.strip():
            raise ValueError("--diagram path must not be empty.")
        diag_file = pathlib.Path(diagram_path).expanduser()
        if not diag_file.is_file():
            raise ValueError(f"--diagram file not found: {diagram_path}")
        raw_bytes = diag_file.read_bytes()
        if not raw_bytes:
            raise ValueError(f"--diagram file is empty: {diagram_path}")

        suffix = diag_file.suffix.lower()
        if suffix == ".svg":
            try:
                svg_text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError as err:
                raise ValueError(f"--diagram SVG file is not valid UTF-8: {err}") from err
            sanitized_svg = _sanitize_svg(svg_text)
            diagram_b64 = base64.b64encode(sanitized_svg).decode("ascii")
            diagram_mime = "image/svg+xml"
        else:
            diagram_b64 = base64.b64encode(raw_bytes).decode("ascii")
            if suffix in (".jpg", ".jpeg"):
                diagram_mime = "image/jpeg"
            elif suffix == ".gif":
                diagram_mime = "image/gif"
            else:
                diagram_mime = "image/png"

    safe_title = html.escape(title, quote=True)
    json_str = (
        json.dumps(data, indent=2)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )

    if diagram_b64:
        diagram_element = f'<img id="diagram-view" class="diagram-img" src="data:{diagram_mime};base64,{diagram_b64}" alt="Pathway Diagram" />'
    else:
        diagram_element = '<div style="color: var(--text-muted); font-size: 0.95rem; padding: 3rem;">No diagram image was attached during export. Use <code>diagram --id &lt;ST_ID&gt; --highlight &lt;GENE&gt;</code> to render diagram assets.</div>'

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
      --accent-hover: #1d4ed8;
      --accent-subtle: #eff6ff;
      --accent-text: #1d4ed8;
      --success-bg: #ecfdf5;
      --success-text: #059669;
      --warning-bg: #fffbeb;
      --warning-text: #b45309;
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
      --accent-hover: #0ea5e9;
      --accent-subtle: #0c2646;
      --accent-text: #7dd3fc;
      --success-bg: #064e3b;
      --success-text: #34d399;
      --warning-bg: #451a03;
      --warning-text: #fbbf24;
      --card-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.3), 0 2px 4px -2px rgba(0, 0, 0, 0.3);
    }}

    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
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
      display: flex;
      align-items: center;
      gap: 0.5rem;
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

    .diagram-vector-container svg {{
      width: 100%;
      max-width: 100%;
      height: auto;
      max-height: 520px;
      display: block;
    }}

    .diagram-viewport.fullscreen .diagram-vector-container svg {{
      max-height: 90vh;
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

    #tooltip {{
      position: absolute;
      display: none;
      background: var(--bg-surface);
      color: var(--text-primary);
      border: 1px solid var(--border-color);
      padding: 0.5rem 0.75rem;
      border-radius: 6px;
      font-size: 0.8rem;
      box-shadow: 0 4px 6px rgba(0,0,0,0.2);
      pointer-events: none;
      z-index: 100001;
    }}
  </style>
</head>
<body>
  <div id="tooltip"></div>
  <div class="container">
    <header>
      <div class="header-left">
        <span class="logo-badge">REACTOME</span>
        <h1>{safe_title}</h1>
      </div>
      <div class="header-right">
        <button id="theme-btn" class="theme-toggle" onclick="toggleTheme()" style="display: inline-flex; align-items: center; gap: 0.4rem;">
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
        <div class="chart-container" id="bar-chart-container">
          <!-- Populated by JavaScript -->
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div class="card-title">Analysis Configuration & Parameters</div>
        </div>
        <div class="chart-container" id="distribution-chart-container" style="flex-direction: column; gap: 1rem;">
          <!-- Populated by JavaScript -->
        </div>
      </div>
    </div>

    <!-- Interactive Pathways Table Card -->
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

      <!-- Candidate Entities Filter Bar -->
      <div class="highlight-chips-bar" id="highlight-chips-container">
        <span style="font-size: 0.8rem; font-weight: 600; color: var(--text-secondary);">Candidate Entities (Click to filter table):</span>
        <!-- Populated by JavaScript -->
      </div>

      <!-- Active Gene Filter Banner -->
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
          <tbody id="table-body">
            <!-- Populated by JavaScript -->
          </tbody>
        </table>
      </div>
    </div>

    <!-- Interactive Pathway Diagram Panel with Pan/Zoom and Controls -->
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
    let analysisData = {{}};
    let pathwaysList = [];
    let sortColumn = 5;
    let sortAsc = true;
    let activeSelectedGene = null;

    // Pan & Zoom State
    let zoomLevel = 1.0;
    let panX = 0;
    let panY = 0;
    let isDragging = false;
    let startX = 0;
    let startY = 0;
    let isFullscreen = false;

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

    function sortByFdrAsc(list) {{
      return [...list].sort((a, b) => {{
        const fA = finiteNum(a && a.entities && a.entities.fdr, Number.POSITIVE_INFINITY);
        const fB = finiteNum(b && b.entities && b.entities.fdr, Number.POSITIVE_INFINITY);
        if (fA === fB) return 0;
        return fA - fB;
      }});
    }}

    function init() {{
      const raw = document.getElementById("reactome-data").textContent;
      try {{
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {{
          analysisData = {{}};
          pathwaysList = parsed.filter(p => p && typeof p === "object");
        }} else if (parsed && typeof parsed === "object") {{
          analysisData = parsed;
          if (Array.isArray(analysisData.pathways)) {{
            pathwaysList = analysisData.pathways.filter(p => p && typeof p === "object");
          }} else if (Array.isArray(analysisData.results)) {{
            pathwaysList = analysisData.results.filter(p => p && typeof p === "object");
          }} else {{
            pathwaysList = [];
          }}
        }} else {{
          analysisData = {{}};
          pathwaysList = [];
        }}
      }} catch (e) {{
        console.error("Could not parse analysis data", e);
        analysisData = {{}};
        pathwaysList = [];
      }}

      let savedTheme = null;
      try {{
        savedTheme = localStorage.getItem("reactome_theme");
      }} catch (_e) {{
        savedTheme = null;
      }}
      if (savedTheme === "dark" || savedTheme === "light") {{
        setTheme(savedTheme);
      }} else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {{
        setTheme("dark");
      }}

      const barContainer = document.getElementById("bar-chart-container");
      if (barContainer) {{
        barContainer.addEventListener("click", (e) => {{
          const group = e.target && typeof e.target.closest === "function" ? e.target.closest(".bar-group") : null;
          if (group) {{
            const name = group.getAttribute("data-pathway-name");
            if (name !== null) filterByPathwayName(name);
          }}
        }});
      }}

      const chipsContainer = document.getElementById("highlight-chips-container");
      if (chipsContainer) {{
        chipsContainer.addEventListener("click", (e) => {{
          const chip = e.target && typeof e.target.closest === "function" ? e.target.closest(".gene-chip") : null;
          if (chip) {{
            const gene = chip.getAttribute("data-gene");
            if (gene !== null) filterByCandidateEntity(gene);
          }}
        }});
      }}

      populateSummary();
      renderBarChart();
      renderDistributionPanel();
      renderTable();
      initDiagramInteractions();
      renderGeneChips();

      window.addEventListener("keydown", (e) => {{
        if (e.key === "Escape" && isFullscreen) {{
          toggleFullscreen();
        }}
      }});
    }}

    function toggleTheme() {{
      const html = document.documentElement;
      const current = html.getAttribute("data-theme") || "light";
      const target = current === "light" ? "dark" : "light";
      setTheme(target);
    }}

    function setTheme(theme) {{
      document.documentElement.setAttribute("data-theme", theme);
      try {{
        localStorage.setItem("reactome_theme", theme);
      }} catch (_e) {{
        // Storage unavailable (e.g., restricted file:// or sandboxed iframe)
      }}
      const text = document.getElementById("theme-text");
      const icon = document.getElementById("theme-icon");
      if (theme === "dark") {{
        if (text) text.textContent = "Light";
        if (icon) icon.innerHTML = '<circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/>';
      }} else {{
        if (text) text.textContent = "Dark";
        if (icon) icon.innerHTML = '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>';
      }}
      renderBarChart();
      renderDistributionPanel();
    }}

    function populateSummary() {{
      const total = pathwaysList.length;
      document.getElementById("stat-total-pathways").textContent = total;

      if (total > 0) {{
        const top = sortByFdrAsc(pathwaysList)[0];
        document.getElementById("stat-top-pathway").textContent = top.name || top.stId || "-";
        const topFdr = finiteNum(top.entities && top.entities.fdr, null);
        document.getElementById("stat-top-fdr").textContent = "FDR: " + (topFdr !== null ? topFdr.toExponential(3) : "N/A");
      }}

      const summary = (analysisData && typeof analysisData.summary === "object" && analysisData.summary) ? analysisData.summary : {{}};
      const token = summary.token ? String(summary.token) : "N/A";
      const tokenElem = document.getElementById("stat-token");
      tokenElem.textContent = token.length > 16 ? token.substring(0, 16) + "..." : token;
      tokenElem.title = token;

      const identifiersCount = Array.isArray(analysisData.identifiers) ? analysisData.identifiers.length : "N/A";
      document.getElementById("stat-entities").textContent = identifiersCount;
    }}

    function renderBarChart() {{
      const container = document.getElementById("bar-chart-container");
      if (!pathwaysList || pathwaysList.length === 0) {{
        container.innerHTML = '<div style="color: var(--text-muted); padding: 2rem;">No enriched pathway data available to chart.</div>';
        return;
      }}

      const top10 = sortByFdrAsc(pathwaysList).slice(0, 10);
      const scores = top10.map(p => {{
        const fdrVal = finiteNum(p && p.entities && p.entities.fdr, null);
        if (fdrVal !== null) {{
          return -Math.log10(Math.max(fdrVal, 1e-15));
        }}
        return 0.0;
      }});

      const maxScore = Math.max(...scores, 1.0);
      const width = 580;
      const height = Math.max(top10.length * 30 + 40, 260);
      const barHeight = 18;
      const gap = 12;
      const leftMargin = 220;
      const rightMargin = 50;
      const plotWidth = width - leftMargin - rightMargin;

      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      const barFill = isDark ? "#38bdf8" : "#2563eb";
      const textFill = isDark ? "#94a3b8" : "#475569";
      const scoreFill = isDark ? "#f8fafc" : "#0f172a";

      let svg = `<svg viewBox="0 0 ${{width}} ${{height}}" style="width: 100%; height: 100%; font-family: var(--font-sans);" xmlns="http://www.w3.org/2000/svg">`;

      top10.forEach((p, idx) => {{
        const y = 20 + idx * (barHeight + gap);
        const score = scores[idx];
        const barW = Math.max((score / maxScore) * plotWidth, 6);
        const rawName = String(p.name || p.stId || ("Pathway " + (idx + 1)));
        const cleanName = rawName.length > 28 ? rawName.substring(0, 26) + "..." : rawName;

        svg += `
          <g class="bar-group" style="cursor: pointer;" data-pathway-name="${{escapeHtml(rawName)}}">
            <text x="${{leftMargin - 10}}" y="${{y + 13}}" text-anchor="end" fill="${{textFill}}" font-size="11px">${{escapeHtml(cleanName)}}</text>
            <rect x="${{leftMargin}}" y="${{y}}" width="${{barW}}" height="${{barHeight}}" rx="4" fill="${{barFill}}" opacity="0.9"></rect>
            <text x="${{leftMargin + barW + 8}}" y="${{y + 13}}" fill="${{scoreFill}}" font-size="11px" font-weight="600">${{score.toFixed(1)}}</text>
          </g>
        `;
      }});

      svg += `</svg>`;
      container.innerHTML = svg;
    }}

    function renderDistributionPanel() {{
      const container = document.getElementById("distribution-chart-container");
      const summary = (analysisData && typeof analysisData.summary === "object" && analysisData.summary) ? analysisData.summary : {{}};
      const total = pathwaysList.length;
      const sigCount = pathwaysList.filter(p => {{
        const fdr = finiteNum(p && p.entities && p.entities.fdr, null);
        return fdr !== null && fdr <= 0.05;
      }}).length;
      const sigPercent = total > 0 ? Math.round((sigCount / total) * 100) : 0;

      const isDark = document.documentElement.getAttribute("data-theme") === "dark";
      const circleTrack = isDark ? "#1e293b" : "#e2e8f0";
      const circleAccent = isDark ? "#38bdf8" : "#2563eb";
      const textPrimary = isDark ? "#f8fafc" : "#0f172a";
      const textSecondary = isDark ? "#94a3b8" : "#475569";

      const radius = 45;
      const circ = 2 * Math.PI * radius;
      const offset = circ - (sigPercent / 100) * circ;

      const graphicHtml = `
        <div style="display: flex; align-items: center; justify-content: space-around; width: 100%; padding: 0.5rem 0;">
          <svg width="120" height="120" viewBox="0 0 120 120">
            <circle cx="60" cy="60" r="${{radius}}" stroke="${{circleTrack}}" stroke-width="12" fill="none" />
            <circle cx="60" cy="60" r="${{radius}}" stroke="${{circleAccent}}" stroke-width="12" fill="none"
                    stroke-dasharray="${{circ}}" stroke-dashoffset="${{offset}}" stroke-linecap="round"
                    transform="rotate(-90 60 60)" />
            <text x="60" y="58" text-anchor="middle" dominant-baseline="middle" font-size="20px" font-weight="700" fill="${{textPrimary}}">${{sigPercent}}%</text>
            <text x="60" y="76" text-anchor="middle" font-size="10px" fill="${{textSecondary}}">FDR &le; 0.05</text>
          </svg>
          <div style="display: flex; flex-direction: column; gap: 0.4rem; font-size: 0.85rem;">
            <div><span style="font-weight: 600; color: ${{textPrimary}};">${{sigCount}}</span> <span style="color: ${{textSecondary}};">Significant Pathways</span></div>
            <div><span style="font-weight: 600; color: ${{textPrimary}};">${{total - sigCount}}</span> <span style="color: ${{textSecondary}};">Sub-threshold Pathways</span></div>
            <div><span style="font-weight: 600; color: ${{textPrimary}};">${{escapeHtml(summary.type || "OVERREPRESENTATION")}}</span></div>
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
      container.innerHTML = graphicHtml;
    }}

    function renderTable() {{
      const tbody = document.getElementById("table-body");
      const searchInput = document.getElementById("search-input");
      const searchVal = searchInput ? (searchInput.value || "").toLowerCase() : "";
      const fdrSelect = document.getElementById("fdr-filter");
      const fdrMax = fdrSelect ? parseFloat(fdrSelect.value || "1.0") : 1.0;

      const filtered = pathwaysList.filter(p => {{
        const name = String(p.name || "").toLowerCase();
        const stId = String(p.stId || "").toLowerCase();
        const fdr = finiteNum(p && p.entities && p.entities.fdr, null);
        const fdrPass = fdrMax >= 1.0 ? true : (fdr !== null && fdr <= fdrMax);

        let geneMatch = true;
        if (activeSelectedGene) {{
          const geneLower = activeSelectedGene.toLowerCase();
          const inName = name.includes(geneLower);
          const inExp = p.entities && Array.isArray(p.entities.exp) && p.entities.exp.some(e => typeof e === "string" && e.toLowerCase() === geneLower);
          geneMatch = inName || inExp;
        }}

        return (name.includes(searchVal) || stId.includes(searchVal)) && fdrPass && geneMatch;
      }});

      if (activeSelectedGene) {{
        const countElem = document.getElementById("active-gene-count");
        if (countElem) countElem.textContent = filtered.length;
      }}

      if (filtered.length === 0) {{
        tbody.innerHTML = '<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 2rem;">No matching pathways found for current filters.</td></tr>';
        return;
      }}

      tbody.innerHTML = filtered.map(p => {{
        const rawStId = p.stId ? String(p.stId) : "";
        const stId = escapeHtml(rawStId || "-");
        const name = escapeHtml(p.name || "-");
        const foundNum = finiteNum(p.entities && p.entities.found, null);
        const totalNum = finiteNum(p.entities && p.entities.total, null);
        const ratioNum = finiteNum(p.entities && p.entities.ratio, null);
        const pvalNum = finiteNum(p.entities && p.entities.pValue, null);
        const fdrNum = finiteNum(p.entities && p.entities.fdr, null);

        const found = foundNum !== null ? escapeHtml(foundNum) : "-";
        const total = totalNum !== null ? escapeHtml(totalNum) : "-";
        const ratio = ratioNum !== null ? escapeHtml(ratioNum.toFixed(4)) : "-";
        const pval = pvalNum !== null ? escapeHtml(pvalNum.toExponential(3)) : "-";
        const fdr = fdrNum !== null ? escapeHtml(fdrNum.toExponential(3)) : "-";
        const detailLink = rawStId
          ? `<a href="https://reactome.org/content/detail/${{escapeHtml(encodeURIComponent(rawStId))}}" target="_blank" rel="noopener noreferrer" class="btn" style="text-decoration: none; padding: 0.25rem 0.5rem;">Open</a>`
          : '<span style="color: var(--text-muted);">-</span>';

        return `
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
      }}).join("");
    }}

    function filterTable() {{
      renderTable();
    }}

    function filterByPathwayName(pathwayName) {{
      const searchInput = document.getElementById("search-input");
      if (searchInput) {{
        searchInput.value = pathwayName;
        renderTable();
        document.getElementById("pathways-table-card").scrollIntoView({{ behavior: "smooth" }});
      }}
    }}

    function sortTable(colIdx) {{
      if (sortColumn === colIdx) {{
        sortAsc = !sortAsc;
      }} else {{
        sortColumn = colIdx;
        sortAsc = true;
      }}

      pathwaysList.sort((a, b) => {{
        let vA, vB;
        if (colIdx === 0) {{ vA = String(a.stId || ""); vB = String(b.stId || ""); }}
        else if (colIdx === 1) {{ vA = String(a.name || ""); vB = String(b.name || ""); }}
        else if (colIdx === 2) {{ vA = finiteNum(a.entities && a.entities.found, Number.NEGATIVE_INFINITY); vB = finiteNum(b.entities && b.entities.found, Number.NEGATIVE_INFINITY); }}
        else if (colIdx === 3) {{ vA = finiteNum(a.entities && a.entities.ratio, Number.NEGATIVE_INFINITY); vB = finiteNum(b.entities && b.entities.ratio, Number.NEGATIVE_INFINITY); }}
        else if (colIdx === 4) {{ vA = finiteNum(a.entities && a.entities.pValue, Number.POSITIVE_INFINITY); vB = finiteNum(b.entities && b.entities.pValue, Number.POSITIVE_INFINITY); }}
        else if (colIdx === 5) {{ vA = finiteNum(a.entities && a.entities.fdr, Number.POSITIVE_INFINITY); vB = finiteNum(b.entities && b.entities.fdr, Number.POSITIVE_INFINITY); }}

        if (typeof vA === "string") {{
          return sortAsc ? vA.localeCompare(vB) : vB.localeCompare(vA);
        }}
        if (vA === vB) return 0;
        return sortAsc ? (vA - vB) : (vB - vA);
      }});

      renderTable();
    }}

    // =========================================================================
    // Pan & Zoom Engine
    // =========================================================================

    function initDiagramInteractions() {{
      const viewport = document.getElementById("diagram-viewport");
      if (!viewport) return;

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
        applyTransform();
      }});

      window.addEventListener("mouseup", () => {{
        isDragging = false;
        viewport.classList.remove("dragging");
      }});

      viewport.addEventListener("wheel", (e) => {{
        e.preventDefault();
        const delta = e.deltaY < 0 ? 0.15 : -0.15;
        setZoom(zoomLevel + delta);
      }}, {{ passive: false }});
    }}

    function applyTransform() {{
      const stage = document.getElementById("diagram-stage");
      if (stage) {{
        stage.style.transform = `translate(${{panX}}px, ${{panY}}px) scale(${{zoomLevel}})`;
      }}
      const badge = document.getElementById("zoom-level-badge");
      if (badge) {{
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
      if (!viewport) return;
      isFullscreen = !isFullscreen;
      if (isFullscreen) {{
        viewport.classList.add("fullscreen");
        if (exitBtn) exitBtn.style.display = "inline-flex";
        if (fsBtn) fsBtn.textContent = "Exit Fullscreen";
      }} else {{
        viewport.classList.remove("fullscreen");
        if (exitBtn) exitBtn.style.display = "none";
        if (fsBtn) fsBtn.textContent = "Fullscreen";
      }}
      resetZoom();
    }}

    function renderGeneChips() {{
      const container = document.getElementById("highlight-chips-container");
      if (!container) return;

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
      }} else {{
        pathwaysList.forEach(p => {{
          if (p.entities && Array.isArray(p.entities.exp)) {{
            p.entities.exp.forEach(addId);
          }}
        }});
      }}

      if (identifiers.length === 0) {{
        container.style.display = "none";
        container.innerHTML = "";
        return;
      }}

      container.style.display = "flex";
      const chipsHtml = identifiers.map(id => `
        <span class="gene-chip ${{activeSelectedGene === id ? 'active' : ''}}" data-gene="${{escapeHtml(id)}}">
          <span>${{escapeHtml(id)}}</span>
        </span>
      `).join("");

      container.innerHTML = '<span style="font-size: 0.8rem; font-weight: 600; color: var(--text-secondary);">Candidate Entities (Click to filter):</span>' + chipsHtml;
    }}

    function filterByCandidateEntity(geneName) {{
      if (activeSelectedGene === geneName) {{
        clearActiveGeneFilter();
        return;
      }}

      activeSelectedGene = geneName;
      renderGeneChips();

      const banner = document.getElementById("active-gene-banner");
      const nameElem = document.getElementById("active-gene-name");
      if (banner && nameElem) {{
        nameElem.textContent = geneName;
        banner.style.display = "flex";
      }}

      renderTable();
      document.getElementById("pathways-table-card").scrollIntoView({{ behavior: "smooth" }});
    }}

    function clearActiveGeneFilter() {{
      activeSelectedGene = null;
      renderGeneChips();
      const banner = document.getElementById("active-gene-banner");
      if (banner) banner.style.display = "none";
      renderTable();
    }}

    window.addEventListener("DOMContentLoaded", init);
  </script>
</body>
</html>
"""
