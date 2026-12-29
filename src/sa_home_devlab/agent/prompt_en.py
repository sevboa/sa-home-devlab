from sa_home_devlab.agent.notes import NOTES_LIMIT_CHARS
from sa_home_devlab.agent.script import (
    SCRIPT_CHECK_R2,
    SCRIPT_OUTPUT_CHARS,
    with_check_api,
)

SETTING_TITLE_EN = "## Setting"
RULES_TITLE_EN = "Project rules (mandatory):"
EN = "en"
SEARCH_DESCRIPTION_EN = (
    "Signatures of the Python functions available inside the code of the tool execute: those "
    "with query in the name or description; an empty query lists all functions."
)
SEARCH_QUERY_EN = "A word from a function name or description; empty string lists all functions"
EXECUTE_DESCRIPTION_EN = (
    "Runs Python code in the project root (src is in sys.path, project packages import). "
    "The functions below are already defined; do not import them; they are Python functions, not "
    "tools, so call them only inside the code. The code runs immediately, in "
    "order, like plain Python. You see print() output and the value of the last expression, as "
    f"in Jupyter; up to {SCRIPT_OUTPUT_CHARS} chars (the beginning). One process per task: "
    "variables, imports and functions persist between calls, as in Jupyter; keep what you read "
    "in a variable and do not re-read it. After a timeout or a crash the state is reset. Make a "
    "new call only when you need judgment about text you have not seen; decide the rest with a "
    "condition in this one. finish() closes all task steps; finish() and ask_owner() end the "
    "script; step_done() is optional and does not: accepted - the script goes on, rejected - "
    "StepRejected with the reason and a stop. "
    "Questions about code (where a name is defined, who calls it, who imports a module) go to "
    "definition(), callers(), importers(): they parse imports and are exact; grep() is for text. "
    "To see or change one function use source() and replace_source() instead of reading the file. "
    "Functions:\n"
)
EXECUTE_CODE_EN = "Python code"
SCRIPT_API_EN: tuple[tuple[str, str, str], ...] = (
    (
        "ls",
        'def ls(prefix: str = "") -> list[str]: ...',
        "sorted list of paths of project files starting with prefix",
    ),
    (
        "glob",
        "def glob(pattern: str) -> list[str]: ...",
        ("paths of project files matching a pattern from the root: * within a directory, ** across "
        "directories, ? one character; glob(\"src/**/*.py\")"),
    ),
    (
        "read",
        "def read(path: str, start: int = 1, end: int | None = None) -> str: ...",
        ("file text, lines start..end (1-based, end inclusive), without start and end the whole "
        "file; exact text, suitable for old in edit(); missing file, non-text file or start "
        "beyond the last line - EditError (\"в файле N строк\")"),
    ),
    (
        "read_numbered",
        "def read_numbered(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "same with numbers \"n<TAB>line\", for viewing; not suitable for old in edit()",
    ),
    (
        "read_many",
        "def read_many(paths: list[str]) -> dict[str, str]: ...",
        "dict path -> whole file text, as read(); missing file - EditError",
    ),
    (
        "grep",
        'def grep(pattern: str, prefix: str = "", context: int = 0) -> list[str]: ...',
        ("Python regular expression over the lines of files whose path starts with prefix; "
        "returns a list of strings \"path:n:line\" (context \"path-n-line\"), at most 200; "
        "when pattern is the name of a project function, method or class, its code and callers "
        "are printed separately; there is no shell, so slice in Python: grep(...)[:40], not | head"),
    ),
    (
        "definition",
        "def definition(name: str) -> list[str]: ...",
        ("definitions of name in the working tree at call time, lines \"path:line: qualified "
        "name\"; several - the line \"уточни: несколько определений\", none - \"не найдено: name\""),
    ),
    (
        "source",
        "def source(name: str, full: bool = False) -> str: ...",
        ("code of one function, method or class by name: first line \"path:start-end\", then its exact "
        "text with decorators; a big class - its fields and a list of methods, one method - "
        "source(\"Class.method\"), all the code - full=True; several definitions - the same lines "
        "as definition(), pass the name with its class or module"),
    ),
    (
        "replace_source",
        "def replace_source(name: str, new: str) -> None: ...",
        ("replace the whole function, method or class, decorators included, with new; no old text "
        "needed; new may be written without indentation and may hold several definitions; a missing or "
        "ambiguous name, code that does not parse, a closed path, new comments or docstrings in .py "
        "under src/ and tests/ - EditError, the file is not changed"),
    ),
    (
        "outline",
        "def outline(path: str) -> list[str]: ...",
        ("contents of a .py file: lines \"start-end: name(parameters)\" for every class, function and "
        "method, nested ones indented; cheaper than read() of a large file"),
    ),
    (
        "callers",
        "def callers(name: str) -> list[str]: ...",
        ("call sites of name over the working tree at call time: lines \"path:line: name of the "
        "caller\"; a call through another object gives \"path:line: expression.name (possible)\", "
        "a mention without a call gives \"... (reference)\"; when nothing is found, one line says "
        "that other repos and dynamic calls are not checked; several definitions of name end with "
        "the line \"уточни…\", then pass the name with its module; at most 200 lines"),
    ),
    (
        "callees",
        "def callees(name: str) -> list[str]: ...",
        ("calls inside the definition of name: lines \"path:line: target\", all unrecognised ones "
        "are summed into a single line \"... N нераспозванных вызовов\", at most 200 lines"),
    ),
    (
        "importers",
        "def importers(module: str) -> list[str]: ...",
        ("who imports a module, a package or a name from it (a tail of the module path works too: "
        "\"graph_memory\", \"people.claims\"): lines \"path:line: import text\", relative "
        "imports resolved; at most 200 lines"),
    ),
    (
        "imports",
        "def imports(module: str) -> list[str]: ...",
        ("what a module imports (module name or .py path): lines \"path:line: import text\" in "
        "order"),
    ),
    (
        "edit",
        "def edit(path: str, old: str, new: str) -> None: ...",
        ("replace the single occurrence of old with new in the file at once; 0 or more than 1 "
        "occurrences (the text lists match line numbers), a closed path, or new comments or "
        "docstrings in .py under src/ and tests/ - EditError, the edit is not applied"),
    ),
    (
        "write",
        "def write(path: str, content: str) -> None: ...",
        ("create or overwrite a file at once; a closed path or new comments or docstrings in .py "
        "under src/ and tests/ - EditError, the edit is not applied"),
    ),
    (
        "run",
        "def run(command: str) -> Result: ...",
        ("an allowed command as a string without a shell: no |, &&, > or substitutions "
        "(pytest..., ruff...); returns Result; a disallowed command - Result with code 126, no "
        "exception"),
    ),
    (
        "run_tests",
        "def run_tests(paths: list[str]) -> Result: ...",
        ("pytest over a list of test paths (path::test_name works); returns Result; if a test "
        "that existed before the task edits fails, output gets the line \"упал тест, "
        "существовавший до правок задания\""),
    ),
    (
        "step_done",
        "def step_done(text: str) -> None: ...",
        ("optional intermediate check of a step with summary text (finish() closes all steps "
        "itself); the guard runs the changed tests; "
        "accepted - control returns and the script goes on; rejected - StepRejected with the "
        "reason, the script stops"),
    ),
    (
        "finish",
        "def finish(summary: str) -> NoReturn: ...",
        ("finish the task with summary; the guard checks the diff, tests and project rules; "
        "ends the script; a long summary - in triple quotes: "
        "finish(\"\"\"Итог: \"x\" готов.\"\"\")"),
    ),
    (
        "ask_owner",
        "def ask_owner(question: str) -> NoReturn: ...",
        ("ask the owner (a long question - in triple quotes, as in finish()); the answer "
        "arrives as the next message; ends the script"),
    ),
    (
        "order_test",
        "def order_test(path: str, reason: str) -> NoReturn: ...",
        ("order a run of the file path with the remark reason: the order closes the task and the "
        "hub reruns the job that checks this file with this remark; ends the script"),
    ),
    (
        "diff",
        "def diff() -> str: ...",
        ("unified diff of all changed text files in the working copy against the task base "
        "(src, tests, docs and the rest)"),
    ),
    (
        "note",
        "def note(text: str) -> None: ...",
        ("append a note to the task notes file: it survives history folding and restarts and its "
        "text is shown to you at the start; write signatures, paths, expected values, decisions, "
        f"what is already done; limit {NOTES_LIMIT_CHARS} chars, when full the note is not "
        "written and a request to compress via notes_set() is printed"),
    ),
    (
        "notes",
        "def notes() -> str: ...",
        "current text of the task notes",
    ),
    (
        "notes_set",
        "def notes_set(text: str) -> None: ...",
        "replace all notes at once, to compress them when they are full",
    ),
    (
        "Result",
        "class Result: ...",
        ("outcome of run()/run_tests(): code: int, output: str (output tail), ok: bool (code == "
        "0); print(r) prints \"[код N]\" and the output; run_tests() appends lines "
        "\"комментарии запрещены: path:line ...\" and sets ok=False if changed .py files under "
        "src/ and tests/ contain comments or docstrings"),
    ),
    (
        "StepRejected",
        "class StepRejected(Exception): ...",
        ("the guard did not accept step_done(): the reason is in the exception text, the script "
        "stops"),
    ),
    (
        "EditError",
        "class EditError(Exception): ...",
        ("an edit or read failed: fragment not found or found more than once, no such file or "
        "it is not text, start beyond the end of the file, closed path"),
    ),
)

