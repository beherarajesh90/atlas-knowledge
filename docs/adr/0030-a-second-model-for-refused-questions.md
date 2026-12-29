# 0030: A second model is asked only after the first one refuses

Status: accepted (version 0.6.0).

## Context

A small model is cheap and answers most questions. Sometimes it says it can't answer although search found relevant passages.

## Decisions

A server can name a larger model (`ATLAS_LLM_STRONG_MODEL`, one of the allowed models) and a workspace can turn on asking it, once, when the chosen model replies that it can't answer and search had passed the similarity gate. Nothing of the refusal is shown first. Access to the sources is checked again before the second call. The usage record names the model that wrote the answer and counts both calls. If the second call fails, the first answer stands. Research questions aren't affected.

Choosing a model before asking, from search similarity, was left out: a threshold set without paid runs would be a guess.

## What is given up

Every correct refusal costs a second call too. Whether answers get better has not been measured, so the switch is off.
