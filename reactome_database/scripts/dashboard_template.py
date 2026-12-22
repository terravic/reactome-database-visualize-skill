"""Interactive HTML/CSS/JS Dashboard Generator for Reactome Analysis Results.

Produces self-contained single-file dashboards with light/dark/system theme controls,
statistical charts, sortable data tables, and an interactive pan/zoom pathway diagram viewer.
"""

from __future__ import annotations

import base64
import errno
import html
import json
import os
import pathlib
import re
import stat
import types
import typing
import xml.etree.ElementTree as ET

_fcntl: types.ModuleType | None
try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

DEFAULT_DASHBOARD_TITLE = "Reactome Pathway Analysis Dashboard"
DEFAULT_MAX_INPUT_BYTES = 50 * 1024 * 1024  # 50 MiB
_READ_CHUNK_SIZE = 64 * 1024  # 64 KiB
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_OPEN_FLAGS = (
    os.O_RDONLY
    | _O_NONBLOCK
    | getattr(os, "O_NOCTTY", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)
_NON_REGULAR_ERRNOS = frozenset(
    code for name in ("ENXIO", "EOPNOTSUPP") if (code := getattr(errno, name, None)) is not None
)

ET.register_namespace("", "http://www.w3.org/2000/svg")
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

_DANGEROUS_SVG_TAGS = frozenset({"script", "foreignobject", "iframe", "object", "embed"})
_URI_ATTRS = frozenset({"href", "src", "action", "formaction"})
_UNSAFE_URI_RE = re.compile(
    r"^\s*(?:(?:javascript|vbscript)\s*:|data\s*:\s*(?:text/html|image/svg\+xml|application/xhtml\+xml))",
    re.IGNORECASE,
)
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
        unsafe_attrs = [
            attr for attr, attr_val in elem.attrib.items() if _is_unsafe_svg_attr(_local_name(attr), attr_val)
        ]
        for attr in unsafe_attrs:
            del elem.attrib[attr]

        if len(elem):
            safe_children = [child for child in elem if _local_name(child.tag) not in _DANGEROUS_SVG_TAGS]
            if len(safe_children) != len(elem):
                elem[:] = safe_children
            stack.extend(safe_children)

    return ET.tostring(root, encoding="utf-8", xml_declaration=False)


def read_regular_file_bytes(
    path: pathlib.Path,
    not_found_message: str,
    *,
    max_bytes: int | None = DEFAULT_MAX_INPUT_BYTES,
) -> bytes:
    """Open and read a regular file as raw bytes safely without TOCTOU pre-checks."""
    if max_bytes is not None and (
        isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0
    ):
        raise ValueError("max_bytes must be a non-negative integer or None.")

    try:
        fd = os.open(path, _OPEN_FLAGS)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as err:
        raise ValueError(not_found_message) from err
    except PermissionError as err:
        # Windows raises PermissionError instead of IsADirectoryError when opening a directory.
        try:
            is_dir = path.is_dir()
        except OSError:
            is_dir = False
        if is_dir:
            raise ValueError(not_found_message) from err
        raise
    except OSError as err:
        if err.errno in _NON_REGULAR_ERRNOS:
            raise ValueError(not_found_message) from err
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(not_found_message)
        if max_bytes is not None and st.st_size > max_bytes:
            raise ValueError(f"File exceeds maximum allowed size ({max_bytes} bytes): {path}")
        if _fcntl is not None and _O_NONBLOCK:
            flags = _fcntl.fcntl(fd, _fcntl.F_GETFL)
            if flags & _O_NONBLOCK:
                _fcntl.fcntl(fd, _fcntl.F_SETFL, flags & ~_O_NONBLOCK)
        fh = os.fdopen(fd, "rb")
        fd = -1  # Ownership transferred to fh.
    finally:
        if fd >= 0:
            os.close(fd)

    with fh:
        if max_bytes is None:
            return fh.read()
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while True:
            chunk = fh.read(min(_READ_CHUNK_SIZE, limit - total))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"File exceeds maximum allowed size ({max_bytes} bytes): {path}")
            chunks.append(chunk)
        return chunks[0] if len(chunks) == 1 else b"".join(chunks)


def _render_diagram_element(diagram_path: str | None) -> str:
    """Read, validate (and sanitize if SVG), and return the embedded diagram HTML element."""
    if diagram_path is None:
        return _NO_DIAGRAM_HTML
    if not isinstance(diagram_path, str):
        raise ValueError("--diagram path must not be empty.")
    cleaned_path = diagram_path.strip()
    if not cleaned_path:
        raise ValueError("--diagram path must not be empty.")

    diag_file = pathlib.Path(cleaned_path).expanduser()
    raw_bytes = read_regular_file_bytes(diag_file, f"--diagram file not found: {diagram_path}")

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


_HTML_BEFORE_TITLE = """<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>"""

