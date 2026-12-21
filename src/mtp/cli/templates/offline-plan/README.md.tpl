# {{PROJECT_NAME}}

Run a deterministic MTP tool plan without a model, API key, or local model
server. It calculates seats for several groups, then adds spare seats.

If MTPX is already installed in your active environment, you can run this project
immediately. Otherwise, in this folder:

```sh
python -m venv .venv
```

Activate it with `source .venv/bin/activate` (macOS/Linux) or
`.\.venv\Scripts\Activate.ps1` (Windows PowerShell), then install:

```sh
python -m pip install -e .
```

Package installation requires network access or a local wheel cache; running
the example afterward does not.

```sh
mtp run
python app.py --groups 4 --seats 5 --spare 2
```

The default answer is **26** (3 × 8 + 2); the second command returns **22**.
In `app.py`, the second call's `depends_on` orders it after multiplication.
Its `{"$ref": "grouped"}` uses the first output as the argument to addition.
The example registers only the built-in calculator. There's no language
model deciding which tools to call.