_API_V5_READ = (
    (
        "read",
        "def read(path: str, start: int = 1, end: int | None = None) -> str: ...",
        ("file text, lines start..end (1-based, end inclusive), without start and end the whole "
        "file; exact text, suitable for old in edit(); a repeated read of an unchanged range "
        "that is already above in this conversation prints a note "
        "\"[note] ... unchanged since call N\" in the call output; missing file, non-text file or "
        "start beyond the end - EditError (\"в файле N строк\")"),
    ),
    (
        "read_numbered",
        "def read_numbered(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "same as read() with numbers \"n<TAB>line\", for viewing; not suitable for old in edit()",
    ),
)
_API_V5_WRITE = (
    (
        "write",
        "def write(path: str, content: str) -> None: ...",
        ("create a new file at once; edits of an existing file go through edit(path, old, new); a "
        "closed path or new comments or docstrings in .py under src/ and tests/ - EditError, the "
        "edit is not applied"),
    ),
)


_API_V5_TODO = (
    "todo",
    "def todo(items: list[str | tuple[str, str]] | None = None) -> str | None: ...",
    ("your own task list: replaces it with items, each a string or a (text, status) pair, "
    "status is pending, in_progress or done; todo() without items returns the current list; "
    "it survives history folding and restarts and is shown to you with the notes"),
)


