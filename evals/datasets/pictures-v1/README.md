# Evaluation dataset pictures-v1

Three pictures drawn with Pillow, to measure what a vision model's descriptions add: a bar chart of revenue by quarter, a flow diagram of a purchase request, and a gradient with a camera caption that stands in for a photograph.

Text recognition alone reads the labels in the first two (quarter names, numbers, box names). It cannot say that revenue grew, or that Finance comes after the manager, because those readings are in the shapes. The questions ask for those readings. The photograph has no chart in it and the model should answer `NOT_A_CHART`, so a question about the building's colour has no answer in the workspace and should be declined.

Nothing here runs in CI against a real model. CI uses a fake vision model to check the plumbing (`tests/test_descriptions.py`). A real run needs a vision-capable model:

    ATLAS_VISION_PROVIDER=ollama ATLAS_VISION_MODEL=<model> \
      python -m atlas.evaluation.retrieval_run --dataset evals/datasets/pictures-v1 --describe

A small model may read the order of the boxes straight from the text line that recognition produces ("Request Manager Finance Order Delivery"), so the flow case can pass without descriptions. Retrieval alone finds the right picture without descriptions too, since the labels share words with the questions, so the retrieval numbers say little. The answer run (`answer_run`, which reads `turns` and `must_include`) is where descriptions matter, and it needs a workspace with descriptions turned on and the files processed after that. Results are reported with the model named.
