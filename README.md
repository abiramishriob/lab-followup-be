# lab-followup-be

The FastAPI back end of ResultLoop, a worklist for following up synthetic lab
test results. The front end and AI-DLC's records are in
[lab-followup-fe](https://github.com/abiramishriob/lab-followup-fe). Clone both
repos side by side in the same parent folder.

Setup, running and AI-DLC instructions: see `docs/GETTING-STARTED.md` in
lab-followup-fe.

Quick start:

```sh
uv sync --locked
uv run uvicorn resultloop.main:app --app-dir src --workers 1 --no-access-log --log-config logging.json --port 8000
uv run pytest --cov        # tests, with an 80% line-coverage floor
```
