from __future__ import annotations

import pytest

from sa_home_devlab.executor.agent_job_setup import ModelUnavailable, read_profile_file


def write_files(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def read_intro(root):
    return read_profile_file("tester", "файл вводного текста", str(root / "tester/intro.md"))


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"tester/intro.md": "только своё\n"}, "только своё"),
        (
            {
                "tester/intro.md": "начало\n<!-- include: ../common/steps.md -->\nконец\n",
                "common/steps.md": "\nшаги \\1\n\n",
            },
            "начало\nшаги \\1\nконец",
        ),
        (
            {
                "tester/intro.md": "<!-- include: ../common/all.md -->",
                "common/all.md": "<!-- include: steps.md -->\n<!-- include: steps.md -->",
                "common/steps.md": "шаги",
            },
            "шаги\nшаги",
        ),
        (
            {"tester/intro.md": "строка с <!-- include: x.md --> внутри"},
            "строка с <!-- include: x.md --> внутри",
        ),
    ],
)
def test_profile_file_is_joined_with_its_parts(tmp_path, files, expected):
    write_files(tmp_path, files)
    assert read_intro(tmp_path) == expected


@pytest.mark.parametrize(
    ("files", "named"),
    [
        ({"tester/intro.md": "<!-- include: ../common/absent.md -->"}, "absent.md"),
        (
            {
                "tester/intro.md": "<!-- include: ../common/a.md -->",
                "common/a.md": "<!-- include: b.md -->",
                "common/b.md": "<!-- include: a.md -->",
            },
            "включает сам себя",
        ),
    ],
)
def test_broken_include_names_the_part_and_stops_the_job(tmp_path, files, named):
    write_files(tmp_path, files)
    with pytest.raises(ModelUnavailable, match=named):
        read_intro(tmp_path)
