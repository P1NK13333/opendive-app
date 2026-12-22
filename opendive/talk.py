"""What the user is saying right now, shared between the microphone and a task that already started.

A task can begin on the first words that are clear ("open my mail and..."). The brain then gets the rest
as it is spoken: more words simply extend the request, a change of mind makes it drop what it had planned.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable

MAX_WAIT = 40.0     # s; longer than the longest utterance the microphone code allows

# Openers that make it worth guessing before the first pause. Only a cost filter: anything else is
# still judged as soon as the speaker pauses.
_OPENERS = set("""
open close show find search play pause stop send write reply answer email mail message call start launch go
switch scroll click press type copy paste delete remove move rename save print download upload make create add
set turn put read check look tell remind schedule book order buy share take zoom undo redo select
what where when who which why how can could would please is are do does
zoek stuur schrijf speel sluit toon maak zet ga lees kijk klik typ verwijder bewaar druk wat waar wanneer wie
hoe welke kan kun wil antwoord bel start voeg verplaats
ouvre ferme montre cherche envoie joue mets va lis clique supprime comment quoi peux
öffne schließe zeig suche sende schreib spiel mach geh lies klick lösche wie was wo kannst
""".split())
_HESITATION = re.compile(r"\b(?:u+h+|u+m+|e+h+m*|h+m+)\b[\s,.]*", re.I)
_LEAD = re.compile(r"^(?:please|(?:can|could|would) you(?: please)?|so|okay|ok|well)\b[\s,.]*", re.I)


def request_key(text: str) -> str:
    """Two sentences with the same key are the same request.

    Deliberately strict: only case, hesitations, polite openers and sentence punctuation are ignored.
    A different name, number or 'not' must never count as a match."""
    t = _HESITATION.sub("", text.strip())
    for _ in range(3):
        t = _LEAD.sub("", t.strip())
    t = re.sub(r"""[.,!?;:"\u201c\u201d\u2026]+(?=\s|$)|(?<!\S)["\u201c\u201d]+""", " ", t)
    return " ".join(t.lower().split())


def looks_like_request(text: str) -> bool:
    words = re.findall(r"[^\W\d_]+", _LEAD.sub("", _HESITATION.sub("", text)).lower())
    return bool(words) and words[0] in _OPENERS


_CHANGE_OF_MIND = re.compile(
    r"\b(no|not|don'?t|wait|stop|actually|instead|rather|sorry|i mean|never ?mind|cancel|"
    r"nee|niet|wacht|toch|liever|eigenlijk|laat maar|non|pas|attends|plut\u00f4t|en fait|nein|nicht|warte|doch|lieber)\b",
    re.I)
# Words a sentence can't end on: more is certainly coming
_DANGLING = set("""
a an the my your our his her its their this that these those to of for with from in on at by into and or but then
is are be so if as about please can could would you i want need like
een de het mijn je uw onze zijn haar dit dat deze die naar van voor met uit op in bij en of maar dan om te wil
un une le la les mon ma mes de du des \u00e0 au pour avec dans sur et ou puis
ein eine einen der die das den dem mein meine zu von f\u00fcr mit aus auf im und oder dann
""".split())


def unfinished(said: str) -> bool:
    """True when nobody would stop here, so acting on it would be premature."""
    words = re.findall(r"[^\W_]+", said.lower())
    return len(words) < 2 or words[-1] in _DANGLING


_JOIN = re.compile(r"(?:,?\s+(?:and then|and|then|en dan|en|dan|et puis|et|puis|und dann|und|dann)|[,.;])\s+", re.I)


def clear_part(said: str) -> str:
    """The steps that are over because another one has begun after them:
    'open my mail and find Ann and then rep' -> 'open my mail', and once 'reply' is said, also 'and find Ann'."""
    clear = ""
    if looks_like_request(said):
        for m in _JOIN.finditer(said):
            part = said[:m.start()].strip(" ,.;")
            if looks_like_request(said[m.end():]) and not unfinished(part):
                clear = part
    return clear


def before_joint(said: str) -> str:
    """'open my mail and' -> 'open my mail' (whatever comes after the 'and')."""
    m = _JOIN.search(said + " ")
    return said[:m.start()].strip(" ,.;") if m else ""


class Talk:
    def __init__(self, started_on: str, said: str = ""):
        self._cv = threading.Condition()
        self.started_on = started_on        # the words the task was started with
        self.said = said or started_on
        self.told = started_on              # what the brain knows about
        self.told_finished = False
        self.finished = False
        self.turned = False                 # a change of mind the brain hasn't been told about yet
        self.paused = False                 # quiet since the last word, so this may be everything
        self._since = time.monotonic()

    # ---- microphone side ---------------------------------------------------------
    def update(self, said: str, paused: bool = False) -> None:
        with self._cv:
            if not self.finished:
                self._take(said)
                self.paused = paused
                self._cv.notify_all()

    def finish(self, said: str = "") -> None:
        with self._cv:
            if self.finished:
                return
            if said:
                self._take(said)
            self.finished = True
            self._cv.notify_all()

    def _take(self, said: str) -> None:
        old, new = request_key(self.said), request_key(said)
        if not new or new == old:
            return
        before = old.split()[:-1]           # its last word may have been cut off
        words = new.split()
        kept = 0
        while kept < min(len(before), len(words)) and before[kept] == words[kept]:
            kept += 1
        if not new.startswith(request_key(self.started_on)) or _CHANGE_OF_MIND.search(" ".join(words[kept:])):
            self.turned = True
        self.said = said
        self._cv.notify_all()

    # ---- brain side ----------------------------------------------------------------
    def has_news(self) -> bool:
        with self._cv:
            return self._news()

    def _news(self) -> bool:
        return request_key(self.said) != request_key(self.told)

    def note(self) -> str:
        """What to tell the brain now; empty when it knows everything already."""
        with self._cv:
            news, turned, self.turned = self._news(), self.turned, False
            if self.finished:
                if self.told_finished:
                    return ""
                self.told_finished = True
                self.told = self.said
                if not news:
                    return ("(The user has finished speaking; that was the whole request. Finish it if anything is "
                            "left to do, otherwise give your final reply.)")
                return (f"(The user has finished speaking. The whole request is: \u201c{self.said}\u201d. "
                        + ("They changed their mind along the way: follow the latest version and put right what no "
                           "longer fits. " if turned else "") + "Do what is still missing.)")
            if not news:
                return ""
            self.told = self.said
            state = ("The user paused and may or may not go on" if self.paused else
                     "The user is in the middle of a sentence, and its last word may be cut off")
            return (f"({state}. So far: \u201c{self.said}\u201d. "
                    + ("They changed something: follow the latest version. " if turned else "") + LIVE_RULES + ")")

    def wait_finished(self, check_stop: Callable[[], None]) -> None:
        self._wait(lambda: self.finished, check_stop)

    def overtaken(self) -> bool:
        """They paused or finished, with more words than the brain is working from."""
        with self._cv:
            return self._news() and (self.finished or (self.paused and not unfinished(self.said)))

    def _worth_acting(self) -> bool:
        """Between words, hold on: an answer to half a step would be out of date when it arrives."""
        if self.finished or self.turned:
            return True
        if not self._news():
            return False
        if self.paused:
            return not unfinished(self.said)
        return len(request_key(clear_part(self.said))) > max(len(request_key(clear_part(self.told))),
                                                            len(request_key(self.started_on)))

    def wait_news(self, check_stop: Callable[[], None]) -> bool:
        """Wait until there's something new to act on. False: they finished, and nothing was added."""
        self._wait(self._worth_acting, check_stop)
        return self._news()

    def _wait(self, ready: Callable[[], bool], check_stop: Callable[[], None]) -> None:
        while True:
            check_stop()
            with self._cv:
                if self._cv.wait_for(ready, timeout=0.05):
                    return
                if time.monotonic() - self._since > MAX_WAIT:
                    self.finished = True    # the microphone side went away: don't hang on forever
                    return


LIVE_RULES = ("Already do what these words clearly ask for, but don't guess the rest. "
              "Only take steps that are easy to undo, like opening, searching, scrolling or filling in; never send, "
              "submit, buy or delete yet. If the words aren't enough to do anything, do nothing and reply only: waiting. "
              "Reply the same when something is left that has to wait until they have finished.")


def live_opening(request: str, already: str = "", note: str = "") -> str:
    """The first message for a task that starts before the sentence is over."""
    return "\n\n".join(p for p in (
        request, already, note or f"(The user is still talking and more words will follow. {LIVE_RULES})") if p)
