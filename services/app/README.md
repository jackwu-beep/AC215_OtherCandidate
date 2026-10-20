# Frontend app

Streamlit UI for tracked listings, adding/importing listings, inspection progress,
review, the listing workspace and reusable buyer preferences. It talks to API
over HTTP; business decisions and persistence belong to API.

## Layout

- `src/inspectbeforebuy_app/main.py`: `st.navigation` router.
- `src/inspectbeforebuy_app/views/`: six page implementations.
- `src/inspectbeforebuy_app/assessment_view.py`: presentation of readings and outcomes.
- `src/inspectbeforebuy_app/demo_assets/`: labelled demo listings, replies and images.
- `tests/`: pure presentation regressions without a live API or browser.
- `Dockerfile`, `pyproject.toml`, `uv.lock`, `.python-version`: isolated runtime.

Keep page implementations in `views/`; using Streamlit's legacy `pages/`
discovery would bypass the current router/navigation state.

## Run

From the repository root:

```sh
make run
docker compose logs --tail=100 app
```

Open **http://localhost:8501**. `API_URL=http://api:8000` is internal Compose
traffic and is independent of API's host-port override. App waits for healthy
API and has no persistent volume or eBay/LLM credentials.

After frontend source changes, with API already prepared:

```sh
docker compose build app
docker compose up -d --no-deps --no-build --wait app
```

## Test

```sh
make app-check         # Service-local presentation tests.
make vision-ui-check   # Existing App/Vision integration checker; needs the live stack.
```

Browser/AppTest workflows and their shared fixtures remain under root `test/`.
Native UI checks described there may require the service-specific uv environment.
To run the local suite natively:

```sh
uv sync --project services/app --frozen --python 3.11
uv run --project services/app --frozen python -m unittest discover -s services/app/tests -t . -v
```

See [guided navigation](../../docs/app_workflow.md),
[app testing](../../docs/app_workflow.md#quick-demo-and-seller-reply-branches) and [setup](../../docs/setup.md).
