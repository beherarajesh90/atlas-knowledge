# Browser tests

Playwright drives a real browser through sign-in at Keycloak, asking a question, taking access away in the sharing panel, and comparing two evaluation runs. They need a running stack with the demo data.

On a laptop (uses the installed Chrome):

```
docker compose up -d
python apps/api/scripts_seed_demo.py
cd apps/web && npm run test:e2e
```

The answer model must be the scripted one, because a real model gives different words each time. Start the API with it, and put it back afterwards:

```
ATLAS_LLM_PROVIDER=fake docker compose up -d api
docker compose up -d api        # back to the model from .env
```

The "Quality" test reads the "Atlas Eval v3" workspace. Create it by storing two saved runs:

```
cd apps/api && python -m atlas.evaluation.answer_run --dataset ../../evals/datasets/v3 --publish \
  ../../evals/results/v3-answers-qwen3.5-4b-gate075.json ../../evals/results/v3-answers-qwen3-30b-a3b-run3.json
```

The revoke test restores the sharing it removes, even when it fails, so it can run again. CI runs the same tests in the `e2e` job, with a fresh stack, a fake model and a hash embedder (no model download). Failures upload the Playwright trace and the service logs.
