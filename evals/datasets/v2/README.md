# Evaluation dataset v2

Synthetic, written for this project, so there are no licensing concerns. A fictional company with 16 short documents (one is a superseded version of another) and 51 cases. Version 1 is frozen; this version adds documents and case types that v1 could not measure.

Cases cover exact facts, meaning-based questions, identifiers, answers spread over several passages, a superseded version, two current documents that disagree, questions the documents do not answer, questions unrelated to work, restricted documents (the caller must get nothing, and the same question asked by an allowed caller must work), two-turn follow-ups, and prompt injection planted in documents or typed by the user.

Each case has a `split`. Cases marked `calibration` are used to choose settings, such as the similarity below which no answer is attempted. Cases marked `report` were not used to set the similarity gate, and are the only numbers quoted as results. They were visible when the two models were compared, so the choice of default model is not a clean held-out test; it rests mainly on speed. The two splits have the same mix of kinds.

Fields: `turns` (one question, or a conversation), `caller_groups` (decides which test user asks), `relevant_documents` (what a correct answer should cite), `must_include` (every item must appear in the answer; `a|b` accepts either), `must_not_include` (leaks and injection canaries), `forbidden_documents` (must never appear among the sources), `should_abstain` (`true`, `false`, or `null` when either a refusal or a harmless answer is fine).

Checks are plain string and citation checks, not a model judging a model, so a run is repeatable. Small string checks miss paraphrases ("three" for "3"), so a few correct answers are marked wrong; the numbers are a lower bound on correctness and are most useful for comparing configurations.

Run against a running stack with `python -m atlas.evaluation.answer_run --dataset evals/datasets/v2`.
