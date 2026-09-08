"""Interactive HTML/CSS/JS Dashboard Generator for Reactome Analysis Results.

Produces self-contained single-file dashboards with light/dark theme toggles,
statistical charts, sortable data tables, and pathway diagram viewers.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import typing


def generate_dashboard_html(
    data: dict[str, typing.Any],
    diagram_path: str | None = None,
    title: str = "Reactome Pathway Analysis Dashboard",
) -> str:
    """Generate self-contained HTML dashboard string from analysis data."""
    diagram_b64 = ""
    diagram_mime = "image/png"
    if diagram_path and os.path.exists(diagram_path):
        with open(diagram_path, "rb") as img_file:
            raw_bytes = img_file.read()
            diagram_b64 = base64.b64encode(raw_bytes).decode("ascii")
        if diagram_path.lower().endswith(".svg"):
            diagram_mime = "image/svg+xml"
        elif diagram_path.lower().endswith(".jpg") or diagram_path.lower().endswith(".jpeg"):
            diagram_mime = "image/jpeg"
        elif diagram_path.lower().endswith(".gif"):
            diagram_mime = "image/gif"

    json_str = json.dumps(data, indent=2)

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title}</title>
  <style>
    :root {{
      --bg-primary: #f8fafc;
      --bg-surface: #ffffff;
      --bg-surface-elevated: #ffffff;
      --border-color: #e2e8f0;
      --border-color-subtle: #f1f5f9;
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
      --bg-primary: #090d16;
      --bg-surface: #111827;
      --bg-surface-elevated: #1f2937;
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

    /* Header */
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

    /* Theme Toggle Button */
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

    /* Stat Cards */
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

    /* Dashboard Layout Grid */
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
    }}

    .card-title {{
      font-size: 1.05rem;
      font-weight: 600;
      color: var(--text-primary);
    }}

    /* SVG Chart */
    .chart-container {{
      width: 100%;
      min-height: 320px;
      display: flex;
      align-items: center;
      justify-content: center;
      overflow-x: auto;
    }}

    .chart-bar {{
      fill: var(--accent);
      rx: 4px;
      transition: fill 0.2s, opacity 0.2s;
      cursor: pointer;
    }}

    .chart-bar:hover {{
      opacity: 0.85;
      fill: var(--accent-hover);
    }}

    .chart-axis-text {{
      fill: var(--text-secondary);
      font-size: 11px;
      font-family: var(--font-sans);
    }}

    .chart-axis-line {{
      stroke: var(--border-color);
      stroke-width: 1;
    }}

    /* Table Section */
    .table-controls {{
      display: flex;
      justify-content: space-between;
      gap: 1rem;
      flex-wrap: wrap;
    }}

    .search-box {{
      flex: 1;
      min-width: 200px;
      position: relative;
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

    /* Diagram Viewer */
    .diagram-panel {{
      grid-column: 1 / -1;
    }}

    .diagram-wrapper {{
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      padding: 1rem;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      min-height: 380px;
      position: relative;
      overflow: hidden;
    }}

    .diagram-img {{
      max-width: 100%;
      max-height: 600px;
      object-fit: contain;
      border-radius: 6px;
      box-shadow: var(--card-shadow);
      transition: transform 0.3s ease;
    }}

    .diagram-toolbar {{
      display: flex;
      gap: 0.5rem;
      margin-top: 0.75rem;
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
    }}

    .btn:hover {{
      border-color: var(--accent);
      color: var(--accent);
    }}

    /* Tooltip */
    #tooltip {{
      position: absolute;
      display: none;
      background: var(--bg-surface-elevated);
      color: var(--text-primary);
      border: 1px solid var(--border-color);
      padding: 0.5rem 0.75rem;
      border-radius: 6px;
      font-size: 0.8rem;
      box-shadow: 0 4px 6px rgba(0,0,0,0.2);
      pointer-events: none;
      z-index: 100;
    }}
  </style>
</head>
<body>
  <div id="tooltip"></div>
  <div class="container">
    <!-- Header -->
    <header>
      <div class="header-left">
        <span class="logo-badge">REACTOME</span>
        <h1>{title}</h1>
      </div>
      <div class="header-right">
        <button id="theme-btn" class="theme-toggle" onclick="toggleTheme()">
          <span id="theme-text">Dark Mode</span>
        </button>
      </div>
    </header>

    <!-- Stat Cards -->
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-label">Enriched Pathways</div>
        <div class="stat-value" id="stat-total-pathways">-</div>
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
        <div class="stat-value" id="stat-entities">-</div>
        <div class="stat-desc">Total submitted entity hits</div>
      </div>
    </div>

    <!-- Charts & Tables Grid -->
    <div class="content-grid">
      <!-- Chart Card -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">Top Enriched Pathways (-log10 FDR)</div>
        </div>
        <div class="chart-container" id="bar-chart-container">
          <!-- SVG Bar Chart Rendered by JavaScript -->
        </div>
      </div>

      <!-- Hit Distribution / Info Card -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">Analysis Configuration & Parameters</div>
        </div>
        <div style="display: flex; flex-direction: column; gap: 0.75rem; font-size: 0.9rem;" id="analysis-info">
          <!-- Info items populated by JS -->
        </div>
      </div>
    </div>

    <!-- Interactive Pathways Table Card -->
    <div class="card">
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

    <!-- Pathway Diagram Panel -->
    <div class="card diagram-panel">
      <div class="card-header">
        <div class="card-title">Pathway Diagram Visualization</div>
      </div>
      <div class="diagram-wrapper">
        {'<img id="diagram-view" class="diagram-img" src="data:' + diagram_mime + ';base64,' + diagram_b64 + '" alt="Pathway Diagram" />' if diagram_b64 else '<div style="color: var(--text-muted); font-size: 0.95rem;">No diagram image was attached during export. Use <code>diagram --id &lt;ST_ID&gt; --highlight &lt;GENE&gt;</code> to render diagram assets.</div>'}
      </div>
    </div>
  </div>

  <!-- Raw Analysis JSON Payload -->
  <script id="reactome-data" type="application/json">
{json_str}
  </script>

  <script>
    // State
    let analysisData = {{}};
    let pathwaysList = [];
    let sortColumn = 5; // Default sort by FDR
    let sortAsc = true;
    let currentZoom = 1.0;

    function init() {{
      const raw = document.getElementById("reactome-data").textContent;
      try {{
        analysisData = JSON.parse(raw);
        pathwaysList = analysisData.pathways || [];
      }} catch (e) {{
        console.error("Could not parse embedded analysis data", e);
      }}

      // Init Theme from storage or system preference
      const savedTheme = localStorage.getItem("reactome_theme");
      if (savedTheme) {{
        setTheme(savedTheme);
      }} else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {{
        setTheme("dark");
      }}

      populateSummary();
      renderBarChart();
      renderTable();
    }}

    function toggleTheme() {{
      const html = document.documentElement;
      const current = html.getAttribute("data-theme") || "light";
      const target = current === "light" ? "dark" : "light";
      setTheme(target);
    }}

    function setTheme(theme) {{
      document.documentElement.setAttribute("data-theme", theme);
      localStorage.setItem("reactome_theme", theme);
      const text = document.getElementById("theme-text");
      if (theme === "dark") {{
        text.textContent = "Switch to Light Mode";
      }} else {{
        text.textContent = "Switch to Dark Mode";
      }}
      renderBarChart(); // Re-render chart with active theme palette
    }}

    function populateSummary() {{
      const total = pathwaysList.length;
      document.getElementById("stat-total-pathways").textContent = total;

      if (total > 0) {{
        const top = pathwaysList[0];
        document.getElementById("stat-top-pathway").textContent = top.name || top.stId;
        const topFdr = top.entities ? Number(top.entities.fdr).toExponential(3) : "N/A";
        document.getElementById("stat-top-fdr").textContent = "FDR: " + topFdr;
      }}

      const summary = analysisData.summary || {{}};
      const token = summary.token || "N/A";
      document.getElementById("stat-token").textContent = token.length > 16 ? token.substring(0, 16) + "..." : token;
      document.getElementById("stat-token").title = token;

      const identifiersCount = analysisData.identifiers ? analysisData.identifiers.length : "N/A";
      document.getElementById("stat-entities").textContent = identifiersCount;

      // Analysis info
      const infoContainer = document.getElementById("analysis-info");
      const items = [
        {{ label: "Analysis Type", value: summary.type || "OVERREPRESENTATION" }},
        {{ label: "Species Projection", value: summary.projection ? "Enabled" : "Disabled" }},
        {{ label: "Interactors Included", value: summary.interactors ? "Yes" : "No" }},
        {{ label: "Include Disease Pathways", value: summary.includeDisease ? "Yes" : "No" }},
      ];
      infoContainer.innerHTML = items.map(item => `
        <div style="display: flex; justify-content: space-between; border-bottom: 1px solid var(--border-color-subtle); padding-bottom: 0.4rem;">
          <span style="color: var(--text-secondary); font-weight: 500;">${{item.label}}:</span>
          <span style="font-weight: 600; color: var(--text-primary);">${{item.value}}</span>
        </div>
      `).join("");
    }}

    function renderBarChart() {{
      const container = document.getElementById("bar-chart-container");
      if (!pathwaysList || pathwaysList.length === 0) {{
        container.innerHTML = '<div style="color: var(--text-muted);">No enriched pathways to plot.</div>';
        return;
      }}

      const top10 = pathwaysList.slice(0, 10);
      const scores = top10.map(p => {{
        const fdr = (p.entities && p.entities.fdr) ? Math.max(Number(p.entities.fdr), 1e-15) : 1.0;
        return -Math.log10(fdr);
      }});

      const maxScore = Math.max(...scores, 1.0);
      const width = 600;
      const height = 300;
      const barHeight = 20;
      const gap = 8;
      const leftMargin = 220;
      const rightMargin = 40;
      const plotWidth = width - leftMargin - rightMargin;

      let svg = `<svg viewBox="0 0 ${{width}} ${{height}}" style="width: 100%; height: auto; font-family: var(--font-sans);">`;

      top10.forEach((p, idx) => {{
        const y = 20 + idx * (barHeight + gap);
        const score = scores[idx];
        const barW = Math.max((score / maxScore) * plotWidth, 4);
        const name = (p.name || p.stId).length > 28 ? (p.name || p.stId).substring(0, 26) + "..." : (p.name || p.stId);
        const fdrText = (p.entities && p.entities.fdr) ? Number(p.entities.fdr).toExponential(2) : "N/A";

        svg += `
          <text x="${{leftMargin - 10}}" y="${{y + 14}}" text-anchor="end" class="chart-axis-text" title="${{p.name}}">${{name}}</text>
          <rect x="${{leftMargin}}" y="${{y}}" width="${{barW}}" height="${{barHeight}}" class="chart-bar"
                data-name="${{p.name}}" data-fdr="${{fdrText}}" data-score="${{score.toFixed(2)}}"
                onmousemove="showTooltip(event, '${{p.name}}', 'FDR: ${{fdrText}} (-log10: ${{score.toFixed(2)}})')"
                onmouseout="hideTooltip()"></rect>
          <text x="${{leftMargin + barW + 8}}" y="${{y + 14}}" class="chart-axis-text" style="font-weight: 600;">${{score.toFixed(1)}}</text>
        `;
      }});

      svg += `</svg>`;
      container.innerHTML = svg;
    }}

    function renderTable() {{
      const tbody = document.getElementById("table-body");
      const searchVal = (document.getElementById("search-input").value || "").toLowerCase();
      const fdrMax = parseFloat(document.getElementById("fdr-filter").value || "1.0");

      const filtered = pathwaysList.filter(p => {{
        const name = (p.name || "").toLowerCase();
        const stId = (p.stId || "").toLowerCase();
        const fdr = p.entities ? Number(p.entities.fdr) : 1.0;
        return (name.includes(searchVal) || stId.includes(searchVal)) && fdr <= fdrMax;
      }});

      tbody.innerHTML = filtered.map(p => {{
        const stId = p.stId || "";
        const name = p.name || "";
        const found = p.entities ? p.entities.found : "-";
        const total = p.entities ? p.entities.total : "-";
        const ratio = p.entities && p.entities.ratio ? Number(p.entities.ratio).toFixed(4) : "-";
        const pval = p.entities ? Number(p.entities.pValue).toExponential(3) : "-";
        const fdr = p.entities ? Number(p.entities.fdr).toExponential(3) : "-";

        return `
          <tr>
            <td><span class="badge badge-id">${{stId}}</span></td>
            <td style="font-weight: 500;">${{name}}</td>
            <td>${{found}} / ${{total}}</td>
            <td>${{ratio}}</td>
            <td>${{pval}}</td>
            <td><span class="badge badge-fdr">${{fdr}}</span></td>
            <td>
              <a href="https://reactome.org/content/detail/${{stId}}" target="_blank" rel="noopener noreferrer" class="btn" style="text-decoration: none; padding: 0.25rem 0.5rem;">
                Open ↗
              </a>
            </td>
          </tr>
        `;
      }}).join("");
    }}

    function filterTable() {{
      renderTable();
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
        if (colIdx === 0) {{ vA = a.stId || ""; vB = b.stId || ""; }}
        else if (colIdx === 1) {{ vA = a.name || ""; vB = b.name || ""; }}
        else if (colIdx === 2) {{ vA = (a.entities ? a.entities.found : 0); vB = (b.entities ? b.entities.found : 0); }}
        else if (colIdx === 3) {{ vA = (a.entities ? a.entities.ratio : 0); vB = (b.entities ? b.entities.ratio : 0); }}
        else if (colIdx === 4) {{ vA = (a.entities ? a.entities.pValue : 1); vB = (b.entities ? b.entities.pValue : 1); }}
        else if (colIdx === 5) {{ vA = (a.entities ? a.entities.fdr : 1); vB = (b.entities ? b.entities.fdr : 1); }}

        if (typeof vA === "string") {{
          return sortAsc ? vA.localeCompare(vB) : vB.localeCompare(vA);
        }}
        return sortAsc ? (vA - vB) : (vB - vA);
      }});

      renderTable();
    }}

    function showTooltip(event, title, desc) {{
      const tt = document.getElementById("tooltip");
      tt.innerHTML = `<strong>${{title}}</strong><br/><span style="color: var(--text-secondary);">${{desc}}</span>`;
      tt.style.display = "block";
      tt.style.left = (event.pageX + 12) + "px";
      tt.style.top = (event.pageY + 12) + "px";
    }}

    function hideTooltip() {{
      const tt = document.getElementById("tooltip");
      tt.style.display = "none";
    }}

    window.addEventListener("DOMContentLoaded", init);
  </script>
</body>
</html>
"""