_HTML_TITLE_TO_H1 = """</title>
  <style>
    :root {
      color-scheme: light;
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
      --theme-btn-active-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
      --font-sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    }

    :root[data-theme="dark"] {
      color-scheme: dark;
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
      --theme-btn-active-shadow: 0 1px 2px rgba(0, 0, 0, 0.35);
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }

    body, header, .card, .stat-card, .btn, .theme-selector, .search-input, .filter-select, .diagram-viewport {
      transition: background-color 0.2s ease, border-color 0.2s ease, color 0.2s ease;
    }

    body {
      font-family: var(--font-sans);
      background-color: var(--bg-primary);
      color: var(--text-primary);
      line-height: 1.5;
      padding: 1.5rem;
      min-height: 100vh;
    }

    .container {
      max-width: 1400px;
      margin: 0 auto;
      display: flex;
      flex-direction: column;
      gap: 1.5rem;
    }

    header {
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
    }

    .header-left {
      display: flex;
      align-items: center;
      gap: 1rem;
    }

    .logo-badge {
      background: var(--accent);
      color: white;
      font-weight: 700;
      font-size: 0.85rem;
      padding: 0.35rem 0.75rem;
      border-radius: 6px;
      letter-spacing: 0.5px;
    }

    h1 {
      font-size: 1.35rem;
      font-weight: 700;
      color: var(--text-primary);
      letter-spacing: -0.02em;
    }

    .header-right {
      display: flex;
      align-items: center;
      gap: 0.75rem;
    }

    .theme-selector {
      display: inline-flex;
      align-items: center;
      gap: 2px;
      padding: 3px;
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 10px;
    }

    .theme-selector-btn {
      width: 32px;
      height: 30px;
      padding: 0;
      border: 1px solid transparent;
      border-radius: 7px;
      background: transparent;
      color: var(--text-secondary);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
    }

    .theme-selector-btn svg {
      width: 15px;
      height: 15px;
      fill: none;
      stroke: currentColor;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
      display: block;
      pointer-events: none;
    }

    .theme-selector-btn:hover {
      color: var(--text-primary);
      background: var(--bg-surface);
    }

    .theme-selector-btn:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 1px;
    }

    .theme-selector-btn.active,
    .theme-selector-btn[aria-pressed="true"] {
      background: var(--bg-surface);
      color: var(--accent);
      border-color: var(--border-color);
      box-shadow: var(--theme-btn-active-shadow);
    }

    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 1rem;
    }

    .stat-card {
      background: var(--bg-surface);
      border: 1px solid var(--border-color);
      border-radius: 10px;
      padding: 1.25rem;
      box-shadow: var(--card-shadow);
      display: flex;
      flex-direction: column;
      gap: 0.35rem;
    }

    .stat-label {
      font-size: 0.8rem;
      font-weight: 600;
      color: var(--text-secondary);
      text-transform: uppercase;
      letter-spacing: 0.05em;
    }

    .stat-value {
      font-size: 1.75rem;
      font-weight: 700;
      color: var(--text-primary);
      line-height: 1.2;
    }

    .stat-desc {
      font-size: 0.825rem;
      color: var(--text-muted);
    }

    .content-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 1.5rem;
    }

    @media (max-width: 1024px) {
      .content-grid {
        grid-template-columns: 1fr;
      }
    }

    .card {
      background: var(--bg-surface);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 1.5rem;
      box-shadow: var(--card-shadow);
      display: flex;
      flex-direction: column;
      gap: 1rem;
    }

    .card-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid var(--border-color-subtle);
      padding-bottom: 0.75rem;
      flex-wrap: wrap;
      gap: 0.75rem;
    }

    .card-title {
      font-size: 1.05rem;
      font-weight: 600;
      color: var(--text-primary);
    }

    .chart-container {
      width: 100%;
      min-height: 320px;
      display: flex;
      align-items: center;
      justify-content: center;
    }

    .table-controls {
      display: flex;
      justify-content: space-between;
      gap: 1rem;
      flex-wrap: wrap;
    }

    .search-box {
      flex: 1;
      min-width: 200px;
    }

    .search-input,
    .filter-select {
      padding: 0.5rem 0.85rem;
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 8px;
      color: var(--text-primary);
      font-size: 0.875rem;
    }

    .search-input {
      width: 100%;
    }

    .search-input:focus {
      outline: none;
      border-color: var(--accent);
    }

    .filter-select {
      cursor: pointer;
    }

    .table-wrapper {
      overflow-x: auto;
      max-height: 480px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
    }

    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.875rem;
      text-align: left;
    }

    th {
      background: var(--bg-surface-elevated);
      color: var(--text-secondary);
      font-weight: 600;
      padding: 0.75rem 1rem;
      border-bottom: 1px solid var(--border-color);
      position: sticky;
      top: 0;
      cursor: pointer;
      user-select: none;
    }

    th:hover {
      color: var(--accent);
    }

    th:focus-visible,
    .btn:focus-visible,
    .gene-chip:focus-visible,
    .filter-select:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }

    td {
      padding: 0.75rem 1rem;
      border-bottom: 1px solid var(--border-color-subtle);
      color: var(--text-primary);
    }

    tr:hover td {
      background: var(--accent-subtle);
    }

    .badge {
      display: inline-block;
      padding: 0.2rem 0.5rem;
      border-radius: 4px;
      font-size: 0.75rem;
      font-weight: 600;
      font-family: var(--font-mono);
    }

    .badge-fdr {
      background: var(--success-bg);
      color: var(--success-text);
    }

    .badge-id {
      background: var(--accent-subtle);
      color: var(--accent-text);
    }

    /* Interactive Diagram Viewer Section */
    .diagram-panel {
      grid-column: 1 / -1;
    }

    .diagram-toolbar {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
    }

    .zoom-badge {
      font-family: var(--font-mono);
      font-size: 0.8rem;
      font-weight: 600;
      padding: 0.3rem 0.6rem;
      background: var(--bg-surface-elevated);
      border: 1px solid var(--border-color);
      border-radius: 6px;
      color: var(--text-secondary);
    }

    .diagram-viewport {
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
    }

    .diagram-viewport.dragging {
      cursor: grabbing;
    }

    .diagram-viewport.fullscreen {
      position: fixed;
      top: 0;
      left: 0;
      width: 100vw;
      height: 100vh;
      z-index: 99999;
      border-radius: 0;
      border: none;
      background: var(--bg-primary);
    }

    .diagram-stage {
      transform-origin: center center;
      transition: transform 0.05s ease-out;
      will-change: transform;
      display: flex;
      align-items: center;
      justify-content: center;
      max-width: 100%;
      max-height: 100%;
    }

    .diagram-viewport.dragging .diagram-stage {
      transition: none;
    }

    .diagram-img {
      max-width: 100%;
      max-height: 520px;
      height: auto;
      display: block;
      border-radius: 4px;
      pointer-events: none;
    }

    .highlight-chips-bar {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
      padding: 0.6rem 0.25rem;
      margin-bottom: 0.5rem;
      border-bottom: 1px solid var(--border-color-subtle);
    }

    .gene-chip {
      display: inline-flex;
      align-items: center;
      gap: 0.35rem;
      padding: 0.25rem 0.6rem;
      background: var(--accent-subtle);
      color: var(--accent-text);
      border: 1px solid var(--border-color);
      border-radius: 6px;
      font-family: inherit;
      font-size: 0.8rem;
      font-weight: 600;
      cursor: pointer;
      user-select: none;
      transition: all 0.15s ease;
    }

    .gene-chip:hover {
      border-color: var(--accent);
      transform: translateY(-1px);
    }

    .gene-chip.active {
      background: var(--accent);
      color: #ffffff;
      border-color: var(--accent);
      box-shadow: 0 0 0 2px var(--accent-subtle);
    }

    .active-filter-banner {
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
    }

    .btn {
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
    }

    .btn:hover {
      border-color: var(--accent);
      color: var(--accent);
    }

    .fullscreen-exit-btn {
      display: none;
      position: absolute;
      top: 1.25rem;
      right: 1.25rem;
      z-index: 100000;
      background: var(--bg-surface);
      box-shadow: var(--card-shadow);
      padding: 0.5rem 1rem;
      font-weight: 700;
    }
  </style>
  <script>
    (function () {
      let mode = "system";
      try {
        const saved = localStorage.getItem("reactome_theme");
        if (saved === "light" || saved === "dark" || saved === "system") {
          mode = saved;
        }
      } catch (_e) {
        // Storage unavailable (e.g., restricted file:// or sandboxed iframe)
      }
      let effective = mode;
      if (mode === "system") {
        effective = (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
      }
      document.documentElement.setAttribute("data-theme", effective);
      document.documentElement.setAttribute("data-theme-preference", mode);
    })();
  </script>
</head>
<body>
  <div class="container">
    <header>
      <div class="header-left">
        <span class="logo-badge">REACTOME</span>
        <h1>"""

