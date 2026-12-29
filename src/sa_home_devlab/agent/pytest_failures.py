import re

REASON_CHARS = 200
SHORT_REASON_CHARS = 80
NO_REASON = "причина не показана"
FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) \S")
FAILED_LIST_HEAD = "упавшие тесты: {count}"
FAILED_NOT_SHOWN = "не поместилось имён: {count}"
FAILED_NOT_SHOWN_CHARS = 40
FAILED_TAIL_HEAD = "хвост вывода:"
TAIL_FRAME_CHARS = 80
TAIL_MIN_CHARS = 200
SHORT_SUMMARY_HEAD = "short test summary info"
SECTION_TITLE = re.compile(r"^_+ (.+?) _+$")
SECTION_END = re.compile(r"^(?:=+ .+ =+|-+ Captured .+ -+)$")
ERROR_LINE = re.compile(r"^E\s+(\S.*)$")
CHAINED_ERROR = re.compile(r"^(?:During handling of the above|The above exception was the direct)")
ERROR_STAGE = re.compile(r"^ERROR at (?:setup|teardown) of ")
OBJECT_ADDRESS = re.compile(r"\b0x[0-9a-fA-F]{6,}")


def clip_tail(text, limit):
    if len(text) <= limit:
        return text
    return f"[показан конец: {limit} симв. из {len(text)}]\n{text[-limit:]}"


def _shortened(text, limit):
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _section_title_of(kind, test_id):
    path, _, inside = test_id.partition("::")
    if not inside:
        return f"{kind} collecting {path}"
    name, bracket, parameters = inside.partition("[")
    return f"{kind} {name.replace('::', '.')}{bracket}{parameters}"


def _error_in_section(lines):
    errors = []
    for line in lines:
        if CHAINED_ERROR.match(line):
            errors = []
        found = ERROR_LINE.match(line)
        if found:
            errors.append(found.group(1).rstrip())
    if not errors:
        return ""
    return errors[-1] if errors[0].startswith('File "') else errors[0]


def _errors_by_title(output, titles):
    sections = {}
    current = None
    for line in output.splitlines():
        found = SECTION_TITLE.match(line)
        if found:
            title = ERROR_STAGE.sub("ERROR ", found.group(1))
            if not title.startswith("ERROR "):
                title = f"FAILED {title}"
            if title in titles:
                current = []
                sections.setdefault(title, []).append(current)
                continue
        if SECTION_END.match(line):
            current = None
        elif current is not None:
            current.append(line)
    return {title: [_error_in_section(lines) for lines in found] for title, found in sections.items()}


def failures_by_reason(output):
    summary_reasons = {}
    for line in output.rpartition(SHORT_SUMMARY_HEAD)[2].splitlines():
        if FAILED_LINE.match(line):
            name, _, reason = line.partition(" - ")
            summary_reasons.setdefault(name.rstrip(), reason.strip())
    names_by_title = {}
    for name in summary_reasons:
        names_by_title.setdefault(_section_title_of(*name.split(" ", 1)), []).append(name)
    errors = _errors_by_title(output, names_by_title)
    reasons = dict(summary_reasons)
    for title, names in names_by_title.items():
        found = errors.get(title, [])
        if len(found) == len(names):
            reasons.update(
                (name, error) for name, error in zip(names, found, strict=True) if error
            )
    groups = {}
    for name, reason in reasons.items():
        common = OBJECT_ADDRESS.sub("0x…", reason) or NO_REASON
        groups.setdefault(_shortened(common, REASON_CHARS), []).append(name)
    return groups


def _group_head(reason, names, reason_chars):
    return f"{len(names)} × {_shortened(reason, reason_chars)}"


def _whole_listing(groups, reason_chars):
    lines = []
    for reason, names in groups.items():
        if reason_chars:
            lines.append(_group_head(reason, names, reason_chars))
        lines += names
    return lines


def _cut_listing(groups, room):
    lines = []
    not_shown = 0
    room -= FAILED_NOT_SHOWN_CHARS
    for reason, names in sorted(groups.items(), key=lambda group: len(group[1])):
        head = _group_head(reason, names, SHORT_REASON_CHARS)
        if len(head) + 1 > room:
            not_shown += len(names)
            continue
        lines.append(head)
        room -= len(head) + 1
        for name in names:
            if len(name) + 1 <= room:
                lines.append(name)
                room -= len(name) + 1
            else:
                not_shown += 1
    return [*lines, FAILED_NOT_SHOWN.format(count=not_shown)]


def failure_digest(output, limit):
    groups = failures_by_reason(output)
    if not groups:
        return ""
    head = FAILED_LIST_HEAD.format(count=sum(len(names) for names in groups.values()))
    for reason_chars in (REASON_CHARS, SHORT_REASON_CHARS, 0):
        listing = "\n".join([head, *_whole_listing(groups, reason_chars)])
        if len(listing) <= limit:
            return listing
    return "\n".join([head, *_cut_listing(groups, limit - len(head) - 1)])


def failure_report(output, limit):
    digest = failure_digest(output, limit)
    if not digest:
        return clip_tail(output, limit)
    room = limit - len(digest) - TAIL_FRAME_CHARS
    if room < TAIL_MIN_CHARS:
        return digest
    return f"{digest}\n{FAILED_TAIL_HEAD}\n{clip_tail(output, room)}"
