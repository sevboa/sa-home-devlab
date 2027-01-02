# How to use the devlab workshop

The workshop hands a ready plan to a developer agent on another machine. While the agent works you do
not need to stay online: answers and results wait in the hub inbox.

One token serves both MCP and git. The token name is your client name: jobs and the inbox are visible
only to you. In the examples `<hub>` is the hub address and port, `<token>` is your token.

## Work cycle
1. **Pick a model.** `devlab_models` is the catalog of live models. If the one you need is missing, the
   job can still be submitted: it waits until the model appears.
2. **Register the project** (once per project): `devlab_project_add name=<project>`. The hub creates
   an empty repository. Project list: `devlab_projects`. The project root must contain
   `.devlab.toml` (environment recipe, `rules`, `checks`).
3. **Make the base** of the task — the branch `base/<name>` the agent starts from. Without git:
   `devlab_branches project=<project>` lists hub branches and branches/tags of the main repository, then
   `devlab_base project=<project> name=<name> from_ref=main` (or another name from the list) creates
   `base/<name>`. With git, push the base with the same token:
   ```
   git remote add devlab http://<hub>/git/<project>.git
   git -c http.extraHeader="Authorization: Bearer <token>" push devlab HEAD:refs/heads/base/<name>
   ```
   A client may create `base/*` and delete `agent/*` and `base/*`.
4. **Submit the job:** `devlab_submit project=<project> model=<model> goal=<goal> bounds=<bounds>
   base_branch=base/<name>`, optionally `example` and `sources`. The hub assembles task.md from the
   fields with sections «## Цель», «## Образец», «## Источники», «## Границы» (mechanics: resource
   `devlab://task-template`; field requirements: the tool's field descriptions and `devlab_guide`);
   without `goal` or `bounds` the job is not created, the `task` field is rejected. The reply holds
   the `id` and, if the model is not in the catalog, a warning; assembled text over 1500 characters is
   rejected with an error. A project may have an advisor: then the first reply can hold `created: false`
   and up to three `advices` instead of the job. Correct the text or keep it, then submit again with
   `advice_id` and `advice_reply`. The same holds for `devlab_epic_submit`.
5. **Follow the job:** `devlab_list` and `devlab_status id=<id>` show the status, the agent's question
   (`question`), the failure reason (`reason`); if the question was a stop crane, the job has `crane: true`;
   a running agent job also shows `activity`, `idle_s` (seconds without steps) and `near_limit`
   (`steps`, `tokens` resources that reached 70 % or more of this work segment's limit). `devlab_inbox` returns unread messages
   (`question`, `done`, `failed`, `test_done`, `stopped` and others) and marks them read;
   one job: `job_id=<id>`, history: `unread=false` with `after`/`before`.
6. **Answer the agent's questions:** `question` moves the job to `waiting_owner`;
   `devlab_answer id=<id> text=<answer>` returns it to work. Do not want to wait: `devlab_stop`.
   `devlab_release` asks the executor not to keep the machine awake until you answer.
   The owner may have answered from Telegram already: `devlab_status` is `running` again.
7. **Look at the result.** When `done` arrives: `devlab_diff project=<project> ref=agent/<id>
   base=base/<name>` — what the agent changed, `devlab_file` — a whole file from `agent/<id>`,
   `devlab_test project=<project> ref=agent/<id>` — a full test run. In it the `flaky` field holds tests that failed on the first run and passed the rerun without xdist (their number is `summary.flaky`), `failures` keeps those that failed both times. With git, fetch the branch:
   ```
   git -c http.extraHeader="Authorization: Bearer <token>" fetch http://<hub>/git/<project>.git agent/<id>
   ```
   The commit in `agent/<id>` is one squashed change on top of `base/<name>`.
8. **Check against the project rules.** Compare the diff with `CLAUDE.md`, `AGENTS.md` and `rules` from
   `.devlab.toml`. Violations or unfinished work: `devlab_resume id=<id> text=<remarks>`
   (the model can change: `model=<another>`). The agent continues from `wip/<id>`. Do not fix it for the agent.
9. **Accept.** Move the `agent/<id>` commit into your branch and continue as usual. Delete the branches:
   ```
   git -c http.extraHeader="Authorization: Bearer <token>" push http://<hub>/git/<project>.git :agent/<id> :base/<name>
   ```

Merging into the main branch and deploying happen only on the owner's word.

## Epic
A large feature goes as an epic: a job with `profile=architect` (high `priority`, `base_branch=base/<name>`)
writes a plan to `plans/<name>.json` (read it: `devlab_file ref=agent/<id> path=plans/<name>.json`); the
manager reads and checks the plan (it does not become an epic by itself), then calls
`devlab_epic_submit(project, base_branch, tasks)`.
A plan task: `{title, goal, example, sources, bounds, profile, paths, depends_on}`, fields as in
submit; in submit each also gets `model`. `tester` tasks first, then `executor-code`. Assembled text over
1500 characters is rejected. `depends_on` holds zero-based indexes. Epic tasks run one by one in the
branch `epic/<id>` with `priority` 0 and wait for others with higher priority; a submitted priority does
not change (only `stop` and submit again). State: `devlab_epic`.
After the last task the hub itself runs the full test suite on the epic branch (`final_run` in
`devlab_epic`); the epic is done only after a green run, no separate `devlab_test` is needed. One developer
task fixes the failures and the run repeats; after two rounds, or if the run broke for a reason other than
tests, the epic waits for the owner. `devlab_epic_resume` starts the run anew.
A task may carry `review`: its delivered job is not merged at once, the epic waits for your
approval `devlab_epic_resume(id=..., approve="job number")`, and `devlab_resume` returns the job for rework.

## Statuses
`queued` (waits for the executor) → `running` → `waiting_owner` (a question to you) → `running` … →
`done` | `failed` | `stopped`. From `done`, `failed`, `stopped` and `waiting_owner` a job goes back to
`queued` via `devlab_resume`.

## Errors
Tools do not throw: an error comes as a result with `isError` and the reason text
(wrong status, someone else's job, no such project).
