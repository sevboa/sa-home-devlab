import json

import pytest

from sa_home_devlab.agent.model import ModelReply
from sa_home_devlab.agent.textmode import text_reply
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE

F = chr(96) * 3
CODE = 'print(read("a.py"))'

S1_SAME = (
    F
    + "python\n"
    + CODE
    + "\n"
    + F
    + "<tool_call>\n"
    + '<function=read("a.py")\n'
    + "</parameter>\n</function>\n</tool_call>\n"
)
S1_OTHER = (
    F
    + "python\n"
    + CODE
    + "\n"
    + F
    + "<tool_call>\n"
    + '<function=run_tests(["tests/unit/test_b.py"]).ok>\n'
    + "</function>\n</tool_call>\n"
)
S1_NOTAG = F + "python\n" + CODE + "\n" + F + '<function=read("a.py")\n' + "</function>\n"

S2_EXACT = (
    "<tool_call>\n"
    + '<function=read("a.py", 1, 80)\n'
    + "</parameter>\n</function>\n</tool_call>\n"
)
S2_EXACT_TWO = (
    "<tool_call>\n"
    + '<function=read("a.py", 1, 80)\n'
    + "</parameter>\n</function>\n"
    + "<tool_call>\n"
    + '<function=read("b.py")\n'
    + "</parameter>\n</function>\n"
    + "</tool_call>\n"
)
S2_ONE = "Thought: x\n" + "<tool_call>\n" + '<function=read("a.py")>\n'
S2_NUMBERS = "Thought: x\n" + "<tool_call>\n" + '<function=read("a.py", 1, 80)>\n'
S2_SLICE = "Thought: x\n" + "<tool_call>\n" + '<function=grep("x")[:20]>\n'
S2_STRAY = "Thought: x\n" + "<tool_call>\n" + '<function=read("a.py")>\n</parameter>\n'
S2_TWO = (
    "Thought: x\n"
    + "<tool_call>\n"
    + '<function=read("a.py")>\n'
    + '<function=run_tests(["tests/unit/test_b.py"]).ok>\n'
)

PLAIN = F + "python\n" + "print(x)\n" + F + "\n"
FENCE_IN_STR = F + "python\n" + 'x = "' + F + '"\nprint(x)\n' + F + "\n"
PARAM_CALL = (
    "Thought: x\n<tool_call>\n<function=read>\n<parameter=path>a.py</parameter>\n</function>\n</tool_call>\n"
)


def text(content):
    return ModelReply(content, tokens_in=100, tokens_out=10)


def execute_code(content):
    reply = text_reply(text(content), step=3)
    if not reply.tool_calls:
        return None
    call = reply.tool_calls[0]
    assert call.name == TOOL_EXECUTE
    return json.loads(call.arguments)["code"]


@pytest.mark.parametrize("tail", [S1_SAME, S1_OTHER, S1_NOTAG])
def test_tail_after_fence_is_ignored(tail):
    assert execute_code(tail) == CODE + "\n"


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (S2_EXACT, 'print(read("a.py", 1, 80))'),
        (
            S2_EXACT_TWO,
            'print(read("a.py", 1, 80))\nprint(read("b.py"))',
        ),
        (S2_ONE, 'print(read("a.py"))'),
        (S2_NUMBERS, 'print(read("a.py", 1, 80))'),
        (S2_SLICE, 'print(grep("x")[:20])'),
        (S2_STRAY, 'print(read("a.py"))'),
        (
            S2_TWO,
            'print(read("a.py"))\nprint(run_tests(["tests/unit/test_b.py"]).ok)',
        ),
    ],
)
def test_only_call_without_fence_gives_code(content, code):
    assert execute_code(content) == code


def test_invalid_call_gives_no_code():
    content = "Thought: x\n" + "<tool_call>\n" + '<function=read(("a.py")>\n' + F + "\n"
    assert execute_code(content) is None


def test_plain_block_is_unchanged():
    assert execute_code("Thought: x\n" + PLAIN) == "print(x)\n"


def test_fence_inside_python_string_is_unchanged():
    assert execute_code("Thought: x\n" + FENCE_IN_STR) == 'x = "' + F + '"\nprint(x)\n'


def test_parameter_style_call_is_unchanged():
    assert execute_code(PARAM_CALL) == "print(read(path='a.py'))"
