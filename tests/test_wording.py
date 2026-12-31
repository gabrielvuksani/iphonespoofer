"""An answer to a command and a notice are read a moment later, or an hour later. By then the connection can be another one. So
they say how it was, and only the page's badge says how it is."""

import ast
import re
from pathlib import Path

import pytest

APP = Path(__file__).parent.parent
FILES = ("errors.py", "location_service.py", "app.py")

ABOUT_THE_CONNECTION = re.compile(r"\b(i?phones?|devices?|(dis)?connect\w*|(un)?plug\w*|cables?|usb|wi-?fi)\b", re.I)
HOW_IT_WAS = re.compile(r"\b(was|were|did|had|stopped|went)\b", re.I)
HOW_IT_IS = re.compile(r"\b(is|are|isn't|aren't|has|have|can|cannot|can't|does|do|now|connect|plug)\b", re.I)
# These say neither, and someone has read them: they are true whatever the connection does.
READ = {
    "Check the connection and try again.",
    "Try again when your iPhone is connected.",
    "It goes back to its real location as soon as it is connected again while the app is open.",
    "Say which iPhone it is for.",      # a schedule
    "iPhone Spoofer route",             # the name inside an exported file
}


def texts(source):
    """Every text in it that has a space, also one that nobody shows yet. Only what is a comment or gets printed is none."""
    found = []

    def visit(node):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "print":
            return
        if isinstance(node, ast.JoinedStr):
            found.append("".join(part.value if isinstance(part, ast.Constant) else "{}" for part in node.values))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
        else:
            for child in ast.iter_child_nodes(node):
                visit(child)

    visit(ast.parse(source))
    return [text for text in found if " " in text]


def out_of_date_soon(text):
    """The sentences in it that are about the connection and do not say how it was."""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return [s for s in sentences if ABOUT_THE_CONNECTION.search(s) and s not in READ
            and (HOW_IT_IS.search(s) or not HOW_IT_WAS.search(s))]


@pytest.mark.parametrize("name", FILES)
def test_no_answer_and_no_notice_says_how_the_connection_is_now(name):
    found = texts((APP / name).read_text(encoding="utf-8"))
    assert any(ABOUT_THE_CONNECTION.search(text) for text in found), "it looks in the right place"
    assert {text: wrong for text in found if (wrong := out_of_date_soon(text))} == {}


@pytest.mark.parametrize("text", [
    "No iPhone is connected. Plug it in and connect first.",
    "The app is still connecting. Try again once that is over.",
    "Your iPhone is not connected. It goes back to its real location as soon as it is connected again while the app is open.",
    "The iPhone in use is another one now. Nothing was changed.",
    "The connection to the iPhone is not the same any more, so nothing was changed.",
    "Your iPhone was away for a while, so it is back at its real location.",
    "No iPhone connected.",
    "Nothing was changed. Press Connect.",
])
def test_a_text_that_does_is_found(text):
    assert out_of_date_soon(text)
    assert texts(f'def f():\n    """Is connected."""\n    print("is connected")\n    report(f"{{name}}: " + {text!r})') == ["{}: ", text]


def test_the_sentences_that_were_read_are_still_there():
    """Or a new one could hide behind an old one."""
    everything = " ".join(text for name in FILES for text in texts((APP / name).read_text(encoding="utf-8")))
    assert [sentence for sentence in READ if sentence not in everything] == []