SCRIPT_RUN_TESTS_RED_ABOUT_EN = (
    "pytest over a list of test paths (path::test_name works); returns Result; if a test that "
    "existed before the task edits fails, output gets the line \"упал тест, существовавший до "
    "правок задания; у профиля тестера запись открыта только в tests/\""
)


def _api_cb_v5(expect_red: bool = False) -> tuple[tuple[str, str, str], ...]:
    replaced = {entry[0]: entry for entry in _API_V5_READ + _API_V5_WRITE}
    api: list[tuple[str, str, str]] = []
    for entry in SCRIPT_API_EN:
        if entry[0] == "note":
            api.append(_API_V5_TODO)
        if expect_red and entry[0] == "ask_owner":
            continue
        if expect_red and entry[0] == "run_tests":
            api.append((entry[0], entry[1], SCRIPT_RUN_TESTS_RED_ABOUT_EN))
        else:
            api.append(replaced.get(entry[0], entry))
    return tuple(api)


SCRIPT_API_CB_V5_EN = _api_cb_v5()
SCRIPT_API_CB_V5_RED_EN = _api_cb_v5(True)
EXECUTE_DESCRIPTION_CB_V5_EN = (
    "Runs Python in the project root (src is in sys.path, project packages import). The "
    "functions below are already defined; do not import them; they are Python functions, not "
    "tools, so call them only inside the code. One process per task: variables "
    "and imports persist between calls, as in a Jupyter kernel. You see what print() prints "
    "and the value of the last expression. "
    "Questions about code (where a name is defined, who calls it, who imports a module) go to "
    "definition(), callers(), importers(): they parse imports and are exact; grep() is for text. "
    "To see or change one function use source() and replace_source() instead of reading the file. "
    "Functions:\n"
)
SCRIPT_CLIPPED_HINT_CB_V5_EN = "; print less or read a narrower range with start and end"
SCRIPT_API_R2_EN = with_check_api(
    SCRIPT_API_EN,
    "pytest over a list of test paths (path::test_name allowed); returns a Result; a green run "
    "is one summary line, a red run only the failed tests with a short traceback; if a test "
    "that existed before the task edits fails, output has the line \"упал тест, существовавший "
    "до правок задания\"",
    (
        SCRIPT_CHECK_R2[0],
        SCRIPT_CHECK_R2[1],
        ("in one call: the narrow tests (paths or the changed test files of the task) and the "
        "project guards (ruff etc.); a Result with an OK/FAIL summary for each check"),
    ),
)
