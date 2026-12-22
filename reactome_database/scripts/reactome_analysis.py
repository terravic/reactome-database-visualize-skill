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
import contextlib
import datetime
import json
import math
import os
import pathlib
import re
import secrets
import string
import sys
import tempfile
import typing
import urllib.parse

try:
    import polite_http
except ImportError:
    polite_http = None  # type: ignore[assignment]

try:
    from dashboard_template import DEFAULT_DASHBOARD_TITLE, generate_dashboard_html, read_regular_file_bytes
except ImportError:
    script_dir = pathlib.Path(__file__).resolve().parent
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    from dashboard_template import DEFAULT_DASHBOARD_TITLE, generate_dashboard_html, read_regular_file_bytes


class _ArgSpecRequired(typing.TypedDict):
    flags: list[str]
    help: str


class _ArgSpec(_ArgSpecRequired, total=False):
    type: typing.Callable[[str], typing.Any]
    required: bool
    dest: str
    default: typing.Any
    choices: list[typing.Any]
    action: str


class _CommandSpecRequired(typing.TypedDict):
    name: str
    help: str
    path: str
    handler: typing.Literal["json", "text_wrap", "page_wrap", "csv", "binary", "dashboard"]
    args: list[_ArgSpec]


class _CommandSpec(_CommandSpecRequired, total=False):
    base: typing.Literal["analysis", "content"]
    method: typing.Literal["GET", "POST"]
    input_type: typing.Literal["text", "multipart", "multipart_json", "url", "json_body"]
    accept: str
    wrap_key: str
    filterable: bool
    param_map: list[tuple[str, str]]


ANALYSIS_BASE_URL = "https://reactome.org/AnalysisService/"
CONTENT_BASE_URL = "https://reactome.org/ContentService/"
_BASE_URLS = {
    "analysis": ANALYSIS_BASE_URL,
    "content": CONTENT_BASE_URL,
}
_COMMON_PARAM_MAP = (
    ("sort_by", "sortBy"),
    ("order", "order"),
    ("resource", "resource"),
    ("p_value", "pValue"),
    ("species", "species"),
    ("interactors", "interactors"),
)
DEFAULT_SPECIES = "Homo sapiens"
_DEFAULT_QPS = 1.0
_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_RETRIES = 3
_DEFAULT_USER_AGENT = "reactome-database-visualize-skill/1.0"
_DEFAULT_PAGE_SIZE = 20
_DEFAULT_PAGE = 1
LARGE_FILE_THRESHOLD = 100_000
EULA_LICENSE_FILE = ".licenses/reactome_database_LICENSE.txt"
_FILENAME_SANITIZE = str.maketrans({"\r": "", "\n": "", '"': "_", "\\": "_"})
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_ASCII_INT_RE = re.compile(r"^-?[0-9]+$")
_PATH_FORMATTER = string.Formatter()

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
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        for options in ({"encoding": "utf-8", "errors": "replace"}, {"errors": "replace"}):
            try:
                reconfigure(**options)
                break
            except (OSError, ValueError):
                continue


