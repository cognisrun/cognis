"""Reading and cleaning what others send, whose size and shape they decide (spec section 6.7).

Another instance, an external agent, or a program with an access key can send something that
takes seconds to read. So that happens in threads, and the event loop goes on. Threads alone
do not protect everybody else: the rest of the controller needs some as well, and because
Python runs one of them at a time, many at once would slow the loop down. So all of this work
shares a few threads, and nobody ever has all of those, whatever they send and how often.

What takes longest is refused before, by its size or with
:func:`cognis.core.federation.wire.check_values`.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from typing import Final
from weakref import WeakKeyDictionary

from cognis.core.cancellation import join_owned_task

# The pool that ``asyncio.to_thread`` shares with the whole controller has at least five.
_THREADS: Final = 4
# So that a slow agent does not hold up the others that the same person uses.
_PER_PERSON: Final = 2
_PER_PEER: Final = 1

# What a place counts for, and how many of those there are.
type _Wanted = dict[tuple[str, str], int]
_ALL: Final = ("", "")


class _Places:
    """Who may use a thread now, on one event loop.

    Places are handed over in the order in which they were asked for, except that nobody waits
    for somebody who waits for something else.
    """

    def __init__(self) -> None:
        self._taken: Counter[tuple[str, str]] = Counter()
        self._waiting: dict[asyncio.Future[None], _Wanted] = {}

    async def take(self, wanted: _Wanted) -> None:
        # Whoever waits already could not have this place either.
        if self._is_free(wanted):
            self._taken.update(wanted.keys())
            return
        place = asyncio.get_running_loop().create_future()
        self._waiting[place] = wanted
        try:
            await place
        except asyncio.CancelledError:
            if self._waiting.pop(place, None) is None:
                # It was handed over in the same moment.
                self.give_back(wanted)
            raise

    def give_back(self, wanted: _Wanted) -> None:
        self._taken -= Counter(wanted.keys())
        for place, wanted_next in list(self._waiting.items()):
            if self._taken[_ALL] == _THREADS:
                break
            if not place.done() and self._is_free(wanted_next):
                del self._waiting[place]
                self._taken.update(wanted_next.keys())
                place.set_result(None)

    def _is_free(self, wanted: _Wanted) -> bool:
        return all(self._taken[of] < limit for of, limit in wanted.items())


_PLACES: WeakKeyDictionary[asyncio.AbstractEventLoop, _Places] = WeakKeyDictionary()


async def foreign_work[**P, T](
    person: str, peer: str, work: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run ``work`` on something that ``peer`` sent, in a thread, when it is its turn.

    ``person`` is whom it is for, or who sent it. A cancelled caller waits until the thread is
    done, because until then the place is taken. Whatever ``work`` raises is raised here.
    """
    places = _PLACES.setdefault(asyncio.get_running_loop(), _Places())
    wanted = {_ALL: _THREADS, ("person", person): _PER_PERSON, ("peer", peer): _PER_PEER}
    await places.take(wanted)
    try:
        return await join_owned_task(asyncio.create_task(asyncio.to_thread(work, *args, **kwargs)))
    finally:
        places.give_back(wanted)
