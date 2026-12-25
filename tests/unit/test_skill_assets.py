"""结构门禁：SKILL 资产的 END、namespace 清理与 procedure 文档。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
ASSETS = ROOT / "src" / "skill_connect" / "assets" / "skill"
SRC = ASSETS / "src"


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _strip_comment(line: str) -> str:
    quoted = False
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            quoted = not quoted
            continue
        if char == ";" and not quoted:
            return line[:index]
    return line


def _matching_paren(text: str, start: int) -> int:
    depth = 0
    quoted = False
    escaped = False
    index = start
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == ";":
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def _forms(text: str, keyword: str):
    index = 0
    while True:
        found = text.find(keyword, index)
        if found < 0:
            return
        before = text[found - 1] if found else ""
        after = text[found + len(keyword) : found + len(keyword) + 1]
        if (before.isalnum() or before == "_") or after not in {" ", "\t", "\n", "("}:
            index = found + len(keyword)
            continue
        open_paren = text.find("(", found + len(keyword))
        if open_paren < 0:
            return
        close = _matching_paren(text, open_paren)
        if close < 0:
            return
        yield found, text[found : close + 1], text[open_paren + 1 : close]
        index = close + 1


def _split_args(body: str) -> list[str]:
    args: list[str] = []
    start = 0
    depth = 0
    quoted = False
    escaped = False
    index = 0
    while index < len(body):
        char = body[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == ";":
            newline = body.find("\n", index)
            index = len(body) if newline < 0 else newline
        elif not quoted and char == "(":
            depth += 1
        elif not quoted and char == ")":
            depth -= 1
        elif not quoted and depth == 0 and char.isspace():
            piece = body[start:index].strip()
            if piece:
                args.append(piece)
            start = index + 1
        index += 1
    piece = body[start:].strip()
    if piece:
        args.append(piece)
    return args


def _cleanup_forms(text: str) -> list[str]:
    result = []
    for _, _form, body in _forms(text, "unwindProtect"):
        args = _split_args(body)
        if len(args) >= 2:
            result.append(args[-1])
    return result


def _has_use(text: str) -> bool:
    return any(
        "useNamespace" in form and '"ycSkillConnect"' in form
        for _, form, _ in _forms(text, "useNamespace")
    )


def _has_cleanup(text: str) -> bool:
    return any(
        "unuseNamespace" in form and '"ycSkillConnect"' in form for form in _cleanup_forms(text)
    )


def _ns_symbols(text: str) -> set[str]:
    return set(
        re.findall(
            r"(?m)^ {8}([A-Za-z_][A-Za-z0-9_]*)\s*(?:;.*)?$",
            text,
        )
    )


def _procedure_name(form: str) -> str | None:
    match = re.match(r"procedure\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)", form)
    return match.group(1) if match else None


def _procedure_formals(form: str) -> tuple[list[str], bool, int]:
    name = _procedure_name(form)
    if name is None:
        return [], False, -1
    start = form.find(name) + len(name)
    open_paren = form.find("(", start)
    if open_paren < 0:
        return [], False, -1
    close = _matching_paren(form, open_paren)
    if close < 0:
        return [], False, -1
    raw = form[open_paren + 1 : close]
    args = _split_args(raw)
    has_argstring = bool(args and args[-1].startswith('"'))
    if has_argstring:
        args = args[:-1]
    return args, has_argstring, close


def _check_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip()]
    errors: list[str] = []
    if not lines or lines[-1].strip() != "; END":
        errors.append("missing final ; END")

    if _is_relative_to(path, ASSETS):
        relative = path.relative_to(ASSETS).as_posix()
    else:
        relative = path.relative_to(ROOT).as_posix()
    is_ns = relative == "src/ns.il"
    is_loader = relative in {"load.il", "tests/skill/run_all.il"}
    is_test = relative.startswith("tests/skill/test_") and relative.endswith(".il")

    qualified_only_test = is_test and not _has_use(text)
    if not is_loader and not qualified_only_test:
        if not is_ns and not _has_use(text):
            errors.append('missing useNamespace("ycSkillConnect")')
        if not _has_cleanup(text):
            errors.append("missing unuseNamespace in unwindProtect cleanup")
    if is_ns and ("makeNamespace" not in text or "addToNamespace" not in text):
        errors.append("ns.il must create/register the namespace")

    if is_ns or is_test or relative.startswith("src/"):
        for _, form, _ in _forms(text, "procedure"):
            name = _procedure_name(form)
            if name is None:
                continue
            formals, has_argstring, formal_close = _procedure_formals(form)
            if formals and not has_argstring:
                errors.append(f"{name}: missing argstring")
            if formals and "; **参数**" not in form:
                errors.append(f"{name}: missing **参数** block")
            if "; **返回**" not in form:
                errors.append(f"{name}: missing **返回** block")
            if "; ->" not in form[formal_close : formal_close + 120]:
                errors.append(f"{name}: missing ; -> annotation")
    return errors


def _skill_files():
    for path in sorted(SRC.glob("*.il")):
        yield path
    if (ASSETS / "load.il").is_file():
        yield ASSETS / "load.il"
    for path in sorted((ROOT / "tests" / "skill").glob("*.il")):
        yield path


def test_skill_assets_structure():
    failures: list[str] = []
    for path in _skill_files():
        for error in _check_file(path):
            label = (
                path.relative_to(ASSETS)
                if _is_relative_to(path, ASSETS)
                else path.relative_to(ROOT)
            )
            failures.append(f"{label}: {error}")
    assert not failures, "\n".join(failures)


def test_procedures_are_registered():
    ns = (SRC / "ns.il").read_text(encoding="utf-8")
    registered = _ns_symbols(ns)
    missing: list[str] = []
    for path in sorted(SRC.glob("*.il")):
        if path.name == "ns.il":
            continue
        text = path.read_text(encoding="utf-8")
        for _, form, _ in _forms(text, "procedure"):
            name = _procedure_name(form)
            if name and name not in registered:
                missing.append(f"{path.name}: {name}")
    assert not missing, "missing ns.il registration: " + ", ".join(missing)


def test_docstring_rules_accept_zero_args_and_multiline():
    text = (
        "procedure(_Zero()  ; -> t\n"
        "    ; **返回**\n"
        "    ;   (t) - ok\n"
        "    t\n"
        ")\n"
        "procedure(_One(\n"
        "    t_arg\n"
        '    "t"\n'
        ")  ; -> t\n"
        "    ; **参数**\n"
        "    ;   t_arg (str) - arg\n"
        "    ; **返回**\n"
        "    ;   (t) - ok\n"
        "    t\n"
        ")\n"
    )
    assert _procedure_name(next(_forms(text, "procedure"))[1]) == "_Zero"
    assert not any(item.startswith("_Zero:") for item in _check_text_errors(text))


def _check_text_errors(text: str) -> list[str]:
    """对内存文本跑与文件相同的 procedure 规则。"""

    errors: list[str] = []
    for _, form, _ in _forms(text, "procedure"):
        name = _procedure_name(form)
        if name is None:
            continue
        formals, has_argstring, formal_close = _procedure_formals(form)
        if formals and not has_argstring:
            errors.append(f"{name}: missing argstring")
        if formals and "; **参数**" not in form:
            errors.append(f"{name}: missing **参数** block")
        if "; **返回**" not in form:
            errors.append(f"{name}: missing **返回** block")
        if "; ->" not in form[formal_close : formal_close + 120]:
            errors.append(f"{name}: missing ; -> annotation")
    return errors


def test_docstring_rules_reject_missing_blocks():
    text = 'procedure(_Bad(t_arg "t")  ; -> t\n    t\n)\n'
    errors = _check_text_errors(text)
    assert any("**参数**" in item for item in errors)
    assert any("**返回**" in item for item in errors)


def test_cleanup_must_be_unwindprotect_argument():
    good = (
        'useNamespace("ycSkillConnect")\n'
        "unwindProtect(\n"
        "    progn(1)\n"
        '    unuseNamespace("ycSkillConnect")\n'
        ")\n"
    )
    bad = 'useNamespace("ycSkillConnect")\n1\nunuseNamespace("ycSkillConnect")\n'
    assert _has_cleanup(good)
    assert not _has_cleanup(bad)


def test_no_parent_repository_paths():
    """子仓库是对外发布的独立检出，不得引用父仓库的 projects/ 布局。"""

    # 拆开拼接，避免本文件自身命中扫描。
    banned = ("projects/" + "skill-oo", "projects/" + "skill-connect")
    skip = {".git", ".venv", "tmp", "dist", "build", "__pycache__", ".pytest_cache"}
    suffixes = {".py", ".md", ".il", ".sh", ".toml", ".json"}
    failures: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in skip for part in path.relative_to(ROOT).parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for token in banned:
            if token in text:
                failures.append(f"{path.relative_to(ROOT)}: contains {token}")
    assert not failures, "\n".join(failures)


def test_run_all_requires_skill_oo_env():
    text = (ROOT / "tests" / "skill" / "run_all.il").read_text(encoding="utf-8")
    assert "SKILL_OO_LOAD" in text
    assert "skill-oo/load.il" not in text


def test_bootstrap_disables_agent_output_retention_before_start():
    text = (SRC / "bootstrap.il").read_text(encoding="utf-8")
    created = text.index("_ycSkillConnectJob = apply('ycSubProcess::CreateJob l_args)")
    disabled = text.index("_ycSkillConnectJob->retainOutput = nil")
    started = text.index("_ycSkillConnectJob->start()", created)
    assert created < disabled < started


def test_start_uses_run_python_launcher():
    text = (SRC / "bootstrap.il").read_text(encoding="utf-8")
    assert "run-agent.sh" not in text
    assert "SKILL_CONNECT_AGENT_SCRIPT" not in text
    assert '"skill_connect.agent"' in text
    assert "Executable()" in text
    assert '"PYTHONSAFEPATH=1"' not in text
    assert 'args = tconc(nil "env")' not in text
    assert 'args = tconc(args "sh")' not in text


def test_skill_python_runner_invokes_entrypoint_directly():
    text = (SRC / "python.il").read_text(encoding="utf-8")
    assert "ShellQuote(Executable())" in text
    assert '"sh %s' not in text
    assert "SKILL_CONNECT_TEST_SERVER_HOME" in text


def test_skill_config_path_honors_test_server_home_marker():
    text = (SRC / "state.il").read_text(encoding="utf-8")
    assert "SKILL_CONNECT_TEST_SERVER_HOME" in text


def test_bash_shims_asset_is_removed():
    assert not (ASSETS.parent / "bash").exists()
