"""Fail if runtime code could reach the internet.

ha-fisb must make no internet connections at runtime. This check reads the runtime code (the
server package and the Home Assistant integration) and fails on:

* imports of HTTP or other network client libraries (requests, httpx, urllib.request, ...)
* direct use of client entry points such as ``aiohttp.ClientSession`` or ``urlopen``
  (the integration must use Home Assistant's shared session, pointed at the user's own server)
* string literals holding a URL whose host is not loopback

Docstrings are ignored: a URL in documentation cannot make a request. A line that genuinely
needs an exception carries a comment ``# offline-ok: <reason>``.

    python tools/check_offline.py [PATH...]
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATHS = [ROOT / "server" / "fisb_server", ROOT / "custom_components"]

FORBIDDEN_MODULES = {
    "requests",
    "httpx",
    "urllib3",
    "urllib.request",
    "http.client",
    "aiohttp.client",
    "pycurl",
    "ftplib",
    "smtplib",
    "poplib",
    "imaplib",
    "telnetlib",
    "xmlrpc.client",
    "websocket",
    "websockets.client",
    "paho",
    "grpc",
}
FORBIDDEN_NAMES = {"ClientSession", "urlopen", "urlretrieve", "create_default_context"}

URL_RE = re.compile(r"\b(?:https?|wss?|ftp)://([^/\s:'\"]+|\[[0-9a-fA-F:]+\])", re.I)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "[::1]", "::1", "host", "example.invalid"}
WAIVER = "offline-ok:"


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
        # Attribute docstrings: a bare string right after an assignment.
        body = getattr(node, "body", None)
        if isinstance(body, list):
            for stmt in body[1:]:
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                    ids.add(id(stmt.value))
    return ids


def _module_forbidden(name: str) -> bool:
    return any(name == m or name.startswith(m + ".") for m in FORBIDDEN_MODULES)


def check_source(source: str, filename: str) -> Iterator[str]:
    tree = ast.parse(source, filename)
    lines = source.splitlines()
    docstrings = _docstring_nodes(tree)

    def waived(node: ast.AST) -> bool:
        lineno = getattr(node, "lineno", 0)
        return 0 < lineno <= len(lines) and WAIVER in lines[lineno - 1]

    for node in ast.walk(tree):
        problem = None
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if _module_forbidden(a.name)]
            if bad:
                problem = f"imports network client {', '.join(bad)}"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if _module_forbidden(mod):
                problem = f"imports from network client {mod}"
            else:
                for alias in node.names:
                    if _module_forbidden(f"{mod}.{alias.name}") or alias.name in FORBIDDEN_NAMES:
                        problem = f"imports {alias.name} from {mod}"
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
            problem = f"uses .{node.attr}"
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            problem = f"uses {node.id}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            for match in URL_RE.finditer(node.value):
                if match.group(1).lower() not in LOOPBACK_HOSTS:
                    problem = f"contains external URL {match.group(0)!r}"
                    break
        if problem and not waived(node):
            yield f"{filename}:{getattr(node, 'lineno', '?')}: {problem}"


def iter_python_files(paths: list[Path]) -> Iterator[Path]:
    for path in paths:
        if path.is_file() and path.suffix == ".py":
            yield path
        elif path.is_dir():
            yield from sorted(p for p in path.rglob("*.py") if "__pycache__" not in p.parts)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    paths = [Path(a) for a in args] if args else DEFAULT_PATHS
    problems: list[str] = []
    count = 0
    for file in iter_python_files(paths):
        count += 1
        try:
            rel = file.resolve().relative_to(ROOT)
        except ValueError:
            rel = file
        problems.extend(check_source(file.read_text(encoding="utf-8"), str(rel)))
    for problem in problems:
        print(problem)
    print(f"offline check: {count} files, {len(problems)} problems", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
