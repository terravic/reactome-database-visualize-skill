#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "polite-http",
# ]
# ///
"""Declarative CLI tool for interacting with Reactome Analysis and Content Services.

Provides overrepresentation analysis, identifier mapping, biological hierarchy
navigation, reaction tracing, and pathway diagram export.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import pathlib
import secrets
import sys
import tempfile
import typing
import urllib.parse

try:
    import polite_http
except ImportError:
    polite_http = None  # type: ignore[assignment]

try:
    from dashboard_template import generate_dashboard_html
except ImportError:
    script_dir = pathlib.Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    from dashboard_template import generate_dashboard_html

ANALYSIS_BASE_URL = "https://reactome.org/AnalysisService/"
CONTENT_BASE_URL = "https://reactome.org/ContentService/"
DEFAULT_SPECIES = "Homo sapiens"
DEFAULT_TAXON_ID = "9606"
LARGE_FILE_THRESHOLD = 100_000
EULA_LICENSE_FILE = ".licenses/reactome_database_LICENSE.txt"

EULA_NOTICE = (
    "================================================================================\n"
    "Reactome Knowledgebase Terms & Licensing Notice:\n"
    "Reactome is an open-access biological database freely available under the Creative\n"
    "Commons Attribution 4.0 International (CC BY 4.0) license.\n"
    "Please review Reactome's license terms and citation guidelines:\n"
    "  - License:  https://reactome.org/license\n"
    "  - Citation: https://reactome.org/cite\n"
    "================================================================================"
)


def _configure_stdio() -> None:
    """Configure stdout/stderr for UTF-8 with replacement so non-ASCII errors never crash."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                try:
                    stream.reconfigure(errors="replace")
                except (OSError, ValueError):
                    pass


