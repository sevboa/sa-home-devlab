from __future__ import annotations

from sa_home_devlab import protocol

LIST_DEFAULT_LIMIT = 20
LIST_MAX_LIMIT = 50

INBOX_DEFAULT_LIMIT = 20
INBOX_MAX_LIMIT = 100

INBOX_KINDS: tuple[str, ...] = (
    protocol.MSG_QUESTION,
    protocol.MSG_DONE,
    protocol.MSG_FAILED,
    protocol.MSG_STOPPED,
    protocol.MSG_TEST_DONE,
    protocol.MSG_STALLED,
    protocol.MSG_LIMIT_WARNING,
    protocol.MSG_DEPENDENCY_FAILED,
    protocol.MSG_FIX_EXHAUSTED,
    protocol.MSG_EPIC_WAITING,
)

BRANCHES_LIMIT_DEFAULT = 30
BRANCHES_LIMIT_MAX = 100

FILE_LINES_DEFAULT = 400
DIFF_CHARS_DEFAULT = 30000
DIFF_CHARS_MAX = 60000