def _write_bytes_atomic(dest: pathlib.Path, data: bytes) -> None:
    """Atomically write raw bytes to dest without newline translation."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    replaced = False
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_path = tmp.name
            tmp.write(data)
        try:
            os.replace(tmp_path, dest)
        except PermissionError as err:
            # Windows raises PermissionError instead of IsADirectoryError when replacing a directory.
            if dest.is_dir():
                raise IsADirectoryError(str(dest)) from err
            raise
        replaced = True
    finally:
        if not replaced and tmp_path:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def _license_fallback_path() -> pathlib.Path | None:
    cache_base = os.environ.get("XDG_CACHE_HOME", "").strip()
    if cache_base:
        root = pathlib.Path(cache_base).expanduser()
    else:
        try:
            root = pathlib.Path.home() / ".cache"
        except RuntimeError:
            return None
    return root / "reactome-database-visualize-skill" / "reactome_database_LICENSE.txt"


def _is_existing_file(path: pathlib.Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _check_and_record_license() -> None:
    """Verify licensing agreement file exists or display notice and record it."""
    cwd_license = pathlib.Path.cwd() / EULA_LICENSE_FILE
    fallback_license = _license_fallback_path()
    candidates = [cwd_license] + ([fallback_license] if fallback_license is not None else [])
    if any(_is_existing_file(candidate) for candidate in candidates):
        return

    print(EULA_NOTICE, file=sys.stderr)
    payload_bytes = (
        f"{EULA_NOTICE}\n\n"
        f"Terms acknowledged at: {datetime.datetime.now(datetime.timezone.utc).isoformat()}\n"
    ).encode("utf-8")
    last_err: OSError | None = None
    for candidate in candidates:
        try:
            _write_bytes_atomic(candidate, payload_bytes)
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


def _validate_unit_float(value: typing.Any, message: str) -> float:
    num = _finite_float(value)
    if num is None or not (0.0 <= num <= 1.0):
        raise ValueError(message)
    return num


def _pathway_meets_thresholds(pathway: typing.Any, checks: list[tuple[str, float]]) -> bool:
    if not isinstance(pathway, dict):
        return False
    entities = pathway.get("entities")
    if not isinstance(entities, dict):
        return False
    for key, limit in checks:
        val = _finite_float(entities.get(key))
        if val is None or val > limit:
            return False
    return True


def _filter_pathways(
    data: typing.Any,
    fdr: float | None = None,
    p_value: float | None = None,
) -> typing.Any:
    """Filter pathway results by FDR and/or p-value thresholds."""
    checks = [
        (key, _validate_unit_float(limit, f"{flag} must be a finite number between 0.0 and 1.0, got {limit!r}."))
        for flag, key, limit in (("--fdr", "fdr", fdr), ("--p-value", "pValue", p_value))
        if limit is not None
    ]
    if not checks:
        return data
    if not isinstance(data, dict) or not isinstance(data.get("pathways"), list):
        return data

    return {**data, "pathways": [p for p in data["pathways"] if _pathway_meets_thresholds(p, checks)]}


def _summarize_result(data: typing.Any, max_items: int = 10) -> typing.Any:
    """Truncate lists/pathways in result data for compact viewing."""
    if isinstance(data, list):
        return data[:max_items] if len(data) > max_items else data
    if not isinstance(data, dict):
        return data
    out = dict(data)
    truncated = False
    for key in ("pathways", "identifiers", "results"):
        items = data.get(key)
        if isinstance(items, list) and len(items) > max_items:
            out[key] = items[:max_items]
            truncated = True
    if truncated:
        out["_truncated"] = True
        return out
    return data


def _resolve_output_path(output_path: str) -> pathlib.Path:
    """Validate and expand target output file path."""
    raw = "" if output_path is None else str(output_path)
    if not raw.strip():
        raise ValueError("--output path must not be empty or whitespace-only.")
    if raw.endswith(("/", "\\")):
        raise ValueError(f"--output path is a directory: {output_path}")
    dest = pathlib.Path(raw).expanduser()
    if dest.is_dir():
        raise ValueError(f"--output path is a directory: {output_path}")
    return dest


def _write_output(content: bytes | str, dest: pathlib.Path) -> None:
    """Write data atomically to destination output file and warn if file is large."""
    data_bytes = content if isinstance(content, bytes) else content.encode("utf-8")
    try:
        _write_bytes_atomic(dest, data_bytes)
    except IsADirectoryError as err:
        raise ValueError(f"--output path is a directory: {dest}") from err
    if len(data_bytes) > LARGE_FILE_THRESHOLD:
        print(
            "WARNING: Large output file. Do NOT read the full file into context. "
            "Use 'jq' or a script to extract relevant fields.",
            file=sys.stdout,
        )


def _read_utf8_file(raw_path: str | None, flag: str) -> str:
    """Open and read a regular UTF-8 (optional BOM) file without TOCTOU pre-checks."""
    cleaned = "" if raw_path is None else str(raw_path).strip()
    if not cleaned:
        raise ValueError(f"{flag} path must not be empty.")
    path = pathlib.Path(cleaned).expanduser()
    raw_bytes = read_regular_file_bytes(path, f"{flag} not found or is not a regular file: {raw_path}")
    try:
        return raw_bytes.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as err:
        raise ValueError(f"{flag} is not valid UTF-8 ({raw_path}): {err}") from err


def _reject_json_constant(token: str) -> typing.NoReturn:
    raise ValueError(f"Non-standard JSON constant not allowed: {token}")


def _parse_json_input(text: str, cmd_name: str) -> typing.Any:
    try:
        return json.loads(text, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as err:
        raise ValueError(f"Invalid JSON input for '{cmd_name}': {err}") from err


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
        raw = _read_utf8_file(file_arg, "--file").strip()
        if not raw:
            raise ValueError(f"--file is empty: {file_arg}")
        return raw
    raise ValueError("Input required: provide either --data or --file.")


def _build_multipart_payload(
    text_content: str,
    filename: str,
    content_type: str,
    default_filename: str = "identifiers.txt",
) -> tuple[bytes, dict[str, str]]:
    """Construct multipart/form-data payload with a unique boundary."""
    boundary = f"----ReactomeBoundary{secrets.token_hex(16)}"
    safe_filename = _CONTROL_CHAR_RE.sub("", filename.translate(_FILENAME_SANITIZE)).strip() or default_filename
    preamble = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{safe_filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8")
    epilogue = f"\r\n--{boundary}--\r\n".encode("utf-8")
    body = b"".join((preamble, text_content.encode("utf-8"), epilogue))
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    return body, headers


def _build_query_params(cmd_spec: _CommandSpec, args: argparse.Namespace) -> dict[str, str]:
    """Map parsed CLI arguments to API query parameters."""
    params: dict[str, str] = {}
    path_template = cmd_spec.get("path", "")

    page_size = getattr(args, "page_size", None)
    page_num = getattr(args, "page", None)
    if page_size is not None or page_num is not None:
        params["pageSize"] = str(page_size if page_size is not None else _DEFAULT_PAGE_SIZE)
        params["page"] = str(page_num if page_num is not None else _DEFAULT_PAGE)

    for flag_attr, query_key in (*_COMMON_PARAM_MAP, *cmd_spec.get("param_map", ())):
        # Omit arguments already interpolated into the route path (e.g. report/download commands).
        if f"{{{flag_attr}}}" in path_template:
            continue
        val = getattr(args, flag_attr, None)
        if val is None:
            continue
        if flag_attr == "query" and not str(val).strip():
            raise ValueError("--query must not be empty or whitespace-only.")
        params[query_key] = str(val).lower() if isinstance(val, bool) else str(val)

    return params


def _resolve_url_path(cmd_spec: _CommandSpec, args: argparse.Namespace) -> str:
    """Format path templates with validated, percent-encoded arguments."""
    path_template: str = cmd_spec["path"]
    fmt_kwargs: dict[str, str] = {}
    for _, key, _, _ in _PATH_FORMATTER.parse(path_template):
        if key is None or key in fmt_kwargs:
            continue
        val = getattr(args, key, None)
        val_str = str(val).strip() if val is not None else ""
        if not val_str:
            raise ValueError(f"Path parameter '--{key.replace('_', '-')}' must not be empty.")
        segments = val_str.replace("\\", "/").split("/")
        if any(seg in (".", "..") for seg in segments):
            raise ValueError(
                f"Invalid path parameter '--{key.replace('_', '-')}': dot segments are not allowed ({val!r})."
            )
        fmt_kwargs[key] = urllib.parse.quote(val_str, safe="")

    return path_template.format(**fmt_kwargs).lstrip("/")


def _run_dashboard(args: argparse.Namespace, dest: pathlib.Path) -> None:
    analysis_json = _parse_json_input(_read_utf8_file(args.input, "--input"), "dashboard")
    html_content = generate_dashboard_html(
        analysis_json,
        diagram_path=args.diagram,
        title=args.title,
    )
    _write_output(html_content, dest)


class _RequestBody(typing.NamedTuple):
    data: bytes | None = None
    json_body: typing.Any = None
    headers: dict[str, str] | None = None


def _read_url_input(args: argparse.Namespace) -> str:
    """Validate and return an http(s) URL from mutually exclusive --url or --data."""
    url_arg = getattr(args, "url", None)
    data_arg = getattr(args, "data", None)
    if url_arg is not None and data_arg is not None:
        raise ValueError("Specify only one of --url or --data, not both.")
    raw_url = url_arg if url_arg is not None else data_arg
    if raw_url is None:
        raise ValueError("Input required: provide --url with an http:// or https:// URL.")
    url_str = str(raw_url).strip()
    if not url_str or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url_str):
        raise ValueError(f"Invalid URL (must not contain whitespace or control characters): {raw_url!r}")
    try:
        parsed_url = urllib.parse.urlparse(url_str)
        _ = parsed_url.port
    except ValueError as err:
        raise ValueError(f"Invalid URL: {raw_url!r} ({err})") from err
    if parsed_url.scheme not in ("http", "https") or not parsed_url.hostname:
        raise ValueError(f"Invalid URL (must start with http:// or https://): {raw_url!r}")
    return url_str


def _parse_json_object_input(text: str, cmd_name: str) -> dict[str, typing.Any]:
    parsed = _parse_json_input(text, cmd_name)
    if not isinstance(parsed, dict):
        raise ValueError(
            f"Invalid JSON input for '{cmd_name}': expected a JSON object, got {type(parsed).__name__}."
        )
    return parsed


def _build_multipart_body(
    args: argparse.Namespace,
    text_content: str,
    *,
    default_filename: str,
    content_type: str,
) -> _RequestBody:
    file_arg = getattr(args, "file", None)
    cleaned_file = str(file_arg).strip() if file_arg else ""
    filename = pathlib.Path(cleaned_file).name if cleaned_file else default_filename
    body, form_headers = _build_multipart_payload(text_content, filename, content_type, default_filename)
    return _RequestBody(data=body, headers=form_headers)


def _build_request_body(cmd_spec: _CommandSpec, args: argparse.Namespace) -> _RequestBody:
    input_type = cmd_spec.get("input_type")
    if input_type is None:
        return _RequestBody()
    if input_type == "text":
        text_content = _read_input_text(args, normalize_commas=True)
        return _RequestBody(data=text_content.encode("utf-8"), headers={"Content-Type": "text/plain"})
    if input_type == "multipart":
        text_content = _read_input_text(args, normalize_commas=True)
        return _build_multipart_body(
            args, text_content, default_filename="identifiers.txt", content_type="text/plain"
        )
    if input_type == "multipart_json":
        text_content = _read_input_text(args, normalize_commas=False)
        _parse_json_object_input(text_content, cmd_spec["name"])
        return _build_multipart_body(
            args, text_content, default_filename="analysis.json", content_type="application/json"
        )
    if input_type == "url":
        return _RequestBody(data=_read_url_input(args).encode("utf-8"), headers={"Content-Type": "text/plain"})
    if input_type == "json_body":
        text_content = _read_input_text(args, normalize_commas=False)
        return _RequestBody(json_body=_parse_json_object_input(text_content, cmd_spec["name"]))
    raise ValueError(f"Unknown input_type {input_type!r} for command '{cmd_spec['name']}'.")


def _build_json_payload(
    handler: str,
    cmd_spec: _CommandSpec,
    args: argparse.Namespace,
    path: str,
    resp: typing.Any,
) -> typing.Any:
    if handler == "text_wrap":
        return {cmd_spec.get("wrap_key", "result"): resp.text.strip()}
    if handler == "page_wrap":
        raw_text = resp.text.strip()
        return {"page": int(raw_text) if _ASCII_INT_RE.match(raw_text) else raw_text}
    if handler == "json":
        try:
            payload = resp.json()
        except ValueError as err:
            snippet = (getattr(resp, "text", "") or "")[:120]
            raise ValueError(
                f"Expected JSON response from '{path}', got non-JSON body ({err}): {snippet!r}"
            ) from err
        if cmd_spec.get("filterable", False):
            payload = _filter_pathways(
                payload,
                fdr=getattr(args, "fdr", None),
                p_value=getattr(args, "p_value", None),
            )
        if getattr(args, "summary", False):
            return _summarize_result(payload)
        return payload
    raise ValueError(f"Unknown handler {handler!r} for command '{cmd_spec['name']}'.")


def _write_response(
    cmd_spec: _CommandSpec,
    args: argparse.Namespace,
    path: str,
    resp: typing.Any,
    dest: pathlib.Path,
) -> None:
    handler = cmd_spec.get("handler", "json")
    if handler == "binary":
        _write_output(resp.data, dest)
        return
    if handler == "csv":
        _write_output(resp.text, dest)
        return
    payload = _build_json_payload(handler, cmd_spec, args, path, resp)
    _write_output(json.dumps(payload, indent=2), dest)


def _resolve_user_agent() -> str:
    raw = os.environ.get("POLITE_HTTP_USER_AGENT")
    if raw is None or raw == "":
        return _DEFAULT_USER_AGENT
    ua = raw.strip()
    if not ua or _CONTROL_CHAR_RE.search(ua):
        raise ValueError("POLITE_HTTP_USER_AGENT must be a non-empty string without control characters.")
    return ua


def _dispatch(cmd_spec: _CommandSpec, args: argparse.Namespace) -> None:
    """Dynamic dispatcher executing HTTP request or local tool based on command specification."""
    dest = _resolve_output_path(args.output)
    if cmd_spec.get("handler", "json") == "dashboard":
        _run_dashboard(args, dest)
        return

    path = _resolve_url_path(cmd_spec, args)
    query_params = _build_query_params(cmd_spec, args)
    if query_params:
        path = f"{path}?{urllib.parse.urlencode(query_params)}"

    headers: dict[str, str] = {}
    accept = cmd_spec.get("accept")
    if accept:
        headers["Accept"] = accept
    req_body = _build_request_body(cmd_spec, args)
    if req_body.headers:
        headers.update(req_body.headers)
    user_agent = _resolve_user_agent()

    # Record license acknowledgement only after input validation and never for offline dashboard runs.
    _check_and_record_license()

    if polite_http is None:
        raise RuntimeError("polite-http is required for Reactome API requests.")

    base = cmd_spec.get("base", "analysis")
    if base not in _BASE_URLS:
        raise ValueError(f"Unknown base service {base!r} for command '{cmd_spec['name']}'.")

    client = polite_http.HttpClient(
        base_url=_BASE_URLS[base],
        qps=_DEFAULT_QPS,
        user_agent=user_agent,
        timeout=_DEFAULT_TIMEOUT,
        max_retries=_DEFAULT_MAX_RETRIES,
    )
    try:
        resp = client.fetch(
            path,
            method=cmd_spec.get("method", "GET").upper(),
            headers=headers or None,
            data=req_body.data,
            json_body=req_body.json_body,
        )
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
    _write_response(cmd_spec, args, path, resp, dest)


# ==============================================================================
# CLI Argument Validators & Definitions
# ==============================================================================


def _unit_float(value: str) -> float:
    try:
        return _validate_unit_float(value, f"Expected a finite number between 0.0 and 1.0, got {value!r}.")
    except ValueError as err:
        raise argparse.ArgumentTypeError(str(err)) from err


def _int_min(minimum: int, label: str) -> typing.Callable[[str], int]:
    def _parse(value: str) -> int:
        try:
            parsed = int(value)
        except ValueError as err:
            raise argparse.ArgumentTypeError(f"Expected a {label} integer, got {value!r}.") from err
        if parsed < minimum:
            raise argparse.ArgumentTypeError(f"Expected an integer >= {minimum}, got {value!r}.")
        return parsed

    return _parse


_positive_int = _int_min(1, "positive")
_non_negative_int = _int_min(0, "non-negative")

_OUT: _ArgSpec = {
    "flags": ["--output", "-o"],
    "type": str,
    "required": True,
    "dest": "output",
    "help": "Target output file path to write results",
}

_ID: _ArgSpec = {
    "flags": ["--id"],
    "type": str,
    "required": True,
    "help": "Identifier or Stable ID (e.g. TP53, R-HSA-69278)",
}

_TOKEN: _ArgSpec = {
    "flags": ["--token"],
    "type": str,
    "required": True,
    "help": "Analysis session token (returned from analysis summary)",
}

_PATHWAY: _ArgSpec = {
    "flags": ["--pathway"],
    "type": str,
    "required": True,
    "help": "Pathway Stable ID (e.g. R-HSA-69278)",
}

_RESOURCE: _ArgSpec = {
    "flags": ["--resource"],
    "type": str,
    "default": None,
    "help": "Resource filter (e.g. TOTAL, UNIPROT, ENSEMBL, CHEBI)",
}

_RESOURCE_DEFAULT_TOTAL: _ArgSpec = {
    "flags": ["--resource"],
    "type": str,
    "default": "TOTAL",
    "help": "Resource name (default: TOTAL)",
}

def _filename_arg(default: str, prefix: str = "Output") -> _ArgSpec:
    return {
        "flags": ["--filename"],
        "type": str,
        "default": default,
        "help": f"{prefix} filename base (default: {default})",
    }


_SPECIES_FILTER: _ArgSpec = {
    "flags": ["--species-filter"],
    "type": str,
    "required": True,
    "help": "Species Taxon ID or name to filter by",
}

_SPECIES_ID_REQUIRED: _ArgSpec = {
    "flags": ["--species-id"],
    "type": str,
    "required": True,
    "help": "Target species Taxon ID for comparison (e.g. 4932 for Yeast)",
}

_SPECIES_NAME_DEFAULT_HUMAN: _ArgSpec = {
    "flags": ["--species-name"],
    "type": str,
    "default": DEFAULT_SPECIES,
    "help": f"Species name (default: '{DEFAULT_SPECIES}')",
}

_SPECIES_DEFAULT_HUMAN: _ArgSpec = {
    "flags": ["--species"],
    "type": str,
    "default": DEFAULT_SPECIES,
    "help": f"Species name (default: '{DEFAULT_SPECIES}')",
}

_SPECIES: _ArgSpec = {
    "flags": ["--species"],
    "type": str,
    "default": None,
    "help": "Species filter (e.g. 9606 or 'Homo sapiens')",
}

_PAGE_SIZE: _ArgSpec = {
    "flags": ["--page-size", "--limit"],
    "type": _positive_int,
    "default": None,
    "dest": "page_size",
    "help": "Number of results per page (alias: --limit)",
}

_PAGE: _ArgSpec = {
    "flags": ["--page", "--offset"],
    "type": _positive_int,
    "default": None,
    "dest": "page",
    "help": "1-based page number (alias: --offset)",
}

_SORT_BY: _ArgSpec = {
    "flags": ["--sort-by"],
    "type": str,
    "default": None,
    "choices": ["ENTITIES_PVALUE", "ENTITIES_FDR", "NAME", "ENTITIES_RATIO"],
    "help": "Sort criteria for pathway results",
}

_ORDER: _ArgSpec = {
    "flags": ["--order"],
    "type": str,
    "default": None,
    "choices": ["ASC", "DESC"],
    "help": "Sort order (ASC or DESC)",
}

_P_VALUE: _ArgSpec = {
    "flags": ["--p-value"],
    "type": _unit_float,
    "default": None,
    "help": "P-value threshold filter (0.0 to 1.0)",
}

_FDR: _ArgSpec = {
    "flags": ["--fdr"],
    "type": _unit_float,
    "default": None,
    "help": "False Discovery Rate (FDR) threshold filter (0.0 to 1.0)",
}

_INTERACTORS: _ArgSpec = {
    "flags": ["--interactors"],
    "action": "store_true",
    "default": None,
    "help": "Include interactors in analysis",
}

_SUMMARY: _ArgSpec = {
    "flags": ["--summary"],
    "action": "store_true",
    "default": False,
    "help": "Truncate result lists for concise display",
}

_BIN_SIZE: _ArgSpec = {
    "flags": ["--bin-size"],
    "type": _positive_int,
    "default": 10,
    "help": "Bin size for binned pathway distribution (default: 10)",
}

_INPUT_DATA: _ArgSpec = {
    "flags": ["--data", "-d"],
    "type": str,
    "default": None,
    "help": "Inline input identifiers (comma or newline separated)",
}

_INPUT_FILE: _ArgSpec = {
    "flags": ["--file", "-f"],
    "type": str,
    "default": None,
    "help": "Path to file containing input identifiers or dataset",
}

_URL_INPUT: _ArgSpec = {
    "flags": ["--url", "-u"],
    "type": str,
    "default": None,
    "help": "URL pointing to identifier dataset",
}

_INPUT_JSON: _ArgSpec = {
    "flags": ["--input", "-i"],
    "type": str,
    "required": True,
    "dest": "input",
    "help": "Path to Reactome analysis JSON result file",
}

_DIAGRAM_FILE: _ArgSpec = {
    "flags": ["--diagram"],
    "type": str,
    "default": None,
    "dest": "diagram",
    "help": "Optional path to exported pathway diagram image (PNG/SVG/JPG/GIF)",
}

_TITLE: _ArgSpec = {
    "flags": ["--title"],
    "type": str,
    "default": DEFAULT_DASHBOARD_TITLE,
    "dest": "title",
    "help": "Title for the dashboard",
}

_FORMAT_CHOICES: _ArgSpec = {
    "flags": ["--format"],
    "type": str,
    "default": "png",
    "choices": ["png", "svg", "jpg", "gif"],
    "help": "Diagram image format (default: png)",
}

_HIGHLIGHT: _ArgSpec = {
    "flags": ["--highlight"],
    "type": str,
    "default": None,
    "help": "Comma-separated entities or genes to highlight on diagram",
}

_QUALITY: _ArgSpec = {
    "flags": ["--quality"],
    "type": int,
    "default": None,
    "choices": list(range(1, 11)),
    "help": "Image render quality scale (1 to 10)",
}

_SEARCH_QUERY: _ArgSpec = {
    "flags": ["--query", "-q"],
    "type": str,
    "required": True,
    "help": "Search query text",
}

_SEARCH_SPECIES: _ArgSpec = {
    "flags": ["--species-name"],
    "type": str,
    "default": None,
    "help": "Filter search by species name",
}

_SEARCH_TYPES: _ArgSpec = {
    "flags": ["--types"],
    "type": str,
    "default": None,
    "help": "Comma-separated entry types to filter search results",
}

_SEARCH_CLUSTER: _ArgSpec = {
    "flags": ["--cluster"],
    "action": "store_true",
    "default": None,
    "help": "Cluster search results",
}

_SEARCH_START: _ArgSpec = {
    "flags": ["--start"],
    "type": _non_negative_int,
    "default": None,
    "help": "Start index row for search pagination",
}

_SEARCH_ROWS: _ArgSpec = {
    "flags": ["--rows"],
    "type": _positive_int,
    "default": None,
    "help": "Number of rows to return from search",
}

# Common arg groupings
_COMMON_ANALYSIS_ARGS: list[_ArgSpec] = [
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

_DATA_OR_FILE_ARGS: list[_ArgSpec] = [
    _INPUT_DATA,
    _INPUT_FILE,
]

_URL_ARGS: list[_ArgSpec] = [
    _URL_INPUT,
    _INPUT_DATA,
]

# ==============================================================================
# Complete COMMANDS Catalog
# ==============================================================================

COMMANDS: list[_CommandSpec] = [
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": [_TOKEN, *_DATA_OR_FILE_ARGS, _OUT, _RESOURCE],
    },
    {
        "name": "token-found-all",
        "help": "Retrieve all identifiers found across specified pathways",
        "path": "/token/{token}/found/all",
        "method": "POST",
        "base": "analysis",
        "input_type": "text",
        "handler": "json",
        "args": [_TOKEN, *_DATA_OR_FILE_ARGS, _OUT, _RESOURCE],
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
        "args": [_TOKEN, _RESOURCE, *_DATA_OR_FILE_ARGS, _OUT],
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
        "args": [_TOKEN, _RESOURCE_DEFAULT_TOTAL, _filename_arg("found"), _OUT],
    },
    {
        "name": "download-not-found",
        "help": "Download CSV table of unmapped entities",
        "path": "/download/{token}/entities/notfound/{filename}.csv",
        "base": "analysis",
        "handler": "csv",
        "args": [_TOKEN, _filename_arg("notfound"), _OUT],
    },
    {
        "name": "download-pathways",
        "help": "Download CSV table of enriched pathways",
        "path": "/download/{token}/pathways/{resource}/{filename}.csv",
        "base": "analysis",
        "handler": "csv",
        "args": [_TOKEN, _RESOURCE_DEFAULT_TOTAL, _filename_arg("pathways"), _OUT],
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + _COMMON_ANALYSIS_ARGS,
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
        "args": _DATA_OR_FILE_ARGS + [_OUT],
    },
    {
        "name": "import-form",
        "help": "Import analysis JSON via multipart upload",
        "path": "/import/form",
        "method": "POST",
        "base": "analysis",
        "input_type": "multipart_json",
        "handler": "json",
        "accept": "application/json",
        "args": _DATA_OR_FILE_ARGS + [_OUT],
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
        "args": _URL_ARGS + [_OUT],
    },
    # Domain 8: PDF Report
    {
        "name": "report",
        "help": "Generate PDF pathway analysis summary report",
        "path": "/report/{token}/{species}/{filename}.pdf",
        "base": "analysis",
        "handler": "binary",
        "accept": "application/pdf",
        "args": [_TOKEN, _SPECIES_DEFAULT_HUMAN, _filename_arg("report", prefix="Report"), _OUT],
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
        "args": _DATA_OR_FILE_ARGS + [_OUT],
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
        "help": "Generate interactive visual HTML dashboard with light/dark/system theme selector",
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

_COMMAND_MAP: dict[str, _CommandSpec] = {c["name"]: c for c in COMMANDS}


def _build_parser(subcommand: str | None = None) -> argparse.ArgumentParser:
    """Build root argument parser; register only `subcommand` when known for fast CLI startup."""
    parser = argparse.ArgumentParser(
        prog="reactome_analysis",
        description="Declarative CLI for Reactome Analysis and Content Services.",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    selected = _COMMAND_MAP.get(subcommand) if subcommand is not None else None
    commands: typing.Sequence[_CommandSpec] = (selected,) if selected is not None else COMMANDS
    for cmd in commands:
        sp = subparsers.add_parser(cmd["name"], help=cmd.get("help", ""))
        for arg_spec in cmd.get("args", []):
            flags = arg_spec["flags"]
            kwargs: dict[str, typing.Any] = {k: v for k, v in arg_spec.items() if k != "flags"}
            sp.add_argument(*flags, **kwargs)

    return parser


def main() -> None:
    _configure_stdio()
    fast_cmd = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in _COMMAND_MAP else None
    parser = _build_parser(fast_cmd)
    args = parser.parse_args()

    selected_cmd = _COMMAND_MAP[args.subcommand]

    try:
        _dispatch(selected_cmd, args)
    except Exception as err:
        print(f"Error executing command '{args.subcommand}': {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
