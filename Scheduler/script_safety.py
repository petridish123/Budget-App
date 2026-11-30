"""Static screening for common high-risk Python operations."""

from __future__ import annotations

import ast
from pathlib import Path


MAX_SCRIPT_BYTES = 1024 * 1024
BLOCKED_MODULES = {"subprocess", "ctypes", "multiprocessing", "pty", "commands", "pickle", "marshal"}
BLOCKED_BUILTINS = {
    "eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr",
    "vars", "globals", "locals",
}
BLOCKED_INTROSPECTION = {"__dict__", "__getattribute__", "__subclasses__", "__globals__", "__code__"}
BLOCKED_QUALIFIED_CALLS = {
    "os.system", "os.popen", "os.startfile", "os.open", "os.remove", "os.unlink",
    "os.rmdir", "os.removedirs", "os.rename", "os.replace", "os.truncate",
    "os.chmod", "os.chown", "os.kill", "os.fork", "os.forkpty", "os.posix_spawn",
    "os.posix_spawnp", "os.execv", "os.execve", "os.execvp", "os.execvpe", "os.execl",
    "os.execlp", "os.execlpe", "os.spawnl", "os.spawnle", "os.spawnlp", "os.spawnlpe",
    "os.spawnv", "os.spawnve", "os.spawnvp", "os.spawnvpe", "shutil.rmtree", "shutil.move",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    "concurrent.futures.ProcessPoolExecutor", "operator.attrgetter", "importlib.import_module",
}
BLOCKED_PATH_METHODS = {
    "unlink", "rmdir", "rename", "replace", "truncate", "write_text", "write_bytes",
    "touch", "chmod", "chown",
}


def inspect_python_script(path: Path) -> list[str]:
    """Return policy violations found in a Python file using its AST."""
    try:
        if path.stat().st_size > MAX_SCRIPT_BYTES:
            return [f"script exceeds the {MAX_SCRIPT_BYTES}-byte scan limit"]
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=path.name)
    except (OSError, UnicodeError, SyntaxError) as exc:
        return [f"script could not be scanned: {exc}"]

    module_aliases: dict[str, str] = {}
    symbol_aliases: dict[str, str] = {}
    violations: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for imported in node.names:
                root = imported.name.split(".", 1)[0]
                if root in BLOCKED_MODULES:
                    violations.add(f"line {node.lineno}: import of blocked module '{root}'")
                local_name = imported.asname or root
                module_aliases[local_name] = imported.name if imported.asname else root
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".", 1)[0]
            if root in BLOCKED_MODULES:
                violations.add(f"line {node.lineno}: import of blocked module '{root}'")
            for imported in node.names:
                local_name = imported.asname or imported.name
                symbol_aliases[local_name] = f"{module}.{imported.name}".strip(".")

    def dotted_name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return symbol_aliases.get(node.id, module_aliases.get(node.id, node.id))
        if isinstance(node, ast.Attribute):
            base = dotted_name(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    path_variables: set[str] = set()

    def is_path_expression(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in path_variables
        if isinstance(node, ast.Call):
            return dotted_name(node.func) in {"pathlib.Path", "pathlib.PurePath"}
        if isinstance(node, ast.Attribute):
            return node.attr in {"parent", "resolve", "absolute", "with_name", "with_suffix", "joinpath"} and is_path_expression(node.value)
        return False

    # Track common pathlib variables to avoid flagging unrelated string/list methods.
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = node.value
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if value is not None and is_path_expression(value):
                    for target in targets:
                        if isinstance(target, ast.Name) and target.id not in path_variables:
                            path_variables.add(target.id)
                            changed = True

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            violations.add(f"line {node.lineno}: direct access to __builtins__ is blocked")

        if isinstance(node, ast.Attribute):
            qualified = dotted_name(node)
            if qualified in BLOCKED_QUALIFIED_CALLS:
                violations.add(f"line {node.lineno}: access to blocked operation '{qualified}'")
            if node.attr in BLOCKED_INTROSPECTION:
                violations.add(f"line {node.lineno}: dynamic introspection attribute '{node.attr}' is blocked")
            elif node.attr in BLOCKED_PATH_METHODS and (
                is_path_expression(node.value) or (qualified or "").startswith("pathlib.Path.")
            ):
                violations.add(f"line {node.lineno}: filesystem operation '.{node.attr}()' is blocked")

        if not isinstance(node, ast.Call):
            continue
        called = dotted_name(node.func)
        final_name = called.rsplit(".", 1)[-1] if called else ""
        if final_name in BLOCKED_BUILTINS:
            violations.add(f"line {node.lineno}: dynamic code or attribute operation '{final_name}()' is blocked")
        if called in BLOCKED_QUALIFIED_CALLS:
            violations.add(f"line {node.lineno}: call to blocked operation '{called}()'")
        if final_name == "open":
            path_open = isinstance(node.func, ast.Attribute) and (
                is_path_expression(node.func.value) or (called or "").startswith("pathlib.Path.")
            )
            mode_index = 0 if path_open else 1
            mode_node = node.args[mode_index] if len(node.args) > mode_index else None
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode_node = keyword.value
            try:
                mode = ast.literal_eval(mode_node) if mode_node is not None else "r"
            except (ValueError, TypeError):
                mode = None
            if not isinstance(mode, str) or any(flag in mode for flag in "wax+"):
                violations.add(f"line {node.lineno}: file open mode may write or alter a file")

    return sorted(violations)
