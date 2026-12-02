# VoDich in Physical-Engineering’s Last Exam

*Working draft. The observations below come from original integration tests. The official dev runs and their analysis are pending.*

A fan can meet its airflow requirement and still fail because it cannot sustain enough pressure. In a four-fan test, one configuration of VoDich delivered a readable JSON file with a motor demand of 1,397.59 kW. An independent calculation puts every candidate between 1 and 2 kW. A file check alone would have accepted the result.

## From project records to a decision

VoDich gives the model access to the project workspace and the applications declared by the evaluator. The engineer can cite a workbook cell, read a drawing callout at higher magnification, or identify a building component by its IFC identifier. These references let a reviewer reopen the evidence behind a decision. For example, IFC products can have placements relative to a rotated parent and dimensions in millimetres. VoDich resolves the placement chain before returning mesh bounds in metres. The original IFC fixture used for the cover includes both conditions.

![VoDich architecture](media/architecture.png)

The engineer saves a candidate deliverable at the required location. VoDich reopens the file and checks its structure. For substantial assignments, a fresh model conversation receives the assignment, candidate summary and output locations. It can inspect the original records, recompute a governing value and request a repair. Both roles use the declared model. This arrangement still leaves open whether two conversations with the same model will repeat the same mistake.

## What the local fan test caught

The assignment specifies air flowing at 2.0 m³/s against 580 Pa. A five percent selection margin requires capacity of at least 2.10 m³/s and pressure of at least 609 Pa. Fan M3 costs the least to purchase, but its rated pressure is 595 Pa. After excluding it, we computed electrical input at the operating point, then added purchase and electricity costs over 7,800 operating hours at $0.19/kWh. Fan M2 draws 1.4684 kW and costs $4,026.10 over the three years.

| Local configuration | Saved fan | Saved motor input | Checks passed | Input / output tokens | Elapsed |
| --- | --- | ---: | ---: | ---: | ---: |
| Qwen3-4B | M4 | 1,397.59 kW | 0/4 | 56,060 / 10,777 | 171 s |
| Qwen3.5-9B | M2 | 1.4684 kW | 4/4 | 96,342 / 12,963 | 346 s |

M4's motor demand is about 1,398 **watts**. The 4B run saved that magnitude in the kilowatt field and also changed two required field names. The 9B run saved the correct units, selected M2 and identified why M3 failed. We checked the saved files against a calculation independent of the model's transcript. Each configuration ran once using quantized weights on an RTX 3060. The reasoning budgets also differed, at 512 and 2,048 tokens respectively. The effect of review itself requires an experiment with review as the only changed setting. [4B run record](results/fan-qwen3-4b.json) · [9B run record](results/fan-qwen35-9b.json)

<!-- Editorial notes for the official dev study. Remove before publication.
Prepend the full SHA of the verified commit in Kaggle and add the repo to Project Links.
Replace the opening with the principal finding from the 29-task results.
Use one dev case to compare the saved trajectory with a sourced licensed engineer's workflow.
Show a real failure with its source location, the ablation that addressed it and an idea that failed.
Compare the same dev task revision across models. Identify the harness model and judge for every run.
Insert the measured budget plot and failure breakdown. State any observed plateau or remaining uncertainty.
Upload media/cover.png to the Media Gallery and attach the three figures.
-->
