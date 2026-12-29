"""What a source gives Atlas: items with an id, a title, content, a change marker and who may
read them."""

from collections.abc import Callable
from dataclasses import dataclass, field


class SourceUnavailable(Exception):
    """The source couldn't be listed or understood, so nothing is known about it. The message is
    shown to admins and must not carry content."""


class ItemProblem(Exception):
    """One item can't be taken. It is still at the source, so it isn't treated as removed.
    `retry` says that the next run may succeed without the item changing."""

    def __init__(self, message: str, retry: bool = False) -> None:
        super().__init__(message)
        self.retry = retry


@dataclass(frozen=True)
class Item:
    external_id: str  # stays the same while the item does
    title: str
    filename: str
    marker: str  # changes when the content does
    readers: frozenset[str]  # verified e-mail addresses, in lower case
    load: Callable[[], bytes] = field(compare=False)


@dataclass(frozen=True)
class Listing:
    items: list[Item]
    notes: list[str] = field(default_factory=list)  # things the operator should look at
    # Why the source's permissions can't be trusted right now. While set, nothing is brought in
    # and nobody gains access; taking access away and removing still happen.
    doubt: str | None = None
    # False once who may read what has changed since the listing was made.
    unchanged: Callable[[], bool] = field(default=lambda: True, compare=False)