_HTML_H1_TO_DIAGRAM = """</h1>
      </div>
      <div class="header-right">
        <div id="themeSelector" class="theme-selector" role="group" aria-label="Color theme">
          <button type="button" id="themeBtnLight" class="theme-selector-btn" data-theme="light" title="Light theme" aria-label="Light theme" aria-pressed="false">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="12" cy="12" r="4"></circle>
              <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"></path>
            </svg>
          </button>
          <button type="button" id="themeBtnDark" class="theme-selector-btn" data-theme="dark" title="Dark theme" aria-label="Dark theme" aria-pressed="false">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path>
            </svg>
          </button>
          <button type="button" id="themeBtnSystem" class="theme-selector-btn" data-theme="system" title="System theme" aria-label="System theme" aria-pressed="false">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="2" y="3" width="20" height="14" rx="2"></rect>
              <path d="M8 21h8M12 17v4"></path>
            </svg>
          </button>
        </div>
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
            <input type="text" id="search-input" class="search-input" placeholder="Search pathways, IDs..." aria-label="Search pathways or stable IDs" oninput="onSearchInput()" />
          </div>
          <select id="fdr-filter" class="filter-select" aria-label="Filter by FDR threshold" onchange="filterTable()">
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
        <button type="button" class="btn" style="padding: 0.2rem 0.5rem; font-size: 0.75rem;" onclick="setActiveGeneFilter(null)">Clear Filter</button>
      </div>

      <div class="table-wrapper">
        <table>
          <thead>
            <tr>
              <th scope="col" tabindex="0" aria-sort="none" data-sort-col="0" onclick="sortTable(0)" onkeydown="onSortHeaderKeydown(event, 0)">Stable ID ⇕</th>
              <th scope="col" tabindex="0" aria-sort="none" data-sort-col="1" onclick="sortTable(1)" onkeydown="onSortHeaderKeydown(event, 1)">Pathway Name ⇕</th>
              <th scope="col" tabindex="0" aria-sort="none" data-sort-col="2" onclick="sortTable(2)" onkeydown="onSortHeaderKeydown(event, 2)">Entities Found / Total ⇕</th>
              <th scope="col" tabindex="0" aria-sort="none" data-sort-col="3" onclick="sortTable(3)" onkeydown="onSortHeaderKeydown(event, 3)">Entities Ratio ⇕</th>
              <th scope="col" tabindex="0" aria-sort="none" data-sort-col="4" onclick="sortTable(4)" onkeydown="onSortHeaderKeydown(event, 4)">p-Value ⇕</th>
              <th scope="col" tabindex="0" aria-sort="none" data-sort-col="5" onclick="sortTable(5)" onkeydown="onSortHeaderKeydown(event, 5)">FDR ⇕</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody id="table-body"></tbody>
        </table>
      </div>
    </div>

    <div class="card diagram-panel">
      <div class="card-header">
        <div class="card-title">Pathway Diagram Visualization</div>
        <div class="diagram-toolbar">
          <button type="button" class="btn" onclick="zoomIn()" title="Zoom In">Zoom +</button>
          <button type="button" class="btn" onclick="zoomOut()" title="Zoom Out">Zoom -</button>
          <button type="button" class="btn" onclick="resetZoom()" title="Reset Zoom">Reset</button>
          <span class="zoom-badge" id="zoom-level-badge">100%</span>
          <button type="button" class="btn" id="fullscreen-btn" onclick="toggleFullscreen()" title="Toggle Fullscreen View">Fullscreen</button>
        </div>
      </div>

      <div class="diagram-viewport" id="diagram-viewport">
        <button type="button" id="fullscreen-exit-btn" class="btn fullscreen-exit-btn" onclick="toggleFullscreen()" title="Exit Fullscreen (or press Escape)">
          Exit Fullscreen (ESC)
        </button>
        <div class="diagram-stage" id="diagram-stage">
          """

