## Competition evaluation (M6)

**Live competition results are pending.** The [evaluation guide](docs/evaluations/README.md) covers setup, the authorized HTTP command, pacing, resume, metrics and limitations. The target is all 40 supplied scenarios, including repeated requests with different profiles. The minimum is 25 end-to-end cases.

From the repository root with the backend development environment installed, validate the inputs and exercise the evaluator offline.

~~~powershell
.\backend\.venv\Scripts\python.exe -B -X utf8 -m scripts.evaluations
.\backend\.venv\Scripts\python.exe -B -X utf8 -m pytest -p no:cacheprovider -q tests/evaluations
.\backend\.venv\Scripts\python.exe -B -X utf8 -m scripts.evaluations --mode offline
~~~

The runner uses a fresh evaluation identity and conversation for each ID. It evaluates SSE tool evidence against the catalogue and resulting API state. It sends no answer keys or approvals. Reports cover task success, constraint violations, average tool attempts, latency and estimated cost. Unknown usage or pricing stays unknown. Synthetic reports are excluded from M6.

<!-- After verification, insert the complete readme-table.md from the authorized live run here. Retain its target, revision, timestamp, provider, denominator, assumptions and caveats. Link the sanitized failure analysis separately. -->
