from __future__ import annotations

import json

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.hub import joblogs

JOB = "abc123"


def journal(*lines):
    return "".join(json.dumps(line) + "\n" for line in lines).encode()


FIRST = journal({"t": 1, "event": "start", "resumed": False}, {"t": 2, "step": 1})
FIRST_LONGER = FIRST + journal({"t": 3, "step": 2}, {"t": 4, "event": "start", "resumed": True})
FIRST_TAIL = journal({"t": 3, "step": 2})
SECOND = journal({"t": 5, "event": "start", "resumed": False}, {"t": 6, "step": 1})
THIRD = journal({"t": 7, "event": "start", "resumed": False})


@pytest.mark.parametrize(
    ("uploads", "expected"),
    [
        ([FIRST, FIRST_LONGER, FIRST_TAIL], {"steps.jsonl": FIRST_TAIL}),
        ([FIRST_LONGER, SECOND], {"steps.1.jsonl": FIRST_LONGER, "steps.jsonl": SECOND}),
        (
            [FIRST, SECOND, SECOND, THIRD],
            {"steps.1.jsonl": FIRST, "steps.2.jsonl": SECOND, "steps.jsonl": THIRD},
        ),
    ],
)
async def test_journal_of_a_finished_round_survives_the_next_one(tmp_path, uploads, expected):
    for uploaded in uploads:

        async def chunks(data=uploaded):
            yield data

        await joblogs.save(tmp_path, JOB, protocol.LOG_FILE_STEPS, chunks())
    saved = {path.name: path.read_bytes() for path in joblogs.job_dir(tmp_path, JOB).iterdir()}
    assert saved == expected
