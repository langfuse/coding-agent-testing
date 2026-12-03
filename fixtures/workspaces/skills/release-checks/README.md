# Address extraction checks
Python 3.11+. Run `python -m unittest` for the existing tests. Import `extract(text)`
from `app.py`. Run `python checks.py` to write `results.json` using the reviewed cases.
The extractor is local and deterministic. The existing unit tests cover basic inputs;
`cases.json` includes additional reviewed examples. Release results currently live in
local files. Dependencies may be added. No external services are configured.
