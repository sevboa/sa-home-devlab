A task is given with the fields goal, example, sources, bounds (in devlab_submit and in each task of
devlab_epic_submit) and the title. The requirements for each field are in the tool's field descriptions
(the schema of devlab_submit and devlab_epic_submit) and in devlab_guide; here only the mechanics.

The hub assembles task.md from the fields with sections in the order «## Цель» (goal), «## Образец»
(example), «## Источники» (sources), «## Границы» (bounds); the title becomes the first line «# <title>».
Without goal or bounds the task is not accepted; assembled text over 1500 characters is rejected. Do not
write the «# Title» line or section headings into the fields. Empty example and sources produce no section.