_HTML_DIAGRAM_TO_JSON = """
        </div>
      </div>
    </div>
  </div>

  <script id="reactome-data" type="application/json">
"""

_HTML_AFTER_JSON = """
  </script>

  <script>
    const TOP_CHART_LIMIT = 10;
    const SIGNIFICANCE_FDR_THRESHOLD = 0.05;
    const MIN_ZOOM = 0.2;
    const MAX_ZOOM = 5.0;
    const BUTTON_ZOOM_STEP = 0.25;
    const WHEEL_ZOOM_STEP = 0.15;
    const SEARCH_DEBOUNCE_MS = 120;
    const THEME_STORAGE_KEY = "reactome_theme";
    const DARK_MEDIA_QUERY = "(prefers-color-scheme: dark)";
    const THEME_BUTTON_IDS = {
      light: "themeBtnLight",
      dark: "themeBtnDark",
      system: "themeBtnSystem",
    };
    const THEME_PALETTES = {
      dark: { accent: "#38bdf8", textPrimary: "#f8fafc", textSecondary: "#94a3b8", track: "#1e293b" },
      light: { accent: "#2563eb", textPrimary: "#0f172a", textSecondary: "#475569", track: "#e2e8f0" },
    };
    const HTML_ESCAPE_RE = /[&<>"']/g;
    const HTML_ESCAPE_MAP = {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    };
    const collator = new Intl.Collator();
    const systemThemeMedia = window.matchMedia ? window.matchMedia(DARK_MEDIA_QUERY) : null;
    const SORT_COLUMNS = [
      { isString: true, get: (p) => String(p.stId || "") },
      { isString: true, get: (p) => String(p.name || "") },
      { isString: false, get: (p) => entityNum(p, "found", null) },
      { isString: false, get: (p) => entityNum(p, "ratio", null) },
      { isString: false, get: (p) => entityNum(p, "pValue", null) },
      { isString: false, get: (p) => entityNum(p, "fdr", null) },
    ];

    let analysisData = {};
    let pathwaysList = [];
    let pathwayMeta = new WeakMap();
    let top10Pathways = [];
    let significantCount = 0;
    let candidateIdentifiers = [];
    let sortColumn = null;
    let sortAsc = true;
    let activeSelectedGene = null;
    let currentThemePreference = "system";
    let themeButtons = [];
    let searchDebounceTimer = null;

    let zoomLevel = 1.0;
    let panX = 0;
    let panY = 0;
    let isDragging = false;
    let startX = 0;
    let startY = 0;
    let panRafPending = false;
    let dom = {};

    function escapeHtml(val) {
      return String(val).replace(HTML_ESCAPE_RE, (ch) => HTML_ESCAPE_MAP[ch]);
    }

    function entityNum(pathway, field, fallback = null) {
      const val = pathway.entities && pathway.entities[field];
      return (typeof val === "number" && Number.isFinite(val)) ? val : fallback;
    }

    function getSummary() {
      const summary = analysisData.summary;
      return (summary && typeof summary === "object") ? summary : {};
    }

    function getThemePalette() {
      return document.documentElement.getAttribute("data-theme") === "dark"
        ? THEME_PALETTES.dark
        : THEME_PALETTES.light;
    }

    function parseEmbeddedPayload(raw) {
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch (e) {
        console.error("Could not parse analysis data", e);
        return { data: {}, pathways: [] };
      }
      if (Array.isArray(parsed)) {
        return { data: {}, pathways: parsed.filter((p) => p && typeof p === "object") };
      }
      if (!parsed || typeof parsed !== "object") {
        return { data: {}, pathways: [] };
      }
      const candidates = Array.isArray(parsed.pathways) ? parsed.pathways : parsed.results;
      const rawList = Array.isArray(candidates) ? candidates : [];
      return { data: parsed, pathways: rawList.filter((p) => p && typeof p === "object") };
    }

    function addUniqueIdentifier(val, seen, out) {
      if (typeof val !== "string") return;
      const trimmed = val.trim();
      if (trimmed && !seen.has(trimmed)) {
        seen.add(trimmed);
        out.push(trimmed);
      }
    }

    function extractExpSet(pathway, onIdentifier) {
      const expList = pathway.entities && Array.isArray(pathway.entities.exp) ? pathway.entities.exp : null;
      if (!expList || expList.length === 0) return null;
      const expLowerSet = new Set();
      for (const entry of expList) {
        if (typeof entry !== "string") continue;
        const trimmed = entry.trim();
        if (!trimmed) continue;
        expLowerSet.add(trimmed.toLowerCase());
        if (onIdentifier) onIdentifier(trimmed);
      }
      return expLowerSet.size > 0 ? expLowerSet : null;
    }

    function insertTopPathway(topEntries, pathway, fdr) {
      // Maintain top-N by ascending FDR with stable tie order so table sorting cannot alter charts.
      const sortFdr = fdr !== null ? fdr : Number.POSITIVE_INFINITY;
      if (topEntries.length === TOP_CHART_LIMIT && sortFdr >= topEntries[TOP_CHART_LIMIT - 1].fdr) {
        return;
      }
      let pos = topEntries.length;
      while (pos > 0 && topEntries[pos - 1].fdr > sortFdr) {
        pos -= 1;
      }
      topEntries.splice(pos, 0, { pathway, fdr: sortFdr });
      if (topEntries.length > TOP_CHART_LIMIT) {
        topEntries.pop();
      }
    }

    function indexPathways(list, explicitIdentifiers = null) {
      pathwayMeta = new WeakMap();
      const topEntries = [];
      significantCount = 0;

      const seenIds = new Set();
      const derivedIds = [];
      const deriveFromExp = !Array.isArray(explicitIdentifiers);
      if (!deriveFromExp) {
        for (const id of explicitIdentifiers) {
          addUniqueIdentifier(id, seenIds, derivedIds);
        }
      }
      const onDerivedId = deriveFromExp ? (id) => addUniqueIdentifier(id, seenIds, derivedIds) : null;

      for (const p of list) {
        const fdr = entityNum(p, "fdr", null);
        if (fdr !== null && fdr <= SIGNIFICANCE_FDR_THRESHOLD) {
          significantCount += 1;
        }

        pathwayMeta.set(p, {
          nameLower: String(p.name || "").toLowerCase(),
          stIdLower: String(p.stId || "").toLowerCase(),
          fdr,
          expLowerSet: extractExpSet(p, onDerivedId),
          rowHtml: null,
        });

        insertTopPathway(topEntries, p, fdr);
      }

      top10Pathways = topEntries.map((entry) => entry.pathway);
      candidateIdentifiers = derivedIds;
    }

    function bindDelegatedClick(container, selector, attrName, onMatch) {
      container.addEventListener("click", (e) => {
        const target = e.target && typeof e.target.closest === "function" ? e.target.closest(selector) : null;
        if (!target) return;
        const value = target.getAttribute(attrName);
        if (value !== null) onMatch(value);
      });
    }

    function init() {
      dom = {
        rawData: document.getElementById("reactome-data"),
        statTotalPathways: document.getElementById("stat-total-pathways"),
        statTopPathway: document.getElementById("stat-top-pathway"),
        statTopFdr: document.getElementById("stat-top-fdr"),
        statToken: document.getElementById("stat-token"),
        statEntities: document.getElementById("stat-entities"),
        barChart: document.getElementById("bar-chart-container"),
        distributionChart: document.getElementById("distribution-chart-container"),
        tableBody: document.getElementById("table-body"),
        searchInput: document.getElementById("search-input"),
        fdrFilter: document.getElementById("fdr-filter"),
        highlightChips: document.getElementById("highlight-chips-container"),
        activeGeneBanner: document.getElementById("active-gene-banner"),
        activeGeneName: document.getElementById("active-gene-name"),
        activeGeneCount: document.getElementById("active-gene-count"),
        pathwaysTableCard: document.getElementById("pathways-table-card"),
        diagramViewport: document.getElementById("diagram-viewport"),
        diagramStage: document.getElementById("diagram-stage"),
        zoomLevelBadge: document.getElementById("zoom-level-badge"),
        fullscreenExitBtn: document.getElementById("fullscreen-exit-btn"),
        fullscreenBtn: document.getElementById("fullscreen-btn"),
      };

      const loaded = parseEmbeddedPayload(dom.rawData.textContent);
      analysisData = loaded.data;
      pathwaysList = loaded.pathways;
      indexPathways(pathwaysList, analysisData.identifiers);

      initThemeControls();

      bindDelegatedClick(dom.barChart, ".bar-group", "data-pathway-name", filterByPathwayName);
      dom.barChart.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        const target = e.target && typeof e.target.closest === "function" ? e.target.closest(".bar-group") : null;
        if (!target) return;
        if (typeof e.preventDefault === "function") e.preventDefault();
        const value = target.getAttribute("data-pathway-name");
        if (value !== null) filterByPathwayName(value);
      });
      bindDelegatedClick(dom.highlightChips, ".gene-chip", "data-gene", filterByCandidateEntity);

      populateSummary();
      renderBarChart();
      renderDistributionPanel();
      renderTable();
      initDiagramInteractions();
      renderGeneChips();

      window.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && dom.diagramViewport.classList.contains("fullscreen")) {
          toggleFullscreen();
        }
      });
    }

    function normalizeThemePreference(value) {
      return Object.prototype.hasOwnProperty.call(THEME_BUTTON_IDS, value) ? value : "system";
    }

    function resolveEffectiveTheme(mode) {
      if (mode === "light" || mode === "dark") return mode;
      return (systemThemeMedia && systemThemeMedia.matches) ? "dark" : "light";
    }

    function applyEffectiveTheme(effective) {
      if (document.documentElement.getAttribute("data-theme") === effective) {
        return false;
      }
      document.documentElement.setAttribute("data-theme", effective);
      return true;
    }

    function updateThemeButtons(preference) {
      for (const { mode, btn } of themeButtons) {
        const isSelected = mode === preference;
        btn.setAttribute("aria-pressed", isSelected ? "true" : "false");
        if (isSelected) {
          btn.classList.add("active");
        } else {
          btn.classList.remove("active");
        }
      }
    }

    function setTheme(preference) {
      const mode = normalizeThemePreference(preference);
      currentThemePreference = mode;
      document.documentElement.setAttribute("data-theme-preference", mode);
      try {
        localStorage.setItem(THEME_STORAGE_KEY, mode);
      } catch (_e) {
        // Storage unavailable (e.g., restricted file:// or sandboxed iframe)
      }
      updateThemeButtons(mode);
      if (applyEffectiveTheme(resolveEffectiveTheme(mode))) {
        renderBarChart();
        renderDistributionPanel();
      }
    }

    function initThemeControls() {
      themeButtons = Object.entries(THEME_BUTTON_IDS).map(([mode, btnId]) => ({
        mode,
        btn: document.getElementById(btnId),
      }));

      // Reuse the preference already resolved by the anti-FOUC <head> script to avoid duplicate storage/media reads.
      const headPref = document.documentElement.getAttribute("data-theme-preference");
      if (Object.prototype.hasOwnProperty.call(THEME_BUTTON_IDS, headPref)) {
        currentThemePreference = headPref;
      } else {
        let saved = null;
        try {
          saved = localStorage.getItem(THEME_STORAGE_KEY);
        } catch (_e) {
          // Storage unavailable (e.g., restricted file:// or sandboxed iframe)
        }
        currentThemePreference = normalizeThemePreference(saved);
        document.documentElement.setAttribute("data-theme-preference", currentThemePreference);
        document.documentElement.setAttribute("data-theme", resolveEffectiveTheme(currentThemePreference));
      }

      updateThemeButtons(currentThemePreference);
      for (const { mode, btn } of themeButtons) {
        btn.addEventListener("click", () => setTheme(mode));
      }

      if (!systemThemeMedia) return;
      const onSystemThemeChange = (e) => {
        if (currentThemePreference !== "system") return;
        const isDark = (e && typeof e.matches === "boolean") ? e.matches : systemThemeMedia.matches;
        if (applyEffectiveTheme(isDark ? "dark" : "light")) {
          renderBarChart();
          renderDistributionPanel();
        }
      };
      if (typeof systemThemeMedia.addEventListener === "function") {
        systemThemeMedia.addEventListener("change", onSystemThemeChange);
      } else if (typeof systemThemeMedia.addListener === "function") {
        systemThemeMedia.addListener(onSystemThemeChange);
      }
    }

    function populateSummary() {
      dom.statTotalPathways.textContent = pathwaysList.length;

      if (top10Pathways.length > 0) {
        const top = top10Pathways[0];
        dom.statTopPathway.textContent = top.name || top.stId || "-";
        const topFdr = entityNum(top, "fdr");
        dom.statTopFdr.textContent = "FDR: " + (topFdr !== null ? topFdr.toExponential(3) : "N/A");
      }

      const summary = getSummary();
      const token = summary.token ? String(summary.token) : "N/A";
      dom.statToken.textContent = token.length > 16 ? token.substring(0, 16) + "..." : token;
      dom.statToken.title = token;

      const identifiersCount = Array.isArray(analysisData.identifiers) ? analysisData.identifiers.length : "N/A";
      dom.statEntities.textContent = identifiersCount;
    }

    function renderBarChart() {
      const container = dom.barChart;
      if (top10Pathways.length === 0) {
        container.innerHTML = '<div style="color: var(--text-muted); padding: 2rem;">No enriched pathway data available to chart.</div>';
        return;
      }

      const scores = top10Pathways.map((p) => {
        const fdrVal = entityNum(p, "fdr");
        // Clamp FDR at [1e-15, 1.0] so fdr === 0 plots cleanly and malformed fdr > 1 never yields negative bars.
        return fdrVal !== null ? Math.max(0.0, -Math.log10(Math.max(fdrVal, 1e-15))) : 0.0;
      });

      const maxScore = Math.max(...scores, 1.0);
      const width = 580;
      const height = Math.max(top10Pathways.length * 30 + 40, 260);
      const barHeight = 18;
      const gap = 12;
      const leftMargin = 220;
      const rightMargin = 50;
      const plotWidth = width - leftMargin - rightMargin;
      const palette = getThemePalette();

      const bars = top10Pathways.map((p, idx) => {
        const y = 20 + idx * (barHeight + gap);
        const score = scores[idx];
        const barW = Math.max((score / maxScore) * plotWidth, 6);
        const rawName = String(p.name || p.stId || ("Pathway " + (idx + 1)));
        const displayName = rawName.length > 28 ? rawName.substring(0, 26) + "..." : rawName;

        return `
          <g class="bar-group" role="button" tabindex="0" style="cursor: pointer;" data-pathway-name="${escapeHtml(rawName)}">
            <text x="${leftMargin - 10}" y="${y + 13}" text-anchor="end" fill="${palette.textSecondary}" font-size="11px">${escapeHtml(displayName)}</text>
            <rect x="${leftMargin}" y="${y}" width="${barW}" height="${barHeight}" rx="4" fill="${palette.accent}" opacity="0.9"></rect>
            <text x="${leftMargin + barW + 8}" y="${y + 13}" fill="${palette.textPrimary}" font-size="11px" font-weight="600">${score.toFixed(1)}</text>
          </g>
        `;
      }).join("");

      container.innerHTML = `<svg viewBox="0 0 ${width} ${height}" style="width: 100%; height: 100%; font-family: var(--font-sans);" xmlns="http://www.w3.org/2000/svg">${bars}</svg>`;
    }

    function renderDistributionPanel() {
      const summary = getSummary();
      const total = pathwaysList.length;
      const sigPercent = total > 0 ? Math.round((significantCount / total) * 100) : 0;
      const palette = getThemePalette();

      const radius = 45;
      const circ = 2 * Math.PI * radius;
      const offset = circ - (sigPercent / 100) * circ;

      dom.distributionChart.innerHTML = `
        <div style="display: flex; align-items: center; justify-content: space-around; width: 100%; padding: 0.5rem 0;">
          <svg width="120" height="120" viewBox="0 0 120 120">
            <circle cx="60" cy="60" r="${radius}" stroke="${palette.track}" stroke-width="12" fill="none" />
            <circle cx="60" cy="60" r="${radius}" stroke="${palette.accent}" stroke-width="12" fill="none"
                    stroke-dasharray="${circ}" stroke-dashoffset="${offset}" stroke-linecap="round"
                    transform="rotate(-90 60 60)" />
            <text x="60" y="58" text-anchor="middle" dominant-baseline="middle" font-size="20px" font-weight="700" fill="${palette.textPrimary}">${sigPercent}%</text>
            <text x="60" y="76" text-anchor="middle" font-size="10px" fill="${palette.textSecondary}">FDR &le; 0.05</text>
          </svg>
          <div style="display: flex; flex-direction: column; gap: 0.4rem; font-size: 0.85rem;">
            <div><span style="font-weight: 600; color: ${palette.textPrimary};">${significantCount}</span> <span style="color: ${palette.textSecondary};">Significant Pathways</span></div>
            <div><span style="font-weight: 600; color: ${palette.textPrimary};">${total - significantCount}</span> <span style="color: ${palette.textSecondary};">Sub-threshold Pathways</span></div>
            <div><span style="font-weight: 600; color: ${palette.textPrimary};">${escapeHtml(summary.type || "OVERREPRESENTATION")}</span></div>
          </div>
        </div>
        <div style="display: flex; flex-direction: column; gap: 0.4rem; width: 100%; font-size: 0.85rem; border-top: 1px solid var(--border-color-subtle); padding-top: 0.75rem;">
          <div style="display: flex; justify-content: space-between;">
            <span style="color: var(--text-secondary);">Species Projection:</span>
            <span style="font-weight: 600; color: var(--text-primary);">${summary.projection ? "Enabled" : "Standard"}</span>
          </div>
          <div style="display: flex; justify-content: space-between;">
            <span style="color: var(--text-secondary);">Interactors Included:</span>
            <span style="font-weight: 600; color: var(--text-primary);">${summary.interactors ? "Yes" : "No"}</span>
          </div>
          <div style="display: flex; justify-content: space-between;">
            <span style="color: var(--text-secondary);">Disease Pathways:</span>
            <span style="font-weight: 600; color: var(--text-primary);">${summary.includeDisease ? "Included" : "Excluded"}</span>
          </div>
        </div>
      `;
    }

    function renderPathwayRow(p, meta) {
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
        ? `<a href="https://reactome.org/content/detail/${escapeHtml(encodeURIComponent(rawStId))}" target="_blank" rel="noopener noreferrer" class="btn" style="text-decoration: none; padding: 0.25rem 0.5rem;">Open</a>`
        : '<span style="color: var(--text-muted);">-</span>';

      meta.rowHtml = `
        <tr>
          <td><span class="badge badge-id">${stId}</span></td>
          <td style="font-weight: 500;">${name}</td>
          <td>${found} / ${total}</td>
          <td>${ratio}</td>
          <td>${pval}</td>
          <td><span class="badge badge-fdr">${fdr}</span></td>
          <td>${detailLink}</td>
        </tr>
      `;
      return meta.rowHtml;
    }

    function renderTable() {
      const searchVal = (dom.searchInput.value || "").toLowerCase();
      const fdrMax = parseFloat(dom.fdrFilter.value || "1.0");
      const activeGeneLower = activeSelectedGene ? activeSelectedGene.toLowerCase() : null;

      const rows = [];
      for (const p of pathwaysList) {
        const meta = pathwayMeta.get(p);
        if (fdrMax < 1.0 && (meta.fdr === null || meta.fdr > fdrMax)) continue;
        if (activeGeneLower !== null) {
          const inName = meta.nameLower.includes(activeGeneLower);
          const inExp = meta.expLowerSet !== null && meta.expLowerSet.has(activeGeneLower);
          if (!inName && !inExp) continue;
        }
        if (searchVal && !meta.nameLower.includes(searchVal) && !meta.stIdLower.includes(searchVal)) continue;
        rows.push(renderPathwayRow(p, meta));
      }

      if (activeGeneLower !== null) {
        dom.activeGeneCount.textContent = rows.length;
      }

      dom.tableBody.innerHTML = rows.length > 0
        ? rows.join("")
        : '<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 2rem;">No matching pathways found for current filters.</td></tr>';
    }

    function filterTable() {
      renderTable();
    }

    function onSearchInput() {
      if (typeof setTimeout !== "function") {
        renderTable();
        return;
      }
      if (searchDebounceTimer !== null) {
        clearTimeout(searchDebounceTimer);
      }
      searchDebounceTimer = setTimeout(() => {
        searchDebounceTimer = null;
        renderTable();
      }, SEARCH_DEBOUNCE_MS);
    }

    function filterByPathwayName(pathwayName) {
      dom.searchInput.value = pathwayName;
      renderTable();
      dom.pathwaysTableCard.scrollIntoView({ behavior: "smooth" });
    }

    function onSortHeaderKeydown(e, colIdx) {
      if (e.key === "Enter" || e.key === " ") {
        if (typeof e.preventDefault === "function") e.preventDefault();
        sortTable(colIdx);
      }
    }

    function updateSortHeaderAria() {
      if (typeof document.querySelectorAll !== "function") return;
      const activeDir = sortAsc ? "ascending" : "descending";
      for (const th of document.querySelectorAll("th[data-sort-col]")) {
        const idx = Number(th.getAttribute("data-sort-col"));
        th.setAttribute("aria-sort", idx === sortColumn ? activeDir : "none");
      }
    }

    function sortTable(colIdx) {
      const column = SORT_COLUMNS[colIdx];
      if (!column) return;
      if (sortColumn === colIdx) {
        sortAsc = !sortAsc;
      } else {
        sortColumn = colIdx;
        sortAsc = true;
      }

      const getValue = column.get;
      const dir = sortAsc ? 1 : -1;
      pathwaysList.sort((a, b) => {
        const vA = getValue(a);
        const vB = getValue(b);
        if (column.isString) {
          return dir * collator.compare(vA, vB);
        }
        if (vA === vB) return 0;
        if (vA === null) return 1;
        if (vB === null) return -1;
        return dir * (vA - vB);
      });

      updateSortHeaderAria();
      renderTable();
    }

    function schedulePanTransform() {
      if (typeof requestAnimationFrame !== "function") {
        applyTransform();
        return;
      }
      if (panRafPending) return;
      panRafPending = true;
      requestAnimationFrame(() => {
        panRafPending = false;
        applyTransform();
      });
    }

    function initDiagramInteractions() {
      const viewport = dom.diagramViewport;
      const stopDragging = () => {
        if (!isDragging) return;
        isDragging = false;
        viewport.classList.remove("dragging");
      };

      viewport.addEventListener("mousedown", (e) => {
        if (e.button !== undefined && e.button !== 0) return;
        if (e.target && typeof e.target.closest === "function" && e.target.closest("#fullscreen-exit-btn, .btn")) return;
        isDragging = true;
        startX = e.clientX - panX;
        startY = e.clientY - panY;
        viewport.classList.add("dragging");
      });

      window.addEventListener("mousemove", (e) => {
        if (!isDragging) return;
        panX = e.clientX - startX;
        panY = e.clientY - startY;
        schedulePanTransform();
      });

      window.addEventListener("mouseup", stopDragging);
      window.addEventListener("blur", stopDragging);

      viewport.addEventListener("wheel", (e) => {
        e.preventDefault();
        const delta = e.deltaY < 0 ? WHEEL_ZOOM_STEP : -WHEEL_ZOOM_STEP;
        setZoom(zoomLevel + delta);
      }, { passive: false });
    }

    function applyTransform() {
      dom.diagramStage.style.transform = `translate(${panX}px, ${panY}px) scale(${zoomLevel})`;
    }

    function updateZoomBadge() {
      dom.zoomLevelBadge.textContent = Math.round(zoomLevel * 100) + "%";
    }

    function setZoom(val) {
      zoomLevel = Math.max(MIN_ZOOM, Math.min(val, MAX_ZOOM));
      applyTransform();
      updateZoomBadge();
    }

    function zoomIn() {
      setZoom(zoomLevel + BUTTON_ZOOM_STEP);
    }

    function zoomOut() {
      setZoom(zoomLevel - BUTTON_ZOOM_STEP);
    }

    function resetZoom() {
      zoomLevel = 1.0;
      panX = 0;
      panY = 0;
      applyTransform();
      updateZoomBadge();
    }

    function toggleFullscreen() {
      const viewport = dom.diagramViewport;
      const entering = !viewport.classList.contains("fullscreen");
      if (entering) {
        viewport.classList.add("fullscreen");
        dom.fullscreenExitBtn.style.display = "inline-flex";
        dom.fullscreenBtn.textContent = "Exit Fullscreen";
      } else {
        viewport.classList.remove("fullscreen");
        dom.fullscreenExitBtn.style.display = "none";
        dom.fullscreenBtn.textContent = "Fullscreen";
      }
      resetZoom();
    }

    function renderGeneChips() {
      const container = dom.highlightChips;
      if (candidateIdentifiers.length === 0) {
        container.style.display = "none";
        container.innerHTML = "";
        return;
      }

      container.style.display = "flex";
      const chipsHtml = candidateIdentifiers.map((id) => {
        const escaped = escapeHtml(id);
        const isActive = activeSelectedGene === id;
        return `
          <button type="button" class="gene-chip ${isActive ? "active" : ""}" data-gene="${escaped}" aria-pressed="${isActive ? "true" : "false"}">
            <span>${escaped}</span>
          </button>
        `;
      }).join("");

      container.innerHTML = '<span style="font-size: 0.8rem; font-weight: 600; color: var(--text-secondary);">Candidate Entities (Click to filter):</span>' + chipsHtml;
    }

    function updateActiveGeneChipClasses() {
      const container = dom.highlightChips;
      if (typeof container.querySelectorAll !== "function") {
        renderGeneChips();
        return;
      }
      for (const chip of container.querySelectorAll(".gene-chip")) {
        const isActive = chip.getAttribute("data-gene") === activeSelectedGene;
        chip.setAttribute("aria-pressed", isActive ? "true" : "false");
        if (isActive) {
          chip.classList.add("active");
        } else {
          chip.classList.remove("active");
        }
      }
    }

    function setActiveGeneFilter(geneName) {
      activeSelectedGene = geneName;
      updateActiveGeneChipClasses();
      if (geneName !== null) {
        dom.activeGeneName.textContent = geneName;
        dom.activeGeneBanner.style.display = "flex";
      } else {
        dom.activeGeneBanner.style.display = "none";
      }
      renderTable();
    }

    function filterByCandidateEntity(geneName) {
      if (activeSelectedGene === geneName) {
        setActiveGeneFilter(null);
        return;
      }
      setActiveGeneFilter(geneName);
      dom.pathwaysTableCard.scrollIntoView({ behavior: "smooth" });
    }

    window.addEventListener("DOMContentLoaded", init);
  </script>
</body>
</html>
"""


def generate_dashboard_html(
    data: dict[str, typing.Any] | list[typing.Any],
    diagram_path: str | None = None,
    title: str = DEFAULT_DASHBOARD_TITLE,
) -> str:
    """Generate self-contained HTML dashboard string from analysis data."""
    if not isinstance(data, (dict, list)):
        raise ValueError(f"Expected analysis data to be a JSON object or array, got {type(data).__name__}.")

    diagram_element = _render_diagram_element(diagram_path)
    safe_title = html.escape(DEFAULT_DASHBOARD_TITLE if title is None else str(title), quote=True)
    json_str = json.dumps(data, separators=(",", ":"), allow_nan=False).translate(_SCRIPT_JSON_ESCAPES)

    return "".join(
        (
            _HTML_BEFORE_TITLE,
            safe_title,
            _HTML_TITLE_TO_H1,
            safe_title,
            _HTML_H1_TO_DIAGRAM,
            diagram_element,
            _HTML_DIAGRAM_TO_JSON,
            json_str,
            _HTML_AFTER_JSON,
        )
    )
