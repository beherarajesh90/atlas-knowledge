"""What is searched for. Shared by answering and by the retrieval evaluation."""

SHORT_FOLLOW_UP_WORDS = 8
MAX_QUERY_CHARS = 500


def search_query(question: str, last_question: str | None) -> str:
    """Follow-ups are often short ("and for contractors?"), so a short one is searched together
    with the question before it. The old question is shortened to fit, never the new one."""
    if last_question and len(question.split()) < SHORT_FOLLOW_UP_WORDS:
        return f"{last_question[: MAX_QUERY_CHARS - len(question) - 1]} {question}"
    return question
