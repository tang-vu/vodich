# VoDich

VoDich is a WebSocket harness for Physical-Engineering’s Last Exam. Its competition entry name is `vodich` and its target model is `google-cloud/gemini-4-neon`. The evaluator supplies the model endpoint and key.

![VoDich architecture](study/media/architecture.png)

## How an assignment runs

1. The engineer inspects project records in the task container. `inspect` returns addressed text from PDF pages, worksheet ranges, DOCX paragraphs or tabular records. `view` renders a selected part of a drawing. When a file exceeds the protocol's 10 MB read limit, the harness reads it in 8 MiB parts, checks their lengths, and removes its temporary parts. Sources up to 128 MiB can be processed in memory. MCP discovery searches the application’s catalog and returns a few matching schemas at a time.
2. For IFC models, `inspect` lists products by class, name, tag, STEP ID or GUID. With `bounds` enabled, it uses IfcOpenShell to tessellate selected products and returns their axis-aligned extents in project world coordinates, in metres. It reports missing geometry per product. The engineer can use these mesh bounds to select candidates for a solid intersection or clearance check.
3. The engineer computes in the task container and writes the requested files. For tabular designs, `rank_options` evaluates row feasibility before sorting by objective and returns failed conditions by ID. `calculate` executes Python for general numerical checks. A task-local checkpoint preserves source locations, assumptions and partial results across context rollover. All roles call the declared model.
4. The engineer supplies the intended output paths. VoDich checks existence and structural readability in the task container. For example, an XLSX must contain a readable Office package and workbook XML. Failed checks return to the engineer. Engineering value checks use the project records.
5. For substantive work, a fresh conversation inspects the deliverables and governing evidence. It can request a targeted repair. The writer works on the same files and declares them again. A short task can finish after the file check. The evaluator receives a final message and token usage. In-flight requests are cancelled when the evaluator stops the task.

## Reproduce

Use a Linux filesystem, local Docker, Git and uv. These commands assume two sibling repositories. On Windows, run them inside a Docker-enabled WSL 2 distro. The dataset account needs read access to the public dev set. Local model and judge settings belong outside both the entry and its git history. The model proxy in the official kit uses the configured Google Cloud project's billing.

~~~bash
git clone https://github.com/google-research/ple.git
git -C ple checkout 5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2
git clone https://github.com/tang-vu/vodich.git
uv tool install harbor==0.20.0 --with websockets
cd ple
uv run python -m kit validate ../vodich
uv run python -m kit check ../vodich --env-file ../local.env --cancel-test
uv run python eval/run.py ../vodich --env-file ../local.env
uv run python -m kit artifacts ../vodich
uv run python eval/run.py --artifacts ../vodich --env-file ../local.env
~~~

Commit the actual exported `artifacts/` alongside the harness, run the readiness check on that commit, then use its 40-character SHA in the Kaggle Writeup. The organizer's model setup and dataset access instructions are in the [kit](https://github.com/google-research/ple/blob/main/docs/models.md) and the [dev runner](https://github.com/google-research/ple/blob/main/eval/README.md).

Run the protocol and regression tests from this repository.

~~~bash
uv run --no-project --python 3.12 --with-requirements requirements.txt python -m unittest discover -s tests -v
~~~

## Measuring the review loop

`study/fan_trial.py` is an original local integration test. It asks the harness to select equipment under two feasibility constraints and minimize three-year cost. A second calculation checks the selected unit, electrical power, cost and rejected units. It uses the official WebSocket relay and a disposable task container. For a local run, set `MODEL_NAME`, `MODEL_BASE_URL` and `MODEL_API_KEY` to the actual model being tested.

~~~bash
PYTHONPATH="$PWD:../ple" uv run --no-project --python 3.12 --with-requirements requirements.txt \
  --with pyyaml --with python-dotenv python study/fan_trial.py
~~~

### Local fan selection trial

Both runs used quantized weights (`Q4_K_M`), the same four-row catalog, and adaptive review on an RTX 3060. The four checks compare the saved JSON against an independent calculation. Each model ran once. The reasoner budgets were 512 tokens for Qwen3‑4B and 2,048 for Qwen3.5‑9B, so these results describe the two configurations together with their inference settings.

| Configuration | Checks passed | Reported power | Reported three-year cost | Evaluator requests |
| --- | ---: | ---: | ---: | ---: |
| Qwen3‑4B | 0/4 | 1,397.59 kW | $2,073,728.92 | 13 |
| Qwen3.5‑9B | 4/4 | 1.4684 kW | $4,026.10 | 14 |

The 4B run selected M4 and changed two required JSON field names. The 9B run selected M2 and rejected M3 because its 595 Pa capacity fell below the 609 Pa minimum. Its motor input follows from 2.0 m³/s × 580 Pa ÷ 0.79 = 1,468.35 W. This synthetic task carries zero weight in the official PLE score.

### Dev-set comparison

For a controlled ablation, use a second checkout of the same commit. Add `env: {VODICH_REVIEW: "off"}` to its submission specification. The default is `adaptive`. Keep the model, judge, task revision, seed conditions where provided and trial concurrency the same. Run both entries on the full dev set and keep each run's original results and manifest in its own checkout. Use a separate model configuration for the cross-family comparison. The target entry receives only its own artifacts.

`study/figures.py` renders the architecture figure alone, or the three writeup figures together from official run results. The horizontal cost axis uses mean agent minutes per task. Document monetary inference costs separately when prices and token usage are available. For the failure chart, examine the final candidate's dev traces and provide a JSON mapping from each task receiving partial or zero credit to its primary `cause` and a short `evidence` reference. Unmeasured tasks are counted separately. The last named run is the candidate.

~~~bash
uv run --no-project --with matplotlib==3.10.7 python study/figures.py --out ../writeup-media \
  --run "Review disabled" ../ple/runs/BASELINE/results.json \
  --run "Adaptive review" ../ple/runs/CANDIDATE/results.json \
  --causes ../study-notes/causes.json
~~~

The [writeup draft](study/writeup.md) records the local measurements. The [gallery cover](study/media/cover.png) comes from the dimensions of the original IFC test model and can be regenerated with `python -m study.cover` in an environment containing the project requirements and Matplotlib. The competition selects finalists from a Kaggle Writeup and awards prizes on the hidden performance–cost frontier. [Kaggle evaluation](https://www.kaggle.com/competitions/physical-engineerings-last-exam/overview/evaluation)

## License

Apache-2.0. The WebSocket session and MCP transport in `taskbridge.py` are adapted from Google's Apache-2.0 PLE submission kit. The local modifications remove the subprocess relay, shorten cancellation latency and limit error logging.