def _write_text_atomic(dest: pathlib.Path, text: str) -> None:
    """Atomically write UTF-8 text with LF newlines to dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(text)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _license_fallback_path() -> pathlib.Path:
    cache_base = os.environ.get("XDG_CACHE_HOME")
    root = pathlib.Path(cache_base).expanduser() if cache_base else (pathlib.Path.home() / ".cache")
    return root / "reactome-database-visualize-skill" / "reactome_database_LICENSE.txt"


def _check_and_record_license() -> None:
    """Verify licensing agreement file exists or display notice and record it."""
    cwd_license = pathlib.Path.cwd() / EULA_LICENSE_FILE
    fallback_license = _license_fallback_path()
    if cwd_license.exists() or fallback_license.exists():
        return

    print(EULA_NOTICE, file=sys.stderr)
    payload = (
        f"{EULA_NOTICE}\n\n"
        f"Terms acknowledged at: {datetime.datetime.now(datetime.timezone.utc).isoformat()}\n"
    )
    last_err: OSError | None = None
    for candidate in (cwd_license, fallback_license):
        try:
            _write_text_atomic(candidate, payload)
            return
        except OSError as err:
            last_err = err
    if last_err is not None:
        print(f"Warning: Could not write license acknowledgement file: {last_err}", file=sys.stderr)


def _finite_float(val: typing.Any) -> float | None:
    """Return finite float value or None if missing/bool/non-numeric/non-finite."""
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _filter_pathways(
    data: typing.Any,
    fdr: float | None = None,
    p_value: float | None = None,
) -> typing.Any:
    """Filter pathway results by FDR and/or p-value thresholds."""
    if fdr is not None and (not math.isfinite(fdr) or not (0.0 <= fdr <= 1.0)):
        raise ValueError(f"--fdr must be a finite number between 0.0 and 1.0, got {fdr!r}.")
    if p_value is not None and (not math.isfinite(p_value) or not (0.0 <= p_value <= 1.0)):
        raise ValueError(f"--p-value must be a finite number between 0.0 and 1.0, got {p_value!r}.")
    if fdr is None and p_value is None:
        return data
    if not isinstance(data, dict) or "pathways" not in data or not isinstance(data["pathways"], list):
        return data

    filtered = []
    for p in data["pathways"]:
        if not isinstance(p, dict):
            continue
        entities = p.get("entities")
        if not isinstance(entities, dict):
            continue

        if fdr is not None:
            p_fdr = _finite_float(entities.get("fdr"))
            if p_fdr is None or p_fdr > fdr:
                continue
        if p_value is not None:
            p_pval = _finite_float(entities.get("pValue"))
            if p_pval is None or p_pval > p_value:
                continue
        filtered.append(p)

    data["pathways"] = filtered
    return data


def _summarize_result(data: typing.Any, max_items: int = 10) -> typing.Any:
    """Truncate lists/pathways in result data for compact viewing."""
    if isinstance(data, dict):
        if "pathways" in data and isinstance(data["pathways"], list):
            if len(data["pathways"]) > max_items:
                data["pathways"] = data["pathways"][:max_items]
                data["_truncated"] = True
        elif "identifiers" in data and isinstance(data["identifiers"], list):
            if len(data["identifiers"]) > max_items:
                data["identifiers"] = data["identifiers"][:max_items]
                data["_truncated"] = True
        elif "results" in data and isinstance(data["results"], list):
            if len(data["results"]) > max_items:
                data["results"] = data["results"][:max_items]
                data["_truncated"] = True
        return data
    elif isinstance(data, list):
        if len(data) > max_items:
            return data[:max_items]
    return data


def _resolve_output_path(output_path: str) -> pathlib.Path:
    """Validate and expand target output file path."""
    if not output_path or not str(output_path).strip():
        raise ValueError("--output path must not be empty or whitespace-only.")
    dest = pathlib.Path(output_path).expanduser()
    if dest.exists() and dest.is_dir():
        raise ValueError(f"--output path is a directory: {output_path}")
    return dest


def _write_output(content: bytes | str, output_path: str, is_binary: bool = False) -> None:
    """Write data atomically to destination output file and warn if file is large."""
    dest = _resolve_output_path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)

    if is_binary:
        data_bytes = content if isinstance(content, bytes) else content.encode("utf-8")
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=dest.parent,
                prefix=f".{dest.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                tmp.write(data_bytes)
            os.replace(tmp_path, dest)
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise
    else:
        text_content = content if isinstance(content, str) else content.decode("utf-8", errors="replace")
        _write_text_atomic(dest, text_content)

    file_size = dest.stat().st_size
    if file_size > LARGE_FILE_THRESHOLD:
        print(
            "WARNING: Large output file. Do NOT read the full file into context. "
            "Use 'jq' or a script to extract relevant fields.",
            file=sys.stdout,
        )


def _read_input_text(args: argparse.Namespace, *, normalize_commas: bool = True) -> str:
    """Extract non-empty input text from mutually exclusive --data or --file."""
    data_arg = getattr(args, "data", None)
    file_arg = getattr(args, "file", None)
    if data_arg is not None and file_arg is not None:
        raise ValueError("Specify only one of --data or --file, not both.")
    if data_arg is not None:
        raw = str(data_arg).strip()
        if not raw:
            raise ValueError("--data must not be empty or whitespace-only.")
        if normalize_commas and "\n" not in raw and "," in raw:
            items = [item.strip() for item in raw.split(",") if item.strip()]
            if not items:
                raise ValueError("--data must contain at least one non-empty identifier.")
            return "\n".join(items)
        return raw
    if file_arg is not None:
        file_str = str(file_arg).strip()
        if not file_str:
            raise ValueError("--file path must not be empty.")
        path = pathlib.Path(file_str).expanduser()
        if not path.is_file():
            raise ValueError(f"--file not found or is not a regular file: {file_arg}")
        raw = path.read_text(encoding="utf-8-sig").strip()
        if not raw:
            raise ValueError(f"--file is empty: {file_arg}")
        return raw
    raise ValueError("Input required: provide either --data or --file.")


def _build_multipart_payload(
    text_content: str,
    filename: str = "identifiers.txt",
    field_name: str = "file",
    content_type: str = "text/plain",
) -> tuple[bytes, dict[str, str]]:
    """Construct multipart/form-data payload with a unique boundary."""
    boundary = f"----ReactomeBoundary{secrets.token_hex(16)}"
    safe_filename = filename.replace("\r", "").replace("\n", "").replace('"', "_") or "identifiers.txt"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
        f"{text_content}\r\n"
        f"--{boundary}--\r\n"
    ).encode("utf-8")
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    return body, headers


def _build_query_params(cmd_spec: dict[str, typing.Any], args: argparse.Namespace) -> dict[str, str]:
    """Map parsed CLI arguments to API query parameters."""
    params: dict[str, str] = {}
    path_template = cmd_spec.get("path", "")

    # Common parameters
    page_size = getattr(args, "page_size", None)
    page_num = getattr(args, "page", None)
    if page_size is not None or page_num is not None:
        params["pageSize"] = str(page_size if page_size is not None else 20)
        params["page"] = str(page_num if page_num is not None else 1)

    if getattr(args, "sort_by", None) is not None:
        params["sortBy"] = str(args.sort_by)
    if getattr(args, "order", None) is not None:
        params["order"] = str(args.order)
    if getattr(args, "resource", None) is not None and "{resource}" not in path_template:
        params["resource"] = str(args.resource)
    if getattr(args, "p_value", None) is not None:
        params["pValue"] = str(args.p_value)
    if getattr(args, "species", None) is not None and "{species}" not in path_template:
        params["species"] = str(args.species)
    if getattr(args, "interactors", None) is not None:
        params["interactors"] = "true" if args.interactors else "false"

    # Custom parameter mappings
    for flag_attr, query_key in cmd_spec.get("param_map", []):
        val = getattr(args, flag_attr, None)
        if val is not None:
            if isinstance(val, bool):
                params[query_key] = "true" if val else "false"
            else:
                params[query_key] = str(val)

    return params


def _resolve_url_path(cmd_spec: dict[str, typing.Any], args: argparse.Namespace) -> str:
    """Format path templates with validated, percent-encoded arguments."""
    path_template: str = cmd_spec["path"]
    fmt_kwargs: dict[str, str] = {}
    for key in (
        "id",
        "token",
        "species",
        "species_filter",
        "species_id",
        "species_name",
        "pathway",
        "resource",
        "filename",
        "format",
    ):
        if f"{{{key}}}" not in path_template:
            continue
        val = getattr(args, key, None)
        val_str = str(val).strip() if val is not None else ""
        if not val_str:
            raise ValueError(f"Path parameter '--{key.replace('_', '-')}' must not be empty.")
        segments = val_str.replace("\\", "/").split("/")
        if val_str in (".", "..") or any(seg in (".", "..") for seg in segments):
            raise ValueError(
                f"Invalid path parameter '--{key.replace('_', '-')}': dot segments are not allowed ({val!r})."
            )
        fmt_kwargs[key] = urllib.parse.quote(val_str, safe="")

    formatted = path_template.format(**fmt_kwargs)
    return formatted.lstrip("/")


def _dispatch(cmd_spec: dict[str, typing.Any], args: argparse.Namespace) -> None:
    """Dynamic dispatcher executing HTTP request or local tool based on command specification."""
    handler = cmd_spec.get("handler", "json")
    output_path = args.output
    _resolve_output_path(output_path)

    if handler == "dashboard":
        input_path = getattr(args, "input", None)
        if not input_path or not str(input_path).strip():
            raise ValueError("--input must be a non-empty file path.")
        in_file = pathlib.Path(input_path).expanduser()
        if not in_file.is_file():
            raise ValueError(f"Input analysis JSON file not found: {input_path}")
        with open(in_file, "r", encoding="utf-8-sig") as f:
            analysis_json = json.load(f)
        if not isinstance(analysis_json, (dict, list)):
            raise ValueError(
                f"Expected JSON object or array in --input, got {type(analysis_json).__name__}."
            )
        diagram_path = getattr(args, "diagram", None)
        if diagram_path is not None:
            if not str(diagram_path).strip():
                raise ValueError("--diagram path must not be empty.")
            diag_file = pathlib.Path(diagram_path).expanduser()
            if not diag_file.is_file() or diag_file.stat().st_size == 0:
                raise ValueError(f"--diagram file not found or empty: {diagram_path}")
            diagram_path = str(diag_file)
        title = getattr(args, "title", "Reactome Pathway Analysis Dashboard")
        html_content = generate_dashboard_html(analysis_json, diagram_path=diagram_path, title=title)
        _write_output(html_content, output_path, is_binary=False)
        return

    path = _resolve_url_path(cmd_spec, args)
    method = cmd_spec.get("method", "GET").upper()
    headers: dict[str, str] = {}
    if cmd_spec.get("accept"):
        headers["Accept"] = cmd_spec["accept"]

    query_params = _build_query_params(cmd_spec, args)
    if query_params:
        query_string = urllib.parse.urlencode(query_params)
        sep = "&" if "?" in path else "?"
        path = f"{path}{sep}{query_string}"

    data_bytes: bytes | None = None
    json_body: typing.Any = None
    input_type = cmd_spec.get("input_type")

    if input_type == "text":
        text_content = _read_input_text(args, normalize_commas=True)
        data_bytes = text_content.encode("utf-8")
        headers.setdefault("Content-Type", "text/plain")
    elif input_type == "multipart":
        is_json_form = bool(cmd_spec.get("multipart_json", False))
        text_content = _read_input_text(args, normalize_commas=not is_json_form)
        if is_json_form:
            try:
                json.loads(text_content)
            except json.JSONDecodeError as err:
                raise ValueError(f"Invalid JSON input for '{cmd_spec['name']}': {err}") from err
        file_arg = getattr(args, "file", None)
        filename = pathlib.Path(file_arg).name if file_arg else ("analysis.json" if is_json_form else "identifiers.txt")
        content_type = "application/json" if is_json_form else "text/plain"
        data_bytes, form_headers = _build_multipart_payload(
            text_content,
            filename=filename,
            content_type=content_type,
        )
        headers.update(form_headers)
    elif input_type == "url":
        url_arg = getattr(args, "url", None)
        data_arg = getattr(args, "data", None)
        if url_arg is not None and data_arg is not None:
            raise ValueError("Specify only one of --url or --data, not both.")
        raw_url = url_arg if url_arg is not None else data_arg
        if raw_url is None:
            raise ValueError("Input required: provide --url with an http:// or https:// URL.")
        url_str = str(raw_url).strip()
        parsed_url = urllib.parse.urlparse(url_str)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise ValueError(f"Invalid URL (must start with http:// or https://): {raw_url!r}")
        data_bytes = url_str.encode("utf-8")
        headers.setdefault("Content-Type", "text/plain")
    elif input_type == "json_body":
        text_content = _read_input_text(args, normalize_commas=False)
        try:
            json_body = json.loads(text_content)
        except json.JSONDecodeError as err:
            raise ValueError(f"Invalid JSON input for '{cmd_spec['name']}': {err}") from err

    _check_and_record_license()

    if polite_http is None:
        raise RuntimeError("polite-http is required for Reactome API requests.")

    base = cmd_spec.get("base", "analysis")
    client = polite_http.HttpClient(
        base_url=CONTENT_BASE_URL if base == "content" else ANALYSIS_BASE_URL,
        qps=1.0,
        user_agent=os.environ.get("POLITE_HTTP_USER_AGENT") or "reactome-database-visualize-skill/1.0",
        timeout=30.0,
        max_retries=3,
    )

    resp = client.fetch(
        path,
        method=method,
        headers=headers if headers else None,
        data=data_bytes,
        json_body=json_body,
    )

    if handler == "binary":
        _write_output(resp.data, output_path, is_binary=True)
    elif handler == "csv":
        _write_output(resp.text, output_path, is_binary=False)
    elif handler == "text_wrap":
        wrap_key = cmd_spec.get("wrap_key", "result")
        raw_text = resp.text.strip()
        wrapped = {wrap_key: raw_text}
        _write_output(json.dumps(wrapped, indent=2), output_path, is_binary=False)
    elif handler == "page_wrap":
        raw_text = resp.text.strip()
        page_val = int(raw_text) if raw_text.isdigit() else raw_text
        wrapped = {"page": page_val}
        _write_output(json.dumps(wrapped, indent=2), output_path, is_binary=False)
    else:  # json handler
        try:
            data = resp.json()
        except (ValueError, json.JSONDecodeError) as err:
            snippet = (getattr(resp, "text", "") or "")[:120]
            raise ValueError(
                f"Expected JSON response from '{path}', got non-JSON body ({err}): {snippet!r}"
            ) from err

        if cmd_spec.get("filterable", False):
            fdr_val = getattr(args, "fdr", None)
            pval_val = getattr(args, "p_value", None)
            if fdr_val is not None or pval_val is not None:
                data = _filter_pathways(data, fdr=fdr_val, p_value=pval_val)

        if getattr(args, "summary", False):
            data = _summarize_result(data)

        _write_output(json.dumps(data, indent=2), output_path, is_binary=False)


# ==============================================================================
# CLI Argument Validators & Definitions
# ==============================================================================


def _unit_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"Expected a number between 0.0 and 1.0, got {value!r}.") from err
    if not math.isfinite(parsed) or not (0.0 <= parsed <= 1.0):
        raise argparse.ArgumentTypeError(f"Expected a finite number between 0.0 and 1.0, got {value!r}.")
    return parsed


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"Expected a positive integer, got {value!r}.") from err
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"Expected an integer >= 1, got {value!r}.")
    return parsed


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"Expected a non-negative integer, got {value!r}.") from err
    if parsed < 0:
        raise argparse.ArgumentTypeError(f"Expected an integer >= 0, got {value!r}.")
    return parsed

_OUT = {
    "flags": ["--output", "-o"],
    "type": str,
    "required": True,
    "dest": "output",
    "help": "Target output file path to write results",
}

_ID = {
    "flags": ["--id"],
    "type": str,
    "required": True,
    "help": "Identifier or Stable ID (e.g. TP53, R-HSA-69278)",
}

_TOKEN = {
    "flags": ["--token"],
    "type": str,
    "required": True,
    "help": "Analysis session token (returned from analysis summary)",
}

_PATHWAY = {
    "flags": ["--pathway"],
    "type": str,
    "required": True,
    "help": "Pathway Stable ID (e.g. R-HSA-69278)",
}

_RESOURCE = {
    "flags": ["--resource"],
    "type": str,
    "default": None,
    "help": "Resource filter (e.g. TOTAL, UNIPROT, ENSEMBL, CHEBI)",
}

_RESOURCE_DEFAULT_TOTAL = {
    "flags": ["--resource"],
    "type": str,
    "default": "TOTAL",
    "help": "Resource name (default: TOTAL)",
}

_FILENAME_DEFAULT_FOUND = {
    "flags": ["--filename"],
    "type": str,
    "default": "found",
    "help": "Output filename base (default: found)",
}

_FILENAME_DEFAULT_NOTFOUND = {
    "flags": ["--filename"],
    "type": str,
    "default": "notfound",
    "help": "Output filename base (default: notfound)",
}

_FILENAME_DEFAULT_PATHWAYS = {
    "flags": ["--filename"],
    "type": str,
    "default": "pathways",
    "help": "Output filename base (default: pathways)",
}

_FILENAME_DEFAULT_REPORT = {
    "flags": ["--filename"],
    "type": str,
    "default": "report",
    "help": "Report filename base (default: report)",
}

_SPECIES_FILTER = {
    "flags": ["--species-filter"],
    "type": str,
    "required": True,
    "help": "Species Taxon ID or name to filter by",
}

_SPECIES_ID_REQUIRED = {
    "flags": ["--species-id"],
    "type": str,
    "required": True,
    "help": "Target species Taxon ID for comparison (e.g. 4932 for Yeast)",
}

_SPECIES_NAME_DEFAULT_HUMAN = {
    "flags": ["--species-name"],
    "type": str,
    "default": DEFAULT_SPECIES,
    "help": f"Species name (default: '{DEFAULT_SPECIES}')",
}

_SPECIES_NAME_REPORT = {
    "flags": ["--species"],
    "type": str,
    "default": DEFAULT_SPECIES,
    "help": f"Species name (default: '{DEFAULT_SPECIES}')",
}

_SPECIES = {
    "flags": ["--species"],
    "type": str,
    "default": None,
    "help": "Species filter (e.g. 9606 or 'Homo sapiens')",
}

_PAGE_SIZE = {
    "flags": ["--page-size", "--limit"],
    "type": _positive_int,
    "default": None,
    "dest": "page_size",
    "help": "Number of results per page (alias: --limit)",
}

_PAGE = {
    "flags": ["--page", "--offset"],
    "type": _positive_int,
    "default": None,
    "dest": "page",
    "help": "Page number (alias: --offset)",
}

_SORT_BY = {
    "flags": ["--sort-by"],
    "type": str,
    "default": None,
    "choices": ["ENTITIES_PVALUE", "ENTITIES_FDR", "NAME", "ENTITIES_RATIO"],
    "help": "Sort criteria for pathway results",
}

_ORDER = {
    "flags": ["--order"],
    "type": str,
    "default": None,
    "choices": ["ASC", "DESC"],
    "help": "Sort order (ASC or DESC)",
}

_P_VALUE = {
    "flags": ["--p-value"],
    "type": _unit_float,
    "default": None,
    "help": "P-value threshold filter (0.0 to 1.0)",
}

_FDR = {
    "flags": ["--fdr"],
    "type": _unit_float,
    "default": None,
    "help": "False Discovery Rate (FDR) threshold filter (0.0 to 1.0)",
}

_INTERACTORS = {
    "flags": ["--interactors"],
    "action": "store_true",
    "default": None,
    "help": "Include interactors in analysis",
}

_SUMMARY = {
    "flags": ["--summary"],
    "action": "store_true",
    "default": False,
    "help": "Truncate result lists for concise display",
}

_BIN_SIZE = {
    "flags": ["--bin-size"],
    "type": _positive_int,
    "default": 10,
    "help": "Bin size for binned pathway distribution (default: 10)",
}

_INPUT_DATA = {
    "flags": ["--data", "-d"],
    "type": str,
    "default": None,
    "help": "Inline input identifiers (comma or newline separated)",
}

_INPUT_FILE = {
    "flags": ["--file", "-f"],
    "type": str,
    "default": None,
    "help": "Path to file containing input identifiers or dataset",
}

_URL_INPUT = {
    "flags": ["--url", "-u"],
    "type": str,
    "default": None,
    "help": "URL pointing to identifier dataset",
}

_INPUT_JSON = {
    "flags": ["--input", "-i"],
    "type": str,
    "required": True,
    "dest": "input",
    "help": "Path to Reactome analysis JSON result file",
}

_DIAGRAM_FILE = {
    "flags": ["--diagram"],
    "type": str,
    "default": None,
    "dest": "diagram",
    "help": "Optional path to exported pathway diagram image (PNG/SVG/JPG/GIF)",
}

_TITLE = {
    "flags": ["--title"],
    "type": str,
    "default": "Reactome Pathway Analysis Dashboard",
    "dest": "title",
    "help": "Title for the dashboard",
}

_FORMAT_CHOICES = {
    "flags": ["--format"],
    "type": str,
    "default": "png",
    "choices": ["png", "svg", "jpg", "gif"],
    "help": "Diagram image format (default: png)",
}

_HIGHLIGHT = {
    "flags": ["--highlight"],
    "type": str,
    "default": None,
    "help": "Comma-separated entities or genes to highlight on diagram",
}

_QUALITY = {
    "flags": ["--quality"],
    "type": int,
    "default": None,
    "choices": list(range(1, 11)),
    "help": "Image render quality scale (1 to 10)",
}

_SEARCH_QUERY = {
    "flags": ["--query", "-q"],
    "type": str,
    "required": True,
    "help": "Search query text",
}

_SEARCH_SPECIES = {
    "flags": ["--species-name"],
    "type": str,
    "default": None,
    "help": "Filter search by species name",
}

_SEARCH_TYPES = {
    "flags": ["--types"],
    "type": str,
    "default": None,
    "help": "Comma-separated entry types to filter search results",
}

_SEARCH_CLUSTER = {
    "flags": ["--cluster"],
    "action": "store_true",
    "default": None,
    "help": "Cluster search results",
}

_SEARCH_START = {
    "flags": ["--start"],
    "type": _non_negative_int,
    "default": None,
    "help": "Start index row for search pagination",
}

_SEARCH_ROWS = {
    "flags": ["--rows"],
    "type": _positive_int,
    "default": None,
    "help": "Number of rows to return from search",
}

# Common arg groupings
_COMMON_ANALYSIS_ARGS = [
    _OUT,
    _PAGE_SIZE,
    _PAGE,
    _SORT_BY,
    _ORDER,
    _RESOURCE,
    _P_VALUE,
    _FDR,
    _SPECIES,
    _INTERACTORS,
    _SUMMARY,
]

_INPUT_DATA_ARGS = [
    _OUT,
    _INPUT_DATA,
    _INPUT_FILE,
]

_INPUT_FILE_ARGS = [
    _OUT,
    _INPUT_FILE,
    _INPUT_DATA,
]

_URL_ARGS = [
    _OUT,
    _URL_INPUT,
    _INPUT_DATA,
]

# ==============================================================================
# Complete COMMANDS Catalog (15 Domains, 53 Commands)
# ==============================================================================

COMMANDS: list[dict[str, typing.Any]] = [
    # Domain 1: Database Information
    {
        "name": "db-name",
        "help": "Get Reactome database name",
        "path": "/database/name",
        "base": "analysis",
        "handler": "text_wrap",
        "wrap_key": "database_name",
        "args": [_OUT],
    },
    {
        "name": "db-version",
        "help": "Get Reactome database version",
        "path": "/database/version",
        "base": "analysis",
        "handler": "text_wrap",
        "wrap_key": "database_version",
        "args": [_OUT],
    },
    # Domain 2: Single Identifier Analysis
    {
        "name": "identifier",
        "help": "Analyze single identifier against Reactome pathways",
        "path": "/identifier/{id}",
        "base": "analysis",
        "handler": "json",
        "filterable": True,
        "args": [_ID] + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "identifier-projection",
        "help": "Analyze single identifier projected to other species",
        "path": "/identifier/{id}/projection",
        "base": "analysis",
        "handler": "json",
        "filterable": True,
        "args": [_ID] + _COMMON_ANALYSIS_ARGS,
    },
    # Domain 3: Batch Analysis (Enrichment)
    {
        "name": "analyze",
        "help": "Run pathway overrepresentation analysis on identifier list",
        "path": "/identifiers/",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_DATA_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "analyze-projection",
        "help": "Run pathway analysis with species projection",
        "path": "/identifiers/projection",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_DATA_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "analyze-form",
        "help": "Submit identifier dataset via multipart form-data",
        "path": "/identifiers/form",
        "method": "POST",
        "base": "analysis",
        "input_type": "multipart",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "analyze-form-projection",
        "help": "Submit multipart dataset with species projection",
        "path": "/identifiers/form/projection",
        "method": "POST",
        "base": "analysis",
        "input_type": "multipart",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "analyze-url",
        "help": "Submit identifier dataset from remote URL",
        "path": "/identifiers/url",
        "method": "POST",
        "base": "analysis",
        "input_type": "url",
        "handler": "json",
        "filterable": True,
        "args": _URL_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "analyze-url-projection",
        "help": "Submit identifier dataset from URL with projection",
        "path": "/identifiers/url/projection",
        "method": "POST",
        "base": "analysis",
        "input_type": "url",
        "handler": "json",
        "filterable": True,
        "args": _URL_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    # Domain 4: Token-Based Result Retrieval
    {
        "name": "token-result",
        "help": "Retrieve cached analysis results using token",
        "path": "/token/{token}",
        "base": "analysis",
        "handler": "json",
        "filterable": True,
        "args": [_TOKEN] + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "token-filter-species",
        "help": "Filter token results by species Taxon ID or name",
        "path": "/token/{token}/filter/species/{species_filter}",
        "base": "analysis",
        "handler": "json",
        "filterable": True,
        "args": [_TOKEN, _SPECIES_FILTER] + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "token-filter-pathways",
        "help": "Filter token results by specific pathway identifiers",
        "path": "/token/{token}/filter/pathways",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "args": [_TOKEN, _INPUT_DATA, _INPUT_FILE, _OUT, _RESOURCE],
    },
    {
        "name": "token-found-all",
        "help": "Retrieve all identifiers found across specified pathways",
        "path": "/token/{token}/found/all",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "args": [_TOKEN, _INPUT_DATA, _INPUT_FILE, _OUT, _RESOURCE],
    },
    {
        "name": "token-found-all-pathway",
        "help": "Retrieve all found identifiers for a specific pathway",
        "path": "/token/{token}/found/all/{pathway}",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _PATHWAY, _RESOURCE, _OUT],
    },
    {
        "name": "token-found-entities",
        "help": "Retrieve physical entities found in pathway",
        "path": "/token/{token}/found/entities/{pathway}",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _PATHWAY, _RESOURCE, _OUT],
    },
    {
        "name": "token-found-interactors",
        "help": "Retrieve interactors found in pathway",
        "path": "/token/{token}/found/interactors/{pathway}",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _PATHWAY, _RESOURCE, _OUT],
    },
    {
        "name": "token-not-found",
        "help": "List submitted identifiers not found in Reactome",
        "path": "/token/{token}/notFound",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _OUT],
    },
    {
        "name": "token-page",
        "help": "Get page number containing specific pathway",
        "path": "/token/{token}/page/{pathway}",
        "base": "analysis",
        "handler": "page_wrap",
        "args": [_TOKEN, _PATHWAY] + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "token-binned",
        "help": "Retrieve binned pathway distribution for token",
        "path": "/token/{token}/pathways/binned",
        "base": "analysis",
        "handler": "json",
        "param_map": [("bin_size", "binSize")],
        "args": [_TOKEN, _BIN_SIZE, _SPECIES, _RESOURCE, _OUT],
    },
    {
        "name": "token-reactions-pathway",
        "help": "Retrieve pathway reactions matching analysis token",
        "path": "/token/{token}/reactions/{pathway}",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _PATHWAY, _RESOURCE, _OUT],
    },
    {
        "name": "token-reactions-pathways",
        "help": "Retrieve reactions across multiple pathways",
        "path": "/token/{token}/reactions/pathways",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "args": [_TOKEN, _RESOURCE, _INPUT_DATA, _INPUT_FILE, _OUT],
    },
    {
        "name": "token-resources",
        "help": "List available resources for analysis token",
        "path": "/token/{token}/resources",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _OUT],
    },
    # Domain 5: Download Analysis Results
    {
        "name": "download-result",
        "help": "Download complete analysis result as JSON",
        "path": "/download/{token}/result.json",
        "base": "analysis",
        "handler": "json",
        "args": [_TOKEN, _OUT],
    },
    {
        "name": "download-result-gz",
        "help": "Download complete gzipped analysis result JSON",
        "path": "/download/{token}/result.json.gz",
        "base": "analysis",
        "handler": "binary",
        "accept": "application/gzip",
        "args": [_TOKEN, _OUT],
    },
    {
        "name": "download-found",
        "help": "Download CSV table of found entities",
        "path": "/download/{token}/entities/found/{resource}/{filename}.csv",
        "base": "analysis",
        "handler": "csv",
        "args": [_TOKEN, _RESOURCE_DEFAULT_TOTAL, _FILENAME_DEFAULT_FOUND, _OUT],
    },
    {
        "name": "download-not-found",
        "help": "Download CSV table of unmapped entities",
        "path": "/download/{token}/entities/notfound/{filename}.csv",
        "base": "analysis",
        "handler": "csv",
        "args": [_TOKEN, _FILENAME_DEFAULT_NOTFOUND, _OUT],
    },
    {
        "name": "download-pathways",
        "help": "Download CSV table of enriched pathways",
        "path": "/download/{token}/pathways/{resource}/{filename}.csv",
        "base": "analysis",
        "handler": "csv",
        "args": [_TOKEN, _RESOURCE_DEFAULT_TOTAL, _FILENAME_DEFAULT_PATHWAYS, _OUT],
    },
    # Domain 6: Identifier Mapping
    {
        "name": "mapping",
        "help": "Map external identifiers to Reactome entities",
        "path": "/mapping/",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_DATA_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "mapping-projection",
        "help": "Map external identifiers with species projection",
        "path": "/mapping/projection",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_DATA_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "mapping-form",
        "help": "Map identifiers via multipart form upload",
        "path": "/mapping/form",
        "method": "POST",
        "base": "analysis",
        "input_type": "multipart",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "mapping-form-projection",
        "help": "Map identifiers via multipart upload with projection",
        "path": "/mapping/form/projection",
        "method": "POST",
        "base": "analysis",
        "input_type": "multipart",
        "handler": "json",
        "filterable": True,
        "args": _INPUT_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "mapping-url",
        "help": "Map identifiers from remote dataset URL",
        "path": "/mapping/url",
        "method": "POST",
        "base": "analysis",
        "input_type": "url",
        "handler": "json",
        "filterable": True,
        "args": _URL_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    {
        "name": "mapping-url-projection",
        "help": "Map identifiers from URL with projection",
        "path": "/mapping/url/projection",
        "method": "POST",
        "base": "analysis",
        "input_type": "url",
        "handler": "json",
        "filterable": True,
        "args": _URL_ARGS + _COMMON_ANALYSIS_ARGS,
    },
    # Domain 7: Import JSON Results
    {
        "name": "import-json",
        "help": "Import precomputed analysis JSON payload",
        "path": "/import/",
        "method": "POST",
        "base": "analysis",
        "input_type": "json_body",
        "handler": "json",
        "accept": "application/json",
        "args": _INPUT_DATA_ARGS,
    },
    {
        "name": "import-form",
        "help": "Import analysis JSON via multipart upload",
        "path": "/import/form",
        "method": "POST",
        "base": "analysis",
        "input_type": "multipart",
        "multipart_json": True,
        "handler": "json",
        "accept": "application/json",
        "args": _INPUT_FILE_ARGS,
    },
    {
        "name": "import-url",
        "help": "Import analysis JSON from URL",
        "path": "/import/url",
        "method": "POST",
        "base": "analysis",
        "input_type": "url",
        "handler": "json",
        "accept": "application/json",
        "args": _URL_ARGS,
    },
    # Domain 8: PDF Report
    {
        "name": "report",
        "help": "Generate PDF pathway analysis summary report",
        "path": "/report/{token}/{species}/{filename}.pdf",
        "base": "analysis",
        "handler": "binary",
        "accept": "application/pdf",
        "args": [_TOKEN, _SPECIES_NAME_REPORT, _FILENAME_DEFAULT_REPORT, _OUT],
    },
    # Domain 9: Species Comparison
    {
        "name": "species-comparison",
        "help": "Compare human pathway coverage to another species",
        "path": "/species/homoSapiens/{species_id}",
        "base": "analysis",
        "handler": "json",
        "filterable": True,
        "args": [_SPECIES_ID_REQUIRED] + _COMMON_ANALYSIS_ARGS,
    },
    # Domain 10: Reaction Participants (Content Service)
    {
        "name": "participants",
        "help": "Get physical entities participating in a reaction",
        "path": "/data/participants/{id}",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    {
        "name": "participating-entities",
        "help": "Get participating physical entities in reaction",
        "path": "/data/participants/{id}/participatingPhysicalEntities",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    # Domain 11: Complex & Set Membership (Content Service)
    {
        "name": "component-of",
        "help": "Find parent complexes/sets containing physical entity",
        "path": "/data/entity/{id}/componentOf",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    # Domain 12: Pathway Hierarchy Navigation (Content Service)
    {
        "name": "event-ancestors",
        "help": "Get hierarchical ancestor path of an event/pathway",
        "path": "/data/event/{id}/ancestors",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    {
        "name": "contained-events",
        "help": "Get child events/subpathways contained in a pathway",
        "path": "/data/pathway/{id}/containedEvents",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    {
        "name": "top-pathways",
        "help": "List top-level pathways for a species",
        "path": "/data/pathways/top/{species_name}",
        "base": "content",
        "handler": "json",
        "args": [_SPECIES_NAME_DEFAULT_HUMAN, _OUT],
    },
    {
        "name": "low-pathways",
        "help": "Get lower-level pathways containing physical entity",
        "path": "/data/pathways/low/entity/{id}",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    # Domain 13: Entry Queries, Cross-References & Search (Content Service)
    {
        "name": "query",
        "help": "Query detailed Reactome database entry by ID or Stable ID",
        "path": "/data/query/{id}",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    {
        "name": "xref-mapping",
        "help": "Get cross-reference mappings for an identifier",
        "path": "/references/mapping/{id}/xrefs",
        "base": "content",
        "handler": "json",
        "args": [_ID, _OUT],
    },
    {
        "name": "xref-mapping-batch",
        "help": "Batch map cross-references for identifier list",
        "path": "/references/mapping/xrefs",
        "method": "POST",
        "base": "content",
        "input_type": "text",
        "handler": "json",
        "args": _INPUT_DATA_ARGS,
    },
    {
        "name": "search",
        "help": "Search Reactome database with text queries and filters",
        "path": "/search/query",
        "base": "content",
        "handler": "json",
        "param_map": [
            ("query", "query"),
            ("species_name", "species"),
            ("types", "types"),
            ("cluster", "cluster"),
            ("start", "Start"),
            ("rows", "rows"),
        ],
        "args": [
            _SEARCH_QUERY,
            _SEARCH_SPECIES,
            _SEARCH_TYPES,
            _SEARCH_CLUSTER,
            _SEARCH_START,
            _SEARCH_ROWS,
            _OUT,
        ],
    },
    # Domain 14: Diagram Exporters (Content Service / Diagrams)
    {
        "name": "diagram",
        "help": "Export pathway diagram image with optional highlights",
        "path": "/exporter/diagram/{id}.{format}",
        "base": "content",
        "handler": "binary",
        "param_map": [
            ("highlight", "flg"),
            ("quality", "quality"),
        ],
        "args": [
            _ID,
            _FORMAT_CHOICES,
            _HIGHLIGHT,
            _QUALITY,
            _OUT,
        ],
    },
    {
        "name": "reaction-diagram",
        "help": "Export reaction diagram image",
        "path": "/exporter/reaction/{id}.{format}",
        "base": "content",
        "handler": "binary",
        "param_map": [
            ("quality", "quality"),
        ],
        "args": [
            _ID,
            _FORMAT_CHOICES,
            _QUALITY,
            _OUT,
        ],
    },
    # Domain 15: Interactive UI Dashboard
    {
        "name": "dashboard",
        "help": "Generate interactive visual HTML dashboard with dark/light mode toggle",
        "path": "",
        "handler": "dashboard",
        "args": [
            _INPUT_JSON,
            _OUT,
            _DIAGRAM_FILE,
            _TITLE,
        ],
    },
]


def _build_parser() -> argparse.ArgumentParser:
    """Build root argument parser with all declarative subcommands."""
    parser = argparse.ArgumentParser(
        prog="reactome_analysis",
        description="Declarative CLI for Reactome Analysis and Content Services.",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    for cmd in COMMANDS:
        cmd_name = cmd["name"]
        cmd_help = cmd.get("help", "")
        sp = subparsers.add_parser(cmd_name, help=cmd_help)

        seen_flags: set[str] = set()
        for arg_spec in cmd.get("args", []):
            flags = arg_spec.get("flags")
            if flags:
                if any(f in seen_flags for f in flags):
                    continue
                for f in flags:
                    seen_flags.add(f)

                # Extract kwargs for add_argument
                kwargs = {k: v for k, v in arg_spec.items() if k != "flags"}
                sp.add_argument(*flags, **kwargs)
            elif "name" in arg_spec:
                name = arg_spec["name"]
                if name in seen_flags:
                    continue
                seen_flags.add(name)
                kwargs = {k: v for k, v in arg_spec.items() if k != "name"}
                sp.add_argument(name, **kwargs)

    return parser


def main() -> None:
    _configure_stdio()
    parser = _build_parser()
    args = parser.parse_args()

    cmd_map = {c["name"]: c for c in COMMANDS}
    selected_cmd = cmd_map.get(args.subcommand)
    if not selected_cmd:
        parser.error(f"Unknown subcommand: {args.subcommand}")

    try:
        _dispatch(selected_cmd, args)
    except Exception as err:
        print(f"Error executing command '{args.subcommand}': {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
