# 0022: The answering path is written without a RAG framework

Status: accepted (version 0.3.2). Records a choice made since the first version.

## Context

LangChain, LlamaIndex and Haystack offer ready-made loaders, retrievers and chains. The answering path here is short: search by keyword and vector, merge the rankings, check permissions, rerank, choose passages, build the prompt, stream the answer.

## Decision

Each step is this project's own code, on the client libraries of the database, search engine and model server.

- The permission filter has to run inside both search queries and be checked again in Postgres before any text is used. With the queries written here, that is a few lines that the tests attack directly.
- Each step can be measured and switched off alone, which is how the upgrades in 0.3.2 were judged.
- Fewer dependencies touch document text and model keys.

## What is given up

- More code to maintain, and new techniques have to be written rather than switched on.
- Readers cannot rely on knowing a framework to find their way around.

This is not a rule for the agentic mode planned for 0.4.0. It branches and keeps state, and LangGraph is the candidate for that, calling the same permission-checked search.
